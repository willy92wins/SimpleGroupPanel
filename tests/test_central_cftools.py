"""Perfil de CFTools (BRIEF v2.1 §2): `GET /api/cftools/{steam64}`.

Todo va contra un **transporte falso** (mismo patrón que NexoBot): el test fija
las respuestas de `POST /v1/auth/register` y `GET /v1/users/lookup` y comprueba
el contrato de la ruta, la caché, la renovación del token y que las credenciales
no salen por ningún lado.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from sgpanel.central.cftools import (
    CFTOOLS_ID_RE,
    CFTOOLS_LOOKUP_URL,
    CFTOOLS_MAX_BODY_BYTES,
    CFTOOLS_REGISTER_URL,
    CftoolsClient,
    CftoolsConfig,
    CftoolsError,
    Response,
    UrllibCftoolsTransport,
    profile_url,
)

from .central_helpers import (
    OTHER,
    OWNER,
    PLAYER,
    central_client,
    make_central_config,
    principal,
)

APP_ID = "app-id-de-prueba"
SECRET = "secreto-de-prueba-9f3a"
TOKEN = "token-de-prueba"
CFTOOLS_ID = "0123456789abcdef01234567"


class FakeTransport:
    """Transporte guionizado: cuenta llamadas y devuelve las respuestas en orden."""

    def __init__(self, *, delay: float = 0.0) -> None:
        self.registers: list[dict[str, Any]] = []
        self.lookups: list[dict[str, str]] = []
        self.register_replies: list[Response] = []
        self.lookup_replies: list[Response] = []
        self.delay = delay
        self._lock = threading.Lock()

    def post(self, url: str, payload, *, token: str = "", timeout: float = 10.0) -> Response:
        assert url == CFTOOLS_REGISTER_URL, url
        with self._lock:
            self.registers.append(dict(payload))
        return self.register_replies.pop(0) if self.register_replies else Response(500, {})

    def get(
        self,
        url: str,
        *,
        token: str = "",
        timeout: float = 10.0,
        max_bytes: int = 64 * 1024,
    ) -> Response:
        assert url.startswith(CFTOOLS_LOOKUP_URL + "?identifier="), url
        with self._lock:
            self.lookups.append({"url": url, "token": token})
        if self.delay:
            time.sleep(self.delay)
        return self.lookup_replies.pop(0) if self.lookup_replies else Response(500, {})

    @property
    def lookup_tokens(self) -> list[str]:
        return [item["token"] for item in self.lookups]


def _cfg(tmp_path: Path, **cftools: Any):
    table: dict[str, Any] = {"enabled": True}
    table.update(cftools)
    return make_central_config(tmp_path, central={"cftools": table})


def _env(monkeypatch, *, application_id: str = APP_ID, secret: str = SECRET) -> None:
    monkeypatch.setenv("SGPANEL_CFTOOLS_APPLICATIONID", application_id)
    monkeypatch.setenv("SGPANEL_CFTOOLS_SECRET", secret)


def _client_after_setup(cfg, who, fake: FakeTransport):
    """App central con el transporte falso ya enchufado (context manager)."""
    return _with_fake_transport(cfg, who, fake)


@contextlib.contextmanager
def _with_fake_transport(cfg, who, fake: FakeTransport):
    with central_client(cfg, who) as client:
        client.app.state.central.cftools.transport = fake
        yield client


def test_success_and_cache_hits_once(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [Response(200, {"token": TOKEN})]
    fake.lookup_replies = [Response(200, {"cftools_id": CFTOOLS_ID})]
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        first = client.get(f"/api/cftools/{PLAYER}")
        second = client.get(f"/api/cftools/{PLAYER}")

    assert first.status_code == 200, first.text
    assert first.json() == {"url": profile_url(CFTOOLS_ID)}
    assert profile_url(CFTOOLS_ID) == f"https://app.cftools.cloud/profile/{CFTOOLS_ID}"
    assert second.status_code == 200
    # Dos peticiones, una sola consulta y un solo registro.
    assert len(fake.lookups) == 1
    assert len(fake.registers) == 1
    assert fake.registers[0] == {"application_id": APP_ID, "secret": SECRET}
    assert fake.lookup_tokens == [TOKEN]


def test_an_expired_token_is_renewed_by_only_one():
    """CFTools admite un registro por minuto: el segundo dejaba al panel ese minuto entero sin CFTools."""
    together = threading.Barrier(4)

    class Expired:
        registers = 0

        def post(self, _url: str, _payload, **_options) -> Response:
            self.registers += 1
            return Response(200, {"token": TOKEN}) if self.registers == 1 else Response(429, {})

        def get(self, _url: str, *, token: str = "", **_options) -> Response:
            if token == TOKEN:
                return Response(200, {"cftools_id": CFTOOLS_ID})
            together.wait(10)
            return Response(401, {"message": "expired"})

    fake = Expired()
    client = CftoolsClient(
        CftoolsConfig(enabled=True),
        transport=fake,
        env={"SGPANEL_CFTOOLS_APPLICATIONID": APP_ID, "SGPANEL_CFTOOLS_SECRET": SECRET},
    )
    client._token = "vencido"
    with ThreadPoolExecutor(4) as admins:
        found = list(admins.map(client.lookup, [f"7656119000000001{number}" for number in range(4)]))

    assert found == [CFTOOLS_ID] * 4
    assert fake.registers == 1


def test_the_token_is_reused_for_another_account(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [Response(200, {"token": TOKEN})]
    fake.lookup_replies = [
        Response(200, {"cftools_id": CFTOOLS_ID}),
        Response(200, {"cftools_id": "fedcba9876543210fedcba98"}),
    ]
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        assert client.get(f"/api/cftools/{PLAYER}").status_code == 200
        assert client.get(f"/api/cftools/{OTHER}").status_code == 200

    assert len(fake.registers) == 1
    assert fake.lookup_tokens == [TOKEN, TOKEN]


def test_unknown_account_is_404_and_is_cached(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [Response(200, {"token": TOKEN})]
    fake.lookup_replies = [Response(404, {"message": "not found"})]
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        first = client.get(f"/api/cftools/{PLAYER}")
        second = client.get(f"/api/cftools/{PLAYER}")

    assert first.status_code == 404
    assert first.json() == {"detail": "CFTools no conoce esta cuenta"}
    # El «no lo conoce» se recuerda una hora: no se vuelve a preguntar.
    assert second.status_code == 404
    assert len(fake.lookups) == 1


def test_a_401_renews_the_token_once(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [
        Response(200, {"token": "token-viejo"}),
        Response(200, {"token": "token-nuevo"}),
    ]
    fake.lookup_replies = [
        Response(401, {"message": "expired"}),
        Response(200, {"cftools_id": CFTOOLS_ID}),
    ]
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        response = client.get(f"/api/cftools/{PLAYER}")

    assert response.status_code == 200, response.text
    assert response.json() == {"url": profile_url(CFTOOLS_ID)}
    assert len(fake.registers) == 2
    assert fake.lookup_tokens == ["token-viejo", "token-nuevo"]


def test_a_persistent_401_is_502(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [
        Response(200, {"token": "token-viejo"}),
        Response(200, {"token": "token-nuevo"}),
    ]
    fake.lookup_replies = [Response(401, {}), Response(401, {})]
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        response = client.get(f"/api/cftools/{PLAYER}")

    assert response.status_code == 502
    assert response.json() == {"detail": "CFTools no respondió como se esperaba"}


def test_a_429_is_503_and_is_not_retried(tmp_path: Path, monkeypatch):
    """BRIEF § Robustez: un 429 no se reintenta; la ruta espera y responde 503."""
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [Response(200, {"token": TOKEN})]
    fake.lookup_replies = [Response(429, {"error": "rate-limited"}, retry_after=30)]
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        response = client.get(f"/api/cftools/{PLAYER}")
        # La segunda no sale a la red: esa ruta está esperando.
        again = client.get(f"/api/cftools/{PLAYER}")

    assert response.status_code == 503
    assert response.json() == {"detail": "CFTools pide esperar"}
    assert again.status_code == 503
    assert len(fake.lookups) == 1


def test_an_invalid_cftools_id_is_502(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    for bad in ("XYZ", CFTOOLS_ID.upper(), CFTOOLS_ID[:-1], "", 12345):
        cfg = _cfg(tmp_path / str(abs(hash((bad, str(type(bad)))))))
        fake = FakeTransport()
        fake.register_replies = [Response(200, {"token": TOKEN})]
        fake.lookup_replies = [Response(200, {"cftools_id": bad})]
        with _client_after_setup(cfg, principal("players.view"), fake) as client:
            response = client.get(f"/api/cftools/{PLAYER}")
        assert response.status_code == 502, bad
        assert response.json() == {"detail": "CFTools no respondió como se esperaba"}


def test_disabled_is_503_and_never_calls_cftools(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path, enabled=False)
    fake = FakeTransport()
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        response = client.get(f"/api/cftools/{PLAYER}")

    assert response.status_code == 503
    assert fake.lookups == [] and fake.registers == []


def test_enabled_without_the_environment_is_503(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("SGPANEL_CFTOOLS_APPLICATIONID", raising=False)
    monkeypatch.delenv("SGPANEL_CFTOOLS_SECRET", raising=False)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        response = client.get(f"/api/cftools/{PLAYER}")

    assert response.status_code == 503
    assert fake.lookups == [] and fake.registers == []


def test_a_failure_while_registering_is_502(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [Response(200, {"token": ""})]
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        response = client.get(f"/api/cftools/{PLAYER}")

    assert response.status_code == 502
    assert response.json() == {"detail": "CFTools no respondió como se esperaba"}


def test_without_players_view_only_the_own_profile(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [Response(200, {"token": TOKEN})]
    fake.lookup_replies = [Response(200, {"cftools_id": CFTOOLS_ID})]
    with _client_after_setup(cfg, principal(steam64=OWNER), fake) as client:
        forbidden = client.get(f"/api/cftools/{PLAYER}")
        own = client.get(f"/api/cftools/{OWNER}")

    assert forbidden.status_code == 403
    assert "players.view" in forbidden.json()["detail"]
    assert own.status_code == 200
    assert len(fake.lookups) == 1


def test_invalid_steam64_is_400(tmp_path: Path, monkeypatch):
    _env(monkeypatch)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        response = client.get("/api/cftools/no-es-un-steam64")

    assert response.status_code == 400
    assert fake.lookups == [] and fake.registers == []


def test_the_secret_never_reaches_a_log_or_a_response(tmp_path: Path, monkeypatch, caplog):
    _env(monkeypatch)
    caplog.set_level(logging.DEBUG)
    cfg = _cfg(tmp_path)
    fake = FakeTransport()
    fake.register_replies = [Response(500, {"error": "boom"})]
    texts: list[str] = []
    with _client_after_setup(cfg, principal("players.view"), fake) as client:
        for url in (f"/api/cftools/{PLAYER}", f"/api/cftools/{OTHER}", "/api/me"):
            response = client.get(url)
            texts.append(response.text)
        # Y con un 200 tampoco.
        fake.register_replies = [Response(200, {"token": SECRET})]
        fake.lookup_replies = [Response(200, {"cftools_id": CFTOOLS_ID})]
        client.app.state.central.cftools = CftoolsClient(
            CftoolsConfig(enabled=True), transport=fake
        )
        texts.append(client.get(f"/api/cftools/{PLAYER}").text)

    assert all(SECRET not in item for item in texts)
    assert SECRET not in caplog.text
    assert APP_ID not in caplog.text


def test_me_reports_whether_cftools_is_ready(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("SGPANEL_CFTOOLS_APPLICATIONID", raising=False)
    monkeypatch.delenv("SGPANEL_CFTOOLS_SECRET", raising=False)
    # Activado pero sin variables: la interfaz no debe enseñar el botón.
    cfg = _cfg(tmp_path)
    with central_client(cfg, principal()) as client:
        assert client.get("/api/me").json()["cftools"] is False

    _env(monkeypatch)
    cfg = _cfg(tmp_path / "con-variables")
    with central_client(cfg, principal()) as client:
        assert client.get("/api/me").json()["cftools"] is True

    monkeypatch.delenv("SGPANEL_CFTOOLS_APPLICATIONID", raising=False)
    monkeypatch.delenv("SGPANEL_CFTOOLS_SECRET", raising=False)
    cfg = _cfg(tmp_path / "apagado", enabled=False)
    with central_client(cfg, principal()) as client:
        assert client.get("/api/me").json()["cftools"] is False


def test_one_lookup_for_concurrent_requests_of_the_same_account():
    """Un `threading.Lock`: las llamadas a la vez no duplican la consulta."""
    fake = FakeTransport(delay=0.05)
    fake.register_replies = [Response(200, {"token": TOKEN})]
    fake.lookup_replies = [Response(200, {"cftools_id": CFTOOLS_ID})]
    client = CftoolsClient(
        CftoolsConfig(enabled=True),
        transport=fake,
        env={"SGPANEL_CFTOOLS_APPLICATIONID": APP_ID, "SGPANEL_CFTOOLS_SECRET": SECRET},
    )
    results: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(client.lookup(PLAYER))
        except BaseException as exc:  # noqa: BLE001 - el test los informa
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert errors == []
    assert results == [CFTOOLS_ID] * 5
    assert len(fake.lookups) == 1


def test_the_profile_url_lives_in_one_constant():
    """El formato que comprobará el dueño es una sola constante documentada."""
    assert CFTOOLS_ID_RE.match(CFTOOLS_ID)
    assert profile_url(CFTOOLS_ID).endswith(CFTOOLS_ID)


# -- el transporte real (urllib) -------------------------------------------
#
# Solo lo que el transporte falso no puede demostrar: que un 3xx no se sigue
# (el Bearer no se reenvía) y que un cuerpo de más de 64 KiB no se acepta.


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - nombre del protocolo
        server = self.server
        server.seen.append(self.path)  # type: ignore[attr-defined]
        if server.redirect:  # type: ignore[attr-defined]
            self.send_response(302)
            self.send_header("Location", server.redirect)  # type: ignore[attr-defined]
            self.end_headers()
            return
        payload = server.body  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args: Any) -> None:  # silencio en la salida de pytest
        pass


@contextlib.contextmanager
def _http_server(body: bytes = b"{}", redirect: str = ""):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.seen = []  # type: ignore[attr-defined]
    httpd.body = body  # type: ignore[attr-defined]
    httpd.redirect = redirect  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = httpd.server_address[:2]
        yield httpd, f"http://{host}:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_the_urllib_transport_does_not_follow_a_redirect():
    with _http_server() as (destination, destination_url), _http_server(
        redirect=destination_url + "/perfil"
    ) as (_origin, origin_url):
        response = UrllibCftoolsTransport().get(
            origin_url + "/v1/users/lookup?identifier=" + PLAYER, token=TOKEN, timeout=5
        )

    assert response.status == 302
    # El token no se reenvió a otro origen.
    assert destination.seen == []


def test_a_body_over_64_kib_is_rejected():
    body = b'{"cftools_id": "' + b"x" * (CFTOOLS_MAX_BODY_BYTES + 1) + b'"}'
    with _http_server(body=body) as (_server, url):
        with pytest.raises(CftoolsError) as caught:
            UrllibCftoolsTransport().get(url + "/v1/users/lookup", timeout=5)

    assert caught.value.status_code == 502
    assert caught.value.detail == "CFTools no respondió como se esperaba"
