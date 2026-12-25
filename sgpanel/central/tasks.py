"""Tareas por servidor (kanban) del modo central (Panel 2.0).

Persistido en la base del central (`cfg.db_path`), con una tabla por concepto:

- `tasks`: tareas de un servidor, con su columna fija, posición dentro de la
  columna, etiqueta opcional, asignado opcional (`assignee`, vacío = sin
  asignar) y autor congelado al crear (`created_by` + `created_by_name`, como
  en el chat);
- `task_comments`: comentarios de cada tarea, con su autor congelado y la
  lista JSON `mentions` de Steam64 mencionados con `@Nombre` (NULL si los
  escribió una versión que no analizaba menciones);
- `task_attachments`: capturas (PNG, JPEG o WebP) como BLOB, colgando de un
  comentario y de su tarea para poder borrarlas en cascada;
- `task_mention_alerts`: un aviso por comentario y mencionado (salvo el autor),
  con su marca de lectura por cuenta.

Las columnas y etiquetas son un catálogo cerrado. La posición la calcula y la
mantiene el servidor: al crear se va al final de la columna y al mover se
renumera la columna destino.

Este módulo no sabe de HTTP: la autorización, el CSRF, el límite de peticiones
por usuario y la auditoría viven en `sgpanel/central/tasks_routes.py`.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .. import audit

#: Id reservado del tablero «Panel»: tareas generales, sin servidor. Empieza
#: por `_` para no parecerse a un id de servidor; `central/config.py` rechaza
#: un servidor con este id, así que sus tareas nunca se mezclan con las de uno.
PANEL_BOARD_ID = "_panel"

#: Columnas fijas, en el orden del tablero.
COLUMNS: tuple[tuple[str, str], ...] = (
    ("pendiente", "Pendiente"),
    ("en_curso", "En curso"),
    ("en_pruebas", "En pruebas"),
    ("hecho", "Hecho"),
)
COLUMN_IDS: tuple[str, ...] = tuple(column_id for column_id, _label in COLUMNS)

#: Etiquetas fijas (opcional, una por tarea).
LABELS: tuple[tuple[str, str], ...] = (
    ("bug", "Bug"),
    ("evento", "Evento"),
    ("revision", "Revisión"),
    ("config", "Config"),
    ("otro", "Otro"),
)
LABEL_IDS: tuple[str, ...] = tuple(label_id for label_id, _label in LABELS)

#: Límites del contrato.
MAX_TITLE_CHARS = 120
MAX_BODY_CHARS = 4000
MAX_COMMENT_CHARS = 2000
MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024
MAX_ATTACHMENTS = 4
#: Longitud máxima en base64 de un adjunto de 2 MiB (`ceil(n / 3) * 4`).
MAX_ATTACHMENT_B64_CHARS = 4 * ((MAX_ATTACHMENT_BYTES + 2) // 3)
#: Mayor entero que SQLite guarda en una columna INTEGER (64 bits con signo).
MAX_RECORD_ID = 2**63 - 1

#: Límite de escrituras por minuto y usuario (crear, editar, mover, comentar).
MAX_WRITES_PER_MINUTE = 20
RATE_WINDOW_SECONDS = 60.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id       TEXT NOT NULL,
    title           TEXT NOT NULL,
    body            TEXT NOT NULL DEFAULT '',
    label           TEXT,
    column_id       TEXT NOT NULL DEFAULT 'pendiente',
    position        INTEGER NOT NULL DEFAULT 0,
    created_by      TEXT NOT NULL,
    created_by_name TEXT NOT NULL DEFAULT '',
    assignee        TEXT NOT NULL DEFAULT '',
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_server
    ON tasks(server_id, column_id, position);
CREATE INDEX IF NOT EXISTS idx_tasks_assignee
    ON tasks(server_id, assignee);

CREATE TABLE IF NOT EXISTS task_comments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL,
    author      TEXT NOT NULL,
    author_name TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    mentions    TEXT DEFAULT NULL,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_comments_task ON task_comments(task_id, id);

CREATE TABLE IF NOT EXISTS task_mention_alerts (
    comment_id INTEGER NOT NULL,
    steam64    TEXT NOT NULL,
    server_id  TEXT NOT NULL,
    task_id    INTEGER NOT NULL,
    created_at REAL NOT NULL,
    read_at    REAL,
    PRIMARY KEY (comment_id, steam64)
);
CREATE INDEX IF NOT EXISTS idx_task_mention_alerts_unread
    ON task_mention_alerts(steam64, read_at);

CREATE TABLE IF NOT EXISTS task_attachments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL,
    comment_id INTEGER NOT NULL,
    mime       TEXT NOT NULL,
    size       INTEGER NOT NULL,
    data       BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_attachments_comment
    ON task_attachments(comment_id);
CREATE INDEX IF NOT EXISTS idx_task_attachments_task
    ON task_attachments(task_id);
"""


class TaskValidationError(ValueError):
    """Validación del contrato: las rutas lo convierten en un 422."""


def init_db(db_path: str | Path) -> None:
    """Crea las tablas de tareas. Idempotente (como `chat.init_db`).

    En una base anterior a la asignación añade `tasks.assignee` antes de
    ejecutar el esquema (que ya crea el índice sobre esa columna). En una base
    anterior a las menciones añade `task_comments.mentions`; las alertas viven
    en la tabla nueva `task_mention_alerts`, que el código antiguo ignora.
    """
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        if columns and "assignee" not in columns:
            conn.execute(
                "ALTER TABLE tasks ADD COLUMN assignee TEXT NOT NULL DEFAULT ''"
            )
        comment_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(task_comments)")
        }
        if comment_columns and "mentions" not in comment_columns:
            conn.execute("ALTER TABLE task_comments ADD COLUMN mentions TEXT DEFAULT NULL")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


# -- validación ---------------------------------------------------------------


def validate_title(value: Any) -> str:
    """Título: texto obligatorio de 1 a 120 caracteres tras `strip`."""
    if not isinstance(value, str):
        raise TaskValidationError("el título es obligatorio")
    title = value.strip()
    if not title:
        raise TaskValidationError("el título no puede estar vacío")
    if len(title) > MAX_TITLE_CHARS:
        raise TaskValidationError(f"el título supera {MAX_TITLE_CHARS} caracteres")
    return title


def validate_body(value: Any) -> str:
    """Descripción: texto opcional de 0 a 4000 caracteres tras `strip`."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TaskValidationError("la descripción debe ser texto")
    body = value.strip()
    if len(body) > MAX_BODY_CHARS:
        raise TaskValidationError(f"la descripción supera {MAX_BODY_CHARS} caracteres")
    return body


def validate_label(value: Any) -> str | None:
    """Etiqueta: `None` o una de las del catálogo fijo."""
    if value is None:
        return None
    if not isinstance(value, str) or value not in LABEL_IDS:
        raise TaskValidationError("etiqueta desconocida")
    return value


def validate_column(value: Any, *, default: str | None = None) -> str:
    """Columna: una de las fijas (o la por defecto si llega `None`)."""
    if value is None and default is not None:
        return default
    if not isinstance(value, str) or value not in COLUMN_IDS:
        raise TaskValidationError("columna desconocida")
    return value


def validate_comment_text(value: Any) -> str:
    """Texto de comentario: de 0 a 2000 caracteres tras `strip`."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TaskValidationError("el comentario debe ser texto")
    text = value.strip()
    if len(text) > MAX_COMMENT_CHARS:
        raise TaskValidationError(f"el comentario supera {MAX_COMMENT_CHARS} caracteres")
    return text


#: Steam64 de 17 dígitos ASCII (sin espacios ni dígitos de otros alfabetos).
STEAM64_RE = re.compile(r"[0-9]{17}")


def validate_assignee(
    value: Any,
    *,
    current: str = "",
    assignables: set[str] | frozenset[str] | None = None,
) -> str:
    """Asignado: `""`/`None` = sin asignar; si no, un Steam64 asignable.

    Mantener el mismo asignado que ya tenía la tarea siempre vale, aunque esa
    cuenta haya perdido el acceso.
    """
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or STEAM64_RE.fullmatch(value) is None:
        raise TaskValidationError("Steam64 inválido")
    if current and value == current:
        return current
    if assignables is not None and value not in assignables:
        raise TaskValidationError("No se puede asignar a esa cuenta")
    return value


def sniff_image(data: bytes) -> str | None:
    """Tipo MIME por los bytes mágicos (PNG, JPEG o WebP); si no, `None`."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_attachments(raw: Any) -> list[tuple[bytes, str]]:
    """Valida y decodifica los adjuntos de un comentario.

    Ignora el `mime` que mande el cliente: el tipo se detecta por los bytes
    mágicos. Devuelve `[(bytes, mime), …]`.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TaskValidationError("attachments debe ser una lista")
    if len(raw) > MAX_ATTACHMENTS:
        raise TaskValidationError(f"como mucho {MAX_ATTACHMENTS} adjuntos por comentario")
    out: list[tuple[bytes, str]] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("data"), str):
            raise TaskValidationError("adjunto inválido")
        encoded = item["data"]
        if len(encoded) > MAX_ATTACHMENT_B64_CHARS:
            raise TaskValidationError("adjunto demasiado grande (máximo 2 MiB)")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise TaskValidationError("adjunto no es base64 válido") from None
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise TaskValidationError("adjunto demasiado grande (máximo 2 MiB)")
        mime = sniff_image(data)
        if mime is None:
            raise TaskValidationError("adjunto no es una imagen PNG, JPEG o WebP")
        out.append((data, mime))
    return out


def _checked_attachments(attachments: Iterable[tuple[bytes, str]] | None) -> list[tuple[bytes, str]]:
    """Comprueba los pares ya decodificados también en llamadas directas al almacén."""
    clean = []
    for item in attachments or ():
        if len(clean) >= MAX_ATTACHMENTS:
            raise TaskValidationError(f"como mucho {MAX_ATTACHMENTS} adjuntos por comentario")
        if not isinstance(item, tuple) or len(item) != 2:
            raise TaskValidationError("adjunto inválido")
        data, mime = item
        if not isinstance(data, (bytes, bytearray)) or not isinstance(mime, str):
            raise TaskValidationError("adjunto inválido")
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise TaskValidationError("adjunto demasiado grande (máximo 2 MiB)")
        if sniff_image(data) != mime:
            raise TaskValidationError("adjunto no es una imagen PNG, JPEG o WebP")
        clean.append((bytes(data), mime))
    return clean


# -- filas -> contrato --------------------------------------------------------


def _record_id(value: Any) -> int | None:
    """Id de fila SQLite: entero en `1..MAX_RECORD_ID`; si no, `None`."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 1 or value > MAX_RECORD_ID:
        return None
    return value


def _can_delete_task(viewer: tuple[str, bool, bool] | None) -> bool:
    """Borrar una tarea: un dueño o cualquiera con `tasks.edit`, sea o no su autor."""
    if viewer is None:
        return False
    _account, is_owner, can_edit = viewer
    return bool(is_owner) or bool(can_edit)


def _can_delete(owner: Any, viewer: tuple[str, bool, bool] | None) -> bool:
    if viewer is None:
        return False
    account, is_owner, can_edit = viewer
    if is_owner:
        return True
    return bool(can_edit) and str(account) == str(owner)


def _assignee(
    raw: Any,
    directory: dict[str, dict[str, Any]] | None,
    assignables: set[str] | frozenset[str] | None,
) -> dict[str, Any] | None:
    steam64 = str(raw or "")
    if not steam64:
        return None
    info = (directory or {}).get(steam64) or {}
    assignable = assignables is None or steam64 in assignables
    if assignables is None and directory is not None:
        assignable = steam64 in directory
    return {
        "steam64": steam64,
        "name": str(info.get("name") or steam64),
        "avatar_url": str(info.get("avatar_url") or ""),
        "assignable": bool(assignable),
    }


def _task(
    row: Any,
    comment_count: int,
    attachment_count: int,
    viewer: tuple[str, bool, bool] | None,
    directory: dict[str, dict[str, Any]] | None = None,
    assignables: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "title": str(row["title"]),
        "body": str(row["body"]),
        "label": row["label"],
        "column": str(row["column_id"]),
        "position": int(row["position"]),
        "assignee": _assignee(row["assignee"], directory, assignables),
        "created_by": {
            "steam64": str(row["created_by"]),
            "name": str(row["created_by_name"] or ""),
        },
        "created_at": int(row["created_at"]),
        "updated_at": int(row["updated_at"]),
        "comment_count": int(comment_count),
        "attachment_count": int(attachment_count),
        "can_delete": _can_delete_task(viewer),
    }


def _attachment(row: Any, server_id: str) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "mime": str(row["mime"]),
        "size": int(row["size"]),
        "url": f"/api/servers/{server_id}/tasks/attachments/{int(row['id'])}",
    }


def _insert_comment(
    conn: Any,
    server_id: str,
    task_id: int,
    *,
    author: str,
    author_name: str,
    stamp: int,
    attachments: list[tuple[bytes, str]],
    text: str = "",
    mentions: Sequence[str] = (),
) -> tuple[int, list[dict[str, Any]]]:
    """Inserta el comentario y sus imágenes en la transacción de quien llama."""
    cursor = conn.execute(
        "INSERT INTO task_comments "
        "(task_id, author, author_name, text, mentions, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (task_id, str(author), str(author_name or ""), text, json.dumps(mentions), stamp),
    )
    comment_id = int(cursor.lastrowid or 0)
    stored = []
    for data, mime in attachments:
        cursor = conn.execute(
            "INSERT INTO task_attachments (task_id, comment_id, mime, size, data) "
            "VALUES (?, ?, ?, ?, ?)",
            (task_id, comment_id, mime, len(data), data),
        )
        stored.append(_attachment({"id": cursor.lastrowid, "mime": mime, "size": len(data)}, server_id))
    return comment_id, stored


def _comment_mentions(row: Any) -> list[str] | None:
    """NULL conserva el resaltado por nombre. Una lista vacía es un análisis sin menciones."""
    try:
        if row["mentions"] is None:
            return None
        raw = json.loads(row["mentions"])
    except (IndexError, KeyError, TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if str(item)]


def _comment(
    row: Any,
    attachments: list[dict[str, Any]],
    viewer: tuple[str, bool, bool] | None,
    directory: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    author = str(row["author"])
    info = (directory or {}).get(author) or {}
    return {
        "id": int(row["id"]),
        "author": {
            "steam64": author,
            "name": str(row["author_name"] or "").strip() or str(info.get("name") or author),
            "avatar_url": str(info.get("avatar_url") or ""),
        },
        "text": str(row["text"]),
        "mentions": _comment_mentions(row),
        "created_at": int(row["created_at"]),
        "attachments": attachments,
        "can_delete": _can_delete(row["author"], viewer),
    }


_TASK_SELECT = """
SELECT t.id, t.title, t.body, t.label, t.column_id, t.position,
       t.assignee, t.created_by, t.created_by_name, t.created_at, t.updated_at,
       (SELECT COUNT(*) FROM task_comments c WHERE c.task_id = t.id) AS comment_count,
       (SELECT COUNT(*) FROM task_attachments a WHERE a.task_id = t.id) AS attachment_count
FROM tasks t
"""

_TASK_ORDER = """
ORDER BY CASE t.column_id
             WHEN 'pendiente' THEN 0
             WHEN 'en_curso' THEN 1
             WHEN 'en_pruebas' THEN 2
             WHEN 'hecho' THEN 3
             ELSE 4
         END,
         t.position ASC,
         t.id ASC
"""


class TaskStore:
    """Tareas, comentarios y adjuntos del central, con el límite en memoria."""

    def __init__(self, db_path: str | Path, *, clock: Callable[[], float] | None = None) -> None:
        self.db_path = Path(db_path)
        self._clock = clock if clock is not None else time.time
        self._lock = threading.Lock()
        self._writes: dict[str, deque[float]] = {}
        init_db(self.db_path)

    def _stamp(self, at: float | None = None) -> int:
        return int(float(self._clock() if at is None else at))

    # -- lectura ----------------------------------------------------------

    def list_tasks(
        self,
        server_id: str,
        viewer: tuple[str, bool, bool] | None = None,
        *,
        assignee: str | None = None,
        directory: dict[str, dict[str, Any]] | None = None,
        assignables: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Tareas del servidor, ordenadas por columna y `position`.

        `assignee="none"` filtra las sin asignar; cualquier otro valor filtra
        por ese Steam64; `None` las devuelve todas.
        """
        clauses = ["t.server_id = ?"]
        params: list[Any] = [str(server_id)]
        if assignee is not None:
            if assignee == "none":
                clauses.append("t.assignee = ''")
            else:
                clauses.append("t.assignee = ?")
                params.append(str(assignee))
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                _TASK_SELECT + " WHERE " + " AND ".join(clauses) + " " + _TASK_ORDER,
                tuple(params),
            ).fetchall()
        finally:
            conn.close()
        return [
            _task(
                row,
                row["comment_count"],
                row["attachment_count"],
                viewer,
                directory,
                assignables,
            )
            for row in rows
        ]

    def get_task(
        self,
        server_id: str,
        task_id: int,
        viewer: tuple[str, bool, bool] | None = None,
        *,
        directory: dict[str, dict[str, Any]] | None = None,
        assignables: set[str] | frozenset[str] | None = None,
    ) -> dict[str, Any] | None:
        rid = _record_id(task_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                _TASK_SELECT + " WHERE t.server_id = ? AND t.id = ?",
                (str(server_id), rid),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return _task(
            row,
            row["comment_count"],
            row["attachment_count"],
            viewer,
            directory,
            assignables,
        )

    def task_detail(
        self,
        server_id: str,
        task_id: int,
        viewer: tuple[str, bool, bool] | None = None,
        *,
        directory: dict[str, dict[str, Any]] | None = None,
        assignables: set[str] | frozenset[str] | None = None,
    ) -> dict[str, Any] | None:
        """`{"task": Task, "comments": [Comment…]}` con comentarios por antigüedad."""
        rid = _record_id(task_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                _TASK_SELECT + " WHERE t.server_id = ? AND t.id = ?",
                (str(server_id), rid),
            ).fetchone()
            if row is None:
                return None
            task = _task(
                row,
                row["comment_count"],
                row["attachment_count"],
                viewer,
                directory,
                assignables,
            )
            comment_rows = conn.execute(
                "SELECT id, author, author_name, text, mentions, created_at "
                "FROM task_comments WHERE task_id = ? ORDER BY created_at ASC, id ASC",
                (rid,),
            ).fetchall()
            comments: list[dict[str, Any]] = []
            for comment_row in comment_rows:
                attachment_rows = conn.execute(
                    "SELECT id, mime, size FROM task_attachments "
                    "WHERE comment_id = ? ORDER BY id ASC",
                    (int(comment_row["id"]),),
                ).fetchall()
                comments.append(
                    _comment(
                        comment_row,
                        [_attachment(item, str(server_id)) for item in attachment_rows],
                        viewer,
                        directory,
                    )
                )
        finally:
            conn.close()
        return {"task": task, "comments": comments}

    def get_attachment(self, server_id: str, attachment_id: int) -> dict[str, Any] | None:
        """Adjunto de ese servidor; uno de otro servidor es `None` (404)."""
        aid = _record_id(attachment_id)
        if aid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT a.id, a.mime, a.size, a.data "
                "FROM task_attachments a JOIN tasks t ON t.id = a.task_id "
                "WHERE a.id = ? AND t.server_id = ?",
                (aid, str(server_id)),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "mime": str(row["mime"]),
            "size": int(row["size"]),
            "data": bytes(row["data"]),
        }

    def comment_row(
        self, server_id: str, task_id: int, comment_id: int
    ) -> dict[str, Any] | None:
        """Fila mínima del comentario (para comprobar autor y borrar)."""
        tid = _record_id(task_id)
        cid = _record_id(comment_id)
        if tid is None or cid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT c.id, c.task_id, c.author, c.author_name "
                "FROM task_comments c JOIN tasks t ON t.id = c.task_id "
                "WHERE c.id = ? AND c.task_id = ? AND t.server_id = ?",
                (cid, tid, str(server_id)),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "task_id": int(row["task_id"]),
            "author": str(row["author"]),
            "author_name": str(row["author_name"] or ""),
        }

    def unread_mentions(self, steam64: str) -> list[dict[str, Any]]:
        """Alertas sin leer de esa cuenta, más recientes primero.

        Cada fila trae ya el título de la tarea y el autor/texto del
        comentario; el filtrado por tablero vivo y la forma del contrato son
        cosa de las rutas.
        """
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT a.comment_id, a.server_id, a.task_id, a.created_at, "
                "t.title AS task_title, c.author AS author, "
                "c.author_name AS author_name, c.text AS text "
                "FROM task_mention_alerts a "
                "JOIN tasks t ON t.id = a.task_id "
                "JOIN task_comments c ON c.id = a.comment_id "
                "WHERE a.steam64 = ? AND a.read_at IS NULL "
                "ORDER BY a.created_at DESC, a.comment_id DESC",
                (str(steam64),),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "comment_id": int(row["comment_id"]),
                "server_id": str(row["server_id"]),
                "task_id": int(row["task_id"]),
                "task_title": str(row["task_title"]),
                "author": str(row["author"]),
                "author_name": str(row["author_name"] or ""),
                "text": str(row["text"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # -- escritura --------------------------------------------------------

    def _renumber(self, conn: Any, server_id: str, column: str) -> None:
        rows = conn.execute(
            "SELECT id FROM tasks WHERE server_id = ? AND column_id = ? "
            "ORDER BY position ASC, id ASC",
            (str(server_id), str(column)),
        ).fetchall()
        for index, row in enumerate(rows):
            conn.execute(
                "UPDATE tasks SET position = ? "
                "WHERE id = ? AND server_id = ? AND column_id = ?",
                (index, int(row["id"]), str(server_id), str(column)),
            )

    def create_task(
        self,
        server_id: str,
        *,
        title: Any,
        body: Any = "",
        label: Any = None,
        column: Any = None,
        assignee: Any = "",
        assignables: set[str] | frozenset[str] | None = None,
        author: str,
        author_name: str = "",
        attachments: list[tuple[bytes, str]] | None = None,
        viewer: tuple[str, bool, bool] | None = None,
        directory: dict[str, dict[str, Any]] | None = None,
        at: float | None = None,
    ) -> dict[str, Any]:
        """Crea una tarea al final de su columna (por defecto `pendiente`)."""
        clean_title = validate_title(title)
        clean_body = validate_body(body)
        clean_label = validate_label(label)
        clean_column = validate_column(column, default="pendiente")
        clean_assignee = validate_assignee(assignee, assignables=assignables)
        attachments = _checked_attachments(attachments)
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS next FROM tasks "
                "WHERE server_id = ? AND column_id = ?",
                (str(server_id), clean_column),
            ).fetchone()
            position = int(row["next"] if row is not None else 0)
            cursor = conn.execute(
                "INSERT INTO tasks (server_id, title, body, label, column_id, position, "
                "assignee, created_by, created_by_name, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(server_id),
                    clean_title,
                    clean_body,
                    clean_label,
                    clean_column,
                    position,
                    clean_assignee,
                    str(author),
                    str(author_name or author),
                    stamp,
                    stamp,
                ),
            )
            task_id = int(cursor.lastrowid or 0)
            if attachments:
                _insert_comment(
                    conn, server_id, task_id, author=author, author_name=author_name,
                    stamp=stamp, attachments=attachments,
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        created = self.get_task(
            server_id,
            task_id,
            viewer,
            directory=directory,
            assignables=assignables,
        )
        assert created is not None  # recién insertada
        return created

    def update_task(
        self,
        server_id: str,
        task_id: int,
        *,
        changes: dict[str, Any],
        attachments: list[tuple[bytes, str]] | None = None,
        author: str = "",
        author_name: str = "",
        assignables: set[str] | frozenset[str] | None = None,
        viewer: tuple[str, bool, bool] | None = None,
        directory: dict[str, dict[str, Any]] | None = None,
        at: float | None = None,
    ) -> dict[str, Any] | None:
        """Edita la tarea y añade capturas sin sustituir las anteriores."""
        attachments = _checked_attachments(attachments)
        if attachments and not author:
            raise TaskValidationError("falta el autor de las imágenes")
        clean: dict[str, Any] = {}
        if "title" in changes:
            clean["title"] = validate_title(changes.get("title"))
        if "body" in changes:
            clean["body"] = validate_body(changes.get("body"))
        if "label" in changes:
            clean["label"] = validate_label(changes.get("label"))
        if "assignee" in changes:
            # El formato se valida antes de abrir la transacción; la regla de
            # «mantener el actual» necesita leer la fila dentro de ella.
            value = changes.get("assignee")
            if value not in (None, "") and (
                not isinstance(value, str) or STEAM64_RE.fullmatch(value) is None
            ):
                raise TaskValidationError("Steam64 inválido")
        rid = _record_id(task_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, assignee FROM tasks WHERE server_id = ? AND id = ?",
                (str(server_id), rid),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            if "assignee" in changes:
                clean["assignee"] = validate_assignee(
                    changes.get("assignee"),
                    current=str(row["assignee"] or ""),
                    assignables=assignables,
                )
            stamp = self._stamp(at)
            if clean or attachments:
                clean["updated_at"] = stamp
                assignments = ", ".join(f"{name} = ?" for name in clean)
                params = [clean[name] for name in clean]
                params.extend([rid, str(server_id)])
                conn.execute(
                    f"UPDATE tasks SET {assignments} "
                    "WHERE id = ? AND server_id = ?",
                    params,
                )
            if attachments:
                _insert_comment(
                    conn, server_id, rid, author=author, author_name=author_name,
                    stamp=stamp, attachments=attachments,
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.get_task(
            server_id,
            rid,
            viewer,
            directory=directory,
            assignables=assignables,
        )

    def assign_task(
        self,
        server_id: str,
        task_id: int,
        *,
        assignee: Any,
        assignables: set[str] | frozenset[str] | None = None,
        viewer: tuple[str, bool, bool] | None = None,
        directory: dict[str, dict[str, Any]] | None = None,
        at: float | None = None,
    ) -> dict[str, Any] | None:
        """Asigna o desasigna una tarea; `None` si la tarea no es del servidor."""
        value = assignee
        if value not in (None, "") and (
            not isinstance(value, str) or STEAM64_RE.fullmatch(value) is None
        ):
            raise TaskValidationError("Steam64 inválido")
        stamp = self._stamp(at)
        rid = _record_id(task_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, assignee FROM tasks WHERE server_id = ? AND id = ?",
                (str(server_id), rid),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            current = str(row["assignee"] or "")
            clean = validate_assignee(
                value,
                current=current,
                assignables=assignables,
            )
            if clean != current:
                conn.execute(
                    "UPDATE tasks SET assignee = ?, updated_at = ? "
                    "WHERE id = ? AND server_id = ?",
                    (clean, stamp, rid, str(server_id)),
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.get_task(
            server_id,
            rid,
            viewer,
            directory=directory,
            assignables=assignables,
        )

    def move_task(
        self,
        server_id: str,
        task_id: int,
        *,
        column: Any,
        before_id: Any = None,
        viewer: tuple[str, bool, bool] | None = None,
        directory: dict[str, dict[str, Any]] | None = None,
        assignables: set[str] | frozenset[str] | None = None,
        at: float | None = None,
    ) -> dict[str, Any] | None:
        """Mueve la tarea a `column` antes de `before_id` (o al final si `None`)."""
        clean_column = validate_column(column)
        if before_id is not None:
            if isinstance(before_id, bool) or not isinstance(before_id, int) or before_id < 0:
                raise TaskValidationError("before_id inválido")
            before_id = int(before_id)
        stamp = self._stamp(at)
        rid = _record_id(task_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, column_id, position FROM tasks WHERE server_id = ? AND id = ?",
                (str(server_id), rid),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            old_column = str(row["column_id"])
            target_rows = conn.execute(
                "SELECT id FROM tasks WHERE server_id = ? AND column_id = ? "
                "ORDER BY position ASC, id ASC",
                (str(server_id), clean_column),
            ).fetchall()
            target_ids = [int(item["id"]) for item in target_rows]
            if before_id is not None and before_id not in target_ids:
                raise TaskValidationError("before_id no está en esa columna")
            if before_id == rid:
                # Moverse antes de sí misma: la columna tiene que ser la propia.
                ordered = target_ids
            else:
                remaining = [item_id for item_id in target_ids if item_id != rid]
                if before_id is None:
                    index = len(remaining)
                else:
                    index = remaining.index(before_id)
                remaining.insert(index, rid)
                ordered = remaining
            conn.execute(
                "UPDATE tasks SET column_id = ?, updated_at = ? WHERE id = ? AND server_id = ?",
                (clean_column, stamp, rid, str(server_id)),
            )
            for index, item_id in enumerate(ordered):
                conn.execute(
                    "UPDATE tasks SET position = ? "
                    "WHERE id = ? AND server_id = ? AND column_id = ?",
                    (index, item_id, str(server_id), clean_column),
                )
            if old_column != clean_column:
                self._renumber(conn, str(server_id), old_column)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.get_task(
            server_id,
            rid,
            viewer,
            directory=directory,
            assignables=assignables,
        )

    def delete_task(self, server_id: str, task_id: int) -> bool:
        """Borra la tarea, sus comentarios y sus adjuntos en una transacción."""
        rid = _record_id(task_id)
        if rid is None:
            return False
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, column_id FROM tasks WHERE server_id = ? AND id = ?",
                (str(server_id), rid),
            ).fetchone()
            if row is None:
                conn.rollback()
                return False
            column = str(row["column_id"])
            conn.execute("DELETE FROM task_attachments WHERE task_id = ?", (rid,))
            conn.execute(
                "DELETE FROM task_attachments WHERE comment_id IN "
                "(SELECT id FROM task_comments WHERE task_id = ?)",
                (rid,),
            )
            conn.execute("DELETE FROM task_mention_alerts WHERE task_id = ?", (rid,))
            conn.execute("DELETE FROM task_comments WHERE task_id = ?", (rid,))
            conn.execute(
                "DELETE FROM tasks WHERE id = ? AND server_id = ?",
                (rid, str(server_id)),
            )
            self._renumber(conn, str(server_id), column)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return True

    def add_comment(
        self,
        server_id: str,
        task_id: int,
        *,
        author: str,
        author_name: str = "",
        text: Any = "",
        mentions: Iterable[str] = (),
        attachments: Any = None,
        viewer: tuple[str, bool, bool] | None = None,
        directory: dict[str, dict[str, Any]] | None = None,
        at: float | None = None,
    ) -> dict[str, Any] | None:
        """Añade un comentario con sus adjuntos; `None` si la tarea no es de ahí.

        `mentions` son los Steam64 mencionados en el texto: se guardan en el
        comentario y crean una alerta por cada uno salvo el autor.
        """
        clean_text = validate_comment_text(text)
        clean_mentions = sorted({str(item) for item in mentions or () if str(item)})
        clean_attachments = _checked_attachments(attachments)
        if not clean_text and not clean_attachments:
            raise TaskValidationError("el comentario está vacío")
        stamp = self._stamp(at)
        rid = _record_id(task_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id FROM tasks WHERE server_id = ? AND id = ?",
                (str(server_id), rid),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            comment_id, stored = _insert_comment(
                conn, server_id, rid, author=author, author_name=author_name,
                stamp=stamp, attachments=clean_attachments, text=clean_text, mentions=clean_mentions,
            )
            for target in clean_mentions:
                if target == str(author):
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO task_mention_alerts "
                    "(comment_id, steam64, server_id, task_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (comment_id, target, str(server_id), rid, float(stamp)),
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return _comment(
            {
                "id": comment_id,
                "author": author,
                "author_name": author_name,
                "text": clean_text,
                "mentions": json.dumps(clean_mentions),
                "created_at": stamp,
            },
            stored,
            viewer,
            directory,
        )

    def delete_comment(self, server_id: str, task_id: int, comment_id: int) -> bool:
        """Borra un comentario y sus adjuntos en una transacción."""
        tid = _record_id(task_id)
        cid = _record_id(comment_id)
        if tid is None or cid is None:
            return False
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT c.id FROM task_comments c JOIN tasks t ON t.id = c.task_id "
                "WHERE c.id = ? AND c.task_id = ? AND t.server_id = ?",
                (cid, tid, str(server_id)),
            ).fetchone()
            if row is None:
                conn.rollback()
                return False
            conn.execute("DELETE FROM task_mention_alerts WHERE comment_id = ?", (cid,))
            conn.execute("DELETE FROM task_attachments WHERE comment_id = ?", (cid,))
            conn.execute("DELETE FROM task_comments WHERE id = ?", (cid,))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return True

    def mark_task_mentions_read(
        self,
        server_id: str,
        task_id: int,
        steam64: str,
        at: float | None = None,
        *,
        up_to_comment_id: int = MAX_RECORD_ID,
    ) -> None:
        """Marca hasta el último comentario visto, o toda la tarea en clientes antiguos."""
        rid = _record_id(task_id)
        if rid is None:
            return
        stamp = float(self._clock() if at is None else at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute(
                "UPDATE task_mention_alerts SET read_at = ? "
                "WHERE steam64 = ? AND server_id = ? AND task_id = ? "
                "AND read_at IS NULL AND comment_id <= ?",
                (stamp, str(steam64), str(server_id), rid, up_to_comment_id),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # -- límite de frecuencia ---------------------------------------------

    def allow_write(self, account: str, now: float | None = None) -> bool:
        """¿Puede escribir ahora? 20 escrituras por minuto y usuario."""
        moment = float(self._clock() if now is None else now)
        key = str(account)
        with self._lock:
            window = self._writes.setdefault(key, deque())
            while window and moment - window[0] >= RATE_WINDOW_SECONDS:
                window.popleft()
            if len(window) >= MAX_WRITES_PER_MINUTE:
                return False
            window.append(moment)
            return True
