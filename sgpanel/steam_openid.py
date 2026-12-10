"""Login con Steam vía OpenID 2.0 (SPEC-V3 §3 y §13).

Este módulo cubre los pasos 0 a 9 de §3.2: lectura de la query, comprobación de
la respuesta firmada y consumo atómico del nonce. NO crea sesiones ni cookies:
eso es del integrador (app.py / sessions.py).

Los efectos de red, el reloj y el almacén de nonces se inyectan para poder
probar sin red y sin esperas.
"""

from __future__ import annotations

import datetime as dt
import hmac
import re
import secrets
import ssl
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Mapping, Sequence

from sgpanel import audit

STEAM_OPENID_ENDPOINT = "https://steamcommunity.com/openid/login"
OPENID_NS = "http://specs.openid.net/auth/2.0"
IDENTIFIER_SELECT = "http://specs.openid.net/auth/2.0/identifier_select"

# Columnas mínimas que deben aparecer en `openid.signed` (§3.2 paso 6).
SIGNED_REQUIRED = (
    "op_endpoint",
    "claimed_id",
    "identity",
    "return_to",
    "response_nonce",
    "assoc_handle",
)

CLAIMED_ID_RE = re.compile(r"^https?://steamcommunity\.com/openid/id/(7656119[0-9]{10})$")
NONCE_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")

NONCE_WINDOW_S = 300.0
NONCE_RETENTION_S = 86400.0


class OpenIdError(Exception):
    """Fallo de verificación. `reason` es corto y va a la auditoría."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def new_state() -> str:
    """32 bytes aleatorios urlsafe, sin relleno (43 caracteres)."""
    return secrets.token_urlsafe(32)


def redirect_url(public_url: str, state: str) -> str:
    """URL de `checkid_setup` con todos los parámetros de §3.1 bien codificados.

    `return_to` y `realm` salen solo de `public_url`; nunca de `Host`.
    """
    base = public_url.rstrip("/")
    return_to = f"{base}/auth/steam/return?state={state}"
    pairs = [
        ("openid.ns", OPENID_NS),
        ("openid.mode", "checkid_setup"),
        ("openid.claimed_id", IDENTIFIER_SELECT),
        ("openid.identity", IDENTIFIER_SELECT),
        ("openid.return_to", return_to),
        ("openid.realm", f"{base}/"),
    ]
    return f"{STEAM_OPENID_ENDPOINT}?{urllib.parse.urlencode(pairs)}"


def parse_query(pairs: Sequence[tuple[str, str]]) -> dict[str, str]:
    """Convierte la lista de pares de la query en un Mapping.

    Cualquier parámetro repetido es un fallo: dos valores para la misma clave
    permiten que el framework y el verificador interpreten cosas distintas.
    """
    out: dict[str, str] = {}
    for key, value in pairs:
        if key in out:
            raise OpenIdError("duplicate_param")
        out[key] = value
    return out


def _canonical_return_to(public_url: str, state: str) -> str:
    return f"{public_url.rstrip('/')}/auth/steam/return?state={state}"


def _check_state(params: Mapping[str, str], state_cookie: str | None, now: float) -> str:
    state = params.get("state")
    if not state or state_cookie is None or not state_cookie:
        raise OpenIdError("state")
    if not hmac.compare_digest(state.encode("utf-8"), state_cookie.encode("utf-8")):
        raise OpenIdError("state")
    return state


def _check_return_to(params: Mapping[str, str], public_url: str, state: str) -> None:
    expected = _canonical_return_to(public_url, state)
    received = params.get("openid.return_to", "")
    if received != expected:
        raise OpenIdError("return_to")


def _check_endpoint(params: Mapping[str, str]) -> str:
    endpoint = params.get("openid.op_endpoint", "")
    if endpoint != STEAM_OPENID_ENDPOINT:
        raise OpenIdError("op_endpoint")
    return endpoint


def _check_claimed(params: Mapping[str, str]) -> str:
    claimed = params.get("openid.claimed_id", "")
    match = CLAIMED_ID_RE.match(claimed)
    if match is None:
        raise OpenIdError("claimed_id")
    if params.get("openid.identity", "") != claimed:
        raise OpenIdError("identity")
    return match.group(1)


def _check_signed(params: Mapping[str, str]) -> None:
    signed = [field.strip() for field in params.get("openid.signed", "").split(",")]
    if any(field not in signed for field in SIGNED_REQUIRED):
        raise OpenIdError("signed")


def _check_nonce_window(params: Mapping[str, str], now: float) -> str:
    nonce = params.get("openid.response_nonce", "")
    match = NONCE_TIME_RE.match(nonce)
    if match is None:
        raise OpenIdError("nonce")
    try:
        stamp = dt.datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=dt.timezone.utc
        ).timestamp()
    except ValueError:
        raise OpenIdError("nonce") from None
    if abs(now - stamp) >= NONCE_WINDOW_S:
        raise OpenIdError("nonce")
    return nonce


def _check_authentication(
    params: Mapping[str, str], post: Callable[[str, dict[str, str]], str]
) -> None:
    data = {key: value for key, value in params.items() if key.startswith("openid.")}
    data["openid.mode"] = "check_authentication"
    try:
        body = post(STEAM_OPENID_ENDPOINT, data)
    except Exception as exc:  # red caída, timeout, TLS, respuesta basura
        raise OpenIdError("network") from exc
    if not _has_is_valid_true(body):
        raise OpenIdError("is_valid")


def _has_is_valid_true(body: str) -> bool:
    for line in body.splitlines():
        if line.strip() == "is_valid:true":
            return True
    return False


def verify_return(
    params: Mapping[str, str],
    public_url: str,
    state_cookie: str | None,
    now: float,
    *,
    post: Callable[[str, dict[str, str]], str],
    consume_nonce: Callable[[str, str], bool],
) -> str:
    """Pasos 1-9 de §3.2. Devuelve el Steam64 o lanza `OpenIdError`.

    El nonce se consume SOLO después de `is_valid:true`; si `consume_nonce`
    devuelve False es un replay y tampoco se abre sesión.
    """
    state = _check_state(params, state_cookie, now)

    if params.get("openid.mode") != "id_res":
        raise OpenIdError("mode")

    _check_return_to(params, public_url, state)

    endpoint = _check_endpoint(params)

    steam64 = _check_claimed(params)

    _check_signed(params)

    nonce = _check_nonce_window(params, now)

    _check_authentication(params, post)

    if not consume_nonce(endpoint, nonce):
        raise OpenIdError("replay")

    return steam64


# -- almacén de nonces en panel.db -----------------------------------------

NONCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS openid_nonces (
    op_endpoint TEXT NOT NULL,
    nonce       TEXT NOT NULL,
    at          REAL NOT NULL,
    PRIMARY KEY (op_endpoint, nonce)
);
"""


def nonce_store_init(db: Path) -> None:
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = audit.connect(db)
    try:
        conn.executescript(NONCE_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def consume_nonce_db(db: Path, op_endpoint: str, nonce: str, now: float) -> bool:
    """INSERT atómico del nonce; False si ya estaba (replay).

    La clave primaria (op_endpoint, nonce) decide la carrera: de dos
    conexiones con el mismo nonce solo una ve `rowcount == 1`. Purga las
    entradas de más de un día.
    """
    nonce_store_init(db)
    conn = audit.connect(db)
    try:
        # BEGIN IMMEDIATE toma el bloqueo de escritura al empezar la
        # transacción: dos procesos no se quedan en un interbloqueo de
        # lectura->escritura y el busy timeout los serializa.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM openid_nonces WHERE at < ?", (float(now) - NONCE_RETENTION_S,))
        cursor = conn.execute(
            "INSERT OR IGNORE INTO openid_nonces (op_endpoint, nonce, at) VALUES (?, ?, ?)",
            (op_endpoint, nonce, float(now)),
        )
        conn.commit()
        return cursor.rowcount == 1
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# -- HTTP -------------------------------------------------------------------


def http_post(url: str, data: dict[str, str], timeout: float = 10.0) -> str:
    """POST `application/x-www-form-urlencoded` con TLS verificado (contexto por defecto)."""
    body = urllib.parse.urlencode(data).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    context = ssl.create_default_context()
    with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
        return response.read().decode("utf-8", errors="replace")
