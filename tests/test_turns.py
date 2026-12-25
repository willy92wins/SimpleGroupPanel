"""Lo que escribe a petición de alguien, y lo que tarda en calcularse, va en un hilo aparte (`sgpanel/turns.py`).

Si el disco se para, o hay que mirar un millón de filas, espera quien lo ha pedido; a los demás se les contesta.
Que ninguna ruta lo haga desde el bucle de eventos lo vigila `writes_on_the_loop` (conftest) en todas las pruebas.
"""

from __future__ import annotations

import asyncio
import inspect
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from sgpanel import sessions
from sgpanel.app import create_app
from sgpanel.turns import compute_in_turn, run_in_turn

from .central_helpers import (
    OTHER,
    PLAYER,
    TOKEN_A,
    bearer,
    central_client,
    make_central_config,
    post,
    principal,
    snapshot_payload,
)
from .conftest import ROOT
from .test_authcore import MEMBER, NOW, OWNER, build_app, open_steam_session, seed_user, steam_config
from .test_session_check import CSRF, Call


@pytest.mark.parametrize(
    "method, path, slow, status",
    [("POST", "/logout", "close", 303), ("GET", "/api/me/sessions", "history", 200), ("GET", "/api/sessions", "history", 200)],
)
def test_mientras_una_peticion_espera_al_disco_se_contesta_a_los_demas(tmp_path: Path, monkeypatch, method, path, slow, status):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    seed_user(cfg.db_path, OWNER, "Dueño")
    waiting, _ = open_steam_session(cfg.db_path, OWNER, now=NOW)
    staying, _ = open_steam_session(cfg.db_path, MEMBER, now=NOW)
    started, disk = threading.Event(), threading.Event()
    real = getattr(sessions, slow)

    def on_a_stopped_disk(*args, **kwargs):
        started.set()
        disk.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(sessions, slow, on_a_stopped_disk)

    async def main() -> None:
        async with app.router.lifespan_context(app):
            held = Call(app, method, path, token=waiting, csrf=CSRF)
            try:
                assert await asyncio.to_thread(started.wait, 10)
                for other in ("/", "/login", "/api/me", "/api/state"):
                    call = Call(app, "GET", other, token=staying)
                    assert await call.reply() == 200, other
                    await call.finish()
                assert not held.task.done()
            finally:
                disk.set()
            assert await held.reply() == status
            await held.finish()

    asyncio.run(main())


@pytest.mark.parametrize(
    "path, owner, slow",
    [("server-events", "store", "events"), (f"players/{PLAYER}/history", "player_history", "history")],
)
def test_mientras_se_miran_muchos_eventos_se_contesta_a_los_demas(tmp_path: Path, monkeypatch, path, owner, slow):
    """Con 800.000 eventos guardados, cada mapa abierto paraba el panel 16 segundos."""
    with central_client(make_central_config(tmp_path), principal(owner=True)) as client:
        sent = client.post("/agent/v1/snapshot", json=snapshot_payload("nexo-1"), headers=bearer(TOKEN_A))
        assert sent.status_code == 200
        part = getattr(client.app.state.central, owner)
        started, go = threading.Event(), threading.Event()
        real = getattr(part, slow)

        def with_a_million_rows(*args, **kwargs):
            started.set()
            go.wait(10)
            return real(*args, **kwargs)

        monkeypatch.setattr(part, slow, with_a_million_rows)
        with ThreadPoolExecutor(2) as admins:
            held = admins.submit(client.get, f"/api/servers/nexo-1/{path}")
            try:
                assert started.wait(10)
                for other in ("/api/servers", "/api/servers/nexo-1/state", "/api/servers/nexo-1/map"):
                    assert admins.submit(client.get, other).result(10).status_code == 200, other
                assert not held.done()
            finally:
                go.set()
            assert held.result(10).status_code == 200


def test_el_estado_y_el_mapa_se_leen_sin_parar_a_los_demas(tmp_path: Path, monkeypatch):
    """Lo pide cada administrador cada pocos segundos: si se atasca uno, los demás siguen."""
    with central_client(make_central_config(tmp_path), principal("players.view", "map.view")) as client:
        sent = client.post("/agent/v1/snapshot", json=snapshot_payload("nexo-1"), headers=bearer(TOKEN_A))
        assert sent.status_code == 200
        central = client.app.state.central
        started, disk = threading.Event(), threading.Event()
        real = central.steam_profiles

        def on_a_stopped_disk():
            started.set()
            disk.wait(10)
            return real()

        monkeypatch.setattr(central, "steam_profiles", on_a_stopped_disk)
        with ThreadPoolExecutor(2) as admins:
            held = admins.submit(client.get, "/api/servers/nexo-1/state")
            try:
                assert started.wait(10)
                for other in ("/api/servers", "/api/servers/nexo-1/map"):
                    assert admins.submit(client.get, other).result(5).status_code == 200, other
                assert not held.done()
            finally:
                disk.set()
            assert held.result(10).status_code == 200


async def leave_one_thread() -> None:
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))


def test_la_foto_de_un_agente_entra_aunque_cftools_no_conteste(tmp_path: Path, monkeypatch):
    """Una pregunta a CFTools puede tardar 10 segundos: mientras, el servidor saldría caído."""
    with central_client(make_central_config(tmp_path), principal("players.view")) as client, ThreadPoolExecutor(1) as admin:
        client.portal.call(leave_one_thread)
        asked, answered = threading.Event(), threading.Event()

        def lookup(_steam64):
            asked.set()
            answered.wait(10)
            return "a" * 24

        monkeypatch.setattr(client.app.state.central.cftools, "lookup", lookup)
        held = admin.submit(client.get, f"/api/cftools/{PLAYER}")
        try:
            assert asked.wait(10)
            sent = client.post("/agent/v1/snapshot", json=snapshot_payload("nexo-1"), headers=bearer(TOKEN_A))
            assert sent.status_code == 200
            assert not held.done()
        finally:
            answered.set()
        assert held.result(10).status_code == 200


def test_la_respuesta_del_agente_entra_aunque_no_queden_hilos(tmp_path: Path, monkeypatch):
    """En una máquina de dos núcleos son seis, y los agentes que esperan órdenes ya tienen uno cada uno."""
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 6})
    with central_client(cfg, principal("players.kick")) as client, ThreadPoolExecutor(1) as admin:
        client.portal.call(leave_one_thread)
        commands, waiting = client.app.state.central.commands, threading.Event()
        real = commands.wait_result
        monkeypatch.setattr(commands, "wait_result", lambda *args: waiting.set() or real(*args))
        kick = admin.submit(post, client, f"/api/servers/nexo-1/players/{PLAYER}/kick", {"reason": "x"})
        [order] = commands.wait_commands("nexo-1", 10)
        assert waiting.wait(10)
        result = {"server_id": "nexo-1", "agent_id": "machine-a", "results": [{"id": order["id"], "ok": True}]}
        assert client.post("/agent/v1/results", json=result, headers=bearer(TOKEN_A)).status_code == 200
        done = kick.result(10)

    assert (done.status_code, done.json().get("ok")) == (200, True)


class Asked:
    """Una petición: su cliente espera la respuesta hasta que cuelga (`gone`)."""

    def __init__(self, gone: bool = False) -> None:
        self.read = False
        self.gone = asyncio.Event()
        if gone:
            self.gone.set()

    async def receive(self) -> dict:
        if not self.read:
            self.read = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self.gone.wait()
        return {"type": "http.disconnect"}


class Unheard:
    async def receive(self) -> dict:
        raise RuntimeError("mensaje inesperado")


def test_los_calculos_largos_van_de_uno_en_uno_y_sin_los_que_ya_nadie_espera():
    started, go = threading.Event(), threading.Event()
    done: list[str] = []

    def first() -> str:
        started.set()
        go.wait(10)
        done.append("primero")
        return "primero"

    def other(name: str) -> str:
        done.append(name)
        return name

    async def main() -> list[str | None]:
        asked = Asked()
        running = asyncio.create_task(compute_in_turn(asked, first))
        assert await asyncio.to_thread(started.wait, 10)
        # Quien se va con el suyo a medias no lo corta: su resultado puede servirle al siguiente.
        asked.gone.set()
        gone = asyncio.create_task(compute_in_turn(Asked(gone=True), other, "abandonado"))
        # Si no se puede saber si alguien sigue ahí, se le contesta.
        unknown = asyncio.create_task(compute_in_turn(Unheard(), other, "segundo"))
        waiting = asyncio.create_task(compute_in_turn(Asked(), other, "último"))
        assert await asyncio.wait_for(gone, 5) is None
        assert done == [] and not (running.done() or unknown.done() or waiting.done())
        go.set()
        return await asyncio.gather(running, unknown, waiting)

    assert asyncio.run(main()) == ["primero", "segundo", "último"]
    assert done == ["primero", "segundo", "último"]


def test_una_historia_que_ya_nadie_espera_no_se_calcula(tmp_path: Path, monkeypatch):
    """Con la aplicación entera: por sus middlewares, `request.is_disconnected()` no se entera de que han colgado."""
    path = "/api/servers/nexo-1/players/{}/history"
    with central_client(make_central_config(tmp_path), principal(owner=True)) as client:
        told: list[str] = []
        started, go = threading.Event(), threading.Event()

        def history(_central, _server_id, steam64, **_window):
            told.append(steam64)
            started.set()
            go.wait(10)
            return {}

        monkeypatch.setattr(client.app.state.central.player_history, "history", history)

        async def ask_and_leave() -> int:
            sent: list[dict] = []

            async def send(message) -> None:
                sent.append(message)

            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "https",
                "path": path.format(OTHER), "raw_path": path.format(OTHER).encode(), "query_string": b"", "root_path": "",
                "headers": [(b"host", b"testserver")], "client": ("10.0.0.7", 4567), "server": ("testserver", 443),
            }
            await client.app(scope, Asked(gone=True).receive, send)
            return sent[0]["status"]

        with ThreadPoolExecutor(1) as admin:
            held = admin.submit(client.get, path.format(PLAYER))
            try:
                assert started.wait(10)
                assert client.portal.start_task_soon(ask_and_leave).result(5) == 499
                assert not held.done()
            finally:
                go.set()
            assert held.result(10).status_code == 200
        assert told == [PLAYER]


def test_dos_acciones_a_la_vez_van_una_detras_de_otra():
    """Entre lo que una comprueba y lo que escribe no se cuela otra: dos clics seguidos no son dos órdenes."""
    orders: list[str] = []
    both_inside = threading.Barrier(2)

    def order() -> str:
        if orders:
            return "ya hay una"
        try:
            both_inside.wait(0.3)
        except threading.BrokenBarrierError:
            pass  # está sola, como debe ser
        orders.append("orden")
        return "creada"

    async def main() -> list[str]:
        return await asyncio.gather(run_in_turn(order), run_in_turn(order))

    assert asyncio.run(main()) == ["creada", "ya hay una"]


@pytest.mark.parametrize("config", [make_central_config, steam_config])
def test_ninguna_accion_va_a_los_hilos_sueltos(tmp_path: Path, config):
    """Un `def` en un router corriente correría en 40 hilos a la vez: las acciones van en `ActionRoute`."""
    app = create_app(config(tmp_path), queued_poll_interval=None, incidents_interval=0)
    actions = [r for r in app.routes if isinstance(r, APIRoute) and r.methods - {"GET", "HEAD"}]
    assert len(actions) > 10
    assert [r.path for r in actions if not inspect.iscoroutinefunction(r.endpoint)] == []


@pytest.mark.parametrize("config", [make_central_config, steam_config])
def test_ninguna_lectura_va_en_el_bucle(tmp_path: Path, config):
    """Un GET `async def` que no espera nada lee la base parando a todos: con `def` va en otro hilo."""
    app = create_app(config(tmp_path), queued_poll_interval=None, incidents_interval=0)
    reads = [r for r in app.routes if isinstance(r, APIRoute) and r.methods <= {"GET", "HEAD"}]
    assert len(reads) > 30
    idle = [
        r.path for r in reads
        # Las `legacy_` solo contestan que ya no existen, y las de `in_turn` van en su hilo.
        if inspect.iscoroutinefunction(r.endpoint) and not r.endpoint.__name__.startswith("legacy_")
        and inspect.unwrap(r.endpoint) is r.endpoint and "await " not in inspect.getsource(r.endpoint)
    ]
    assert idle == []


def test_lo_guardado_se_lee_mientras_otro_escribe(tmp_path: Path):
    """Quien guarda la foto de un agente tiene su cerrojo hasta que el disco contesta: las lecturas no lo esperan."""
    with central_client(make_central_config(tmp_path), principal(owner=True)) as client:
        sent = client.post("/agent/v1/snapshot", json=snapshot_payload("nexo-1"), headers=bearer(TOKEN_A))
        assert sent.status_code == 200
        central = client.app.state.central
        with ThreadPoolExecutor(1) as reader, central.store._lock, central.history._lock:
            for name in ("state", "map", "group-history"):
                path = f"/api/servers/nexo-1/{name}"
                assert reader.submit(client.get, path).result(10).status_code == 200, path


@pytest.mark.parametrize("sql", ["CREATE TABLE t (x)", "SELECT COUNT(*) FROM server_events"])
def test_lo_que_no_va_en_el_bucle_se_ve(tmp_path: Path, writes_on_the_loop, sql):
    """La vigilancia de `conftest` funciona: aquí hay una ruta que escribe, o lee mucho, donde no debe."""
    module: dict = {}
    source = f"async def route(conn):\n    conn.execute('{sql}')\n"
    exec(compile(source, str(ROOT / "sgpanel" / "bad_route.py"), "exec"), module)
    conn = sqlite3.connect(str(tmp_path / "t.db"))
    try:
        conn.execute("CREATE TABLE server_events (x)")
        asyncio.run(module["route"](conn))
    finally:
        conn.close()
    assert writes_on_the_loop == [f"bad_route.py, route: {sql}"]
    writes_on_the_loop.clear()
