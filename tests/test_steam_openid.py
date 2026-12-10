"""Tests de sgpanel.steam_openid (SPEC-V3 §3 y §13).

Sin red real y sin esperas: `post` y `consume_nonce` son dobles, y el reloj es
un parámetro (`now`).
"""

from __future__ import annotations

import datetime as dt
import email.message
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import pytest

from sgpanel import audit
from sgpanel import steam_openid as oid

PUBLIC = "https://panel.example.duckdns.org"
STATE = "estado-sintetico-123"
STEAM64 = "76561190000000001"
OTHER_STEAM64 = "76561190000000002"
ENDPOINT = "https://steamcommunity.com/openid/login"
SIGNED = "op_endpoint,claimed_id,identity,return_to,response_nonce,assoc_handle"
#: Respuesta `check_authentication` de OpenID 2.0 bien formada.
VALID_BODY = f"ns:{oid.OPENID_NS}\nis_valid:true\n"


def _ts(iso: str) -> float:
    return dt.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=dt.timezone.utc
    ).timestamp()


NOW = _ts("2026-12-10T12:01:00Z")
NONCE_TIME = "2026-12-10T12:00:00Z"


def _iso_ago(seconds: int) -> str:
    stamp = dt.datetime.fromtimestamp(NOW - seconds, dt.timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_ahead(seconds: int) -> str:
    stamp = dt.datetime.fromtimestamp(NOW + seconds, dt.timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def good_params(claimed_id: str | None = None, **overrides: str | None) -> dict[str, str]:
    claimed = claimed_id if claimed_id is not None else (
        f"https://steamcommunity.com/openid/id/{STEAM64}"
    )
    params: dict[str, str] = {
        "state": STATE,
        "openid.ns": oid.OPENID_NS,
        "openid.mode": "id_res",
        "openid.op_endpoint": ENDPOINT,
        "openid.claimed_id": claimed,
        "openid.identity": claimed,
        "openid.return_to": f"{PUBLIC}/auth/steam/return?state={STATE}",
        "openid.response_nonce": f"{NONCE_TIME}AAAA",
        "openid.signed": SIGNED,
        "openid.assoc_handle": "1234567890",
    }
    for key, value in overrides.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = value
    return params


class Post:
    """Doble de red: registra llamadas y devuelve la respuesta configurada."""

    def __init__(self, body: str = VALID_BODY, error: Exception | None = None) -> None:
        self.body = body
        self.error = error
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, data: dict[str, str]) -> str:
        self.calls.append((url, dict(data)))
        if self.error is not None:
            raise self.error
        return self.body


class Consumer:
    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    def __call__(self, op_endpoint: str, nonce: str) -> bool:
        self.calls.append((op_endpoint, nonce))
        return self.result


def verify(params: dict[str, str], *, now: float = NOW, cookie: str | None = STATE,
           post: Post | None = None, consumer: Consumer | None = None) -> str:
    return oid.verify_return(
        params,
        PUBLIC,
        cookie,
        now,
        post=post or Post(),
        consume_nonce=consumer or Consumer(),
    )


def reason_of(params: dict[str, str], **kwargs) -> str:
    with pytest.raises(oid.OpenIdError) as excinfo:
        verify(params, **kwargs)
    return excinfo.value.reason


# -- state / redirect -------------------------------------------------------


def test_new_state_is_random_urlsafe_32_bytes() -> None:
    first, second = oid.new_state(), oid.new_state()
    assert first != second
    raw = first.encode("ascii")
    assert 42 <= len(raw) <= 43
    assert urllib.parse.unquote(first) == first  # urlsafe: nada que escapar


def test_redirect_url_has_every_param_encoded() -> None:
    url = oid.redirect_url(PUBLIC + "/", STATE)
    parsed = urllib.parse.urlsplit(url)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == ENDPOINT
    values = urllib.parse.parse_qs(parsed.query, strict_parsing=True)
    assert values["openid.ns"] == [oid.OPENID_NS]
    assert values["openid.mode"] == ["checkid_setup"]
    assert values["openid.claimed_id"] == [oid.IDENTIFIER_SELECT]
    assert values["openid.identity"] == [oid.IDENTIFIER_SELECT]
    assert values["openid.return_to"] == [f"{PUBLIC}/auth/steam/return?state={STATE}"]
    assert values["openid.realm"] == [f"{PUBLIC}/"]
    # El `?` y el `=` del return_to van codificados dentro del valor.
    assert "return_to=https%3A%2F%2F" in parsed.query


# -- parse_query ------------------------------------------------------------


def test_parse_query_rejects_duplicates() -> None:
    with pytest.raises(oid.OpenIdError) as excinfo:
        oid.parse_query([("openid.mode", "id_res"), ("state", "a"), ("state", "b")])
    assert excinfo.value.reason == "duplicate_param"


def test_parse_query_keeps_order_and_values() -> None:
    parsed = oid.parse_query([("state", STATE), ("openid.mode", "id_res")])
    assert parsed == {"state": STATE, "openid.mode": "id_res"}


# -- éxito ------------------------------------------------------------------


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_verify_success_returns_signed_steam64(scheme: str) -> None:
    claimed = f"{scheme}://steamcommunity.com/openid/id/{STEAM64}"
    post, consumer = Post(), Consumer()
    params = good_params(claimed_id=claimed, **{"openid.identity": claimed})
    assert verify(params, post=post, consumer=consumer) == STEAM64
    assert len(post.calls) == 1
    assert consumer.calls == [(ENDPOINT, f"{NONCE_TIME}AAAA")]


def test_verify_posts_back_to_the_fixed_endpoint() -> None:
    post = Post()
    params = good_params()
    verify(params, post=post)
    url, data = post.calls[0]
    assert url == ENDPOINT  # fijo, no el valor recibido
    assert data["openid.mode"] == "check_authentication"
    assert data["openid.assoc_handle"] == "1234567890"
    assert data["openid.response_nonce"] == params["openid.response_nonce"]
    assert "state" not in data  # no se reenvía lo que no es OpenID


# -- fallos por paso --------------------------------------------------------


def test_state_missing_from_query() -> None:
    assert reason_of(good_params(state=None)) == "state"


def test_state_cookie_missing() -> None:
    assert reason_of(good_params(), cookie=None) == "state"


@pytest.mark.parametrize("cookie", ["otro-estado", ""])
def test_state_mismatch(cookie: str) -> None:
    assert reason_of(good_params(), cookie=cookie) == "state"


def test_wrong_mode() -> None:
    assert reason_of(good_params(**{"openid.mode": "cancel"})) == "mode"


@pytest.mark.parametrize(
    "ns",
    [None, "", "http://openid.net/signon/1.1", " http://specs.openid.net/auth/2.0"],
)
def test_callback_requires_openid_2_namespace(ns: str | None) -> None:
    """Hallazgo 12: el callback solo vale si trae `openid.ns` 2.0 exacto."""
    params = good_params(**{"openid.ns": ns})
    assert reason_of(params) == "ns"


@pytest.mark.parametrize(
    "return_to",
    [
        f"{PUBLIC}/auth/steam/return?state={STATE}&evil=1",  # prefijo engañoso
        f"{PUBLIC}/auth/steam/return?state={STATE}x",  # prefijo + carácter
        f"{PUBLIC}/auth/steam/return?state={STATE}/../evil",
        f"{PUBLIC}/auth/steam/return?state=otro",  # otro state
        f"{PUBLIC}/auth/steam/return",  # sin state
        f"https://evil.example/auth/steam/return?state={STATE}",  # otro host
    ],
)
def test_return_to_must_be_exactly_the_canonical_url(return_to: str) -> None:
    assert reason_of(good_params(**{"openid.return_to": return_to})) == "return_to"


def test_public_url_trailing_slash_normalized_in_redirect_and_verify() -> None:
    parsed = urllib.parse.urlsplit(oid.redirect_url(PUBLIC + "/", STATE))
    values = urllib.parse.parse_qs(parsed.query)
    assert values["openid.return_to"] == [f"{PUBLIC}/auth/steam/return?state={STATE}"]
    assert values["openid.realm"] == [f"{PUBLIC}/"]
    assert (
        oid.verify_return(
            good_params(), PUBLIC + "/", STATE, NOW, post=Post(), consume_nonce=Consumer()
        )
        == STEAM64
    )


def test_foreign_op_endpoint() -> None:
    assert reason_of(good_params(**{"openid.op_endpoint": "https://evil.example/openid"})) == "op_endpoint"


@pytest.mark.parametrize(
    "claimed",
    [
        f"https://evil.example/openid/id/{STEAM64}",
        f"https://steamcommunity.com.evil.example/openid/id/{STEAM64}",
        f"http://steamcommunity.com/openid/id/{STEAM64}x",
        "https://steamcommunity.com/openid/id/7656119000000000",  # 15 dígitos
        "https://steamcommunity.com/openid/id/76561180000000001",  # prefijo ajeno
        "https://steamcommunity.com/openid/id/",
        "",
        f"https://steamcommunity.com/openid/id/{STEAM64}\n",  # `$` admitía el salto de línea
    ],
)
def test_foreign_or_invalid_claimed_id(claimed: str) -> None:
    assert reason_of(good_params(claimed_id=claimed, **{"openid.identity": claimed})) == "claimed_id"


def test_identity_differs_from_claimed_id() -> None:
    params = good_params(**{"openid.identity": f"https://steamcommunity.com/openid/id/{OTHER_STEAM64}"})
    assert reason_of(params) == "identity"


@pytest.mark.parametrize("field", oid.SIGNED_REQUIRED)
def test_signed_must_cover_every_critical_field(field: str) -> None:
    signed = ",".join(part for part in SIGNED.split(",") if part != field)
    assert reason_of(good_params(**{"openid.signed": signed})) == "signed"


@pytest.mark.parametrize(
    "nonce",
    [
        f"{_iso_ago(301)}AAAA",  # demasiado viejo
        f"{_iso_ahead(301)}AAAA",  # demasiado futuro
        "no-es-una-hora",  # formato roto
        "2026-13-40T99:99:99ZAAAA",  # fecha imposible
    ],
)
def test_nonce_outside_window(nonce: str) -> None:
    assert reason_of(good_params(**{"openid.response_nonce": nonce})) == "nonce"


def _iso_ago(seconds: int) -> str:
    stamp = dt.datetime.fromtimestamp(NOW - seconds, dt.timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_ahead(seconds: int) -> str:
    stamp = dt.datetime.fromtimestamp(NOW + seconds, dt.timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_nonce_inside_window_but_not_exact_boundary() -> None:
    params = good_params(**{"openid.response_nonce": f"{_iso_ago(299)}AAAA"})
    assert verify(params, post=Post()) == STEAM64


def test_replay_is_rejected_before_opening_a_session() -> None:
    post, consumer = Post(), Consumer(result=False)
    with pytest.raises(oid.OpenIdError) as excinfo:
        verify(good_params(), post=post, consumer=consumer)
    assert excinfo.value.reason == "replay"
    assert len(post.calls) == 1  # sí se preguntó a Steam
    assert len(consumer.calls) == 1  # y solo entonces se intentó consumir


def test_is_valid_false_does_not_consume_the_nonce() -> None:
    post, consumer = Post(body=f"ns:{oid.OPENID_NS}\nis_valid:false\n"), Consumer()
    with pytest.raises(oid.OpenIdError) as excinfo:
        verify(good_params(), post=post, consumer=consumer)
    assert excinfo.value.reason == "is_valid"
    assert consumer.calls == []


def test_unexpected_body_is_not_valid() -> None:
    post, consumer = Post(body=f"ns:{oid.OPENID_NS}\n"), Consumer()
    with pytest.raises(oid.OpenIdError) as excinfo:
        verify(good_params(), post=post, consumer=consumer)
    assert excinfo.value.reason == "is_valid"
    assert consumer.calls == []


def test_network_error_does_not_consume_the_nonce() -> None:
    post, consumer = Post(error=OSError("connection refused")), Consumer()
    with pytest.raises(oid.OpenIdError) as excinfo:
        verify(good_params(), post=post, consumer=consumer)
    assert excinfo.value.reason == "network"
    assert consumer.calls == []


def test_earlier_failure_never_calls_the_network() -> None:
    post = Post()
    with pytest.raises(oid.OpenIdError):
        verify(good_params(**{"openid.mode": "cancel"}), post=post)
    assert post.calls == []


# -- hallazgo 12: forma estricta de la respuesta de Steam -------------------


def test_valid_check_authentication_response_is_accepted() -> None:
    """La respuesta buena de OpenID 2.0 (namespace + una sola línea true) vale."""
    post = Post(body=f"ns:{oid.OPENID_NS}\nis_valid:true\n")
    assert verify(good_params(), post=post) == STEAM64
    assert len(post.calls) == 1


@pytest.mark.parametrize(
    ("body", "what"),
    [
        ("is_valid:true\n", "sin línea ns"),
        (f"ns:http://openid.net/signon/1.1\nis_valid:true\n", "ns ajeno"),
        (f"ns:{oid.OPENID_NS}\nis_valid:true\nis_valid:false\n", "contradictoria"),
        (f"ns:{oid.OPENID_NS}\nis_valid:false\nis_valid:true\n", "contradictoria al revés"),
        (f"ns:{oid.OPENID_NS}\nis_valid:true\nis_valid:true\n", "dos líneas true"),
        (f"ns:{oid.OPENID_NS}\nis_valid:true\ngarbage\n", "línea sin formato"),
    ],
)
def test_ambiguous_check_authentication_response_is_rejected(body: str, what: str) -> None:
    """Hallazgo 12: ni un cuerpo ambiguo ni una respuesta sin formato 2.0 valen."""
    post, consumer = Post(body=body), Consumer()
    with pytest.raises(oid.OpenIdError) as excinfo:
        verify(good_params(), post=post, consumer=consumer)
    assert excinfo.value.reason == "is_valid", what
    assert consumer.calls == []  # un cuerpo dudoso no consume el nonce


# -- P3 de Sol R2: formato estricto de la respuesta directa -----------------
@pytest.mark.parametrize(
    ("body", "what"),
    [
        (f"ns:{oid.OPENID_NS}\r\nis_valid:true\r\n", "CRLF en vez de LF"),
        (f"ns:{oid.OPENID_NS}\nis_valid:true\r", "CR suelto al final"),
        (f"ns:{oid.OPENID_NS}\n\nis_valid:true\n", "línea vacía intermedia"),
        (f"ns:{oid.OPENID_NS}\nis_valid:true\n\n", "dos saltos finales"),
        (f"ns:{oid.OPENID_NS}\nis_valid :true\n", "clave con espacio"),
        (f"ns:{oid.OPENID_NS}\n:true\n", "clave vacía"),
        (f"ns:{oid.OPENID_NS}\nis_valid:true\n\x0b", "separador vertical tab"),
    ],
)
def test_direct_response_format_is_strict(body: str, what: str) -> None:
    """Sol R2 P3: `splitlines()` aceptaba separadores y líneas vacías de más.

    La respuesta válida solo usa `\\n`, cada línea es `clave:valor` con clave
    válida y no hay líneas vacías intermedias.
    """
    post, consumer = Post(body=body), Consumer()
    with pytest.raises(oid.OpenIdError) as excinfo:
        verify(good_params(), post=post, consumer=consumer)
    assert excinfo.value.reason == "is_valid", what
    assert consumer.calls == []


def test_direct_response_without_the_final_newline_is_accepted() -> None:
    """El salto final es opcional; quitarlo no convierte la respuesta en inválida."""
    post, consumer = Post(body=f"ns:{oid.OPENID_NS}\nis_valid:true"), Consumer()
    assert verify(good_params(), post=post, consumer=consumer) == STEAM64


# -- almacén de nonces (panel.db) ------------------------------------------


def test_consume_nonce_db_two_connections_same_nonce(tmp_path) -> None:
    """Cada llamada abre su conexión: la primera inserta, la segunda no."""
    db = tmp_path / "panel.db"
    oid.nonce_store_init(db)
    first_conn = audit.connect(db)
    second_conn = audit.connect(db)
    try:
        cur_first = first_conn.execute(
            "INSERT OR IGNORE INTO openid_nonces (op_endpoint, nonce, at) VALUES (?, ?, ?)",
            (ENDPOINT, "nonce-x", NOW),
        )
        first_conn.commit()
        cur_second = second_conn.execute(
            "INSERT OR IGNORE INTO openid_nonces (op_endpoint, nonce, at) VALUES (?, ?, ?)",
            (ENDPOINT, "nonce-x", NOW),
        )
        second_conn.commit()
        assert (cur_first.rowcount, cur_second.rowcount) == (1, 0)
    finally:
        first_conn.close()
        second_conn.close()
    # Y la función pública, también con conexión nueva, ve el replay.
    assert oid.consume_nonce_db(db, ENDPOINT, "nonce-x", NOW) is False


def test_consume_nonce_db_single_winner(tmp_path) -> None:
    db = tmp_path / "panel.db"
    assert oid.consume_nonce_db(db, ENDPOINT, "nonce-1", NOW) is True
    assert oid.consume_nonce_db(db, ENDPOINT, "nonce-1", NOW) is False


def test_consume_nonce_db_is_scoped_by_op_endpoint(tmp_path) -> None:
    db = tmp_path / "panel.db"
    assert oid.consume_nonce_db(db, ENDPOINT, "nonce-2", NOW) is True
    assert oid.consume_nonce_db(db, "https://other.example/openid", "nonce-2", NOW) is True
    assert oid.consume_nonce_db(db, ENDPOINT, "nonce-2", NOW) is False


def test_consume_nonce_db_purges_older_than_a_day(tmp_path) -> None:
    db = tmp_path / "panel.db"
    assert oid.consume_nonce_db(db, ENDPOINT, "viejo", NOW - 90000) is True
    assert oid.consume_nonce_db(db, ENDPOINT, "nuevo", NOW) is True
    assert oid.consume_nonce_db(db, ENDPOINT, "viejo", NOW) is True  # ya purgado
    assert oid.consume_nonce_db(db, ENDPOINT, "nuevo", NOW) is False


# -- http_post --------------------------------------------------------------


class FakeHTTPResponse:
    def __init__(self, body: bytes = b"", status: int = 200) -> None:
        self.body = body
        self.status = status

    def __enter__(self) -> "FakeHTTPResponse":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class FakeOpener:
    def __init__(self, response: FakeHTTPResponse | Exception) -> None:
        self.response = response
        self.calls: list[tuple[urllib.request.Request, float | None]] = []

    def open(self, request, timeout=None):
        self.calls.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_http_post_uses_verified_tls_and_timeout(monkeypatch) -> None:
    seen: dict[str, Any] = {}
    opener = FakeOpener(FakeHTTPResponse(b"ns:x\nis_valid:true\n"))

    def build():
        seen["opener"] = opener
        return opener

    monkeypatch.setattr(oid, "_build_opener", build)
    body = oid.http_post(ENDPOINT, {"openid.mode": "check_authentication"}, timeout=3.5)
    assert body == "ns:x\nis_valid:true\n"
    request, timeout = opener.calls[-1]
    assert request.full_url == ENDPOINT
    assert request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/x-www-form-urlencoded"
    assert request.data == b"openid.mode=check_authentication"
    assert timeout == 3.5
    assert seen["opener"] is opener


def test_default_opener_uses_verified_tls(monkeypatch) -> None:
    real_create = ssl.create_default_context
    created: dict[str, ssl.SSLContext] = {}

    def record_context() -> ssl.SSLContext:
        context = real_create()
        created["context"] = context
        return context

    monkeypatch.setattr(oid.ssl, "create_default_context", record_context)
    opener = oid._build_opener()
    https = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https) == 1
    assert https[0]._context is created["context"]
    assert created["context"].verify_mode == ssl.CERT_REQUIRED
    assert created["context"].check_hostname is True


def test_default_opener_refuses_to_follow_redirects() -> None:
    """Hallazgo 12: el opener lleva el handler que no sigue 3xx."""
    opener = oid._build_opener()
    redirects = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert len(redirects) == 1
    assert redirects[0].redirect_request(
        urllib.request.Request(ENDPOINT, data=b"x"),
        None,
        302,
        "Found",
        {},
        "https://evil.example/openid",
    ) is None


def test_http_post_rejects_a_3xx_response(monkeypatch) -> None:
    """Hallazgo 12: aunque llegue como respuesta, un 3xx no es un cuerpo válido."""
    response = FakeHTTPResponse(b"ns:x\nis_valid:true\n", status=302)
    monkeypatch.setattr(oid, "_build_opener", lambda: FakeOpener(response))
    with pytest.raises(oid.OpenIdError) as excinfo:
        oid.http_post(ENDPOINT, {"openid.mode": "check_authentication"})
    assert excinfo.value.reason == "redirect"


def test_http_post_rejects_a_3xx_http_error(monkeypatch) -> None:
    """El handler sin redirecciones lanza `HTTPError` con el 3xx: motivo propio."""
    error = urllib.error.HTTPError(
        ENDPOINT, 302, "Found", email.message.Message(), None
    )
    monkeypatch.setattr(oid, "_build_opener", lambda: FakeOpener(error))
    with pytest.raises(oid.OpenIdError) as excinfo:
        oid.http_post(ENDPOINT, {"openid.mode": "check_authentication"})
    assert excinfo.value.reason == "redirect"


def test_http_post_rejects_a_body_that_is_not_utf8(monkeypatch) -> None:
    """Sol R2 P3: la decodificación es estricta, no `errors="replace"`.

    Con reemplazo, un byte suelto se vuelve U+FFFD y el cuerpo podía colarse
    como `is_valid:true` si el resto encajaba; ahora es un fallo explícito.
    """
    response = FakeHTTPResponse(b"ns:\xff\nis_valid:true\n")
    monkeypatch.setattr(oid, "_build_opener", lambda: FakeOpener(response))
    with pytest.raises(oid.OpenIdError) as excinfo:
        oid.http_post(ENDPOINT, {"openid.mode": "check_authentication"})
    assert excinfo.value.reason == "encoding"
