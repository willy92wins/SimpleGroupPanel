"""Rutas de login con Steam (SPEC-V3 §3) contra la app real.

Sin red y sin esperas: `app.state.steam_post` es un doble y `app.state.now` fija
el reloj. Se usa `create_app` de verdad para que pasen también la lista blanca y
el orden de despliegue de routers de `app.py`.

Puerta 4 de §14: firma falsa, `claimed_id` ajeno, `return_to` alterado, `state`
distinto, nonce repetido e `is_valid:false` → 403 y `login_failed`; Steam
simulado válido → sesión con cookies y sus atributos.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import email.message
import threading
import urllib.error
import urllib.parse
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from sgpanel import audit, sessions, steam_openid, users
from sgpanel.app import create_app
from sgpanel.config import (
    AuthConfig,
    Config,
    DayzConfig,
    IncidentsConfig,
    RconConfig,
    ServerConfig,
)
from sgpanel.routes import steam_auth

from .conftest import FIXTURES

PUBLIC = "https://panel.example.duckdns.org"
STEAM64 = "76561190000000001"
OTHER_STEAM64 = "76561190000000002"
STATE = "estado-sintetico-123"
OTHER_STATE = "estado-sintetico-999"
ENDPOINT = "https://steamcommunity.com/openid/login"
SIGNED = "op_endpoint,claimed_id,identity,return_to,response_nonce,assoc_handle"
CLIENT_IP = "203.0.113.9"
USER_AGENT = "navegador-de-test/1.0"

NOW = dt.datetime(2026, 12, 10, 12, 1, 0, tzinfo=dt.timezone.utc).timestamp()
NONCE_TIME = "2026-12-10T12:00:00Z"
#: Respuesta `check_authentication` de OpenID 2.0 bien formada.
VALID_BODY = f"ns:{steam_openid.OPENID_NS}\nis_valid:true\n"


# -- utilidades -------------------------------------------------------------


def steam_config(tmp_path: Path, *, mode: str = "steam", emergency_link: bool = False) -> Config:
    """Configuración de modo `steam` lista para `create_app` (sin `validate`)."""
    cfg = Config(path=tmp_path / "panel.toml")
    cfg.server = ServerConfig(
        bind="127.0.0.1",
        port=8443,
        data_dir=tmp_path / "data",
        public_url=PUBLIC,
        tls="proxy" if mode == "steam" else "self",
    )
    cfg.auth = AuthConfig(
        mode=mode,
        # Sin contraseña en modo steam; con hash ficticio en password (no se usa aquí).
        password_hash="" if mode == "steam" else "$argon2id$v=19$m=1,t=1,p=1$c2FsdA$ZmFrZQ",
        owner_steam64=(STEAM64,),
        idle_minutes=30,
        absolute_hours=12,
        emergency_link=emergency_link,
    )
    cfg.dayz = DayzConfig(profile_dir=FIXTURES, players_db=FIXTURES / "players.db")
    cfg.rcon = RconConfig(host="127.0.0.1", port=1, password="***", timeout=0.3)
    cfg.incidents = IncidentsConfig(interval_seconds=30.0)
    cfg.ensure_dirs()
    return cfg


class FakePost:
    """Doble del POST servidor a servidor a Steam."""

    def __init__(self, body: str = VALID_BODY, error: Exception | None = None) -> None:
        self.body = body
        self.error = error
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, data: dict[str, str]) -> str:
        self.calls.append((url, dict(data)))
        if self.error is not None:
            raise self.error
        return self.body


class BlockingPost(FakePost):
    """POST que se queda esperando hasta que el test lo libere (sin `sleep`)."""

    def __init__(self, body: str = VALID_BODY, hold: float = 10.0) -> None:
        super().__init__(body=body)
        self.hold = hold
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, url: str, data: dict[str, str]) -> str:
        self.calls.append((url, dict(data)))
        self.started.set()
        # Sin plazo, un fallo del arreglo colgaría la suite; el test siempre lo
        # libera antes de este tope cuando el código se comporta.
        self.release.wait(timeout=self.hold)
        return self.body


def idle_params(state: str = STATE, nonce: str = f"{NONCE_TIME}AAAA") -> dict[str, str]:
    """Respuesta de Steam sintética y válida (misma forma que la de §3.2)."""
    claimed = f"https://steamcommunity.com/openid/id/{STEAM64}"
    return {
        "state": state,
        "openid.ns": steam_openid.OPENID_NS,
        "openid.mode": "id_res",
        "openid.op_endpoint": ENDPOINT,
        "openid.claimed_id": claimed,
        "openid.identity": claimed,
        "openid.return_to": f"{PUBLIC}/auth/steam/return?state={state}",
        "openid.response_nonce": nonce,
        "openid.signed": SIGNED,
        "openid.assoc_handle": "1234567890",
    }


def query(params: dict[str, str]) -> str:
    return urllib.parse.urlencode(list(params.items()))


def make_client(
    cfg: Config,
    *,
    post: FakePost | None = None,
    get: object = None,
    inline_names: bool = False,
) -> TestClient:
    """Cliente con reloj y red inyectados; sin `with` (no arranca el lifespan).

    `get` es el GET del perfil de Steam (BRIEF H1) y `inline_names` ejecuta el
    refresco del nombre en el hilo del test, para no depender del hilo real.
    """
    app = create_app(cfg)
    app.state.now = lambda: NOW
    app.state.steam_post = post if post is not None else FakePost()
    if get is not None:
        app.state.steam_get = get
    if inline_names:
        app.state.name_spawn = lambda job: job()
    return TestClient(
        app,
        base_url="https://testserver",
        client=(CLIENT_IP, 12345),
        follow_redirects=False,
    )


def request_return(client: TestClient, params: dict[str, str], *, cookie: str | None = STATE, headers=None):
    """GET a `/auth/steam/return` con la cookie `sgp_oid` (o sin ella)."""
    kwargs: dict = {}
    if cookie is not None:
        kwargs["cookies"] = {steam_auth.OID_COOKIE: cookie}
    if headers:
        kwargs["headers"] = headers
    return client.get(f"/auth/steam/return?{query(params)}", **kwargs)


def set_cookie_headers(response) -> list[str]:
    return response.headers.get_list("set-cookie")


def session_rows(cfg: Config) -> list[dict]:
    sessions.init(cfg.db_path)
    conn = audit.connect(cfg.db_path)
    try:
        rows = conn.execute("SELECT * FROM user_sessions ORDER BY created_at").fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def actions(cfg: Config) -> list[dict]:
    return audit.query(cfg.db_path, limit=100)


# -- GET /auth/steam --------------------------------------------------------


def test_begin_redirects_to_steam_with_state_cookie(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    client = make_client(cfg)

    response = client.get("/auth/steam")

    assert response.status_code == 302
    location = response.headers["location"]
    parsed = urllib.parse.urlsplit(location)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == ENDPOINT
    params = urllib.parse.parse_qs(parsed.query, strict_parsing=True)
    state = params["state"][0] if "state" in params else None
    # El state va DENTRO de return_to, no como parámetro suelto del endpoint.
    assert state is None
    return_to = params["openid.return_to"][0]
    assert return_to.startswith(f"{PUBLIC}/auth/steam/return?state=")
    issued = return_to.rsplit("state=", 1)[1]
    assert params["openid.mode"] == ["checkid_setup"]
    assert params["openid.claimed_id"] == [steam_openid.IDENTIFIER_SELECT]
    assert params["openid.identity"] == [steam_openid.IDENTIFIER_SELECT]
    assert params["openid.realm"] == [f"{PUBLIC}/"]
    assert client.cookies.get(steam_auth.OID_COOKIE) == issued


def test_begin_cookie_attributes(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    client = make_client(cfg)

    response = client.get("/auth/steam")

    header = next(h for h in set_cookie_headers(response) if h.startswith(steam_auth.OID_COOKIE + "="))
    lowered = header.lower()
    assert "httponly" in lowered
    assert "secure" in lowered
    assert "samesite=lax" in lowered
    assert f"path={steam_auth.OID_COOKIE_PATH}" in lowered
    assert "max-age=600" in lowered


def test_begin_uses_public_url_not_the_host_header(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    client = make_client(cfg)

    response = client.get("/auth/steam", headers={"host": "evil.example"})

    location = urllib.parse.unquote(response.headers["location"])
    assert PUBLIC in location
    assert "evil.example" not in location


def test_begin_is_404_in_password_mode(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path, mode="password")
    client = make_client(cfg)
    assert client.get("/auth/steam").status_code == 404


def test_return_is_404_in_password_mode(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path, mode="password")
    client = make_client(cfg)
    response = client.get(f"/auth/steam/return?{query(idle_params())}")
    assert response.status_code == 404
    assert session_rows(cfg) == []


# -- éxito -----------------------------------------------------------------


def test_valid_steam_return_opens_session_and_sets_cookies(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    post = FakePost()
    client = make_client(cfg, post=post)

    response = request_return(
        client, idle_params(), headers={"user-agent": USER_AGENT}
    )

    assert response.status_code == 200, response.text
    assert '<meta http-equiv="refresh" content="0;url=/"' in response.text
    assert "<script" not in response.text.lower()
    assert len(post.calls) == 1 and post.calls[0][0] == ENDPOINT
    assert post.calls[0][1]["openid.mode"] == "check_authentication"

    # Cookie de sesión: presente, con los atributos de §3.3.
    token = client.cookies.get("sgp_session")
    assert token
    session_header = next(h for h in set_cookie_headers(response) if h.startswith("sgp_session="))
    lowered = session_header.lower()
    assert "httponly" in lowered and "secure" in lowered
    assert "samesite=lax" in lowered and "path=/" in lowered
    assert "sgp_csrf" in response.cookies

    # La sesión de la V3 existe, es `steam` y está abierta.
    rows = session_rows(cfg)
    assert len(rows) == 1
    assert rows[0]["steam64"] == STEAM64
    assert rows[0]["kind"] == "steam"
    assert rows[0]["ended_at"] is None
    assert rows[0]["ip"] == CLIENT_IP
    assert rows[0]["user_agent"] == USER_AGENT

    # El token de la cookie valida contra la tabla.
    info = sessions.validate(cfg.db_path, token, NOW, 1800.0, 43200.0, False, audit.writer)
    assert info is not None and info.steam64 == STEAM64

    # Auditoría: alta del usuario y `login_ok` con la persona y la sesión.
    assert users.get(cfg.db_path, STEAM64) is not None
    ok = [row for row in actions(cfg) if row["action"] == "login_ok"]
    assert len(ok) == 1
    assert ok[0]["steam64"] == STEAM64
    assert ok[0]["session_id"] == rows[0]["session_id"]
    assert ok[0]["ip"] == CLIENT_IP


def test_success_deletes_the_state_cookie(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    client = make_client(cfg)

    response = request_return(client, idle_params())

    assert response.status_code == 200
    deletions = [
        header
        for header in set_cookie_headers(response)
        if header.startswith(steam_auth.OID_COOKIE + "=")
    ]
    assert deletions, "no se intentó borrar sgp_oid"
    assert "max-age=0" in deletions[-1].lower()
    assert f"path={steam_auth.OID_COOKIE_PATH}" in deletions[-1].lower()


def test_second_login_from_same_account_is_a_new_session(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    first = make_client(cfg)
    assert request_return(first, idle_params()).status_code == 200
    second = make_client(cfg)
    # Otro nonce: el del primer login ya está gastado (eso lo cubre el test de replay).
    assert request_return(second, idle_params(nonce=f"{NONCE_TIME}BBBB")).status_code == 200
    assert len(session_rows(cfg)) == 2
    assert users.get(cfg.db_path, STEAM64)["last_login"] == NOW


# -- nombre de Steam tras el login (BRIEF H1 §3) ----------------------------


class FakeNameGet:
    """Doble del GET del perfil público XML (`<steamID>` con CDATA)."""

    def __init__(
        self, name: str = "DevEnSteam", error: BaseException | None = None, *, block: bool = False
    ) -> None:
        self.name = name
        self.error = error
        self.block = block
        self.calls: list[str] = []
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, url: str, timeout: float = 5.0) -> str:
        self.calls.append(url)
        self.started.set()
        if self.error is not None:
            raise self.error
        if self.block:
            self.release.wait(timeout=5.0)  # solo el test que mira el no-bloqueo
        steam64 = url.split("/profiles/", 1)[1].split("/", 1)[0]
        return (
            f"<profile><steamID64>{steam64}</steamID64>"
            f"<steamID><![CDATA[{self.name}]]></steamID></profile>"
        )


def test_login_guarda_el_nombre_de_steam_que_devuelve_el_perfil(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    get = FakeNameGet("DevEnSteam")
    client = make_client(cfg, get=get, inline_names=True)

    response = request_return(client, idle_params())

    assert response.status_code == 200, response.text
    # La página de éxito es la de siempre: el nombre no cambia la respuesta.
    assert '<meta http-equiv="refresh" content="0;url=/"' in response.text
    assert get.calls == [f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1"]
    assert users.get(cfg.db_path, STEAM64)["name"] == "DevEnSteam"


def test_login_sigue_igual_si_steam_no_da_el_nombre(tmp_path: Path) -> None:
    """El GET del nombre lanza: el login responde lo mismo y no queda nombre."""
    cfg = steam_config(tmp_path)
    get = FakeNameGet(error=OSError("sin red"))
    client = make_client(cfg, get=get, inline_names=True)

    response = request_return(client, idle_params())

    assert response.status_code == 200, response.text
    assert "sgp_session" in client.cookies
    assert len(get.calls) == 1
    user = users.get(cfg.db_path, STEAM64)
    assert user is not None and user["name"] == ""
    # El intento queda anotado: no se repite en cada login/lectura de 24 h.
    assert users.name_attempts(cfg.db_path) == {STEAM64: NOW}
    assert len(session_rows(cfg)) == 1


def test_login_no_vuelve_a_steam_durante_el_enfriamiento_de_un_429(tmp_path: Path) -> None:
    """NEON-R1 P1 #3: el login tampoco pregunta a Steam con el enfriamiento activo."""
    cfg = steam_config(tmp_path)
    headers = email.message.Message()
    headers["Retry-After"] = "300"
    error = urllib.error.HTTPError(
        f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1",
        429,
        "Too Many Requests",
        headers,
        None,
    )
    get = FakeNameGet(error=error)
    app = create_app(cfg)
    app.state.now = lambda: NOW
    app.state.steam_post = FakePost()
    app.state.steam_get = get
    app.state.name_spawn = lambda job: job()
    first = TestClient(
        app, base_url="https://testserver", client=(CLIENT_IP, 12345), follow_redirects=False
    )
    second = TestClient(
        app, base_url="https://testserver", client=(CLIENT_IP, 12345), follow_redirects=False
    )

    assert request_return(first, idle_params()).status_code == 200
    assert len(get.calls) == 1
    assert users.name_attempt_states(cfg.db_path) == {}

    # Otro login del mismo instante: el 429 global lo frena antes de tocar Steam.
    assert request_return(second, idle_params(nonce=f"{NONCE_TIME}BBBB")).status_code == 200
    assert len(get.calls) == 1, "el segundo login preguntó a Steam durante el enfriamiento"
    assert users.name_attempt_states(cfg.db_path) == {}


def test_login_no_espera_al_nombre_de_steam(tmp_path: Path) -> None:
    """Hallazgo del BRIEF H1 §3: el GET del nombre va en su hilo, no en el login.

    El hilo real está en el GET simulado hasta que el test lo libera; la vuelta
    desde Steam tiene que completarse igual, sin esperarlo.
    """
    cfg = steam_config(tmp_path)
    get = FakeNameGet("DevEnSteam", block=True)
    app = create_app(cfg)
    app.state.now = lambda: NOW
    app.state.steam_post = FakePost()
    app.state.steam_get = get
    client = TestClient(
        app, base_url="https://testserver", client=(CLIENT_IP, 12345), follow_redirects=False
    )
    finished = threading.Event()
    result: dict[str, object] = {}

    def run_login() -> None:
        try:
            result["response"] = request_return(client, idle_params())
        finally:
            finished.set()

    worker = threading.Thread(target=run_login, daemon=True)
    worker.start()
    try:
        assert get.started.wait(5.0), "el login no llegó a pedir el nombre"
        assert finished.wait(2.0), "el login esperó a que Steam diera el nombre"
        assert result["response"].status_code == 200
    finally:
        get.release.set()
        worker.join(timeout=5.0)
        app.state.name_refresher.wait(5.0)

    assert users.get(cfg.db_path, STEAM64)["name"] == "DevEnSteam"


def test_central_login_saves_the_steam_name_and_serves_it(tmp_path: Path) -> None:
    """BRIEF §5: en modo central el nombre no se pierde por el camino.

    Flujo real (lifespan incluido, que es quien crea `users` y el almacén de
    nonces): login con Steam, `users.name` escrito y `/api/me` sin tener que
    caer al «Cuenta de Steam» de la interfaz. Era la sospecha del despliegue
    real: que en el central el refresher no llegara a guardar el nombre.
    """
    from .central_helpers import make_central_config

    cfg = make_central_config(tmp_path)
    cfg.server.public_url = PUBLIC
    get = FakeNameGet("NombreCentral")
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0, clock=lambda: NOW)
    app.state.now = lambda: NOW
    app.state.steam_post = FakePost()
    app.state.steam_get = get
    app.state.name_spawn = lambda job: job()
    with TestClient(
        app,
        base_url="https://testserver.local",
        client=(CLIENT_IP, 12345),
        follow_redirects=False,
    ) as client:
        response = request_return(client, idle_params())
        assert response.status_code == 200, response.text
        me = client.get("/api/me")
        assert me.status_code == 200, me.text
        assert me.json()["steam_name"] == "NombreCentral"
        assert me.json()["name"] == "NombreCentral"

    assert get.calls == [f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1"]
    assert users.get(cfg.db_path, STEAM64)["name"] == "NombreCentral"


# -- fallos (puerta 4) -----------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "cookie", "reason", "post_body"),
    [
        ({}, STATE, "is_valid", "is_valid:false\n"),
        ({}, STATE, "is_valid", "ns:http://specs.openid.net/auth/2.0\n"),
        (
            {
                "openid.claimed_id": f"https://evil.example/openid/id/{OTHER_STEAM64}",
                "openid.identity": f"https://evil.example/openid/id/{OTHER_STEAM64}",
            },
            STATE,
            "claimed_id",
            "is_valid:true\n",
        ),
        (
            {"openid.return_to": f"{PUBLIC}/auth/steam/return?state={STATE}&evil=1"},
            STATE,
            "return_to",
            "is_valid:true\n",
        ),
        ({}, OTHER_STATE, "state", "is_valid:true\n"),
        ({}, None, "state", "is_valid:true\n"),
        ({"openid.op_endpoint": "https://evil.example/openid"}, STATE, "op_endpoint", VALID_BODY),
        ({"openid.mode": "cancel"}, STATE, "mode", VALID_BODY),
        (
            {"openid.ns": "http://openid.net/signon/1.1"},
            STATE,
            "ns",
            VALID_BODY,
        ),
        ({"openid.response_nonce": "2020-01-01T00:00:00ZAAAA"}, STATE, "nonce", VALID_BODY),
        (
            {"openid.signed": "op_endpoint,claimed_id,identity,return_to,assoc_handle"},
            STATE,
            "signed",
            VALID_BODY,
        ),
    ],
    ids=[
        "firma_falsa",
        "respuesta_basura",
        "claimed_id_ajeno",
        "return_to_alterado",
        "state_distinto",
        "state_sin_cookie",
        "op_endpoint_ajeno",
        "modo_cancel",
        "namespace_ajeno",
        "nonce_viejo",
        "signed_incompleto",
    ],
)
def test_invalid_return_is_403_without_session(
    tmp_path: Path,
    overrides: dict[str, str],
    cookie: str | None,
    reason: str,
    post_body: str,
) -> None:
    cfg = steam_config(tmp_path)
    post = FakePost(body=post_body)
    client = make_client(cfg, post=post)
    params = idle_params()
    params.update(overrides)
    expected = reason

    response = request_return(client, params, cookie=cookie)

    assert response.status_code == 403, response.text
    assert "sgp_session" not in client.cookies
    assert session_rows(cfg) == []
    # Página sin detalles: ni el motivo, ni el Steam64, ni la traza.
    assert expected not in response.text
    assert STEAM64 not in response.text
    if expected in ("state", "mode", "ns", "return_to", "op_endpoint", "claimed_id", "signed", "nonce"):
        assert post.calls == [], "no se debe preguntar a Steam si ya falló antes"
    failed = [row for row in actions(cfg) if row["action"] == "login_failed"]
    assert len(failed) == 1
    assert failed[0]["detail"] == expected
    assert failed[0]["ip"] == CLIENT_IP


def test_network_failure_is_403_and_audited(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    client = make_client(cfg, post=FakePost(error=OSError("caída")))

    response = request_return(client, idle_params())

    assert response.status_code == 403
    assert session_rows(cfg) == []
    failed = [row for row in actions(cfg) if row["action"] == "login_failed"]
    assert [row["detail"] for row in failed] == ["network"]


def test_duplicate_parameter_is_rejected(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    client = make_client(cfg)

    raw = query(idle_params()) + f"&state={STATE}"
    response = client.get(
        f"/auth/steam/return?{raw}",
        cookies={steam_auth.OID_COOKIE: STATE},
    )

    assert response.status_code == 403
    assert session_rows(cfg) == []
    failed = [row for row in actions(cfg) if row["action"] == "login_failed"]
    assert [row["detail"] for row in failed] == ["duplicate_param"]


def test_replayed_nonce_opens_no_session(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    post = FakePost()
    client = make_client(cfg, post=post)

    first = request_return(client, idle_params())
    assert first.status_code == 200
    # La cookie de estado se borra al volver y el atacante repone la misma
    # respuesta firmada: el nonce es lo único que lo distingue.
    second = request_return(client, idle_params())

    assert second.status_code == 403
    assert len(session_rows(cfg)) == 1  # solo la del primer login
    assert len(post.calls) == 2  # sí se preguntó a Steam las dos veces
    failed = [row for row in actions(cfg) if row["action"] == "login_failed"]
    assert [row["detail"] for row in failed] == ["replay"]


def test_disabled_account_is_refused_and_not_logged_in(tmp_path: Path) -> None:
    cfg = steam_config(tmp_path)
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, STEAM64, "Dev", NOW - 60)
    conn = audit.connect(cfg.db_path)
    try:
        conn.execute("UPDATE users SET disabled = 1 WHERE steam64 = ?", (STEAM64,))
        conn.commit()
    finally:
        conn.close()
    client = make_client(cfg)

    response = request_return(client, idle_params())

    assert response.status_code == 403
    assert "sgp_session" not in client.cookies
    assert session_rows(cfg) == []
    # No se registra el intento como login: `last_login` sigue siendo el de antes
    # (la comprobación explícita gana antes de `record_login`; la transaccional de
    # `open_session` es la segunda barrera, no la única).
    assert users.get(cfg.db_path, STEAM64)["last_login"] == NOW - 60
    denied = [row for row in actions(cfg) if row["action"] in ("login_denied", "login_failed")]
    assert len(denied) == 1
    assert denied[0]["steam64"] == STEAM64
    assert denied[0]["detail"] == "disabled"


# -- hallazgo 1: verificación fuera del bucle y con límite global -----------


def test_slow_verification_does_not_block_other_requests(tmp_path: Path) -> None:
    """Hallazgo 1 (P0): con una verificación lenta en curso, el panel responde.

    Todo ocurre en el mismo bucle de eventos (un solo `AsyncClient`): si el
    handler llamara a `urllib` de forma síncrona, la petición rápida no podría
    completarse hasta que el doble de Steam soltara la verificación.
    """
    cfg = steam_config(tmp_path)
    post = BlockingPost()
    app = create_app(cfg)
    app.state.now = lambda: NOW
    app.state.steam_post = post

    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://testserver"
    )
    slow = None
    try:
        slow = asyncio.run_coroutine_threadsafe(
            client.get(
                f"/auth/steam/return?{query(idle_params())}",
                cookies={steam_auth.OID_COOKIE: STATE},
            ),
            loop,
        )
        assert post.started.wait(5.0), "la verificación no llegó al POST simulado"
        fast = asyncio.run_coroutine_threadsafe(client.get("/login"), loop)
        response = fast.result(timeout=5.0)
        assert response.status_code == 200
        assert not slow.done(), "la petición rápida esperó a la verificación lenta"
        post.release.set()
        assert slow.result(timeout=5.0).status_code == 200
    finally:
        post.release.set()
        with contextlib.suppress(Exception):
            if slow is not None:
                slow.result(timeout=5.0)
        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(client.aclose(), loop).result(timeout=5.0)
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=5.0)


def test_full_verification_limit_returns_503_and_is_audited(tmp_path: Path) -> None:
    """Hallazgo 1: con el cupo global lleno, la segunda verificación es 503 rápido."""
    cfg = steam_config(tmp_path)
    post = BlockingPost(hold=1.0)
    app = create_app(cfg)
    app.state.now = lambda: NOW
    app.state.steam_post = post
    app.state.steam_verify_limit = 1  # cupo de una sola verificación simultánea
    first = TestClient(
        app, base_url="https://testserver", client=(CLIENT_IP, 12345), follow_redirects=False
    )
    second = TestClient(
        app, base_url="https://testserver", client=(CLIENT_IP, 12346), follow_redirects=False
    )

    result: dict = {}

    def run_first() -> None:
        result["response"] = request_return(first, idle_params())

    worker = threading.Thread(target=run_first, daemon=True)
    worker.start()
    try:
        assert post.started.wait(5.0), "la primera verificación no llegó a Steam"
        blocked = request_return(second, idle_params(nonce=f"{NONCE_TIME}BBBB"))
        assert blocked.status_code == 503, blocked.text
        assert 'http-equiv="refresh" content="2"' in blocked.text  # reintenta solo, misma URL
        assert "openid." not in blocked.text  # la aserción no se repite en el HTML
        assert "sgp_session" not in second.cookies
        # Sol R2 P2: el 503 por cupo lleno ocurre ANTES de llamar a Steam; conservar
        # el `state` permite recargar y reintentar sin empezar otro login.
        deletions = [
            header
            for header in set_cookie_headers(blocked)
            if header.startswith(steam_auth.OID_COOKIE + "=")
        ]
        assert deletions == [], f"el 503 no debe borrar sgp_oid: {deletions}"
        assert session_rows(cfg) == []
        failed = [row for row in actions(cfg) if row["action"] == "login_failed"]
        assert [row["detail"] for row in failed] == ["busy"]
        assert failed[0]["ip"] == CLIENT_IP
        assert len(post.calls) == 1  # la rechazada no preguntó a Steam
    finally:
        post.release.set()
        worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert result["response"].status_code == 200
    assert len(session_rows(cfg)) == 1


def test_verification_has_a_total_deadline(tmp_path: Path) -> None:
    """Hallazgo 1: la verificación entera tiene plazo; al agotarse, 403 auditado."""
    cfg = steam_config(tmp_path)
    post = BlockingPost(hold=0.2)  # el hilo termina poco después del plazo
    app = create_app(cfg)
    app.state.now = lambda: NOW
    app.state.steam_post = post
    app.state.steam_verify_timeout = 0.05
    client = TestClient(
        app, base_url="https://testserver", client=(CLIENT_IP, 12345), follow_redirects=False
    )
    try:
        response = request_return(client, idle_params())
    finally:
        post.release.set()

    assert response.status_code == 403
    assert "Steam tardó demasiado" in response.text
    assert "sgp_session" not in client.cookies
    assert session_rows(cfg) == []
    failed = [row for row in actions(cfg) if row["action"] == "login_failed"]
    assert [row["detail"] for row in failed] == ["timeout"]


def test_nonce_is_not_consumed_after_the_deadline(tmp_path: Path) -> None:
    """Sol R2 P2: si el plazo vence, el hilo no puede gastar el nonce después.

    El consumo se hace en el flujo principal, ya con la respuesta del hilo: si la
    petición abandonó por plazo, el resultado que llega tarde no toca la BD.
    """
    cfg = steam_config(tmp_path)
    post = BlockingPost(hold=0.2)
    app = create_app(cfg)
    app.state.now = lambda: NOW
    app.state.steam_post = post
    app.state.steam_verify_timeout = 0.05
    consumed: list[tuple[str, str]] = []
    app.state.consume_nonce = lambda endpoint, nonce: (
        consumed.append((endpoint, nonce)) or True
    )
    client = TestClient(
        app, base_url="https://testserver", client=(CLIENT_IP, 12345), follow_redirects=False
    )

    response = request_return(client, idle_params())
    assert response.status_code == 403
    # Deja que el hilo termine de verdad (suelta Steam y libera su cupo) antes de mirar.
    post.release.set()
    limiter = app.state.steam_verify_limiter
    assert limiter.acquire(timeout=5.0), "el hilo tardío no soltó el cupo"
    limiter.release()

    assert consumed == [], "el nonce se consumió después de vencer el plazo"
    assert session_rows(cfg) == []
