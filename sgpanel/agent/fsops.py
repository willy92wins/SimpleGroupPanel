"""Lectura de ficheros del servidor DayZ para el agente (BRIEF v2.1 §1).

Tres operaciones de **solo lectura** sobre `[dayz] server_dir`:

- `fs_list {path}`: entradas de una carpeta (nombre, tipo, tamaño, fecha);
- `fs_search {path, text, glob}`: búsqueda de texto sin distinguir mayúsculas,
  recursiva, con tope de resultados, tamaño y tiempo;
- `fs_read {path, offset, limit}`: trozo de un fichero de texto.

Reglas de seguridad (las revisa otra familia, BRIEF §5):

- `path` es **siempre relativo** a la raíz. Se rechazan rutas absolutas, de
  unidad (`C:`), UNC (`\\\\host\\share`), el carácter `:` en cualquier
  componente (flujos alternativos NTFS como `f.cfg:stream`) y todo lo que al
  resolverse quede fuera de la raíz (`..`, también estando ya en la raíz).
- No se atraviesa ningún enlace simbólico ni junction en ningún punto del
  camino: ni para listar, ni para buscar, ni para leer.
- Los ficheros con credenciales o datos internos (config de BattlEye,
  `serverDZ*.cfg`, `agent.token` y `*.token`, `panel.toml`, bases del panel,
  `.env`, claves) están bloqueados **siempre** por nombre, sin distinguir
  mayúsculas: no salen al listar, no aparecen en una búsqueda y no se leen.
  El nombre bloqueado se mira en **cualquier tramo** de la ruta, no solo en el
  último, y también en la copia con sufijo (`BEServer_x64.cfg.bak`).
- Los nombres reservados de Windows (`CON`, `NUL`, `COM1`…) se rechazan aunque
  el sistema operativo del agente no sea Windows.
- Lectura y búsqueda **abren primero** el fichero y validan el descriptor
  abierto (ruta canónica del handle, confinamiento en la raíz y `S_ISREG`), de
  modo que un intercambio concurrente de una carpeta por una junction no sirve
  contenido de fuera de `server_dir` (P1-2).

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
from typing import Any, BinaryIO, Callable, Iterable

try:  # pragma: no cover - depende de la plataforma
    import ctypes
except (ImportError, OSError):  # pragma: no cover - sin ctypes se falla cerrado
    ctypes = None  # type: ignore[assignment]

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
#: Tope de entradas *recorridas* de `fs_list` (una carpeta gigante no cuelga).
MAX_LIST_SCAN = 5000
#: Tope de tiempo de `fs_list` (segundos): se comprueba cada `LIST_CHECK_EVERY`.
LIST_TIMEOUT_SECONDS = 10.0
LIST_CHECK_EVERY = 64
#: Tope de coincidencias de `fs_search`.
MAX_SEARCH_MATCHES = 200
#: Tope de tamaño de un fichero que `fs_search` se molesta en abrir.
MAX_SEARCH_FILE_BYTES = 20 * 1024 * 1024
#: Tope de tiempo de `fs_search` (segundos).
SEARCH_TIMEOUT_SECONDS = 10.0
#: Bytes que se leen de golpe en `fs_search` (nunca el fichero entero).
SEARCH_CHUNK_BYTES = 65536
#: Bytes iniciales para descartar un binario antes de leer el resto.
BINARY_SNIFF_BYTES = 4096
#: Tope de bytes de una línea en memoria dentro de `fs_search` (una línea de
#: 20 MB no se materializa: solo interesan sus primeros caracteres).
MAX_PENDING_LINE_BYTES = 4 * SEARCH_CHUNK_BYTES
#: Tope de bytes de una lectura de `fs_read`.
MAX_READ_BYTES = 65536
#: Recorte de cada línea devuelta por `fs_search` (una línea de 30 MB no viaja).
MAX_SEARCH_LINE_CHARS = 500

#: Nombres bloqueados siempre, sin distinguir mayúsculas (BRIEF §1 y §A7).
BLOCKED_PATTERNS: tuple[str, ...] = (
    "beserver*.cfg",
    "beserver*.cfg.*",  # copias con sufijo: BEServer_x64.cfg.bak, .old…
    "serverdz*.cfg",
    "serverdz*.cfg.*",
    "agent.token",
    "*.token",
    "*.toml",  # panel.toml y cualquier copia o central de prueba; DayZ no usa TOML
    "*.toml.*",  # copias: panel.toml.bak, panel.toml.2026-12-10…
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.sqlite",
    "*.sqlite3",
    "*.sqlite-wal",
    "*.sqlite-shm",
    ".env",
    ".env.*",  # .env.local, .env.production…
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
)

#: Ruta de unidad Windows (`C:`, `C:algo`, `c:/…`).
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

#: Nombres de dispositivo reservados de Windows; también con extensión (`NUL.txt`).
_WINDOWS_RESERVED: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        "conin$",
        "conout$",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
)


class FsError(Exception):
    """Operación de lectura rechazada; `str(exc)` es el `detail` del contrato."""


def is_blocked_name(name: str) -> bool:
    """¿Es un nombre de fichero bloqueado? (sin distinguir mayúsculas).

    Se juzga solo la parte anterior al primer `:` (defensa en profundidad
    frente a flujos NTFS: `BEServer_x64.cfg:Zone.Identifier` es el fichero
    bloqueado con un flujo).
    """
    lowered = str(name or "").strip().lower()
    if not lowered:
        return False
    lowered = lowered.split(":", 1)[0]
    if not lowered:
        return False
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in BLOCKED_PATTERNS)


def _is_reserved_name(part: str) -> bool:
    """Nombre de dispositivo de Windows (`CON`, `NUL.txt`, `COM1`…)."""
    stem = part.strip().split(".", 1)[0].strip().lower()
    return stem in _WINDOWS_RESERVED


def _is_reparse_info(info: os.stat_result) -> bool:
    """¿El `lstat`/`stat` es de un enlace, junction o punto de reanálisis?"""
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attributes & reparse)


def _is_reparse_point(path: Path) -> bool:
    """Enlace simbólico, junction o cualquier otro punto de reanálisis de Windows.

    `st_file_attributes` con `FILE_ATTRIBUTE_REPARSE_POINT` cubre también las
    junctions (Python 3.11 aún no trae `os.path.isjunction`).
    """
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return _is_reparse_info(info)


def _parts_of(raw: object) -> tuple[str, ...]:
    """Componentes de una ruta relativa; FsError si la forma es peligrosa."""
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
    if ":" in text:
        # Flujo alternativo NTFS (`f.cfg:Zone.Identifier`) o unidad intermedia
        # (`sub/C:/Windows`): nunca forma parte de una ruta relativa legítima.
        raise FsError(DETAIL_OUTSIDE)
    parts = tuple(part for part in text.split("/") if part not in ("", "."))
    for part in parts:
        if part == "..":
            continue
        if _is_reserved_name(part):
            raise FsError(DETAIL_OUTSIDE)
    return parts


# -- descriptor abierto (P1-2) -------------------------------------------------


def _strip_windows_prefix(text: str) -> str:
    """`\\\\?\\C:\\x` -> `C:\\x`; `\\\\?\\UNC\\srv\\share` -> `\\\\srv\\share`.

    El prefijo UNC se reconoce sin distinguir mayúsculas (`UNC`, `unc`, `Unc`).
    """
    if text[: len("\\\\?\\UNC\\")].upper() == "\\\\?\\UNC\\":
        return "\\\\" + text[len("\\\\?\\UNC\\") :]
    if text.startswith("\\\\?\\"):
        return text[len("\\\\?\\") :]
    return text


def _windows_final_path(fd: int) -> Path | None:
    """Ruta canónica del handle abierto (`GetFinalPathNameByHandleW`), o None."""
    if ctypes is None:  # sin ctypes no se puede validar: se falla cerrado
        return None
    try:  # pragma: no cover - solo Windows
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        if handle == -1:
            return None
        buffer = ctypes.create_unicode_buffer(32768)
        kernel32 = ctypes.windll.kernel32
        length = kernel32.GetFinalPathNameByHandleW(
            ctypes.c_void_p(handle), buffer, len(buffer), 0
        )
        if not length or length >= len(buffer):
            return None
        return Path(_strip_windows_prefix(buffer.value))
    except (ImportError, OSError, AttributeError):  # pragma: no cover
        return None


def _posix_final_path(fd: int) -> Path | None:
    """Ruta del descriptor abierto vía `/proc/self/fd/N` (None sin `/proc`)."""
    try:
        target = os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return None
    if target.endswith(" (deleted)"):
        target = target[: -len(" (deleted)")]
    return Path(target)


def _opened_path(fd: int) -> Path | None:
    """Ruta canónica del fichero que hay *detrás* del descriptor abierto."""
    if os.name == "nt":
        return _windows_final_path(fd)
    return _posix_final_path(fd)


def _validate_open(fd: int, path: Path, root: Path) -> str:
    """Valida el descriptor ya abierto y devuelve su ruta relativa (`a/b`).

    Nunca se conforma con la ruta pedida: mira el handle abierto. Si no se
    puede conocer su ruta canónica en Windows, se falla cerrado.
    """
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):  # FIFOs, dispositivos, carpetas…
        raise FsError(DETAIL_NOT_FILE)
    final = _opened_path(fd)
    if final is None:
        if os.name == "nt":
            raise FsError(DETAIL_OUTSIDE)  # ctypes no disponible: cerrado
        try:  # POSIX sin /proc: se abrió con O_NOFOLLOW (el final no es enlace)
            final = Path(os.path.realpath(path))
        except OSError:
            raise FsError(DETAIL_OUTSIDE) from None
    try:
        relative = final.relative_to(root)
    except ValueError:
        raise FsError(DETAIL_OUTSIDE) from None
    parts = tuple(part for part in relative.parts if part not in ("", "."))
    if not parts:
        raise FsError(DETAIL_OUTSIDE)
    for part in parts:
        if is_blocked_name(part):
            raise FsError(DETAIL_PROTECTED)
    return relative.as_posix()


def _open_checked(path: Path, root: Path) -> tuple[BinaryIO, int, str]:
    """Abre `path` y valida el descriptor antes de devolverlo (P1-2).

    Devuelve `(handle, tamaño, ruta relativa)`. En POSIX se abre con
    `O_NOFOLLOW`; en Windows la garantía la da la ruta canónica del handle.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        # POSIX: una FIFO no puede bloquear la apertura antes del `fstat`.
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise FsError(f"no se puede leer: {exc.__class__.__name__}") from None
    try:
        relative = _validate_open(fd, path, root)
        size = int(os.fstat(fd).st_size)
        handle = os.fdopen(fd, "rb")
    except FsError:
        os.close(fd)
        raise
    except OSError as exc:
        os.close(fd)
        raise FsError(f"no se puede leer: {exc.__class__.__name__}") from None
    return handle, size, relative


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
            resolved = root.resolve(strict=True)
        except (OSError, RuntimeError):
            raise FsError(f"{DETAIL_NOT_FOUND}: server_dir") from None
        # `server_dir` puede venir con el prefijo extendido de Windows; el
        # handle abierto devuelve la ruta sin él (`_strip_windows_prefix`).
        stripped = _strip_windows_prefix(str(resolved))
        return Path(stripped) if Path(stripped).is_absolute() else resolved

    def resolve(self, raw: object, *, kind: str = "any") -> tuple[Path, str]:
        """Ruta real confinada a la raíz y su forma relativa (`a/b`).

        `kind` es `dir` o `file` para comprobar además el tipo. Nunca se sale
        de la raíz: un `..` estando ya en `root` se rechaza **antes** de tocar
        el disco (no queda un oráculo de existencia fuera). Los enlaces y
        junctions se rechazan componente a componente, y los nombres bloqueados
        también en cualquier tramo (no solo en el último).
        """
        root = self._root_path()
        parts = _parts_of(raw)
        current = root
        for part in parts:
            if part == "..":
                if current == root:
                    raise FsError(DETAIL_OUTSIDE)
                current = current.parent
                continue
            if is_blocked_name(part):
                raise FsError(DETAIL_PROTECTED)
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
        # La ruta real puede haber cambiado el nombre pedido: un 8.3
        # (`PANEL~1.TOM`) o un punto final (`agent.token.`) no casan con los
        # patrones hasta que se resuelven, así que se mira **todos** los tramos
        # de la ruta ya resuelta (P1-R2-2).
        for part in relative.parts:
            if is_blocked_name(part):
                raise FsError(DETAIL_PROTECTED)
        if kind == "dir" and not target.is_dir():
            raise FsError(DETAIL_NOT_DIR)
        if kind == "file" and not target.is_file():
            raise FsError(DETAIL_NOT_FILE)
        return target, relative_text

    # -- fs_list ----------------------------------------------------------
    def list_dir(self, raw: object) -> dict[str, Any]:
        """Entradas de una carpeta: nombre, tipo, tamaño y fecha de modificación.

        Un solo `stat` por entrada (el de `scandir`, sin seguir enlaces), tope
        de entradas recorridas y tope de tiempo: una carpeta con miles de
        ficheros no cuelga el hilo único de órdenes (P1-3).
        """
        target, relative_text = self.resolve(raw, kind="dir")
        deadline = self._clock() + LIST_TIMEOUT_SECONDS
        rows: list[dict[str, Any]] = []
        truncated = False
        scanned = 0
        try:
            with os.scandir(target) as iterator:
                for entry in iterator:
                    scanned += 1
                    if scanned > MAX_LIST_SCAN:
                        truncated = True
                        break
                    if scanned % LIST_CHECK_EVERY == 0 and self._clock() > deadline:
                        truncated = True
                        break
                    if is_blocked_name(entry.name):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if _is_reparse_info(info):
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
                    if len(rows) > MAX_LIST_ENTRIES:
                        rows.pop()
                        truncated = True
                        break
        except OSError as exc:
            raise FsError(f"no se puede listar: {exc.__class__.__name__}") from None
        rows.sort(key=lambda item: item["name"].lower())
        return {"path": relative_text, "entries": rows, "truncated": truncated, "count": len(rows)}

    # -- fs_search --------------------------------------------------------
    def search(self, raw: object, text: str, glob: str = "*") -> dict[str, Any]:
        """Busca `text` (sin distinguir mayúsculas) en los ficheros que casen con `glob`.

        El plazo se comprueba al entrar en cada carpeta, al filtrar sus
        subcarpetas y antes de cada `fnmatch`: con un `glob` que no casa, la
        búsqueda también termina a los `SEARCH_TIMEOUT_SECONDS` (P1-3).
        """
        target, relative_text = self.resolve(raw, kind="dir")
        root = self._root_path()
        needle = str(text or "").lower()
        if not needle:
            raise FsError("texto vacío")
        pattern = str(glob or "*").strip() or "*"
        matches: list[dict[str, Any]] = []
        truncated = False
        reason = ""
        deadline = self._clock() + SEARCH_TIMEOUT_SECONDS
        stop = False

        for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
            if self._clock() > deadline:
                truncated, reason, stop = True, "timeout", True
                break
            # Los enlaces y junctions no se recorren (ni aparecen como carpeta).
            kept: list[str] = []
            for name in sorted(dirnames):
                if self._clock() > deadline:
                    truncated, reason, stop = True, "timeout", True
                    break
                if is_blocked_name(name):
                    continue
                if _is_reparse_point(Path(dirpath) / name):
                    continue
                kept.append(name)
            dirnames[:] = kept
            if stop:
                break
            for name in sorted(filenames):
                if self._clock() > deadline:
                    truncated, reason, stop = True, "timeout", True
                    break
                if is_blocked_name(name):
                    continue
                if not fnmatch.fnmatchcase(name.lower(), pattern.lower()):
                    continue
                path = Path(dirpath) / name
                if _is_reparse_point(path):
                    continue
                found, cut = self._search_file(path, root, target, needle, deadline)
                matches.extend(found)
                if len(matches) >= MAX_SEARCH_MATCHES:
                    truncated, reason, stop = True, "limit", True
                    break
                if cut:
                    truncated, reason, stop = True, "timeout", True
                    break
            if stop:
                break

        matches = matches[:MAX_SEARCH_MATCHES]
        return {
            "path": relative_text,
            "matches": matches,
            "truncated": truncated,
            "reason": reason,
            "count": len(matches),
        }

    def _match_line(
        self, found: list[dict[str, Any]], relative: str, number: int, line: bytes, needle: str
    ) -> bool:
        """Añade la coincidencia si toca; True si ya se llegó al tope."""
        text = line.decode("utf-8", errors="replace")
        if needle in text.lower():
            found.append(
                {"path": relative, "line": number, "text": text.strip()[:MAX_SEARCH_LINE_CHARS]}
            )
            return len(found) >= MAX_SEARCH_MATCHES
        return False

    def _search_file(
        self, path: Path, root: Path, base: Path, needle: str, deadline: float
    ) -> tuple[list[dict[str, Any]], bool]:
        """Coincidencias de un fichero y si se cortó por tiempo.

        El descriptor se valida contra la raíz (`root`) —así un ancestro
        protegido o un salto de carpeta no sirven contenido— y la ruta de la
        respuesta se calcula aparte respecto a la carpeta pedida (`base`).
        Abre primero y valida el descriptor (P1-2); solo entonces mira los
        primeros `BINARY_SNIFF_BYTES` para descartar binarios y recorre el resto
        por bloques, línea a línea, sin cargar 20 MB en memoria (P1-3).
        """
        try:
            handle, size, relative = _open_checked(path, root)
        except FsError:
            return [], False
        try:
            shown = path.relative_to(base).as_posix()
        except ValueError:  # pragma: no cover - os.walk parte de `base`
            shown = relative
        found: list[dict[str, Any]] = []
        try:
            if size > MAX_SEARCH_FILE_BYTES:
                return [], False
            head = handle.read(BINARY_SNIFF_BYTES)
            if b"\x00" in head:  # binario
                return [], False
            number = 0
            pending = head
            while True:
                if self._clock() > deadline:
                    return found, True
                chunk = handle.read(SEARCH_CHUNK_BYTES)
                pending += chunk
                while True:
                    index = pending.find(b"\n")
                    if index < 0:
                        break
                    line, pending = pending[:index], pending[index + 1 :]
                    number += 1
                    if self._match_line(found, shown, number, line, needle):
                        return found, False
                if len(pending) > MAX_PENDING_LINE_BYTES:
                    # Una línea gigante no crece sin freno: solo importan sus
                    # primeros caracteres para la coincidencia y el recorte.
                    pending = pending[:MAX_PENDING_LINE_BYTES]
                if not chunk:
                    break
            if pending:
                number += 1
                self._match_line(found, shown, number, pending, needle)
        except OSError:
            return found, False
        finally:
            handle.close()
        return found, False

    # -- fs_read ----------------------------------------------------------
    def read(self, raw: object, offset: int = 0, limit: int = MAX_READ_BYTES) -> dict[str, Any]:
        """Texto de un fichero desde `offset` bytes, como mucho `limit`."""
        target, relative_text = self.resolve(raw, kind="file")
        handle, size, relative = _open_checked(target, self._root_path())
        try:
            start = max(0, min(int(offset), size))
            wanted = max(1, min(int(limit), MAX_READ_BYTES))
            handle.seek(start)
            chunk = handle.read(wanted)
        except OSError as exc:
            raise FsError(f"no se puede leer: {exc.__class__.__name__}") from None
        finally:
            handle.close()
        end = start + len(chunk)
        return {
            "path": relative or relative_text,
            "offset": start,
            "size": size,
            "text": chunk.decode("utf-8", errors="replace"),
            "next_offset": end,
            "eof": end >= size,
        }


def blocked_in(entries: Iterable[str]) -> list[str]:
    """Nombres bloqueados de una lista (azúcar para tests y documentación)."""
    return [name for name in entries if is_blocked_name(name)]
