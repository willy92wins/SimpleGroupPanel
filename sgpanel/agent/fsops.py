"""Lectura de ficheros del servidor DayZ para el agente (BRIEF v2.1 §1).

Tres operaciones de **solo lectura** sobre `[dayz] server_dir`:

- `fs_list {path}`: entradas de una carpeta (nombre, tipo, tamaño, fecha);
- `fs_search {path, text, glob}`: búsqueda de texto sin distinguir mayúsculas,
  recursiva, con tope de resultados, tamaño y tiempo;
- `fs_read {path, offset, limit}`: trozo de un fichero de texto.

Reglas de seguridad (las revisa otra familia, BRIEF §5):

- `path` es **siempre relativo** a la raíz. Se rechazan rutas absolutas, de
  unidad (`C:`), UNC (`\\\\host\\share`) y todo lo que al resolverse quede fuera
  de la raíz (`..`).
- No se atraviesa ningún enlace simbólico ni junction en ningún punto del
  camino: ni para listar, ni para buscar, ni para leer.
- Los ficheros con credenciales o datos internos (config de BattlEye,
  `serverDZ*.cfg`, `agent.token` y `*.token`, `panel.toml`, bases del panel,
  `.env`, claves) están bloqueados **siempre** por nombre, sin distinguir
  mayúsculas: no salen al listar, no aparecen en una búsqueda y no se leen.

El módulo no sabe nada de HTTP ni de la cola de órdenes: devuelve diccionarios
y lanza `FsError` con un `detail` apto para el contrato (sin rutas absolutas).
"""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import time
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Iterable

#: `detail` de las órdenes cuando falta la raíz (BRIEF §1).
DETAIL_NO_SERVER_DIR = "server_dir no configurado"
#: `detail` de `fs_read` sobre un fichero bloqueado (BRIEF §1).
DETAIL_PROTECTED = "fichero protegido"
#: `detail` de una ruta que no se puede servir (sin revelar la ruta real).
DETAIL_OUTSIDE = "ruta no permitida"
DETAIL_LINK = "ruta no permitida (enlace simbólico o junction)"
DETAIL_NOT_FOUND = "no existe"
DETAIL_NOT_DIR = "no es una carpeta"
DETAIL_NOT_FILE = "no es un fichero"

#: Tope de entradas de `fs_list`.
MAX_LIST_ENTRIES = 500
#: Tope de coincidencias de `fs_search`.
MAX_SEARCH_MATCHES = 200
#: Tope de tamaño de un fichero que `fs_search` se molesta en abrir.
MAX_SEARCH_FILE_BYTES = 20 * 1024 * 1024
#: Tope de tiempo de `fs_search` (segundos).
SEARCH_TIMEOUT_SECONDS = 10.0
#: Tope de bytes de una lectura de `fs_read`.
MAX_READ_BYTES = 65536
#: Recorte de cada línea devuelta por `fs_search` (una línea de 30 MB no viaja).
MAX_SEARCH_LINE_CHARS = 500

#: Nombres bloqueados siempre, sin distinguir mayúsculas (BRIEF §1).
BLOCKED_PATTERNS: tuple[str, ...] = (
    "beserver*.cfg",
    "serverdz*.cfg",
    "agent.token",
    "*.token",
    "*.toml",  # panel.toml y cualquier copia o central de prueba; DayZ no usa TOML
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.sqlite",
    ".env",
    "*.pem",
    "*.key",
)

#: Ruta de unidad Windows (`C:`, `C:algo`, `c:/…`).
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class FsError(Exception):
    """Operación de lectura rechazada; `str(exc)` es el `detail` del contrato."""


def is_blocked_name(name: str) -> bool:
    """¿Es un nombre de fichero bloqueado? (sin distinguir mayúsculas)."""
    lowered = str(name or "").strip().lower()
    if not lowered:
        return False
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in BLOCKED_PATTERNS)


def _is_reparse_point(path: Path) -> bool:
    """Enlace simbólico, junction o cualquier otro punto de reanálisis de Windows.

    `st_file_attributes` con `FILE_ATTRIBUTE_REPARSE_POINT` cubre también las
    junctions (Python 3.11 aún no trae `os.path.isjunction`).
    """
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attributes & reparse)


def _parts_of(raw: object) -> tuple[str, ...]:
    """Componentes de una ruta relativa; ValueError si la forma es peligrosa."""
    if not isinstance(raw, str):
        raise FsError(DETAIL_OUTSIDE)
    text = raw.strip()
    if "\x00" in text:
        raise FsError(DETAIL_OUTSIDE)
    if text in ("", ".", "./"):
        return ()
    text = text.replace("\\", "/")
    if text.startswith("/"):  # absoluta POSIX o UNC (`//host/share`)
        raise FsError(DETAIL_OUTSIDE)
    if _DRIVE_RE.match(text):
        raise FsError(DETAIL_OUTSIDE)
    windows = PureWindowsPath(raw)
    if windows.drive or windows.root:
        raise FsError(DETAIL_OUTSIDE)
    parts = tuple(part for part in text.split("/") if part not in ("", "."))
    return parts


class FsReader:
    """Operaciones de lectura confinadas a `root` (la carpeta del servidor)."""

    def __init__(self, root: str | Path | None, *, clock: Callable[[], float] | None = None) -> None:
        self._root = root
        self._clock = clock if clock is not None else time.monotonic

    # -- raíz y resolución ------------------------------------------------
    @property
    def configured(self) -> bool:
        return self._root is not None and str(self._root).strip() != ""

    def _root_path(self) -> Path:
        """Raíz real (resuelta) o `FsError` si no está configurada."""
        if not self.configured:
            raise FsError(DETAIL_NO_SERVER_DIR)
        raw = self._root
        root = raw if isinstance(raw, Path) else Path(str(raw))
        try:
            return root.resolve(strict=True)
        except (OSError, RuntimeError):
            raise FsError(f"{DETAIL_NOT_FOUND}: server_dir") from None

    def resolve(self, raw: object, *, kind: str = "any") -> tuple[Path, str]:
        """Ruta real confinada a la raíz y su forma relativa (`a/b`).

        `kind` es `dir` o `file` para comprobar además el tipo. Los enlaces y
        junctions se rechazan componente a componente, antes de resolver.
        """
        root = self._root_path()
        parts = _parts_of(raw)
        current = root
        for part in parts:
            if part == "..":
                current = current.parent
                continue
            current = current / part
            if _is_reparse_point(current):
                raise FsError(DETAIL_LINK)
        try:
            target = current.resolve(strict=True)
        except (OSError, RuntimeError):
            raise FsError(DETAIL_NOT_FOUND) from None
        try:
            relative = target.relative_to(root)
        except ValueError:
            raise FsError(DETAIL_OUTSIDE) from None
        relative_text = relative.as_posix() if str(relative) != "." else ""
        if is_blocked_name(target.name):
            raise FsError(DETAIL_PROTECTED)
        if kind == "dir" and not target.is_dir():
            raise FsError(DETAIL_NOT_DIR)
        if kind == "file" and not target.is_file():
            raise FsError(DETAIL_NOT_FILE)
        return target, relative_text

    # -- fs_list ----------------------------------------------------------
    def list_dir(self, raw: object) -> dict[str, Any]:
        """Entradas de una carpeta: nombre, tipo, tamaño y fecha de modificación."""
        target, relative_text = self.resolve(raw, kind="dir")
        try:
            with os.scandir(target) as iterator:
                entries = list(iterator)
        except OSError as exc:
            raise FsError(f"no se puede listar: {exc.__class__.__name__}") from None
        rows: list[dict[str, Any]] = []
        for entry in sorted(entries, key=lambda item: item.name.lower()):
            if is_blocked_name(entry.name):
                continue
            path = Path(entry.path)
            if _is_reparse_point(path):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                kind = "dir"
            elif stat.S_ISREG(info.st_mode):
                kind = "file"
            else:
                kind = "other"
            rows.append(
                {
                    "name": entry.name,
                    "type": kind,
                    "size": int(info.st_size),
                    "modified": float(info.st_mtime),
                }
            )
        truncated = len(rows) > MAX_LIST_ENTRIES
        rows = rows[:MAX_LIST_ENTRIES]
        return {"path": relative_text, "entries": rows, "truncated": truncated, "count": len(rows)}

    # -- fs_search --------------------------------------------------------
    def search(self, raw: object, text: str, glob: str = "*") -> dict[str, Any]:
        """Busca `text` (sin distinguir mayúsculas) en los ficheros que casen con `glob`."""
        target, relative_text = self.resolve(raw, kind="dir")
        needle = str(text or "").lower()
        if not needle:
            raise FsError("texto vacío")
        pattern = str(glob or "*").strip() or "*"
        matches: list[dict[str, Any]] = []
        truncated = False
        reason = ""
        deadline = self._clock() + SEARCH_TIMEOUT_SECONDS

        for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
            # Los enlaces y junctions no se recorren (ni aparecen como carpeta).
            dirnames[:] = sorted(
                name
                for name in dirnames
                if not is_blocked_name(name) and not _is_reparse_point(Path(dirpath) / name)
            )
            for name in sorted(filenames):
                if is_blocked_name(name):
                    continue
                if not fnmatch.fnmatchcase(name.lower(), pattern.lower()):
                    continue
                path = Path(dirpath) / name
                if _is_reparse_point(path):
                    continue
                if self._clock() > deadline:
                    truncated, reason = True, "timeout"
                    break
                found, stop = self._search_file(path, target, needle, deadline)
                matches.extend(found)
                if len(matches) >= MAX_SEARCH_MATCHES:
                    truncated = True
                    reason = "limit"
                    break
                if stop:
                    truncated = True
                    reason = "timeout"
                    break
            if truncated:
                break

        matches = matches[:MAX_SEARCH_MATCHES]
        return {
            "path": relative_text,
            "matches": matches,
            "truncated": truncated,
            "reason": reason,
            "count": len(matches),
        }

    def _search_file(
        self, path: Path, root: Path, needle: str, deadline: float
    ) -> tuple[list[dict[str, Any]], bool]:
        """Coincidencias de un fichero y si se cortó por tiempo."""
        try:
            if path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                return [], False
            data = path.read_bytes()
        except OSError:
            return [], False
        if b"\x00" in data[:4096]:  # binario
            return [], False
        try:
            relative = path.resolve().relative_to(root).as_posix()
        except (OSError, RuntimeError, ValueError):
            return [], False
        found: list[dict[str, Any]] = []
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
            if self._clock() > deadline:
                return found, True
            if needle in line.lower():
                found.append(
                    {"path": relative, "line": number, "text": line.strip()[:MAX_SEARCH_LINE_CHARS]}
                )
                if len(found) >= MAX_SEARCH_MATCHES:
                    return found, False
        return found, False

    # -- fs_read ----------------------------------------------------------
    def read(self, raw: object, offset: int = 0, limit: int = MAX_READ_BYTES) -> dict[str, Any]:
        """Texto de un fichero desde `offset` bytes, como mucho `limit`."""
        target, relative_text = self.resolve(raw, kind="file")
        try:
            size = int(target.stat().st_size)
        except OSError:
            raise FsError(DETAIL_NOT_FOUND) from None
        start = max(0, min(int(offset), size))
        wanted = max(1, min(int(limit), MAX_READ_BYTES))
        try:
            with target.open("rb") as handle:
                handle.seek(start)
                chunk = handle.read(wanted)
        except OSError as exc:
            raise FsError(f"no se puede leer: {exc.__class__.__name__}") from None
        end = start + len(chunk)
        return {
            "path": relative_text,
            "offset": start,
            "size": size,
            "text": chunk.decode("utf-8", errors="replace"),
            "next_offset": end,
            "eof": end >= size,
        }


def blocked_in(entries: Iterable[str]) -> list[str]:
    """Nombres bloqueados de una lista (azúcar para tests y documentación)."""
    return [name for name in entries if is_blocked_name(name)]
