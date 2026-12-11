"""auth.py + gates 3/4: sesiones, bloqueo por IP, CSRF y auth global."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import audit
from sgpanel.app import create_app, unprotected_routes
from sgpanel.auth import AuthService, csrf_matches, hash_password, new_csrf_token, verify_password
from sgpanel.config import AuthConfig, ConfigError

from .conftest import PASSWORD, make_config


def test_hash_and_verify_roundtrip():
    hashed = hash_password("una-clave-de-prueba")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "una-clave-de-prueba")
    assert not verify_password(hashed, "otra")
    assert not verify_password("", "una-clave-de-prueba")
    assert not verify_password(hashed, "")


def test_sessions_stored_hashed_and_expiry(tmp_path: Path):
    db = tmp_path / "panel.db"
    svc = AuthService(db, AuthConfig(password_hash=hash_password(PASSWORD), session_hours=1))
    token, remaining = svc.login("10.0.0.1", PASSWORD)
    assert token and remaining == 0.0
    session = svc.validate_session(token)
    assert session is not None and session.ip == "10.0.0.1"
    stored = sqlite3.connect(str(db)).execute("SELECT token_hash FROM sessions").fetchone()[0]
    assert stored != token and len(stored) == 64  # solo el hash sha256
    assert svc.validate_session(token, now=time.time() + 2 * 3600) is None  # expirada
    svc.delete_session(token)
    assert svc.validate_session(token) is None


def test_lockout_after_max_failures_service(tmp_path: Path):
    svc = AuthService(tmp_path / "panel.db", AuthConfig(password_hash=hash_password(PASSWORD), max_failures=5, lockout_minutes=15))
    now = time.time()
    for _ in range(5):
        token, _ = svc.login("10.0.0.9", "incorrecta", now=now)
        assert token is None
    token, remaining = svc.login("10.0.0.9", PASSWORD, now=now)  # correcta, pero bloqueada
    assert token is None and remaining > 0
    assert svc.login("10.0.0.10", PASSWORD, now=now)[0] is not None  # otra IP no hereda el bloqueo


def test_csrf_tokens():
    token = new_csrf_token()
    assert csrf_matches(token, token)
    assert not csrf_matches(token, token + "x")
    assert not csrf_matches(None, token)
    assert not csrf_matches(token, None)


def test_validate_fails_closed(tmp_path: Path):
    cfg = make_config(tmp_path, password_hash="")
    with pytest.raises(ConfigError, match="password_hash"):
        cfg.validate()


def test_unauthenticated_api_is_401(tmp_path: Path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/audit").status_code == 401
        root = client.get("/", follow_redirects=False)
        assert root.status_code == 303 and root.headers["location"] == "/login"


def test_every_non_whitelist_route_requires_session(tmp_path: Path):
    app = create_app(make_config(tmp_path))
    assert unprotected_routes(app) == []  # gate 3: por defecto denegar


def _attempt(client: TestClient, password: str):
    csrf = client.get("/login").cookies.get("sgp_csrf")
    return client.post("/login", data={"password": password, "csrf_token": csrf}, follow_redirects=False)


def test_lockout_429_on_sixth_attempt_even_if_correct(tmp_path: Path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, base_url="https://testserver") as client:
        for _ in range(5):
            assert _attempt(client, "incorrecta").status_code == 401
        sixth = _attempt(client, PASSWORD)
        assert sixth.status_code == 429  # gate 4


def test_login_without_csrf_is_403(tmp_path: Path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, base_url="https://testserver") as client:
        client.get("/login")
        response = client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
        assert response.status_code == 403


def test_login_ok_sets_secure_session_cookie(tmp_path: Path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, base_url="https://testserver") as client:
        response = _attempt(client, PASSWORD)
        assert response.status_code == 303
        cookie = response.headers["set-cookie"]
        assert "sgp_session=" in cookie and "HttpOnly" in cookie and "Secure" in cookie
        assert "samesite=strict" in cookie.lower()
        assert client.get("/api/state").status_code == 200


def test_actions_require_csrf(tmp_path: Path):
    from .conftest import logged_client

    cfg = make_config(tmp_path)
    with logged_client(cfg) as client:
        response = client.post("/api/players/76561190000000001/kick", json={}, follow_redirects=False)
        assert response.status_code == 403


def test_audit_records_login(tmp_path: Path):
    cfg = make_config(tmp_path)
    from .conftest import logged_client

    with logged_client(cfg):
        pass
    actions = [entry["action"] for entry in audit.recent(cfg.db_path, 10)]
    assert "login" in actions


def test_favicon_is_public_and_linked_from_every_page(tmp_path: Path):
    """La pestaña lleva el icono de Nexo también en la página de entrada (sin sesión)."""
    app = create_app(make_config(tmp_path))
    with TestClient(app, base_url="https://testserver") as client:
        icon = client.get("/static/favicon.svg")
        assert icon.status_code == 200
        assert icon.headers["content-type"].startswith("image/svg+xml")
        assert icon.text.startswith("<svg")
        assert '/static/favicon.svg' in client.get("/login").text
