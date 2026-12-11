"""Nombre visible por Steam64 (BRIEF H1): perfil de Steam, prioridad DayZ/Steam y refresco.

Todo con `http_get` y reloj falsos: sin red y sin `time.sleep`. El hilo del
refresco, cuando se prueba de verdad, se libera con `threading.Event` y se
espera con `join`/`wait` acotados.
"""

from __future__ import annotations

import datetime as dt
import email.message
import http.server
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sgpanel import names, users
from sgpanel.app import Panel
from sgpanel.sources.adm import AdmEvent, AdmState
from sgpanel.sources.groups import Group, GroupsState, Member

STEAM64 = "76561190000000001"
OTHER64 = "76561190000000002"
T0 = 1_800_000_000.0

#: Respuesta real de `?xml=1`, recortada (BRIEF H3): nombre y foto en el mismo XML.
AVATAR = "https://avatars.akamai.steamstatic.com/c5d5d5d5d5d5d5d5d5d5d5d5d5d5d5426_medium.jpg"
PROFILE_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    "<profile>\n"
    "  <steamID64>76561190000000001</steamID64>\n"
    "  <steamID><![CDATA[Dev]]></steamID>\n"
    f"  <avatarMedium><![CDATA[{AVATAR}]]></avatarMedium>\n"
    "  <onlineState>offline</onlineState>\n"
    "</profile>\n"
)


class FakeGet:
    """Doble del GET: apunta la URL y devuelve (o lanza) lo que se le diga."""

    def __init__(self, body: object = PROFILE_XML, error: BaseException | None = None) -> None:
        self.body = body
        self.error = error
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float = names.DEFAULT_TIMEOUT) -> object:
        self.calls.append((url, timeout))
        if self.error is not None:
            raise self.error
        return self.body


def xml_with(text: str) -> str:
    return f"<profile><steamID64>{STEAM64}</steamID64><steamID><![CDATA[{text}]]></steamID></profile>"


def xml_profile(name: str | None = "Dev", avatar: str | None = AVATAR) -> str:
    """Perfil XML con (o sin) `<steamID>` y `<avatarMedium>`."""
    parts = [f"<steamID64>{STEAM64}</steamID64>"]
    if name is not None:
        parts.append(f"<steamID><![CDATA[{name}]]></steamID>")
    if avatar is not None:
        parts.append(f"<avatarMedium><![CDATA[{avatar}]]></avatarMedium>")
    return "<profile>" + "".join(parts) + "</profile>"


# -- fetch_steam_name --------------------------------------------------------


def test_fetch_lee_el_nombre_del_cdata_y_pide_el_perfil_xml() -> None:
    get = FakeGet()

    assert names.fetch_steam_name(STEAM64, http_get=get) == "Dev"
    assert get.calls == [(f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1", 5.0)]


def test_fetch_acepta_texto_y_usa_el_timeout_indicado() -> None:
    get = FakeGet(body=PROFILE_XML)

    assert names.fetch_steam_name(STEAM64, http_get=get, timeout=1.5) == "Dev"
    assert get.calls[0][1] == 1.5


def test_fetch_sin_la_etiqueta_steamid_es_none() -> None:
    body = f"<profile><steamID64>{STEAM64}</steamID64></profile>"

    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=body)) is None


def test_fetch_con_steamid_vacia_es_none() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=xml_with("   "))) is None


def test_fetch_xml_roto_es_none() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body="<profile><steamID>Dev")) is None


def test_fetch_con_respuesta_basura_es_none() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=b"\x00\xffnot xml")) is None


@pytest.mark.parametrize(
    "error",
    [OSError("sin red"), TimeoutError("timeout"), ValueError("basura")],
    ids=["red", "timeout", "inesperado"],
)
def test_fetch_nunca_lanza_y_devuelve_none(error: BaseException) -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(error=error)) is None


def test_fetch_con_respuesta_enorme_es_none() -> None:
    huge = PROFILE_XML.encode() + b" " * (names.MAX_RESPONSE_BYTES + 1)

    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=huge)) is None


@pytest.mark.parametrize(
    "bad", ["", "123", "7656119", "7656119000000000", "7656119000000000x", "765611900000000012"]
)
def test_fetch_con_steam64_invalido_no_llama_a_http_get(bad: str) -> None:
    get = FakeGet()

    assert names.fetch_steam_name(bad, http_get=get) is None
    assert get.calls == []


def test_fetch_recorta_espacios_y_limita_a_64_caracteres() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=xml_with("  Dev  "))) == "Dev"

    long_name = "A" * 100
    got = names.fetch_steam_name(STEAM64, http_get=FakeGet(body=xml_with(long_name)))
    assert got == "A" * names.MAX_NAME_CHARS


def test_clean_name_quita_caracteres_de_control() -> None:
    """Los controles caen fuera del nombre (incluidos los saltos, que parten palabras)."""
    assert names.clean_name("  De\x00v\x1b  ") == "Dev"
    assert names.clean_name("De\r\nv\tX") == "DevX"
    assert names.clean_name(None) == ""
    assert names.clean_name("A" * 100) == "A" * names.MAX_NAME_CHARS


def test_fetch_tolera_namespaces_en_el_xml() -> None:
    body = f'<profile xmlns="https://steamcommunity.com/x"><steamID>Nexo</steamID></profile>'

    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=body)) == "Nexo"


def test_is_steam64_no_acepta_salto_de_linea_final() -> None:
    """NEON-R1 P2: `fullmatch` en vez de `match` con `$`."""
    assert names.is_steam64(STEAM64) is True
    assert names.is_steam64(STEAM64 + "\n") is False


def test_fetch_ignora_un_avatar_anidado_fuera_de_profile() -> None:
    """NEON-R1 P2: solo hijos directos de `<profile>`, no `<groups>`."""
    nested = (
        "<profile><steamID>Dev</steamID>"
        "<groups><group>"
        f"<avatarMedium><![CDATA[{AVATAR}]]></avatarMedium>"
        "</group></groups></profile>"
    )

    profile = names.fetch_steam_profile(STEAM64, http_get=FakeGet(body=nested))

    assert profile is not None
    assert (profile.name, profile.avatar_url) == ("Dev", "")


def test_fetch_rechaza_un_doctype_antes_de_parsear() -> None:
    """NEON-R1 P2: sin `<!DOCTYPE>`, que es lo que permite expandir entidades."""
    body = (
        '<!DOCTYPE profile [<!ENTITY nombre "Dev">]>'
        "<profile><steamID>&nombre;</steamID></profile>"
    )

    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=body)) is None


# -- perfil: nombre y foto en la misma petición (BRIEF H3 §1) ----------------


def test_fetch_del_perfil_trae_nombre_y_foto_con_una_sola_peticion() -> None:
    get = FakeGet()

    profile = names.fetch_steam_profile(STEAM64, http_get=get)

    assert profile == names.SteamProfile(name="Dev", avatar_url=AVATAR)
    assert get.calls == [(f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1", 5.0)]


def test_fetch_del_perfil_sin_avatar_da_nombre_si_y_avatar_vacio() -> None:
    """XML sin `<avatarMedium>`: el nombre vale y la foto queda `""`, no es un fallo."""
    get = FakeGet(body=xml_profile("Dev", avatar=None))

    profile = names.fetch_steam_profile(STEAM64, http_get=get)

    assert profile is not None
    assert (profile.name, profile.avatar_url) == ("Dev", "")
    assert len(get.calls) == 1


def test_fetch_del_perfil_sin_nombre_es_un_intento_fallido() -> None:
    assert names.fetch_steam_profile(STEAM64, http_get=FakeGet(body=xml_profile(None))) is None
    assert (
        names.fetch_steam_profile(STEAM64, http_get=FakeGet(body=xml_profile("   "))) is None
    )


def test_fetch_del_perfil_cuenta_los_bytes_igual_que_el_nombre() -> None:
    huge = xml_profile().encode() + b" " * (names.MAX_RESPONSE_BYTES + 1)

    assert names.fetch_steam_profile(STEAM64, http_get=FakeGet(body=huge)) is None


def test_fetch_del_perfil_con_steam64_invalido_no_llama_a_http_get() -> None:
    get = FakeGet()

    assert names.fetch_steam_profile("123", http_get=get) is None
    assert get.calls == []


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example/a.jpg",
        "https://steamstatic.com.evil.example/a.jpg",
        "http://avatars.akamai.steamstatic.com/a.jpg",
        "https://user@avatars.akamai.steamstatic.com/a.jpg",
        "https://user:clave@avatars.akamai.steamstatic.com/a.jpg",
        "https://avatars.akamai.steamstatic.com:8443/a.jpg",
        "https://avatars.akamai.steamstatic.com:443/a.jpg",
        "https://steamstatic.com/a.jpg",
        "//avatars.akamai.steamstatic.com/a.jpg",
        "https://evil.example/?url=https://avatars.akamai.steamstatic.com/a.jpg",
        "javascript:alert(1)",
        "",
        None,
    ],
    ids=[
        "otro-host",
        "sufijo-tramposo",
        "sin-https",
        "con-usuario",
        "con-credenciales",
        "puerto-raro",
        "puerto-443",
        "host-sin-subdominio",
        "sin-esquema",
        "url-en-la-query",
        "javascript",
        "vacia",
        "none",
    ],
)
def test_avatar_rechaza_lo_que_no_es_una_foto_de_steam(bad: object) -> None:
    """Host ajeno, prefijo tramposo, `http`, credenciales o puerto: según la foto, nada."""
    assert names.clean_avatar_url(bad) == ""
    avatar = bad if isinstance(bad, str) else None
    profile = names.fetch_steam_profile(STEAM64, http_get=FakeGet(body=xml_profile("Dev", avatar)))
    assert profile is not None
    assert (profile.name, profile.avatar_url) == ("Dev", "")


@pytest.mark.parametrize(
    "good",
    [
        AVATAR,
        "https://avatars.fastly.steamstatic.com/abc_full.jpg",
        "https://AVATARS.AKAMAI.STEAMSTATIC.COM/abc.jpg",
    ],
    ids=["akamai", "fastly", "mayusculas"],
)
def test_avatar_acepta_los_hosts_de_steamstatic(good: str) -> None:
    assert names.clean_avatar_url(good) == good


def test_avatar_se_corta_a_512_caracteres() -> None:
    """Una URL enorme no entra en una columna ni en una cabecera: se descarta."""
    base = "https://avatars.akamai.steamstatic.com/"
    fits = base + "a" * (names.MAX_AVATAR_CHARS - len(base))
    assert len(fits) == names.MAX_AVATAR_CHARS
    assert names.clean_avatar_url(fits) == fits

    assert names.clean_avatar_url(fits + "a") == ""


# -- prioridad del nombre (BRIEF H1 §4) --------------------------------------


def test_resolve_prioridad_dayz_steam_y_nada() -> None:
    assert names.resolve("Dev", "SteamDev", AVATAR) == {
        "name": "Dev",
        "dayz_name": "Dev",
        "steam_name": "SteamDev",
        "avatar_url": AVATAR,
    }
    assert names.resolve("", "SteamDev") == {
        "name": "SteamDev",
        "dayz_name": "",
        "steam_name": "SteamDev",
        "avatar_url": "",
    }
    assert names.resolve(None, None) == {
        "name": "",
        "dayz_name": "",
        "steam_name": "",
        "avatar_url": "",
    }


def test_resolve_no_deja_pasar_una_foto_que_la_csp_no_admitiria() -> None:
    """Defensa en profundidad: lo guardado ya se validó, pero la respuesta lo repite."""
    assert names.resolve("Dev", "SteamDev", "https://evil.example/a.jpg")["avatar_url"] == ""
    assert names.resolve("Dev", "SteamDev", AVATAR)["avatar_url"] == AVATAR


# -- cuándo se pregunta a Steam ---------------------------------------------


def test_due_for_attempt_un_fallo_toca_a_la_hora_y_un_exito_a_las_24() -> None:
    hour = names.FAILED_ATTEMPT_INTERVAL_SECONDS
    day = names.ATTEMPT_INTERVAL_SECONDS
    assert (hour, day) == (3600.0, 24 * 3600.0)

    # Sin intento previo, toca.
    assert names.due_for_attempt(None, T0) is True
    assert names.due_for_attempt(None, T0, ok=True) is True

    # Fallo: se reintenta a la hora, no antes y no a las 24 h.
    assert names.due_for_attempt(T0 - hour + 1, T0) is False
    assert names.due_for_attempt(T0 - hour, T0) is False
    assert names.due_for_attempt(T0 - hour - 1, T0) is True
    assert names.due_for_attempt(T0 - 2 * hour, T0) is True

    # Éxito: a las 24 h, aunque la ficha ya tenga nombre (así se refresca la foto).
    assert names.due_for_attempt(T0 - day + 1, T0, ok=True) is False
    assert names.due_for_attempt(T0 - 23 * hour, T0, ok=True) is False
    assert names.due_for_attempt(T0 - day - 1, T0, ok=True) is True


def test_due_for_attempt_con_hora_que_no_es_numero_vuelve_a_intentar() -> None:
    bogus: Any = "ayer"
    assert names.due_for_attempt(bogus, T0) is True


def test_due_records_filtra_las_fichas_que_tocan() -> None:
    records = [
        {"steam64": STEAM64, "name": ""},
        {"steam64": OTHER64, "name": "Ya tiene"},
        {"steam64": "no-es-steam64", "name": ""},
    ]

    # OTHER64 acertó hace un momento: no toca. STEAM64 nunca se intentó: sí.
    assert names.due_records(records, {OTHER64: (T0, True)}, T0) == [STEAM64]

    # OTHER64 falló hace dos horas: entra en el lote (a la hora ya tocaba).
    failed = {OTHER64: (T0 - 2 * names.FAILED_ATTEMPT_INTERVAL_SECONDS, False)}
    assert names.due_records(records, failed, T0) == [STEAM64, OTHER64]

    # OTHER64 acertó hace dos horas: sigue sin tocar (su plazo son 24 h).
    fresh = {OTHER64: (T0 - 2 * names.FAILED_ATTEMPT_INTERVAL_SECONDS, True)}
    assert names.due_records(records, fresh, T0) == [STEAM64]


# -- refresco en segundo plano ----------------------------------------------


def state_for(get: object, spawn: object = None) -> SimpleNamespace:
    state = SimpleNamespace(steam_get=get)
    if spawn is not None:
        state.name_spawn = spawn
    return state


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "panel.db"
    users.init(path)
    users.record_login(path, STEAM64, "", T0)
    return path


def test_refresher_guarda_el_nombre_la_foto_y_la_hora_del_intento(db: Path) -> None:
    get = FakeGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))

    assert refresher.refresh([STEAM64], T0) == [STEAM64]

    user = users.get(db, STEAM64)
    assert user is not None
    assert (user["name"], user["avatar_url"]) == ("Dev", AVATAR)
    assert users.name_attempts(db) == {STEAM64: T0}
    assert users.name_attempt_states(db) == {STEAM64: (T0, True)}
    assert len(get.calls) == 1


def test_refresher_sin_nombre_no_borra_el_que_hubiera(db: Path) -> None:
    users.record_login(db, STEAM64, "Viejo", T0)
    users.record_name_attempt(db, STEAM64, "Viejo", T0 - 7200, avatar_url=AVATAR, ok=True)
    refresher = names.SteamNameRefresher(
        db, state=state_for(FakeGet(error=OSError("sin red")), lambda job: job())
    )
    assert users.get(db, STEAM64)["avatar_url"] == AVATAR

    refresher.refresh([STEAM64], T0)

    user = users.get(db, STEAM64)
    assert user is not None
    assert user["avatar_url"] == AVATAR  # el fallo no borra la última foto buena
    assert user["name"] == "Viejo"
    assert users.name_attempts(db) == {STEAM64: T0}
    assert users.name_attempt_states(db) == {STEAM64: (T0, False)}


def test_refresher_tras_un_fallo_reintenta_a_la_hora_y_no_antes(db: Path) -> None:
    """BRIEF H3 §2: un 429 o una red caída no dejan la foto un día entero sin nombre."""
    get = FakeGet(error=OSError("sin red"))
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))
    records = users.list_users(db)

    first = names.due_records(records, users.name_attempt_states(db), T0)
    refresher.refresh(first, T0)
    assert first == [STEAM64]
    assert users.name_attempt_states(db) == {STEAM64: (T0, False)}

    # Antes de la hora no se repite.
    soon = T0 + names.FAILED_ATTEMPT_INTERVAL_SECONDS
    second = names.due_records(users.list_users(db), users.name_attempt_states(db), soon)
    refresher.refresh(second, soon)
    assert second == []
    assert len(get.calls) == 1

    # Pasada la hora sí (y no hace falta esperar 24 h).
    after = soon + 1
    third = names.due_records(users.list_users(db), users.name_attempt_states(db), after)
    refresher.refresh(third, after)
    assert third == [STEAM64]
    assert len(get.calls) == 2


def test_refresher_tras_un_exito_vuelve_a_las_24_horas(db: Path) -> None:
    """Y así se refresca también la foto, aunque el nombre ya estuviera."""
    get = FakeGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))
    records = users.list_users(db)

    first = names.due_records(records, users.name_attempt_states(db), T0)
    refresher.refresh(first, T0)
    assert first == [STEAM64]
    user = users.get(db, STEAM64)
    assert user is not None and user["name"] == "Dev"

    within = T0 + names.ATTEMPT_INTERVAL_SECONDS
    assert names.due_records(users.list_users(db), users.name_attempt_states(db), within) == []

    after = within + 1
    assert names.due_records(users.list_users(db), users.name_attempt_states(db), after) == [STEAM64]


def test_refresher_pide_una_sola_vez_cada_perfil(db: Path) -> None:
    """Dos fichas pendientes, dos GET (uno por perfil: el nombre y la foto van juntos)."""
    users.record_login(db, OTHER64, "", T0)
    get = FakeGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))

    assert refresher.refresh([STEAM64, OTHER64, STEAM64], T0) == [STEAM64, OTHER64]

    assert [url for url, _timeout in get.calls] == [
        f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1",
        f"https://steamcommunity.com/profiles/{OTHER64}/?xml=1",
    ]


def test_refresher_ignora_un_steam64_invalido(db: Path) -> None:
    get = FakeGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))

    assert refresher.refresh(["", "123"], T0) == []
    assert get.calls == []


class BlockingGet:
    """GET que se queda hasta que el test lo libera (sin `sleep`)."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, url: str, timeout: float = names.DEFAULT_TIMEOUT) -> str:
        self.started.set()
        self.release.wait(timeout=5.0)
        return PROFILE_XML


def test_refresher_hace_como_mucho_un_lote_a_la_vez(db: Path) -> None:
    get = BlockingGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get))

    assert refresher.refresh([STEAM64], T0) == [STEAM64]
    assert get.started.wait(5.0), "el lote no llegó a Steam"
    try:
        # Con el lote en curso no se encola otro ni se espera.
        assert refresher.refresh([OTHER64], T0) == []
        assert refresher.busy is True
    finally:
        get.release.set()
        refresher.wait(5.0)

    assert refresher.busy is False
    assert users.get(db, STEAM64)["name"] == "Dev"
    # El otro no se ha pedido: se reintentará en la siguiente lectura.
    assert users.get(db, OTHER64) is None


# -- de dónde sale el nombre DayZ (Panel.dayz_names) ------------------------


def adm_state(uid: str, name: str) -> AdmState:
    """Estado del ADM con un único evento (`latest`) para ese uid."""
    event = AdmEvent(
        at=dt.datetime(2026, 12, 3, 18, 23, 57, tzinfo=dt.timezone.utc),
        name=name,
        uid=uid,
        kind="connected",
        text=name,
    )
    state = AdmState(status="ok")
    state.latest[uid] = event
    return state


def groups_state(members: list[tuple[str, str]]) -> GroupsState:
    group = Group(
        id="grp",
        name="Nexo",
        leader_uid=members[0][0] if members else "",
        members=[Member(uid=uid, name=name, join_timestamp_ms=0) for uid, name in members],
    )
    return GroupsState(status="ok", groups=[group])


def test_dayz_by_steam_grupo_primero_y_adm_si_no_hay_grupo() -> None:
    from sgpanel import identity

    adm_uid = identity.steam64_to_uid(OTHER64)
    gstate = groups_state([(STEAM64, "Dev")])
    astate = adm_state(adm_uid, "Ganzua")

    got = Panel.dayz_by_steam(gstate, astate, [STEAM64, OTHER64])

    assert got == {STEAM64: "Dev", OTHER64: "Ganzua"}


def test_dayz_by_steam_el_grupo_manda_sobre_el_adm() -> None:
    from sgpanel import identity

    gstate = groups_state([(STEAM64, "Dev")])
    astate = adm_state(identity.steam64_to_uid(STEAM64), "OtroNombre")

    assert Panel.dayz_by_steam(gstate, astate, [STEAM64]) == {STEAM64: "Dev"}


def test_dayz_by_steam_sin_fuentes_es_vacio() -> None:
    assert Panel.dayz_by_steam(GroupsState(status="missing"), AdmState("missing"), [STEAM64]) == {}


# -- P1 #1: http_get sin redirecciones y solo a Steam por https --------------
#
# Revisión NEON-R1: `urllib.request.urlopen` seguía un 302 a cualquier host y
# `http_get` no miraba el esquema ni el host de entrada. Se comprueba con
# servidores locales de verdad (sin salir de 127.0.0.1) y con la validación de
# la URL de entrada.


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    """Handler sin eco en stderr (los tests no ensucian la salida)."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - firma de la stdlib
        """Silencio."""


def _serve(handler: type, hits: list[str], response: bytes = b"") -> http.server.ThreadingHTTPServer:
    """Servidor local efímero; apunta en `hits` cada ruta pedida."""

    class Handler(handler):  # type: ignore[misc, valid-type]
        def do_GET(self) -> None:  # noqa: N802 - nombre de la stdlib
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_http_get_no_sigue_redirecciones_a_otro_host() -> None:
    """Un 302 del origen no puede acabar en el destino (NEON-R1 P1 #1)."""
    target_hits: list[str] = []
    target = _serve(
        _QuietHandler,
        target_hits,
        b"<profile><steamID>Pwned</steamID></profile>",
    )
    origin_hits: list[str] = []

    class Redirect(_QuietHandler):
        def do_GET(self) -> None:  # noqa: N802
            origin_hits.append(self.path)
            self.send_response(302)
            self.send_header(
                "Location", f"http://127.0.0.1:{target.server_address[1]}/internal-secret"
            )
            self.end_headers()

    origin = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=origin.serve_forever, daemon=True).start()
    try:
        opener = getattr(names, "_build_opener", urllib.request.build_opener)()
        with pytest.raises(urllib.error.HTTPError) as error:
            opener.open(
                f"http://127.0.0.1:{origin.server_address[1]}/profiles/{STEAM64}/?xml=1",
                timeout=5.0,
            )
        assert 300 <= int(error.value.code) < 400
    finally:
        for server in (origin, target):
            server.shutdown()
            server.server_close()

    assert origin_hits == [f"/profiles/{STEAM64}/?xml=1"]
    assert target_hits == [], "el opener siguió la redirección a otro host"


@pytest.mark.parametrize(
    "url",
    [
        f"http://127.0.0.1:9/profiles/{STEAM64}/?xml=1",
        f"https://127.0.0.1:9/profiles/{STEAM64}/?xml=1",
        f"https://user@127.0.0.1:9/profiles/{STEAM64}/?xml=1",
        "file:///etc/hostname",
        "ftp://127.0.0.1:9/x",
    ],
    ids=["http", "host-ajeno", "credenciales", "file", "ftp"],
)
def test_http_get_solo_acepta_https_en_steamcommunity(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """La URL de entrada se valida **antes** de abrir la conexión (NEON-R1 P1 #1)."""

    def opened(*args: object, **kwargs: object) -> None:
        raise AssertionError("abrió red con una URL que no es de Steam")

    monkeypatch.setattr(urllib.request, "urlopen", opened)
    if hasattr(names, "_build_opener"):
        monkeypatch.setattr(names, "_build_opener", lambda: opened)
    with pytest.raises(ValueError):
        names.http_get(url)


# -- P1 #2: la foto solo es una URL completa y válida de steamstatic ---------


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example\\.steamstatic.com/abc.jpg",
        "https://avatars.steamstatic.com/a.jpg\r\nX:1",
        "https://.steamstatic.com/abc.jpg",
        "https://foo..steamstatic.com/abc.jpg",
        "https://avatars.steamstatic.com/a b.jpg",
        "https://avatars.steamstatic.com/a\\b.jpg",
        "https://avatars.steamstatic.com/\x01.jpg",
    ],
    ids=[
        "barra-invertida",
        "crlf",
        "subdominio-vacio",
        "etiqueta-vacia",
        "espacio",
        "contrabarra-ruta",
        "control",
    ],
)
def test_avatar_rechaza_confusion_de_host_y_caracteres_de_control(bad: str) -> None:
    """NEON-R1 P1 #2: `urlsplit` no basta; la URL entera tiene que encajar."""
    assert names.clean_avatar_url(bad) == ""


# -- P1 #3: 429 y Retry-After: el lote para y todo Steam queda en espera -----


def _rate_limited(retry_after: str | None = "300") -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1",
        429,
        "Too Many Requests",
        headers,
        None,
    )


FIVE = [f"7656119000000000{i}" for i in range(1, 6)]


def test_fetch_del_perfil_senala_el_429_cuando_se_le_pide() -> None:
    with pytest.raises(names.SteamRateLimited) as error:
        names.fetch_steam_profile(
            STEAM64, http_get=FakeGet(error=_rate_limited()), raise_on_rate_limit=True
        )
    assert error.value.retry_after == 300.0


def test_fetch_del_nombre_con_429_sigue_devolviendo_none() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(error=_rate_limited())) is None


def test_refresher_429_para_el_lote_y_no_marca_cuentas_fallidas(db: Path) -> None:
    """NEON-R1 P1 #3: un 429 no se convierte en N peticiones ni en N fallos."""
    get = FakeGet(error=_rate_limited())
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))

    assert refresher.refresh(FIVE, T0) == FIVE

    assert len(get.calls) == 1, "siguió pidiendo perfiles después del 429"
    assert users.name_attempt_states(db) == {}, "marcó como fallidas cuentas no consultadas"
    assert refresher.cooldown_until == T0 + 300.0


def test_el_enfriamiento_del_429_bloquea_cualquier_lote_tambien_el_del_login(db: Path) -> None:
    get = FakeGet(error=_rate_limited())
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))
    refresher.refresh(FIVE, T0)
    assert len(get.calls) == 1

    # El login llama al mismo `refresh`: dentro del enfriamiento no se pregunta.
    assert refresher.refresh([OTHER64], T0 + 299.0) == []
    assert len(get.calls) == 1

    # Pasado el Retry-After vuelve a intentarlo.
    assert refresher.refresh([OTHER64], T0 + 301.0) == [OTHER64]
    assert len(get.calls) == 2
    assert refresher.cooldown_until == T0 + 301.0 + 300.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [("300", 300.0), (None, 900.0), ("abc", 900.0), ("-5", 900.0), ("0", 900.0), ("99999999", 900.0)],
    ids=["300", "sin-cabecera", "no-numerico", "negativo", "cero", "demasiado-grande"],
)
def test_retry_after_se_usa_solo_si_es_razonable(
    db: Path, value: str | None, expected: float
) -> None:
    get = FakeGet(error=_rate_limited(value))
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))

    refresher.refresh([STEAM64], T0)

    assert refresher.cooldown_until == T0 + expected
    assert len(get.calls) == 1
