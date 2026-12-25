"""B3b — ronda 1 de la revisión de Neon: un test por hallazgo.

Cada test reproduce el escenario de `REVISION-neon-r1.md` con hilos o con
funciones inyectadas: nada de `sleep` largos ni de depender del reloj real. Los
ocho P1 van uno a uno; de los P2, los que el brief pide.

El orden de los nombres es el de la revisión:
`P1-1` catálogo, `P1-2` hilo muerto, `P1-3` vigía y parada, `P1-4` sello
prematuro, `P1-5` jugador que reconecta, `P1-6` mods fuera de `server_dir`,
`P1-7` documento que incumple §3, `P1-8` servidor hermano.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import playersdb_examples as ex  # noqa: E402

from sgpanel import inventory_db as inv  # noqa: E402
from sgpanel.agent import invdb  # noqa: E402
from sgpanel.agent.config import AgentConfig  # noqa: E402
from sgpanel.agent.runner import AgentRunner  # noqa: E402
from sgpanel.config import ConfigError  # noqa: E402
from sgpanel.identity import steam64_to_uid  # noqa: E402
from sgpanel.sources import playersdb_blob as reader  # noqa: E402

from .agentfake import FakeTransport  # noqa: E402
from .conftest import STEAM64, make_config  # noqa: E402
from .test_agent_invdb import (  # noqa: E402
    StubCatalog,
    _write_mod_photo,
    agent_cfg,
    make_db,
    make_mod,
    make_server,
    stub_builder,
    touch_row,
    wired_executor,
)

OTHER = "76561190000000002"
NOW = dt.datetime(2026, 12, 13, 10, 0, 0, tzinfo=dt.timezone.utc).timestamp()
AGENT = AgentConfig(
    id="machine-a",
    central_url="https://central.example.org",
    server_id="nexo-1",
    publish_seconds=5,
    token="s3cr3t-token-" + "x" * 40,
)


# --------------------------------------------------------------------------- #
# Utilidades del documento §3
# --------------------------------------------------------------------------- #


def _item(
    classname: str = "DemoPack",
    *,
    slot: str | None = "Body",
    cargo: dict | None = None,
    children: list | None = None,
    id_candidate: str | None = None,
    offset: int | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {"classname": classname, "state": {}, "children": list(children or ())}
    if slot is not None:
        item["slot"] = slot
    if cargo is not None:
        item["cargo"] = cargo
    if id_candidate is not None:
        item["id_candidate"] = id_candidate
    if offset is not None:
        item["offset"] = offset
    return item


def _doc(items: list[dict[str, Any]], lookup=None) -> dict[str, Any]:
    decoded = {
        "status": "ok",
        "character": {"state": {}, "storage_version": 144},
        "inventory": items,
    }
    return inv.build_doc(
        decoded,
        lookup if lookup is not None else (lambda name: None),
        steam64=STEAM64,
        read_at="2026-12-13T10:00:00Z",
        saved={},
        catalog_meta={"state": "ready", "mods_source": "none"},
    )


def _bump(path: Path) -> None:
    """Fuerza un mtime distinto: Windows actualiza la marca cada ~15 ms."""
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))


def _runner(tmp_path: Path, inventory) -> AgentRunner:
    cfg = make_config(tmp_path)
    runner = AgentRunner(
        cfg,
        AGENT,
        panel=object(),
        transport=FakeTransport(),
        clock=lambda: NOW,
        sleep=lambda _seconds: None,
        inventory=inventory,
    )
    runner.publish_forever = lambda: None  # type: ignore[method-assign]
    runner.poll_forever = lambda: None  # type: ignore[method-assign]
    return runner


# --------------------------------------------------------------------------- #
# P1-1 · el bucle de órdenes no resuelve los mods ni espera a PowerShell
# --------------------------------------------------------------------------- #


def test_p1_1_the_order_loop_never_resolves_the_mods_itself(tmp_path: Path) -> None:
    """`revalidate()` no puede llamar a `provider()` (hasta 10 s de PowerShell)."""
    server = make_server(tmp_path)
    gate = threading.Event()
    calls: list[str] = []

    def provider() -> tuple[list[Path], str]:
        calls.append(threading.current_thread().name)
        gate.wait(5.0)
        return [], "none"

    manager = invdb.CatalogManager(
        server, tmp_path / "cache", builder=lambda *args: StubCatalog(), mods_provider=provider
    )
    started = time.monotonic()
    assert manager.revalidate() is False
    elapsed = time.monotonic() - started

    assert elapsed < 0.2, f"revalidate tardó {elapsed:.2f} s esperando la lista de mods"
    assert "MainThread" not in calls, f"la lista de mods se resolvió en el bucle de órdenes: {calls}"
    gate.set()
    manager.stop(1.0)


def test_p1_1_a_build_during_the_resolution_does_not_publish_vanilla(tmp_path: Path) -> None:
    """Ninguna construcción puede publicar un catálogo con la lista a medias."""
    server = make_server(tmp_path)
    mod = make_mod(tmp_path, "@A", "ModAThing")
    entered = threading.Event()
    release = threading.Event()
    seen: list[list[str]] = []

    def provider() -> tuple[list[Path], str]:
        entered.set()
        release.wait(5.0)
        return [mod], "process"

    def builder(server_dir, mods, cache_dir):
        seen.append([Path(item).name for item in mods])
        return StubCatalog()

    manager = invdb.CatalogManager(
        server, tmp_path / "cache", builder=builder, mods_provider=provider
    )
    first = threading.Thread(target=manager.build, name="catalog-r1", daemon=True)
    first.start()
    assert entered.wait(5.0), "el provider no llegó a ejecutarse"

    # Otra orden (o el arranque) pide construir mientras los mods se resuelven.
    manager.build()

    release.set()
    first.join(5.0)
    assert seen == [["@A"]], f"se construyó un catálogo sin los mods: {seen}"
    meta = manager.meta()
    assert meta["state"] == "ready" and meta["mods_source"] == "process"
    # `StubCatalog` no trae `mods`: la lista sale de los mods resueltos.
    assert meta["mods"] == ["@A"]


# --------------------------------------------------------------------------- #
# P1-2 · un `_spawn` roto o un hilo que muere no dejan `building` para siempre
# --------------------------------------------------------------------------- #


def test_p1_2_a_failed_spawn_does_not_leave_the_catalog_building(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = make_server(tmp_path)
    manager = invdb.CatalogManager(server, tmp_path / "cache", builder=stub_builder())

    def boom(self) -> None:
        raise RuntimeError("no se pudo crear el hilo")

    monkeypatch.setattr(threading.Thread, "start", boom)
    manager.start()

    assert manager.meta()["state"] == "error"
    assert manager.revalidate() is False


def test_a_rebuild_whose_thread_does_not_start_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = make_server(tmp_path)
    manager = invdb.CatalogManager(server, tmp_path / "cache", builder=stub_builder())
    manager.build()
    pbo = next(server.rglob("*.pbo"))
    pbo.write_bytes(pbo.read_bytes() + b"otra version")

    def boom(self) -> None:
        raise RuntimeError("no se pudo crear el hilo")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", boom)
        assert manager.revalidate() is False
    assert manager.revalidate() is True, "el catálogo se queda roto hasta que cambie otro PBO"
    manager.join(10)
    assert manager.meta()["state"] == "ready"


def test_the_watcher_starts_after_a_thread_that_could_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = invdb.SavedWatcher(tmp_path / "players.db", period=0.01, online_uids=set, clock=lambda: NOW)

    def boom(self) -> None:
        raise RuntimeError("no se pudo crear el hilo")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", boom)
        with pytest.raises(RuntimeError):
            watch.start()
    watch.start()
    try:
        limit = time.monotonic() + 10
        while not watch.ticks and time.monotonic() < limit:
            time.sleep(0.01)
        assert watch.ticks
    finally:
        watch.stop()


def test_p1_2_an_abnormal_thread_exit_is_not_stuck_in_building(tmp_path: Path) -> None:
    class Boom(BaseException):
        """Salida anómala del hilo: no la atrapa `except Exception`."""

    def builder(server_dir, mods, cache_dir):
        raise Boom()

    server = make_server(tmp_path)
    manager = invdb.CatalogManager(server, tmp_path / "cache", builder=builder)
    with pytest.raises(Boom):
        manager._rebuild()  # el hilo del catálogo muere por una excepción anómala

    assert manager.meta()["state"] == "error"
    manager._builder = stub_builder()
    manager.build()
    assert manager.meta()["state"] == "ready"


def test_p1_2_a_broken_inventory_does_not_abort_the_agent_start(tmp_path: Path) -> None:
    class Exploding:
        def start(self) -> None:
            raise RuntimeError("no se pudo crear el hilo")

        def stop(self) -> None:
            return None

    runner = _runner(tmp_path, Exploding())
    runner.start()

    assert len(runner._threads) == 2
    runner.stop()


# --------------------------------------------------------------------------- #
# P1-3 · vigía duplicado, orden de parada y catálogo que no se para
# --------------------------------------------------------------------------- #


def test_p1_3_starting_again_does_not_revive_the_previous_watcher(tmp_path: Path) -> None:
    path = tmp_path / "players.db"
    make_db(path, [(STEAM64, 1, ex.nested())]).close()
    watch = invdb.SavedWatcher(path, period=0.01, online_uids=lambda: None, clock=lambda: NOW)

    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def slow_tick() -> bool:
        calls.append(threading.current_thread().name)
        if len(calls) == 1:
            entered.set()
            release.wait(5.0)
        return False

    watch.tick = slow_tick  # type: ignore[method-assign]
    watch.start()
    assert entered.wait(5.0), "el vigía no arrancó"
    first = watch._thread
    assert first is not None

    watch.stop(timeout=0.05)  # se rinde: el hilo sigue dentro de `tick()`
    watch.start()  # un segundo `start()` no puede reactivar al anterior

    release.set()
    first.join(5.0)
    assert not first.is_alive(), "el vigía anterior sigue vivo: `start()` reactivó su señal"
    watch.stop(timeout=1.0)


def test_p1_3_the_runner_stops_the_poll_loop_before_the_inventory(tmp_path: Path) -> None:
    log: list[Any] = []

    class FakeThread:
        def join(self, timeout: float | None = None) -> None:
            log.append(("join", timeout))

    class FakeInventory:
        def stop(self) -> None:
            log.append(("inventory.stop", None))

    runner = _runner(tmp_path, FakeInventory())
    runner._threads = [FakeThread()]  # type: ignore[list-item]
    runner.stop()

    assert log == [("join", 2.0), ("inventory.stop", None)]


def test_p1_3_stopping_the_inventory_stops_the_catalog(tmp_path: Path) -> None:
    path = tmp_path / "players.db"
    make_db(path, [(STEAM64, 1, ex.nested())]).close()
    service = invdb.AgentInventory(
        agent_cfg(tmp_path, server_dir=make_server(tmp_path), players_db=path),
        cmdline_reader=lambda: [],
        online_uids=lambda: None,
    )
    calls: list[str] = []
    service.catalog.stop = lambda timeout=2.0: calls.append("catalog")  # type: ignore[method-assign]
    service.watcher.stop = lambda timeout=2.0: calls.append("watcher")  # type: ignore[method-assign]

    service.stop()

    assert sorted(calls) == ["catalog", "watcher"]


def test_p1_3_the_catalog_thread_stops_and_does_not_publish(tmp_path: Path) -> None:
    gate = threading.Event()

    def builder(server_dir, mods, cache_dir):
        gate.wait(0.5)
        return StubCatalog()

    manager = invdb.CatalogManager(make_server(tmp_path), tmp_path / "cache", builder=builder)
    manager.start()
    manager.stop(2.0)

    assert manager.meta()["state"] != "building"
    assert manager.meta()["state"] == "error"


# --------------------------------------------------------------------------- #
# P1-4 · un fallo de lectura no puede sellar el fichero
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("failure", ["rows", "online"])
def test_p1_4_a_failed_read_does_not_stamp_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    path = tmp_path / "players.db"
    writer = make_db(path, [(STEAM64, 1, ex.nested())])
    uid = steam64_to_uid(STEAM64)
    failing = {"on": False}

    def online() -> set[str]:
        if failure == "online" and failing["on"]:
            raise sqlite3.OperationalError("database is locked")
        return {uid}

    if failure == "rows":
        real = invdb.connect_readonly

        def flaky(target):
            if failing["on"]:
                raise invdb.PlayerDbError("database is locked")
            return real(target)

        monkeypatch.setattr(invdb, "connect_readonly", flaky)

    watch = invdb.SavedWatcher(path, period=5.0, online_uids=online, clock=lambda: NOW)

    # Tick 1: línea base (H1) y sello S1.
    assert watch.tick() is False
    # Tick 2: DayZ guarda al jugador (S2, H2) y la lectura falla con `busy`.
    failing["on"] = True
    touch_row(writer, STEAM64, ex.shortened(ex.nested(), 8))
    _bump(path)
    assert watch.tick() is False
    failing["on"] = False

    # Tick 3: el fichero está libre y el guardado tiene que verse igual.
    assert watch.tick() is True
    assert watch.saved(STEAM64)["saved_at"] == "2026-12-13T10:00:00Z"
    writer.close()


# --------------------------------------------------------------------------- #
# P1-5 · al reconectar, la primera observación es línea base
# --------------------------------------------------------------------------- #


def test_p1_5_a_reconnecting_player_is_baseline_again(tmp_path: Path) -> None:
    path = tmp_path / "players.db"
    writer = make_db(path, [(STEAM64, 1, ex.nested()), (OTHER, 1, ex.nested())])
    online = {steam64_to_uid(STEAM64), steam64_to_uid(OTHER)}
    watch = invdb.SavedWatcher(path, online_uids=lambda: set(online), clock=lambda: NOW)

    assert watch.tick() is False  # línea base de los dos

    # 10:05 — A se desconecta y DayZ escribe su guardado de salida (H2).
    online.discard(steam64_to_uid(STEAM64))
    touch_row(writer, STEAM64, ex.shortened(ex.nested(), 8))
    _bump(path)
    assert watch.tick() is False

    # 14:00 — A reconecta (su fila sigue siendo H2); B guarda y toca el mtime.
    online.add(steam64_to_uid(STEAM64))
    touch_row(writer, OTHER, ex.shortened(ex.nested(), 8))
    _bump(path)
    watch.tick()

    assert watch.saved(STEAM64) == {"saved_at": None, "precision_s": None}
    assert watch.saved(OTHER)["saved_at"] == "2026-12-13T10:00:00Z"
    writer.close()


# --------------------------------------------------------------------------- #
# P1-6 · `[dayz] mods` es fail-closed
# --------------------------------------------------------------------------- #


UNSAFE_ENTRIES = [
    "",
    "   ",
    ".",
    "..",
    "../otro",
    "a/../b",
    "@Mod/../../otro",
    "~",
    "~/@Mod",
    "@A;@B",
    "@A\n@B",
    "@A\x00B",
    "\\\\host-inaccesible\\share\\@Mod",
    "//host-inaccesible/share/@Mod",
]

WINDOWS_ONLY_ENTRIES = ["/Windows", "\\Windows", "D:foo"]


@pytest.mark.parametrize("entry", UNSAFE_ENTRIES)
def test_p1_6_unsafe_mod_entries_are_rejected(tmp_path: Path, entry: str) -> None:
    assert invdb.mod_entry_problem(entry, "C:/DayZServer") is not None


@pytest.mark.parametrize(
    "entry",
    [pytest.param(entry, marks=pytest.mark.skipif(os.name != "nt", reason="rutas de Windows"))
     for entry in WINDOWS_ONLY_ENTRIES],
)
def test_p1_6_windows_escapes_are_rejected(tmp_path: Path, entry: str) -> None:
    assert invdb.mod_entry_problem(entry, "C:/DayZServer") is not None


def test_p1_6_a_safe_entry_is_accepted(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    assert invdb.mod_entry_problem("@A", server) is None
    assert invdb.mod_entry_problem(str(tmp_path / "@Mods"), server) is None
    # Un segmento «.» también se rechaza: `[dayz] mods = ["."]` releería los
    # Addons del servidor como si fueran un mod.
    assert invdb.mod_entry_problem("./@A", server) is not None


@pytest.mark.parametrize("entry", ["../otro", "..", "~", "@A;@B", "\\\\host\\share\\@Mod"])
def test_p1_6_config_validate_rejects_the_same_entries(tmp_path: Path, entry: str) -> None:
    cfg = make_config(tmp_path)
    cfg.server.port = 8080
    cfg.dayz.server_dir = make_server(tmp_path)
    cfg.dayz.mods = (entry,)
    with pytest.raises(ConfigError) as error:
        cfg.validate()
    assert "dayz.mods" in str(error.value)


def test_p1_6_mods_never_escape_server_dir(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    cfg = agent_cfg(tmp_path, server_dir=server, players_db=None)
    cfg.dayz.mods = ("../otro", "@A")

    mods, source = invdb.resolve_mods(cfg, cmdline_reader=lambda: [])

    assert source == "config"
    assert [mod.name for mod in mods] == ["@A"]
    assert all(server.resolve() in [mod.resolve(), *mod.resolve().parents] for mod in mods)


# --------------------------------------------------------------------------- #
# P1-7 · `build_doc` no puede emitir documentos que incumplen §3
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("size, cargo", [([0, 0], [0, 0]), ([-3, 5], [2, 0]), ([True, 2], [0, 0])])
def test_p1_7_a_non_positive_catalog_size_is_not_a_size(size, cargo) -> None:
    doc = _doc([_item("DemoPack")], lookup=lambda name: {"size": size, "cargo": cargo})

    node = doc["nodes"][0]
    assert node["size"] is None
    assert node["grid"] is None
    assert inv.validate_doc(doc) == 1


def test_p1_7_two_items_without_a_guid_get_different_ids() -> None:
    doc = _doc([_item("A"), _item("B")])

    assert inv.validate_doc(doc) == 2
    assert doc["nodes"][0]["id"] != doc["nodes"][1]["id"]


def test_p1_7_an_empty_slot_or_class_is_still_a_valid_document() -> None:
    doc = _doc([_item("", slot=""), _item("DemoPack", slot=None)])

    assert inv.validate_doc(doc) == 2
    assert doc["nodes"][0]["class"]
    assert doc["nodes"][0]["at"]["slot"]


def test_p1_7_photo_data_rejects_a_document_that_breaks_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _executor, service, _path = wired_executor(tmp_path, rows=[(STEAM64, 1, ex.nested())])
    real = invdb.inventory_db.read_player

    def broken(*args, **kwargs):
        doc = real(*args, **kwargs)
        doc["nodes"][0]["grid"] = {"w": 0, "h": 0, "source": "catalog"}
        return doc

    monkeypatch.setattr(invdb.inventory_db, "read_player", broken)

    assert service.photo_data(STEAM64) is None


# --------------------------------------------------------------------------- #
# P1-8 · `runs_from()` con límites de ruta
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "cmdline, server, expected",
    [
        ('"C:/DayZ/Server/DayZServer_x64.exe" -mod=@A', "C:/DayZ/Server", True),
        ("C:/DayZ/Server/DayZServer_x64.exe -mod=@A", "C:/DayZ/Server", True),
        ('"D:/Juegos/DayZ Server/DayZServer_x64.exe" -mod=@A', "D:/Juegos/DayZ Server", True),
        ('"C:/DayZ/Server_PVP/DayZServer_x64.exe" -mod=@ModPVP', "C:/DayZ/Server", False),
        ('"C:/DayZ/Server2/DayZServer_x64.exe" -mod=@A', "C:/DayZ/Server", False),
        ('"C:/otro/C:/DayZ/Serverx/DayZServer_x64.exe"', "C:/DayZ/Server", False),
    ],
)
def test_p1_8_runs_from_needs_a_path_boundary(cmdline: str, server: str, expected: bool) -> None:
    assert invdb.runs_from(cmdline, server) is expected


def test_p1_8_mods_of_a_sibling_server_are_ignored(tmp_path: Path) -> None:
    server = make_server(tmp_path)  # …/tmp/server
    sibling = Path(str(server) + "_PVP")
    cfg = agent_cfg(tmp_path, server_dir=server, players_db=None)
    cfg.dayz.mods = ("@FromConfig",)

    mods, source = invdb.resolve_mods(
        cfg, cmdline_reader=lambda: [f'"{sibling}/DayZServer_x64.exe" -mod=@ModPVP']
    )

    assert source == "config"
    assert [mod.name for mod in mods] == ["@FromConfig"]


# --------------------------------------------------------------------------- #
# P2 · los baratos y seguros
# --------------------------------------------------------------------------- #


def test_p2_1_validate_doc_rejects_non_finite_numbers() -> None:
    doc = _doc([_item("DemoPack")])
    doc["saved"]["precision_s"] = float("nan")
    with pytest.raises(ValueError):
        inv.validate_doc(doc)

    doc = _doc([_item("DemoPack")])
    doc["nodes"][0]["quantity"] = {"value": float("inf"), "max": None, "approx": False}
    with pytest.raises(ValueError):
        inv.validate_doc(doc)


def test_p2_2_the_size_limit_counts_utf8_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _executor, service, _path = wired_executor(tmp_path, rows=[(STEAM64, 1, ex.nested())])
    real = invdb.inventory_db.read_player
    monkeypatch.setattr(invdb, "MAX_DOC_BYTES", 1 << 30)

    def wide(*args, **kwargs):
        doc = real(*args, **kwargs)
        doc["nodes"][0]["display_name"] = "ñ" * 4000
        # El tope queda entre los caracteres y los bytes UTF-8 del documento.
        invdb.MAX_DOC_BYTES = len(json.dumps(doc, ensure_ascii=False)) + 100
        return doc

    monkeypatch.setattr(invdb.inventory_db, "read_player", wide)

    assert service.photo_data(STEAM64) is None


@pytest.mark.skipif(os.name != "nt", reason="la consulta CIM solo existe en Windows")
def test_p2_3_the_cmdline_query_asks_for_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return Done()

    monkeypatch.setattr(invdb.subprocess, "run", fake_run)
    invdb.process_cmdlines(timeout=1.0)

    assert "[Console]::OutputEncoding" in captured["args"][-1]
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
    assert captured["kwargs"]["creationflags"] & 0x08000000  # CREATE_NO_WINDOW


def test_p2_4_a_panel_db_path_with_a_hash_is_read(tmp_path: Path) -> None:
    directory = tmp_path / "pa#nel"
    directory.mkdir()
    db = directory / "panel.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE adm_events (id INTEGER PRIMARY KEY, at TEXT, generation TEXT)")
    conn.execute("INSERT INTO adm_events (at, generation) VALUES ('2026-12-13T10:00:00Z', 'g1')")
    conn.commit()
    conn.close()

    assert invdb._latest_generation(db) == "g1"


def test_p2_5_a_broken_database_detail_does_not_carry_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(target):
        raise inv.PlayerDbError("C:/Users/alguien/AppData/players.db: disco lleno")

    monkeypatch.setattr(inv, "connect_readonly", broken)
    doc = inv.read_player(
        tmp_path / "players.db",
        STEAM64,
        lookup=lambda name: None,
        catalog_meta={"state": "error", "mods_source": "none"},
    )

    assert doc["status"] == "error"
    assert "alguien" not in doc["detail"] and "disco lleno" not in doc["detail"]


def test_p2_5_a_broken_blob_detail_does_not_carry_the_decoder_message(tmp_path: Path) -> None:
    path = tmp_path / "players.db"
    make_db(path, [(STEAM64, 1, ex.corrupt()["truncated"])]).close()

    doc = inv.read_player(
        path, STEAM64, lookup=lambda name: None, catalog_meta={"state": "error", "mods_source": "none"}
    )

    assert doc["status"] == "error"
    assert doc["detail"] == "blob ilegible: DecodeError"


def test_p2_6_a_cmdline_parser_failure_falls_back_to_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = make_server(tmp_path)
    cfg = agent_cfg(tmp_path, server_dir=server, players_db=None)
    cfg.dayz.mods = ("@A",)

    def boom(*args, **kwargs):
        raise RuntimeError("línea de comandos mal formada")

    monkeypatch.setattr(invdb, "mods_from_process", boom)

    mods, source = invdb.resolve_mods(cfg, cmdline_reader=lambda: ['"x/DayZServer_x64.exe" -mod=@A'])
    assert source == "config"
    assert [mod.name for mod in mods] == ["@A"]
