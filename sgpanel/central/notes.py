"""Notas, Twitch y usuario personalizados de un jugador (perfil del jugador).

Los tres van ligados al **Steam64** y son los mismos en todos los servidores
del central. Viven en ``player_notes`` (BD del central, creada con
``IF NOT EXISTS`` por ``store.init_db``): lo hace de forma aditiva, así que una
versión anterior del panel arranca con la BD nueva e ignora la tabla.

Leer exige ``players.view`` y editar requiere además ``players.notes``. ``twitch`` se guarda
como el login en minúsculas (se acepta también la URL del canal); ``alias`` es
un nombre corto de una sola línea; ``notes`` es texto libre acotado a
``MAX_NOTES_CHARS`` caracteres.

Cada método abre su propia conexión (son operaciones cortas y locales), igual
que ``identities.CftoolsIdentities``.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Sequence

from .. import audit
from .store import init_db

#: Texto libre de las notas: tope del contrato.
MAX_NOTES_CHARS = 4000

#: Alias: tope del contrato, sin saltos de línea y recortado.
MAX_ALIAS_CHARS = 64

#: Login de Twitch: lo que acepta Twitch solo (`3..25` de `[A-Za-z0-9_]`).
TWITCH_LOGIN_RE = re.compile(r"^[A-Za-z0-9_]{3,25}$")

#: URL del canal: `https://twitch.tv/<login>` o `https://www.twitch.tv/<login>`.
TWITCH_URL_RE = re.compile(r"^https://(?:www\.)?twitch\.tv/([A-Za-z0-9_]{3,25})/?$")

#: Tope de parámetros por `SELECT ... IN (...)` (SQLite admite 999; se deja aire).
_CHUNK = 400


class NotesValidationError(ValueError):
    """Validación del contrato: la ruta lo convierte en un 422."""


def empty_notes() -> dict[str, Any]:
    """Objeto ``notes`` de un jugador sin fila guardada."""
    return {
        "notes": "",
        "twitch": "",
        "alias": "",
        "updated_at": None,
        "updated_by": None,
    }


def validate_notes(value: Any) -> str:
    """Notas: texto libre de hasta ``MAX_NOTES_CHARS`` caracteres."""
    if not isinstance(value, str):
        raise NotesValidationError("las notas deben ser texto")
    if len(value) > MAX_NOTES_CHARS:
        raise NotesValidationError(
            f"las notas no pueden superar {MAX_NOTES_CHARS} caracteres"
        )
    return value


def validate_alias(value: Any) -> str:
    """Usuario/alias: recortado, de una línea y hasta ``MAX_ALIAS_CHARS``."""
    if not isinstance(value, str):
        raise NotesValidationError("el usuario debe ser texto")
    alias = value.strip()
    if "\n" in alias or "\r" in alias:
        raise NotesValidationError("el usuario no puede tener saltos de línea")
    if len(alias) > MAX_ALIAS_CHARS:
        raise NotesValidationError(
            f"el usuario no puede superar {MAX_ALIAS_CHARS} caracteres"
        )
    return alias


def validate_twitch(value: Any) -> str:
    """Twitch: login en minúsculas; acepta el login suelto o la URL del canal.

    Vacío = borrar. Cualquier otra cosa es error de validación.
    """
    if not isinstance(value, str):
        raise NotesValidationError("el Twitch debe ser texto")
    text = value.strip()
    if not text:
        return ""
    if TWITCH_LOGIN_RE.fullmatch(text):
        return text.lower()
    found = TWITCH_URL_RE.fullmatch(text)
    if found:
        return found.group(1).lower()
    raise NotesValidationError(
        "Twitch inválido: usa un login de Twitch o https://twitch.tv/<login>"
    )


def _chunks(items: Sequence[str], size: int) -> list[Sequence[str]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _clean_ids(values: Iterable[Any]) -> list[str]:
    """Steam64 sin repetidos y en su orden (nada de basura a SQL)."""
    return [text for text in dict.fromkeys(str(value or "").strip() for value in values) if text]


class PlayerNotes:
    """Tabla ``player_notes``: lectura y escritura de las notas de un jugador."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        # La tabla vive en el esquema del central (`store.SCHEMA`, IF NOT EXISTS).
        init_db(self.db_path)

    # -- lecturas ----------------------------------------------------------
    def _names(self, steam64s: Iterable[str]) -> dict[str, str]:
        """`steam64 -> nombre` de las cuentas del panel que aparezcan en `users`."""
        ids = _clean_ids(steam64s)
        found: dict[str, str] = {}
        for chunk in _chunks(ids, _CHUNK):
            placeholders = ", ".join("?" * len(chunk))
            conn = audit.connect(self.db_path)
            try:
                rows = conn.execute(
                    f"SELECT steam64, name FROM users WHERE steam64 IN ({placeholders})",
                    tuple(chunk),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []  # BD sin `users`: el nombre cae al Steam64
            finally:
                conn.close()
            for row in rows:
                name = str(row["name"] or "").strip()
                if name:
                    found[str(row["steam64"])] = name
        return found

    def _public(self, row: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
        """Fila de la tabla -> objeto `notes` del contrato."""
        actor = str(row.get("updated_by") or "").strip()
        stamp = row.get("updated_at")
        updated_at = (
            float(stamp)
            if isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
            else None
        )
        return {
            "notes": str(row.get("notes") or ""),
            "twitch": str(row.get("twitch") or ""),
            "alias": str(row.get("alias") or ""),
            "updated_at": updated_at,
            "updated_by": (
                {"steam64": actor, "name": names.get(actor) or actor} if actor else None
            ),
        }

    def fill(self, steam64s: Iterable[Any]) -> dict[str, dict[str, Any]]:
        """`steam64 -> notas públicas` de los que tengan fila (los demás no salen)."""
        ids = _clean_ids(steam64s)
        rows: list[dict[str, Any]] = []
        for chunk in _chunks(ids, _CHUNK):
            placeholders = ", ".join("?" * len(chunk))
            conn = audit.connect(self.db_path)
            try:
                found = conn.execute(
                    "SELECT steam64, notes, twitch, alias, updated_at, updated_by "
                    f"FROM player_notes WHERE steam64 IN ({placeholders})",
                    tuple(chunk),
                ).fetchall()
            finally:
                conn.close()
            rows.extend(dict(row) for row in found)
        names = self._names(
            str(row.get("updated_by") or "") for row in rows if row.get("updated_by")
        )
        return {str(row["steam64"]): self._public(row, names) for row in rows}

    def get(self, steam64: Any) -> dict[str, Any]:
        """Notas guardadas de ese Steam64; objeto vacío si no hay fila."""
        text = str(steam64 or "").strip()
        if not text:
            return empty_notes()
        return self.fill([text]).get(text) or empty_notes()

    # -- escrituras --------------------------------------------------------
    def update(
        self,
        steam64: str,
        changes: dict[str, str],
        *,
        actor: str,
        now: float,
    ) -> tuple[dict[str, Any], list[str]]:
        """Devuelve las notas guardadas y los campos que cambiaron para auditoría.

        Compara los valores ya normalizados dentro de la transacción. Si son
        equivalentes, conserva la autoría y la fecha y no crea filas vacías.
        """
        text = str(steam64 or "").strip()
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT notes, twitch, alias, updated_at, updated_by "
                "FROM player_notes WHERE steam64 = ?",
                (text,),
            ).fetchone()
            merged = dict(row) if row is not None else empty_notes()
            changed = [
                key for key in ("notes", "twitch", "alias")
                if key in changes and changes[key] != merged[key]
            ]
            if changed:
                merged.update({key: changes[key] for key in changed})
                merged.update(updated_at=float(now), updated_by=actor.strip())
                conn.execute(
                    "INSERT INTO player_notes "
                    "(steam64, notes, twitch, alias, updated_at, updated_by) "
                    "VALUES (:steam64, :notes, :twitch, :alias, :updated_at, :updated_by) "
                    "ON CONFLICT(steam64) DO UPDATE SET "
                    "notes = excluded.notes, twitch = excluded.twitch, "
                    "alias = excluded.alias, updated_at = excluded.updated_at, "
                    "updated_by = excluded.updated_by",
                    {"steam64": text, **merged},
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self._public(merged, self._names([merged["updated_by"]])), changed


__all__ = [
    "MAX_ALIAS_CHARS",
    "MAX_NOTES_CHARS",
    "TWITCH_LOGIN_RE",
    "TWITCH_URL_RE",
    "NotesValidationError",
    "PlayerNotes",
    "empty_notes",
    "validate_alias",
    "validate_notes",
    "validate_twitch",
]
