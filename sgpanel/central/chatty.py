"""Chatty: chat y presencia de Twitch dentro del central (PLAN-FINAL §4).

Todo lo de un canal de Twitch se captura **una vez** aquí y se guarda en la
base del central (`cfg.db_path`), junto a lo que ya se cruza con los jugadores
(Steam, DayZ y CFTools):

- `chatty_channels`: canales seguidos, con el Steam64 del streamer (opcional) y
  la cuenta de Twitch asociada (PLAN-FINAL §4.A);
- `chatty_events`: mensajes, entradas y salidas, subs, raids, bans, directo y
  degradaciones, deduplicados por `(channel_id, dedup)`;
- `chatty_presence`: intervalos de presencia («presente en el chat», aproximado);
- `player_name_history`: nicks pasados de los jugadores, por origen
  (`steam`, `dayz`, `cftools`); empieza a llenarse el día del despliegue;
- `chatty_matches`: coincidencias aproximadas (PLAN-FINAL §4.B);
- `chatty_accounts`: cuentas de Twitch con los tokens **cifrados** (§4.A).

Este módulo no habla con Twitch ni con HTTP: eso vive en `chatty_twitch.py`
(cuentas y Helix) y `chatty_capture.py` (IRC y servicio). Las rutas están en
`chatty_routes.py` y la alerta en `chatty_match.py`.

**Lo que esta tabla NO dice:** quién ve el directo. Solo cuentas de Twitch con
el chat conectado; los anónimos y quien tenga el chat cerrado no aparecen. Toda
respuesta de presencia lo marca con `approximate: true`.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from .. import audit
from .config import ChattyConfig
from .letters import plain

#: Tipos de evento (`chatty_events.kind`).
KINDS: tuple[str, ...] = (
    "message",
    "join",
    "part",
    "sub",
    "resub",
    "subgift",
    "raid",
    "ban",
    "timeout",
    "stream_online",
    "stream_offline",
    "viewers",
    "capture_up",
    "capture_down",
    "capture_degraded",
)

#: Tope de una página de eventos (contrato, como `server-events`).
MAX_EVENT_PAGE = 1000

#: Longitud máxima de `q`.
MAX_EVENT_QUERY = 100

#: Valores de canal por búsqueda, antes de eliminar duplicados.
MAX_FILTER_CHANNELS = 50

#: Tope de texto guardado de un mensaje.
MAX_TEXT_CHARS = 500

#: Campos en los que busca `q` (columnas, nunca `extra`).
SEARCH_COLUMNS: tuple[str, ...] = ("user_login", "user_name", "text")

#: Retención de `player_name_history`: es dato del jugador del propio servidor,
#: no de Twitch, así que se guarda mucho más (PLAN-BASE §4).
NAME_HISTORY_RETENTION_DAYS = 365.0

#: Borrado por lotes de la purga (no bloquear la BD).
PURGE_BATCH = 10_000

#: Conexiones libres que el almacén guarda para reutilizar.
POOL_IDLE_MAX = 8


class _PooledConnection:
    """Conexión de `ChattyStore`: `close()` la devuelve al almacén en vez de cerrarla.

    Medido en el runner de Windows de CI: cerrar una conexión SQLite mientras
    otra hace el checkpoint del WAL (que copia a la base y hace fsync) espera a
    que ese checkpoint acabe, y en un disco lento son segundos. La consulta en
    sí no espera. Con conexiones reutilizadas, una lectura de la vista no cierra
    nada mientras corre la purga.

    `close()` deshace lo que quede sin `commit`, igual que haría cerrarla.
    """

    __slots__ = ("_raw", "_store", "_closed")

    def __init__(self, raw: sqlite3.Connection, store: "ChattyStore") -> None:
        self._raw = raw
        self._store = store
        self._closed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._store._release(self._raw)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chatty_channels (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    platform         TEXT NOT NULL DEFAULT 'twitch',
    login            TEXT NOT NULL,
    display_name     TEXT NOT NULL DEFAULT '',
    broadcaster_id   TEXT NOT NULL DEFAULT '',
    streamer_steam64 TEXT NOT NULL DEFAULT '',
    enabled          INTEGER NOT NULL DEFAULT 1,
    added_by         TEXT NOT NULL DEFAULT '',
    added_at         REAL NOT NULL,
    removed_at       REAL,
    account_id       INTEGER,
    account_role     TEXT NOT NULL DEFAULT '',
    account_checked_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chatty_channels_login
    ON chatty_channels(platform, login);

CREATE TABLE IF NOT EXISTS chatty_accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,
    login         TEXT NOT NULL,
    display_name  TEXT NOT NULL DEFAULT '',
    scopes        TEXT NOT NULL DEFAULT '',
    access_enc    BLOB NOT NULL,
    refresh_enc   BLOB NOT NULL,
    expires_at    REAL NOT NULL,
    validated_at  REAL,
    status        TEXT NOT NULL DEFAULT 'ok',
    error         TEXT NOT NULL DEFAULT '',
    added_by      TEXT NOT NULL DEFAULT '',
    added_at      REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chatty_accounts_user ON chatty_accounts(user_id);

CREATE TABLE IF NOT EXISTS chatty_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id  INTEGER NOT NULL,
    at          REAL NOT NULL,
    kind        TEXT NOT NULL,
    user_login  TEXT NOT NULL DEFAULT '',
    user_id     TEXT NOT NULL DEFAULT '',
    user_name   TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    extra       TEXT NOT NULL DEFAULT '{}',
    source      TEXT NOT NULL DEFAULT '',
    dedup       TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chatty_events_dedup ON chatty_events(channel_id, dedup);
CREATE INDEX IF NOT EXISTS idx_chatty_events_chan_at ON chatty_events(channel_id, at, id);
CREATE INDEX IF NOT EXISTS idx_chatty_events_at ON chatty_events(at, id);
CREATE INDEX IF NOT EXISTS idx_chatty_events_user ON chatty_events(user_login, at);

CREATE TABLE IF NOT EXISTS chatty_presence (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id    INTEGER NOT NULL,
    user_login    TEXT NOT NULL,
    user_id       TEXT NOT NULL DEFAULT '',
    user_name     TEXT NOT NULL DEFAULT '',
    name_norm     TEXT NOT NULL DEFAULT '',
    first_seen    REAL NOT NULL,
    last_seen     REAL NOT NULL,
    left_at       REAL,
    sources       TEXT NOT NULL DEFAULT '',
    live_at_start INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chatty_presence_open
    ON chatty_presence(channel_id, user_login) WHERE left_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_chatty_presence_norm ON chatty_presence(name_norm, first_seen);
CREATE INDEX IF NOT EXISTS idx_chatty_presence_window
    ON chatty_presence(channel_id, first_seen);

CREATE TABLE IF NOT EXISTS player_name_history (
    steam64    TEXT NOT NULL,
    source     TEXT NOT NULL,
    name       TEXT NOT NULL,
    name_norm  TEXT NOT NULL,
    first_seen REAL NOT NULL,
    last_seen  REAL NOT NULL,
    PRIMARY KEY (steam64, source, name)
);
CREATE INDEX IF NOT EXISTS idx_player_name_history_norm ON player_name_history(name_norm);

CREATE TABLE IF NOT EXISTS chatty_matches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id   INTEGER NOT NULL,
    steam64      TEXT NOT NULL,
    server_id    TEXT NOT NULL DEFAULT '',
    viewer_login TEXT NOT NULL,
    player_name  TEXT NOT NULL,
    name_source  TEXT NOT NULL,
    match_rule   TEXT NOT NULL DEFAULT 'approx',
    kind         TEXT NOT NULL DEFAULT 'sniping',
    score        REAL NOT NULL DEFAULT 0,
    first_at     REAL NOT NULL,
    last_at      REAL NOT NULL,
    incident_id  INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chatty_matches_key
    ON chatty_matches(channel_id, steam64, viewer_login, name_source, player_name);
CREATE INDEX IF NOT EXISTS idx_chatty_matches_at ON chatty_matches(last_at);
"""

#: Columnas añadidas a `chatty_channels` después de la primera versión.
CHANNEL_MIGRATIONS: dict[str, str] = {
    "account_id": "INTEGER",
    "account_role": "TEXT NOT NULL DEFAULT ''",
    "account_checked_at": "REAL",
}

#: Columnas añadidas a `chatty_matches` (PLAN-FINAL §4.B añade `score`;
#: el historial de posibles stream sniping añade `kind`).
MATCH_MIGRATIONS: dict[str, str] = {
    "score": "REAL NOT NULL DEFAULT 0",
    "kind": "TEXT NOT NULL DEFAULT 'sniping'",
}

#: Valores de `chatty_matches.kind`.
MATCH_KINDS = ("sniping", "possible")


#: Centinela para «no tocar este campo» en `ChattyStore.update_channel`.
_UNSET: Any = object()


class ChattyError(ValueError):
    """Error controlado de Chatty; las rutas lo traducen a HTTP."""

    status_code = 400

    def __init__(self, detail: str, status_code: int | None = None) -> None:
        super().__init__(detail)
        if status_code is not None:
            self.status_code = status_code

    @property
    def detail(self) -> str:
        return str(self)


class ChannelExists(ChattyError):
    """Ese canal ya se sigue."""

    status_code = 409


# -- normalización y puntuación (PLAN-FINAL §4.B) ---------------------------

_KEEP = re.compile(r"[^a-z0-9]")
_TRAILING_DIGITS = re.compile(r"\d+$")
_LEET = str.maketrans(
    {
        "0": "o",
        "1": "i",
        "3": "e",
        "4": "a",
        "5": "s",
        "7": "t",
        "8": "b",
        "@": "a",
        "$": "s",
        "|": "l",
    }
)


def normalize_exact(name: str) -> str:
    """NFKD + casefold + solo `[a-z0-9]` (la exacta normalizada del base).

    NFKD separa la tilde, la diéresis o la virgulilla de su letra y se quita solo
    la marca: en Twitch no las hay, y «Ángel» es «angel».
    """
    text = str(name or "")
    base = text.casefold() if text.isascii() else unicodedata.normalize("NFKD", text).casefold()
    return _KEEP.sub("", base)


def normalize_loose(name: str) -> str:
    """Como `normalize_exact`, más leet y sin los dígitos finales (`Sn1per_Joe99`)."""
    text = str(name or "")
    # Camino rápido para lo que ya es ASCII (los logins de Twitch lo son):
    # `unicodedata.normalize` sobre 20 000 nicks por ciclo no sale gratis.
    base = text.casefold() if text.isascii() else unicodedata.normalize("NFKD", text).casefold()
    return _TRAILING_DIGITS.sub("", _KEEP.sub("", base.translate(_LEET)))


def name_score(a: str, b: str) -> float:
    """Parecido de dos nombres **ya normalizados** con `normalize_loose` (§4.B).

    1.0 si son iguales; si no, `SequenceMatcher.ratio` (0..1). Cualquier lado
    vacío puntúa 0.0.
    """
    from difflib import SequenceMatcher

    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


# -- utilidades -------------------------------------------------------------


def iso(ts: float | None) -> str | None:
    """ISO 8601 UTC con `Z` (el formato del contrato)."""
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day_suffix(ts: float) -> str:
    """`AAAAMMDD` en UTC (la clave diaria de la incidencia de sniping)."""
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y%m%d")


def parse_stamp(value: Any) -> float:
    """Instante a epoch: número, texto numérico o ISO 8601 (sin zona = UTC).

    `ValueError` si no es ninguno; las rutas y las herramientas de NexoBot lo
    traducen a 400 / error del modelo.
    """
    if isinstance(value, bool) or value is None:
        raise ValueError("instante inválido")
    if isinstance(value, (int, float)):
        number = float(value)
        if not (number == number) or number in (float("inf"), float("-inf")):
            raise ValueError("instante fuera de rango")
        return number
    text = str(value).strip()
    if not text:
        raise ValueError("instante vacío")
    try:
        return float(text)
    except ValueError:
        pass
    cleaned = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = dt.datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"instante ilegible: {text!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def _loads(raw: Any, default: Any) -> Any:
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _dumps(doc: Any) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"))


def init_db(db_path: str | Path) -> None:
    """Crea las tablas de Chatty y migra una BD anterior. Idempotente."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(_SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _add_columns(conn: sqlite3.Connection, table: str, migrations: dict[str, str]) -> None:
    existing = _columns(conn, table)
    for name, ddl in migrations.items():
        if name in existing:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise
        existing.add(name)


def _migrate(conn: sqlite3.Connection) -> None:
    """Añade columnas nuevas a una BD anterior (patrón `sgpanel/users.py`)."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        _add_columns(conn, "chatty_channels", CHANNEL_MIGRATIONS)
        _add_columns(conn, "chatty_matches", MATCH_MIGRATIONS)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


class ChattyStore:
    """Canales, eventos, presencia, histórico de nicks y coincidencias."""

    def __init__(
        self,
        db_path: str | Path,
        config: ChattyConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.config = config or ChattyConfig()
        self._clock = clock if clock is not None else time.time
        self._lock = threading.RLock()
        self._last_purge_day = ""
        self._idle: list[sqlite3.Connection] = []
        self._idle_lock = threading.Lock()
        init_db(self.db_path)

    def _now(self, now: float | None) -> float:
        return float(self._clock() if now is None else now)

    def _conn(self) -> sqlite3.Connection:
        """Una conexión del almacén (reutilizada); `close()` la devuelve."""
        with self._idle_lock:
            raw = self._idle.pop() if self._idle else None
        if raw is None:
            raw = audit._open_raw(self.db_path)  # noqa: SLF001
        return _PooledConnection(raw, self)  # type: ignore[return-value]

    def _release(self, raw: sqlite3.Connection) -> None:
        try:
            if raw.in_transaction:
                raw.rollback()
        except sqlite3.Error:
            raw.close()
            return
        with self._idle_lock:
            if len(self._idle) < POOL_IDLE_MAX:
                self._idle.append(raw)
                return
        raw.close()

    def close(self) -> None:
        """Cierra las conexiones guardadas (apagado del panel y tests)."""
        with self._idle_lock:
            idle, self._idle = self._idle, []
        for raw in idle:
            raw.close()

    # -- canales ----------------------------------------------------------
    def channels(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        """Canales en orden de alta, con la cuenta asociada ya resuelta. Quién hay y el último mensaje los da `channel()`.

        Se pide cada segundo: buscar aquí el último mensaje de cada canal recorre todos los guardados.
        """
        conn = self._conn()
        try:
            clause = "WHERE enabled = 1" if enabled_only else ""
            rows = conn.execute(
                "SELECT * FROM chatty_channels " + clause + " ORDER BY id"
            ).fetchall()
            accounts = {
                int(row["id"]): str(row["login"])
                for row in conn.execute("SELECT id, login FROM chatty_accounts").fetchall()
            }
        finally:
            conn.close()
        return [self._channel_json(row, accounts) for row in rows]

    def channel(self, channel_id: int) -> dict[str, Any] | None:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM chatty_channels WHERE id = ?", (int(channel_id),)
            ).fetchone()
            accounts = {
                int(item["id"]): str(item["login"])
                for item in conn.execute("SELECT id, login FROM chatty_accounts").fetchall()
            }
            present = conn.execute(
                "SELECT COUNT(*) AS total FROM chatty_presence "
                "WHERE channel_id = ? AND left_at IS NULL",
                (int(channel_id),),
            ).fetchone()
            last = conn.execute(
                "SELECT MAX(at) AS last FROM chatty_events WHERE channel_id = ?",
                (int(channel_id),),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        item = self._channel_json(row, accounts)
        item["status"]["present"] = int(present["total"] or 0) if present else 0
        item["status"]["last_event_at"] = iso(last["last"]) if last and last["last"] else None
        return item

    def has_channels(self, ids: list[int]) -> bool:
        """Comprueba los ids distintos del filtro, incluidos los canales con historial."""
        if not ids:
            return True
        ids = list(dict.fromkeys(ids))
        conn = self._conn()
        try:
            row = conn.execute(
                f"SELECT COUNT(*) FROM chatty_channels WHERE id IN ({', '.join('?' * len(ids))})",
                ids,
            ).fetchone()
            return row[0] == len(ids)
        finally:
            conn.close()

    def channel_row(self, channel_id: int) -> dict[str, Any] | None:
        """Fila cruda del canal (incluye `broadcaster_id` y los blobs de control)."""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM chatty_channels WHERE id = ?", (int(channel_id),)
            ).fetchone()
        finally:
            conn.close()
        return dict(row) if row is not None else None

    def channel_by_login(self, login: str, *, platform: str = "twitch") -> dict[str, Any] | None:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM chatty_channels WHERE platform = ? AND login = ?",
                (str(platform), str(login).lower()),
            ).fetchone()
            accounts = {
                int(item["id"]): str(item["login"])
                for item in conn.execute("SELECT id, login FROM chatty_accounts").fetchall()
            }
        finally:
            conn.close()
        return self._channel_json(row, accounts) if row is not None else None

    def _channel_json(
        self, row: Any, accounts: dict[int, str]
    ) -> dict[str, Any]:
        account_id = row["account_id"]
        role = str(row["account_role"] or "")
        login = str(row["login"])
        if account_id is not None:
            account: dict[str, Any] | None = {
                "id": int(account_id),
                "login": accounts.get(int(account_id), ""),
                "role": role,
            }
        else:
            account = None
        enabled = bool(row["enabled"])
        if not enabled:
            mode = "down"
        elif role in ("broadcaster", "moderator"):
            mode = "helix"
        else:
            mode = "irc"
        return {
            "id": int(row["id"]),
            "platform": str(row["platform"]),
            "login": login,
            "display_name": str(row["display_name"] or ""),
            "streamer_steam64": str(row["streamer_steam64"] or ""),
            "enabled": enabled,
            "added_at": float(row["added_at"]),
            "account": account,
            "status": {
                "mode": mode,
                "connected": False,
                "live": None,
                "viewer_count": None,
                "present": 0,
                "coverage": None,
                "last_event_at": None,
                "error": "",
            },
        }

    def enabled_channels_light(self) -> list[dict[str, Any]]:
        """Canales activos con lo mínimo del ciclo de la alerta (sin estado vivo)."""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, login, streamer_steam64 FROM chatty_channels "
                "WHERE enabled = 1 ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]

    def only_enabled_channel_id(self) -> int | None:
        """La vista de todos tiene estado de directo propio si solo se sigue un canal."""
        conn = self._conn()
        try:
            rows = conn.execute("SELECT id FROM chatty_channels WHERE enabled = 1 LIMIT 2").fetchall()
            return int(rows[0]["id"]) if len(rows) == 1 else None
        finally:
            conn.close()

    def count_enabled(self) -> int:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM chatty_channels WHERE enabled = 1"
            ).fetchone()
        finally:
            conn.close()
        return int(row["total"] or 0)

    def add_channel(
        self,
        *,
        login: str,
        platform: str = "twitch",
        display_name: str = "",
        broadcaster_id: str = "",
        streamer_steam64: str = "",
        added_by: str = "",
        account_id: int | None = None,
        account_role: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Añade un canal; si estaba quitado, reactiva la misma fila.

        409 (`ChannelExists`) si ya se sigue. Quitar y volver a añadir no borra
        el histórico: la retención es la que lo hace.
        """
        stamp = self._now(now)
        login = str(login or "").strip().lower()
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT id, enabled FROM chatty_channels WHERE platform = ? AND login = ?",
                (platform, login),
            ).fetchone()
            if row is not None and bool(row["enabled"]):
                raise ChannelExists(f"ya se sigue el canal {login}")
            if row is not None:
                conn.execute(
                    "UPDATE chatty_channels SET enabled = 1, removed_at = NULL, "
                    "display_name = ?, broadcaster_id = ?, streamer_steam64 = ?, "
                    "account_id = ?, account_role = ?, account_checked_at = ? "
                    "WHERE id = ?",
                    (
                        display_name,
                        broadcaster_id,
                        streamer_steam64,
                        None if account_id is None else int(account_id),
                        account_role,
                        stamp if account_id is not None else None,
                        int(row["id"]),
                    ),
                )
                channel_id = int(row["id"])
            else:
                cursor = conn.execute(
                    "INSERT INTO chatty_channels "
                    "(platform, login, display_name, broadcaster_id, streamer_steam64, "
                    " enabled, added_by, added_at, account_id, account_role, "
                    " account_checked_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
                    (
                        platform,
                        login,
                        display_name,
                        broadcaster_id,
                        streamer_steam64,
                        added_by,
                        stamp,
                        None if account_id is None else int(account_id),
                        account_role,
                        stamp if account_id is not None else None,
                    ),
                )
                channel_id = int(cursor.lastrowid or 0)
            conn.commit()
        finally:
            conn.close()
        item = self.channel(channel_id)
        assert item is not None
        return item

    def remove_channel(self, channel_id: int, *, now: float | None = None) -> bool:
        """Deja de seguir el canal: `enabled=0`, cierra sus presencias abiertas.

        Los datos se quedan hasta la retención: un «quitar» por error no borra
        pruebas (PLAN-BASE §4).
        """
        stamp = self._now(now)
        conn = self._conn()
        try:
            cursor = conn.execute(
                "UPDATE chatty_channels SET enabled = 0, removed_at = ? "
                "WHERE id = ? AND enabled = 1",
                (stamp, int(channel_id)),
            )
            changed = cursor.rowcount > 0
            conn.execute(
                "UPDATE chatty_presence SET left_at = MAX(last_seen, ?) "
                "WHERE channel_id = ? AND left_at IS NULL",
                (stamp, int(channel_id)),
            )
            conn.commit()
        finally:
            conn.close()
        return changed

    def update_channel(
        self,
        channel_id: int,
        *,
        account_id: Any = _UNSET,
        account_role: str | None = None,
        streamer_steam64: str | None = None,
        display_name: str | None = None,
        broadcaster_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Actualiza sólo los campos dados (`_UNSET`/None = no tocar).

        `account_id` distingue tres casos: un entero asocia esa cuenta,
        `None` la quita (vuelve a IRC anónimo) y `_UNSET` no la toca.
        """
        sets: list[str] = []
        params: list[Any] = []
        if account_id is not _UNSET or account_role is not None:
            if account_id is not _UNSET:
                sets.append("account_id = ?")
                params.append(None if account_id is None else int(account_id))
            if account_role is not None:
                sets.append("account_role = ?")
                params.append(str(account_role))
            sets.append("account_checked_at = ?")
            params.append(self._now(now))
        if streamer_steam64 is not None:
            sets.append("streamer_steam64 = ?")
            params.append(str(streamer_steam64))
        if display_name is not None:
            sets.append("display_name = ?")
            params.append(str(display_name))
        if broadcaster_id is not None:
            sets.append("broadcaster_id = ?")
            params.append(str(broadcaster_id))
        if sets:
            params.append(int(channel_id))
            conn = self._conn()
            try:
                conn.execute(
                    f"UPDATE chatty_channels SET {', '.join(sets)} WHERE id = ?", params
                )
                conn.commit()
            finally:
                conn.close()
        return self.channel(channel_id)

    def set_account_role(
        self, channel_id: int, role: str, *, now: float | None = None
    ) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE chatty_channels SET account_role = ?, account_checked_at = ? "
                "WHERE id = ?",
                (str(role), self._now(now), int(channel_id)),
            )
            conn.commit()
        finally:
            conn.close()

    def set_streamer_steam64(self, channel_id: int, steam64: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE chatty_channels SET streamer_steam64 = ? WHERE id = ?",
                (str(steam64), int(channel_id)),
            )
            conn.commit()
        finally:
            conn.close()

    # -- eventos ----------------------------------------------------------
    def add_events(self, rows: Iterable[dict[str, Any]], *, now: float | None = None) -> int:
        """Inserta un lote de eventos en **una** transacción, deduplicando.

        Cada fila es un `dict` con `channel_id`, `at`, `kind`, `user_login`,
        `user_id`, `user_name`, `text`, `extra`, `source` y `dedup`. Devuelve
        cuántas filas entraron de verdad (`INSERT OR IGNORE`).
        """
        stamp = self._now(now)
        prepared: list[tuple[Any, ...]] = []
        for row in rows:
            dedup = str(row.get("dedup") or "")
            kind = str(row.get("kind") or "")
            if not dedup or kind not in KINDS:
                continue
            extra = row.get("extra")
            prepared.append(
                (
                    int(row.get("channel_id") or 0),
                    float(row.get("at") or stamp),
                    kind,
                    str(row.get("user_login") or "").lower(),
                    str(row.get("user_id") or ""),
                    str(row.get("user_name") or ""),
                    str(row.get("text") or "")[:MAX_TEXT_CHARS],
                    _dumps(extra if isinstance(extra, dict) else {}),
                    str(row.get("source") or ""),
                    dedup,
                )
            )
        if not prepared:
            return 0
        inserted = 0
        with self._lock:
            conn = self._conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                for item in prepared:
                    cursor = conn.execute(
                        "INSERT OR IGNORE INTO chatty_events "
                        "(channel_id, at, kind, user_login, user_id, user_name, text, extra, "
                        " source, dedup) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        item,
                    )
                    inserted += max(0, cursor.rowcount)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()
        return inserted

    def _event_where(
        self,
        *,
        channel_ids: Iterable[int] | None = None,
        kinds: Iterable[str] | None = None,
        q: str | None = None,
        user: str | None = None,
        since: float | None = None,
        until: float | None = None,
        suspects: bool = False,
    ) -> tuple[list[str], list[Any]]:
        """Cláusulas sobre `chatty_events` **alias `e`** y sus parámetros.

        Todas las consultas (`events`, el `matched` y la descarga) usan
        `FROM chatty_events e` y este mismo predicado: así el listado, el
        contador y la descarga no pueden divergir.
        """
        clauses: list[str] = []
        params: list[Any] = []
        ids = [int(item) for item in (channel_ids or []) if item is not None]
        if ids:
            clauses.append(f"e.channel_id IN ({', '.join('?' * len(ids))})")
            params.extend(ids)
        selected = [str(item) for item in (kinds or []) if str(item)]
        if selected:
            clauses.append(f"e.kind IN ({', '.join('?' * len(selected))})")
            params.extend(selected)
        if since is not None:
            clauses.append("e.at >= ?")
            params.append(float(since))
        if until is not None:
            clauses.append("e.at <= ?")
            params.append(float(until))
        if user:
            clauses.append("e.user_login = ?")
            params.append(str(user))
        if q:
            search = " OR ".join(
                f"instr(lower(coalesce(e.{column}, '')), lower(?)) > 0"
                for column in SEARCH_COLUMNS
            )
            clauses.append(f"({search})")
            params.extend([str(q)] * len(SEARCH_COLUMNS))
        if suspects:
            # El evento externo se aliasa (`e`): sin alias, SQLite resolvía
            # `channel_id` como columna de `chatty_matches` y la comparación era
            # siempre cierta (coincidencias del mismo login en otros canales).
            clauses.append(
                "EXISTS (SELECT 1 FROM chatty_matches m "
                "WHERE m.channel_id = e.channel_id AND m.viewer_login = e.user_login)"
            )
        if not clauses:
            clauses = ["1 = 1"]
        return clauses, params

    def events(
        self,
        *,
        channel_ids: Iterable[int] | None = None,
        kinds: Iterable[str] | None = None,
        q: str | None = None,
        user: str | None = None,
        since: float | None = None,
        until: float | None = None,
        before: str | None = None,
        limit: int = 200,
        suspects: bool = False,
    ) -> dict[str, Any]:
        """Página de eventos con keyset `(at DESC, id DESC)` y contadores.

        Como `server-events` (`sgpanel/central/store.py:403-501`): `kinds` son
        los totales por tipo con los filtros puestos (sin el de `kinds`),
        `matched` cuenta todos los que cumplen y `next_before` es el cursor de
        la página siguiente.
        """
        from .store import decode_before, encode_before

        size = max(0, min(int(limit), MAX_EVENT_PAGE))
        clauses, params = self._event_where(
            channel_ids=channel_ids,
            kinds=kinds,
            q=q,
            user=user,
            since=since,
            until=until,
            suspects=suspects,
        )
        count_clauses, count_params = self._event_where(channel_ids=channel_ids)
        paged = list(clauses)
        paged_params = list(params)
        if before:
            at, event_id = decode_before(before)
            paged.append("(e.at < ? OR (e.at = ? AND e.id < ?))")
            paged_params.extend([at, at, event_id])
        conn = self._conn()
        try:
            totals = {
                str(row["kind"]): int(row["total"])
                for row in conn.execute(
                    f"SELECT e.kind, COUNT(*) AS total FROM chatty_events e "
                    f"WHERE {' AND '.join(count_clauses)} GROUP BY e.kind",
                    count_params,
                ).fetchall()
            }
            matched = int(
                conn.execute(
                    f"SELECT COUNT(*) AS total FROM chatty_events e "
                    f"WHERE {' AND '.join(clauses)}",
                    params,
                ).fetchone()["total"]
                or 0
            )
            rows = conn.execute(
                "SELECT e.*, c.login AS channel_login FROM chatty_events e "
                "LEFT JOIN chatty_channels c ON c.id = e.channel_id "
                f"WHERE {' AND '.join(paged)} "
                "ORDER BY e.at DESC, e.id DESC LIMIT ?",
                (*paged_params, size + 1),
            ).fetchall()
        finally:
            conn.close()
        next_before = None
        if len(rows) > size:
            if size > 0:
                last = rows[size - 1]
                next_before = encode_before(float(last["at"]), int(last["id"]))
            rows = rows[:size]
        kinds_counts = {kind: totals.get(kind, 0) for kind in KINDS}
        for name, total in totals.items():
            kinds_counts.setdefault(name, total)
        return {
            "events": [_event_json(row) for row in rows],
            "kinds": kinds_counts,
            "matched": matched,
            "next_before": next_before,
        }

    def iter_events(
        self,
        *,
        channel_ids: Iterable[int] | None = None,
        kinds: Iterable[str] | None = None,
        q: str | None = None,
        user: str | None = None,
        since: float | None = None,
        until: float | None = None,
        suspects: bool = False,
        chunk: int = 5000,
        max_rows: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Recorre todos los eventos que cumplen los filtros por keyset, en bloques.

        Orden cronológico ascendente (un CSV se lee de arriba abajo); no carga
        la lista entera en memoria (descarga en streaming del contrato).
        `max_rows` es el tope total del iterador: aunque entren eventos entre el
        recuento previo (413) y la lectura, la descarga no pasa de ahí.
        """
        from .store import decode_before, encode_before

        size = max(1, int(chunk))
        remaining = None if max_rows is None else max(0, int(max_rows))
        if remaining == 0:
            return
        clauses, params = self._event_where(
            channel_ids=channel_ids,
            kinds=kinds,
            q=q,
            user=user,
            since=since,
            until=until,
            suspects=suspects,
        )
        cursor: str | None = None
        while True:
            extra: list[str] = []
            paged_params = list(params)
            if cursor:
                at, event_id = decode_before(cursor)
                extra.append("(e.at > ? OR (e.at = ? AND e.id > ?))")
                paged_params.extend([at, at, event_id])
            where = " AND ".join([*clauses, *extra])
            limit = size if remaining is None else min(size, remaining)
            conn = self._conn()
            try:
                rows = conn.execute(
                    "SELECT e.*, c.login AS channel_login FROM chatty_events e "
                    "LEFT JOIN chatty_channels c ON c.id = e.channel_id "
                    f"WHERE {where} ORDER BY e.at ASC, e.id ASC LIMIT ?",
                    (*paged_params, limit),
                ).fetchall()
            finally:
                conn.close()
            if not rows:
                return
            for row in rows:
                yield _event_json(row)
            if remaining is not None:
                remaining -= len(rows)
                if remaining <= 0:
                    return
            last = rows[-1]
            cursor = encode_before(float(last["at"]), int(last["id"]))
            if len(rows) < limit:
                return

    def matched_count(
        self,
        *,
        channel_ids: Iterable[int] | None = None,
        kinds: Iterable[str] | None = None,
        q: str | None = None,
        user: str | None = None,
        since: float | None = None,
        until: float | None = None,
        suspects: bool = False,
    ) -> int:
        clauses, params = self._event_where(
            channel_ids=channel_ids,
            kinds=kinds,
            q=q,
            user=user,
            since=since,
            until=until,
            suspects=suspects,
        )
        conn = self._conn()
        try:
            row = conn.execute(
                f"SELECT COUNT(*) AS total FROM chatty_events e WHERE {' AND '.join(clauses)}",
                params,
            ).fetchone()
        finally:
            conn.close()
        return int(row["total"] or 0)

    # -- presencia --------------------------------------------------------
    def open_presence(
        self,
        channel_id: int,
        login: str,
        *,
        user_id: str = "",
        user_name: str = "",
        at: float,
        source: str = "irc",
        live_at_start: bool | None = None,
    ) -> bool:
        """Abre un intervalo de presencia. True si lo abrió (ahora o antes).

        Si ya había uno abierto para ese login, solo lo refresca (y añade la
        fuente a `sources`); así un JOIN repetido no duplica presencias.
        """
        login = str(login or "").strip().lower()
        if not login:
            return False
        conn = self._conn()
        try:
            self._open_conn(conn, channel_id, login, at, source, user_id, user_name, live_at_start)
            conn.commit()
        finally:
            conn.close()
        return True

    def open_room(self, channel_id: int, logins: Iterable[str], *, at: float, source: str = "irc") -> None:
        """Lo mismo para la lista de una sala, en una sola escritura: con una por nombre, entrar en una de mil tardaba segundos."""
        conn = self._conn()
        try:
            for login in logins:
                self._open_conn(conn, channel_id, login, at, source)
            conn.commit()
        finally:
            conn.close()

    def _open_conn(
        self,
        conn: sqlite3.Connection,
        channel_id: int,
        login: str,
        at: float,
        source: str,
        user_id: str = "",
        user_name: str = "",
        live_at_start: bool | None = None,
    ) -> None:
        row = conn.execute(
            "SELECT id FROM chatty_presence WHERE channel_id = ? AND user_login = ? "
            "AND left_at IS NULL",
            (int(channel_id), login),
        ).fetchone()
        if row is not None:
            self._touch_conn(conn, int(row["id"]), at, source, user_name, user_id)
            return
        conn.execute(
            "INSERT OR IGNORE INTO chatty_presence "
            "(channel_id, user_login, user_id, user_name, name_norm, first_seen, "
            " last_seen, left_at, sources, live_at_start) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
            (
                int(channel_id),
                login,
                str(user_id or ""),
                str(user_name or ""),
                normalize_exact(login),
                float(at),
                float(at),
                str(source or ""),
                None if live_at_start is None else (1 if live_at_start else 0),
            ),
        )

    @staticmethod
    def _touch_conn(
        conn: sqlite3.Connection,
        presence_id: int,
        at: float,
        source: str,
        user_name: str = "",
        user_id: str = "",
    ) -> None:
        row = conn.execute(
            "SELECT sources, user_name, user_id FROM chatty_presence WHERE id = ?",
            (int(presence_id),),
        ).fetchone()
        sources: list[str] = []
        if row is not None:
            sources = [item for item in str(row["sources"] or "").split(",") if item]
        if source and source not in sources:
            sources.append(source)
        sets = ["last_seen = MAX(last_seen, ?)", "sources = ?"]
        params: list[Any] = [float(at), ",".join(sources)]
        if user_name:
            sets.append("user_name = ?")
            params.append(str(user_name))
        if user_id:
            sets.append("user_id = ?")
            params.append(str(user_id))
        params.append(int(presence_id))
        conn.execute(f"UPDATE chatty_presence SET {', '.join(sets)} WHERE id = ?", params)

    def touch_presence(
        self,
        channel_id: int,
        login: str,
        *,
        at: float,
        source: str = "chat",
        user_name: str = "",
        user_id: str = "",
    ) -> bool:
        """Refresca `last_seen` de una presencia abierta (no abre si no hay)."""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT id FROM chatty_presence WHERE channel_id = ? AND user_login = ? "
                "AND left_at IS NULL",
                (int(channel_id), str(login or "").strip().lower()),
            ).fetchone()
            if row is None:
                return False
            self._touch_conn(conn, int(row["id"]), at, source, user_name, user_id)
            conn.commit()
        finally:
            conn.close()
        return True

    def close_presence(
        self, channel_id: int, login: str, *, at: float
    ) -> bool:
        """Cierra la presencia abierta; `left_at` nunca queda antes de `last_seen`."""
        conn = self._conn()
        try:
            cursor = conn.execute(
                "UPDATE chatty_presence SET left_at = MAX(last_seen, ?) "
                "WHERE channel_id = ? AND user_login = ? AND left_at IS NULL",
                (float(at), int(channel_id), str(login or "").strip().lower()),
            )
            changed = cursor.rowcount > 0
            conn.commit()
        finally:
            conn.close()
        return changed

    def close_channel_presences(self, channel_id: int, *, at: float) -> int:
        conn = self._conn()
        try:
            cursor = conn.execute(
                "UPDATE chatty_presence SET left_at = MAX(last_seen, ?) "
                "WHERE channel_id = ? AND left_at IS NULL",
                (float(at), int(channel_id)),
            )
            changed = max(0, cursor.rowcount)
            conn.commit()
        finally:
            conn.close()
        return changed

    def close_idle_presences(self, *, now: float, idle_seconds: float) -> int:
        """Cierra las presencias `chat_only` sin señales en `idle_seconds`."""
        conn = self._conn()
        try:
            cursor = conn.execute(
                "UPDATE chatty_presence SET left_at = last_seen "
                "WHERE left_at IS NULL AND last_seen < ?",
                (float(now) - float(idle_seconds),),
            )
            changed = max(0, cursor.rowcount)
            conn.commit()
        finally:
            conn.close()
        return changed

    def close_idle_channel(self, channel_id: int, *, cutoff: float) -> int:
        """Cierra por inactividad las presencias de **un** canal `chat_only`.

        Solo se usa en ese modo: en IRC y Helix alguien puede estar mirando sin
        escribir y su presencia no caduca por silencio.
        """
        conn = self._conn()
        try:
            cursor = conn.execute(
                "UPDATE chatty_presence SET left_at = last_seen "
                "WHERE channel_id = ? AND left_at IS NULL AND last_seen < ?",
                (int(channel_id), float(cutoff)),
            )
            changed = max(0, cursor.rowcount)
            conn.commit()
        finally:
            conn.close()
        return changed

    def close_all_presences(self, *, at: float) -> int:
        """Cierra todas las presencias abiertas (apagado limpio del servicio)."""
        conn = self._conn()
        try:
            cursor = conn.execute(
                "UPDATE chatty_presence SET left_at = MAX(last_seen, ?) WHERE left_at IS NULL",
                (float(at),),
            )
            changed = max(0, cursor.rowcount)
            conn.commit()
        finally:
            conn.close()
        return changed

    def close_dirty_on_startup(self, *, now: float | None = None) -> int:
        """Un cierre sucio dejó presencias abiertas: se cierran con `last_seen`."""
        conn = self._conn()
        try:
            cursor = conn.execute(
                "UPDATE chatty_presence SET left_at = last_seen WHERE left_at IS NULL"
            )
            changed = max(0, cursor.rowcount)
            conn.commit()
        finally:
            conn.close()
        return changed

    def has_open_presence(self, channel_id: int, login: str) -> bool:
        """¿Esa cuenta tiene una presencia abierta ya en ese canal?

        Una comprobación de existencia por `(channel_id, user_login)` sobre el
        índice único parcial `idx_chatty_presence_open`: no materializa la lista
        de presentes del canal en cada mensaje (PLAN-FINAL §4, `chat_only`).
        """
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT 1 FROM chatty_presence WHERE channel_id = ? AND user_login = ? "
                "AND left_at IS NULL LIMIT 1",
                (int(channel_id), str(login or "").strip().lower()),
            ).fetchone()
        finally:
            conn.close()
        return row is not None

    def apply_helix_chatters(
        self,
        channel_id: int,
        *,
        account_id: int | None,
        seen: dict[str, dict[str, Any]],
        at: float,
        live_at_start: bool | None = None,
    ) -> dict[str, Any] | None:
        """Aplica la lista de Get Chatters en **una** transacción verificada.

        La respuesta de Helix llega después de la llamada de red: mientras
        tanto el canal puede haberse quitado o haber cambiado de cuenta. Aquí,
        dentro de `BEGIN IMMEDIATE`, se comprueba que el canal sigue `enabled` y
        con la misma cuenta que se usó para el sondeo; si no, no se escribe nada
        y se devuelve None (`seen` y las presencias del canal eliminado se
        quedan como están).

        Devuelve `{"opened": n, "touched": n, "opened_logins": [...], "missing":
        [{user_login, sources}]}` con las presencias abiertas que **no**
        salieron en la lista, para que el servicio decida las ausencias (dos
        seguidas) fuera de la transacción y emita el `join` de las nuevas.
        """
        expected = None if account_id is None else int(account_id)
        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            guard = conn.execute(
                "SELECT enabled, account_id FROM chatty_channels WHERE id = ?",
                (int(channel_id),),
            ).fetchone()
            if guard is None or not bool(guard["enabled"]):
                conn.rollback()
                return None
            current = None if guard["account_id"] is None else int(guard["account_id"])
            if current != expected:
                conn.rollback()
                return None
            rows = conn.execute(
                "SELECT id, user_login, sources FROM chatty_presence "
                "WHERE channel_id = ? AND left_at IS NULL",
                (int(channel_id),),
            ).fetchall()
            open_rows = {str(row["user_login"]): row for row in rows}
            opened = 0
            touched = 0
            opened_logins: list[str] = []
            for login, item in seen.items():
                row = open_rows.get(login)
                if row is not None:
                    self._touch_conn(
                        conn,
                        int(row["id"]),
                        at,
                        "helix",
                        str(item.get("user_name") or ""),
                        str(item.get("user_id") or ""),
                    )
                    touched += 1
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO chatty_presence "
                    "(channel_id, user_login, user_id, user_name, name_norm, first_seen, "
                    " last_seen, left_at, sources, live_at_start) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'helix', ?)",
                    (
                        int(channel_id),
                        login,
                        str(item.get("user_id") or ""),
                        str(item.get("user_name") or ""),
                        normalize_exact(login),
                        float(at),
                        float(at),
                        None if live_at_start is None else (1 if live_at_start else 0),
                    ),
                )
                opened += 1
                opened_logins.append(login)
            missing = [
                {
                    "user_login": login,
                    "sources": str(row["sources"] or ""),
                }
                for login, row in open_rows.items()
                if login not in seen
            ]
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "opened": opened,
            "touched": touched,
            "opened_logins": opened_logins,
            "missing": missing,
        }

    def open_presence_rows(self, channel_id: int | None = None) -> list[dict[str, Any]]:
        """Presencias abiertas (de un canal o de todos), con el canal resuelto."""
        conn = self._conn()
        try:
            if channel_id is None:
                rows = conn.execute(
                    "SELECT p.*, c.login AS channel_login FROM chatty_presence p "
                    "JOIN chatty_channels c ON c.id = p.channel_id "
                    "WHERE p.left_at IS NULL ORDER BY p.id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT p.*, c.login AS channel_login FROM chatty_presence p "
                    "JOIN chatty_channels c ON c.id = p.channel_id "
                    "WHERE p.left_at IS NULL AND p.channel_id = ? ORDER BY p.id",
                    (int(channel_id),),
                ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]

    def open_presences(self) -> list[dict[str, Any]]:
        """Presencias abiertas con las columnas que necesita el ciclo de la alerta.

        Sin JOIN ni `SELECT *`: en un ciclo con 20 000 presencias, leer solo lo
        que se usa ahorra la mitad del tiempo de esa consulta.
        """
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT channel_id, user_login, user_name, first_seen, last_seen, sources "
                "FROM chatty_presence WHERE left_at IS NULL"
            ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]

    def present(
        self,
        channel_id: int | None = None,
        *,
        channel_ids: Iterable[int] | None = None,
        q: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Página global de presencias, con una fila por cuenta y canal."""
        clauses = ["p.left_at IS NULL"]
        params: list[Any] = []
        ids = [int(channel_id)] if channel_id is not None else list(channel_ids or [])
        if ids:
            clauses.append(f"p.channel_id IN ({', '.join('?' * len(ids))})")
            params.extend(ids)
        if q:
            clauses.append("(instr(lower(p.user_login), lower(?)) > 0 OR "
                           "instr(lower(p.user_name), lower(?)) > 0)")
            params.extend([str(q), str(q)])
        where = " AND ".join(clauses)
        conn = self._conn()
        try:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) AS total FROM chatty_presence p WHERE {where}", params
                ).fetchone()["total"]
                or 0
            )
            rows = conn.execute(
                "SELECT p.*, c.login AS channel_login, EXISTS(SELECT 1 FROM chatty_matches m "
                "WHERE m.channel_id = p.channel_id AND m.viewer_login = p.user_login) "
                "AS suspect FROM chatty_presence p "
                "LEFT JOIN chatty_channels c ON c.id = p.channel_id "
                f"WHERE {where} "
                "ORDER BY p.first_seen ASC, p.id ASC LIMIT ? OFFSET ?",
                (*params, max(0, int(limit)), max(0, int(offset))),
            ).fetchall()
        finally:
            conn.close()
        out = [
            {
                "channel_id": int(row["channel_id"]),
                "channel_login": str(row["channel_login"] or ""),
                "login": str(row["user_login"]),
                "name": str(row["user_name"] or ""),
                "since": float(row["first_seen"]),
                "since_iso": iso(row["first_seen"]),
                "last_seen": float(row["last_seen"]),
                "last_seen_iso": iso(row["last_seen"]),
                "sources": [item for item in str(row["sources"] or "").split(",") if item],
                "suspect": bool(row["suspect"]),
            }
            for row in rows
        ]
        return out, total

    def viewers_at(
        self, channel_id: int, at: float, *, window_seconds: float = 0.0
    ) -> list[dict[str, Any]]:
        """Cuentas cuya presencia cubre `at` (con la ventana de `window_seconds`).

        `first_seen <= at + w` y, para una presencia cerrada, `left_at >= at - w`.
        Una presencia **abierta** (`left_at IS NULL`) cuenta en cualquier
        `at >= first_seen - w`, escriba o no: en IRC quien mira en silencio no
        refresca `last_seen` y aun así está presente en una muerte posterior
        (REVIEW-R2, P1).
        """
        window = max(0.0, float(window_seconds))
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM chatty_presence WHERE channel_id = ? "
                "AND first_seen <= ? AND (left_at IS NULL OR left_at >= ?) "
                "ORDER BY first_seen",
                (int(channel_id), float(at) + window, float(at) - window),
            ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]

    # -- histórico de nicks ----------------------------------------------
    def remember_name(
        self, steam64: str, source: str, name: str, *, now: float | None = None
    ) -> bool:
        """Upsert de un nick con su origen (`steam`, `dayz`, `cftools`)."""
        steam64 = str(steam64 or "").strip()
        source = str(source or "").strip()
        cleaned = str(name or "").strip()
        if not steam64 or not source or not cleaned:
            return False
        stamp = self._now(now)
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO player_name_history "
                "(steam64, source, name, name_norm, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(steam64, source, name) "
                "DO UPDATE SET last_seen = excluded.last_seen, name_norm = excluded.name_norm",
                (steam64, source, cleaned, normalize_exact(cleaned), stamp, stamp),
            )
            conn.commit()
        finally:
            conn.close()
        return True

    def remember_dayz_names(
        self,
        players: dict[str, str],
        *,
        now: float | None = None,
        cap_seconds: float = 600.0,
    ) -> int:
        """Upsert de los nombres DayZ de la foto, con tope de escrituras.

        Solo escribe si el nombre cambió o si `last_seen` de ese mismo nombre
        tiene más de `cap_seconds` (PLAN-BASE §4: tope de escrituras por ciclo).
        """
        stamp = self._now(now)
        cleaned = {
            str(steam64).strip(): str(name).strip()
            for steam64, name in (players or {}).items()
            if str(steam64).strip() and str(name).strip()
        }
        if not cleaned:
            return 0
        conn = self._conn()
        written = 0
        try:
            ids = list(cleaned)
            for index in range(0, len(ids), 400):
                chunk = ids[index : index + 400]
                rows = conn.execute(
                    "SELECT steam64, name, last_seen FROM player_name_history "
                    f"WHERE source = 'dayz' AND steam64 IN ({', '.join('?' * len(chunk))})",
                    chunk,
                ).fetchall()
                known = {str(row["steam64"]): (str(row["name"]), float(row["last_seen"])) for row in rows}
                for steam64 in chunk:
                    name = cleaned[steam64]
                    previous = known.get(steam64)
                    if previous is not None and previous[0] == name:
                        if stamp - previous[1] < cap_seconds:
                            continue
                    conn.execute(
                        "INSERT INTO player_name_history "
                        "(steam64, source, name, name_norm, first_seen, last_seen) "
                        "VALUES (?, 'dayz', ?, ?, ?, ?) ON CONFLICT(steam64, source, name) "
                        "DO UPDATE SET last_seen = excluded.last_seen, "
                        "name_norm = excluded.name_norm",
                        (steam64, name, normalize_exact(name), stamp, stamp),
                    )
                    written += 1
            conn.commit()
        finally:
            conn.close()
        return written

    def seed_names(self, *, now: float | None = None) -> int:
        """Siembra idempotente desde `steam_profiles` y `cftools_identities`."""
        stamp = self._now(now)
        conn = self._conn()
        inserted = 0
        try:
            try:
                rows = conn.execute(
                    "SELECT steam64, name FROM steam_profiles "
                    "WHERE coalesce(name, '') <> ''"
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for row in rows:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO player_name_history "
                    "(steam64, source, name, name_norm, first_seen, last_seen) "
                    "VALUES (?, 'steam', ?, ?, ?, ?)",
                    (
                        str(row["steam64"]),
                        str(row["name"]),
                        normalize_exact(str(row["name"])),
                        stamp,
                        stamp,
                    ),
                )
                inserted += max(0, cursor.rowcount)
            try:
                rows = conn.execute(
                    "SELECT steam64, name FROM cftools_identities "
                    "WHERE coalesce(steam64, '') <> '' AND coalesce(name, '') <> ''"
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for row in rows:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO player_name_history "
                    "(steam64, source, name, name_norm, first_seen, last_seen) "
                    "VALUES (?, 'cftools', ?, ?, ?, ?)",
                    (
                        str(row["steam64"]),
                        str(row["name"]),
                        normalize_exact(str(row["name"])),
                        stamp,
                        stamp,
                    ),
                )
                inserted += max(0, cursor.rowcount)
            conn.commit()
        finally:
            conn.close()
        return inserted

    def names_of(self, steam64: str) -> list[dict[str, Any]]:
        """Los nombres que se le han visto a un jugador: `[{source, name, last_seen}]`."""
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT source, name, last_seen FROM player_name_history WHERE steam64 = ?", (steam64,)
            ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]

    def names_like(self, text: str) -> list[str]:
        """Los nombres vistos en DayZ con letras de fuera de la A a la Z que llevan `text`, sin mirar mayúsculas ni tildes."""
        wanted = plain(text)
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT DISTINCT name FROM player_name_history "
                "WHERE source = 'dayz' AND length(name) <> length(CAST(name AS BLOB))"
            ).fetchall()
        finally:
            conn.close()
        return [row["name"] for row in rows if wanted in plain(row["name"])]

    def names_map(
        self, steam64s: Iterable[str] | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        """`steam64 -> [{name, source, last_seen}]` (todos o solo los dados)."""
        conn = self._conn()
        try:
            if isinstance(steam64s, str):
                ids = [steam64s] if steam64s else []
            else:
                ids = [str(item) for item in (steam64s or []) if str(item)]
            if ids:
                out: dict[str, list[dict[str, Any]]] = {}
                for index in range(0, len(ids), 400):
                    chunk = ids[index : index + 400]
                    rows = conn.execute(
                        "SELECT steam64, source, name, last_seen FROM player_name_history "
                        f"WHERE steam64 IN ({', '.join('?' * len(chunk))})",
                        chunk,
                    ).fetchall()
                    for row in rows:
                        out.setdefault(str(row["steam64"]), []).append(
                            {
                                "name": str(row["name"]),
                                "source": str(row["source"]),
                                "last_seen": float(row["last_seen"]),
                            }
                        )
                return out
            rows = conn.execute(
                "SELECT steam64, source, name, last_seen FROM player_name_history"
            ).fetchall()
        finally:
            conn.close()
        out = {}
        for row in rows:
            out.setdefault(str(row["steam64"]), []).append(
                {
                    "name": str(row["name"]),
                    "source": str(row["source"]),
                    "last_seen": float(row["last_seen"]),
                }
            )
        return out

    # -- coincidencias ----------------------------------------------------
    def upsert_matches(self, rows: Iterable[dict[str, Any]]) -> int:
        """Registra varias coincidencias en **una** transacción (ciclo de la alerta).

        Mismas claves que `upsert_match`; devuelve cuántas filas se escribieron.
        Con un ciclo con varias coincidencias, esto ahorra un `commit` por fila.
        """
        prepared = [
            (
                int(row["channel_id"]),
                str(row["steam64"]),
                str(row.get("server_id") or ""),
                str(row["viewer_login"]),
                str(row["player_name"]),
                str(row["name_source"]),
                str(row.get("match_rule") or "approx"),
                "possible" if str(row.get("kind") or "") == "possible" else "sniping",
                float(row.get("score") or 0.0),
                float(row["at"]),
                float(row["at"]),
                None if row.get("incident_id") is None else int(row["incident_id"]),
            )
            for row in rows
        ]
        if not prepared:
            return 0
        conn = self._conn()
        try:
            conn.executemany(
                "INSERT INTO chatty_matches "
                "(channel_id, steam64, server_id, viewer_login, player_name, name_source, "
                " match_rule, kind, score, first_at, last_at, incident_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT"
                "(channel_id, steam64, viewer_login, name_source, player_name) "
                "DO UPDATE SET last_at = excluded.last_at, score = excluded.score, "
                # `sniping` gana: una coincidencia `possible` posterior no
                # rebaja una fila que ya era `sniping`; al revés sí sube.
                "kind = CASE WHEN excluded.kind = 'sniping' THEN 'sniping' "
                "ELSE chatty_matches.kind END, "
                "server_id = CASE WHEN excluded.server_id <> '' "
                "THEN excluded.server_id ELSE chatty_matches.server_id END, "
                "incident_id = coalesce(excluded.incident_id, chatty_matches.incident_id)",
                prepared,
            )
            conn.commit()
        finally:
            conn.close()
        return len(prepared)

    def upsert_match(
        self,
        *,
        channel_id: int,
        steam64: str,
        viewer_login: str,
        player_name: str,
        name_source: str,
        score: float,
        at: float,
        server_id: str = "",
        incident_id: int | None = None,
        match_rule: str = "approx",
        kind: str = "sniping",
    ) -> int:
        """Registra la coincidencia y devuelve su `id` (una fila por clave)."""
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO chatty_matches "
                "(channel_id, steam64, server_id, viewer_login, player_name, name_source, "
                " match_rule, kind, score, first_at, last_at, incident_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT"
                "(channel_id, steam64, viewer_login, name_source, player_name) "
                "DO UPDATE SET last_at = excluded.last_at, score = excluded.score, "
                # `sniping` gana: una coincidencia `possible` posterior no
                # rebaja una fila que ya era `sniping`; al revés sí sube.
                "kind = CASE WHEN excluded.kind = 'sniping' THEN 'sniping' "
                "ELSE chatty_matches.kind END, "
                "server_id = CASE WHEN excluded.server_id <> '' "
                "THEN excluded.server_id ELSE chatty_matches.server_id END, "
                "incident_id = coalesce(excluded.incident_id, chatty_matches.incident_id)",
                (
                    int(channel_id),
                    str(steam64),
                    str(server_id),
                    str(viewer_login),
                    str(player_name),
                    str(name_source),
                    str(match_rule),
                    "possible" if str(kind) == "possible" else "sniping",
                    float(score),
                    float(at),
                    float(at),
                    None if incident_id is None else int(incident_id),
                ),
            )
            row = conn.execute(
                "SELECT id FROM chatty_matches WHERE channel_id = ? AND steam64 = ? "
                "AND viewer_login = ? AND name_source = ? AND player_name = ?",
                (int(channel_id), str(steam64), str(viewer_login), str(name_source), str(player_name)),
            ).fetchone()
            conn.commit()
        finally:
            conn.close()
        return int(row["id"]) if row else 0

    def matches(
        self,
        *,
        channel_id: int | None = None,
        channel_ids: Iterable[int] | None = None,
        steam64: str | None = None,
        since: float | None = None,
        limit: int = 500,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["1 = 1"]
        params: list[Any] = []
        ids = [int(channel_id)] if channel_id is not None else list(channel_ids or [])
        if ids:
            clauses.append(f"m.channel_id IN ({', '.join('?' * len(ids))})")
            params.extend(ids)
        if steam64:
            clauses.append("m.steam64 = ?")
            params.append(str(steam64))
        if since is not None:
            clauses.append("m.last_at >= ?")
            params.append(float(since))
        if kind:
            clauses.append("m.kind = ?")
            params.append(str(kind))
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT m.*, c.login AS channel_login FROM chatty_matches m "
                "LEFT JOIN chatty_channels c ON c.id = m.channel_id "
                f"WHERE {' AND '.join(clauses)} ORDER BY m.last_at DESC, m.id DESC LIMIT ?",
                (*params, max(0, min(int(limit), 1000))),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "id": int(row["id"]),
                "channel": {"id": int(row["channel_id"]), "login": str(row["channel_login"] or "")},
                "steam64": str(row["steam64"]),
                "server_id": str(row["server_id"] or ""),
                "viewer_login": str(row["viewer_login"]),
                "player_name": str(row["player_name"]),
                "name_source": str(row["name_source"]),
                "match_rule": str(row["match_rule"]),
                "kind": str(row["kind"] or "sniping"),
                "score": float(row["score"] or 0.0),
                "first_at": float(row["first_at"]),
                "last_at": float(row["last_at"]),
                "incident_id": None if row["incident_id"] is None else int(row["incident_id"]),
            }
            for row in rows
        ]

    def steam64s_for_name(self, name: str, *, threshold: float, min_length: int) -> list[str]:
        """Steam64 cuyo histórico de nicks se parece a `name` (§4.B).

        Se usa en `chatty_player_watch` cuando el modelo da un nombre en vez de
        un Steam64. Filtra por longitud y `name_score`, como la alerta, pero aquí
        el número del final sí cuenta.
        """
        needle = normalize_loose(name)
        if len(needle) < max(1, int(min_length)):
            return []
        rows = self.names_map()
        found: list[str] = []
        for steam64, names in rows.items():
            best = 0.0
            for item in names:
                other = normalize_loose(item["name"])
                if len(other) < max(1, int(min_length)):
                    continue
                best = max(best, name_score(needle, other))
            if best >= float(threshold):
                found.append(steam64)
        return sorted(found)

    # -- retención --------------------------------------------------------
    def purge(self, *, now: float | None = None) -> dict[str, int]:
        """Retención de 30 días (una pasada por día UTC) y de 365 del histórico.

        Borra por lotes de `PURGE_BATCH` con un `commit` por lote: una lectura
        concurrente no espera a que se vacíe una tabla entera.
        """
        stamp = self._now(now)
        day = str(int(stamp // 86400.0))
        if day == self._last_purge_day:
            return {"skipped": 1}
        retention = float(self.config.retention_days) * 86400.0
        cutoff = stamp - retention
        names_cutoff = stamp - NAME_HISTORY_RETENTION_DAYS * 86400.0
        # Una conexión propia (no del almacén) para toda la pasada, con un commit
        # por lote. Los checkpoints del WAL corren aquí; las lecturas de la vista
        # usan conexiones reutilizadas que no se cierran mientras tanto.
        conn = audit.connect(self.db_path)
        try:
            counts = {
                "events": self._purge_table(conn, "chatty_events", "at < ?", (cutoff,)),
                "presence": self._purge_table(
                    conn, "chatty_presence", "coalesce(left_at, last_seen) < ?", (cutoff,)
                ),
                "matches": self._purge_table(
                    conn, "chatty_matches", "last_at < ?", (cutoff,)
                ),
                "names": self._purge_table(
                    conn, "player_name_history", "last_seen < ?", (names_cutoff,)
                ),
            }
        finally:
            conn.close()
        self._last_purge_day = day
        return counts

    def _purge_table(
        self, conn: sqlite3.Connection, table: str, where: str, params: tuple[Any, ...]
    ) -> int:
        total = 0
        while True:
            cursor = conn.execute(
                f"DELETE FROM {table} WHERE rowid IN "
                f"(SELECT rowid FROM {table} WHERE {where} LIMIT {PURGE_BATCH})",
                params,
            )
            changed = max(0, cursor.rowcount)
            # Un commit por lote: el autocheckpoint (PASSIVE) corre aquí, en el
            # hilo de la purga, y no hace esperar a los lectores.
            conn.commit()
            total += changed
            if changed < PURGE_BATCH:
                return total

    # -- diagnóstico ------------------------------------------------------
    def last_event_at(self, channel_id: int) -> float | None:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT MAX(at) AS last FROM chatty_events WHERE channel_id = ?",
                (int(channel_id),),
            ).fetchone()
        finally:
            conn.close()
        return float(row["last"]) if row and row["last"] is not None else None

    def event_count(self, channel_id: int | None = None) -> int:
        conn = self._conn()
        try:
            if channel_id is None:
                row = conn.execute("SELECT COUNT(*) AS total FROM chatty_events").fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS total FROM chatty_events WHERE channel_id = ?",
                    (int(channel_id),),
                ).fetchone()
        finally:
            conn.close()
        return int(row["total"] or 0)


def _event_json(row: Any) -> dict[str, Any]:
    """Fila de `chatty_events` -> forma del contrato."""
    return {
        "id": int(row["id"]),
        "at": float(row["at"]),
        "channel": {
            "id": int(row["channel_id"]),
            "login": str(row["channel_login"] or "") if "channel_login" in row.keys() else "",
        },
        "kind": str(row["kind"]),
        "user": {
            "login": str(row["user_login"]),
            "name": str(row["user_name"] or ""),
            "id": str(row["user_id"] or ""),
        },
        "text": str(row["text"] or ""),
        "extra": _loads(row["extra"], {}),
    }
