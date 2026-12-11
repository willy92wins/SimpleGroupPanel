"""Chat de administración del central (BRIEF v2.1 §2).

Un único chat para todos los servidores, persistido en la base del central
(`cfg.db_path`):

- `chat_messages`: id, instante, autor (Steam64 o `nexobot`), nombre visible en
  el momento de escribir, marca de bot, texto y menciones (JSON con ids);
- `chat_reads`: hasta qué `id` ha leído cada cuenta (solo avanza).

Los mensajes se guardan para siempre. El nombre del autor se congela al
escribir (`names.resolve`: nombre de DayZ, si no el de Steam, si no el id), de
forma que un cambio de nombre no reescribe la historia.

Este módulo no sabe de HTTP: la autorización, el CSRF y la auditoría viven en
`sgpanel/central/chat_routes.py`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import audit

#: Autor reservado de NexoBot (BRIEF §2).
BOT_ID = "nexobot"
BOT_NAME = "NexoBot"

#: Límites del contrato (§2).
MAX_TEXT_CHARS = 2000
MAX_MESSAGES_PER_MINUTE = 20
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
RATE_WINDOW_SECONDS = 60.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL NOT NULL,
    author      TEXT NOT NULL,
    author_name TEXT NOT NULL DEFAULT '',
    bot         INTEGER NOT NULL DEFAULT 0,
    text        TEXT NOT NULL,
    mentions    TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_at ON chat_messages(at);

CREATE TABLE IF NOT EXISTS chat_reads (
    steam64      TEXT PRIMARY KEY,
    last_read_id INTEGER NOT NULL DEFAULT 0
);
"""


def init_db(db_path: str | Path) -> None:
    """Crea las tablas del chat. Idempotente."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(SCHEMA)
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
    }


def mention_ids(text: str, participants: Iterable[tuple[str, str]]) -> list[str]:
    """Ids mencionados con `@Nombre` (BRIEF §2).

    Casa sin distinguir mayúsculas y **gana la coincidencia más larga** (los
    nombres pueden tener espacios): se prueban los nombres de más a menos
    caracteres en cada `@`. Tras el nombre no puede venir una letra, cifra o
    `_`, así `@Ana` no casa dentro de `@Anabel`.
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
    ) -> dict[str, Any]:
        """Guarda un mensaje y lo devuelve con la forma del contrato."""
        stamp = float(self._clock() if at is None else at)
        clean_mentions = sorted({str(item) for item in mentions if str(item)})
        conn = audit.connect(self.db_path)
        try:
            cursor = conn.execute(
                "INSERT INTO chat_messages (at, author, author_name, bot, text, mentions) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    stamp,
                    str(author),
                    str(author_name or ""),
                    1 if bot else 0,
                    str(text),
                    json.dumps(clean_mentions, ensure_ascii=False),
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
        }

    def mark_read(self, steam64: str, last_id: int) -> int:
        """Avanza `last_read_id`; nunca retrocede. Devuelve el valor guardado."""
        target = max(0, int(last_id))
        conn = audit.connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO chat_reads (steam64, last_read_id) VALUES (?, ?) "
                "ON CONFLICT(steam64) DO UPDATE SET "
                "last_read_id = MAX(chat_reads.last_read_id, excluded.last_read_id)",
                (str(steam64), target),
            )
            row = conn.execute(
                "SELECT last_read_id FROM chat_reads WHERE steam64 = ?", (str(steam64),)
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
    ) -> tuple[list[dict[str, Any]], bool]:
        """Página de mensajes en orden ascendente y si quedan más en esa dirección."""
        size = max(1, min(int(limit), MAX_LIMIT))
        conn = audit.connect(self.db_path)
        try:
            if after_id is not None:
                rows = conn.execute(
                    "SELECT id, at, author, author_name, bot, text, mentions "
                    "FROM chat_messages WHERE id > ? ORDER BY id ASC LIMIT ?",
                    (int(after_id), size + 1),
                ).fetchall()
                has_more = len(rows) > size
                rows = rows[:size]
            else:
                clause = "WHERE id < ?" if before_id is not None else ""
                params: tuple[Any, ...] = (int(before_id), size + 1) if before_id is not None else (size + 1,)
                rows = conn.execute(
                    "SELECT id, at, author, author_name, bot, text, mentions "
                    f"FROM chat_messages {clause} ORDER BY id DESC LIMIT ?",
                    params,
                ).fetchall()
                has_more = len(rows) > size
                rows = rows[:size]
                rows = list(reversed(rows))
        finally:
            conn.close()
        return [_message(row) for row in rows], has_more

    def latest_id(self) -> int:
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute("SELECT MAX(id) AS last FROM chat_messages").fetchone()
        finally:
            conn.close()
        return int(row["last"] or 0) if row is not None else 0

    def last_read_id(self, steam64: str) -> int:
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT last_read_id FROM chat_reads WHERE steam64 = ?", (str(steam64),)
            ).fetchone()
        finally:
            conn.close()
        return int(row["last_read_id"] or 0) if row is not None else 0

    def unread_mentions(self, steam64: str) -> dict[str, int]:
        """`{mentions, last_read_id, latest_id}` para esa cuenta (§3)."""
        account = str(steam64)
        last_read = self.last_read_id(account)
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT author, mentions FROM chat_messages WHERE id > ?", (last_read,)
            ).fetchall()
        finally:
            conn.close()
        mentions = 0
        for row in rows:
            if str(row["author"]) == account:
                continue
            try:
                ids = json.loads(row["mentions"] or "[]")
            except (TypeError, ValueError):
                continue
            if isinstance(ids, list) and account in {str(item) for item in ids}:
                mentions += 1
        return {
            "mentions": mentions,
            "last_read_id": last_read,
            "latest_id": self.latest_id(),
        }

    def recent(self, limit: int) -> list[dict[str, Any]]:
        """Últimos `limit` mensajes en orden ascendente (contexto de NexoBot)."""
        size = max(0, int(limit))
        if size == 0:
            return []
        rows, _ = self.messages(limit=min(size, MAX_LIMIT))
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
