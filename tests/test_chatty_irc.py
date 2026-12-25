"""Parser, login, ritmo de JOIN, backoff y deduplicación de IRC (tests 1-5).

Todo con el `FakeIrc` de `tests/chatty_helpers.py`: sin red y sin dormir.
"""

from __future__ import annotations

import random
import sqlite3
import threading
from collections import deque
from pathlib import Path

from sgpanel.central import config as central_config
from sgpanel.central.chatty import ChattyStore
from sgpanel.central.chatty_capture import (
    BACKOFF_STEPS,
    JOIN_MIN_INTERVAL,
    JOIN_WINDOW,
    JOIN_WINDOW_MAX,
    ChattyService,
    parse_irc_line,
)
from sgpanel.central.chatty_twitch import ChattyAccounts

from .central_helpers import make_central_config
from .chatty_helpers import Clock, FakeIrc, irc_factory, join, names, notice, part, privmsg


def _service(tmp_path: Path, *, enabled: bool = True, instances: list[FakeIrc] | None = None):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": enabled}})
    spec = central_config.load(cfg)
    clock = Clock()
    store = ChattyStore(cfg.db_path, spec.chatty, clock=clock)
    accounts = ChattyAccounts(cfg.db_path, spec.chatty, store, env={}, clock=clock)
    service = ChattyService(
        cfg,
        spec,
        store,
        accounts,
        clock=clock,
        irc_factory=irc_factory(instances),
        rng=random.Random(7),
    )
    service._refresh_channels()
    return service, store, clock


# -- 1. parser ---------------------------------------------------------------


def test_parser_privmsg_con_tags_y_escapes():
    line = (
        "@badge-info=;display-name=Sr\\sGato;id=abc-123;login=srgato;user-id=42 "
        ":srgato!srgato@srgato.tmi.twitch.tv PRIVMSG #canal_demo :hola mundo"
    )
    doc = parse_irc_line(line)
    assert doc is not None
    assert doc["command"] == "PRIVMSG"
    assert doc["tags"]["display-name"] == "Sr Gato"
    assert doc["tags"]["id"] == "abc-123"
    assert doc["channel"] == "canal_demo"
    assert doc["login"] == "srgato"
    assert doc["text"] == "hola mundo"


def test_parser_join_part_y_ping():
    doc = parse_irc_line(join("canal_demo", "srgato"))
    assert doc is not None and doc["command"] == "JOIN" and doc["login"] == "srgato"
    doc = parse_irc_line(part("canal_demo", "srgato"))
    assert doc is not None and doc["command"] == "PART"
    doc = parse_irc_line("PING :tmi.twitch.tv")
    assert doc is not None and doc["command"] == "PING"


def test_parser_353_y_366():
    lines = names("canal_demo", ["a", "b", "c"])
    doc = parse_irc_line(lines[0])
    assert doc is not None and doc["command"] == "353"
    assert doc["params"][-1].split() == ["a", "b", "c"]
    doc = parse_irc_line(lines[1])
    assert doc is not None and doc["command"] == "366"


def test_parser_usernotice_y_clearchat():
    doc = parse_irc_line(
        "@login=ana;display-name=Ana;msg-id=resub;msg-param-cumulative-months=7 "
        ":tmi.twitch.tv USERNOTICE #canal_demo :mes 7"
    )
    assert doc is not None
    assert doc["command"] == "USERNOTICE"
    assert doc["tags"]["msg-id"] == "resub"
    doc = parse_irc_line(
        "@ban-duration=600 :tmi.twitch.tv CLEARCHAT #canal_demo :troll"
    )
    assert doc is not None and doc["tags"]["ban-duration"] == "600"


# -- 2. login anónimo y autenticado -----------------------------------------


def test_login_anonimo_usa_justinfan_y_cap_exacto(tmp_path: Path):
    service, _store, clock = _service(tmp_path)
    instances: list[FakeIrc] = []
    service._irc_factory = irc_factory(instances)
    service._connect(clock())
    fake = instances[0]
    assert "CAP REQ :twitch.tv/membership twitch.tv/tags twitch.tv/commands" in fake.sent
    nick = [line for line in fake.sent if line.startswith("NICK ")]
    assert len(nick) == 1 and nick[0].startswith("NICK justinfan")
    assert not [line for line in fake.sent if line.startswith("PASS ")]


def test_login_autenticado_con_pase_oauth(tmp_path: Path):
    from cryptography.fernet import Fernet

    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    spec = central_config.load(cfg)
    clock = Clock()
    store = ChattyStore(cfg.db_path, spec.chatty, clock=clock)
    key = Fernet.generate_key().decode()
    accounts = ChattyAccounts(
        cfg.db_path,
        spec.chatty,
        store,
        env={"SGPANEL_TWITCH_CLIENT_ID": "cid", "SGPANEL_CHATTY_KEY": key},
        clock=clock,
    )
    accounts._write_tokens(
        user_id="77",
        login="cuenta_bot",
        display_name="CuentaBot",
        scopes="chat:read moderator:read:chatters user:read:moderated_channels",
        access="access-token",
        refresh="refresh-token",
        expires_at=clock() + 3600,
        validated_at=clock(),
        now=clock(),
    )
    instances: list[FakeIrc] = []
    service = ChattyService(
        cfg,
        spec,
        store,
        accounts,
        clock=clock,
        irc_factory=irc_factory(instances),
        rng=random.Random(7),
    )
    service._refresh_channels()
    service._connect(clock())
    fake = instances[0]
    assert "PASS oauth:access-token" in fake.sent
    assert "NICK cuenta_bot" in fake.sent


# -- 3. ritmo de JOIN --------------------------------------------------------


def test_ritmo_de_join_no_pasa_de_20_en_10_segundos(tmp_path: Path):
    service, store, clock = _service(tmp_path)
    for index in range(30):
        store.add_channel(login=f"canal_{index:02d}")
    service._refresh_channels()
    fake = FakeIrc()
    fake.connected = True
    service._irc = fake
    service._join_queue = deque(store.channel_by_login(f"canal_{index:02d}")["login"] for index in range(30))
    moment = clock()
    for _ in range(400):  # 40 s en pasos de 0,1 s
        service._pump_joins(moment)
        moment += 0.1
    joins = [line for line in fake.sent if line.startswith("JOIN ")]
    assert len(joins) == 30
    # Ninguna ventana de 10 s con más de 20 JOIN: con 0,6 s entre JOINs salen 17.
    stamps: list[float] = []
    moment = clock()
    for _ in range(30):
        stamps.append(moment)
        moment += JOIN_MIN_INTERVAL
    for index, stamp in enumerate(stamps):
        in_window = [item for item in stamps if stamp <= item < stamp + JOIN_WINDOW]
        assert len(in_window) <= JOIN_WINDOW_MAX


# -- 4. backoff --------------------------------------------------------------


def test_backoff_sigue_los_pasos_con_jitter(tmp_path: Path):
    service, _store, _clock = _service(tmp_path)
    service._rng = random.Random(11)
    service._backoff_index = 0
    delays = []
    for _ in range(len(BACKOFF_STEPS) + 3):
        base = BACKOFF_STEPS[min(service._backoff_index, len(BACKOFF_STEPS) - 1)]
        delay = service.backoff_delay()
        assert base * 0.8 <= delay <= base * 1.2
        delays.append(delay)
    assert delays[0] < delays[1] < delays[2]
    assert max(delays) <= 300 * 1.2


def test_backoff_vuelve_a_cero_tras_60_segundos_estables(tmp_path: Path):
    service, _store, clock = _service(tmp_path)
    instances: list[FakeIrc] = []
    service._irc_factory = irc_factory(instances)
    service._connect(clock())
    service._backoff_index = 4
    service._connected_at = clock()
    service._irc_step(clock() + 61.0)
    assert service._backoff_index == 0


def test_reconnect_no_espera(tmp_path: Path):
    service, _store, clock = _service(tmp_path)
    instances: list[FakeIrc] = []
    service._irc_factory = irc_factory(instances)
    service._connect(clock())
    service._backoff_index = 3
    moment = clock() + 5
    service.handle_line(":tmi.twitch.tv RECONNECT", moment)
    assert service._irc is None
    assert service._next_connect == moment


def test_reconnect_en_marcha_no_pierde_mensajes_ni_falla(tmp_path: Path):
    service, store, clock = _service(tmp_path)
    store.add_channel(login="canal_demo")
    service._refresh_channels()
    instances: list[FakeIrc] = []
    service._irc_factory = irc_factory(instances)
    service._connect(clock())
    instances[0].feed(
        privmsg("canal_demo", "ana", "antes", msg_id="m-1"),
        ":tmi.twitch.tv RECONNECT",
        privmsg("canal_demo", "bea", "después", msg_id="m-2"),
    )
    service._irc_step(clock())
    service.flush(clock())
    assert sorted(row["text"] for row in store.events()["events"]) == ["antes", "después"]
    service._irc_step(clock())
    assert len(instances) == 2 and service._irc is instances[1]


def test_un_canal_nuevo_no_sale_sin_conexion(tmp_path: Path):
    service, store, clock = _service(tmp_path)
    service._irc_factory = irc_factory([])
    service._started = True
    service._connect(clock())
    channel = store.add_channel(login="canal_demo")["id"]
    service.refresh()
    assert service.channel_status(channel)["connected"] is True
    assert service.mode_of(channel) == "irc"


def test_un_canal_que_se_quita_deja_la_sala_y_si_vuelve_empieza_de_cero(tmp_path: Path):
    service, store, clock = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")["id"]
    service._refresh_channels()
    instances: list[FakeIrc] = []
    service._irc_factory = irc_factory(instances)
    service._started = True
    service._connect(clock())
    service._rt(channel)["chat_only"] = True

    store.remove_channel(channel, now=clock())
    service.refresh()
    service._pump_joins(clock())
    assert [line for line in instances[0].sent if "#canal_demo" in line] == ["PART #canal_demo"]

    assert store.add_channel(login="canal_demo")["id"] == channel
    service.refresh()
    service._pump_joins(clock())
    assert instances[0].sent[-1] == "JOIN #canal_demo"
    assert service.mode_of(channel) == "irc"


def test_ping_contesta_pong(tmp_path: Path):
    service, _store, clock = _service(tmp_path)
    instances: list[FakeIrc] = []
    service._irc_factory = irc_factory(instances)
    service._connect(clock())
    service.handle_line("PING :tmi.twitch.tv", clock())
    assert "PONG :tmi.twitch.tv" in instances[0].sent


# -- 5. deduplicación --------------------------------------------------------


def test_el_mismo_id_de_mensaje_no_duplica(tmp_path: Path):
    service, store, clock = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    line = privmsg("canal_demo", "ana", "hola", msg_id="msg-1", display="Ana")
    moment = clock()
    service.handle_line(line, moment)
    service.handle_line(line, moment)
    service.flush(moment)
    body = store.events(channel_ids=[channel["id"]])
    assert body["matched"] == 1
    assert body["events"][0]["kind"] == "message"
    assert body["events"][0]["user"]["login"] == "ana"


def test_eventos_de_presencia_y_subs(tmp_path: Path):
    service, store, clock = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    moment = clock()
    service.handle_line(join("canal_demo", "ana"), moment)
    service.handle_line(part("canal_demo", "ana"), moment + 1)
    service.handle_line(
        notice("canal_demo", "bea", "sub", **{"cumulative-months": "3", "sub-plan": "1000"}),
        moment + 2,
    )
    service.handle_line(
        notice("canal_demo", "ceci", "raid", viewerCount="42"), moment + 3
    )
    service.handle_line(
        "@ban-duration=600 :tmi.twitch.tv CLEARCHAT #canal_demo :troll", moment + 4
    )
    service.handle_line(":tmi.twitch.tv CLEARCHAT #canal_demo :malo", moment + 5)
    service.flush(moment + 6)
    body = store.events(channel_ids=[channel["id"]], limit=100)
    kinds = [event["kind"] for event in body["events"]]
    assert "join" in kinds and "part" in kinds
    assert "sub" in kinds and "raid" in kinds
    assert "timeout" in kinds and "ban" in kinds
    sub = [event for event in body["events"] if event["kind"] == "sub"][0]
    assert sub["extra"]["months"] == 3
    assert sub["extra"]["plan"] == "1000"
    raid = [event for event in body["events"] if event["kind"] == "raid"][0]
    assert raid["extra"]["viewers"] == 42


# -- cola, credenciales e hilo (ronda de arreglos 1) ------------------------


def test_un_fallo_de_sqlite_en_el_volcado_no_pierde_el_lote(tmp_path: Path):
    """`flush()` devuelve el lote a la cola si `add_events` falla una vez."""
    service, store, clock = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    service.handle_line(privmsg("canal_demo", "ana", "hola", msg_id="m-1"), clock())
    original = store.add_events
    calls = {"n": 0}

    def flaky(rows, now=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return original(rows, now=now)

    store.add_events = flaky
    try:
        assert service.flush(clock()) == 0
        # El lote sigue en la cola, no se ha perdido.
        assert len(service._pending) == 1
        assert service.flush(clock()) == 1
    finally:
        store.add_events = original
    body = store.events(channel_ids=[channel["id"]])
    assert body["matched"] == 1
    assert body["events"][0]["user"]["login"] == "ana"


def test_el_lote_reencolado_respeta_el_tope_de_la_cola(tmp_path: Path, monkeypatch):
    """Si el lote recuperado no cabe, se descartan antes los JOIN/PART."""
    service, store, clock = _service(tmp_path)
    store.add_channel(login="canal_demo")
    service._refresh_channels()
    monkeypatch.setattr("sgpanel.central.chatty_capture.MAX_PENDING", 3)
    rows = [
        {"channel_id": 1, "at": clock(), "kind": kind, "dedup": f"d{index}"}
        for index, kind in enumerate(["join", "message", "message", "message", "part"])
    ]
    dropped = service._requeue(rows)
    assert dropped == 2
    assert len(service._pending) == 3
    kinds = [item["kind"] for item in service._pending]
    assert kinds.count("message") == 3


def test_autorizar_una_cuenta_hace_reconectar_y_manda_pass(tmp_path: Path):
    """Conectar una cuenta con `chat:read` reconecta el IRC (generación)."""
    from cryptography.fernet import Fernet

    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    spec = central_config.load(cfg)
    clock = Clock()
    store = ChattyStore(cfg.db_path, spec.chatty, clock=clock)
    key = Fernet.generate_key().decode()
    accounts = ChattyAccounts(
        cfg.db_path,
        spec.chatty,
        store,
        env={"SGPANEL_TWITCH_CLIENT_ID": "cid", "SGPANEL_CHATTY_KEY": key},
        clock=clock,
    )
    instances: list[FakeIrc] = []
    service = ChattyService(
        cfg,
        spec,
        store,
        accounts,
        clock=clock,
        irc_factory=irc_factory(instances),
        rng=random.Random(7),
    )
    store.add_channel(login="canal_demo")
    service._refresh_channels()
    service._connect(clock())
    first = instances[0]
    assert any(line.startswith("NICK justinfan") for line in first.sent)
    assert not [line for line in first.sent if line.startswith("PASS ")]
    # Se autoriza la cuenta después de conectar (device flow).
    accounts._write_tokens(
        user_id="77",
        login="cuenta_bot",
        display_name="CuentaBot",
        scopes="chat:read",
        access="access-token",
        refresh="refresh-token",
        expires_at=clock() + 3600,
        validated_at=clock(),
        now=clock(),
    )
    # El bucle de IRC detecta la generación nueva y programa la reconexión.
    service._irc_step(clock() + 1)
    assert first.closed and service._irc is None
    service._irc_step(clock() + 2)
    assert len(instances) == 2
    second = instances[1]
    assert "PASS oauth:access-token" in second.sent
    assert "NICK cuenta_bot" in second.sent


def test_un_fallo_de_sqlite_al_reconectar_no_mata_el_hilo(tmp_path: Path):
    """`_schedule_reconnect` puede fallar sin sacar la excepción de `_irc_loop`."""
    service, store, clock = _service(tmp_path)

    def boom(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    store.open_presence_rows = boom
    calls: list[float] = []

    def step(now: float) -> None:
        calls.append(now)
        if len(calls) >= 3:
            service._stop.set()
        raise sqlite3.OperationalError("disk I/O error")

    service._irc_step = step
    service._stop.clear()
    thread = threading.Thread(target=service._irc_loop, daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive(), "el hilo de IRC no terminó"
    # La primera vuelta falla al reconectar; el bucle sigue iterando.
    assert len(calls) >= 3

