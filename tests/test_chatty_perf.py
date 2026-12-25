"""Medidas de rendimiento de Chatty (tests 29-32 del plan base).

Las filas se insertan directamente en la base (sin pasar por el servicio) y se
mide lo que sirve cada ruta: la búsqueda de eventos, los presentes, la alerta y
la purga.
"""

from __future__ import annotations

import json
import random
import threading
import time
from pathlib import Path

from sgpanel import audit
from sgpanel.central import config as central_config
from sgpanel.central.chatty import ChattyStore, normalize_exact
from sgpanel.central.chatty_match import (
    build_matcher,
    build_player_names,
    evaluate_alert,
    find_matches,
)

from .central_helpers import make_central_config

T0 = 1_800_000_000.0


def _store(tmp_path: Path) -> tuple[ChattyStore, object]:
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    spec = central_config.load(cfg)
    central_config.load(cfg)
    store = ChattyStore(cfg.db_path, spec.chatty, clock=lambda: T0)
    return store, cfg


def _bulk_events(store: ChattyStore, channel_ids: list[int], total: int) -> int:
    conn = audit.connect(store.db_path)
    rows = []
    expected = 0
    for index in range(total):
        channel_id = channel_ids[index % len(channel_ids)]
        name = f"jugador{index}"
        text = "pepe aparece por aquí" if index % 100 == 0 else "una línea cualquiera"
        if "pepe" in name or "pepe" in text:
            expected += 1
        rows.append(
            (
                channel_id,
                T0 - (total - index),
                "message",
                f"user{index % 5000}",
                "",
                name,
                text,
                json.dumps({"msg_id": f"m{index}"}, separators=(",", ":")),
                "irc",
                f"irc:m{index}",
            )
        )
    conn.executemany(
        "INSERT INTO chatty_events "
        "(channel_id, at, kind, user_login, user_id, user_name, text, extra, source, dedup) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()
    return expected


def test_la_lista_de_canales_no_mira_los_mensajes(tmp_path: Path):
    """El vigía la pide cada segundo: con un millón de mensajes guardados eran 0,12 s cada vez."""
    store, _cfg = _store(tmp_path)
    store.add_channel(login="canal_0")
    conn = audit.connect(store.db_path)
    conn.execute("DROP TABLE chatty_events")
    conn.commit()
    conn.close()
    assert [channel["login"] for channel in store.channels(enabled_only=True)] == ["canal_0"]


# -- 29. búsqueda de eventos ------------------------------------------------


def test_busqueda_con_q_sobre_300000_eventos_bajo_un_segundo(tmp_path: Path):
    store, _cfg = _store(tmp_path)
    channels = [store.add_channel(login=f"canal_{index:02d}")["id"] for index in range(20)]
    expected = _bulk_events(store, channels, 300_000)
    assert expected > 0
    best = None
    body = None
    for _ in range(3):
        start = time.perf_counter()
        body = store.events(q="pepe", kinds=["message"], limit=200)
        elapsed = time.perf_counter() - start
        best = elapsed if best is None else min(best, elapsed)
    assert body is not None
    assert len(body["events"]) == 200
    assert body["matched"] == expected
    assert body["next_before"] is not None
    assert best < 1.0, f"la búsqueda tardó {best * 1000:.0f} ms (tope 1000 ms)"
    print(f"\nq + kinds + página de 200 sobre 300 000 eventos: {best * 1000:.0f} ms")


# -- 30. presentes -----------------------------------------------------------


def test_presentes_de_un_canal_de_5000_bajo_200_ms(tmp_path: Path):
    store, _cfg = _store(tmp_path)
    channel = store.add_channel(login="canal_demo")["id"]
    other = store.add_channel(login="otro_canal")["id"]
    conn = audit.connect(store.db_path)
    rows = []
    for index in range(50_000):
        channel_id = channel if index < 5_000 else other
        login = f"viewer{index:05d}"
        rows.append(
            (
                channel_id,
                login,
                "",
                login,
                normalize_exact(login),
                T0 - 100,
                T0,
                None,
                "irc",
                None,
            )
        )
    conn.executemany(
        "INSERT OR IGNORE INTO chatty_presence "
        "(channel_id, user_login, user_id, user_name, name_norm, first_seen, last_seen, "
        " left_at, sources, live_at_start) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()
    best = None
    for _ in range(3):
        start = time.perf_counter()
        viewers, total = store.present(channel, limit=500)
        elapsed = time.perf_counter() - start
        best = elapsed if best is None else min(best, elapsed)
    assert total == 5_000 and len(viewers) == 500
    assert best < 0.2, f"present tardó {best * 1000:.0f} ms (tope 200 ms)"
    print(f"\npresent de 5 000 de 50 000 presencias: {best * 1000:.0f} ms")


# -- 31. alerta --------------------------------------------------------------


def test_la_coincidencia_de_20_canales_x_1000_presentes_bajo_un_segundo(tmp_path: Path):
    """El coste del índice: 20 canales × 1000 presentes × 200 jugadores × 4 nombres.

    Se mide la parte algorítmica (los cuatro orígenes de nick y la coincidencia
    aproximada, que es lo que la sección §4.B pone bajo el segundo) y después se
    ejecuta el ciclo completo de la alerta para comprobar que abre las
    incidencias; el ciclo incluye las escrituras en SQLite (una por incidencia).
    """
    store, cfg = _store(tmp_path)
    rng = random.Random(7)
    channels = [store.add_channel(login=f"canal_{index:02d}")["id"] for index in range(20)]
    letters = "abcdefghijklmnopqrstuvwxyz"

    def token(length: int = 10) -> str:
        return "".join(rng.choice(letters) for _ in range(length))

    # 200 jugadores con cuatro nombres cada uno (Steam actual y pasado, DayZ y
    # CFTools), todos distintos: un chat real no tiene 800 nicks casi idénticos
    # entre sí (eso serían 640 000 coincidencias de verdad, no un problema de
    # rendimiento del índice).
    tokens = [token() for _ in range(200)]
    online: dict[str, str] = {}
    names_rows = []
    profiles: dict[str, dict[str, str]] = {}
    for index, base in enumerate(tokens):
        steam64 = f"7656119{index:010d}"
        online[steam64] = "nexo-1"
        profiles[steam64] = {"name": base}
        for source in ("steam", "dayz", "cftools"):
            names_rows.append((steam64, source, token(), base, T0, T0))
    conn = audit.connect(store.db_path)
    try:
        conn.executemany(
            "INSERT OR IGNORE INTO player_name_history "
            "(steam64, source, name, name_norm, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            names_rows,
        )
        presence_rows = []
        for channel_id in channels:
            for position in range(1000):
                # Uno por canal tiene un nick casi calcado a un jugador (el caso
                # que la alerta tiene que encontrar); el resto, ruido.
                if position == 0:
                    login = tokens[channel_id % len(tokens)][:-1]
                else:
                    login = token(9 + position % 3)
                presence_rows.append(
                    (
                        channel_id,
                        login,
                        "",
                        login,
                        normalize_exact(login),
                        T0 - 60,
                        T0,
                        None,
                        "irc",
                        None,
                    )
                )
        conn.executemany(
            "INSERT OR IGNORE INTO chatty_presence "
            "(channel_id, user_login, user_id, user_name, name_norm, first_seen, last_seen, "
            " left_at, sources, live_at_start) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            presence_rows,
        )
        conn.commit()
    finally:
        conn.close()

    spec = central_config.load(cfg).chatty
    names = build_player_names(store, online, steam_profiles=profiles, dayz={})
    matcher = build_matcher(
        names,
        threshold=float(spec.match_threshold),
        min_name_length=int(spec.min_name_length),
        ignore_names=spec.ignore_names,
    )
    by_channel: dict[int, list[dict]] = {}
    for row in store.open_presences():
        by_channel.setdefault(int(row["channel_id"]), []).append(row)
    best = None
    total = 0
    for _ in range(3):
        start = time.perf_counter()
        total = 0
        for channel_id in channels:
            total += len(
                find_matches(
                    names,
                    by_channel[channel_id],
                    threshold=float(spec.match_threshold),
                    min_name_length=int(spec.min_name_length),
                    ignore_names=spec.ignore_names,
                    matcher=matcher,
                )
            )
        elapsed = time.perf_counter() - start
        best = elapsed if best is None else min(best, elapsed)
    assert total == 20
    assert best < 1.0, f"la coincidencia tardó {best * 1000:.0f} ms (tope 1000 ms)"
    # Y el ciclo completo abre las incidencias (aquí sí hay escrituras). Cada
    # canal tiene su streamer conectado en el mismo servidor que los jugadores:
    # sin él la coincidencia sería `possible` (silenciosa), no `sniping`.
    for index, channel_id in enumerate(channels):
        streamer = f"7656119{9000000000 + index:010d}"
        store.set_streamer_steam64(channel_id, streamer)
        online[streamer] = "nexo-1"
    full_start = time.perf_counter()
    summary = evaluate_alert(
        cfg,
        spec,
        store,
        now=T0,
        online=online,
        steam_profiles=profiles,
        dayz={},
        live_of=lambda _cid: True,
        mode_of=lambda _cid: "irc",
    )
    full_elapsed = time.perf_counter() - full_start
    assert summary["matches"] == 20
    print(
        f"\ncoincidencia 20 canales x 1000 presentes x 200 jugadores x 4 nombres: "
        f"{best * 1000:.0f} ms; ciclo completo (con escrituras): {full_elapsed * 1000:.0f} ms"
    )


# -- 32. purga ---------------------------------------------------------------


def test_la_purga_por_lotes_no_bloquea_una_lectura(tmp_path: Path):
    store, _cfg = _store(tmp_path)
    channels = [store.add_channel(login=f"canal_{index}")["id"] for index in range(4)]
    _bulk_events(store, channels, 300_000)
    conn = audit.connect(store.db_path)
    try:
        total = int(conn.execute("SELECT COUNT(*) AS n FROM chatty_events").fetchone()["n"])
    finally:
        conn.close()
    assert total == 300_000
    stop = threading.Event()
    latencies: list[float] = []

    def reader() -> None:
        while not stop.is_set():
            start = time.perf_counter()
            # Una lectura con filtro de canal (como la de la vista): su `matched`
            # usa `idx_chatty_events_chan_at`. Sin filtro, `matched` es un
            # COUNT(*) de la tabla entera y lo que se mediría no es el bloqueo
            # de la purga sino el coste de contar 300 000 filas.
            store.events(channel_ids=[channels[0]], limit=50)
            latencies.append(time.perf_counter() - start)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        start = time.perf_counter()
        counts = store.purge(now=T0 + 40 * 86400)
        purge_elapsed = time.perf_counter() - start
    finally:
        stop.set()
        thread.join(timeout=5)
    assert counts["events"] == 300_000
    assert latencies, "el lector no llegó a medir nada"
    # La base va en WAL: un lector no espera al escritor. Lo que se mide aquí es
    # cuánto tarda una lectura mientras la purga commitea 30 lotes, y en esta
    # máquina (disco lento, con el resto de la suite) el peor caso se ha visto
    # entre 0,2 y 1,3 s. El tope es 2 s: por encima sí sería un bloqueo.
    assert max(latencies) < 2.0, f"una lectura esperó {max(latencies) * 1000:.0f} ms"
    print(
        f"\npurga de 300 000 filas: {purge_elapsed * 1000:.0f} ms; "
        f"lectura concurrente peor: {max(latencies) * 1000:.0f} ms "
        f"(mediana {sorted(latencies)[len(latencies) // 2] * 1000:.0f} ms)"
    )


def test_la_purga_usa_una_sola_conexion_para_toda_la_pasada(tmp_path: Path, monkeypatch):
    """La purga usa una única conexión propia para toda la pasada (un commit
    por lote), no una por lote ni las del almacén."""
    store, _cfg = _store(tmp_path)
    channel = store.add_channel(login="canal_0")["id"]
    _bulk_events(store, [channel], 3 * 10_000 + 7)
    opened: list[str] = []
    real_connect = audit.connect

    def counting_connect(path):
        opened.append(str(path))
        return real_connect(path)

    monkeypatch.setattr(audit, "connect", counting_connect)
    counts = store.purge(now=T0 + 40 * 86400)
    assert counts["events"] == 3 * 10_000 + 7
    assert len(opened) == 1, f"la purga abrió {len(opened)} conexiones"


def test_las_lecturas_no_cierran_conexiones_mientras_corre_la_purga(tmp_path: Path, monkeypatch):
    """Medido en el runner de Windows de CI: cerrar una conexión SQLite mientras
    otra hace el checkpoint del WAL espera a que acabe (3-23 s en ese disco).
    Las lecturas del almacén reutilizan conexiones: tras la primera, no abren
    ni cierran ninguna."""
    import sqlite3 as _sqlite3

    store, _cfg = _store(tmp_path)
    channel = store.add_channel(login="canal_0")["id"]
    store.events(channel_ids=[channel], limit=50)
    opened: list[int] = []
    real = _sqlite3.connect

    def counting(*args, **kwargs):
        opened.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(_sqlite3, "connect", counting)
    for _ in range(20):
        store.events(channel_ids=[channel], limit=50)
        store.channels()
    assert opened == [], f"las lecturas abrieron {len(opened)} conexiones nuevas"
    store.close()
