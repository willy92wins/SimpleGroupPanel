"""panel.db: sesiones, bloqueo de login, auditoría y estado auxiliar (SPEC §3)."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import threading
import time
import types
import weakref
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any, cast

from sgpanel.auditmodel import AuditEntry

# `steam64`, `session_id` e `ip` son las columnas de la V3 (docs/SPEC-V3.md §6).
# En las BD nuevas las crea el esquema; en las de la V2 las añade `_migrate`.
SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         REAL NOT NULL,
    action     TEXT NOT NULL,
    actor      TEXT NOT NULL DEFAULT '',
    target     TEXT NOT NULL DEFAULT '',
    result     TEXT NOT NULL DEFAULT 'ok',
    detail     TEXT NOT NULL DEFAULT '',
    steam64    TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    ip         TEXT NOT NULL DEFAULT ''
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
-- `channel` (V2.1): canal en el que se encoló la orden (`storagelogger` o
-- `simplegroup`). Las órdenes antiguas, sin canal guardado, son de SimpleGroup.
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
    updated    REAL NOT NULL,
    channel    TEXT NOT NULL DEFAULT 'simplegroup'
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

-- Registro de eventos del mod (V2c, SPEC-V2 §3): una fila por línea del
-- `.jsonl`. `pos` es el offset en bytes del inicio de la línea dentro del
-- fichero (clave de idempotencia junto con `file`). `payload` guarda el objeto
-- JSON completo tal como lo escribió el mod. `grp` es el `group` del evento
-- (`group` es palabra reservada de SQL).
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    file    TEXT NOT NULL DEFAULT '',
    pos     INTEGER NOT NULL DEFAULT 0,
    at      REAL NOT NULL,
    t       TEXT NOT NULL DEFAULT '',
    type    TEXT NOT NULL DEFAULT '',
    uid     TEXT NOT NULL DEFAULT '',
    grp     TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}'
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_events_file_pos ON events(file, pos);
CREATE INDEX IF NOT EXISTS idx_events_type_at ON events(type, at);

-- Bandeja de incidencias (V2c, SPEC-V2 §4). `state`: open | seen | closed.
-- `first_event_at`/`last_event_at` (V2t): hora del evento para las reglas de
-- evento (la primera y la última de las que la alimentan) y de detección para
-- las de estado; NULL en las filas anteriores a la migración. `opened_at` y
-- `updated_at` siguen siendo la hora del panel.
-- El índice único parcial garantiza la deduplicación por (regla, entidad)
-- mientras la incidencia siga abierta o vista.
CREATE TABLE IF NOT EXISTS incidents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    rule        TEXT NOT NULL,
    severity    TEXT NOT NULL,
    entity_kind TEXT NOT NULL DEFAULT '',
    entity_key  TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    evidence    TEXT NOT NULL DEFAULT '{}',
    state       TEXT NOT NULL DEFAULT 'open',
    opened_at   REAL NOT NULL,
    updated_at  REAL NOT NULL,
    closed_at   REAL,
    closed_by   TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    first_event_at REAL,
    last_event_at  REAL
);

CREATE INDEX IF NOT EXISTS idx_incidents_state ON incidents(state, updated_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_incidents_active
    ON incidents(rule, entity_key) WHERE state IN ('open', 'seen');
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

# Columnas que la V3 añade a `audit` (docs/SPEC-V3.md §6). Aditivas: las filas de
# la V2 se quedan como están y reciben la cadena vacía; `actor` se mantiene.
# `server_id` (Panel 2.0, F1) es NULL en lo global y el id del servidor en lo que
# hace el central por un servidor concreto.
AUDIT_MIGRATIONS: dict[str, str] = {
    "steam64": "TEXT NOT NULL DEFAULT ''",
    "session_id": "TEXT NOT NULL DEFAULT ''",
    "ip": "TEXT NOT NULL DEFAULT ''",
    "server_id": "TEXT",
}


# Columnas que la V2t añade a `incidents` (horas del evento). NULL en las filas
# anteriores a la migración: la incidencia no sabe de qué evento venía.
INCIDENT_MIGRATIONS: dict[str, str] = {
    "first_event_at": "REAL",
    "last_event_at": "REAL",
    # Panel 2.0 (F1): servidor de una incidencia propia del central (NULL en el
    # panel 1.x y en las que no son de ningún servidor).
    "server_id": "TEXT",
}

# Columnas que la V2.1 añade a `admin_orders`: el canal en el que se encoló la
# orden (`storagelogger` o `simplegroup`). En las filas antiguas queda el valor
# por defecto, que es exactamente cómo se tratan: órdenes de SimpleGroup.
ADMIN_ORDER_MIGRATIONS: dict[str, str] = {
    "channel": "TEXT NOT NULL DEFAULT 'simplegroup'",
}


# -- pool de conexiones ------------------------------------------------------
#
# `connect()` devuelve una conexión de un pool por fichero de BD y su `close()`
# la devuelve al pool en vez de cerrarla. Medido en el runner de Windows de CI:
# cerrar una conexión SQLite mientras otra hace el checkpoint del WAL espera a
# que ese checkpoint acabe (segundos en un disco lento); la consulta en sí no
# espera. Con la conexión reutilizada, una lectura del panel no cierra nada
# mientras corre una purga. Los que llaman no cambian: piden y cierran igual.

#: Conexiones libres que se guardan por fichero (límite de memoria, no de
#: producción: el panel usa un solo fichero).
POOL_IDLE_MAX = 8

#: Ficheros con conexiones guardadas a la vez; al pasar de aquí se cierran las
#: libres del fichero menos usado recientemente (los tests crean miles de BDs).
POOL_FILES_MAX = 32

#: Conexiones libres por fichero (ruta resuelta), del menos al más usado.
_POOLS: "OrderedDict[str, list[sqlite3.Connection]]" = OrderedDict()

#: Serializa el acceso al pool: un préstamo nunca sale dos veces.
_POOL_LOCK = threading.Lock()

#: Ruta absoluta (sin tocar el disco) -> ruta resuelta. `Path.resolve()` abre
#: el fichero en Windows y, mientras otra conexión hace el checkpoint del WAL,
#: esa apertura espera al flush: más de 1 s en el disco del runner de CI. Se
#: resuelve una vez por ruta y después cada préstamo es solo memoria.
_DB_KEYS: dict[str, str] = {}


def _db_key(db_path: str | Path) -> str:
    """Clave del fichero `db_path` (su ruta resuelta) sin tocar el disco tras la primera vez.

    La caché va por la ruta absoluta (`os.path.abspath` no abre nada), así que
    una ruta relativa sigue valiendo si cambia el directorio de trabajo.
    """
    absolute = os.path.abspath(os.fspath(db_path))
    key = _DB_KEYS.get(absolute)
    if key is None:
        key = _DB_KEYS[absolute] = str(Path(absolute).resolve())
    return key

#: Atributos propios del préstamo; el resto se delega en la conexión de debajo.
_POOLED_SLOTS = frozenset({"_raw", "_key", "_pool", "_state", "_closed", "_cursors"})

#: Estado de la conexión que se repone al devolverla (si se puede reponer).
_POOLED_STATE = ("isolation_level", "row_factory", "text_factory")

#: Cursores apuntados por préstamo a partir de los cuales se limpian las
#: referencias muertas (el préstamo del panel entrega pocos).
_POOLED_CURSORS_PRUNE = 256


def _open_raw(db_path: str | Path) -> sqlite3.Connection:
    """Abre la conexión SQLite que el pool reutiliza.

    `check_same_thread=False`: el panel llama desde `asyncio.to_thread` y la
    misma conexión se presta a hilos distintos (una vez por vez).

    `temp_store=MEMORY`: lo que pasa de 2 MB se ordena en memoria y no en un
    fichero temporal, que hace esperar a la lectura cuando el disco está ocupado
    (más de 1 s en el CI). Le pasaba a la lista de eventos desde unas 85 000 filas.
    """
    conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def _close_all(conns: "list[sqlite3.Connection]") -> None:
    """Cierra conexiones ya retiradas del pool (siempre sin el lock global)."""
    for raw in conns:
        raw.close()


class _PooledConnection:
    """Conexión de `audit.connect`: `close()` la devuelve al pool.

    El préstamo es exclusivo y **posee todo lo que entrega**: tras `close()`
    este objeto y los cursores que salieron de él lanzan
    `sqlite3.ProgrammingError`, como con una conexión cerrada, aunque la
    conexión de debajo ya la esté usando otro. `with` confirma al salir bien y
    deshace con excepción, pero no devuelve la conexión al pool (como
    `sqlite3.Connection`); hay que llamar a `close()` cuando se termina.
    Una conexión `sqlite3` nativa no puede hacer `backup()` hacia un préstamo
    del pool (lo comprueba `sqlite3` en C): para copiar a una BD del pool, se
    llama a `backup` desde el lado del pool o se usa una conexión `sqlite3`
    propia.
    """

    __slots__ = tuple(_POOLED_SLOTS)

    def __init__(
        self,
        raw: sqlite3.Connection,
        key: str,
        pool: "list[sqlite3.Connection] | None",
    ) -> None:
        object.__setattr__(self, "_raw", raw)
        object.__setattr__(self, "_key", key)
        object.__setattr__(self, "_pool", pool)  # el pool del que salió (R1 P2-2)
        object.__setattr__(
            self, "_state", tuple((name, getattr(raw, name)) for name in _POOLED_STATE)
        )
        object.__setattr__(self, "_closed", False)
        object.__setattr__(self, "_cursors", [])

    # -- préstamo ---------------------------------------------------------
    def _live(self) -> sqlite3.Connection:
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        return self._raw

    def _track(self, cursor: sqlite3.Cursor) -> sqlite3.Cursor:
        """Apunta un cursor entregado para cerrarlo al devolver (R1 P1-1).

        Se guarda una referencia **débil**: si quien lo pidió lo suelta, el
        cursor se libera y su sentencia se reinicia como siempre (si se
        retuviera, un `commit()` posterior fallaría con «SQL statements in
        progress», algo que `sqlite3` no hace cuando el cursor ya no existe).
        """
        if len(self._cursors) >= _POOLED_CURSORS_PRUNE:
            live = [ref for ref in self._cursors if ref() is not None]
            live.append(weakref.ref(cursor))
            self._cursors = live
        else:
            self._cursors.append(weakref.ref(cursor))
        return cursor

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        raw = self._live()
        value = getattr(raw, name)
        if not isinstance(value, (types.BuiltinFunctionType, types.MethodType)):
            return value  # lectura suelta (`in_transaction`, `row_factory`, ...)
        # Un método nativo recogido ahora no debe operar en un préstamo posterior.
        def delegated(*args: Any, **kwargs: Any) -> Any:
            self._live()
            return value(*args, **kwargs)

        return delegated

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _POOLED_SLOTS:
            object.__setattr__(self, name, value)
        else:
            setattr(self._live(), name, value)  # p. ej. `c.row_factory = ...`

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        return self._track(self._live().execute(sql, parameters))

    def executemany(self, sql: str, parameters: Any, /) -> sqlite3.Cursor:
        return self._track(self._live().executemany(sql, parameters))

    def executescript(self, sql_script: str, /) -> sqlite3.Cursor:
        return self._track(self._live().executescript(sql_script))

    def cursor(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._track(self._live().cursor(*args, **kwargs))

    def commit(self) -> None:
        self._live().commit()

    def rollback(self) -> None:
        self._live().rollback()

    def backup(self, target: Any, *args: Any, **kwargs: Any) -> None:
        raw = self._live()
        dest = target._live() if isinstance(target, _PooledConnection) else target
        raw.backup(dest, *args, **kwargs)

    def close(self) -> None:
        if self._closed:
            return
        object.__setattr__(self, "_closed", True)
        cursors, self._cursors = self._cursors, []
        for ref in cursors:
            cursor = ref()
            if cursor is None:  # ya lo soltó quien lo pidió: su sentencia se reinició
                continue
            # Finaliza la sentencia pendiente; usar el cursor después da
            # `ProgrammingError`, igual que al cerrar la conexión entera.
            try:
                cursor.close()
            except sqlite3.Error:
                pass
        _release(self._pool, self._key, self._raw, self._state)

    def __enter__(self) -> "_PooledConnection":
        self._live()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


def connect(db_path: str | Path, *, pooled: bool = True) -> sqlite3.Connection:
    """Conexión de `db_path` tomada del pool; `close()` la devuelve al pool.

    Con `pooled=False` es una propia, y `close()` la cierra de verdad: para quien le
    cambia algo que no debe quedarse en las de todos.

    Cada préstamo sale limpio (el estado de apertura y sin transacción abierta)
    y es exclusivo de quien lo tiene. `:memory:` no pasa por el pool: cada
    llamada abre una BD en memoria nueva, como `sqlite3.connect`.
    """
    if not pooled or str(db_path) == ":memory:":
        return cast(sqlite3.Connection, _PooledConnection(_open_raw(db_path), "", None))
    key = _db_key(db_path)
    raw: sqlite3.Connection | None = None
    discarded: list[sqlite3.Connection] = []
    with _POOL_LOCK:
        pool = _POOLS.get(key)
        if pool is None:
            pool = _POOLS[key] = []
            discarded = _trim_pools_locked()
        else:
            if pool:
                raw = pool.pop()
            _POOLS.move_to_end(key)
    _close_all(discarded)  # nunca se cierra nada con el lock tomado (R1 P2-3)
    if raw is None:
        raw = _open_raw(db_path)
    elif raw.row_factory is not sqlite3.Row:
        raw.row_factory = sqlite3.Row
    return cast(sqlite3.Connection, _PooledConnection(raw, key, pool))


def _release(
    pool: "list[sqlite3.Connection] | None",
    key: str,
    raw: sqlite3.Connection,
    state: "tuple[tuple[str, Any], ...]",
) -> None:
    """Devuelve `raw` al pool del que salió: deshace lo pendiente y repone el estado.

    Si el pool desapareció (`close_pool`, expulsión por LRU) o el estado no se
    puede reponer, la conexión se cierra de verdad en vez de reciclarse.
    """
    try:
        if raw.in_transaction:
            raw.rollback()  # como cerrarla: lo no confirmado se deshace
        for name, value in state:  # R1 P1-2: el siguiente préstamo no lo hereda
            setattr(raw, name, value)
    except sqlite3.Error:
        raw.close()  # rota, cerrada por su dueño o estado no reponible
        return
    if pool is not None:
        with _POOL_LOCK:
            if _POOLS.get(key) is pool and len(pool) < POOL_IDLE_MAX:
                pool.append(raw)
                _POOLS.move_to_end(key)
                return
    raw.close()


def _trim_pools_locked() -> "list[sqlite3.Connection]":
    """Saca del pool las libres de los ficheros menos usados.

    Devuelve las conexiones para que el llamante las cierre ya sin el lock: un
    `close()` puede esperar a un checkpoint del WAL y no debe frenar los
    préstamos de otras BDs (R1 P2-3).
    """
    discarded: list[sqlite3.Connection] = []
    while len(_POOLS) > POOL_FILES_MAX:
        _unused, idle = _POOLS.popitem(last=False)
        discarded.extend(idle)
    return discarded


def close_pool(db_path: str | Path | None = None) -> None:
    """Cierra de verdad las conexiones libres del pool (apagado del panel y tests).

    Con `db_path`, solo las de ese fichero; sin él, las de todos. Las prestadas
    no se tocan aquí: su `close()` las cierra al devolverlas (ya no hay pool).
    """
    if db_path is None:
        with _POOL_LOCK:
            pools = list(_POOLS.values())
            _POOLS.clear()
    else:
        key = _db_key(db_path)
        with _POOL_LOCK:
            pools = [_POOLS.pop(key, [])]
    for idle in pools:
        for raw in idle:
            raw.close()


#: BDs (ruta resuelta) ya inicializadas en este proceso. La migración se hace
#: una sola vez, al inicializar (Sol R2: retirarla de las consultas ordinarias).
_INITIALIZED: set[str] = set()


def init_db(db_path: str | Path) -> None:
    """Crea el esquema y migra la BD. Idempotente y una sola vez por proceso.

    Es el **único** punto que migra (lo llaman el arranque del panel, el servicio
    de autenticación y los escritores que pueden llegar sin panel). Las lecturas
    ordinarias (`query`, `recent`, `get_order`, `get_inventory_op`, ...) no pasan
    por aquí: si lo hicieran, pedirían `BEGIN IMMEDIATE` en cada consulta y una
    lectura esperaría el `timeout` de SQLite a un escritor en curso (Sol R2, P2).

    La BD se abre en WAL: un lector no bloquea al escritor ni espera su commit.
    """
    key = _db_key(db_path)
    if key in _INITIALIZED:
        return
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")  # persistente en el fichero
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()
    _INITIALIZED.add(key)


def _read_conn(db_path: str | Path) -> sqlite3.Connection:
    """Conexión para una lectura ordinaria.

    La migración va **una sola vez**, al inicializar la BD (`Panel`, el servicio
    de autenticación, o el primer toque si el módulo se usa como biblioteca sin
    panel): después la lectura no mira el esquema ni pide `BEGIN IMMEDIATE`, así
    que no espera el `timeout` de SQLite detrás de un escritor en curso
    (Sol R2, P2).
    """
    if _db_key(db_path) not in _INITIALIZED:
        init_db(db_path)  # primera vez en este proceso; luego es solo memoria
    return connect(db_path)


def _migrate(conn: sqlite3.Connection) -> None:
    """Añade a una BD antigua las columnas nuevas (V2b, V2t y V3). Idempotente.

    La inspección de columnas, los `ALTER` y los índices van en **un mismo
    `BEGIN IMMEDIATE`** (BRIEF 15): dos procesos que abren la misma BD V2 se
    serializan y ninguno ve el esquema a medias. `_add_columns` tolera además
    «duplicate column» por si otro escritor se adelantó entre la inspección y
    el `ALTER`.
    """
    if conn.in_transaction:  # `executescript` ya confirmó; por si acaso
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        _add_columns(conn, "inventory_ops", INVENTORY_OP_MIGRATIONS)
        _add_columns(conn, "incidents", INCIDENT_MIGRATIONS)
        _add_columns(conn, "audit", AUDIT_MIGRATIONS)
        _add_columns(conn, "admin_orders", ADMIN_ORDER_MIGRATIONS)
        # Índices de la consulta de la V3 (`query`) y de la purga por retención.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_at ON audit(at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_steam64_at ON audit(steam64, at)")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Nombres de columna de `table` (vacío si la tabla no existe)."""
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _add_columns(conn: sqlite3.Connection, table: str, migrations: dict[str, str]) -> None:
    existing = _columns(conn, table)
    for name, ddl in migrations.items():
        if name in existing:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        except sqlite3.OperationalError as exc:
            # Otro inicializador pudo añadirla entre la inspección y el ALTER
            # (BRIEF 15): la columna ya está, la migración sigue.
            if "duplicate column" not in str(exc).lower():
                raise
        existing.add(name)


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
    conn = _read_conn(db_path)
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


# -- auditoría de la V3 (docs/SPEC-V3.md §6) --------------------------------
#
# Las filas nuevas llevan, además del texto libre de `actor` de la V2, el
# steam64, la sesión y la IP en columnas propias para poder filtrar. Los
# escritores de la V3 no hacen commit: escriben con la conexión del llamador
# (contrato de `sgpanel/auditmodel.py`).

AUDIT_QUERY_COLUMNS = "id, at, action, actor, steam64, session_id, ip, server_id, target, result, detail"
AUDIT_QUERY_LIMIT_MAX = 500


def writer(conn: sqlite3.Connection, entry: AuditEntry) -> None:
    """`AuditWriter` real: INSERT en `audit` con la conexión dada, **sin commit**.

    La columna `actor` guarda el texto legible (`actor.label`; si no hay, el
    steam64) y las columnas `steam64`/`session_id`/`ip` salen de `entry.actor`.
    La base tiene que estar migrada (`init_db`) antes de abrir la transacción.
    """
    actor = entry.actor
    conn.execute(
        "INSERT INTO audit (at, action, actor, steam64, session_id, ip, target, result, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            time.time() if entry.at is None else float(entry.at),
            entry.action,
            actor.label or actor.steam64,
            actor.steam64,
            actor.session_id,
            actor.ip,
            entry.target,
            entry.result,
            entry.detail,
        ),
    )


def log_v3(
    db_path: str | Path,
    action: str,
    *,
    steam64: str = "",
    session_id: str = "",
    ip: str = "",
    actor: str = "",
    target: str = "",
    result: str = "ok",
    detail: str = "",
    at: float | None = None,
    server_id: str | None = None,
) -> int:
    """Como `log`, pero con las columnas de la V3. Devuelve el `id` de la fila.

    `actor` es el texto libre de la V2; `steam64`/`session_id`/`ip` son las
    columnas nuevas. No sustituye a `log`: ese sigue igual para no romper a los
    llamadores de la V2. `server_id` (Panel 2.0) queda NULL en lo global.
    """
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "INSERT INTO audit (at, action, actor, steam64, session_id, ip, server_id, target, "
            "result, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                stamp,
                action,
                actor,
                steam64,
                session_id,
                ip,
                None if server_id is None else str(server_id),
                target,
                result,
                detail,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid or 0)
    finally:
        conn.close()


def _iso_utc(ts: float) -> str:
    """ISO 8601 en UTC con sufijo `Z`, como los `at` de la V3."""
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(value: Any, name: str) -> float | None:
    """Convierte un instante a epoch: epoch numérico o ISO 8601 (sin zona = UTC)."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name}: instante inválido: {value!r}")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        iso = text[:-1] + "+00:00" if text[-1:] in ("Z", "z") else text
        try:
            parsed = dt.datetime.fromisoformat(iso)
        except ValueError as exc:
            raise ValueError(f"{name}: fecha ISO 8601 inválida: {value!r}") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    raise ValueError(f"{name}: instante inválido: {value!r}")


def query(
    db_path: str | Path,
    *,
    steam64: str | None = None,
    action: str | None = None,
    since: str | float | None = None,
    until: str | float | None = None,
    before_id: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Filas de `audit` con filtros, de la más nueva a la más antigua (id DESC).

    `since` es inclusivo y `until` exclusivo (`at >= since`, `at < until`), igual
    que `events_of_type` (audit.py:813-818). Los dos aceptan epoch o ISO 8601 UTC
    (`2026-12-10T12:00:00Z`); las fechas sin zona se interpretan como UTC.
    `before_id` pagina hacia atrás (id < before_id) y `limit` se acota a 500.
    Cada fila lleva `at` (epoch) y `at_iso` (ISO 8601 UTC con `Z`).
    """
    limit = max(1, min(int(limit), AUDIT_QUERY_LIMIT_MAX))
    clauses: list[str] = []
    params: list[Any] = []
    if steam64:
        clauses.append("steam64 = ?")
        params.append(str(steam64))
    if action:
        clauses.append("action = ?")
        params.append(str(action))
    since_ts = _epoch(since, "since")
    if since_ts is not None:
        clauses.append("at >= ?")
        params.append(since_ts)
    until_ts = _epoch(until, "until")
    if until_ts is not None:
        clauses.append("at < ?")
        params.append(until_ts)
    if before_id is not None:
        clauses.append("id < ?")
        params.append(int(before_id))
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    params.append(limit)
    conn = _read_conn(db_path)
    try:
        rows = conn.execute(
            f"SELECT {AUDIT_QUERY_COLUMNS} FROM audit {where}ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
    finally:
        conn.close()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["at_iso"] = _iso_utc(item["at"])
        out.append(item)
    return out


def purge_older_than(db_path: str | Path, days: float, now: float) -> int:
    """Borra la auditoría con `at` anterior a `now - days` y devuelve cuántas filas.

    `days <= 0` desactiva la purga (devuelve 0): una retención mal configurada no
    debe vaciar la tabla. Pensada para la tarea diaria de `[audit] retention_days`.
    """
    if float(days) <= 0:
        return 0
    cutoff = float(now) - float(days) * 86400.0
    init_db(db_path)
    conn = connect(db_path)
    try:
        cursor = conn.execute("DELETE FROM audit WHERE at < ?", (cutoff,))
        conn.commit()
        return int(cursor.rowcount)
    finally:
        conn.close()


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
    conn = _read_conn(db_path)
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
    conn = _read_conn(db_path)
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
    conn = _read_conn(db_path)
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
    conn = _read_conn(db_path)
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
    conn = _read_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT id FROM admin_orders WHERE status = 'queued' ORDER BY created, id"
        ).fetchall()
    finally:
        conn.close()
    return [row["id"] for row in rows]


def player_queued_orders(db_path: str | Path, steam64: str) -> list[dict[str, Any]]:
    """Órdenes en cola de un jugador, con el objeto afectado si lo hay."""
    conn = _read_conn(db_path)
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
    *,
    channel: str = "simplegroup",
) -> None:
    """Registra una orden recién encolada en estado `pending`.

    `channel` es el canal en el que se encoló (`storagelogger` o `simplegroup`);
    las de grupo van siempre a SimpleGroup, que es el valor por defecto.
    """
    stamp = time.time() if created is None else float(created)
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO admin_orders "
            "(id, action, group_id, player_uid, actor, created, status, result, detail, updated, channel) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', '', '', ?, ?)",
            (order_id, action, group_id, player_uid, actor, stamp, stamp, str(channel or "simplegroup")),
        )
        conn.commit()
    finally:
        conn.close()


def get_order(db_path: str | Path, order_id: str) -> dict[str, Any] | None:
    conn = _read_conn(db_path)
    try:
        row = conn.execute(
            "SELECT id, action, group_id, player_uid, actor, created, status, result, detail, updated, channel "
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


#: Marcador de «no tocar» para `commit_order_result(photo_after=...)`.
UNSET = object()


def commit_order_result(
    db_path: str | Path,
    order_id: str,
    *,
    status: str,
    result: str = "",
    detail: str = "",
    updated: float | None = None,
    expected: tuple[str, ...] = ("pending", "unknown"),
    entry: AuditEntry | None = None,
    photo: dict[str, Any] | None = None,
    photo_after: Any = UNSET,
    op: dict[str, Any] | None = None,
) -> bool:
    """Finalizador único de una orden: una transacción y **después** el fichero.

    Confirma en un solo `BEGIN IMMEDIATE` el estado de `admin_orders`, la foto
    nueva de `inventory_photos`, la foto «de después» de una edición y el cierre
    de `inventory_ops`, y la entrada de auditoría (`entry`, escrita con
    `writer`). El llamador consume `outbox/<id>.json` **solo** si esto devuelve
    True: si la transacción falla, el resultado sigue en el fichero y se
    reintenta (SPEC-V3 §6, BRIEF 9).

    - `photo`: `{"steam64", "source", "data"}` o None (no hay foto nueva).
    - `photo_after`: dato de la foto «después»; `UNSET` = no tocar esa columna.
    - `op`: `{"result", "object_count", "detail"}` o None. Un resultado
      provisional (`unknown`, `cancelled` por plazo, `pending`) se sustituye por
      el real; si la fila de `inventory_ops` no existe, se recupera aquí.

    El `outbox` solo debe consumirse si **todas** las piezas escribieron al menos
    una fila: si alguna no casa con nada (por ejemplo, una fila de
    `inventory_ops` ya cerrada en firme), se deshace la transacción y se devuelve
    False, de modo que el resultado sigue en el fichero (Sol R2).

    Devuelve False —sin escribir nada— si otro hilo/proceso ya cerró la orden.
    """
    stamp = time.time() if updated is None else float(updated)
    init_db(db_path)
    markers = ", ".join("?" for _ in expected) or "''"
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                f"UPDATE admin_orders SET status = ?, result = ?, detail = ?, updated = ? "
                f"WHERE id = ? AND status IN ({markers})",
                (status, result, detail, stamp, order_id, *expected),
            )
            if cursor.rowcount != 1:  # otro hilo/proceso cerró antes: no duplicar
                conn.rollback()
                return False
            # Filas escritas por cada pieza del finalizador. El `outbox` solo se
            # consume si todas escribieron al menos una: una confirmación a
            # medias no deja el resultado fuera de la BD (Sol R2).
            written: dict[str, int] = {"estado": cursor.rowcount}
            if op is not None:
                # Primero `inventory_ops`: si el panel cayó entre el alta de la
                # orden y la de su fila de inventario, se recupera aquí y
                # `photo_after` ya tiene dónde ir.
                written["inventory_ops"] = _finish_op(conn, order_id, stamp, op)
            if photo is not None:
                photo_cursor = conn.execute(
                    "INSERT INTO inventory_photos (steam64, at, source, data) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(steam64) DO UPDATE SET at = excluded.at, source = excluded.source, "
                    "data = excluded.data",
                    (
                        str(photo.get("steam64") or ""),
                        stamp,
                        str(photo.get("source") or ""),
                        pack_photo(photo.get("data")),
                    ),
                )
                written["foto"] = photo_cursor.rowcount
            if photo_after is not UNSET:
                after_cursor = conn.execute(
                    "UPDATE inventory_ops SET photo_after = ? WHERE order_id = ?",
                    (None if photo_after is None else pack_photo(photo_after), order_id),
                )
                written["foto_despues"] = after_cursor.rowcount
            if entry is not None:
                before = conn.total_changes
                writer(conn, entry)
                written["auditoria"] = conn.total_changes - before
            missing = sorted(name for name, rows in written.items() if rows < 1)
            if missing:  # pieza sin confirmar: ni se consume ni se da por hecha
                conn.rollback()
                return False
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()
    return True


#: Resultados de `inventory_ops` que aún no son la palabra final de la orden:
#: el cierre por plazo (`unknown`, `cancelled`), la espera al jugador (`pending`,
#: `queued` con `finished` NULL) se sustituyen por el resultado real que llega
#: después (Sol R2).
PROVISIONAL_OP_RESULTS = ("pending", "unknown", "cancelled")


def _finish_op(
    conn: sqlite3.Connection, order_id: str, stamp: float, op: dict[str, Any]
) -> int:
    """Cierra la fila de `inventory_ops` de la orden. Devuelve las filas escritas.

    Sustituye el resultado provisional que dejó un cierre anterior (`unknown`,
    `cancelled` por plazo, `pending`) —hasta ahora solo se reabría la fila
    `cancelled`, y una orden `unknown` que luego era `ok` se quedaba en
    `unknown`—. Si la fila no existe (el panel cayó entre el alta de
    `admin_orders` y la de `inventory_ops`), se crea aquí, dentro de la misma
    transacción, con los datos que sí quedaron guardados en la orden; así los
    `UPDATE` de la foto «de después» tienen fila y el `outbox` no se consume sin
    dejar el registro de inventario (Sol R2).

    Devuelve 0 solo si la fila existe ya cerrada en firme por otro finalizador:
    entonces no se pisa y el llamador no da la transacción por completa.
    """
    cursor = conn.execute(
        "UPDATE inventory_ops SET result = ?, object_count = ?, detail = ?, finished = ? "
        "WHERE order_id = ? AND (finished IS NULL OR result IN (?, ?, ?))",
        (
            str(op.get("result") or ""),
            op.get("object_count"),
            str(op.get("detail") or ""),
            stamp,
            order_id,
            *PROVISIONAL_OP_RESULTS,
        ),
    )
    if cursor.rowcount == 1:
        return 1
    if conn.execute("SELECT 1 FROM inventory_ops WHERE order_id = ?", (order_id,)).fetchone():
        return 0  # cerrada en firme: no se sustituye
    recovered = conn.execute(
        "INSERT INTO inventory_ops "
        "(order_id, at, actor, steam64, action, result, object_count, detail, finished) "
        "SELECT id, created, actor, player_uid, action, ?, ?, ?, ? FROM admin_orders WHERE id = ?",
        (
            str(op.get("result") or ""),
            op.get("object_count"),
            str(op.get("detail") or ""),
            stamp,
            order_id,
        ),
    )
    return recovered.rowcount


# -- eventos del mod (V2c, SPEC-V2 §3) --------------------------------------


def add_event(
    db_path: str | Path,
    *,
    file: str,
    pos: int,
    at: float,
    t: str,
    kind: str,
    uid: str = "",
    grp: str = "",
    payload: str = "{}",
) -> bool:
    """Inserta una línea del `.jsonl`. False si ya estaba (mismo fichero+offset)."""
    init_db(db_path)
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO events (file, pos, at, t, type, uid, grp, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (file, int(pos), float(at), t, kind, uid, grp, payload),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def delete_events_for_file(db_path: str | Path, file: str) -> int:
    """Borra las filas de un fichero que se truncó o se reescribió."""
    init_db(db_path)
    conn = connect(db_path)
    try:
        cursor = conn.execute("DELETE FROM events WHERE file = ?", (file,))
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


def event_stats(db_path: str | Path) -> dict[str, Any]:
    """{"count": filas, "last_at": epoch del último evento o None}."""
    conn = _read_conn(db_path)
    try:
        row = conn.execute("SELECT COUNT(*) AS total, MAX(at) AS last_at FROM events").fetchone()
    finally:
        conn.close()
    return {"count": int(row["total"] or 0), "last_at": row["last_at"]}


def events_of_type(
    db_path: str | Path,
    kind: str,
    *,
    after_id: int = 0,
    since: float | None = None,
    until: float | None = None,
    limit: int = 1000,
) -> list[dict[str, Any]]:
    """Eventos de un tipo, en orden cronológico (id creciente)."""
    limit = max(1, min(int(limit), 10000))
    clauses = ["type = ?", "id > ?"]
    params: list[Any] = [kind, int(after_id)]
    if since is not None:
        clauses.append("at >= ?")
        params.append(float(since))
    if until is not None:
        clauses.append("at < ?")
        params.append(float(until))
    params.append(limit)
    conn = _read_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT id, file, pos, at, t, type, uid, grp, payload FROM events "
            f"WHERE {' AND '.join(clauses)} ORDER BY id LIMIT ?",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def latest_event(db_path: str | Path, kind: str) -> dict[str, Any] | None:
    """El último evento de un tipo por su hora, o `None`."""
    conn = _read_conn(db_path)
    try:
        row = conn.execute(
            "SELECT id, file, pos, at, t, type, uid, grp, payload FROM events "
            "WHERE type = ? ORDER BY at DESC, id DESC LIMIT 1",
            (kind,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row is not None else None


def events_after(
    db_path: str | Path, kinds: tuple[str, ...], file: str, pos: int, *, limit: int
) -> tuple[list[dict[str, Any]], tuple[str, int] | None]:
    """Eventos de esos tipos escritos después de `(file, pos)`, en el orden del mod.

    El segundo valor es la posición hasta la que se ha mirado, también cuando lo
    nuevo era de otros tipos; None si no hay nada posterior.
    """
    marks = ", ".join("?" for _ in kinds)
    conn = _read_conn(db_path)
    try:
        if conn.execute(
            "SELECT 1 FROM events WHERE file = ? AND pos = ?", (file, int(pos))
        ).fetchone() is None:
            pos = -1  # ese fichero ya no es el que se leyó: todo lo suyo es nuevo
        last = conn.execute(
            "SELECT file, pos FROM events WHERE (file, pos) > (?, ?) "
            "ORDER BY file DESC, pos DESC LIMIT 1",
            (file, int(pos)),
        ).fetchone()
        if last is None:
            return [], None
        rows = conn.execute(
            "SELECT file, pos, payload FROM events "
            f"WHERE (file, pos) > (?, ?) AND (file, pos) <= (?, ?) AND type IN ({marks}) "
            "ORDER BY file, pos LIMIT ?",
            (file, int(pos), last["file"], last["pos"], *kinds, int(limit)),
        ).fetchall()
    finally:
        conn.close()
    end = rows[-1] if len(rows) == limit else last
    return [dict(row) for row in rows], (str(end["file"]), int(end["pos"]))


# -- bandeja de incidencias (V2c, SPEC-V2 §4) --------------------------------

INCIDENT_COLUMNS = (
    "id, rule, severity, entity_kind, entity_key, title, evidence, state, "
    "opened_at, updated_at, closed_at, closed_by, note, first_event_at, last_event_at, server_id"
)


def _loads_evidence(raw: Any) -> dict[str, Any]:
    try:
        doc = json.loads(raw or "{}")
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def _dumps_evidence(evidence: dict[str, Any] | None) -> str:
    return json.dumps(evidence or {}, ensure_ascii=False, separators=(",", ":"))


def _incident_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["evidence"] = _loads_evidence(item.get("evidence"))
    return item


def find_incident(
    db_path: str | Path, rule: str, entity_key: str
) -> dict[str, Any] | None:
    """La incidencia más reciente de (regla, entidad), en cualquier estado."""
    conn = _read_conn(db_path)
    try:
        row = conn.execute(
            f"SELECT {INCIDENT_COLUMNS} FROM incidents "
            "WHERE rule = ? AND entity_key = ? ORDER BY id DESC LIMIT 1",
            (rule, entity_key),
        ).fetchone()
    finally:
        conn.close()
    return _incident_row(row) if row else None


def find_active_incident(db_path: str | Path, rule: str, entity_key: str) -> dict[str, Any] | None:
    """Incidencia abierta o vista de (regla, entidad); None si no hay."""
    conn = _read_conn(db_path)
    try:
        row = conn.execute(
            f"SELECT {INCIDENT_COLUMNS} FROM incidents "
            "WHERE rule = ? AND entity_key = ? AND state IN ('open', 'seen')",
            (rule, entity_key),
        ).fetchone()
    finally:
        conn.close()
    return _incident_row(row) if row else None


def active_incidents(db_path: str | Path, rule: str | None = None) -> list[dict[str, Any]]:
    """Todas las incidencias abiertas o vistas (opcionalmente de una regla)."""
    conn = _read_conn(db_path)
    try:
        if rule is None:
            rows = conn.execute(
                f"SELECT {INCIDENT_COLUMNS} FROM incidents "
                "WHERE state IN ('open', 'seen') ORDER BY id"
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT {INCIDENT_COLUMNS} FROM incidents "
                "WHERE state IN ('open', 'seen') AND rule = ? ORDER BY id",
                (rule,),
            ).fetchall()
    finally:
        conn.close()
    return [_incident_row(row) for row in rows]


def create_incident(
    db_path: str | Path,
    *,
    rule: str,
    severity: str,
    entity_kind: str,
    entity_key: str,
    title: str,
    evidence: dict[str, Any] | None = None,
    at: float | None = None,
    first_event_at: float | None = None,
    last_event_at: float | None = None,
) -> int:
    """Abre una incidencia. Si ya hay una abierta/vista de la misma entidad, la devuelve.

    `first_event_at`/`last_event_at`: hora del evento que la alimenta (reglas de
    evento) o de la detección (reglas de estado); independiente de `at`.
    """
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        existing = conn.execute(
            "SELECT id FROM incidents WHERE rule = ? AND entity_key = ? "
            "AND state IN ('open', 'seen')",
            (rule, entity_key),
        ).fetchone()
        if existing is not None:
            return int(existing["id"])
        try:
            cursor = conn.execute(
                "INSERT INTO incidents "
                "(rule, severity, entity_kind, entity_key, title, evidence, state, opened_at, updated_at, "
                "first_event_at, last_event_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)",
                (
                    rule,
                    severity,
                    entity_kind,
                    entity_key,
                    title,
                    _dumps_evidence(evidence),
                    stamp,
                    stamp,
                    None if first_event_at is None else float(first_event_at),
                    None if last_event_at is None else float(last_event_at),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)
        except sqlite3.IntegrityError:
            # Otra sesión abrió la misma (regla, entidad) entre el SELECT y el INSERT.
            row = conn.execute(
                "SELECT id FROM incidents WHERE rule = ? AND entity_key = ? "
                "AND state IN ('open', 'seen')",
                (rule, entity_key),
            ).fetchone()
            return int(row["id"]) if row else 0
    finally:
        conn.close()


def touch_incident(
    db_path: str | Path,
    incident_id: int,
    *,
    title: str | None = None,
    evidence: dict[str, Any] | None = None,
    at: float | None = None,
    first_event_at: float | None = None,
    last_event_at: float | None = None,
) -> None:
    """Actualiza título y/o evidencia de una incidencia que sigue abierta o vista.

    `first_event_at`/`last_event_at` no se pisan: se quedan con el mínimo y el
    máximo respectivamente (los eventos pueden llegar tarde y fuera de orden).
    """
    stamp = time.time() if at is None else float(at)
    sets = ["updated_at = ?"]
    params: list[Any] = [stamp]
    if title is not None:
        sets.append("title = ?")
        params.append(title)
    if evidence is not None:
        sets.append("evidence = ?")
        params.append(_dumps_evidence(evidence))
    if first_event_at is not None:
        sets.append("first_event_at = MIN(COALESCE(first_event_at, ?), ?)")
        params += [float(first_event_at), float(first_event_at)]
    if last_event_at is not None:
        sets.append("last_event_at = MAX(COALESCE(last_event_at, ?), ?)")
        params += [float(last_event_at), float(last_event_at)]
    params.append(int(incident_id))
    init_db(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            f"UPDATE incidents SET {', '.join(sets)} "
            "WHERE id = ? AND state IN ('open', 'seen')",
            params,
        )
        conn.commit()
    finally:
        conn.close()


def get_incident(db_path: str | Path, incident_id: int) -> dict[str, Any] | None:
    conn = _read_conn(db_path)
    try:
        row = conn.execute(
            f"SELECT {INCIDENT_COLUMNS} FROM incidents WHERE id = ?", (int(incident_id),)
        ).fetchone()
    finally:
        conn.close()
    return _incident_row(row) if row else None


def mark_incident_seen(db_path: str | Path, incident_id: int, at: float | None = None) -> bool:
    """open -> seen. False si no existe o ya no está abierta."""
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "UPDATE incidents SET state = 'seen', updated_at = ? WHERE id = ? AND state = 'open'",
            (stamp, int(incident_id)),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def close_incident(
    db_path: str | Path,
    incident_id: int,
    *,
    by: str,
    note: str = "",
    at: float | None = None,
) -> bool:
    """open|seen -> closed. False si no existe o ya estaba cerrada."""
    stamp = time.time() if at is None else float(at)
    init_db(db_path)
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "UPDATE incidents SET state = 'closed', closed_at = ?, closed_by = ?, note = ?, "
            "updated_at = ? WHERE id = ? AND state IN ('open', 'seen')",
            (stamp, by, note, stamp, int(incident_id)),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def list_incidents(
    db_path: str | Path,
    *,
    state: str | None = None,
    severity: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Incidencias, de la más reciente a la más antigua (por actualización).

    `state`: `open` = abiertas o vistas (la bandeja), `seen` = solo vistas,
    `closed` = cerradas, `all`/None = todas.
    """
    limit = max(1, min(int(limit), 1000))
    clauses: list[str] = []
    params: list[Any] = []
    if state in (None, "", "all"):
        pass
    elif state == "open":
        clauses.append("state IN ('open', 'seen')")
    elif state in ("seen", "closed"):
        clauses.append("state = ?")
        params.append(state)
    else:
        raise ValueError(f"estado de incidencia inválido: {state!r}")
    if severity:
        clauses.append("severity = ?")
        params.append(severity)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    params.append(limit)
    conn = _read_conn(db_path)
    try:
        rows = conn.execute(
            f"SELECT {INCIDENT_COLUMNS} FROM incidents {where}"
            "ORDER BY updated_at DESC, id DESC LIMIT ?",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [_incident_row(row) for row in rows]


def incident_counts(db_path: str | Path) -> dict[str, int]:
    """Contadores para la cabecera: abiertas (open+seen) por severidad."""
    conn = _read_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT severity, COUNT(*) AS total FROM incidents "
            "WHERE state IN ('open', 'seen') GROUP BY severity"
        ).fetchall()
    finally:
        conn.close()
    counts = {row["severity"]: int(row["total"]) for row in rows}
    return {
        "open_critical": counts.get("critical", 0),
        "open_warning": counts.get("warning", 0),
        "open_info": counts.get("info", 0),
    }
