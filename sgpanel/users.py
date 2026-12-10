"""Usuarios y concesiones (SPEC-V3 §4 y §13).

Este módulo **solo persiste**: no decide quién puede conceder ni qué concede un
permiso (eso es ``perms.py``, otro carril). Las tablas ``users`` y ``grants``
viven en la misma ``panel.db`` que el resto (``audit.connect``), pero se crean
en ``init()`` de aquí, no en ``audit.init_db``.

Contrato transaccional (§6, ``sgpanel/auditmodel.py``): ``grant``, ``revoke`` y
``set_disabled`` abren cada una **una** transacción ``BEGIN IMMEDIATE``, aplican
el cambio, llaman a ``write(conn, AuditEntry(...))`` con esa misma conexión y
confirman una sola vez. Si el escritor lanza, el ``rollback`` deja la base como
estaba: no hay cambio sin su entrada de auditoría ni entrada sin su cambio.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

from . import audit
from .auditmodel import Actor, AuditEntry, AuditWriter

# Catálogo cerrado de permisos, copiado literalmente de SPEC-V3 §4 (mismo orden
# que la tabla). La fuente de verdad será ``perms.PERMISSIONS`` (otro carril);
# el integrador sustituirá esta copia local por ese import. Un permiso fuera de
# aquí es un error en ``grant``.
PERMISSIONS: tuple[str, ...] = (
    "players.view",
    "map.view",
    "inventory.view",
    "inventory.edit",
    "players.kick",
    "players.ban",
    "players.reset",
    "groups.manage",
    "incidents.view",
    "incidents.manage",
    "audit.view",
    "users.view",
    "perms.grant",
)

# Nombres de auditoría. El vocabulario del resto del panel son verbos sueltos
# («kick», «ban», «reset»), así que aquí van «grant», «revoke», «disable» y
# «enable».
ACTION_GRANT = "grant"
ACTION_REVOKE = "revoke"
ACTION_DISABLE = "disable"
ACTION_ENABLE = "enable"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    steam64    TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_login REAL NOT NULL,
    disabled   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS grants (
    steam64    TEXT NOT NULL,
    perm       TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    granted_at REAL NOT NULL,
    PRIMARY KEY (steam64, perm)
);
"""

# Añade o actualiza la ficha en un solo statement (dos logins simultáneos del
# mismo Steam64 no pueden chocar en el PRIMARY KEY). ``first_seen`` y
# ``disabled`` se conservan; el nombre solo se pisa si llega uno no vacío, para
# que un ADM sin nombre visible no borre el último nombre conocido.
_RECORD_LOGIN_SQL = """
INSERT INTO users (steam64, name, first_seen, last_login, disabled)
VALUES (?, ?, ?, ?, 0)
ON CONFLICT(steam64) DO UPDATE SET
    last_login = excluded.last_login,
    name       = CASE WHEN excluded.name <> '' THEN excluded.name ELSE users.name END
"""


def _begin(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")


def init(db: Path) -> None:
    """Crea ``users`` y ``grants`` si faltan. Idempotente sobre BD nueva o de V2."""
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = audit.connect(db)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def record_login(db: Path, steam64: str, name: str, now: float) -> None:
    """Alta en el primer login; después actualiza ``last_login`` y el nombre."""
    conn = audit.connect(db)
    try:
        conn.execute(_RECORD_LOGIN_SQL, (steam64, (name or "").strip(), now, now))
        conn.commit()
    finally:
        conn.close()


def get(db: Path, steam64: str) -> dict | None:
    """Ficha del usuario, o ``None`` si nunca entró. ``disabled`` sale como bool."""
    conn = audit.connect(db)
    try:
        row = conn.execute(
            "SELECT steam64, name, first_seen, last_login, disabled FROM users WHERE steam64 = ?",
            (steam64,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "steam64": row["steam64"],
        "name": row["name"],
        "first_seen": row["first_seen"],
        "last_login": row["last_login"],
        "disabled": bool(row["disabled"]),
    }


def list_users(db: Path) -> list[dict]:
    """Todos los usuarios, por nombre (sin distinguir mayúsculas) y Steam64."""
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT steam64, name, first_seen, last_login, disabled FROM users "
            "ORDER BY name COLLATE NOCASE, steam64"
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "steam64": row["steam64"],
            "name": row["name"],
            "first_seen": row["first_seen"],
            "last_login": row["last_login"],
            "disabled": bool(row["disabled"]),
        }
        for row in rows
    ]


def grants_of(db: Path, steam64: str) -> frozenset[str]:
    """Permisos concedidos en la base, tal cual. Se leen en cada petición (§4)."""
    conn = audit.connect(db)
    try:
        rows = conn.execute("SELECT perm FROM grants WHERE steam64 = ?", (steam64,)).fetchall()
    finally:
        conn.close()
    return frozenset(row["perm"] for row in rows)


def grant(db: Path, steam64: str, perm: str, actor: Actor, now: float, write: AuditWriter) -> None:
    """Concede ``perm`` de forma idempotente, auditado en la misma transacción.

    Un segundo ``grant`` del mismo permiso no cambia nada: se conserva
    ``granted_by``/``granted_at`` del primero y la entrada de auditoría lo dice.
    """
    if perm not in PERMISSIONS:
        raise ValueError(f"permiso desconocido: {perm!r}")
    conn = audit.connect(db)
    try:
        _begin(conn)
        existing = conn.execute(
            "SELECT 1 FROM grants WHERE steam64 = ? AND perm = ?", (steam64, perm)
        ).fetchone()
        conn.execute(
            "INSERT INTO grants (steam64, perm, granted_by, granted_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(steam64, perm) DO NOTHING",
            (steam64, perm, actor.steam64, now),
        )
        detail = f"perm={perm}" + ("" if existing is None else " already=1")
        write(conn, AuditEntry(ACTION_GRANT, actor, target=steam64, detail=detail))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def revoke(db: Path, steam64: str, perm: str, actor: Actor, now: float, write: AuditWriter) -> bool:
    """Retira ``perm``. ``True`` solo si había algo que retirar (y se auditó)."""
    conn = audit.connect(db)
    try:
        _begin(conn)
        cursor = conn.execute("DELETE FROM grants WHERE steam64 = ? AND perm = ?", (steam64, perm))
        removed = cursor.rowcount > 0
        if removed:
            write(conn, AuditEntry(ACTION_REVOKE, actor, target=steam64, detail=f"perm={perm}"))
        conn.commit()
        return removed
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_disabled(
    db: Path,
    steam64: str,
    disabled: bool,
    actor: Actor,
    now: float,
    write: AuditWriter,
    close_sessions: Callable[[sqlite3.Connection, str, float], int],
) -> None:
    """Marca ``disabled`` y, al deshabilitar, cierra las sesiones vivas en la misma transacción.

    ``close_sessions(conn, steam64, now)`` recibe la conexión abierta: el
    integrador le pasa un cierre ligado a ``reason="disabled"`` y a este mismo
    escritor (``sessions.close_all_in_tx``). Devuelve cuántas cerró, que va en el
    detalle de la auditoría. Un Steam64 sin ficha es un error (``KeyError``):
    ``disabled`` solo tiene sentido sobre un usuario que existe.
    """
    conn = audit.connect(db)
    try:
        _begin(conn)
        row = conn.execute("SELECT disabled FROM users WHERE steam64 = ?", (steam64,)).fetchone()
        if row is None:
            raise KeyError(f"usuario desconocido: {steam64}")
        was_disabled = bool(row["disabled"])
        conn.execute(
            "UPDATE users SET disabled = ? WHERE steam64 = ?", (1 if disabled else 0, steam64)
        )
        closed = 0
        if disabled:
            closed = int(close_sessions(conn, steam64, now))
        detail = f"disabled={int(disabled)} sessions_closed={closed}"
        if was_disabled == bool(disabled):
            detail += " noop=1"
        action = ACTION_DISABLE if disabled else ACTION_ENABLE
        write(conn, AuditEntry(action, actor, target=steam64, detail=detail))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
