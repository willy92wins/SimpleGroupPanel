"""Acceso de emergencia (SPEC-V3 §12): módulo, ruta y comandos de `__main__`.

El enlace es de un solo uso y caduca a los 10 minutos; en la base solo queda su
sha256. El consumo es un `UPDATE` condicionado dentro de `BEGIN IMMEDIATE`, así
que de dos consumos simultáneos solo uno gana. Los tests de concurrencia usan
hilos de verdad (no hay `sleep`: las llamadas bloquean lo que tengan que
bloquear y el `busy timeout` de SQLite serializa).
"""

from __future__ import annotations

import hashlib
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

from sgpanel import audit, emergency
from sgpanel.config import load_config

from .test_steam_routes import (
    CLIENT_IP,
    NOW,
    PUBLIC,
    STEAM64,
    make_client,
    set_cookie_headers,
    session_rows,
    steam_config,
)


# -- módulo: creación y consumo --------------------------------------------


def test_link_is_not_stored_in_clear(tmp_path: Path) -> None:
    db = tmp_path / "panel.db"
    token = emergency.create_link(db, NOW)

    conn = audit.connect(db)
    try:
        rows = conn.execute("SELECT token_hash, created_at, expires_at, used_at FROM emergency_links").fetchall()
    finally:
        conn.close()

    assert len(rows) == 1
    row = rows[0]
    assert row["token_hash"] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert token not in row["token_hash"]
    assert row["created_at"] == NOW
    assert row["expires_at"] == NOW + 600.0
    assert row["used_at"] is None


def test_link_is_single_use(tmp_path: Path) -> None:
    db = tmp_path / "panel.db"
    token = emergency.create_link(db, NOW)
    assert emergency.consume(db, token, NOW + 1.0) is True
    assert emergency.consume(db, token, NOW + 2.0) is False


def test_link_expires_after_ten_minutes(tmp_path: Path) -> None:
    db = tmp_path / "panel.db"
    fresh, stale = emergency.create_link(db, NOW), emergency.create_link(db, NOW)
    assert emergency.consume(db, stale, NOW + 600.0) is False  # expiró exacto: no vale
    assert emergency.consume(db, fresh, NOW + 599.0) is True


def test_unknown_or_empty_token_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "panel.db"
    emergency.create_link(db, NOW)
    assert emergency.consume(db, "no-existe", NOW) is False
    assert emergency.consume(db, "", NOW) is False


def test_two_concurrent_consumes_only_one_wins(tmp_path: Path) -> None:
    db = tmp_path / "panel.db"
    token = emergency.create_link(db, NOW)
    ready = threading.Barrier(6)
    results: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        ready.wait(timeout=5.0)
        won = emergency.consume(db, token, NOW + 1.0)
        with lock:
            results.append(won)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10.0)

    assert results.count(True) == 1
    assert results.count(False) == 5


def test_create_link_purges_used_and_expired_rows(tmp_path: Path) -> None:
    db = tmp_path / "panel.db"
    used = emergency.create_link(db, NOW)
    assert emergency.consume(db, used, NOW + 1.0)
    expired = emergency.create_link(db, NOW)
    alive = emergency.create_link(db, NOW + 700.0)
    # La nueva creación purga lo usado y lo caducado (NOW + 700 deja atrás ambos).
    assert emergency.consume(db, expired, NOW + 700.0) is False
    assert emergency.consume(db, alive, NOW + 700.0) is True

    conn = audit.connect(db)
    try:
        count = conn.execute("SELECT COUNT(*) AS n FROM emergency_links").fetchone()["n"]
    finally:
        conn.close()
    assert count == 1  # solo la que se acaba de gastar


# -- ruta GET /auth/emergency ----------------------------------------------


def _emergency_client(tmp_path: Path, *, enabled: bool = True):
    cfg = steam_config(tmp_path, emergency_link=enabled)
    client = make_client(cfg)
    return cfg, client


def test_emergency_route_is_404_when_disabled(tmp_path: Path) -> None:
    cfg, client = _emergency_client(tmp_path, enabled=False)
    token = emergency.create_link(cfg.db_path, NOW)

    response = client.get(f"/auth/emergency?t={token}")

    assert response.status_code == 404
    assert session_rows(cfg) == []
    # El enlace no se ha gastado: la ruta ni lo mira.
    assert emergency.consume(cfg.db_path, token, NOW + 1.0) is True


def test_emergency_route_opens_owner_session(tmp_path: Path) -> None:
    cfg, client = _emergency_client(tmp_path)
    token = emergency.create_link(cfg.db_path, NOW)

    response = client.get(f"/auth/emergency?t={token}")

    assert response.status_code == 200, response.text
    assert '<meta http-equiv="refresh" content="0;url=/"' in response.text
    assert "<script" not in response.text.lower()
    assert client.cookies.get("sgp_session")

    rows = session_rows(cfg)
    assert len(rows) == 1
    assert rows[0]["kind"] == "emergency"
    assert rows[0]["steam64"] == ""
    assert rows[0]["ended_at"] is None
    assert rows[0]["ip"] == CLIENT_IP

    session_header = next(h for h in set_cookie_headers(response) if h.startswith("sgp_session="))
    assert "httponly" in session_header.lower() and "samesite=lax" in session_header.lower()

    ok = [row for row in audit.query(cfg.db_path, limit=100) if row["action"] == "login_ok"]
    assert len(ok) == 1
    assert ok[0]["detail"] == "emergency"
    assert ok[0]["steam64"] == ""
    assert ok[0]["actor"] == "emergency"
    # Y el enlace queda gastado: reutilizarlo no abre nada.
    assert emergency.consume(cfg.db_path, token, NOW + 2.0) is False


def test_emergency_route_refuses_reused_link(tmp_path: Path) -> None:
    cfg, client = _emergency_client(tmp_path)
    token = emergency.create_link(cfg.db_path, NOW)
    assert client.get(f"/auth/emergency?t={token}").status_code == 200

    other = make_client(cfg)
    response = other.get(f"/auth/emergency?t={token}")

    assert response.status_code == 403
    assert "sgp_session" not in other.cookies
    failed = [row for row in audit.query(cfg.db_path, limit=100) if row["action"] == "login_failed"]
    assert [row["detail"] for row in failed] == ["emergency"]


def test_emergency_route_refuses_expired_link(tmp_path: Path) -> None:
    cfg, client = _emergency_client(tmp_path)
    token = emergency.create_link(cfg.db_path, NOW - 601.0)

    response = client.get(f"/auth/emergency?t={token}")

    assert response.status_code == 403
    assert session_rows(cfg) == []


def test_emergency_route_without_token_is_403(tmp_path: Path) -> None:
    cfg, client = _emergency_client(tmp_path)

    response = client.get("/auth/emergency")

    assert response.status_code == 403
    assert session_rows(cfg) == []


# -- CLI: emergency-link ----------------------------------------------------


def _write_config(tmp_path: Path, *, emergency_link: bool = True, bind: str = "127.0.0.1") -> Path:
    profile = tmp_path / "profile"
    profile.mkdir(exist_ok=True)
    text = (
        "[server]\n"
        f'bind = "{bind}"\n'
        "port = 8443\n"
        'data_dir = "data"\n'
        f'public_url = "{PUBLIC}"\n'
        'tls = "proxy"\n'
        "\n"
        "[auth]\n"
        'mode = "steam"\n'
        f'owner_steam64 = ["{STEAM64}"]\n'
        "emergency_link = " + ("true" if emergency_link else "false") + "\n"
        "\n"
        "[dayz]\n"
        f'profile_dir = "{profile.as_posix()}"\n'
    )
    path = tmp_path / "panel.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_cli_prints_url_and_audits(tmp_path: Path, capsys) -> None:
    import time

    from sgpanel.__main__ import main

    config = _write_config(tmp_path)
    assert main(["emergency-link", "--config", str(config)]) == 0

    out = capsys.readouterr().out.strip()
    assert out.startswith(f"{PUBLIC}/auth/emergency?t=")
    token = out.rsplit("t=", 1)[1]
    cfg = load_config(config)
    # El CLI usa el reloj real: se consume con la hora real, no con NOW.
    assert emergency.consume(cfg.db_path, token, time.time()) is True

    created = [row for row in audit.query(cfg.db_path, limit=100) if row["action"] == "emergency_link_created"]
    assert len(created) == 1
    assert created[0]["detail"].startswith("expires_at=")


def test_cli_refuses_when_disabled(tmp_path: Path, capsys) -> None:
    from sgpanel.__main__ import main

    config = _write_config(tmp_path, emergency_link=False)

    assert main(["emergency-link", "--config", str(config)]) == 2
    assert "emergency_link" in capsys.readouterr().err


# -- CLI: el bind efectivo se valida después de --host ---------------------


def _fake_serve(monkeypatch, tmp_path: Path) -> list[dict]:
    """Neutraliza certificado, app y uvicorn; devuelve lo que recibe uvicorn."""
    runs: list[dict] = []
    monkeypatch.setattr(
        "sgpanel.tls.ensure_cert",
        lambda _data_dir: SimpleNamespace(cert_path=tmp_path / "c.pem", key_path=tmp_path / "k.pem", fingerprint="ff"),
    )
    monkeypatch.setattr("sgpanel.app.create_app", lambda _cfg: object())
    monkeypatch.setattr("sgpanel.__main__._port_taken", lambda _host, _port: False)  # da igual lo que haya en este equipo
    fake = types.ModuleType("uvicorn")
    fake.run = lambda _app, **kwargs: runs.append(kwargs)
    monkeypatch.setitem(sys.modules, "uvicorn", fake)
    return runs


def test_serve_validates_the_effective_bind_host(tmp_path: Path, monkeypatch) -> None:
    """`--host 127.0.0.1` debe arreglar un `bind = "0.0.0.0"` con `tls = "proxy"`."""
    from sgpanel.__main__ import main

    runs = _fake_serve(monkeypatch, tmp_path)
    config = _write_config(tmp_path, bind="0.0.0.0")

    assert main(["--config", str(config), "--host", "127.0.0.1"]) == 0
    assert runs and runs[0]["host"] == "127.0.0.1"


def test_serve_refuses_a_public_bind_with_tls_proxy(tmp_path: Path, monkeypatch, capsys) -> None:
    from sgpanel.__main__ import main

    runs = _fake_serve(monkeypatch, tmp_path)
    config = _write_config(tmp_path, bind="0.0.0.0")

    assert main(["--config", str(config), "--host", "0.0.0.0"]) == 2
    assert "loopback" in capsys.readouterr().err
    assert runs == []  # no se llegó a servir
