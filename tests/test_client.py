"""Tests del cliente portable y de los subcomandos nuevos (`hash-stdin`, `check-config`)."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import io
import json
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import pytest

from client import sgpanel_client as client
from sgpanel import tls
from sgpanel.__main__ import main
from sgpanel.app import create_app
from sgpanel.auth import hash_password, verify_password

from .conftest import FIXTURES, PASSWORD, free_port, make_config, wait_for_port


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def _write_toml(tmp_path: Path, *, password_hash: str) -> Path:
    data_dir = tmp_path / "data"
    path = tmp_path / "panel.toml"
    path.write_text(
        "\n".join(
            [
                "[server]",
                'bind = "127.0.0.1"',
                "port = 18443",
                f'data_dir = "{data_dir.as_posix()}"',
                "",
                "[auth]",
                f'password_hash = "{password_hash}"',
                "",
                "[dayz]",
                f'profile_dir = "{FIXTURES.as_posix()}"',
                f'players_db = "{(FIXTURES / "players.db").as_posix()}"',
                "",
                "[rcon]",
                'password = "test-rcon-not-real"',
                "",
                "[reset]",
                'mode = "delete"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def _make_cert(tmp_path: Path, name: str = "a") -> tuple[Path, Path]:
    directory = tmp_path / name
    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"
    tls.generate_cert(cert_path, key_path)
    return cert_path, key_path


class _StubServer(http.server.ThreadingHTTPServer):
    def __init__(self, address, handler):
        self.hits = 0
        super().__init__(address, handler)


class _StubHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self.server.hits += 1  # type: ignore[attr-defined]
        body = b"<html><body>stub login</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Strict-Transport-Security", "max-age=63072000")
        self.send_header("Set-Cookie", "stub=1; Secure; HttpOnly; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


@contextlib.contextmanager
def _https_stub(tmp_path: Path):
    cert_path, key_path = _make_cert(tmp_path, "stub")
    httpd = _StubServer(("127.0.0.1", 0), _StubHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd, tls.cert_fingerprint(cert_path)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _http(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, list[tuple[str, str]], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.getheaders(), response.read()
    finally:
        conn.close()


def _cookie(headers: list[tuple[str, str]], name: str) -> str | None:
    for key, value in headers:
        if key.lower() == "set-cookie" and value.startswith(name + "="):
            return value.split(";", 1)[0].split("=", 1)[1]
    return None


@contextlib.contextmanager
def _real_panel(tmp_path: Path):
    cfg = make_config(tmp_path)
    port = free_port()
    cert = tls.ensure_cert(cfg.data_dir)

    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            create_app(cfg),
            host="127.0.0.1",
            port=port,
            ssl_certfile=str(cert.cert_path),
            ssl_keyfile=str(cert.key_path),
            log_level="error",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        assert wait_for_port(port, timeout=30), "el panel no abrió el puerto"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        deadline = time.monotonic() + 20
        ready = False
        while time.monotonic() < deadline and not ready:
            try:
                conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=2, context=context)
                conn.request("GET", "/login")
                ready = conn.getresponse().status == 200
                conn.close()
            except OSError:
                time.sleep(0.2)
        assert ready, "el panel no respondió /login"
        yield port, cert.fingerprint
    finally:
        server.should_exit = True
        thread.join(timeout=15)


# ---------------------------------------------------------------------------
# hash-stdin / check-config
# ---------------------------------------------------------------------------
def test_hash_stdin_reads_password_and_prints_argon2(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("contraseña-secreta\r\n"))
    assert main(["hash-stdin"]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed.startswith("$argon2")
    assert verify_password(printed, "contraseña-secreta")


def test_hash_stdin_empty_password_fails(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("\r\n"))
    assert main(["hash-stdin"]) == 2
    assert "vacía" in capsys.readouterr().err


def test_check_config_valid(tmp_path, capsys):
    path = _write_toml(tmp_path, password_hash=hash_password("x-valid-password"))
    assert main(["check-config", "--config", str(path)]) == 0
    assert "válida" in capsys.readouterr().out


def test_check_config_invalid_exits_2_with_startup_message(tmp_path, capsys):
    path = _write_toml(tmp_path, password_hash="")
    assert main(["check-config", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert "ERROR de configuración" in err
    assert "auth.password_hash" in err


@pytest.mark.parametrize(
    ("bind", "tls_mode", "url", "loopback"),
    [
        ("0.0.0.0", "self", "https://127.0.0.1:18443", False),
        ("192.0.2.7", "self", "https://192.0.2.7:18443", False),
        ("::", "self", "https://[::1]:18443", False),
        ("127.0.0.1", "proxy", "http://127.0.0.1:18443", True),
        ("::1", "proxy", "http://[::1]:18443", True),
    ],
)
def test_check_config_json_tells_the_installer_where_the_panel_answers(
    tmp_path, capsys, bind, tls_mode, url, loopback
):
    hashed = hash_password("x-valid-password")
    path = _write_toml(tmp_path, password_hash=hashed)
    text = path.read_text(encoding="utf-8").replace('bind = "127.0.0.1"', f'bind = "{bind}"\ntls = "{tls_mode}"')
    path.write_text(text.replace((tmp_path / "data").as_posix(), "./datos del año"), encoding="utf-8")

    assert main(["check-config", "--config", str(path), "--json"]) == 0
    out = capsys.readouterr().out
    summary = json.loads(out)

    assert summary == {
        "role": "standalone", "url": url, "port": 18443, "loopback": loopback, "tls": tls_mode, "public_url": "",
        "data_dir": str(tmp_path / "datos del año"),
    }
    # PowerShell 5.1 lee la salida con la página de códigos de la consola: nada fuera de ASCII. Ni claves.
    assert out.isascii()
    assert hashed not in out and "test-rcon-not-real" not in out


def test_check_config_json_prints_nothing_for_an_invalid_file(tmp_path, capsys):
    path = _write_toml(tmp_path, password_hash="")
    assert main(["check-config", "--config", str(path), "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "auth.password_hash" in captured.err


# ---------------------------------------------------------------------------
# Huella y proxy
# ---------------------------------------------------------------------------
def test_fetch_fingerprint_matches_certificate(tmp_path):
    with _https_stub(tmp_path) as (httpd, fingerprint):
        assert client.fetch_fingerprint("127.0.0.1", httpd.server_address[1]) == fingerprint


def test_proxy_forwards_when_fingerprint_matches(tmp_path):
    with _https_stub(tmp_path) as (httpd, fingerprint):
        with client.LocalProxy("127.0.0.1", httpd.server_address[1], fingerprint) as proxy:
            status, headers, body = _http(proxy.local_port, "GET", "/login")
            assert status == 200
            assert b"stub login" in body
            # El tramo navegador -> proxy es HTTP: HSTS debe desaparecer.
            assert not any(key.lower() == "strict-transport-security" for key, _ in headers)
            # Set-Cookie pasa tal cual (Secure incluido; Edge trata 127.0.0.1 como seguro).
            set_cookies = [value for key, value in headers if key.lower() == "set-cookie"]
            assert any(value.startswith("stub=1") and "Secure" in value for value in set_cookies)
            assert proxy.mismatch is None
        assert httpd.hits == 1


def test_proxy_blocks_request_on_fingerprint_mismatch(tmp_path):
    # Huella de un certificado distinto al que presenta el stub.
    wrong_cert, _ = _make_cert(tmp_path, "other")
    wrong_fingerprint = tls.cert_fingerprint(wrong_cert)
    with _https_stub(tmp_path) as (httpd, _real_fingerprint):
        with client.LocalProxy("127.0.0.1", httpd.server_address[1], wrong_fingerprint) as proxy:
            status, _headers, body = _http(proxy.local_port, "GET", "/login")
            assert status == 502
            assert b"Certificado no coincide" in body
            assert b"no se ha reenviado" in body.lower()
            assert proxy.mismatch is not None
        # Gate: ninguna petición llega al servidor.
        assert httpd.hits == 0


def test_full_login_and_api_state_through_proxy(tmp_path):
    with _real_panel(tmp_path) as (server_port, fingerprint):
        with client.LocalProxy("127.0.0.1", server_port, fingerprint) as proxy:
            status, headers, body = _http(proxy.local_port, "GET", "/login")
            assert status == 200
            assert "<title>Acceso · Nexo</title>".encode("utf-8") in body
            csrf = _cookie(headers, "sgp_csrf")
            assert csrf, headers

            form = urllib.parse.urlencode({"password": PASSWORD, "csrf_token": csrf}).encode()
            status, headers, body = _http(
                proxy.local_port,
                "POST",
                "/login",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Cookie": f"sgp_csrf={csrf}",
                },
                body=form,
            )
            assert status == 303, body
            session = _cookie(headers, "sgp_session")
            assert session, headers

            status, headers, body = _http(
                proxy.local_port,
                "GET",
                "/api/state",
                headers={"Cookie": f"sgp_csrf={csrf}; sgp_session={session}"},
            )
            assert status == 200, body
            state = json.loads(body)
            assert state["health"]["server_time"]
            assert "players" in state and "groups" in state


def test_local_proxy_listens_only_on_loopback(tmp_path):
    with _https_stub(tmp_path) as (httpd, fingerprint):
        with client.LocalProxy("127.0.0.1", httpd.server_address[1], fingerprint) as proxy:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind(("127.0.0.1", 0))
                # El puerto local está en 127.0.0.1: no debe aceptar conexiones
                # desde otra interfaz; comprobamos que el bind es de loopback.
                assert proxy._httpd is not None
                assert proxy._httpd.server_address[0] == "127.0.0.1"
            finally:
                sock.close()
