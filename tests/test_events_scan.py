"""Que buscar por trozos dé lo mismo que mirar las líneas una a una, y que se corte y se cuente como debe."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import random
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

import pytest
from fastapi.concurrency import run_in_threadpool

from sgpanel import audit, scan, turns
from sgpanel.central import store as store_module
from sgpanel.central.letters import plain
from sgpanel.central.store import encode_before
from sgpanel.identity import steam64_to_uid
from sgpanel.sources.serverlog import CATEGORIES

from .central_helpers import OTHER, PLAYER, T0, central_client, make_central_config, principal, wait_until
from .test_turns import Asked
from .test_v22_server_events_search import SERVER, _plans, _publish, _store, cursors, fetch, item

SERVERS, SIZES = ("nexo-1", "nexo-2", "corto"), (1250, 1246, 4)
NOMBRES = ("Íris", "ÍRIS", "Ñete", "ÑETE", "Kapitán", "KAPITÁN", "Groß", "Ana")
NOMBRES += tuple(unicodedata.normalize("NFD", name) for name in ("Íris", "Ñete", "Kapitán"))
TEXTOS = (
    "se conectó al servidor", "cogió Rifle del suelo", "murió a manos de Ñandú", "ñañá ñoño", "100% de vida",
    "usó arma_rara y 2_x", "gritó ¡ay!", 'dijo "hola" al aire', "ruta C:\\Users\\pepe", "back\\slash y más",
    "Kapitán ganó 50%_x!", "comillas 'simples' y \"dobles\"", "Groß und groß", "se fue sin decir nada",
)
CAMPOS = ("name", "steam64", "text")
NEVER = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n"


def _invent(seed: int) -> list[dict]:
    rnd, places, per_server = random.Random(seed), random.Random(seed + 9000), {}
    for server_id, total in zip(SERVERS, SIZES):
        lines = []
        for number in range(total):
            at = T0 + number // 4 + rnd.choice((0.0, 0.01, 0.125, 0.25, 0.333, 0.5, 0.75, 0.9))
            at = lines[-1]["at"] if number % 7 == 6 else at
            steam64 = rnd.choice((PLAYER, OTHER, "", PLAYER, OTHER))
            uid = rnd.choice((steam64_to_uid(steam64), "", None)) if steam64 else f"uid-{number}"
            cursor = f"{server_id}-{number}"
            payload = item(cursor, at, category=rnd.choice(CATEGORIES), steam64=steam64, uid=uid,
                           name=rnd.choice(NOMBRES), text=rnd.choice(TEXTOS), raw=f"línea {cursor} {rnd.random()}")
            if places.random() < 0.7:  # A pasos de 10 m en un kilómetro, o en cualquier sitio: así hay en el borde justo.
                payload["pos"] = [places.randrange(0, 1000, 10), 10.0 * places.randrange(100)] if places.random() < 0.6 else [
                    round(places.uniform(0, 1000), 1), round(places.uniform(0, 1000), 1)]
            lines.append({"server_id": server_id, "at": at, "payload": payload})
        if server_id == "nexo-1":
            lines[total // 2]["at"] = lines[total // 2]["payload"]["t"] = 2_524_608_000.0
        for _ in range(30 if total > 100 else 1):
            lines.append(lines.pop(rnd.randrange(0, max(1, len(lines) - 60))))
        per_server[server_id] = lines
    return [line for group in itertools.zip_longest(*per_server.values()) for line in group if line is not None]


def _build(store, seed: int) -> list[dict]:
    lines, number = _invent(seed), 0
    for start in range(0, len(lines), 240):
        for server_id in SERVERS:
            batch = [line for line in lines[start:start + 240] if line["server_id"] == server_id]
            if batch:
                _publish(store, [line["payload"] for line in batch], server_id=server_id)
                for line in batch:
                    number += 1
                    line["id"] = number
    assert number == len(lines)
    assert all(store.server_events_count(server_id) == total for server_id, total in zip(SERVERS, SIZES))
    return lines


def _queries(seed: int, lines: list[dict]) -> list[dict]:
    rnd, all_names = random.Random(seed + 5000), sorted({line["payload"]["name"] for line in lines})
    places, out = random.Random(seed + 7000), []
    for index in range(25):
        server_id = SERVERS[index % 3] if index < 3 else rnd.choice(SERVERS)
        own = [line for line in lines if line["server_id"] == server_id]
        q = None
        if rnd.random() < 0.62:
            if rnd.random() < 0.2:
                q = rnd.choice(("no-existe-esto", "zzzz", "qwertyui", "ñ-andú-ñete"))
            else:
                value = rnd.choice(own)["payload"][rnd.choice(("name", "text"))]
                a = rnd.randrange(len(value))
                b = rnd.randint(a + 1, len(value))
                q = rnd.choice((str.upper, str.lower, str.swapcase, plain, str))(value[a:b])
        names = [name for name in all_names if not name.isascii() and plain(q) in plain(name)] if q else []
        categories = list(rnd.sample(CATEGORIES, rnd.randint(1, 3))) if rnd.random() < 0.35 else []
        points = [T0 - 100, *(line["at"] for line in own), 2_524_608_000.0 + 1]
        since, until = (rnd.choice(points) if rnd.random() < 0.45 else None for _ in range(2))
        if since is not None and until is not None and since > until:
            since, until = until, since
        steam64 = rnd.choice((PLAYER, OTHER, "76561190000000009")) if rnd.random() < 0.25 else None
        limit = rnd.choice((1, 2, 3)) if server_id == "corto" else rnd.choice((7, 19, 43, 97, 211, 400))
        near = (places.randrange(-50, 1050, 10), places.randrange(-50, 1050, 10), places.choice((0.5, 10, 50, 130, 400.5, 1e6)))
        out.append({"server_id": server_id, "q": q, "names": names, "categories": categories, "since": since,
                    "until": until, "steam64": steam64, "limit": limit, "near": near if places.random() < 0.4 else None})
    return out


def _matching(lines: list[dict], server_id: str, *, q=None, names=(), categories=(), since=None, until=None, steam64=None,
              near=None):
    selected, needle = set(categories), q.lower() if q else None

    def wanted(line: dict) -> bool:
        event = line["payload"]
        if line["server_id"] != server_id:
            return False
        if since is not None and line["at"] < since or until is not None and line["at"] > until:
            return False
        if selected and event["category"] not in selected or steam64 and event["steam64"] != steam64:
            return False
        if near and (event["pos"] is None or
                     (event["pos"][0] - near[0]) ** 2 + (event["pos"][1] - near[1]) ** 2 > near[2] ** 2):
            return False
        return not (needle is not None and event["name"] not in names
                    and not any(needle in event[field].lower() for field in CAMPOS))

    return sorted((line for line in lines if wanted(line)), key=lambda line: (line["at"], line["id"]), reverse=True)


def _check(store, lines: list[dict], query: dict) -> None:
    options = {key: value for key, value in query.items() if key not in ("server_id", "limit")}
    want = [line["payload"] for line in _matching(lines, query["server_id"], **options)]
    got, before, pages, limit = [], None, 0, query["limit"]
    while True:
        body = store.events(query["server_id"], limit=limit, before=before, **options)
        assert body["matched"] == len(want), query
        assert body["events"] == want[len(got):len(got) + limit], query
        got.extend(body["events"])
        pages, before = pages + 1, body["next_before"]
        if before is None:
            break
        assert pages <= len(want) + 1, query
    assert cursors(got) == cursors(want) and len({event["cursor"] for event in got}) == len(want), query


@pytest.mark.parametrize("seed", range(12))
def test_por_trozos_da_lo_mismo_que_mirar_una_a_una(tmp_path: Path, monkeypatch, seed: int):
    monkeypatch.setattr(store_module, "ALONE_UP_TO", 0)
    store = _store(tmp_path)
    lines = _build(store, seed)
    for query in _queries(seed, lines):
        _check(store, lines, query)


def test_sin_contar_da_lo_mismo_y_solo_calla_matched_cuando_no_se_sabe(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store_module, "ALONE_UP_TO", 0)
    store = _store(tmp_path)
    _publish(store, [item(f"e{n}", T0 + n, category=CATEGORIES[n % len(CATEGORIES)], name="Ana" if n % 2 else "Pepe",
                          text="alfa" if n % 3 else "beta", raw=f"línea {n}") | {"pos": [n % 4, 0]} for n in range(40)])
    before = encode_before(T0 + 20, 21)
    cases = [{"limit": 5, "q": "alfa"}, {"limit": 100, "q": "alfa"}, {"limit": 100, "q": "alfa", "before": before},
             {"limit": 100, "before": before}, {"limit": 5}, {"limit": 5, "near": (0, 0, 9)}, {"limit": 100, "near": (0, 0, 9)}]
    none = False
    for params in cases:
        full, cheap = store.events(SERVER, count=True, **params), store.events(SERVER, count=False, **params)
        assert cheap["events"] == full["events"] and cheap["next_before"] == full["next_before"], params
        filtered = any(params.get(key) for key in ("q", "steam64", "categories", "near"))
        if cheap["matched"] is None:
            none = True
            assert filtered and (params.get("before") is not None or full["next_before"] is not None), params
        else:
            assert cheap["matched"] == full["matched"], params
        if not filtered or params.get("before") is None and full["next_before"] is None:
            assert cheap["matched"] == full["matched"], params
    assert none


def test_solo_contar_no_pide_ninguna_pagina(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store_module, "ALONE_UP_TO", 0)
    store = _store(tmp_path)
    _publish(store, [item(f"e{n}", T0 + n, name="Ana", text="alfa" if n % 2 else "beta", raw=f"línea {n}")
                     for n in range(30)])
    alfa, todos = store.events(SERVER, q="alfa", limit=0), store.events(SERVER, limit=0)
    assert (alfa["events"], alfa["next_before"], alfa["matched"]) == ([], None, 15)
    assert (todos["events"], todos["next_before"], todos["matched"]) == ([], None, 30)
    assert _plans(store, monkeypatch, "SELECT payload", q="alfa", limit=0) == []
    assert _plans(store, monkeypatch, "SELECT payload", limit=0) == []
    only_count = "COUNT(*) AS total FROM server_events INDEXED BY idx_server_events_at"
    assert _plans(store, monkeypatch, only_count, q="alfa", limit=0)


def test_la_ruta_con_count_cero_devuelve_matched_null_y_un_count_invalido_es_422(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("map.view")) as client:
        _publish(client.app.state.central.store, [
            item(f"r{n}", T0 + n, name="Ana", text="alfa" if n < 6 else "beta", raw=f"línea {n}") for n in range(10)])
        sin = fetch(client, q="alfa", limit=2, count=0)
        assert sin.status_code == 200 and len(sin.json()["events"]) == 2 and sin.json()["matched"] is None
        con = fetch(client, q="alfa", limit=2, count=1)
        assert con.status_code == 200 and con.json()["matched"] == 6
        assert fetch(client, q="alfa", limit=2).json()["matched"] == 6
        assert [fetch(client, q="alfa", count=bad).status_code for bad in ("quizá", "2")] == [422, 422]


def test_la_ruta_filtra_por_coordenadas_y_radio(tmp_path: Path):
    """Dentro del círculo, borde incluido, y con lo demás. Con un dato de menos o que no vale, 400: ignorarlo enseñaría otra cosa."""
    places = {"centro": [7500.0, 8200.5], "borde": [7530, 8240.5], "esquina": [7540.0, 8240.5], "lejos": [7560.0, 8200.5],
              "sin": None}
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("map.view")) as client:
        _publish(client.app.state.central.store, [
            item(name, T0 + n, name="Ana", steam64=PLAYER, uid=steam64_to_uid(PLAYER), category="item" if n % 2 else "hit",
                 text=f"evento {name}", raw=f"línea {name}") | {"pos": pos} for n, (name, pos) in enumerate(places.items())])

        def seen(**params) -> list[str]:
            answer = fetch(client, **params)
            assert answer.status_code == 200, answer.text
            assert answer.json()["matched"] == len(answer.json()["events"])
            return cursors(answer.json()["events"])

        here = {"x": 7500, "z": 8200.5}
        assert seen(**here, radius=50) == ["borde", "centro"]
        assert seen(**here, radius=49.9) == ["centro"]
        assert seen(**here, radius=1e9) == ["lejos", "esquina", "borde", "centro"]
        assert seen(x=0, z=0, radius=100) == []
        assert seen(**here, radius=50, q="EVENTO b") == seen(**here, radius=50, categories="item") == ["borde"]
        assert seen(**here, radius=50, steam64=PLAYER, until=T0) == ["centro"]
        assert len(seen()) == 5
        for bad in ({"x": 7500}, here, {"radius": 50}, here | {"radius": 0}, here | {"radius": -5}, here | {"radius": "nan"},
                    {"x": "inf", "z": 1, "radius": 50}):
            answer = fetch(client, **bad)
            assert answer.status_code == 400 and answer.json()["ok"] is False and answer.json()["error"], bad
        assert fetch(client, **here, radius="cerca").status_code == 422


def test_cada_trozo_usa_el_indice_que_le_toca(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store_module, "ALONE_UP_TO", 0)
    store = _store(tmp_path)
    _publish(store, [item(f"c{n}", T0 + n, steam64=PLAYER, uid=steam64_to_uid(PLAYER), text=f"nail {n}",
                          raw=f"línea {n}") | {"pos": [n, n]} for n in range(20)])
    combinations = [
        {name: value for name, value in zip(("steam64", "q", "categories", "since", "before", "near"), values) if value is not None}
        for values in itertools.product((None, PLAYER), (None, "nail"), (None, ["item", "connection"]), (None, T0 - 9),
                                        (None, encode_before(T0 + 9, 9)), (None, (5, 5, 9)))
    ]
    for filters in combinations:
        plans = _plans(store, monkeypatch, "INDEXED BY", **filters)
        assert plans, filters
        for plan in plans:
            assert "idx_server_events_uid (server_id=?)" not in plan and "SCAN server_events" not in plan, (filters, plan)
        if "steam64" in filters:
            found = _plans(store, monkeypatch, "'$.steam64') = ?", **filters)
            assert found and all("idx_server_events_uid (server_id=? AND <expr>=?" in plan for plan in found), filters
            assert not any("idx_server_events_at" in plan for plan in found), (filters, found)
    for wide in ({"q": "nail"}, {"near": (5, 5, 9)}):
        parts = _plans(store, monkeypatch, "SELECT payload", **wide)
        assert len(parts) > 1 and all("idx_server_events_at" in plan for plan in parts), (wide, parts)


def _db(tmp_path: Path) -> Path:
    return _store(tmp_path).db_path


def test_by_parts_cortado_antes_de_empezar_no_mira_nada(tmp_path: Path):
    stop, seen = scan.Stop(), []
    stop.interrupt()
    with pytest.raises(scan.Stopped):
        scan.by_parts(_db(tmp_path), [1, 2], lambda conn, part: seen.append(part), stop)
    assert seen == []


def test_by_parts_cortado_con_todos_en_marcha_tarda_poco_y_deja_los_hilos_libres(tmp_path: Path):
    db, parts, ready = _db(tmp_path), list(range(scan.THREADS)), threading.Barrier(scan.THREADS)
    all_in, stop, outcome = threading.Event(), scan.Stop(), {}

    def look(conn, part):
        ready.wait(5)
        all_in.set()
        conn.execute(NEVER)

    def run():
        try:
            scan.by_parts(db, parts, look, stop)
        except BaseException as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        assert all_in.wait(5)
    finally:
        stop.interrupt()
    worker.join(5)
    assert not worker.is_alive() and isinstance(outcome.get("error"), scan.Stopped)
    begin = time.perf_counter()
    assert scan.by_parts(db, parts, lambda conn, part: part * 3, scan.Stop()) == [part * 3 for part in parts]
    assert time.perf_counter() - begin < 5


def test_by_parts_con_basta_el_primero_no_espera_a_los_demas_y_los_libera(tmp_path: Path):
    db = _db(tmp_path)
    parts = ["primero"] + [f"otro{n}" for n in range(max(1, scan.THREADS - 1))]
    other_in, active, done = threading.Event(), [], []

    def look(conn, part):
        if part == "primero":
            assert scan.THREADS == 1 or other_in.wait(5)
            return "primero"
        active.append(part)
        other_in.set()
        try:
            conn.execute(NEVER)
        finally:
            done.append(part)

    begin = time.perf_counter()
    assert scan.by_parts(db, parts, look, scan.Stop(), lambda found: bool(found)) == ["primero"]
    assert time.perf_counter() - begin < 5
    assert wait_until(lambda: len(done) == len(active), 5)
    begin = time.perf_counter()
    assert scan.by_parts(db, ["a", "b"], lambda conn, part: part.upper(), scan.Stop()) == ["A", "B"]
    assert time.perf_counter() - begin < 5


@pytest.mark.parametrize("parts", [["a"], ["a", "b"]])
def test_by_parts_un_error_de_sql_sale_tal_cual_no_como_cortado(tmp_path: Path, parts):
    def broken(conn, part):
        return conn.execute("SELECT * FROM tabla_que_no_existe").fetchall()

    with pytest.raises(sqlite3.OperationalError, match="no such table") as caught:
        scan.by_parts(_db(tmp_path), parts, broken, scan.Stop())
    assert type(caught.value) is sqlite3.OperationalError


def test_by_parts_devuelve_las_conexiones_sin_mmap(tmp_path: Path):
    db, seen = _db(tmp_path), []

    def look(conn, part):
        seen.append(conn.execute("PRAGMA mmap_size").fetchone()[0])
        return part

    assert scan.by_parts(db, [1, 2], look, scan.Stop()) == [1, 2]
    assert seen and all(size > 0 for size in seen)
    with contextlib.closing(audit.connect(db)) as conn:
        assert conn.execute("PRAGMA mmap_size").fetchone()[0] == 0


def test_until_gone_si_el_cliente_se_va_corta_la_consulta_y_devuelve_none(tmp_path: Path):
    db, started, finished, seen = _db(tmp_path), threading.Event(), threading.Event(), []

    def look(stop):
        conn = audit.connect(db)
        try:
            with stop.watch(conn):
                started.set()
                conn.execute(NEVER)
        except BaseException as exc:
            seen.append(type(exc))
            raise
        finally:
            conn.close()
            finished.set()

    async def midway():
        asked = Asked()
        search = asyncio.create_task(turns.until_gone(asked, look))
        assert await asyncio.to_thread(started.wait, 5)
        asked.gone.set()
        return await asyncio.wait_for(search, 5)

    assert asyncio.run(midway()) is None
    assert seen == [scan.Stopped] and finished.wait(5)
    assert asyncio.run(turns.until_gone(Asked(), lambda stop: "listo")) == "listo"


def test_until_gone_deja_pasar_el_error_de_la_funcion():
    def broken(stop):
        raise ValueError("roto")

    with pytest.raises(ValueError, match="roto"):
        asyncio.run(turns.until_gone(Asked(), broken))


def test_un_corte_que_llega_antes_de_que_la_consulta_empiece_tambien_la_corta(tmp_path: Path):
    stop = scan.Stop()

    def look(conn, part):
        stop.interrupt()
        conn.execute(NEVER)

    search = threading.Thread(target=lambda: pytest.raises(scan.Stopped, scan.by_parts, _db(tmp_path), [1], look, stop), daemon=True)
    search.start()
    search.join(5)
    assert not search.is_alive()


def test_una_busqueda_no_espera_a_los_hilos_ocupados_con_la_de_otro(tmp_path: Path):
    db, others, busy, found = _db(tmp_path), scan.Stop(), threading.Semaphore(0), []

    def endless(conn, part):
        busy.release()
        conn.execute(NEVER)

    def of_another():
        with contextlib.suppress(scan.Stopped):
            scan.by_parts(db, range(scan.THREADS * 3), endless, others)

    def mine():
        found.extend(scan.by_parts(db, ["a", "b"], lambda conn, part: part.upper(), scan.Stop()))

    threads = [threading.Thread(target=search, daemon=True) for search in (of_another, mine)]
    threads[0].start()
    try:
        assert all(busy.acquire(timeout=5) for _ in range(scan.THREADS))
        threads[1].start()
        threads[1].join(5)
        assert found == ["A", "B"]
    finally:
        others.interrupt()
    threads[0].join(5)
    assert not threads[0].is_alive()


def test_muchas_busquedas_a_la_vez_dejan_hilos_a_las_demas_rutas():
    done = threading.Event()

    async def main():
        searches = [asyncio.create_task(turns.until_gone(Asked(), lambda stop: done.wait(10))) for _ in range(60)]
        await asyncio.sleep(0.2)
        try:
            return await asyncio.wait_for(run_in_threadpool(lambda: "contesta"), 3)
        finally:
            done.set()
            await asyncio.gather(*searches)

    assert asyncio.run(main()) == "contesta"


def test_una_busqueda_que_nadie_espera_no_llega_a_salir_de_la_cola():
    done, started = threading.Event(), []

    async def main():
        ahead = [asyncio.create_task(turns.until_gone(Asked(), lambda stop: done.wait(10))) for _ in range(60)]
        await asyncio.sleep(0.2)
        asked = Asked()
        waiting = asyncio.create_task(turns.until_gone(asked, started.append))
        await asyncio.sleep(0.1)
        asked.gone.set()
        try:
            return await asyncio.wait_for(waiting, 3)
        finally:
            done.set()
            await asyncio.gather(*ahead)

    assert asyncio.run(main()) is None and started == []


def test_un_nombre_con_comillas_y_tildes_se_encuentra(tmp_path: Path):
    # Guardado, el nombre lleva una barra delante de la comilla: «ca??t» casa con él tal cual, pero no con la línea.
    store, name = _store(tmp_path), 'Ca"st ś Caßt'
    _publish(store, [item("e1", T0, name=name)])
    assert store.events(SERVER, q="casst", names=[name])["matched"] == 1


def test_buscar_justo_cuando_la_purga_lo_ha_borrado_todo(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store_module, "ALONE_UP_TO", 0)
    store = _store(tmp_path)
    _publish(store, [item("e1", T0)])
    assert store.events(SERVER, q="nada")["matched"] == 0
    with contextlib.closing(audit.connect(store.db_path)) as conn, conn:
        conn.execute("DELETE FROM server_events")
    assert store.events(SERVER, q="nada")["matched"] == 0
