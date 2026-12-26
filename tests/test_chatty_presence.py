"""Presencia por modo y degradaciones de Helix (tests 6-9 del plan base)."""

from __future__ import annotations

import random
import threading
from pathlib import Path

from cryptography.fernet import Fernet

from sgpanel import audit
from sgpanel.central import config as central_config
from sgpanel.central.chatty import ChattyStore
from sgpanel.central.chatty_capture import ROLE_CHECK_SECONDS, ChattyService
from sgpanel.central.chatty_twitch import MAX_MODERATED_PAGES, ChattyAccounts

from .central_helpers import make_central_config
from .chatty_helpers import (
    Clock,
    FakeHttp,
    FakeIrc,
    PausingHttp,
    irc_factory,
    join,
    names,
    part,
    privmsg,
)

CID = "abcdef0123456789"


def _service(tmp_path: Path, *, http: FakeHttp | None = None, with_account: bool = False):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    spec = central_config.load(cfg)
    clock = Clock()
    store = ChattyStore(cfg.db_path, spec.chatty, clock=clock)
    env: dict[str, str] = {}
    if with_account:
        env = {
            "SGPANEL_TWITCH_CLIENT_ID": "cid",
            "SGPANEL_CHATTY_KEY": Fernet.generate_key().decode(),
        }
    accounts = ChattyAccounts(
        cfg.db_path, spec.chatty, store, env=env, http=http, clock=clock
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
    return service, store, accounts, clock, instances


def _connect(service: ChattyService, clock: Clock):
    service._connect(clock())
    return service._irc


# -- 6. modo IRC -------------------------------------------------------------


def test_irc_join_abre_y_part_cierra(tmp_path: Path):
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    service.handle_line(join("canal_demo", "ana"), clock())
    rows = store.open_presence_rows(channel["id"])
    assert [row["user_login"] for row in rows] == ["ana"]
    moment = clock() + 5
    service.handle_line(part("canal_demo", "ana"), moment)
    assert store.open_presence_rows(channel["id"]) == []


def test_353_abre_en_bloque(tmp_path: Path):
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    for line in names("canal_demo", ["ana", "bea", "ceci"]):
        service.handle_line(line, clock())
    rows = sorted(row["user_login"] for row in store.open_presence_rows(channel["id"]))
    assert rows == ["ana", "bea", "ceci"]


def test_la_lista_de_una_sala_se_guarda_de_una_vez(tmp_path: Path):
    """Con una escritura por nombre, entrar en una sala de mil tenía parado al vigía unos tres segundos."""
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    entered = clock() - 30
    store.open_presence(channel["id"], "ana", at=entered, source="chat")
    seen: list[str] = []
    conn = store._conn()
    conn.set_trace_callback(seen.append)
    conn.close()  # vuelve al almacén: es la que usa lo siguiente
    room = names("canal_demo", ["@Ana", "@", *(f"sala{n}" for n in range(50))])[0]
    service.handle_line(room, clock())
    assert seen.count("COMMIT") == 1
    rows = {row["user_login"]: row for row in store.open_presence_rows(channel["id"])}
    assert len(rows) == 51 and "" not in rows
    # Quien ya estaba sigue con su hora de entrada, sin repetirse.
    assert (rows["ana"]["first_seen"], rows["ana"]["last_seen"], rows["ana"]["sources"]) == (entered, clock(), "chat,irc")


def test_tras_reconectar_las_no_confirmadas_se_cierran_a_los_10_min(tmp_path: Path):
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    for line in names("canal_demo", ["ana", "bea"]):
        service.handle_line(line, clock())
    # Cae la conexión: las dos presencias quedan pendientes de confirmar.
    service._schedule_reconnect(clock())
    service._next_connect = clock()
    _connect(service, clock)
    # El 353 nuevo solo trae a ana.
    for line in names("canal_demo", ["ana"]):
        service.handle_line(line, clock() + 1)
    moment = clock() + 2
    service._expire_unconfirmed(moment)
    assert sorted(row["user_login"] for row in store.open_presence_rows(channel["id"])) == [
        "ana",
        "bea",
    ]
    service._expire_unconfirmed(moment + 601)
    assert [row["user_login"] for row in store.open_presence_rows(channel["id"])] == ["ana"]


# -- 7. chat_only ------------------------------------------------------------


def test_sala_grande_pasa_a_chat_only_y_caduca_por_inactividad(tmp_path: Path):
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    # Cinco minutos sin JOIN/PART y 20 cuentas que escriben sin estar en la lista.
    service._rt(channel["id"])["last_join_seen"] = clock() - 400
    moment = clock()
    for index in range(20):
        service.handle_line(
            privmsg("canal_demo", f"user{index:02d}", "hola"), moment + index * 0.01
        )
    service.flush(moment + 1)
    assert service.mode_of(channel["id"]) == "chat_only"
    body = store.events(channel_ids=[channel["id"]], kinds=["capture_degraded"])
    assert any(event["extra"].get("reason") == "room_too_big" for event in body["events"])
    # La caducidad por inactividad cierra la presencia a los `idle_expire_minutes`.
    service.poll_once(moment + 31 * 60)
    assert store.open_presence_rows(channel["id"]) == []


# -- 8. Helix ----------------------------------------------------------------


def _helix_service(tmp_path: Path, http: FakeHttp):
    service, store, accounts, clock, instances = _service(
        tmp_path, http=http, with_account=True
    )
    accounts._write_tokens(
        user_id="4242",
        login="cuenta_bot",
        display_name="CuentaBot",
        scopes="chat:read moderator:read:chatters user:read:moderated_channels",
        access="access-1",
        refresh="refresh-1",
        expires_at=clock() + 7200,
        validated_at=clock(),
        now=clock(),
    )
    channel = store.add_channel(
        login="canal_demo",
        broadcaster_id="999",
        account_id=1,
        account_role="moderator",
    )
    service._refresh_channels()
    return service, store, accounts, clock, channel


def _chatters(*logins: str, cursor: str = "") -> dict:
    return {
        "data": [
            {"user_id": str(index), "user_login": login, "user_name": login.title()}
            for index, login in enumerate(logins, start=1)
        ],
        "pagination": {"cursor": cursor},
    }


def test_helix_pagina_y_cierra_solo_tras_dos_ausencias(tmp_path: Path):
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana", cursor="page2"))
    http.add("GET", "/helix/chat/chatters", 200, _chatters("bea"))
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert service.mode_of(channel["id"]) == "helix"
    service.poll_chatters(channel["id"], clock())
    assert sorted(row["user_login"] for row in store.open_presence_rows(channel["id"])) == [
        "ana",
        "bea",
    ]
    # Segunda pasada: solo ana (primera ausencia de bea) -> bea sigue.
    http.routes = []
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    service._rt(channel["id"])["last_chatters_poll"] = 0
    service.poll_chatters(channel["id"], clock() + 61)
    assert sorted(row["user_login"] for row in store.open_presence_rows(channel["id"])) == [
        "ana",
        "bea",
    ]
    # Tercera pasada: bea falta otra vez -> se cierra.
    service._rt(channel["id"])["last_chatters_poll"] = 0
    service.poll_chatters(channel["id"], clock() + 122)
    assert [row["user_login"] for row in store.open_presence_rows(channel["id"])] == ["ana"]


def test_403_baja_a_irc_y_lo_registra(tmp_path: Path):
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 403, {"message": "Forbidden"})
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert service.poll_chatters(channel["id"], clock()) is False
    assert service.mode_of(channel["id"]) == "irc"
    channel_now = store.channel(channel["id"])
    assert channel_now is not None and channel_now["account"]["role"] == ""
    service.flush(clock())
    body = store.events(channel_ids=[channel["id"]], kinds=["capture_degraded"])
    assert any(event["extra"].get("reason") == "not_moderator" for event in body["events"])


def test_401_refresca_una_vez_y_reintenta(tmp_path: Path):
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 401, {"message": "Unauthorized"})
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    http.add(
        "POST",
        "id.twitch.tv/oauth2/token",
        200,
        {
            "access_token": "access-2",
            "refresh_token": "refresh-2",
            "expires_in": 3600,
            "scope": "chat:read",
        },
    )
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert service.poll_chatters(channel["id"], clock()) is True
    assert [row["user_login"] for row in store.open_presence_rows(channel["id"])] == ["ana"]
    row = accounts.account_rows()[0]
    # El refresh token rota: se guarda el nuevo, cifrado.
    assert accounts.box is not None
    assert accounts.box.decrypt(row["refresh_enc"]) == "refresh-2"
    assert accounts.box.decrypt(row["access_enc"]) == "access-2"


def test_429_no_cierra_presencias(tmp_path: Path):
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    service.poll_chatters(channel["id"], clock())
    http.routes = []
    http.add("GET", "/helix/chat/chatters", 429, {"message": "Too Many Requests"})
    service._rt(channel["id"])["last_chatters_poll"] = 0
    service.poll_chatters(channel["id"], clock() + 61)
    assert [row["user_login"] for row in store.open_presence_rows(channel["id"])] == ["ana"]


def _polls(service, channel, clock, *steps: int) -> list[bool]:
    """Un sondeo de presentes por cada segundo pedido, contado desde el reloj."""
    return [service.poll_chatters(channel["id"], clock() + step) for step in steps]


def _degraded(service, store, channel) -> list[str]:
    """Motivos apuntados al bajar el canal a IRC, en orden."""
    service.flush()
    body = store.events(channel_ids=[channel["id"]], kinds=["capture_degraded"])
    return [event["extra"]["reason"] for event in reversed(body["events"])]


def _token_expires_in(accounts, clock, seconds: float) -> None:
    conn = audit.connect(accounts.db_path)
    try:
        conn.execute("UPDATE chatty_accounts SET expires_at = ?", (clock() + seconds,))
        conn.commit()
    finally:
        conn.close()


NEW_TOKENS = {"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 14400, "scope": "chat:read"}


def test_un_fallo_pasajero_al_renovar_el_permiso_no_baja_el_canal(tmp_path: Path):
    """Antes, un 503 en ese momento dejaba el canal 15 minutos en IRC."""
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    http.add("POST", "id.twitch.tv/oauth2/token", 503, {"message": "Service Unavailable"})
    http.add("POST", "id.twitch.tv/oauth2/token", 200, NEW_TOKENS)
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    _token_expires_in(accounts, clock, 100)
    assert _polls(service, channel, clock, 0) == [False]
    assert service.mode_of(channel["id"]) == "helix"
    assert _polls(service, channel, clock, 61) == [True]
    assert [row["user_login"] for row in store.open_presence_rows(channel["id"])] == ["ana"]
    assert _degraded(service, store, channel) == []


def test_a_la_tercera_sin_respuesta_el_canal_baja_a_irc_y_vuelve_solo(tmp_path: Path):
    """Con Twitch caído, la última lista ya no vale. Se sigue pidiendo y el evento se apunta una vez."""
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 503, {"message": "Service Unavailable"})
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert _polls(service, channel, clock, 0, 61) == [False, False]
    assert service.mode_of(channel["id"]) == "helix"
    assert _polls(service, channel, clock, 122, 183, 244) == [False, False, False]
    assert service.mode_of(channel["id"]) == "irc"
    assert (service.channel_status(channel["id"]) or {})["error"] == "helix_error"
    assert _degraded(service, store, channel) == ["helix_error"]
    http.routes = []
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    assert _polls(service, channel, clock, 305) == [True]
    assert service.mode_of(channel["id"]) == "helix"
    # Y la cuenta empieza de nuevo: otro fallo suelto no lo vuelve a bajar.
    http.routes = []
    http.add("GET", "/helix/chat/chatters", 503, {"message": "Service Unavailable"})
    assert _polls(service, channel, clock, 366) == [False]
    assert service.mode_of(channel["id"]) == "helix"


def test_con_twitch_caido_se_pregunta_cada_vez_menos(tmp_path: Path):
    """Cada petición sin respuesta para hasta 20 s el hilo que también guarda el chat."""
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 503, {"message": "Service Unavailable"})
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    _polls(service, channel, clock, *range(0, 3600, 61))
    assert len(http.calls) < 15
    http.routes = []
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    assert _polls(service, channel, clock, 3600 + 900) == [True]


def test_solo_baja_por_canal_desconocido_si_twitch_contesta_que_no_existe(tmp_path: Path):
    http = FakeHttp()
    http.add("GET", "/helix/users", 503, {"message": "Service Unavailable"})
    http.add("GET", "/helix/users", 200, {"data": []})
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    store.update_channel(channel["id"], broadcaster_id="")
    assert _polls(service, channel, clock, 0) == [False]
    assert service.mode_of(channel["id"]) == "helix"
    assert _polls(service, channel, clock, 61) == [False]
    assert service.mode_of(channel["id"]) == "irc"
    assert _degraded(service, store, channel) == ["broadcaster_unknown"]


def test_al_volver_a_conectar_la_cuenta_la_lista_llega_en_el_siguiente_sondeo(tmp_path: Path):
    """Una cuenta que ya no vale baja el canal en el acto, y mirarla no le pide nada a Twitch."""
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    http.add("POST", "id.twitch.tv/oauth2/token", 400, {"message": "Invalid refresh token"})
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    _token_expires_in(accounts, clock, 0)
    assert _polls(service, channel, clock, 0) == [False]
    assert service.mode_of(channel["id"]) == "irc"
    asked = len(http.calls)
    assert _polls(service, channel, clock, 61, 122) == [False, False]
    assert len(http.calls) == asked
    assert _degraded(service, store, channel) == ["token_invalid"]
    accounts._write_tokens(
        user_id="4242",
        login="cuenta_bot",
        display_name="CuentaBot",
        scopes="chat:read moderator:read:chatters user:read:moderated_channels",
        access="access-3",
        refresh="refresh-3",
        expires_at=clock() + 7200,
        validated_at=clock(),
        now=clock(),
    )
    assert _polls(service, channel, clock, 183) == [True]
    assert service.mode_of(channel["id"]) == "helix"


def test_un_permiso_recien_renovado_que_twitch_rechaza_no_se_renueva_en_cada_sondeo(tmp_path: Path):
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 401, {"message": "Missing scope"})
    http.add("POST", "id.twitch.tv/oauth2/token", 200, NEW_TOKENS)
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert _polls(service, channel, clock, *range(0, 900, 61)) == [False] * 15
    assert sum("oauth2/token" in url for url in http.urls()) == 1
    assert _polls(service, channel, clock, 915) == [False]
    assert sum("oauth2/token" in url for url in http.urls()) == 2
    assert _degraded(service, store, channel) == ["token_invalid"]


# -- 9. arranque tras un cierre sucio ---------------------------------------


def test_arranque_cierra_las_presencias_de_un_cierre_sucio(tmp_path: Path):
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    for line in names("canal_demo", ["ana", "bea"]):
        service.handle_line(line, clock())
    # Reinicio: el servicio que arranca cierra lo que quedó abierto con `last_seen`.
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    spec = central_config.load(cfg)
    fresh = ChattyService(
        cfg,
        spec,
        store,
        service.accounts,
        clock=clock,
        irc_factory=irc_factory([]),
        rng=random.Random(3),
    )
    assert fresh.store.close_dirty_on_startup() == 2
    rows = store.open_presence_rows(channel["id"])
    assert rows == []


# -- Helix degradado, sondeo en vuelo y reconexión (ronda de arreglos 1) ----


def test_la_deteccion_de_chat_only_no_lee_todas_las_presencias(tmp_path: Path):
    """Por mensaje se comprueba una existencia por (canal, login), no la lista."""
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)

    def sin_lista(*_args, **_kwargs):
        raise AssertionError("no se puede materializar la lista de presencias por mensaje")

    store.open_presence_rows = sin_lista
    # 20 cuentas que escriben: la detección de sala grande corre sin la lista.
    for index in range(20):
        service.handle_line(privmsg("canal_demo", f"user{index:02d}", "hola"), clock())
    assert len(service._rt(channel["id"])["writers"]) == 20
    # Escribir abre la presencia de ese login (una fila, no la lista entera).
    assert store.has_open_presence(channel["id"], "user00") is True


def test_tras_un_403_el_canal_vuelve_a_helix_si_recupera_el_rol(tmp_path: Path):
    """La comprobación periódica revalida también un rol vacío tras un 403."""
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 403, {"message": "Forbidden"})
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert service.poll_chatters(channel["id"], clock()) is False
    assert service.mode_of(channel["id"]) == "irc"
    assert (store.channel(channel["id"]) or {})["account"]["role"] == ""
    # Le devuelven el mod: Get Moderated Channels lo vuelve a decir.
    http.routes = []
    http.add("GET", "/helix/moderation/channels", 200, {"data": [{"broadcaster_id": "999"}], "pagination": {}})
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    moment = clock() + ROLE_CHECK_SECONDS + 1
    service.poll_once(moment)
    # Rol recuperado y canal otra vez en Helix, con la lista aplicada.
    assert (store.channel(channel["id"]) or {})["account"]["role"] == "moderator"
    assert service.mode_of(channel["id"]) == "helix"
    assert [row["user_login"] for row in store.open_presence_rows(channel["id"])] == ["ana"]
    assert service._rt(channel["id"])["degraded"] == ""


def test_un_fallo_transitorio_al_comprobar_el_rol_no_lo_pierde(tmp_path: Path):
    """Un 5xx de Twitch no es una pérdida de rol: el canal sigue en Helix."""
    http = FakeHttp()
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert service.poll_chatters(channel["id"], clock()) is True
    http.routes = []
    http.add("GET", "/helix/moderation/channels", 503, {"message": "Service Unavailable"})
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    service.poll_once(clock() + ROLE_CHECK_SECONDS + 1)
    assert (store.channel(channel["id"]) or {})["account"]["role"] == "moderator"
    assert service.mode_of(channel["id"]) == "helix"
    body = store.events(channel_ids=[channel["id"]], kinds=["capture_degraded"])
    assert not any(event["extra"].get("reason") == "not_moderator" for event in body["events"])


def test_un_get_chatters_en_vuelo_no_reabre_un_canal_borrado(tmp_path: Path):
    """La respuesta se aplica solo si el canal sigue activo con la misma cuenta."""
    http = PausingHttp()
    http.pause("/helix/chat/chatters")
    http.add("GET", "/helix/chat/chatters", 200, _chatters("ana"))
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    result: dict[str, bool] = {}

    def poll() -> None:
        result["ok"] = service.poll_chatters(channel["id"], clock())

    thread = threading.Thread(target=poll)
    thread.start()
    assert http.wait_started(), "el sondeo no llegó a pedir la lista"
    # El canal se quita mientras Helix contesta.
    store.remove_channel(channel["id"], now=clock() + 1)
    http.release()
    thread.join(5)
    assert not thread.is_alive()
    assert result["ok"] is False
    assert store.open_presence_rows(channel["id"]) == []
    assert (service.store.channel(channel["id"]) or {})["enabled"] is False


def test_una_lista_incompleta_de_helix_no_cierra_presencias(tmp_path: Path):
    """Con más páginas de las que se leen, la ausencia no cuenta."""
    http = FakeHttp()

    def serve_partial() -> None:
        http.routes = []
        for index in range(MAX_MODERATED_PAGES):
            http.add(
                "GET",
                "/helix/chat/chatters",
                200,
                _chatters(f"lleno{index}", cursor=f"p{index + 1}"),
            )

    serve_partial()
    service, store, accounts, clock, channel = _helix_service(tmp_path, http)
    assert service.poll_chatters(channel["id"], clock()) is True
    assert service._rt(channel["id"])["chatters_complete"] is False
    # bea está conectada, pero cae en la página 21, que no se llega a leer.
    store.open_presence(channel["id"], "bea", at=clock() - 10, source="helix")
    for step in (61, 122):
        serve_partial()
        service._rt(channel["id"])["last_chatters_poll"] = 0
        assert service.poll_chatters(channel["id"], clock() + step) is True
    assert "bea" in [row["user_login"] for row in store.open_presence_rows(channel["id"])]


def test_un_mensaje_tras_reconectar_retira_el_pendiente(tmp_path: Path):
    """Escribir después de la reconexión confirma la presencia: no se cierra."""
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    service.handle_line(join("canal_demo", "ana"), clock())
    service._schedule_reconnect(clock() + 1)
    service._next_connect = clock() + 1
    service._connect(clock() + 1)
    # Ana no sale en el 353 nuevo pero escribe: sigue presente.
    service.handle_line(privmsg("canal_demo", "ana", "sigo aquí"), clock() + 5)
    service._expire_unconfirmed(clock() + 700)
    rows = store.open_presence_rows(channel["id"])
    assert [row["user_login"] for row in rows] == ["ana"]
    assert rows[0]["left_at"] is None


def test_el_cierre_de_un_pendiente_nunca_deja_left_at_antes_de_last_seen(tmp_path: Path):
    """Aunque el cierre llegue con un instante viejo, `left_at >= last_seen`."""
    service, store, _accounts, clock, instances = _service(tmp_path)
    channel = store.add_channel(login="canal_demo")
    service._refresh_channels()
    _connect(service, clock)
    service.handle_line(join("canal_demo", "ana"), clock())
    service._schedule_reconnect(clock() + 1)
    # Una señal posterior (p. ej. otro JOIN) sin pasar por el 353.
    store.touch_presence(channel["id"], "ana", at=clock() + 50, source="irc")
    service._expire_unconfirmed(clock() + 700)
    conn = audit.connect(store.db_path)
    try:
        row = conn.execute(
            "SELECT last_seen, left_at FROM chatty_presence "
            "WHERE channel_id = ? AND user_login = 'ana'",
            (channel["id"],),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row["left_at"] is not None
    assert row["last_seen"] == clock() + 50
    assert row["left_at"] >= row["last_seen"]

