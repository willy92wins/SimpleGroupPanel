"""Loot tier layers for a world, imported from the mission of a server or from a Central Economy Tool project."""

from __future__ import annotations

import argparse
import json
import re
import struct
import tempfile
import xml.etree.ElementTree as ET
from array import array
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .gamemap import write_png

MANIFEST = "loot-tiers.json"
DEFAULT_OVERLAY_SIZE = 2048
MAX_MASK_SIZE = 8192
TIER_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
HEX_COLOR = re.compile(r"#[a-fA-F0-9]{6}")
TIER_COLORS = {
    "tier1": "#22c55e",
    "tier2": "#3b82f6",
    "tier3": "#facc15",
    "tier4": "#ef4444",
    "unique": "#c084fc",
    "special": "#c084fc",
    "especial": "#c084fc",
}
CUSTOM_TIER_COLORS = ("#2dd4bf", "#fb923c", "#f472b6", "#94a3b8")
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


@dataclass(frozen=True)
class LootTier:
    id: str
    label: str
    color: str

    def public(self) -> dict[str, str]:
        return {"id": self.id, "label": self.label, "color": self.color}


@dataclass(frozen=True)
class LootTiers:
    directory: Path
    world_size: int
    tiers: tuple[LootTier, ...]

    def public(self) -> dict[str, int | list[dict[str, str]]]:
        return {"world_size": self.world_size, "tiers": [tier.public() for tier in self.tiers]}

    def image(self, tier_id: str) -> Path | None:
        if any(tier.id == tier_id for tier in self.tiers):
            return self.directory / f"{tier_id}.png"
        return None


def load(manifest: Path) -> LootTiers:
    """Validate a local catalog and its square, full-world PNG images."""
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("el catálogo debe ser un objeto JSON")
    world_size = doc.get("world_size")
    if type(world_size) is not int or world_size <= 0:
        raise ValueError("world_size debe ser un entero positivo")
    items = doc.get("tiers")
    if not isinstance(items, list) or not items:
        raise ValueError("tiers debe ser una lista de capas")

    tiers: list[LootTier] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("cada capa debe ser un objeto JSON")
        key, label, color = (item.get(field) for field in ("id", "label", "color"))
        if not isinstance(key, str) or not TIER_ID.fullmatch(key) or key in seen:
            raise ValueError(f"id de capa inválido o repetido: {key!r}")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"falta label en la capa {key}")
        if not isinstance(color, str) or not HEX_COLOR.fullmatch(color):
            raise ValueError(f"color inválido en la capa {key}: se espera #RRGGBB")

        path = manifest.parent / f"{key}.png"
        with path.open("rb") as image:
            header = image.read(24)
        if len(header) != 24 or not header.startswith(PNG_HEADER):
            raise ValueError(f"{path.name} no es un PNG")
        width, height = struct.unpack_from(">II", header, 16)
        if not width or width != height:
            raise ValueError(f"{path.name} debe ser cuadrado")
        seen.add(key)
        tiers.append(LootTier(key, label.strip(), color))
    return LootTiers(manifest.parent, world_size, tuple(tiers))


def _read_mask(path: Path, size: int) -> bytes:
    """Read a monochrome CE Tool TGA mask with north at the top."""
    with path.open("rb") as source:
        header = source.read(18)
        if len(header) != 18:
            raise ValueError(f"{path.name}: cabecera TGA incompleta")
        width, height, depth, descriptor = struct.unpack_from("<HHBB", header, 12)
        image_type = header[2]
        if header[1] or image_type not in (3, 11) or depth != 8 or (width, height) != (size, size):
            raise ValueError(f"{path.name}: se espera una máscara TGA monocroma de {size} × {size}")
        source.seek(header[0], 1)
        count = size * size
        # RLE pixels use at most two bytes for the packet header and value.
        data = source.read(count if image_type == 3 else count * 2)
    if image_type == 3:
        mask = data
    else:
        mask = bytearray()
        offset = 0
        while len(mask) < count and offset < len(data):
            packet = data[offset]
            length = (packet & 127) + 1
            start = offset + 1
            offset = start + (1 if packet & 128 else length)
            if offset > len(data):
                raise ValueError(f"{path.name}: paquete TGA incompleto")
            mask.extend(data[start:offset] * length if packet & 128 else data[start:offset])
    if len(mask) != count:
        raise ValueError(f"{path.name}: datos TGA con tamaño inesperado")
    if descriptor & 0x30 == 0x20:
        return bytes(mask)
    rows = [mask[start:start + size] for start in range(0, count, size)]
    if not descriptor & 0x20:
        rows.reverse()
    return b"".join(row[::-1] if descriptor & 0x10 else row for row in rows)


def _tier_id(name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")


def import_project(project: Path, output: Path, max_size: int = DEFAULT_OVERLAY_SIZE) -> LootTiers:
    """Convert CE Tool value layers into transparent PNG overlays."""
    root = ET.parse(project).getroot()
    world = root.find("global/world")
    world_size = int(world.get("size", "0")) if world is not None else 0
    layer = root.find("global/layer")
    size = int(layer.get("size", "0")) if layer is not None else 0
    if world_size <= 0 or not 1 <= size <= MAX_MASK_SIZE or not 1 <= max_size <= MAX_MASK_SIZE:
        raise ValueError("tamaño de mundo o de máscara inválido")

    masks = []
    for item in root.findall("layers/layer"):
        flags = int(item.get("value_flags", "0"))
        if not flags:
            continue
        name = item.get("name", "")
        if not name or name in {".", ".."} or Path(name).name != name or ":" in name or "\\" in name:
            raise ValueError(f"nombre de capa CE inválido: {name!r}")
        masks.append((flags, project.parent / "layers" / f"{name}.tga"))
    values = [item.get("name", "").strip() for item in root.findall("areas/values/value")]

    def layers():
        for index, name in enumerate(values):
            paths = [path for flags, path in masks if flags & (1 << index)]
            if paths:
                mask = _read_mask(paths[0], size)
                for path in paths[1:]:
                    mask = bytes(map(max, mask, _read_mask(path, size)))
                yield index, name, mask

    return _write_catalog(output, world_size, size, max_size, layers())


def import_mission(mission: Path, output: Path, max_size: int = DEFAULT_OVERLAY_SIZE) -> LootTiers:
    """Convert the zones that the server itself uses: `areaflags.map`, in the folder of its mission.

    Six 32-bit numbers (cells and meters per side, bits of usages per cell), the usages of every cell and then its
    values: a byte per cell in Chernarus, four bits in Livonia and Namalsk, one bit for each name in
    `cfglimitsdefinition.xml`. Rows go from south to north, and cells in 32-bit numbers, the first one in the high end.
    """
    limits = ET.parse(mission / "cfglimitsdefinition.xml").getroot()
    names = [item.get("name", "").strip() for item in limits.findall("valueflags/value")]
    path = mission / "areaflags.map"
    with path.open("rb") as source:
        header = source.read(24)
        size, height, world_size, depth, usage_bits, _ = struct.unpack("<6I", header) if len(header) == 24 else [0] * 6
        if not 1 <= size <= MAX_MASK_SIZE or not world_size or (height, depth) != (size, world_size) or usage_bits % 8:
            raise ValueError(f"{path.name}: la cabecera no es la de un mapa de zonas")
        if not 1 <= max_size <= MAX_MASK_SIZE:
            raise ValueError("tamaño de máscara inválido")
        count = size * size
        source.seek(count * usage_bits // 8, 1)
        values = source.read(count + 1)
    if len(values) not in (count, count // 2):
        raise ValueError(f"{path.name}: tamaño inesperado para {size} × {size} casillas")
    words = array("I", values)
    words.byteswap()
    cells = words.tobytes()
    if len(cells) < count:
        pairs, cells = cells, bytearray(count)
        cells[::2] = pairs.translate(bytes(pair >> 4 for pair in range(256)))
        cells[1::2] = pairs.translate(bytes(pair & 15 for pair in range(256)))
    cells = b"".join(cells[row:row + size] for row in range(count - size, -1, -size))
    layers = (
        (index, name, cells.translate(bytes(255 * (value >> index & 1) for value in range(256))))
        for index, name in enumerate(names)
    )
    return _write_catalog(output, world_size, size, max_size, layers)


def _write_catalog(
    output: Path, world_size: int, size: int, max_size: int, layers: Iterable[tuple[int, str, bytes]]
) -> LootTiers:
    """Write the layers that have something painted: position in the list of values, name and mask, north at the top."""
    if output.exists():
        raise ValueError(f"la carpeta de destino ya existe: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / "tiers"
        staged.mkdir()
        tiers: list[LootTier] = []
        seen: set[str] = set()
        for index, name, mask in layers:
            key = _tier_id(name)
            if not key or key in seen:
                raise ValueError(f"nombre de valor CE inválido o repetido: {name!r}")
            seen.add(key)
            if not any(mask):
                continue
            color = TIER_COLORS.get(
                key.replace("-", "").replace("_", ""), CUSTOM_TIER_COLORS[index % len(CUSTOM_TIER_COLORS)]
            )
            label = re.sub(r"^Tier(\d+)$", r"Tier \1", name, flags=re.IGNORECASE)
            if key in {"unique", "special", "especial"}:
                label = "Especial"
            tier = LootTier(key, label, color)
            _write_overlay(staged / f"{key}.png", mask, size, min(size, max_size), color)
            tiers.append(tier)
        if not tiers:
            raise ValueError("no contiene capas de botín pintadas")
        catalog = LootTiers(output, world_size, tuple(tiers))
        (staged / MANIFEST).write_text(
            json.dumps(catalog.public(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        staged.rename(output)
    return catalog


def _write_overlay(path: Path, mask: bytes, size: int, side: int, color: str) -> None:
    if side != size:
        bounds = [pixel * size // side for pixel in range(side + 1)]
        spans = list(zip(bounds, bounds[1:]))
        # Preserve small regions even when they occupy less than one output pixel.
        reduced = bytearray()
        for top, bottom in spans:
            rows = [mask[y * size:(y + 1) * size] for y in range(top, bottom)]
            reduced.extend(max(max(row[left:right]) for row in rows) for left, right in spans)
        mask = reduced
    rgba = bytearray(side * side * 4)
    rgb = bytes.fromhex(color[1:])
    for channel, component in enumerate(rgb):
        rgba[channel::4] = mask.translate(b"\0" + bytes([component]) * 255)
    rgba[3::4] = mask.translate(bytes(value * 112 // 255 for value in range(256)))
    write_png(path, side, side, rgba, channels=4)


def cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="sgpanel map-loot-tiers",
        description="Saca las zonas de botín de un mapa de la misión de su servidor o de un proyecto de CE Tool.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--mission", type=Path, help="carpeta de la misión del servidor, la que tiene areaflags.map")
    source.add_argument("--project", type=Path, help="fichero XML del proyecto CE Tool")
    parser.add_argument("--out", required=True, type=Path, help="carpeta nueva para las capas PNG")
    parser.add_argument(
        "--max-size", type=int, default=DEFAULT_OVERLAY_SIZE,
        help="resolución máxima del PNG (%(default)s px)",
    )
    args = parser.parse_args(argv)
    try:
        if args.mission:
            catalog = import_mission(args.mission, args.out, args.max_size)
        else:
            catalog = import_project(args.project, args.out, args.max_size)
    except (OSError, ValueError, ET.ParseError) as exc:
        parser.exit(2, f"ERROR: {exc}\n")
    print(f"{len(catalog.tiers)} capas, mundo de {catalog.world_size} m: {args.out / MANIFEST}")
    return 0
