"""Acceso de emergencia (SPEC-V3 §12): enlaces de un solo uso creados en el servidor.

Detrás de Caddy todo llega desde loopback, así que «solo desde el servidor» no
protege nada: en modo `steam` no hay formulario de contraseña en la web. Quien
tiene acceso al servidor ejecuta

    python -m sgpanel emergency-link --config panel.toml

y obtiene `{public_url}/auth/emergency?t=<token>`. Abrir el enlace consume el
token de forma atómica y abre una sesión `kind = emergency` (la abre
`routes/steam_auth.py`, no este módulo).

En la base solo queda el sha256 del token: quien lea `panel.db` no puede abrir
el enlace. El consumo es un único `UPDATE ... WHERE used_at IS NULL AND
expires_at > ?` dentro de `BEGIN IMMEDIATE`: de dos peticiones simultáneas con
el mismo token, `rowcount == 1` en una sola.

El reloj se inyecta (`now`), como en `sessions.py`: nada de `time.time()`.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from pathlib import Path

from . import audit

#: §12: el enlace caduca a los 10 minutos.
LINK_TTL_S = 600.0

#: Bytes de entropía del token (32 → 43 caracteres urlsafe).
TOKEN_BYTES = 32

SCHEMA = """
CREATE TABLE IF NOT EXISTS emergency_links (
    token_hash TEXT PRIMARY KEY,     -- sha256 del token; el token no se guarda
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at    REAL                  -- NULL = sin usar
);

CREATE INDEX IF NOT EXISTS idx_emergency_links_expires ON emergency_links(expires_at);
"""


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def init(db: str | Path) -> None:
    """Crea `emergency_links` si falta (idempotente)."""
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db), timeout=5.0)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def create_link(db: Path, now: float) -> str:
    """Crea un enlace de un solo uso y devuelve el token en claro.

    El token solo existe en el valor devuelto: en la base queda su sha256.
    Purga los enlaces ya usados o caducados en la misma transacción.
    """
    stamp = float(now)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    init(db)
    conn = audit.connect(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM emergency_links WHERE used_at IS NOT NULL OR expires_at <= ?",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO emergency_links (token_hash, created_at, expires_at, used_at) "
            "VALUES (?, ?, ?, NULL)",
            (_hash_token(token), stamp, stamp + LINK_TTL_S),
        )
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
    return token


def consume(db: Path, token: str, now: float) -> bool:
    """Marca el token como usado. `True` solo si lo gastó esta llamada.

    Un token desconocido, ya usado o caducado devuelve `False`. La condición va
    en el `WHERE` del `UPDATE`, no en un `SELECT` previo: dos llamadas
    simultáneas no pueden ganar las dos.
    """
    if not token:
        return False
    stamp = float(now)
    init(db)
    conn = audit.connect(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE emergency_links SET used_at = ? "
            "WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
            (stamp, _hash_token(token), stamp),
        )
        conn.commit()
        return cursor.rowcount == 1
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


__all__ = ["LINK_TTL_S", "TOKEN_BYTES", "consume", "create_link", "init"]
