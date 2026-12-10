"""panel.db: sesiones, bloqueo de login, auditoría y estado auxiliar (SPEC §3)."""

from __future__ import annotations

import json
import sqlite3
import time
import zlib
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at     REAL NOT NULL,
    action TEXT NOT NULL,
    actor  TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT 'ok',
    detail TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    ip         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS login_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_failures_ip ON login_failures(ip, at);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_resets (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           REAL NOT NULL,
    uid          TEXT NOT NULL,
    requested_by TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT ''
);

-- Órdenes del canal panel -> mod (V1.5, docs/ADMIN-QUEUE.md).
CREATE TABLE IF NOT EXISTS admin_orders (
    id         TEXT PRIMARY KEY,
    action     TEXT NOT NULL,
    group_id   TEXT NOT NULL,
    player_uid TEXT NOT NULL DEFAULT '',
    actor      TEXT NOT NULL DEFAULT '',
    created    REAL NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    result     TEXT NOT NULL DEFAULT '',
    detail     TEXT NOT NULL DEFAULT '',
    updated    REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_admin_orders_status ON admin_orders(status, created);

-- Auditoría de inventario (V2a, docs/SPEC-V2.md §2): una fila por orden de
-- inventario. Desde V2b guarda además el objeto afectado (`item_type`, `net` o
-- `item_path`) y las fotos de antes y de después, comprimidas con zlib (BLOB).
CREATE TABLE IF NOT EXISTS inventory_ops (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id     TEXT NOT NULL DEFAULT '',
    at           REAL NOT NULL,
    finished     REAL,
    actor        TEXT NOT NULL DEFAULT '',
    steam64      TEXT NOT NULL DEFAULT '',
    action       TEXT NOT NULL DEFAULT '',
    result       TEXT NOT NULL DEFAULT 'pending',
    object_count INTEGER,
    detail       TEXT NOT NULL DEFAULT '',
    item_type    TEXT NOT NULL DEFAULT '',
    net          TEXT NOT NULL DEFAULT '',
    item_path    TEXT NOT NULL DEFAULT '',
    photo_before BLOB,
    photo_after  BLOB
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_inventory_ops_order ON inventory_ops(order_id);
CREATE INDEX IF NOT EXISTS idx_inventory_ops_steam ON inventory_ops(steam64, at);

-- Última foto válida por jugador (V2b §2: «foto de antes» de una edición).
CREATE TABLE IF NOT EXISTS inventory_photos (
    steam64 TEXT PRIMARY KEY,
    at      REAL NOT NULL,
    source  TEXT NOT NULL DEFAULT '',
    data    BLOB NOT NULL
);
"""

# Columnas que la V2b añade a `inventory_ops`. Las BD creadas por la V2a no las
# tienen: `init_db` las añade con ALTER TABLE (migración compatible).
INVENTORY_OP_MIGRATIONS: dict[str, str] = {
    "item_type": "TEXT NOT NULL DEFAULT ''",
    "net": "TEXT NOT NULL DEFAULT ''",
    "item_path": "TEXT NOT NULL DEFAULT ''",
    "photo_before": "BLOB",
    "photo_after": "BLOB",
}


def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str | Path) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    """Añade a una BD de la V2a las columnas nuevas de `inventory_ops`."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(inventory_ops)")}
    for name, ddl in INVENTORY_OP_MIGRATIONS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE inventory_ops ADD COLUMN {name} {ddl}")


def log(
    db_path: str | Path,
    action: str,
    actor: str = "",
    target: str = "",
    result: str = "ok",
    detail: str = "",
    at: float | None = None,
) -> None:
    init_db(db_path)  # idempotente: actions.py tambien escribe sin pasar por Panel
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO audit (at, action, actor, target, result, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (time.time() if at is None else at, action, actor, target, result, detail),
        )
        conn.commit()
    finally:
        conn.close()


def recent(db_path: str | Path, limit: int = 200) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 1000))
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, at, action, actor, target, result, detail FROM audit ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        item = dict(row)
        item["at_iso"] = _iso(item["at"])
        out.append(item)
    return out


def _iso(ts: float) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def set_state(db_path: str | Path, key: str, value: str) -> None:
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


def get_state(db_path: str | Path, key: str, default: str = "") -> str:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


# -- inventario (V2a/V2b) ---------------------------------------------------


def pack_photo(data: Any) -> bytes:
    """JSON compacto + zlib: lo que se guarda en las columnas de foto."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return zlib.compress(raw, 9)


def unpack_photo(blob: Any) -> Any:
    """Inverso de `pack_photo`. Lanza `ValueError`/`zlib.error` si no es válido."""
    return json.loads(zlib.decompress(bytes(blob)).decode("utf-8"))


def begin_inventory_op(
    db_path: str | Path,
    order_id: str,
    actor: str,
    steam64: str,
    action: str,
    at: float | None = None,
    *,
    item_type: str = "",
    net: str = "",
    item_path: str = "",
    photo_before: bytes | None = None,
) -> None:
    """Registra la orden de inventario en `pending` (idempotente por order_id)."""
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO inventory_ops "
            "(order_id, at, actor, steam64, action, result, item_type, net, item_path, photo_before) "
            "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?) "
            "ON CONFLICT(order_id) DO NOTHING",
            (order_id, stamp, actor, steam64, action, item_type, net, item_path, photo_before),
        )
        conn.commit()
    finally:
        conn.close()


def mark_inventory_queued(
    db_path: str | Path,
    order_id: str,
    detail: str = "",
    at: float | None = None,
) -> None:
    """Deja la fila en `queued` (no final: `finished` sigue NULL)."""
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE inventory_ops SET result = 'queued', detail = ? "
            "WHERE order_id = ? AND finished IS NULL",
            (detail, order_id),
        )
        conn.execute(
            "UPDATE admin_orders SET detail = ?, updated = ? WHERE id = ? AND status = 'queued'",
            (detail, stamp, order_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_inventory_after(
    db_path: str | Path,
    order_id: str,
    data: Any | None,
) -> None:
    """Guarda la foto de después (None = sin foto válida)."""
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE inventory_ops SET photo_after = ? WHERE order_id = ?",
            (None if data is None else pack_photo(data), order_id),
        )
        conn.commit()
    finally:
        conn.close()


def finish_inventory_op(
    db_path: str | Path,
    order_id: str,
    result: str,
    object_count: int | None = None,
    detail: str = "",
    at: float | None = None,
) -> None:
    """Cierra la fila de `inventory_ops` con el resultado final (una sola vez)."""
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE inventory_ops SET result = ?, object_count = ?, detail = ?, finished = ? "
            "WHERE order_id = ? AND finished IS NULL",
            (result, object_count, detail, stamp, order_id),
        )
        conn.commit()
    finally:
        conn.close()


def save_inventory_photo(
    db_path: str | Path,
    steam64: str,
    data: Any,
    source: str = "",
    at: float | None = None,
) -> None:
    """Guarda la última foto válida de un jugador (la «de antes» de una edición)."""
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO inventory_photos (steam64, at, source, data) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(steam64) DO UPDATE SET at = excluded.at, source = excluded.source, "
            "data = excluded.data",
            (steam64, stamp, source, pack_photo(data)),
        )
        conn.commit()
    finally:
        conn.close()


def latest_inventory_photo(db_path: str | Path, steam64: str) -> dict[str, Any] | None:
    """Última foto guardada del jugador: {at, source, blob, data} o None."""
    init_db(db_path)
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT steam64, at, source, data FROM inventory_photos WHERE steam64 = ?",
            (steam64,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    item = dict(row)
    blob = bytes(item["data"])
    try:
        item["data"] = unpack_photo(blob)
    except (ValueError, zlib.error):
        item["data"] = None
    item["blob"] = blob
    return item


def get_inventory_op(db_path: str | Path, order_id: str) -> dict[str, Any] | None:
    init_db(db_path)
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT id, order_id, at, finished, actor, steam64, action, result, object_count, detail, "
            "item_type, net, item_path, photo_before, photo_after "
            "FROM inventory_ops WHERE order_id = ?",
            (order_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def recent_inventory_ops(db_path: str | Path, limit: int = 200) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 1000))
    init_db(db_path)
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, order_id, at, finished, actor, steam64, action, result, object_count, detail, "
            "item_type, net, item_path, photo_before IS NOT NULL AS has_before, "
            "photo_after IS NOT NULL AS has_after "
            "FROM inventory_ops ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def queued_order_ids(db_path: str | Path) -> list[str]:
    """Ids de órdenes en cola del mod (`queued`, §1.5), de la más antigua a la más nueva."""
    init_db(db_path)
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id FROM admin_orders WHERE status = 'queued' ORDER BY created, id"
        ).fetchall()
    finally:
        conn.close()
    return [row["id"] for row in rows]


def player_queued_orders(db_path: str | Path, steam64: str) -> list[dict[str, Any]]:
    """Órdenes en cola de un jugador, con el objeto afectado si lo hay."""
    init_db(db_path)
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT o.id, o.action, o.actor, o.created, o.updated, o.result, o.detail, "
            "p.item_type, p.net, p.item_path, p.at AS op_at "
            "FROM admin_orders o LEFT JOIN inventory_ops p ON p.order_id = o.id "
            "WHERE o.status = 'queued' AND o.player_uid = ? "
            "ORDER BY o.created, o.id",
            (steam64,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def add_pending_reset(db_path: str | Path, uid: str, requested_by: str, note: str = "") -> None:
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO pending_resets (at, uid, requested_by, note) VALUES (?, ?, ?, ?)",
            (time.time(), uid, requested_by, note),
        )
        conn.commit()
    finally:
        conn.close()


# -- órdenes de admin (V1.5) ------------------------------------------------


def create_order(
    db_path: str | Path,
    order_id: str,
    action: str,
    group_id: str,
    player_uid: str = "",
    actor: str = "",
    created: float | None = None,
) -> None:
    """Registra una orden recién encolada en estado `pending`."""
    stamp = time.time() if created is None else float(created)
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO admin_orders "
            "(id, action, group_id, player_uid, actor, created, status, result, detail, updated) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', '', '', ?)",
            (order_id, action, group_id, player_uid, actor, stamp, stamp),
        )
        conn.commit()
    finally:
        conn.close()


def get_order(db_path: str | Path, order_id: str) -> dict[str, Any] | None:
    init_db(db_path)
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT id, action, group_id, player_uid, actor, created, status, result, detail, updated "
            "FROM admin_orders WHERE id = ?",
            (order_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def update_order(
    db_path: str | Path,
    order_id: str,
    *,
    status: str,
    result: str = "",
    detail: str = "",
    updated: float | None = None,
    expected: tuple[str, ...] = ("pending", "unknown"),
) -> bool:
    """Transiciona una orden abierta. True solo para el que cerró el estado."""
    stamp = time.time() if updated is None else float(updated)
    init_db(db_path)
    markers = ", ".join("?" for _ in expected) or "''"
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            f"UPDATE admin_orders SET status = ?, result = ?, detail = ?, updated = ? "
            f"WHERE id = ? AND status IN ({markers})",
            (status, result, detail, stamp, order_id, *expected),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()
