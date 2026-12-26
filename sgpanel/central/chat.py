"""Chat de administración del central (BRIEF v2.1 §2), con dos canales.

Un chat por canal para todos los servidores, persistido en la base del central
(`cfg.db_path`):

- `chat_messages`: id, instante, autor (Steam64 o `nexobot`), nombre visible en
  el momento de escribir, marca de bot, texto, menciones (JSON con ids) y
  `channel` (`admins` o `nexobot`, por defecto `admins`);
- `chat_reads`: hasta qué `id` ha leído cada cuenta en el canal `admins` (solo
  avanza), con el esquema original `steam64 TEXT PRIMARY KEY, last_read_id`;
- `chat_channel_reads`: lo mismo para los demás canales (`nexobot`), con clave
  `(steam64, channel)`.

Canales (BRIEF §3): `admins` es el chat entre administradores (el bot nunca
responde ahí) y `nexobot` es la conversación con el bot. La columna `channel`
se añade con `ALTER TABLE` a las BD existentes y las filas antiguas se migran
de forma idempotente: los mensajes del bot y los que lo mencionan pasan a
`nexobot`, el resto se queda en `admins`. Si se vuelve al código anterior
(BRIEF-R2): `chat_messages.channel` se ignora (los INSERT nuevos toman el
valor por defecto `admins` y las lecturas no filtran por canal) y no se pierde
ningún mensaje; `chat_reads` conserva su esquema original, de modo que el
antiguo `INSERT INTO chat_reads (steam64, last_read_id) ... ON CONFLICT(steam64)
DO UPDATE` sigue funcionando y la lectura de `admins` se conserva. Las marcas
de lectura de `nexobot` viven en `chat_channel_reads`, que el código anterior
ignora (esas cuentas vuelven a tener `nexobot` sin leer, sin error). Una BD
que se hubiera quedado con el `chat_reads` de R1 (con columna `channel`) se
convierte de vuelta en `_migrate`.

Los mensajes se guardan para siempre. El nombre del autor se congela al
escribir (`names.resolve`: nombre de DayZ, si no el de Steam, si no el id), de
forma que un cambio de nombre no reescribe la historia.

Este módulo no sabe de HTTP: la autorización, el CSRF y la auditoría viven en
`sgpanel/central/chat_routes.py`.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import audit

#: Autor reservado de NexoBot (BRIEF §2).
BOT_ID = "nexobot"
BOT_NAME = "NexoBot"

#: Canales del chat (BRIEF §3).
CHANNELS = ("admins", "nexobot")
DEFAULT_CHANNEL = "admins"
BOT_CHANNEL = "nexobot"

#: Límites del contrato (§2).
MAX_TEXT_CHARS = 2000
MAX_MESSAGES_PER_MINUTE = 20
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
RATE_WINDOW_SECONDS = 60.0

#: Letras de un mensaje que enseña una búsqueda, y cuántas de ellas van antes de lo encontrado.
EXCERPT_CHARS = 240
EXCERPT_BEFORE = 60
# Lo que da forma a una línea de NexoBot, como lo lee la pantalla.
_BOT_FORMAT = re.compile(r"^#{1,6}\s+|\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`")

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL NOT NULL,
    author      TEXT NOT NULL,
    author_name TEXT NOT NULL DEFAULT '',
    bot         INTEGER NOT NULL DEFAULT 0,
    text        TEXT NOT NULL,
    mentions    TEXT NOT NULL DEFAULT '[]',
    channel     TEXT NOT NULL DEFAULT 'admins'
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_at ON chat_messages(at);

CREATE TABLE IF NOT EXISTS chat_reads (
    steam64      TEXT PRIMARY KEY,
    last_read_id INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS chat_channel_reads (
    steam64      TEXT NOT NULL,
    channel      TEXT NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (steam64, channel)
);
"""


def _channel(value: Any) -> str:
    """Canal válido (`admins` o `nexobot`); si no, `ValueError`."""
    text = str(value if value is not None else DEFAULT_CHANNEL)
    if text not in CHANNELS:
        raise ValueError(f"canal inválido: {text!r}")
    return text


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    """Migra BD anteriores a los dos canales. Idempotente (BRIEF §3).

    - `chat_messages.channel`: se añade con `ALTER TABLE` (valor por defecto
      `admins`) y se crea el índice `(channel, id)`. Los mensajes del bot y los
      que mencionan al bot pasan a `nexobot`; una segunda pasada no encuentra
      nada que mover.
    - `chat_reads`: conserva `steam64 PRIMARY KEY` para `admins`; las lecturas
      de otros canales van a `chat_channel_reads`. Si la BD se quedó con el
      esquema de R1 (columna `channel`), se convierte de vuelta: las filas
      `admins` a `chat_reads` original y las demás a `chat_channel_reads`.
    """
    if "channel" not in _columns(conn, "chat_messages"):
        conn.execute(
            "ALTER TABLE chat_messages ADD COLUMN channel TEXT NOT NULL DEFAULT 'admins'"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_messages_channel "
        "ON chat_messages(channel, id)"
    )
    rows = conn.execute(
        "SELECT id, bot, mentions FROM chat_messages WHERE channel = ?",
        (DEFAULT_CHANNEL,),
    ).fetchall()
    for row in rows:
        move = int(row["bot"] or 0) == 1
        if not move:
            try:
                ids = json.loads(row["mentions"] or "[]")
            except (TypeError, ValueError):
                ids = []
            move = isinstance(ids, list) and BOT_ID in {str(item) for item in ids}
        if move:
            conn.execute(
                "UPDATE chat_messages SET channel = ? WHERE id = ?",
                (BOT_CHANNEL, int(row["id"])),
            )
    if "channel" in _columns(conn, "chat_reads"):
        conn.execute("ALTER TABLE chat_reads RENAME TO chat_reads_r1")
        conn.execute(
            "CREATE TABLE chat_reads ("
            "steam64 TEXT PRIMARY KEY, "
            "last_read_id INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO chat_reads (steam64, last_read_id) "
            "SELECT steam64, last_read_id FROM chat_reads_r1 WHERE channel = ?",
            (DEFAULT_CHANNEL,),
        )
        conn.execute(
            "INSERT INTO chat_channel_reads (steam64, channel, last_read_id) "
            "SELECT steam64, channel, last_read_id FROM chat_reads_r1 WHERE channel != ? "
            "ON CONFLICT(steam64, channel) DO UPDATE SET "
            "last_read_id = MAX(chat_channel_reads.last_read_id, excluded.last_read_id)",
            (DEFAULT_CHANNEL,),
        )
        conn.execute("DROP TABLE chat_reads_r1")


def init_db(db_path: str | Path) -> None:
    """Crea las tablas del chat y migra a los dos canales. Idempotente."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def _message(row: Any) -> dict[str, Any]:
    """Fila de `chat_messages` -> forma del contrato (§3)."""
    try:
        mentions = json.loads(row["mentions"] or "[]")
    except (TypeError, ValueError):
        mentions = []
    if not isinstance(mentions, list):
        mentions = []
    return {
        "id": int(row["id"]),
        "at": float(row["at"]),
        "author": {
            "id": str(row["author"]),
            "name": str(row["author_name"] or ""),
            "bot": bool(row["bot"]),
        },
        "text": str(row["text"]),
        "mentions": [str(item) for item in mentions],
        "channel": str(row["channel"] or DEFAULT_CHANNEL),
    }


class _Letters(dict[int, str]):
    """Cada letra sin su tilde. Recordarlas cuesta la tercera parte que normalizar cada mensaje entero."""

    def __missing__(self, code: int) -> str:
        plain = "".join(char for char in unicodedata.normalize("NFKD", chr(code)) if not unicodedata.combining(char))
        self[code] = plain
        return plain


_LETTERS = _Letters()


def _plain(text: str) -> str:
    """Sin mayúsculas ni tildes: `camion` encuentra «Camión» y `nandu`, «Ñandú»."""
    return text.lower() if text.isascii() else text.translate(_LETTERS).casefold()


def _unformatted(text: str) -> str:
    """Lo que escribe NexoBot sin lo que le da forma: tablas, títulos, negritas y código."""
    lines = []
    for line in text.splitlines():
        if not line.strip(" |:-"):  # la raya bajo la cabecera de una tabla
            continue
        if "|" in line:
            line = " · ".join(cell.strip() for cell in line.strip(" |").split("|"))
        lines.append(_BOT_FORMAT.sub(lambda found: found[1] or found[2] or found[3] or "", line))
    return "\n".join(lines)


def _excerpt(text: str, words: list[str]) -> tuple[str, list[list[int]]]:
    """Un renglón alrededor de la primera coincidencia, y de qué letra a qué letra va cada una."""
    line = " ".join(text.split())
    letters = [_plain(char) for char in line]
    origin = [index for index, plain in enumerate(letters) for _ in plain]
    searched = "".join(letters)
    found = set()
    for word in words:
        start = searched.find(word)
        while start >= 0:
            found.update(range(origin[start], origin[start + len(word) - 1] + 1))
            start = searched.find(word, start + 1)
    runs: list[list[int]] = []
    for index, plain in enumerate(letters):
        joined = bool(runs) and runs[-1][1] == index
        if index in found and not joined:
            runs.append([index, index + 1])
        elif joined and (index in found or not plain):  # una tilde suelta va con su letra
            runs[-1][1] = index + 1
    begin, end = 0, len(line)
    if end > EXCERPT_CHARS:
        first, after = runs[0] if runs else (0, 0)
        begin = max(0, min(max(first - EXCERPT_BEFORE, after - EXCERPT_CHARS), first, end - EXCERPT_CHARS))
        if begin:  # por una palabra entera, si la hay antes de lo encontrado
            begin = min(line.find(" ", begin) + 1 or first, first)
        cut = max(begin + EXCERPT_CHARS, after)
        if cut < end:
            space = line.rfind(" ", after, cut + 1)
            end = space if space > begin else cut
    shift = begin - bool(begin)
    marks = [[max(start, begin) - shift, min(stop, end) - shift] for start, stop in runs if start < end and stop > begin]
    return "…" * bool(begin) + line[begin:end] + "…" * (end < len(line)), marks


def mention_ids(text: str, participants: Iterable[tuple[str, str]]) -> list[str]:
    """Ids mencionados con `@Nombre` (BRIEF §2).

    Casa sin distinguir mayúsculas y **gana la coincidencia más larga** (los
    nombres pueden tener espacios): se prueban los nombres de más a menos
    caracteres en cada `@`. Ni antes de la arroba ni después del nombre puede
    haber letra, cifra o `_`: `@Ana` no casa en `hola@Ana.es` ni en `@Anabel`.
    """
    candidates = sorted(
        ((str(pid), str(name).strip()) for pid, name in participants if str(name).strip()),
        key=lambda item: len(item[1]),
        reverse=True,
    )
    if not candidates:
        return []
    lowered = str(text or "").lower()
    found: list[str] = []
    index = 0
    while True:
        mark = lowered.find("@", index)
        if mark < 0:
            break
        if mark and (lowered[mark - 1].isalnum() or lowered[mark - 1] == "_"):
            index = mark + 1
            continue
        rest = lowered[mark + 1 :]
        matched = False
        for pid, name in candidates:
            needle = name.lower()
            if not rest.startswith(needle):
                continue
            tail = rest[len(needle) :]
            if tail and (tail[0].isalnum() or tail[0] == "_"):
                continue
            if pid not in found:
                found.append(pid)
            index = mark + 1 + len(needle)
            matched = True
            break
        if not matched:
            index = mark + 1
    return found


class ChatStore:
    """Mensajes y lecturas del chat, con el límite de frecuencia en memoria."""

    def __init__(self, db_path: str | Path, *, clock: Callable[[], float] | None = None) -> None:
        self.db_path = Path(db_path)
        self._clock = clock if clock is not None else time.time
        self._lock = threading.Lock()
        self._sends: dict[str, deque[float]] = {}
        init_db(self.db_path)

    # -- escritura --------------------------------------------------------
    def add(
        self,
        *,
        author: str,
        text: str,
        author_name: str = "",
        mentions: Iterable[str] = (),
        bot: bool = False,
        at: float | None = None,
        channel: str = DEFAULT_CHANNEL,
    ) -> dict[str, Any]:
        """Guarda un mensaje y lo devuelve con la forma del contrato."""
        target_channel = _channel(channel)
        stamp = float(self._clock() if at is None else at)
        clean_mentions = sorted({str(item) for item in mentions if str(item)})
        conn = audit.connect(self.db_path)
        try:
            cursor = conn.execute(
                "INSERT INTO chat_messages "
                "(at, author, author_name, bot, text, mentions, channel) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    stamp,
                    str(author),
                    str(author_name or ""),
                    1 if bot else 0,
                    str(text),
                    json.dumps(clean_mentions, ensure_ascii=False),
                    target_channel,
                ),
            )
            conn.commit()
            message_id = int(cursor.lastrowid or 0)
        finally:
            conn.close()
        return {
            "id": message_id,
            "at": stamp,
            "author": {"id": str(author), "name": str(author_name or ""), "bot": bool(bot)},
            "text": str(text),
            "mentions": clean_mentions,
            "channel": target_channel,
        }

    def mark_read(
        self, steam64: str, last_id: int, channel: str = DEFAULT_CHANNEL
    ) -> int:
        """Avanza `last_read_id` en ese canal; nunca retrocede.

        `admins` se guarda en `chat_reads` (esquema original, compatible con
        la vuelta atrás); el resto de canales en `chat_channel_reads`.
        """
        target_channel = _channel(channel)
        target = max(0, int(last_id))
        conn = audit.connect(self.db_path)
        try:
            if target_channel == DEFAULT_CHANNEL:
                conn.execute(
                    "INSERT INTO chat_reads (steam64, last_read_id) VALUES (?, ?) "
                    "ON CONFLICT(steam64) DO UPDATE SET "
                    "last_read_id = MAX(chat_reads.last_read_id, excluded.last_read_id)",
                    (str(steam64), target),
                )
                row = conn.execute(
                    "SELECT last_read_id FROM chat_reads WHERE steam64 = ?",
                    (str(steam64),),
                ).fetchone()
            else:
                conn.execute(
                    "INSERT INTO chat_channel_reads (steam64, channel, last_read_id) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(steam64, channel) DO UPDATE SET "
                    "last_read_id = MAX(chat_channel_reads.last_read_id, excluded.last_read_id)",
                    (str(steam64), target_channel, target),
                )
                row = conn.execute(
                    "SELECT last_read_id FROM chat_channel_reads "
                    "WHERE steam64 = ? AND channel = ?",
                    (str(steam64), target_channel),
                ).fetchone()
            conn.commit()
        finally:
            conn.close()
        return int(row["last_read_id"] if row is not None else target)

    # -- lectura ----------------------------------------------------------
    def messages(
        self,
        *,
        after_id: int | None = None,
        before_id: int | None = None,
        limit: int = DEFAULT_LIMIT,
        channel: str = DEFAULT_CHANNEL,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Página de mensajes del canal en orden ascendente y si quedan más."""
        target_channel = _channel(channel)
        size = max(1, min(int(limit), MAX_LIMIT))
        fields = "id, at, author, author_name, bot, text, mentions, channel"
        conn = audit.connect(self.db_path)
        try:
            if after_id is not None:
                rows = conn.execute(
                    f"SELECT {fields} FROM chat_messages "
                    "WHERE channel = ? AND id > ? ORDER BY id ASC LIMIT ?",
                    (target_channel, int(after_id), size + 1),
                ).fetchall()
                has_more = len(rows) > size
                rows = rows[:size]
            else:
                if before_id is not None:
                    rows = conn.execute(
                        f"SELECT {fields} FROM chat_messages "
                        "WHERE channel = ? AND id < ? ORDER BY id DESC LIMIT ?",
                        (target_channel, int(before_id), size + 1),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT {fields} FROM chat_messages "
                        "WHERE channel = ? ORDER BY id DESC LIMIT ?",
                        (target_channel, size + 1),
                    ).fetchall()
                has_more = len(rows) > size
                rows = rows[:size]
                rows = list(reversed(rows))
        finally:
            conn.close()
        return [_message(row) for row in rows], has_more

    def search(
        self,
        query: str,
        *,
        channels: Iterable[str] = CHANNELS,
        before_id: int | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Mensajes con todas las palabras en el texto o en el nombre de su autor, del más nuevo al más viejo, y si quedan más."""
        words = list(dict.fromkeys(_plain(query).split()))
        if not words:
            return [], False
        wanted = [_channel(channel) for channel in channels]
        size = max(1, min(int(limit), MAX_LIMIT))

        def has_words(name: str, text: str) -> bool:
            name, text = _plain(name), _plain(text)
            return all(word in text or word in name for word in words)

        conn = audit.connect(self.db_path)
        try:
            conn.create_function("sgpanel_has_words", 2, has_words)
            rows = conn.execute(
                "SELECT id, at, author, author_name, bot, text, mentions, channel FROM chat_messages "
                f"WHERE channel IN ({', '.join('?' * len(wanted))}) AND id < coalesce(?, 9223372036854775807) "
                "AND sgpanel_has_words(author_name, text) ORDER BY id DESC LIMIT ?",
                (*wanted, before_id, size + 1),
            ).fetchall()
        finally:
            conn.close()
        found = []
        for row in rows[:size]:
            message = _message(row)
            text = message.pop("text")
            del message["mentions"]
            message["excerpt"], message["marks"] = _excerpt(_unformatted(text) if message["author"]["bot"] else text, words)
            found.append(message)
        return found, len(rows) > size

    def latest_id(self, channel: str | None = None) -> int:
        """Último `id` del canal (o de todos los canales si `channel` es None)."""
        conn = audit.connect(self.db_path)
        try:
            if channel is None:
                row = conn.execute("SELECT MAX(id) AS last FROM chat_messages").fetchone()
            else:
                row = conn.execute(
                    "SELECT MAX(id) AS last FROM chat_messages WHERE channel = ?",
                    (_channel(channel),),
                ).fetchone()
        finally:
            conn.close()
        return int(row["last"] or 0) if row is not None else 0

    def last_read_id(self, steam64: str, channel: str = DEFAULT_CHANNEL) -> int:
        target_channel = _channel(channel)
        conn = audit.connect(self.db_path)
        try:
            if target_channel == DEFAULT_CHANNEL:
                row = conn.execute(
                    "SELECT last_read_id FROM chat_reads WHERE steam64 = ?",
                    (str(steam64),),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT last_read_id FROM chat_channel_reads "
                    "WHERE steam64 = ? AND channel = ?",
                    (str(steam64), target_channel),
                ).fetchone()
        finally:
            conn.close()
        return int(row["last_read_id"] or 0) if row is not None else 0

    def unread_mentions(self, steam64: str) -> dict[str, Any]:
        """`{mentions, last_read_id, latest_id, unread}` para esa cuenta (§3).

        `mentions`, `last_read_id` y `latest_id` conservan su forma anterior y
        miran el canal `admins` (y el último id global). `unread` añade los
        mensajes sin leer de cada canal (`admins`/`nexobot`): posteriores a la
        última lectura de ese canal y escritos por otra cuenta.
        """
        account = str(steam64)
        read = {name: self.last_read_id(account, name) for name in CHANNELS}
        conn = audit.connect(self.db_path)
        try:
            # `mentions` es una lista de ids en JSON: con sus comillas, el de esta cuenta se encuentra sin leerla.
            counts = {
                name: conn.execute(
                    "SELECT COUNT(*) AS unread, SUM(instr(mentions, ?) > 0) AS mentions FROM chat_messages "
                    "WHERE channel = ? AND id > ? AND author != ?",
                    (json.dumps(account), name, last_read, account),
                ).fetchone()
                for name, last_read in read.items()
            }
        finally:
            conn.close()
        return {
            "mentions": int(counts[DEFAULT_CHANNEL]["mentions"] or 0),
            "last_read_id": read[DEFAULT_CHANNEL],
            "latest_id": self.latest_id(),
            "unread": {name: int(row["unread"]) for name, row in counts.items()},
        }

    def recent(self, limit: int, channel: str = DEFAULT_CHANNEL) -> list[dict[str, Any]]:
        """Últimos `limit` mensajes del canal en orden ascendente (contexto del bot)."""
        size = max(0, int(limit))
        if size == 0:
            return []
        rows, _ = self.messages(limit=min(size, MAX_LIMIT), channel=channel)
        return rows

    # -- límite de frecuencia ---------------------------------------------
    def allow(self, account: str, now: float | None = None) -> bool:
        """¿Puede escribir ahora? 20 mensajes por minuto y cuenta (BRIEF §2)."""
        moment = float(self._clock() if now is None else now)
        key = str(account)
        with self._lock:
            window = self._sends.setdefault(key, deque())
            while window and moment - window[0] >= RATE_WINDOW_SECONDS:
                window.popleft()
            if len(window) >= MAX_MESSAGES_PER_MINUTE:
                return False
            window.append(moment)
            return True


def count_messages(db_path: str | Path) -> int:
    """Total de mensajes guardados (tests y diagnóstico)."""
    conn = audit.connect(db_path)
    try:
        row = conn.execute("SELECT COUNT(*) AS total FROM chat_messages").fetchone()
        return int(row["total"] or 0) if row is not None else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()
