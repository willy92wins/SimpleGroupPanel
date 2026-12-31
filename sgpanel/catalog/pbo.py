"""Lectura de archivos PBO (Bohemia Interactive) para el catálogo de clases.

Formato: el fichero empieza con una entrada sin nombre cuyo campo de método es
la firma `Vers` (bytes `\\0sreV`), seguida de las propiedades clave/valor, la
tabla de entradas y, tras el terminador, los bloques de datos en el mismo orden
de la tabla. Solo se leen los miembros `config.bin`/`config.cpp`; el resto se
salta con `seek`.

La compresión `Cprs` es el LZSS «Expand» de BIS: cada referencia hacia atrás se
mide desde la posición actual de salida (12 bits de distancia y 4 de longitud
menos tres) y las que caen antes del inicio producen espacios.

Referencia de formato: CympakHardLife/DayZ-Override-Builder (`source/pbo.go`,
MIT). La implementación es propia; solo se reproduce el formato documentado.
"""

from __future__ import annotations

import hashlib
import os
import struct
from dataclasses import dataclass
from pathlib import Path

#: `\0` termina el nombre vacío de la primera entrada; `sreV` es el método `Vers`.
MAGIC = b"\x00sreV"
METHOD_UNCOMPRESSED = 0x0
METHOD_PACKED = 0x43707273  # b"Cprs"
METHOD_VERS = 0x56657273  # b"sreV"

CONFIG_SUFFIXES = (".bin", ".cpp")
#: Textos de idioma del PBO.
STRINGTABLE_NAME = "stringtable.csv"
MAX_ENTRIES = 200_000
MAX_NAME_LEN = 1024
#: Tope de salida descomprimida: un `config.bin` real no pasa de unos MB.
MAX_EXPANDED = 64 * 1024 * 1024
#: Tope de entrada que se intenta expandir (config.bin completo de pboProject).
MAX_PACKED_INPUT = 8 * 1024 * 1024
#: Tope de bytes de cabecera que se conservan para validar una reutilización.
MAX_HEADER_BYTES = 4 * 1024 * 1024

_ENTRY = struct.Struct("<5I")


class PboError(Exception):
    """PBO truncado, corrupto u ofuscado, o miembro comprimido ilegible."""


@dataclass(frozen=True)
class PboEntry:
    """Una entrada de la tabla del PBO; `offset` es absoluto en el fichero."""

    name: str
    method: int
    original_size: int
    data_size: int
    offset: int

    @property
    def base_name(self) -> str:
        return self.name.replace("/", "\\").rsplit("\\", 1)[-1].lower()

    @property
    def is_config(self) -> bool:
        return self.base_name in ("config.bin", "config.cpp")

    @property
    def is_stringtable(self) -> bool:
        return self.base_name == STRINGTABLE_NAME


def lzss_expand(src: bytes, limit: int) -> bytes:
    """Descomprime LZSS relativo de BIS hasta `limit` bytes de salida."""
    if limit <= 0:
        raise PboError("tope de descompresión no válido")
    limit = min(limit, MAX_EXPANDED)
    out = bytearray()
    pos = 0
    flags = 0
    size = len(src)
    while len(out) < limit and pos < size:
        flags >>= 1
        if not flags & 0x100:
            flags = src[pos] | 0xFF00
            pos += 1
            if pos >= size:
                break
        if flags & 1:
            out.append(src[pos])
            pos += 1
            continue
        if pos + 1 >= size:
            break
        first = src[pos]
        second = src[pos + 1]
        pos += 2
        distance = first | ((second & 0xF0) << 4)
        length = (second & 0x0F) + 3
        start = len(out) - distance
        for step in range(length):
            if len(out) >= limit:
                break
            source = start + step
            out.append(0x20 if source < 0 or source >= len(out) else out[source])
    return bytes(out)


def _read_cstring(fh, limit: int, capture: bytearray | None = None) -> str:
    chunk = bytearray()
    while True:
        raw = fh.read(1)
        if not raw:
            raise PboError("cabecera PBO truncada")
        byte = raw[0]
        if byte == 0:
            if (
                capture is not None
                and len(capture) + len(chunk) + 1 <= MAX_HEADER_BYTES
            ):
                capture.extend(chunk)
                capture.append(0)
            return chunk.decode("latin-1")
        if byte < 0x20:
            raise PboError("nombre corrupto en la cabecera del PBO")
        chunk.append(byte)
        if len(chunk) > limit:
            raise PboError("nombre demasiado largo en la cabecera del PBO")


def _read_uint32(fh, capture: bytearray | None = None) -> int:
    raw = fh.read(4)
    if len(raw) != 4:
        raise PboError("cabecera PBO truncada")
    if capture is not None and len(capture) + 4 <= MAX_HEADER_BYTES:
        capture.extend(raw)
    return struct.unpack("<I", raw)[0]


class Pbo:
    """Cabecera de un PBO, con lectura perezosa de sus miembros."""

    def __init__(self, path: str | Path, previous: "Pbo | None" = None):
        self.path = Path(path)
        self.properties: dict[str, str] = {}
        self.entries: list[PboEntry] = []
        self._size = 0
        self._file_stat: tuple[int, int, int, int, int] | None = None
        # Bytes exactos de la cabecera leída, para validar reutilizaciones.
        self._header_bytes: bytes | None = None
        self._load(previous)

    @property
    def prefix(self) -> str:
        for key, value in self.properties.items():
            if key.lower() == "prefix":
                return value
        return ""

    @staticmethod
    def _entries_fit(
        entries: list[PboEntry], header_size: int, size: int
    ) -> bool:
        offset = header_size
        for entry in entries:
            offset += entry.data_size
        return offset <= size

    def _load(self, previous: "Pbo | None" = None) -> None:
        try:
            with open(self.path, "rb") as fh:
                info = os.fstat(fh.fileno())
                opened = (
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_dev,
                    info.st_ino,
                    info.st_ctime_ns,
                )
                self._size = info.st_size
                self._file_stat = opened
                prior = getattr(previous, "_file_stat", None)
                recorded = getattr(previous, "_header_bytes", None)
                if (
                    prior is not None
                    and prior == opened
                    and opened[2] != 0
                    and opened[3] != 0
                    and opened[4] != 0
                    and recorded is not None
                ):
                    matched = True
                    position = 0
                    recorded_view = memoryview(recorded)
                    peek = getattr(fh, "peek", None)
                    while matched and position < len(recorded_view):
                        if not callable(peek):
                            matched = False
                            break
                        try:
                            available = peek(1)
                        except (AttributeError, NotImplementedError):
                            matched = False
                            break
                        except OSError as exc:
                            if type(exc).__name__ == "UnsupportedOperation":
                                matched = False
                                break
                            raise
                        if not available:
                            matched = False
                            break
                        available_view = memoryview(available)
                        take = min(len(available_view), len(recorded_view) - position)
                        expected = recorded_view[position:position + take]
                        if available_view[:take] != expected:
                            matched = False
                            break
                        consumed = fh.read(take)
                        if consumed is None or memoryview(consumed) != expected:
                            matched = False
                            break
                        position += take
                    if matched and self._entries_fit(
                        previous.entries, len(recorded), info.st_size
                    ):
                        self.properties = previous.properties.copy()
                        self.entries = previous.entries.copy()
                        self._header_bytes = recorded
                        return
                    fh.seek(0)
                self._parse_header(fh)
        except OSError as exc:
            raise PboError(f"no se puede leer {self.path}: {exc}") from exc

    def _parse_header(self, fh) -> None:
        head = fh.read(len(MAGIC))
        if head != MAGIC:
            raise PboError("no es un PBO (falta la cabecera Vers)")
        # La firma es el nombre vacío de la primera entrada y su campo de método:
        # se vuelve al inicio y la tabla se lee con la misma rutina que el resto.
        fh.seek(0)
        capture = bytearray()
        entries: list[PboEntry] = []
        while True:
            name = _read_cstring(fh, MAX_NAME_LEN, capture)
            method = _read_uint32(fh, capture)
            original_size = _read_uint32(fh, capture)
            _reserved = _read_uint32(fh, capture)
            _timestamp = _read_uint32(fh, capture)
            data_size = _read_uint32(fh, capture)
            if name == "" and method == METHOD_VERS:
                while True:
                    key = _read_cstring(fh, MAX_NAME_LEN, capture)
                    if not key:
                        break
                    value = _read_cstring(fh, 4096, capture)
                    self.properties[key] = value
                continue
            if name == "":
                break
            entries.append(
                PboEntry(
                    name=name,
                    method=method,
                    original_size=original_size,
                    data_size=data_size,
                    offset=0,
                )
            )
            if len(entries) > MAX_ENTRIES:
                raise PboError("demasiadas entradas en el PBO")
        header_end = fh.tell()
        offset = header_end
        placed: list[PboEntry] = []
        for entry in entries:
            placed.append(
                PboEntry(
                    name=entry.name,
                    method=entry.method,
                    original_size=entry.original_size,
                    data_size=entry.data_size,
                    offset=offset,
                )
            )
            offset += entry.data_size
        if offset > self._size:
            raise PboError("datos del PBO fuera del fichero (truncado)")
        self.entries = placed
        if (
            len(capture) == header_end
            and len(capture) <= MAX_HEADER_BYTES
            and capture[: len(MAGIC)] == MAGIC
        ):
            self._header_bytes = bytes(capture)

    def read(self, entry: PboEntry) -> bytes:
        """Devuelve el contenido descomprimido de `entry`."""
        if entry.method not in (METHOD_UNCOMPRESSED, METHOD_VERS, METHOD_PACKED):
            raise PboError(f"método de compresión desconocido {entry.method:#x}")
        if entry.method == METHOD_PACKED and (entry.original_size or 0) > MAX_EXPANDED:
            raise PboError(f"miembro {entry.name} declara un tamaño excesivo")
        if entry.data_size == 0:
            if entry.method == METHOD_PACKED and (entry.original_size or 0) > 0:
                raise PboError(f"miembro Cprs truncado en {self.path}: {entry.name}")
            return b""
        try:
            with open(self.path, "rb") as fh:
                fh.seek(entry.offset)
                raw = fh.read(entry.data_size)
        except OSError as exc:
            raise PboError(f"no se puede leer {self.path}: {exc}") from exc
        if len(raw) != entry.data_size:
            raise PboError(f"miembro truncado en {self.path}: {entry.name}")
        if entry.method != METHOD_PACKED:
            return raw
        expected = entry.original_size or 0
        limit = expected or MAX_EXPANDED
        out = lzss_expand(raw, limit)
        if expected and len(out) < expected:
            raise PboError(f"miembro Cprs truncado en {self.path}: {entry.name}")
        return out

    def config_members(self) -> list[tuple[str, bytes]]:
        """Miembros `config.bin`/`config.cpp` del PBO, en el orden de la tabla."""
        members: list[tuple[str, bytes]] = []
        for entry in self.entries:
            if not entry.is_config:
                continue
            members.append((entry.name, self.read(entry)))
        return members

    def stringtable(self) -> PboEntry | None:
        """Miembro `stringtable.csv` del PBO; si hay varios, el de la raíz."""
        found = [entry for entry in self.entries if entry.is_stringtable]
        if not found:
            return None
        for entry in found:
            if "/" not in entry.name and "\\" not in entry.name:
                return entry
        return found[0]


#: Dominio propio de los digests de config; separa la identidad nueva del
#: sha256 crudo histórico y evita colisiones con el formato de varios miembros.
CONFIG_DIGEST_DOMAIN = b"sgpanel/catalog/config/v2\x00"


def config_digest(members: list[tuple[str, bytes]]) -> str:
    """sha256 estable de la lista de miembros config de un PBO.

    Con un solo miembro la identidad depende del parser que se aplicará
    (extensión ``.cpp``, sin distinguir mayúsculas) y del contenido, no del
    nombre del fichero. El dominio separa esta identidad del sha256 crudo
    histórico.
    """
    if len(members) == 1:
        name, data = members[0]
        parser = b"text\x00" if name.lower().endswith(".cpp") else b"binary\x00"
        digest = hashlib.sha256()
        digest.update(CONFIG_DIGEST_DOMAIN)
        digest.update(parser)
        digest.update(data)
        return digest.hexdigest()
    digest = hashlib.sha256()
    for name, data in members:
        encoded = name.encode("utf-8", "surrogatepass")
        digest.update(struct.pack("<I", len(encoded)))
        digest.update(encoded)
        digest.update(struct.pack("<Q", len(data)))
        digest.update(data)
    return digest.hexdigest()
