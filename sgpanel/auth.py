"""Contraseña compartida, sesiones, bloqueo por IP y CSRF (SPEC §3)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from . import audit
from .config import AuthConfig

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("la contraseña no puede estar vacía")
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    """Comprueba argon2 con comparación en tiempo constante.

    `argon2` compara el hash internamente sin cortocircuitos; los hash
    inválidos o vacíos se rechazan siempre.
    """
    if not stored_hash or not password:
        return False
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_matches(cookie_value: str | None, supplied: str | None) -> bool:
    if not cookie_value or not supplied:
        return False
    return hmac.compare_digest(cookie_value, supplied)


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Session:
    session_id: str  # hash corto de la cookie, para auditoría
    ip: str
    expires_at: float


class AuthService:
    """Sesiones y bloqueo persistidos en panel.db."""

    def __init__(self, db_path: str | Path, cfg: AuthConfig):
        self.db_path = Path(db_path)
        self.cfg = cfg
        audit.init_db(self.db_path)

    # -- bloqueo por IP ---------------------------------------------------
    def lock_remaining(self, ip: str, now: float | None = None) -> float:
        """Segundos restantes de bloqueo para `ip` (0.0 si no está bloqueada)."""
        now = time.time() if now is None else now
        window = self.cfg.lockout_minutes * 60
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n, MAX(at) AS last FROM login_failures WHERE ip = ? AND at >= ?",
                (ip, now - window),
            ).fetchone()
        finally:
            conn.close()
        if not row or row["n"] < self.cfg.max_failures:
            return 0.0
        until = float(row["last"]) + window
        return max(0.0, until - now)

    def record_failure(self, ip: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        conn = audit.connect(self.db_path)
        try:
            conn.execute("INSERT INTO login_failures (ip, at) VALUES (?, ?)", (ip, now))
            # Poda de intentos fuera de la ventana para no crecer sin límite.
            conn.execute(
                "DELETE FROM login_failures WHERE at < ?",
                (now - self.cfg.lockout_minutes * 60 * 4,),
            )
            conn.commit()
        finally:
            conn.close()

    def clear_failures(self, ip: str) -> None:
        conn = audit.connect(self.db_path)
        try:
            conn.execute("DELETE FROM login_failures WHERE ip = ?", (ip,))
            conn.commit()
        finally:
            conn.close()

    # -- sesiones ---------------------------------------------------------
    def create_session(self, ip: str, now: float | None = None) -> str:
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(32)  # 32 bytes aleatorios
        conn = audit.connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO sessions (token_hash, created_at, expires_at, ip) VALUES (?, ?, ?, ?)",
                (_sha256_hex(token), now, now + self.cfg.session_hours * 3600, ip),
            )
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            conn.commit()
        finally:
            conn.close()
        return token

    def validate_session(self, token: str | None, now: float | None = None) -> Session | None:
        if not token:
            return None
        now = time.time() if now is None else now
        token_hash = _sha256_hex(token)
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT token_hash, expires_at, ip FROM sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
        finally:
            conn.close()
        if not row or float(row["expires_at"]) <= now:
            return None
        return Session(session_id=token_hash[:12], ip=row["ip"], expires_at=float(row["expires_at"]))

    def delete_session(self, token: str | None) -> None:
        if not token:
            return
        conn = audit.connect(self.db_path)
        try:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_sha256_hex(token),))
            conn.commit()
        finally:
            conn.close()

    # -- login ------------------------------------------------------------
    def login(self, ip: str, password: str, now: float | None = None) -> tuple[str | None, float]:
        """Devuelve (token|None, segundos_de_bloqueo)."""
        now = time.time() if now is None else now
        remaining = self.lock_remaining(ip, now)
        if remaining > 0:
            return None, remaining
        if not verify_password(self.cfg.password_hash, password):
            self.record_failure(ip, now)
            return None, 0.0
        self.clear_failures(ip)
        return self.create_session(ip, now), 0.0


__all__ = [
    "AuthService",
    "Session",
    "csrf_matches",
    "hash_password",
    "new_csrf_token",
    "verify_password",
]
