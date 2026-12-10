"""Sesiones del panel (SPEC-V3 §5 y §13).

Tabla ``user_sessions`` en ``panel.db``. Un token de 32 bytes urlsafe viaja en la
cookie; en la base solo queda su sha256. El cierre es idempotente (``UPDATE ...
WHERE ended_at IS NULL``) y cada cierre efectivo escribe su ``session_end`` con
el escritor transaccional recibido (``sgpanel.auditmodel``), dentro de la misma
transacción ``BEGIN IMMEDIATE`` que cambia la fila.

Todas las funciones reciben ``now`` inyectado (segundos unix); no usan
``time.time()``. ``idle_s`` y ``absolute_s`` son segundos.

Reglas de vencimiento (§5):
- inactividad: ``now - last_activity > idle_s``;
- absoluto: ``now - created_at > absolute_s``;
- hora de cierre registrada: ``min(last_activity + idle_s, created_at + absolute_s)``
  (el vencimiento que llegue antes), nunca la de detección.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .auditmodel import Actor, AuditEntry, AuditWriter

#: Tipos de sesión admitidos (columna ``kind``).
KINDS = ("steam", "emergency", "password")

#: Motivos de cierre previstos (columna ``end_reason``).
END_REASONS = ("logout", "idle_timeout", "absolute_timeout", "revoked", "disabled")

SCHEMA = """
CREATE TABLE IF NOT EXISTS user_sessions (
    session_id    TEXT PRIMARY KEY,      -- público, 16 hex, distinto del token
    token_hash    TEXT NOT NULL UNIQUE,  -- sha256 del token de la cookie
    steam64       TEXT NOT NULL,         -- '' para la sesión de emergencia
    kind          TEXT NOT NULL,         -- steam | emergency | password
    ip            TEXT NOT NULL DEFAULT '',
    user_agent    TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL,
    last_activity REAL NOT NULL,         -- actividad humana, no sondeo
    last_seen     REAL NOT NULL,         -- cualquier petición autenticada
    ended_at      REAL,                  -- NULL = abierta
    end_reason    TEXT                   -- logout | idle_timeout | absolute_timeout | revoked | disabled
);

CREATE INDEX IF NOT EXISTS idx_user_sessions_open ON user_sessions(ended_at);
CREATE INDEX IF NOT EXISTS idx_user_sessions_steam ON user_sessions(steam64, created_at);
"""

_COLUMNS = (
    "session_id, token_hash, steam64, kind, ip, user_agent, "
    "created_at, last_activity, last_seen, ended_at, end_reason"
)


@dataclass(frozen=True)
class SessionInfo:
    """Datos públicos de una sesión (sin el token ni el hash)."""

    session_id: str
    steam64: str
    kind: str
    ip: str
    created_at: float
    last_activity: float


# -- utilidades ------------------------------------------------------------


def _connect(db: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def init(db: str | Path) -> None:
    """Crea la tabla ``user_sessions`` y sus índices (idempotente)."""
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db), timeout=5.0)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _info(row: sqlite3.Row) -> SessionInfo:
    return SessionInfo(
        session_id=row["session_id"],
        steam64=row["steam64"],
        kind=row["kind"],
        ip=row["ip"],
        created_at=float(row["created_at"]),
        last_activity=float(row["last_activity"]),
    )


def _system_actor(row: sqlite3.Row) -> Actor:
    """Actor de un cierre automático: la sesión, marcado como sistema.

    Conserva ``steam64``/``session_id``/``ip`` para que las consultas de
    auditoría por persona encuentren el cierre; ``label`` distingue al sistema.
    """
    return Actor(
        steam64=row["steam64"],
        session_id=row["session_id"],
        ip=row["ip"],
        label="system",
    )


def _expiry(
    last_activity: float, created_at: float, now: float, idle_s: float, absolute_s: float
) -> tuple[str, float] | None:
    """(motivo, hora) del vencimiento que llegue antes; None si sigue viva."""
    idle_at = float(last_activity) + float(idle_s)
    absolute_at = float(created_at) + float(absolute_s)
    if now > idle_at or now > absolute_at:
        if idle_at <= absolute_at:
            return "idle_timeout", idle_at
        return "absolute_timeout", absolute_at
    return None


def expiry(
    last_activity: float, created_at: float, now: float, idle_s: float, absolute_s: float
) -> tuple[str, float] | None:
    """Vencimiento de una sesión con ese reloj (§5), para revalidar con la transacción abierta.

    Es el mismo cálculo que usa ``validate``/``sweep``: ``(motivo, hora)`` si a
    ``now`` ya venció, ``None`` si sigue viva. ``routes/access.py`` lo llama
    dentro de su ``BEGIN IMMEDIATE`` (hallazgo 4 de la ronda 2 de Sol).
    """
    return _expiry(last_activity, created_at, now, idle_s, absolute_s)


def _finish_row(
    conn: sqlite3.Connection,
    session_id: str,
    reason: str,
    at: float,
    actor: Actor,
    write: AuditWriter,
) -> bool:
    """Cierra la fila si sigue abierta y audita; True solo si la cerró esta llamada.

    Debe llamarse dentro de la transacción del llamador (no hace commit).
    """
    cursor = conn.execute(
        "UPDATE user_sessions SET ended_at = ?, end_reason = ? "
        "WHERE session_id = ? AND ended_at IS NULL",
        (float(at), reason, session_id),
    )
    if cursor.rowcount != 1:
        return False
    write(
        conn,
        AuditEntry(
            "session_end",
            actor,
            target=f"session:{session_id}",
            detail=reason,
            at=float(at),
        ),
    )
    return True


def _users_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
    ).fetchone()
    return row is not None


# -- API (§13) -------------------------------------------------------------


def open_session(
    db: Path,
    steam64: str,
    kind: str,
    ip: str,
    user_agent: str,
    now: float,
    write: AuditWriter,
) -> tuple[str, SessionInfo]:
    """Abre una sesión y devuelve ``(token, SessionInfo)``.

    Comprueba ``users.disabled`` en la misma transacción que inserta, si la
    tabla ``users`` existe (la crea otro carril). Un usuario deshabilitado lanza
    ``PermissionError`` y no deja fila. La apertura audita ``session_start``.
    """
    if kind not in KINDS:
        raise ValueError(f"tipo de sesión inválido: {kind!r}")
    stamp = float(now)
    token = secrets.token_urlsafe(32)
    token_hash = _hash_token(token)
    session_id = secrets.token_hex(8)  # 16 hex, público
    init(db)
    conn = _connect(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if _users_table(conn):
            user = conn.execute(
                "SELECT disabled FROM users WHERE steam64 = ?", (steam64,)
            ).fetchone()
            if user is not None and int(user["disabled"]):
                raise PermissionError(f"usuario deshabilitado: {steam64}")
        conn.execute(
            "INSERT INTO user_sessions "
            "(session_id, token_hash, steam64, kind, ip, user_agent, "
            " created_at, last_activity, last_seen, ended_at, end_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            (session_id, token_hash, steam64, kind, ip, user_agent, stamp, stamp, stamp),
        )
        actor = Actor(
            steam64=steam64,
            session_id=session_id,
            ip=ip,
            label="emergency" if kind == "emergency" else "",
        )
        write(
            conn,
            AuditEntry(
                "session_start",
                actor,
                target=f"session:{session_id}",
                detail=kind,
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return token, SessionInfo(
        session_id=session_id,
        steam64=steam64,
        kind=kind,
        ip=ip,
        created_at=stamp,
        last_activity=stamp,
    )


def validate(
    db: Path,
    token: str | None,
    now: float,
    idle_s: float,
    absolute_s: float,
    activity: bool,
    write: AuditWriter,
) -> SessionInfo | None:
    """Valida el token de la cookie.

    ``activity=True`` renueva ``last_activity`` (interacción humana);
    ``activity=False`` (sondeo) solo actualiza ``last_seen``. Una sesión vencida
    se cierra aquí mismo (evento ``session_end`` con la hora del vencimiento) y
    se devuelve ``None``. Token desconocido o sesión ya cerrada: ``None``.
    """
    if not token:
        return None
    stamp = float(now)
    init(db)
    conn = _connect(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM user_sessions WHERE token_hash = ?",
            (_hash_token(token),),
        ).fetchone()
        if row is None or row["ended_at"] is not None:
            conn.execute("COMMIT")
            return None
        expired = _expiry(row["last_activity"], row["created_at"], stamp, idle_s, absolute_s)
        if expired is not None:
            reason, expiry = expired
            _finish_row(conn, row["session_id"], reason, expiry, _system_actor(row), write)
            conn.execute("COMMIT")
            return None
        last_activity = max(float(row["last_activity"]), stamp) if activity else float(
            row["last_activity"]
        )
        conn.execute(
            "UPDATE user_sessions SET last_seen = ?, last_activity = ? "
            "WHERE session_id = ? AND ended_at IS NULL",
            (stamp, last_activity, row["session_id"]),
        )
        conn.execute("COMMIT")
        return SessionInfo(
            session_id=row["session_id"],
            steam64=row["steam64"],
            kind=row["kind"],
            ip=row["ip"],
            created_at=float(row["created_at"]),
            last_activity=last_activity,
        )
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def close(
    db: Path,
    session_id: str,
    reason: str,
    at: float,
    actor: Actor,
    write: AuditWriter,
) -> bool:
    """Cierra una sesión. ``True`` solo si la cerró esta llamada.

    Idempotente: la primera transición gana y solo esa escribe auditoría.
    """
    init(db)
    conn = _connect(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM user_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None or row["ended_at"] is not None:
            conn.execute("COMMIT")
            return False
        closed = _finish_row(
            conn, row["session_id"], reason, float(at), actor, write
        )
        conn.execute("COMMIT")
        return closed
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def close_all_in_tx(
    conn: sqlite3.Connection,
    steam64: str,
    now: float,
    reason: str,
    actor: Actor,
    write: AuditWriter,
) -> int:
    """Cierra todas las sesiones abiertas de ``steam64`` sin hacer commit.

    Para ``users.set_disabled``: el llamador ya tiene una transacción
    ``BEGIN IMMEDIATE`` abierta y decide cuándo confirmar. Devuelve cuántas cerró.
    """
    rows = conn.execute(
        "SELECT session_id FROM user_sessions "
        "WHERE steam64 = ? AND ended_at IS NULL ORDER BY created_at, session_id",
        (steam64,),
    ).fetchall()
    closed = 0
    for row in rows:
        # La conexión es del llamador y puede no tener row_factory: índice posicional.
        if _finish_row(conn, row[0], reason, float(now), actor, write):
            closed += 1
    return closed


def sweep(
    db: Path,
    now: float,
    idle_s: float,
    absolute_s: float,
    write: AuditWriter,
) -> list[tuple[str, str, float]]:
    """Cierra las sesiones vencidas. Devuelve ``[(session_id, motivo, hora)]``.

    La lectura y los cierres van en la misma transacción ``BEGIN IMMEDIATE``: la
    comprobación se hace con los valores re-leídos, no con una foto previa.
    """
    stamp = float(now)
    init(db)
    conn = _connect(db)
    closed: list[tuple[str, str, float]] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM user_sessions WHERE ended_at IS NULL "
            "ORDER BY created_at, session_id"
        ).fetchall()
        for row in rows:
            expired = _expiry(
                row["last_activity"], row["created_at"], stamp, idle_s, absolute_s
            )
            if expired is None:
                continue
            reason, expiry = expired
            if _finish_row(conn, row["session_id"], reason, expiry, _system_actor(row), write):
                closed.append((row["session_id"], reason, expiry))
        conn.execute("COMMIT")
        return closed
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def revoke_emergency_sessions(db: Path, now: float, write: AuditWriter) -> list[str]:
    """Cierra en bloque las sesiones ``kind = 'emergency'`` abiertas con motivo ``revoked``.

    Se llama al arrancar con ``auth.emergency_link = false`` (hallazgo 11 de la
    ronda 2 de Sol): la comprobación perezosa solo cierra la sesión si alguien
    presenta la cookie durante el apagado; una que nadie usa volvía a valer si
    el canal se reactivaba antes de su vencimiento. Idempotente: solo cierra
    (y audita) las que seguían abiertas y devuelve sus ``session_id``.
    """
    stamp = float(now)
    init(db)
    conn = _connect(db)
    closed: list[str] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT session_id, steam64, ip FROM user_sessions "
            "WHERE kind = 'emergency' AND ended_at IS NULL ORDER BY created_at, session_id"
        ).fetchall()
        for row in rows:
            if _finish_row(conn, row["session_id"], "revoked", stamp, _system_actor(row), write):
                closed.append(row["session_id"])
        conn.execute("COMMIT")
        return closed
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def active(
    db: Path, now: float, seen_within_s: float | None = None
) -> list[SessionInfo]:
    """Sesiones abiertas; con ``seen_within_s``, solo las vistas hace <= ese tiempo."""
    init(db)
    clauses = ["ended_at IS NULL"]
    params: list[float] = []
    if seen_within_s is not None:
        clauses.append("last_seen >= ?")
        params.append(float(now) - float(seen_within_s))
    conn = _connect(db)
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM user_sessions WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at, session_id",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [_info(row) for row in rows]


def history(
    db: Path, steam64: str | None, limit: int, before: float | None
) -> list[dict]:
    """Historial de sesiones, de la más reciente a la más antigua.

    ``steam64=None``: todas. ``before``: solo ``created_at`` anterior (paginación).
    """
    limit = max(1, min(int(limit), 500))
    init(db)
    clauses: list[str] = []
    params: list[object] = []
    if steam64 is not None:
        clauses.append("steam64 = ?")
        params.append(steam64)
    if before is not None:
        clauses.append("created_at < ?")
        params.append(float(before))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    params.append(limit)
    conn = _connect(db)
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM user_sessions {where}"
            "ORDER BY created_at DESC, session_id DESC LIMIT ?",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]
