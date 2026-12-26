"""Núcleo de autenticación V3: sesión Steam, middleware de red y barrido.

Cubre el encargo del carril x01 (SPEC-V3 §2, §5, §7, §11 y §13):

- `deps._steam_principal`: cookie → `user_sessions`, dueño, permisos efectivos, cuenta
  deshabilitada, emergencia y actividad humana (GET vs. POST de acción).
- `create_app` en modo `steam`: `/login` sin contraseña, `/logout` con `sessions.close`,
  `POST /api/session/touch`, barrido en el lifespan y purga diaria de la auditoría.
- Middleware de red: IP real tras proxy de confianza, límites por IP y de login, 413.
- Arranque fail-closed: una ruta sin política hace fallar `create_app`.

Sin red y sin `time.sleep`: el reloj se inyecta (`create_app(clock=...)`) y las sesiones se
abren con `sessions.open_session(now=...)`. Cuentas sintéticas (`7656119000000000x`).
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import socket
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter
from starlette.requests import Request
from starlette.testclient import TestClient

from sgpanel import __version__
from sgpanel import audit, deps, routes as routes_mod, sessions, users
from sgpanel import __main__ as panel_main
from sgpanel.app import create_app, unprotected_routes
from sgpanel.auditmodel import Actor, null_writer
from sgpanel.config import (
    AuthConfig,
    Config,
    DayzConfig,
    RateLimitConfig,
    RconConfig,
    ResetConfig,
    ServerConfig,
)

from .conftest import FIXTURES, PASSWORD, logged_client, make_config

OWNER = "76561190000000001"
MEMBER = "76561190000000002"
STRANGER = "76561190000000003"
NOW = 1_766_000_000.0  # reloj fijo de los tests (segundos unix)
IDLE_S = 1800.0  # auth.idle_minutes = 30
ABSOLUTE_S = 43200.0  # auth.absolute_hours = 12
IP = "203.0.113.7"
UA = "pytest-agent/1.0"


# -- utilidades ------------------------------------------------------------


def steam_config(
    tmp_path: Path, *, per_ip: int = 1000, login: int = 1000, emergency_link: bool = True
) -> Config:
    """Configuración de modo `steam` (dos dueños posibles, límites altos por defecto).

    `emergency_link=True` es lo que hace falta para que una sesión `kind="emergency"`
    ya emitida siga valiendo (§12); el test del hallazgo 11 lo apaga.
    """
    cfg = Config(path=tmp_path / "panel.toml")
    cfg.server = ServerConfig(
        bind="127.0.0.1",
        port=0,
        data_dir=tmp_path / "data",
        public_url="https://panel.example.test",
        trusted_proxies=("127.0.0.1/32", "::1/128"),
        tls="proxy",
    )
    cfg.auth = AuthConfig(
        mode="steam",
        owner_steam64=(OWNER,),
        idle_minutes=30,
        absolute_hours=12,
        emergency_link=emergency_link,
    )
    cfg.dayz = DayzConfig(
        profile_dir=FIXTURES,
        players_db=FIXTURES / "players.db",
        adm_glob="*.ADM",
    )
    cfg.rcon = RconConfig(host="127.0.0.1", port=1, password="***", timeout=0.2)
    cfg.reset = ResetConfig(mode="pending")
    cfg.ratelimit = RateLimitConfig(
        per_ip_per_minute=per_ip, login_per_ip_per_minute=login
    )
    cfg.ensure_dirs()
    return cfg


def build_app(cfg: Config, *, clock=None, sweep_interval: float = 0.0):
    """`create_app` sin sondeos de fondo; el reloj y el barrido son inyectables."""
    return create_app(
        cfg,
        queued_poll_interval=None,
        incidents_interval=0,
        clock=clock if clock is not None else (lambda: NOW),
        sweep_interval=sweep_interval,
    )


@contextlib.contextmanager
def steam_client(cfg: Config, *, app=None, client=("testclient", 50000)):
    app = app if app is not None else build_app(cfg)
    with TestClient(app, base_url="https://testserver", client=client) as http:
        yield app, http


def seed_user(db: Path, steam64: str, name: str = "", grants: tuple[str, ...] = ()) -> None:
    """Alta sintética en `users` (+ concesiones), como haría el login de Steam."""
    users.init(db)
    users.record_login(db, steam64, name, NOW)
    for perm in grants:
        users.grant(db, steam64, perm, Actor(steam64=OWNER, session_id="", ip=IP), NOW, null_writer)


def open_steam_session(
    db: Path, steam64: str, *, now: float = NOW, kind: str = "steam", ip: str = IP
) -> tuple[str, str]:
    """Abre sesión de V3 y devuelve `(token, session_id)`."""
    token, info = sessions.open_session(db, steam64, kind, ip, UA, now, audit.writer)
    return token, info.session_id


def session_row(db: Path, session_id: str) -> sqlite3.Row:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            "SELECT * FROM user_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()


def audit_rows(db: Path, action: str | None = None) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        if action is None:
            rows = conn.execute("SELECT * FROM audit ORDER BY id").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM audit WHERE action = ? ORDER BY id", (action,)
            ).fetchall()
        return list(rows)
    finally:
        conn.close()


def use_cookie(client: TestClient, token: str) -> None:
    client.cookies.set(deps.SESSION_COOKIE, token)


def csrf_header(client: TestClient) -> dict[str, str]:
    """CSRF de la sesión de navegador (la emite `GET /login`, §3.3)."""
    client.get("/login")
    return {"X-CSRF-Token": client.cookies.get(deps.CSRF_COOKIE) or ""}


def fake_app_request(app, *, token: str | None = None, method: str = "GET", path: str = "/api/state"):
    """`Request` mínimo para llamar a `_steam_principal` sin servidor HTTP."""
    headers: list[tuple[bytes, bytes]] = []
    if token is not None:
        headers.append((b"cookie", f"{deps.SESSION_COOKIE}={token}".encode()))
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "query_string": b"",
            "headers": headers,
            "client": (IP, 4567),
            "scheme": "https",
            "server": ("testserver", 443),
            "root_path": "",
            "app": app,
        }
    )


def principal_of(app, token: str | None, *, method: str = "GET", path: str = "/api/state"):
    return asyncio.run(deps._steam_principal(fake_app_request(app, token=token, method=method, path=path)))


# -- 1. modo steam: sin contraseña en la web (§2 y §12) --------------------


def test_get_login_still_served_and_post_login_is_404(tmp_path: Path):
    cfg = steam_config(tmp_path)
    with steam_client(cfg) as (_app, client):
        page = client.get("/login")
        assert page.status_code == 200
        assert "sgp_csrf" in page.headers.get("set-cookie", "")
        assert client.post("/login", data={"password": PASSWORD}).status_code == 404


def test_without_cookie_api_401_and_html_redirects(tmp_path: Path):
    cfg = steam_config(tmp_path)
    with steam_client(cfg) as (_app, client):
        assert client.get("/api/state").status_code == 401
        assert client.post("/api/session/touch").status_code == 401
        root = client.get("/", follow_redirects=False)
        assert root.status_code == 303 and root.headers["location"] == "/login"


def test_valid_steam_cookie_reaches_the_panel(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, _sid = open_steam_session(cfg.db_path, MEMBER)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 200
        page = client.get("/")
        assert page.status_code == 200
        assert f">v{__version__}<" in page.text


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/static/app.css"])
def test_the_browser_keeps_the_files_and_asks_each_time(tmp_path: Path, path: str):
    """Abrir el panel eran 1,3 MB cada vez. Si nada ha cambiado se contesta 304; sin sesión, a la entrada."""
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, _sid = open_steam_session(cfg.db_path, MEMBER)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        first = client.get(path)
        assert (first.status_code, first.headers["cache-control"]) == (200, "private, no-cache")
        mine = {"If-None-Match": first.headers["etag"]}
        again = client.get(path, headers=mine)
        assert (again.status_code, again.content) == (304, b"")
        assert "content-security-policy" in again.headers
        changed = client.get(path, headers={"If-None-Match": 'W/"la de otra version"'})
        assert (changed.status_code, changed.content) == (200, first.content)
        client.cookies.clear()
        assert client.get(path, headers=mine, follow_redirects=False).status_code == 303


# -- 2. sesión: deshabilitado, inactividad, touch, logout (§5) -------------


def test_disabled_account_is_401(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, _sid = open_steam_session(cfg.db_path, MEMBER)
    # Deshabilitar sin cerrar sesiones: la comprobación que se prueba es la de la petición.
    users.set_disabled(
        cfg.db_path,
        MEMBER,
        True,
        Actor(steam64=OWNER, session_id="", ip=IP),
        NOW,
        null_writer,
        lambda conn, steam64, now: 0,
    )
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 401
    assert principal_of(app, token) is None


def test_unknown_account_is_401(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    token, _sid = open_steam_session(cfg.db_path, STRANGER)  # sin ficha en `users`
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 401


def test_idle_timeout_is_401_and_writes_one_session_end(tmp_path: Path):
    cfg = steam_config(tmp_path)
    clock = {"t": NOW}
    app = build_app(cfg, clock=lambda: clock["t"])
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, sid = open_steam_session(cfg.db_path, MEMBER)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 200  # viva al abrir
        clock["t"] = NOW + 31 * 60  # 31 min sin actividad humana
        assert client.get("/api/state").status_code == 401
    row = session_row(cfg.db_path, sid)
    assert row["end_reason"] == "idle_timeout"
    # La hora registrada es la del vencimiento (last_activity + idle), no la de detección.
    assert float(row["ended_at"]) == pytest.approx(NOW + IDLE_S)
    events = [r for r in audit_rows(cfg.db_path, "session_end") if r["target"] == f"session:{sid}"]
    assert len(events) == 1
    assert events[0]["detail"] == "idle_timeout"
    assert float(events[0]["at"]) == pytest.approx(NOW + IDLE_S)


def test_touch_renews_activity_and_get_does_not(tmp_path: Path):
    cfg = steam_config(tmp_path)
    clock = {"t": NOW}
    app = build_app(cfg, clock=lambda: clock["t"])
    seed_user(cfg.db_path, MEMBER, "Miembro")
    opened = NOW - 20 * 60  # última actividad humana hace 20 min
    token, sid = open_steam_session(cfg.db_path, MEMBER, now=opened)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 200
        # El sondeo solo mueve `last_seen`: la actividad humana sigue siendo la del login.
        assert float(session_row(cfg.db_path, sid)["last_activity"]) == pytest.approx(opened)

        headers = csrf_header(client)
        touched = client.post("/api/session/touch", headers=headers, follow_redirects=False)
        assert touched.status_code == 200 and touched.json() == {"ok": True}
        assert float(session_row(cfg.db_path, sid)["last_activity"]) == pytest.approx(NOW)

        # Sin el touch, a las 25 min más la sesión habría vencido por inactividad.
        clock["t"] = NOW + 25 * 60
        assert client.get("/api/state").status_code == 200


def test_touch_requires_csrf(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, _sid = open_steam_session(cfg.db_path, MEMBER)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.post("/api/session/touch", follow_redirects=False).status_code == 403


def test_post_rejected_by_csrf_is_not_activity(tmp_path: Path):
    """Sol #10: un POST sin token CSRF válido no renueva `last_activity`.

    Antes, cualquier método distinto de GET contaba como actividad humana antes de
    comprobar el CSRF: un POST del mismo sitio (rechazado con 403) prolongaba la sesión
    hasta el tope absoluto.
    """
    cfg = steam_config(tmp_path)
    clock = {"t": NOW}
    app = build_app(cfg, clock=lambda: clock["t"])
    seed_user(cfg.db_path, MEMBER, "Miembro")
    opened = NOW - 20 * 60  # última actividad humana hace 20 min
    token, sid = open_steam_session(cfg.db_path, MEMBER, now=opened)

    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)

        # Sin cabecera CSRF: 403 y la sesión solo avanza `last_seen`.
        # (`abs=`: en marcas unix la tolerancia relativa de pytest.approx se come
        # diferencias de cientos de segundos.)
        assert client.post("/api/session/touch", follow_redirects=False).status_code == 403
        row = session_row(cfg.db_path, sid)
        assert float(row["last_activity"]) == pytest.approx(opened, abs=1e-6)
        assert float(row["last_seen"]) == pytest.approx(NOW, abs=1e-6)

        # Tampoco un POST de acción rechazado por CSRF cuenta como actividad.
        clock["t"] = NOW + 60
        assert client.post(f"/api/players/{MEMBER}/kick", follow_redirects=False).status_code == 403
        assert float(session_row(cfg.db_path, sid)["last_activity"]) == pytest.approx(opened, abs=1e-6)

        # Con el token correcto, sí: la comprobación no bloquea la actividad legítima.
        headers = csrf_header(client)
        clock["t"] = NOW + 120
        assert client.post("/api/session/touch", headers=headers, follow_redirects=False).status_code == 200
        assert float(session_row(cfg.db_path, sid)["last_activity"]) == pytest.approx(NOW + 120, abs=1e-6)

        # Y la sesión sigue viva pasada la inactividad contada desde `opened`.
        clock["t"] = NOW + 120 + 25 * 60
        assert client.get("/api/state").status_code == 200


def test_logout_closes_session_and_audits(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, sid = open_steam_session(cfg.db_path, MEMBER)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        headers = csrf_header(client)
        response = client.post("/logout", headers=headers, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/login"
        assert "sgp_session" in response.headers.get("set-cookie", "")
        # Tras el cierre, la cookie ya no vale.
        assert client.get("/api/state").status_code == 401

    row = session_row(cfg.db_path, sid)
    assert row["end_reason"] == "logout"
    assert float(row["ended_at"]) == pytest.approx(NOW)
    events = [r for r in audit_rows(cfg.db_path, "session_end") if r["target"] == f"session:{sid}"]
    assert len(events) == 1
    assert events[0]["detail"] == "logout"
    assert events[0]["steam64"] == MEMBER
    assert events[0]["session_id"] == sid


def test_emergency_session_is_owner(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    users.init(cfg.db_path)
    token, _sid = open_steam_session(cfg.db_path, "", kind="emergency")
    principal = principal_of(app, token)
    assert principal is not None
    assert principal.kind == "emergency" and principal.owner and principal.steam64 == ""
    assert principal.has("perms.grant") and principal.has("users.view")
    assert principal.actor().label == "emergency"
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 200


def test_emergency_session_dies_when_the_channel_is_switched_off(tmp_path: Path):
    """Sol #11: apagar `emergency_link` anula las sesiones de emergencia ya emitidas.

    El flag se comprobaba solo al canjear el enlace; tras reiniciar con
    `emergency_link = false`, una cookie de emergencia vigente seguía siendo dueño.
    """
    cfg = steam_config(tmp_path)  # emergency_link = True
    app = build_app(cfg)
    users.init(cfg.db_path)
    token, sid = open_steam_session(cfg.db_path, "", kind="emergency")
    assert principal_of(app, token) is not None

    # El dueño apaga el canal y reinicia el panel: la cookie emitida deja de valer.
    cfg.auth.emergency_link = False
    off_app = build_app(cfg)

    assert principal_of(off_app, token) is None
    row = session_row(cfg.db_path, sid)
    assert row["ended_at"] is not None
    assert row["end_reason"] == "revoked"
    assert float(row["ended_at"]) == pytest.approx(NOW)
    events = [r for r in audit_rows(cfg.db_path, "session_end") if r["target"] == f"session:{sid}"]
    assert len(events) == 1 and events[0]["detail"] == "revoked"

    # Idempotente: una segunda petición con la misma cookie no duplica el cierre.
    assert principal_of(off_app, token) is None
    assert len([r for r in audit_rows(cfg.db_path, "session_end") if r["target"] == f"session:{sid}"]) == 1

    with steam_client(cfg, app=off_app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 401


def test_restart_with_the_channel_off_revokes_unused_emergency_sessions(tmp_path: Path):
    """Sol (ronda 2): una cookie de emergencia sin usar durante el apagado no revive al reactivar.

    El cierre al presentar la cookie solo actúa si alguien la usa con el canal
    apagado. Si nadie la usa y el canal vuelve a encenderse antes de que venza,
    la sesión seguía abierta. El arranque con `emergency_link = false` la revoca.
    """
    cfg = steam_config(tmp_path)  # emergency_link = True
    app = build_app(cfg)  # crea las tablas (auditoría incluida), como el arranque real
    users.init(cfg.db_path)
    token, sid = open_steam_session(cfg.db_path, "", kind="emergency")

    # El canal se apaga y nadie usa la cookie durante ese periodo.
    cfg.auth.emergency_link = False
    assert deps.revoke_emergency_sessions(cfg, NOW) == 1
    row = session_row(cfg.db_path, sid)
    assert row["ended_at"] is not None and row["end_reason"] == "revoked"
    assert float(row["ended_at"]) == pytest.approx(NOW)
    events = [r for r in audit_rows(cfg.db_path, "session_end") if r["target"] == f"session:{sid}"]
    assert len(events) == 1 and events[0]["detail"] == "revoked"

    # El canal se reactiva antes de que la sesión hubiera vencido: la cookie ya no vale.
    cfg.auth.emergency_link = True
    app = build_app(cfg)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 401
    assert principal_of(app, token) is None


def test_startup_emergency_sweep_is_a_noop_while_the_channel_is_on(tmp_path: Path):
    """Con el canal encendido, el arranque no toca las sesiones de emergencia."""
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    users.init(cfg.db_path)
    token, _sid = open_steam_session(cfg.db_path, "", kind="emergency")

    assert deps.revoke_emergency_sessions(cfg, NOW) == 0
    assert principal_of(app, token) is not None


# -- 3. permisos efectivos (deps._steam_principal) -------------------------


def test_owner_has_every_permission(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, OWNER, "Dueño")
    token, sid = open_steam_session(cfg.db_path, OWNER)
    principal = principal_of(app, token)
    assert principal is not None
    assert principal.kind == "steam" and principal.owner is True
    assert principal.name == "Dueño" and principal.session_id == sid
    assert principal.has("perms.grant") and principal.actor().steam64 == OWNER


def test_member_gets_exactly_the_granted_permissions(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro", grants=("players.view", "map.view"))
    token, _sid = open_steam_session(cfg.db_path, MEMBER)
    principal = principal_of(app, token)
    assert principal is not None
    assert principal.owner is False
    assert principal.perms == frozenset({"players.view", "map.view"})
    assert principal.has("map.view") and not principal.has("players.kick")
    assert sum(principal.has(perm) for perm in sorted(principal.perms)) == 2


def test_actor_text_adds_steam64_only_in_steam_mode():
    principal = deps.Principal(MEMBER, "s1", "steam", False, frozenset(), "1.2.3.4")
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/players/x/kick",
            "headers": [],
            "client": ("1.2.3.4", 1234),
            "app": SimpleNamespace(state=SimpleNamespace()),
        }
    )
    request.state.principal = principal
    text = deps.actor(request, principal)
    assert text.startswith("ip=1.2.3.4 session=s1")
    assert text.endswith(f"steam64={MEMBER}")

    password = deps.Principal("", "s2", "password", True, frozenset(), "1.2.3.4")
    request.state.principal = password
    assert deps.actor(request, password) == "ip=1.2.3.4 session=s2"


# -- 4. middleware de red (§11) -------------------------------------------


def test_rate_limit_per_ip_is_429(tmp_path: Path):
    cfg = steam_config(tmp_path, per_ip=2)
    with steam_client(cfg) as (_app, client):
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/state").status_code == 429


def test_rate_limit_on_login_is_429(tmp_path: Path):
    cfg = steam_config(tmp_path, login=1)
    with steam_client(cfg) as (_app, client):
        assert client.get("/login").status_code == 200
        assert client.get("/login").status_code == 429


def test_forwarded_for_only_from_trusted_proxy(tmp_path: Path):
    # Proxy de confianza: cada X-Forwarded-For es una clave distinta del cubo.
    cfg = steam_config(tmp_path, per_ip=1, login=1000)
    with steam_client(cfg, client=("127.0.0.1", 40001)) as (_app, client):
        assert client.get("/api/state", headers={"X-Forwarded-For": "198.51.100.9"}).status_code == 401
        assert client.get("/api/state", headers={"X-Forwarded-For": "198.51.100.10"}).status_code == 401
        assert client.get("/api/state", headers={"X-Forwarded-For": "198.51.100.9"}).status_code == 429

    # Peer no confiable: la cabecera se ignora y todos comparten el cubo del peer.
    cfg = steam_config(tmp_path / "untrusted", per_ip=1, login=1000)
    with steam_client(cfg, client=("198.51.100.50", 40002)) as (_app, client):
        assert client.get("/api/state", headers={"X-Forwarded-For": "198.51.100.9"}).status_code == 401
        assert client.get("/api/state", headers={"X-Forwarded-For": "198.51.100.10"}).status_code == 429


def test_body_over_limit_is_413(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, _sid = open_steam_session(cfg.db_path, MEMBER)
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        response = client.post(
            f"/api/players/{STRANGER}/kick",
            content=b"x" * (64 * 1024 + 1),
            headers={"content-type": "application/json"},
            follow_redirects=False,
        )
        assert response.status_code == 413


# -- 5. arranque: barrido, purga y fail-closed (§5, §6 y §7) ---------------


def test_lifespan_sweeps_expired_sessions_at_startup(tmp_path: Path):
    cfg = steam_config(tmp_path)
    app = build_app(cfg)
    seed_user(cfg.db_path, MEMBER, "Miembro")
    token, sid = open_steam_session(cfg.db_path, MEMBER, now=NOW - 3600)
    # Ninguna petición: el cierre lo tiene que hacer el barrido del arranque del lifespan.
    with steam_client(cfg, app=app):
        pass
    row = session_row(cfg.db_path, sid)
    assert row["end_reason"] == "idle_timeout"
    assert float(row["ended_at"]) == pytest.approx(NOW - 3600 + IDLE_S)
    events = [r for r in audit_rows(cfg.db_path, "session_end") if r["target"] == f"session:{sid}"]
    assert len(events) == 1 and events[0]["detail"] == "idle_timeout"

    # Y la cookie ya no abre nada.
    with steam_client(cfg, app=app) as (_app, client):
        use_cookie(client, token)
        assert client.get("/api/state").status_code == 401


def test_daily_purge_runs_once_per_day(tmp_path: Path):
    cfg = steam_config(tmp_path)
    panel = build_app(cfg).state.panel
    audit.log(cfg.db_path, "antigua", at=NOW - 200 * 86400)  # fuera de retención (180 d)
    audit.log(cfg.db_path, "reciente", at=NOW - 86400)
    assert panel.maintenance(NOW)["purged"] >= 1
    actions = {row["action"] for row in audit_rows(cfg.db_path)}
    assert "antigua" not in actions and "reciente" in actions
    # Mismo día UTC: aunque haya algo que purgar, la segunda pasada no lo toca.
    audit.log(cfg.db_path, "antigua2", at=NOW - 200 * 86400)
    assert panel.maintenance(NOW)["purged"] == 0
    assert "antigua2" in {row["action"] for row in audit_rows(cfg.db_path)}
    # Al día siguiente, sí.
    assert panel.maintenance(NOW + 86400)["purged"] >= 1
    assert "antigua2" not in {row["action"] for row in audit_rows(cfg.db_path)}


def test_every_route_has_a_policy_in_steam_mode(tmp_path: Path):
    app = build_app(steam_config(tmp_path))
    assert unprotected_routes(app) == []
    paths = {(method, route.path) for route in app.routes for method in (route.methods or ())}
    assert ("POST", "/api/session/touch") in paths


def test_route_without_policy_fails_startup(tmp_path: Path, monkeypatch):
    rogue = APIRouter()

    @rogue.get("/api/sin-politica")
    async def sin_politica():
        return {"ok": True}

    monkeypatch.setattr(routes_mod, "ALL_ROUTERS", routes_mod.ALL_ROUTERS + (rogue,))
    with pytest.raises(RuntimeError, match="sin auth"):
        build_app(steam_config(tmp_path))


# -- 6. modo password: exactamente V2 -------------------------------------


def test_password_mode_is_unchanged(tmp_path: Path):
    cfg = make_config(tmp_path)
    assert cfg.auth_mode == "password"
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    assert unprotected_routes(app) == []
    in_db = sqlite3.connect(str(cfg.db_path)).execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'user_sessions'"
    ).fetchone()
    with TestClient(app, base_url="https://testserver") as client:
        # Sin límite de peticiones en modo password: 15 visitas al login, todas servidas.
        for _ in range(15):
            assert client.get("/login").status_code == 200
        assert in_db is None or in_db[0] == "user_sessions"

    with logged_client(cfg) as client:
        csrf = client.cookies.get("sgp_csrf")
        touched = client.post(
            "/api/session/touch", headers={"X-CSRF-Token": csrf}, follow_redirects=False
        )
        assert touched.status_code == 200 and touched.json() == {"ok": True}
        logged_out = client.post(
            "/logout", headers={"X-CSRF-Token": csrf}, follow_redirects=False
        )
        assert logged_out.status_code == 303
        assert client.get("/api/state").status_code == 401


def test_login_page_receives_the_auth_mode(tmp_path: Path, monkeypatch):
    """La plantilla de login recibe {{MODE}} para elegir Steam o contraseña."""
    from sgpanel import deps

    seen: dict[str, str] = {}
    real_render = deps.render

    def spy(template, replacements):
        seen.update(replacements)
        return real_render(template, replacements)

    monkeypatch.setattr("sgpanel.routes.auth_pages.render", spy)
    cfg = steam_config(tmp_path)
    with steam_client(cfg) as (_app, http):
        assert http.get("/login").status_code == 200
    assert seen["MODE"] == "steam"


# -- 7. arranque: log de acceso y peticiones simultáneas (Sol #2 y #14) ----


def _panel_toml(tmp_path: Path, *, port: int = 8443) -> Path:
    """`panel.toml` mínimo válido en modo steam detrás de proxy (sin TLS propio)."""
    path = tmp_path / "panel.toml"
    path.write_text(
        "[server]\n"
        'bind = "127.0.0.1"\n'
        f"port = {port}\n"
        f'data_dir = "{(tmp_path / "data").as_posix()}"\n'
        'public_url = "https://panel.example.test"\n'
        'tls = "proxy"\n'
        "\n[auth]\n"
        'mode = "steam"\n'
        'owner_steam64 = ["76561190000000001"]\n'
        "\n[dayz]\n"
        f'profile_dir = "{FIXTURES.as_posix()}"\n',
        encoding="utf-8",
    )
    return path


def test_serve_turns_off_the_access_log_without_a_global_concurrency_cap(
    tmp_path: Path, monkeypatch
):
    """Sol #2 y R2 P0: Uvicorn no registra URIs ni impone un cupo global.

    El log de acceso de Uvicorn escribe la URI completa, y la query de
    `/auth/steam/return` (`state`) o de `/auth/emergency` (`t`) es una credencial
    todavía utilizable si la petición no llega al handler (un 429 antes).
    `limit_concurrency` hacía que una IP sin sesión dejara al panel en 503: el
    tope de subidas es ahora por IP dentro de `NetGate`.
    """
    config_path = _panel_toml(tmp_path)
    seen: dict[str, object] = {}

    def fake_run(app, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr("uvicorn.run", fake_run)
    monkeypatch.setattr(panel_main, "_port_taken", lambda host, port: False)  # da igual lo que haya en este equipo
    monkeypatch.setattr("sgpanel.app.create_app", lambda cfg: object())

    assert panel_main._serve(["--config", str(config_path)]) == 0

    assert seen["access_log"] is False
    assert "limit_concurrency" not in seen, "el cupo global de Uvicorn se retiró (Sol R2 P0)"
    # El resto del arranque no cambia.
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8443
    assert seen["proxy_headers"] is False


def test_a_second_panel_leaves_the_first_one_alone(tmp_path: Path, monkeypatch, capsys):
    """Al arrancar se cierra en la base lo que quedó a medias. Con otro en marcha, sería lo que él tiene abierto."""
    monkeypatch.setattr("sgpanel.app.create_app", lambda cfg: pytest.fail("no tenía que llegar"))
    with socket.create_server(("127.0.0.1", 0)) as first:
        port = first.getsockname()[1]
        assert panel_main._serve(["--config", str(_panel_toml(tmp_path, port=port))]) == 1
    out, err = capsys.readouterr()
    assert f"127.0.0.1:{port} ya está en uso" in err and not (tmp_path / "data").exists()
    # Y en el log, que se va acumulando, queda la hora de cada arranque.
    assert re.fullmatch(rf"\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d SimpleGroup Panel v{re.escape(__version__)}\n", out)


def test_app_startup_with_the_channel_off_revokes_emergency_sessions(tmp_path: Path):
    """El arranque real (lifespan) llama a la revocación: no basta con que la función exista."""
    cfg = steam_config(tmp_path)
    build_app(cfg)
    users.init(cfg.db_path)
    token, sid = open_steam_session(cfg.db_path, "", kind="emergency")
    cfg.auth.emergency_link = False
    with steam_client(cfg) as (_app, _client):
        pass  # solo el arranque
    row = session_row(cfg.db_path, sid)
    assert row["ended_at"] is not None and row["end_reason"] == "revoked"
