"""Mapa de Chernarus generado desde la copia del juego del admin (V1.6).

Solo biblioteca estándar. Cuatro piezas independientes:

- :class:`PboReader` — índice y extracción de entradas de un ``.pbo``.
- Decodificación PAA: LZO1X y LZSS propios, DXT1/DXT3/DXT5 y los formatos
  sin compresión de Bohemia.
- Montaje del mapa: rejilla ``S_<i>_<j>_lco.paa`` del PBO de datos del mundo
  (``worlds_chernarusplus_data.pbo``; primer índice = columna, segundo = fila
  desde el norte), solape medido en las costuras, escala al mundo
  15360x15360 m y escritor PNG con ``zlib``.
- Servicio del mapa para el cliente portable (``/__client/map.png``).

Nada de aquí contiene ni necesita texturas del juego: las rutas se pasan por
parámetro y los tests construyen PBO/PAA sintéticos.
"""

from __future__ import annotations

import math
import os
import re
import struct
import sys
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

__all__ = [
    "GamemapError",
    "NoGameError",
    "ServerTexturesError",
    "PboReader",
    "PboEntry",
    "Raster",
    "PaaFile",
    "PaaMipmap",
    "parse_paa",
    "decode_paa_mipmap",
    "decode_paa_image",
    "read_paa_info",
    "read_paa_mipmap",
    "PaaMipInfo",
    "decode_dxt1",
    "decode_dxt3",
    "decode_dxt5",
    "lzo1x_decompress",
    "lzss_decompress",
    "encode_png",
    "write_png",
    "TileGrid",
    "TileAnalysis",
    "discover_tiles",
    "analyse_tiles",
    "assemble_map",
    "AssemblyInfo",
    "find_dayz_install",
    "find_map_pbo",
    "generate_map",
    "draw_crosses",
    "MapService",
    "WORLD_SIZE",
    "DEFAULT_MAX_SIZE",
    "DEFAULT_PBO_NAME",
]

WORLD_SIZE = 15360.0
DEFAULT_MAX_SIZE = 4096
DEFAULT_PBO_NAME = "worlds_chernarusplus_data.pbo"
# Un PBO de servidor trae las teselas como stubs de 8x8 (172 bytes cada una);
# el cliente, de 512x512. Por debajo de esto no hay mapa que montar.
MIN_TILE_PIXELS = 16

PBO_VERSION_MIME = 0x56657273  # "Vers" en LE


class GamemapError(Exception):
    """Formato inesperado o datos insuficientes para generar el mapa."""


class NoGameError(GamemapError):
    """No se encontró una instalación de DayZ con el PBO de navegación."""


class ServerTexturesError(GamemapError):
    """El PBO encontrado es el del servidor: sus texturas son stubs."""


# ---------------------------------------------------------------------------
# PBO
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PboEntry:
    name: str
    mime: int
    original_size: int
    reserved: int
    timestamp: int
    size: int


def _read_cstring(handle, limit: int = 4096) -> str:
    buf = bytearray()
    while True:
        chunk = handle.read(1)
        if not chunk:
            raise GamemapError("PBO truncado mientras se leía un nombre")
        if chunk == b"\x00":
            break
        buf += chunk
        if len(buf) > limit:
            raise GamemapError("nombre de entrada PBO absurdamente largo")
    return buf.decode("latin-1")


def _normalize_name(name: str) -> str:
    return name.replace("/", "\\").strip("\\").lower()


class PboReader:
    """Lector de PBO por índice.

    El índice se lee una vez; cada entrada se extrae con su propio ``seek``
    y ``read``, así que el fichero entero no se carga en memoria.
    """

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        if not self.path.is_file():
            raise GamemapError(f"no existe el PBO: {self.path}")
        with open(self.path, "rb") as handle:
            self.entries, self.data_start = self._parse_index(handle)
        self._by_name: dict[str, PboEntry] = {}
        self._offsets: dict[int, int] = {}
        offset = self.data_start
        for entry in self.entries:
            if entry.mime == PBO_VERSION_MIME:
                continue
            self._offsets[id(entry)] = offset
            offset += entry.size
            self._by_name.setdefault(_normalize_name(entry.name), entry)

    @staticmethod
    def _parse_index(handle) -> tuple[list[PboEntry], int]:
        entries: list[PboEntry] = []
        while True:
            name = _read_cstring(handle)
            raw = handle.read(20)
            if len(raw) != 20:
                raise GamemapError("PBO truncado en el índice")
            mime, original, reserved, timestamp, size = struct.unpack("<IIIII", raw)
            if not name and mime == 0:
                break
            entries.append(PboEntry(name, mime, original, reserved, timestamp, size))
            if mime == PBO_VERSION_MIME:
                # Pares "clave", "valor" hasta la cadena vacía.
                while True:
                    key = _read_cstring(handle)
                    if not key:
                        break
                    _read_cstring(handle)
        return entries, handle.tell()

    # -- consultas --------------------------------------------------------
    def names(self) -> list[str]:
        return [entry.name for entry in self.entries]

    def find(self, name: str) -> PboEntry | None:
        wanted = _normalize_name(name)
        entry = self._by_name.get(wanted)
        if entry is not None:
            return entry
        for candidate, item in self._by_name.items():
            if candidate.endswith("\\" + wanted):
                return item
        return None

    def read_entry(self, entry: PboEntry) -> bytes:
        return self.read_at(self.entry_offset(entry), entry.size, entry.name)

    def read_at(self, offset: int, size: int, name: str = "?") -> bytes:
        """Lee ``size`` bytes en un offset absoluto del fichero."""
        if size < 0:
            raise GamemapError(f"tamaño negativo en la entrada PBO: {name}")
        with open(self.path, "rb") as handle:
            handle.seek(offset)
            data = handle.read(size)
        if len(data) != size:
            raise GamemapError(f"entrada PBO truncada: {name}")
        return data

    def read(self, name: str) -> bytes:
        entry = self.find(name)
        if entry is None:
            raise KeyError(f"no está en el PBO: {name}")
        return self.read_entry(entry)

    def entry_offset(self, target: PboEntry) -> int:
        # Los datos van en el mismo orden que el índice, sin la entrada de
        # versión (que no aporta datos); los offsets se calculan una vez.
        try:
            return self._offsets[id(target)]
        except KeyError:
            raise GamemapError(f"entrada no indexada: {target.name}") from None


# ---------------------------------------------------------------------------
# LZO1X (Python puro)
# ---------------------------------------------------------------------------
_M2_MAX_OFFSET = 0x0800


def lzo1x_decompress(data: bytes, expected_out_size: int | None = None) -> bytes:
    """Descompone un bloque LZO1X crudo (formato 1x-1, sin cabecera).

    Es la variante que usa Bohemia en los mipmaps con la bandera 0x8000 del
    ancho. Puerto de ``lzo1x_decompress_safe``: los punteros se modelan como
    índices y cada acceso se valida.
    """
    n = len(data)
    if n == 0:
        raise GamemapError("bloque LZO vacío")
    out = bytearray()
    ip = 0

    def literals(count: int) -> None:
        nonlocal ip
        if count < 0 or ip + count > n:
            raise GamemapError(f"LZO1X corrupto: literales fuera de rango en {ip}")
        out.extend(data[ip:ip + count])
        ip += count

    def copy_match(pos: int, length: int) -> None:
        if pos < 0 or pos >= len(out):
            raise GamemapError(
                f"LZO1X corrupto: distancia de match {pos} fuera de rango "
                f"(salida {len(out)})"
            )
        for _ in range(length):
            out.append(out[pos])
            pos += 1

    def extended(base: int) -> int:
        nonlocal ip
        t = 0
        while ip < n and data[ip] == 0:
            t += 255
            ip += 1
        if ip >= n:
            raise GamemapError("LZO1X corrupto: longitud extendida truncada")
        t += base + data[ip]
        ip += 1
        return t

    def do_match(t: int) -> bool:
        """Un match; devuelve True si era el fin de stream."""
        nonlocal ip
        if t >= 64:
            if ip >= n:
                raise GamemapError("LZO1X corrupto: offset truncado")
            pos = len(out) - 1 - ((t >> 2) & 7) - (data[ip] << 3)
            ip += 1
            copy_match(pos, (t >> 5) + 1)
        elif t >= 32:
            t &= 31
            if t == 0:
                t = extended(31)
            if ip + 2 > n:
                raise GamemapError("LZO1X corrupto: offset truncado")
            off = data[ip] | (data[ip + 1] << 8)
            ip += 2
            copy_match(len(out) - 1 - (off >> 2), t + 2)
        elif t >= 16:
            high = (t & 8) << 11
            t &= 7
            if t == 0:
                t = extended(7)
            if ip + 2 > n:
                raise GamemapError("LZO1X corrupto: offset truncado")
            off = data[ip] | (data[ip + 1] << 8)
            ip += 2
            pos = len(out) - high - (off >> 2)
            if pos == len(out):
                return True  # fin de stream
            copy_match(pos - 0x4000, t + 2)
        else:
            if ip >= n:
                raise GamemapError("LZO1X corrupto: offset truncado")
            pos = len(out) - 1 - (t >> 2) - (data[ip] << 2)
            ip += 1
            copy_match(pos, 2)
        return False

    t = data[ip]
    ip += 1
    if t > 17:
        t -= 17
        literals(t)
        if ip >= n:
            raise GamemapError("LZO1X corrupto: fin antes del primer match")
        t = data[ip]
        ip += 1
        if t < 16:
            # M2 de 3 bytes justo tras los literales iniciales.
            if ip >= n:
                raise GamemapError("LZO1X corrupto: offset truncado")
            pos = len(out) - (1 + _M2_MAX_OFFSET) - (t >> 2) - (data[ip] << 2)
            ip += 1
            copy_match(pos, 3)
            t = data[ip - 2] & 3
            if t == 0:
                if ip >= n:
                    return _lzo_finish(out, expected_out_size)
                t = data[ip]
                ip += 1
            else:
                literals(t)
                if ip >= n:
                    return _lzo_finish(out, expected_out_size)
                t = data[ip]
                ip += 1

    while True:
        if t < 16:
            if t == 0:
                t = extended(15)
            literals(t + 3)
            if ip >= n:
                break
            t = data[ip]
            ip += 1
            if t < 16:
                if ip >= n:
                    raise GamemapError("LZO1X corrupto: offset truncado")
                pos = len(out) - (1 + _M2_MAX_OFFSET) - (t >> 2) - (data[ip] << 2)
                ip += 1
                copy_match(pos, 3)
                t = data[ip - 2] & 3
                if t == 0:
                    if ip >= n:
                        break
                    t = data[ip]
                    ip += 1
                    continue
                literals(t)
                if ip >= n:
                    break
                t = data[ip]
                ip += 1

        while True:
            if do_match(t):
                return _lzo_finish(out, expected_out_size)
            if ip < 2:
                raise GamemapError("LZO1X corrupto: sin byte de match_done")
            # Los dos bits bajos del último byte de offset codifican el
            # número de literales que siguen al match.
            t = data[ip - 2] & 3
            if t == 0:
                if ip >= n:
                    return _lzo_finish(out, expected_out_size)
                t = data[ip]
                ip += 1
                break
            literals(t)
            if ip >= n:
                return _lzo_finish(out, expected_out_size)
            t = data[ip]
            ip += 1

    return _lzo_finish(out, expected_out_size)


def _lzo_finish(out: bytearray, limit: int | None) -> bytes:
    if limit is not None and len(out) < limit:
        raise GamemapError(
            f"LZO1X descomprimió {len(out)} bytes, se esperaban {limit}"
        )
    if limit is not None and len(out) > limit:
        del out[limit:]
    return bytes(out)


# ---------------------------------------------------------------------------
# LZSS (variante Bohemia)
# ---------------------------------------------------------------------------
def lzss_decompress(data: bytes, expected_out_size: int) -> bytes:
    """LZSS con anillo de 4096 inicializado a 0x20 (espacio), como BI."""
    ring = bytearray(b"\x20" * 0x1000)
    out = bytearray()
    sz_in = len(data)
    pi = 0
    r = 0
    flags = 0

    while pi < sz_in and len(out) < expected_out_size:
        flags >>= 1
        if (flags & 0x100) == 0:
            if pi >= sz_in:
                break
            flags = data[pi] | 0xFF00
            pi += 1
        if flags & 1:
            if pi >= sz_in:
                break
            c = data[pi]
            pi += 1
            out.append(c)
            ring[r] = c
            r = (r + 1) & 0xFFF
        else:
            if pi + 1 >= sz_in:
                break
            i = data[pi]
            j = data[pi + 1]
            pi += 2
            i |= (j & 0xF0) << 4
            length = (j & 0x0F) + 3
            pos = r - i
            for _ in range(length):
                c = ring[pos & 0xFFF]
                pos += 1
                out.append(c)
                ring[r] = c
                r = (r + 1) & 0xFFF
                if len(out) >= expected_out_size:
                    break
    return bytes(out)


# ---------------------------------------------------------------------------
# Raster y PAA
# ---------------------------------------------------------------------------
@dataclass
class Raster:
    width: int
    height: int
    channels: int
    data: bytes

    def pixel(self, x: int, y: int) -> tuple[int, ...]:
        index = (y * self.width + x) * self.channels
        return tuple(self.data[index:index + self.channels])

    def rgb(self, x: int, y: int) -> tuple[int, int, int]:
        index = (y * self.width + x) * self.channels
        return (self.data[index], self.data[index + 1], self.data[index + 2])

    def alpha(self, x: int, y: int) -> int:
        if self.channels < 4:
            return 255
        return self.data[(y * self.width + x) * self.channels + 3]


PAA_DXT1 = 0xFF01
PAA_DXT2 = 0xFF02
PAA_DXT3 = 0xFF03
PAA_DXT4 = 0xFF04
PAA_DXT5 = 0xFF05
PAA_RGBA5551 = 0x1555
PAA_RGBA4444 = 0x4444
PAA_LUMALPHA = 0x8080
PAA_RGBA8888 = 0x8888
PAA_INDEX_PAL = 0x4747

PAA_TYPE_NAMES = {
    PAA_DXT1: "DXT1",
    PAA_DXT2: "DXT2",
    PAA_DXT3: "DXT3",
    PAA_DXT4: "DXT4",
    PAA_DXT5: "DXT5",
    PAA_RGBA5551: "RGBA5551",
    PAA_RGBA4444: "RGBA4444",
    PAA_LUMALPHA: "LuminanceAlpha",
    PAA_RGBA8888: "RGBA8888",
    PAA_INDEX_PAL: "IndexPalette",
}

_DXT_TYPES = {PAA_DXT1, PAA_DXT2, PAA_DXT3, PAA_DXT4, PAA_DXT5}


@dataclass
class PaaMipmap:
    width: int
    height: int
    data_size: int
    data: bytes
    lzo: bool = False


@dataclass
class PaaFile:
    type_code: int
    tags: dict[str, bytes] = field(default_factory=dict)
    mipmaps: list[PaaMipmap] = field(default_factory=list)

    @property
    def type_name(self) -> str:
        return PAA_TYPE_NAMES.get(self.type_code, f"0x{self.type_code:04X}")

    def largest(self) -> PaaMipmap:
        if not self.mipmaps:
            raise GamemapError("PAA sin mipmaps")
        return self.mipmaps[0]

    @property
    def average_color(self) -> tuple[int, int, int] | None:
        """Tag ``AVGC``: media de los píxeles opacos (los stubs no lo traen)."""
        raw = self.tags.get("AVGC")
        if raw and len(raw) >= 3:
            return (raw[0], raw[1], raw[2])
        return None


def parse_paa(data: bytes) -> PaaFile:
    """Índice de un PAA: tipo, tags ``GGAT`` y mipmaps.

    El layout real de BI intercala cabecera y datos de cada mipmap:
    ``[tags][0][hdr mip0][datos mip0][hdr mip1][datos mip1]...``.
    """
    if len(data) < 2:
        raise GamemapError("PAA vacío")
    type_code = struct.unpack_from("<H", data, 0)[0]
    if type_code == PAA_INDEX_PAL:
        raise GamemapError("PAA con paleta indexada (0x4747) no soportado")
    paa = PaaFile(type_code=type_code)
    pos = 2

    # Tags: mientras no venga un u16 cero. Cada tag: "GGAT" + nombre LE + u32 + datos.
    while pos + 2 <= len(data):
        marker = struct.unpack_from("<H", data, pos)[0]
        if marker == 0:
            pos += 2
            break
        if pos + 12 > len(data) or data[pos:pos + 4] != b"GGAT":
            raise GamemapError(f"tag PAA inválido en offset {pos}")
        name = data[pos + 4:pos + 8][::-1].decode("ascii", "replace").strip("\x00")
        size = struct.unpack_from("<I", data, pos + 8)[0]
        pos += 12
        if pos + size > len(data):
            raise GamemapError("tag PAA truncado")
        paa.tags[name] = data[pos:pos + size]
        pos += size

    while pos + 4 <= len(data):
        width, height = struct.unpack_from("<HH", data, pos)
        if width == 0 and height == 0:
            break
        pos += 4
        if pos + 3 > len(data):
            raise GamemapError("cabecera de mipmap truncada")
        size = data[pos] | (data[pos + 1] << 8) | (data[pos + 2] << 16)
        pos += 3
        lzo = False
        real_width = width
        if type_code in _DXT_TYPES and (width & 0x8000):
            lzo = True
            real_width = width & 0x7FFF
        if size == 0:
            paa.mipmaps.append(PaaMipmap(real_width, height, 0, b"", lzo))
            continue
        if pos + size > len(data):
            raise GamemapError("datos de mipmap truncados")
        paa.mipmaps.append(PaaMipmap(real_width, height, size, data[pos:pos + size], lzo))
        pos += size

    if not paa.mipmaps:
        raise GamemapError("PAA sin mipmaps")
    return paa


@dataclass(frozen=True)
class PaaMipInfo:
    """Cabecera de un mipmap dentro de un PBO (sin sus datos)."""

    width: int
    height: int
    size: int
    offset: int  # offset absoluto del payload en el fichero PBO
    lzo: bool = False


def read_paa_info(reader: PboReader, entry: PboEntry) -> tuple[int, list[PaaMipInfo]]:
    """Índice de un PAA dentro del PBO leyendo solo cabeceras.

    Se salta los tags y los datos de cada mipmap con ``seek``: para analizar
    una rejilla de 1024 teselas no se leen los ~146 MB de mipmaps completos,
    solo unas decenas de bytes por tesela.
    """
    start = reader.entry_offset(entry)
    end = start + entry.size
    infos: list[PaaMipInfo] = []
    with open(reader.path, "rb") as handle:
        handle.seek(start)
        head = handle.read(2)
        if len(head) != 2:
            raise GamemapError(f"PAA truncado: {entry.name}")
        type_code = struct.unpack("<H", head)[0]
        if type_code == PAA_INDEX_PAL:
            raise GamemapError(f"PAA con paleta indexada (0x4747) no soportado: {entry.name}")

        while handle.tell() + 2 <= end:
            raw = handle.read(2)
            if len(raw) != 2:
                raise GamemapError(f"PAA truncado en los tags: {entry.name}")
            if struct.unpack("<H", raw)[0] == 0:
                break
            rest = handle.read(10)  # "AT", nombre LE (4) y tamaño u32
            if len(rest) != 10 or raw + rest[:2] != b"GGAT":
                raise GamemapError(f"tag PAA inválido en {entry.name}")
            size = struct.unpack("<I", rest[6:10])[0]
            if handle.tell() + size > end:
                raise GamemapError(f"tag PAA truncado: {entry.name}")
            handle.seek(size, 1)

        while handle.tell() + 4 <= end:
            raw = handle.read(4)
            if len(raw) != 4:
                raise GamemapError(f"cabecera de mipmap truncada: {entry.name}")
            width, height = struct.unpack("<HH", raw)
            if width == 0 and height == 0:
                break
            size_raw = handle.read(3)
            if len(size_raw) != 3:
                raise GamemapError(f"cabecera de mipmap truncada: {entry.name}")
            size = size_raw[0] | (size_raw[1] << 8) | (size_raw[2] << 16)
            lzo = False
            real_width = width
            if type_code in _DXT_TYPES and (width & 0x8000):
                lzo = True
                real_width = width & 0x7FFF
            offset = handle.tell()
            if offset + size > end:
                raise GamemapError(f"datos de mipmap truncados: {entry.name}")
            infos.append(PaaMipInfo(real_width, height, size, offset, lzo))
            handle.seek(size, 1)

    if not infos:
        raise GamemapError(f"PAA sin mipmaps: {entry.name}")
    return type_code, infos


def _expected_raw_size(type_code: int, width: int, height: int) -> int:
    if type_code == PAA_DXT1:
        return max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * 8
    if type_code in (PAA_DXT2, PAA_DXT3, PAA_DXT4, PAA_DXT5):
        return max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * 16
    if type_code == PAA_RGBA8888:
        return width * height * 4
    return width * height * 2


def _expand565(color: int) -> tuple[int, int, int]:
    r = (color >> 11) & 0x1F
    g = (color >> 5) & 0x3F
    b = color & 0x1F
    return ((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))


def _color_table(c0: int, c1: int, alpha_mode: bool) -> list[tuple[int, int, int]]:
    a = _expand565(c0)
    b = _expand565(c1)
    if not alpha_mode or c0 > c1:
        mid1 = ((2 * a[0] + b[0]) // 3, (2 * a[1] + b[1]) // 3, (2 * a[2] + b[2]) // 3)
        mid2 = ((a[0] + 2 * b[0]) // 3, (a[1] + 2 * b[1]) // 3, (a[2] + 2 * b[2]) // 3)
        return [a, b, mid1, mid2]
    mid = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2, (a[2] + b[2]) // 2)
    return [a, b, mid, (0, 0, 0)]


def decode_dxt1(data: bytes, width: int, height: int) -> Raster:
    """DXT1 a RGBA. El modo de 3 colores da al índice 3 alfa 0 (1 bit)."""
    blocks_x = max(1, (width + 3) // 4)
    blocks_y = max(1, (height + 3) // 4)
    expected = blocks_x * blocks_y * 8
    if len(data) < expected:
        raise GamemapError(f"DXT1 truncado: {len(data)} < {expected}")
    out = bytearray(width * height * 4)
    stride = width * 4
    pos = 0
    for by in range(blocks_y):
        y0 = by * 4
        for bx in range(blocks_x):
            c0, c1, bits = struct.unpack_from("<HHI", data, pos)
            pos += 8
            colors = _color_table(c0, c1, True)
            transparent = c0 <= c1
            x0 = bx * 4
            for row in range(4):
                y = y0 + row
                if y >= height:
                    break
                base = y * stride + x0 * 4
                packed = (bits >> (row * 8)) & 0xFF
                for col in range(4):
                    x = x0 + col
                    if x >= width:
                        break
                    index = (packed >> (col * 2)) & 3
                    r, g, b = colors[index]
                    offset = base + col * 4
                    out[offset] = r
                    out[offset + 1] = g
                    out[offset + 2] = b
                    out[offset + 3] = 0 if (transparent and index == 3) else 255
    return Raster(width, height, 4, bytes(out))


def _alpha_table(a0: int, a1: int) -> list[int]:
    if a0 > a1:
        return [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
    return [a0, a1] + [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255]


def decode_dxt3(data: bytes, width: int, height: int) -> Raster:
    blocks_x = max(1, (width + 3) // 4)
    blocks_y = max(1, (height + 3) // 4)
    expected = blocks_x * blocks_y * 16
    if len(data) < expected:
        raise GamemapError(f"DXT3 truncado: {len(data)} < {expected}")
    out = bytearray(width * height * 4)
    stride = width * 4
    pos = 0
    for by in range(blocks_y):
        y0 = by * 4
        for bx in range(blocks_x):
            abits = int.from_bytes(data[pos:pos + 8], "little")
            pos += 8
            c0, c1, bits = struct.unpack_from("<HHI", data, pos)
            pos += 8
            colors = _color_table(c0, c1, False)
            x0 = bx * 4
            for row in range(4):
                y = y0 + row
                if y >= height:
                    break
                packed = (bits >> (row * 8)) & 0xFF
                base = y * stride + x0 * 4
                for col in range(4):
                    x = x0 + col
                    if x >= width:
                        break
                    r, g, b = colors[(packed >> (col * 2)) & 3]
                    offset = base + col * 4
                    out[offset] = r
                    out[offset + 1] = g
                    out[offset + 2] = b
                    out[offset + 3] = ((abits >> ((row * 4 + col) * 4)) & 0xF) * 17
    return Raster(width, height, 4, bytes(out))


def decode_dxt5(data: bytes, width: int, height: int) -> Raster:
    blocks_x = max(1, (width + 3) // 4)
    blocks_y = max(1, (height + 3) // 4)
    expected = blocks_x * blocks_y * 16
    if len(data) < expected:
        raise GamemapError(f"DXT5 truncado: {len(data)} < {expected}")
    out = bytearray(width * height * 4)
    stride = width * 4
    pos = 0
    for by in range(blocks_y):
        y0 = by * 4
        for bx in range(blocks_x):
            a0 = data[pos]
            a1 = data[pos + 1]
            abits = int.from_bytes(data[pos + 2:pos + 8], "little")
            pos += 8
            c0, c1, bits = struct.unpack_from("<HHI", data, pos)
            pos += 8
            alpha = _alpha_table(a0, a1)
            colors = _color_table(c0, c1, False)
            x0 = bx * 4
            for row in range(4):
                y = y0 + row
                if y >= height:
                    break
                packed = (bits >> (row * 8)) & 0xFF
                apacked = (abits >> (row * 12)) & 0xFFF
                base = y * stride + x0 * 4
                for col in range(4):
                    x = x0 + col
                    if x >= width:
                        break
                    r, g, b = colors[(packed >> (col * 2)) & 3]
                    offset = base + col * 4
                    out[offset] = r
                    out[offset + 1] = g
                    out[offset + 2] = b
                    out[offset + 3] = alpha[(apacked >> (col * 3)) & 7]
    return Raster(width, height, 4, bytes(out))


def _decode_packed_16(data: bytes, width: int, height: int, mode: str) -> Raster:
    if len(data) < width * height * 2:
        raise GamemapError("datos 16-bit truncados")
    out = bytearray(width * height * 4)
    index = 0
    for pixel in struct.iter_unpack("<H", data[:width * height * 2]):
        value = pixel[0]
        if mode == "rgba4444":
            out[index] = ((value >> 12) & 0xF) * 17
            out[index + 1] = ((value >> 8) & 0xF) * 17
            out[index + 2] = ((value >> 4) & 0xF) * 17
            out[index + 3] = (value & 0xF) * 17
        elif mode == "rgba5551":
            out[index] = ((value >> 10) & 0x1F) * 255 // 31
            out[index + 1] = ((value >> 5) & 0x1F) * 255 // 31
            out[index + 2] = (value & 0x1F) * 255 // 31
            out[index + 3] = 255 if value & 0x8000 else 0
        else:  # lumalpha
            lum = value & 0xFF
            out[index] = lum
            out[index + 1] = lum
            out[index + 2] = lum
            out[index + 3] = (value >> 8) & 0xFF
        index += 4
    return Raster(width, height, 4, bytes(out))


def decode_paa_mipmap(data: bytes, mip_index: int = 0) -> Raster:
    """Decodifica un PAA (mipmap 0 por defecto) a un :class:`Raster` RGBA."""
    paa = parse_paa(data)
    if mip_index >= len(paa.mipmaps):
        raise GamemapError(f"el PAA solo tiene {len(paa.mipmaps)} mipmaps")
    return _decode_mipmap(paa, mip_index)


def _decode_mipmap(paa: PaaFile, mip_index: int) -> Raster:
    mip = paa.mipmaps[mip_index]
    return _decode_payload(paa.type_code, mip.width, mip.height, mip.data, mip.lzo)


def _decode_payload(
    type_code: int, width: int, height: int, data: bytes, lzo: bool
) -> Raster:
    raw_size = _expected_raw_size(type_code, width, height)

    if type_code in _DXT_TYPES:
        if lzo:
            raw = lzo1x_decompress(data, raw_size)
        else:
            raw = data
        if len(raw) < raw_size:
            raw = raw + b"\x00" * (raw_size - len(raw))
        if type_code == PAA_DXT1:
            return decode_dxt1(raw, width, height)
        if type_code in (PAA_DXT2, PAA_DXT3):
            return decode_dxt3(raw, width, height)
        return decode_dxt5(raw, width, height)

    # Formatos sin compresión DXT: BI los guarda con LZSS salvo que ya
    # ocupen el tamaño crudo exacto.
    if len(data) == raw_size:
        raw = data
    else:
        raw = lzss_decompress(data, raw_size)
        if len(raw) < raw_size:
            raw = raw + b"\x00" * (raw_size - len(raw))
    if type_code == PAA_RGBA4444:
        return _decode_packed_16(raw, width, height, "rgba4444")
    if type_code == PAA_RGBA5551:
        return _decode_packed_16(raw, width, height, "rgba5551")
    if type_code == PAA_LUMALPHA:
        return _decode_packed_16(raw, width, height, "lumalpha")
    if type_code == PAA_RGBA8888:
        return Raster(width, height, 4, raw[:width * height * 4])
    raise GamemapError(f"tipo PAA no soportado: {PAA_TYPE_NAMES.get(type_code, f'0x{type_code:04X}')}")


def _pick_mip_index(widths: list[int], target_width: int | None) -> int:
    """Mipmap de resolución más cercana al destino (distancia logarítmica).

    Para 4096 px cada tesela ocupa ~137 px y el mipmap de 128 (4 m/px) está
    más cerca que el de 256; al componer con vecino más cercano, 128 apenas
    se reescala y evita el aliasing de reducir 256 a la mitad. Además decodifica
    4x menos píxeles por tesela.
    """
    if target_width is None or target_width <= 0:
        return 0
    best = 0
    best_distance: float | None = None
    for index, width in enumerate(widths):
        if width <= 0:
            continue
        distance = abs(math.log2(width / target_width))
        if best_distance is None or distance < best_distance - 1e-9:
            best = index
            best_distance = distance
    return best


def pick_mipmap(paa: PaaFile, target_width: int | None) -> int:
    """Índice del mipmap de resolución más cercana a ``target_width``."""
    return _pick_mip_index([mip.width for mip in paa.mipmaps], target_width)


def read_paa_mipmap(
    reader: PboReader, entry: PboEntry, target_width: int | None = None
) -> tuple[Raster, int, int]:
    """Decodifica un PAA del PBO leyendo solo el mipmap necesario.

    Devuelve ``(raster, índice de mipmap, ancho del mipmap)``. Para un mapa
    de 4096 px cada tesela necesita ~137 px: se lee el mipmap de 256 (unos
    27 KB) y nunca el de 512 (unos 145 KB) ni el resto de la entrada.
    """
    type_code, infos = read_paa_info(reader, entry)
    index = _pick_mip_index([mip.width for mip in infos], target_width)
    mip = infos[index]
    data = reader.read_at(mip.offset, mip.size, entry.name) if mip.size else b""
    return _decode_payload(type_code, mip.width, mip.height, data, mip.lzo), index, mip.width


def decode_paa_image(data: bytes, target_width: int | None = None) -> tuple[Raster, int]:
    """Decodifica el mipmap adecuado para un ancho destino.

    Devuelve ``(raster, índice de mipmap)``. Con ``target_width`` mayor que
    el mipmap mayor se usa el mayor disponible.
    """
    paa = parse_paa(data)
    index = pick_mipmap(paa, target_width)
    return _decode_mipmap(paa, index), index


decode_paa = decode_paa_mipmap


# ---------------------------------------------------------------------------
# PNG
# ---------------------------------------------------------------------------
def encode_png(width: int, height: int, pixels: bytes, channels: int = 3) -> bytes:
    """PNG RGB (channels=3) o RGBA (4) con filtro 0 por fila."""
    if width <= 0 or height <= 0:
        raise GamemapError("dimensiones PNG inválidas")
    if channels not in (3, 4):
        raise GamemapError("solo se escriben PNG RGB o RGBA")
    stride = width * channels
    if len(pixels) < stride * height:
        raise GamemapError("faltan píxeles para el PNG")
    color_type = 2 if channels == 3 else 6
    raw = bytearray((stride + 1) * height)
    for y in range(height):
        src = y * stride
        dst = y * (stride + 1)
        raw[dst] = 0
        raw[dst + 1:dst + 1 + stride] = pixels[src:src + stride]

    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(
            ">I", zlib.crc32(body) & 0xFFFFFFFF
        )

    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            chunk(b"IHDR", header),
            chunk(b"IDAT", zlib.compress(bytes(raw), 6)),
            chunk(b"IEND", b""),
        ]
    )


def write_png(
    path: str | os.PathLike[str], width: int, height: int, pixels: bytes, channels: int = 3
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(encode_png(width, height, pixels, channels))
    return target


# ---------------------------------------------------------------------------
# Rejilla de teselas
# ---------------------------------------------------------------------------
_TILE_RE = re.compile(r"(?:^|\\)S_(\d+)_(\d+)_lco\.paa$", re.IGNORECASE)


@dataclass
class TileGrid:
    """Teselas ``S_<i>_<j>_lco.paa``.

    ``i`` es la columna (oeste -> este) y ``j`` la fila (norte -> sur).
    """

    tiles: dict[tuple[int, int], str]

    @property
    def i_values(self) -> list[int]:
        return sorted({key[0] for key in self.tiles})

    @property
    def j_values(self) -> list[int]:
        return sorted({key[1] for key in self.tiles})

    @property
    def columns(self) -> int:
        return len(self.i_values)

    @property
    def rows(self) -> int:
        return len(self.j_values)

    @property
    def shape(self) -> tuple[int, int]:
        return self.columns, self.rows


def discover_tiles(names: Iterable[str]) -> TileGrid:
    """Encuentra las teselas ``S_<i>_<j>_lco.paa`` (ceros a la izquierda ok)."""
    found: dict[tuple[int, int], str] = {}
    for name in names:
        match = _TILE_RE.search(name.replace("/", "\\"))
        if not match:
            continue
        key = (int(match.group(1)), int(match.group(2)))
        found.setdefault(key, name)
    if not found:
        raise GamemapError("el PBO no contiene teselas S_<i>_<j>_lco.paa")
    return TileGrid(found)


@dataclass
class TileAnalysis:
    grid: TileGrid
    tile_pixels: int
    overlap: int
    columns_index: int
    flipped_rows: bool
    score: float | None
    samples: int
    stubs: set[tuple[int, int]] = field(default_factory=set)

    @property
    def step(self) -> int:
        return self.tile_pixels - self.overlap

    @property
    def tile_meters(self) -> float:
        """Metros que avanza cada tesela (paso de rejilla)."""
        return WORLD_SIZE / self.grid.columns


def _luma_rows(raster: Raster, size: int) -> list[list[float]]:
    """Rejilla ``size x size`` de luminancias (muestrea por bloques)."""
    step_x = max(1, raster.width // size)
    step_y = max(1, raster.height // size)
    rows: list[list[float]] = []
    data = raster.data
    ch = raster.channels
    w = raster.width
    for gy in range(size):
        row: list[float] = []
        for gx in range(size):
            x = min(raster.width - 1, gx * step_x)
            y = min(raster.height - 1, gy * step_y)
            o = (y * w + x) * ch
            row.append((data[o] + data[o + 1] + data[o + 2]) / 3.0)
        rows.append(row)
    return rows


def _edge_content(rows: list[list[float]], axis: str, side: str, threshold: float = 10.0) -> bool:
    size = len(rows)
    hits = 0
    if axis == "x":
        x = size - 1 if side == "end" else 0
        for r in range(size):
            if rows[r][x] > threshold:
                hits += 1
    else:
        y = size - 1 if side == "end" else 0
        for c in range(size):
            if rows[y][c] > threshold:
                hits += 1
    return hits >= max(2, size // 8)


def _seam_diff(a: list[list[float]], b: list[list[float]], axis: str, shift: int) -> float | None:
    """Diferencia media entre el borde final de ``a`` y el inicial de ``b``."""
    size = len(a)
    total = 0.0
    count = 0
    for t in range(size):
        for d in range(shift):
            if axis == "x":
                pa = a[t][size - shift + d]
                pb = b[t][d]
            else:
                pa = a[size - shift + d][t]
                pb = b[d][t]
            if pa > 10.0 and pb > 10.0:
                total += abs(pa - pb)
                count += 1
    if count < 8:
        return None
    return total / count


def analyse_tiles(reader: PboReader, grid: TileGrid, sample_size: int = 64) -> TileAnalysis:
    """Mide tamaño de tesela y solape mirando las costuras de los vecinos.

    Lee solo las cabeceras de los PAA (unas decenas de bytes por tesela) y el
    mipmap de la miniatura; nunca los 146 MB de mipmaps completos del PBO de
    281 MB. La orientación es la convención de DayZ (primer índice = columna
    oeste->este, segundo = fila norte->sur), comprobada con este PBO en
    ``ENTREGA-GAMEMAP.md``.
    """
    entries: dict[tuple[int, int], PboEntry] = {}
    widths: dict[tuple[int, int], int] = {}
    tile_pixels = 0
    for key, name in grid.tiles.items():
        entry = reader.find(name)
        if entry is None:
            raise GamemapError(f"tesela no encontrada en el PBO: {name}")
        _type_code, infos = read_paa_info(reader, entry)
        width = max(mip.width for mip in infos)
        entries[key] = entry
        widths[key] = width
        tile_pixels = max(tile_pixels, width)
    if tile_pixels <= 0:
        raise GamemapError("teselas sin mipmaps")

    size = max(4, min(sample_size, tile_pixels) // 4 * 4)
    stubs = {key for key, width in widths.items() if width * 4 < tile_pixels}
    thumbnails: dict[tuple[int, int], list[list[float]]] = {}
    for key, entry in entries.items():
        if key in stubs:
            continue  # sin contenido (4x4 en una rejilla de 512)
        raster, _, _ = read_paa_mipmap(reader, entry, size)
        thumbnails[key] = _luma_rows(raster, size)

    pairs: list[tuple[list[list[float]], list[list[float]], str]] = []
    for (i, j), rows in thumbnails.items():
        for neighbour, axis in (((i + 1, j), "x"), ((i, j + 1), "y")):
            other = thumbnails.get(neighbour)
            if other is None:
                continue
            if axis == "x":
                ok = _edge_content(rows, "x", "end") and _edge_content(other, "x", "start")
            else:
                ok = _edge_content(rows, "y", "end") and _edge_content(other, "y", "start")
            if ok:
                pairs.append((rows, other, axis))

    best_overlap = 0
    best_score: float | None = None
    candidates = sorted({1, 2, 4, size // 16, size // 8, size // 4, size // 2})
    for shift in candidates:
        if shift <= 0:
            continue
        scores = []
        for a, b, axis in pairs[:24]:
            diff = _seam_diff(a, b, axis, shift)
            if diff is not None:
                scores.append(diff)
        if not scores:
            continue
        mean = sum(scores) / len(scores)
        if mean <= 2.0 and (best_score is None or mean < best_score - 0.001):
            best_overlap = shift
            best_score = mean

    if tile_pixels and size:
        best_overlap = max(0, int(round(best_overlap * tile_pixels / size)))

    return TileAnalysis(
        grid=grid,
        tile_pixels=tile_pixels,
        overlap=best_overlap,
        columns_index=1,
        flipped_rows=False,
        score=best_score,
        samples=len(pairs),
        stubs=stubs,
    )


# ---------------------------------------------------------------------------
# Montaje
# ---------------------------------------------------------------------------
@dataclass
class AssemblyInfo:
    grid: TileGrid
    width: int
    height: int
    tile_pixels: int
    overlap: int
    columns_index: int
    flipped_rows: bool
    tile_meters: float
    source: str
    analysis_score: float | None = None

    def describe(self) -> str:
        axis = (
            "primer índice = columna"
            if self.columns_index == 1
            else "primer índice = fila"
        )
        filas = "sur a norte" if self.flipped_rows else "norte a sur"
        return (
            f"rejilla {self.grid.columns}x{self.grid.rows} teselas, "
            f"tesela {self.tile_pixels} px ({self.tile_meters:.0f} m), "
            f"solape {self.overlap} px, {axis}, filas {filas}, "
            f"origen {self.source}, salida {self.width}x{self.height} px"
        )


def _tile_xy(key: tuple[int, int], analysis: TileAnalysis) -> tuple[int, int]:
    """Posición (x, y) en píxeles de la esquina NO de la tesela."""
    i, j = key
    grid = analysis.grid
    if analysis.columns_index == 1:
        col = grid.i_values.index(i)
        row = grid.j_values.index(j)
    else:
        col = grid.j_values.index(j)
        row = grid.i_values.index(i)
    if analysis.flipped_rows:
        row = grid.rows - 1 - row
    return col * analysis.step, row * analysis.step


def _composite(
    canvas: bytearray,
    canvas_w: int,
    canvas_h: int,
    tile: Raster,
    x0: int,
    y0: int,
    width: int,
    height: int,
) -> None:
    """Copia ``tile`` escalado (vecino) en el lienzo respetando el alfa."""
    if width <= 0 or height <= 0:
        return
    data = tile.data
    tw, th, ch = tile.width, tile.height, tile.channels
    x_start, x_stop = max(0, -x0), min(width, canvas_w - x0)
    y_start, y_stop = max(0, -y0), min(height, canvas_h - y0)
    if x_start >= x_stop or y_start >= y_stop:
        return
    cols = [min(tw - 1, x * tw // width) * ch for x in range(x_start, x_stop)]
    for y in range(y_start, y_stop):
        src_row = min(th - 1, y * th // height) * tw * ch
        d = ((y0 + y) * canvas_w + x0 + x_start) * 3
        for col in cols:
            s = src_row + col
            if ch != 4 or data[s + 3] >= 128:
                canvas[d] = data[s]
                canvas[d + 1] = data[s + 1]
                canvas[d + 2] = data[s + 2]
            d += 3


def assemble_map(
    reader: PboReader,
    max_size: int = DEFAULT_MAX_SIZE,
    *,
    analysis: TileAnalysis | None = None,
) -> tuple[bytes, int, int, AssemblyInfo]:
    """Monta el mundo completo (norte arriba), con ``max_size`` como máximo.

    Devuelve ``(pixels_rgb, width, height, info)``. La imagen se compone solo
    con las teselas ``S_<i>_<j>_lco`` del PBO de datos del mundo, con el
    solape medido en las costuras y recortando lo que sobra a la derecha y
    abajo (lienzo = columnas * paso).
    """
    grid = discover_tiles(reader.names())
    if analysis is None:
        analysis = analyse_tiles(reader, grid)

    # El mundo son columnas*filas pasos; la última tesela sobresale
    # `overlap` px y _composite lo recorta.
    native_w = analysis.step * grid.columns
    native_h = analysis.step * grid.rows
    if native_w <= 0 or native_h <= 0:
        raise GamemapError("rejilla de teselas vacía")
    scale = min(1.0, float(max_size) / max(native_w, native_h))
    width = max(1, int(round(native_w * scale)))
    height = max(1, int(round(native_h * scale)))
    canvas = bytearray(width * height * 3)

    span_x = native_w
    span_y = native_h
    tile_px_x = max(1, int(round(analysis.tile_pixels * width / span_x)))
    tile_px_y = max(1, int(round(analysis.tile_pixels * height / span_y)))
    for key, name in sorted(grid.tiles.items()):
        if key in analysis.stubs:
            continue  # stub sin contenido (8x8 en el PBO del servidor)
        entry = reader.find(name)
        if entry is None:
            raise GamemapError(f"tesela no encontrada en el PBO: {name}")
        raster, _, _ = read_paa_mipmap(reader, entry, tile_px_x)
        x_native, y_native = _tile_xy(key, analysis)
        _composite(
            canvas,
            width,
            height,
            raster,
            int(round(x_native * width / span_x)),
            int(round(y_native * height / span_y)),
            tile_px_x,
            tile_px_y,
        )

    info = AssemblyInfo(
        grid=grid,
        width=width,
        height=height,
        tile_pixels=analysis.tile_pixels,
        overlap=analysis.overlap,
        columns_index=analysis.columns_index,
        flipped_rows=analysis.flipped_rows,
        tile_meters=analysis.tile_meters,
        source="tiles",
        analysis_score=analysis.score,
    )
    return bytes(canvas), width, height, info


# ---------------------------------------------------------------------------
# Autodetección del juego
# ---------------------------------------------------------------------------
def _steam_roots() -> list[Path]:
    roots: list[Path] = []
    if sys.platform.startswith("win"):
        try:
            import winreg
        except ImportError:  # pragma: no cover
            winreg = None
        if winreg is not None:
            for hive, key in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
            ):
                try:
                    with winreg.OpenKey(hive, key) as handle:
                        for value_name in ("SteamPath", "InstallPath"):
                            try:
                                value, _ = winreg.QueryValueEx(handle, value_name)
                            except OSError:
                                continue
                            if value:
                                roots.append(Path(value))
                except OSError:
                    continue
    else:
        for candidate in (
            Path.home() / ".steam" / "steam",
            Path.home() / ".local" / "share" / "Steam",
        ):
            if candidate.is_dir():
                roots.append(candidate)
    seen: set[str] = set()
    unique: list[Path] = []
    for root in roots:
        text = str(root).lower()
        if text not in seen and root.is_dir():
            seen.add(text)
            unique.append(root)
    return unique


def _library_folders(steam_root: Path) -> list[Path]:
    """Bibliotecas de Steam según ``libraryfolders.vdf`` (parser mínimo)."""
    libraries: list[Path] = [steam_root]
    for candidate in (
        steam_root / "steamapps" / "libraryfolders.vdf",
        steam_root / "config" / "libraryfolders.vdf",
    ):
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in re.finditer(r'"path"\s+"([^"]+)"', text):
            path = Path(match.group(1).replace("\\\\", "\\"))
            if path.is_dir():
                libraries.append(path)
    return libraries


def find_dayz_install() -> Path | None:
    """Carpeta de DayZ (cliente o servidor) según Steam; ``None`` si no está.

    Se prefiere el cliente: el servidor dedicado trae el mismo PBO de datos
    pero con las teselas como stubs de 8x8.
    """
    candidates: list[Path] = []
    for root in _steam_roots():
        for library in _library_folders(root):
            candidates.append(library / "steamapps" / "common" / "DayZ")
            candidates.append(library / "steamapps" / "common" / "DayZServer")
    for candidate in candidates:
        if (candidate / "addons" / DEFAULT_PBO_NAME).is_file():
            return candidate
    return None


def find_map_pbo() -> Path:
    install = find_dayz_install()
    if install is None:
        raise NoGameError(
            "no se encontró DayZ instalado: abre Steam o pasa --pbo con la ruta "
            f"a <DayZ>/addons/{DEFAULT_PBO_NAME}"
        )
    return install / "addons" / DEFAULT_PBO_NAME


def _looks_like_server_pbo(reader: PboReader) -> bool:
    """El PBO del servidor trae las teselas como stubs de 8x8 (172 bytes)."""
    grid = discover_tiles(reader.names())
    names = [name for _key, name in sorted(grid.tiles.items())]
    step = max(1, len(names) // 16)
    widths = []
    for name in names[::step][:16]:
        entry = reader.find(name)
        if entry is None:
            continue
        _type_code, infos = read_paa_info(reader, entry)
        widths.append(max(mip.width for mip in infos))
    if not widths:
        return False
    return max(widths) < MIN_TILE_PIXELS


def generate_map(
    pbo_path: str | os.PathLike[str] | None = None,
    out_path: str | os.PathLike[str] | None = None,
    max_size: int = DEFAULT_MAX_SIZE,
) -> AssemblyInfo:
    """Genera el PNG del mapa. Lanza :class:`GamemapError` si no puede."""
    path = Path(pbo_path) if pbo_path else find_map_pbo()
    reader = PboReader(path)
    if _looks_like_server_pbo(reader):
        raise ServerTexturesError(
            f"{path} parece el PBO del servidor DayZ: sus teselas del mapa son "
            "stubs de 8x8 (172 bytes cada una). Usa el PBO del cliente, en "
            f"<DayZ>/addons/{DEFAULT_PBO_NAME}."
        )
    if out_path is None:
        raise GamemapError("falta la ruta de salida")
    pixels, width, height, info = assemble_map(reader, max_size)
    write_png(out_path, width, height, pixels, 3)
    return info


# ---------------------------------------------------------------------------
# Utilidades de comprobación
# ---------------------------------------------------------------------------
def draw_crosses(
    pixels: bytes,
    width: int,
    height: int,
    marks: Iterable[tuple[float, float]],
    *,
    color: tuple[int, int, int] = (255, 0, 0),
    arm: int = 8,
) -> bytes:
    """Pinta cruces en coordenadas del mundo (metros) sobre una copia."""
    canvas = bytearray(pixels)
    for x_m, y_m in marks:
        x = int(round(x_m / WORLD_SIZE * width))
        y = int(round((WORLD_SIZE - y_m) / WORLD_SIZE * height))
        for d in range(-arm, arm + 1):
            for px, py in ((x + d, y), (x, y + d)):
                if 0 <= px < width and 0 <= py < height:
                    offset = (py * width + px) * 3
                    canvas[offset:offset + 3] = bytes(color)
    return bytes(canvas)


# ---------------------------------------------------------------------------
# Servicio para el cliente portable
# ---------------------------------------------------------------------------
class MapService:
    """Genera ``map.png`` desde el DayZ local, una sola vez y en segundo plano.

    Estados de :meth:`status`:

    - ``200`` con los bytes del PNG: listo.
    - ``503`` sin cuerpo y ``Retry-After`` en segundos: generándose.
    - ``404``: no hay DayZ instalado (o el PBO es el del servidor).
    - ``500`` con el mensaje: falló la generación.
    """

    def __init__(
        self,
        cache_path: str | os.PathLike[str],
        *,
        pbo_path: str | os.PathLike[str] | None = None,
        max_size: int = 2048,
    ):
        self.cache_path = Path(cache_path)
        self.pbo_path = Path(pbo_path) if pbo_path else None
        self.max_size = max_size
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state = "idle"
        self._error: str | None = None

    @property
    def state(self) -> str:
        return self._state

    def ensure_started(self) -> None:
        """Arranca la generación si nadie lo hizo; nunca bloquea."""
        with self._lock:
            if self._thread is not None or self._state == "ready":
                return
            self._thread = threading.Thread(target=self._run, name="sgp-map", daemon=True)
            self._thread.start()

    def status(self) -> tuple[int, bytes | None, int | None]:
        self.ensure_started()
        if self._state == "ready":
            try:
                return 200, self.cache_path.read_bytes(), None
            except OSError as exc:
                return 500, str(exc).encode("utf-8"), None
        if self._state in ("running", "idle"):
            return 503, None, 3
        if self._state == "nogame":
            return 404, None, None
        return 500, (self._error or "error desconocido").encode("utf-8"), None

    def _run(self) -> None:
        with self._lock:
            self._state = "running"
        try:
            path = self.pbo_path or find_map_pbo()
            reader = PboReader(path)
            if _looks_like_server_pbo(reader):
                with self._lock:
                    self._state = "nogame"
                    self._error = "el PBO encontrado es el del servidor (teselas stub)"
                return
            pixels, width, height, _info = assemble_map(reader, self.max_size)
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_bytes(encode_png(width, height, pixels, 3))
            with self._lock:
                self._state = "ready"
        except NoGameError:
            with self._lock:
                self._state = "nogame"
        except (GamemapError, OSError, KeyError) as exc:
            with self._lock:
                self._state = "failed"
                self._error = str(exc)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def cli_main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m sgpanel map-from-game",
        description="Genera un PNG del mapa de Chernarus desde tu DayZ.",
    )
    parser.add_argument(
        "--pbo",
        help=f"ruta de {DEFAULT_PBO_NAME} (por defecto autodetecta Steam)",
    )
    parser.add_argument("--out", required=True, help="PNG de salida")
    parser.add_argument("--max-size", type=int, default=DEFAULT_MAX_SIZE)
    args = parser.parse_args(argv)

    started = time.monotonic()
    try:
        info = generate_map(args.pbo, args.out, args.max_size)
    except NoGameError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except ServerTexturesError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3
    except (GamemapError, OSError, KeyError) as exc:
        print(f"ERROR: no se pudo generar el mapa: {exc}", file=sys.stderr)
        return 1
    elapsed = time.monotonic() - started
    print(f"mapa generado: {args.out} — {info.describe()} en {elapsed:.1f}s")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(cli_main())
