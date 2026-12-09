"""Tests del mapa generado desde la copia del juego (V1.6).

Todo lo de aquí es sintético: PBO y PAA construidos en el propio test. No se
usa ninguna textura del juego (los tests que tocan el PBO real solo miran
dimensiones y que la imagen no sea uniforme).
"""

from __future__ import annotations

import http.client
import struct
import zlib
from pathlib import Path

import pytest

from client import sgpanel_client as client
from sgpanel import gamemap
from sgpanel.gamemap import (
    GamemapError,
    MapService,
    PboReader,
    ServerTexturesError,
    WORLD_SIZE,
    analyse_tiles,
    assemble_map,
    discover_tiles,
    draw_crosses,
    encode_png,
    generate_map,
    lzo1x_decompress,
    lzss_decompress,
    decode_dxt1,
    decode_dxt5,
    decode_paa_mipmap,
    parse_paa,
)

REAL_PBO = Path(
    "C:/Program Files (x86)/Steam/steamapps/common/DayZ/addons/worlds_chernarusplus_data.pbo"
)


# ---------------------------------------------------------------------------
# Constructores de PAA y PBO sintéticos
# ---------------------------------------------------------------------------
def _mip(width: int, height: int, payload: bytes, lzo: bool = False) -> bytes:
    size = len(payload)
    raw_width = (width | 0x8000) if lzo else width
    return (
        struct.pack("<HH", raw_width, height)
        + bytes([size & 0xFF, (size >> 8) & 0xFF, (size >> 16) & 0xFF])
        + payload
    )


def build_paa(
    type_code: int,
    mips: list[tuple[int, int, bytes, bool]],
    *,
    average: tuple[int, int, int] | None = None,
) -> bytes:
    """PAA con la misma struttura que los de BI (tags, 0x0000, mips intercalados)."""
    out = bytearray(struct.pack("<H", type_code))
    if average is not None:
        out += b"GGAT" + b"CGVA" + struct.pack("<I", 4) + bytes(average) + b"\x00"
    out += b"\x00\x00"
    for width, height, payload, lzo in mips:
        out += _mip(width, height, payload, lzo)
    out += b"\x00\x00\x00\x00\x00"
    return bytes(out)


def dxt1_block(c0: int, c1: int, indices: list[int]) -> bytes:
    bits = 0
    for position, index in enumerate(indices):
        bits |= index << (2 * position)
    return struct.pack("<HHI", c0, c1, bits)


def dxt1_colour(r: int, g: int, b: int) -> int:
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


def flat_dxt1(width: int, height: int, colour: int) -> bytes:
    """Todas las placas del mismo color (c0 > c1: modo opaco de 4 colores)."""
    blocks = (max(1, (width + 3) // 4)) * (max(1, (height + 3) // 4))
    return b"".join(dxt1_block(colour, 0, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]) for _ in range(blocks))


def rgba_paa(width: int, height: int, pixels: bytes) -> bytes:
    """PAA RGBA8888 sin compresión (para montajes con píxeles exactos)."""
    assert len(pixels) == width * height * 4
    return build_paa(0x8888, [(width, height, pixels, False)])


def solid_rgba(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    return bytes(rgba) * (width * height)


def build_pbo(entries: dict[str, bytes]) -> bytes:
    """PBO mínimo con entrada de versión, terminador y datos en orden."""
    index = bytearray()
    for name, data in entries.items():
        index += name.encode("latin-1") + b"\x00"
        index += struct.pack("<IIIII", 0, 0, 0, 0, len(data))
    index += b"prefix\x00" + struct.pack("<IIIII", 0x56657273, 0, 0, 0, 0)
    index += b"product\x00test\x00\x00"
    index += b"\x00" + b"\x00" * 20
    return bytes(index) + b"".join(entries.values())


def write_pbo(path: Path, entries: dict[str, bytes]) -> Path:
    path.write_bytes(build_pbo(entries))
    return path


# ---------------------------------------------------------------------------
# LZO1X
# ---------------------------------------------------------------------------
def test_lzo_literals_only_known_vector():
    # t = 17 + 5 literales, luego el marcador de fin (M4 con offset 0).
    data = bytes([22]) + b"hello" + bytes([17, 0, 0])
    assert lzo1x_decompress(data) == b"hello"


def test_lzo_match_known_vector():
    # 2 literales ("ab") por el camino match_next y un M1 de longitud 4 a
    # distancia 2: "ab" -> "ababab".
    data = bytes([19, ord("a"), ord("b"), 100, 0])
    assert lzo1x_decompress(data) == b"ababab"


def test_lzo_respects_expected_size():
    data = bytes([22]) + b"hello" + bytes([17, 0, 0])
    with pytest.raises(GamemapError):
        lzo1x_decompress(data, 99)  # se esperaban más bytes


def test_lzo_rejects_truncated_stream():
    with pytest.raises(GamemapError):
        lzo1x_decompress(bytes([30, 1, 2]))


# ---------------------------------------------------------------------------
# LZSS
# ---------------------------------------------------------------------------
def test_lzss_literal_and_ring():
    assert lzss_decompress(bytes([0x01]) + b"A", 1) == b"A"
    # Bandera 0 -> referencia al anillo (inicializado a espacios) de longitud 3.
    assert lzss_decompress(bytes([0x00, 0x00, 0x00]), 3) == b"   "


# ---------------------------------------------------------------------------
# DXT
# ---------------------------------------------------------------------------
def test_dxt1_block_colours_and_interpolation():
    red = dxt1_colour(255, 0, 0)
    blue = dxt1_colour(0, 0, 255)
    block = dxt1_block(red, blue, [0, 1, 2, 3] + [0] * 12)
    raster = decode_dxt1(block, 4, 4)
    assert raster.pixel(0, 0)[:3] == (255, 0, 0)
    assert raster.pixel(1, 0)[:3] == (0, 0, 255)
    mid1 = raster.pixel(2, 0)[:3]
    mid2 = raster.pixel(3, 0)[:3]
    assert mid1 == (170, 0, 85)
    assert mid2 == (85, 0, 170)
    assert raster.alpha(2, 0) == 255


def test_dxt1_three_colour_mode_is_transparent():
    # c0 <= c1 -> modo de 3 colores: el índice 3 es transparente.
    block = dxt1_block(0x0000, 0xFFFF, [3] * 16)
    raster = decode_dxt1(block, 4, 4)
    assert raster.alpha(0, 0) == 0
    assert raster.pixel(0, 0)[:3] == (0, 0, 0)


def test_dxt5_alpha_block():
    white = dxt1_colour(255, 255, 255)
    black = dxt1_colour(0, 0, 0)
    colours = struct.pack("<HHI", white, black, 0)  # todo índice 0 = blanco
    # a0 = 255, a1 = 0; el primer píxel con índice 0 (255) y el resto índice 1 (0).
    abits = sum(1 << (3 * i) for i in range(16) if i != 0)
    alpha = bytes([255, 0]) + abits.to_bytes(6, "little")
    raster = decode_dxt5(alpha + colours, 4, 4)
    assert raster.pixel(0, 0) == (255, 255, 255, 255)
    assert raster.alpha(1, 0) == 0


# ---------------------------------------------------------------------------
# PBO y PAA
# ---------------------------------------------------------------------------
def test_pbo_index_and_extraction(tmp_path: Path):
    entries = {
        "layers\\S_000_000_lco.paa": b"AAA",
        "data\\config.bin": b"BBBBB",
        "otra\\cosa.txt": b"C",
    }
    path = write_pbo(tmp_path / "test.pbo", entries)
    reader = PboReader(path)
    assert reader.find("data\\config.bin") is not None
    assert reader.read("otra\\cosa.txt") == b"C"
    assert reader.read("DATA/CONFIG.BIN") == b"BBBBB"
    assert reader.read("layers\\S_000_000_lco.paa") == b"AAA"
    with pytest.raises(KeyError):
        reader.read("no\\existe")


def test_paa_mipmap_layout_and_pick():
    big = rgba_paa(8, 8, solid_rgba(8, 8, (10, 20, 30, 255)))
    paa = parse_paa(big)
    assert len(paa.mipmaps) == 1
    assert paa.mipmaps[0].width == 8
    raster = decode_paa_mipmap(big, 0)
    assert raster.pixel(3, 3) == (10, 20, 30, 255)

    two = build_paa(
        0x8888,
        [
            (8, 8, solid_rgba(8, 8, (1, 2, 3, 255)), False),
            (4, 4, solid_rgba(4, 4, (9, 8, 7, 255)), False),
        ],
    )
    parsed = parse_paa(two)
    assert [m.width for m in parsed.mipmaps] == [8, 4]
    assert gamemap.decode_paa_image(two, 4)[0].pixel(0, 0) == (9, 8, 7, 255)
    assert gamemap.decode_paa_image(two, 64)[0].pixel(0, 0) == (1, 2, 3, 255)


# ---------------------------------------------------------------------------
# Rejilla, solape y orientación
# ---------------------------------------------------------------------------
def _tile_names(columns: int, rows: int) -> list[tuple[int, int]]:
    return [(i, j) for j in range(rows) for i in range(columns)]


def gradient_pbo(path: Path, *, tile: int = 16, overlap: int = 4, columns: int = 2, rows: int = 1) -> Path:
    """Rejilla de teselas recortadas de un patrón global continuo."""
    step = tile - overlap
    world_w = step * (columns - 1) + tile
    world_h = step * (rows - 1) + tile

    def pattern(x: int, y: int) -> tuple[int, int, int, int]:
        return ((x * 13 + 7) & 0xFF, (y * 29 + 3) & 0xFF, ((x * 5) ^ (y * 11)) & 0xFF, 255)

    entries: dict[str, bytes] = {}
    for i in range(columns):
        for j in range(rows):
            pixels = bytearray()
            for y in range(tile):
                for x in range(tile):
                    pixels += bytes(pattern(i * step + x, j * step + y))
            name = f"data\\usermap\\S_{i:03d}_{j:03d}_lco.paa"
            entries[name] = rgba_paa(tile, tile, bytes(pixels))
    assert world_w and world_h
    return write_pbo(path, entries)


def test_discover_tiles_ranges():
    grid = discover_tiles(
        [
            "data\\usermap\\S_000_000_lco.paa",
            "data\\usermap\\S_002_001_lco.PAA",
            "data\\usermap\\S_001_001_lco.paa",
            "data\\otras\\cosa.paa",
        ]
    )
    assert grid.shape == (3, 2)
    assert (2, 1) in grid.tiles


def test_analyse_tiles_measures_overlap_and_column_index(tmp_path: Path):
    path = gradient_pbo(tmp_path / "grad.pbo")
    reader = PboReader(path)
    grid = discover_tiles(reader.names())
    analysis = analyse_tiles(reader, grid)
    assert analysis.tile_pixels == 16
    assert analysis.overlap == 4
    assert analysis.columns_index == 1
    assert analysis.flipped_rows is False


def test_assembly_north_up_and_overlap(tmp_path: Path):
    # 3 columnas x 2 filas, teselas de 8 px con solape 2 (paso 6).
    tile, overlap = 8, 2
    step = tile - overlap
    colours = {
        (0, 0): (255, 0, 0, 255),    # NO: rojo
        (2, 0): (0, 255, 0, 255),    # NE: verde
        (0, 1): (0, 0, 255, 255),    # SO: azul
        (2, 1): (255, 255, 255, 255),  # SE: blanco
    }
    entries: dict[str, bytes] = {}
    for i in range(3):
        for j in range(2):
            colour = colours.get((i, j), (16, 16, 16, 255))
            entries[f"data\\usermap\\S_{i:03d}_{j:03d}_lco.paa"] = rgba_paa(
                tile, tile, solid_rgba(tile, tile, colour)
            )
    path = write_pbo(tmp_path / "grid.pbo", entries)
    reader = PboReader(path)
    grid = discover_tiles(reader.names())
    analysis = gamemap.TileAnalysis(
        grid=grid,
        tile_pixels=tile,
        overlap=overlap,
        columns_index=1,
        flipped_rows=False,
        score=None,
        samples=0,
    )
    world = step * 3
    pixels, width, height, info = assemble_map(reader, world, analysis=analysis)

    assert (width, height) == (world, step * 2)
    assert info.columns_index == 1
    assert info.flipped_rows is False

    def at(x: int, y: int) -> tuple[int, int, int]:
        o = (y * width + x) * 3
        return (pixels[o], pixels[o + 1], pixels[o + 2])

    assert at(0, 0) == (255, 0, 0)          # noroeste rojo
    assert at(width - 1, 0) == (0, 255, 0)  # noreste verde
    assert at(0, height - 1) == (0, 0, 255)  # suroeste azul
    assert at(width - 1, height - 1) == (255, 255, 255)  # sureste blanco
    assert at(width // 2, 0) == (16, 16, 16)


def test_assembly_crops_the_overlap_beyond_the_world(tmp_path: Path):
    # Sin textura de referencia, el lienzo es columnas*paso aunque la ultima
    # tesela sobresalga `overlap` px.
    path = gradient_pbo(tmp_path / "grad2.pbo", tile=16, overlap=4, columns=3, rows=2)
    reader = PboReader(path)
    grid = discover_tiles(reader.names())
    analysis = gamemap.TileAnalysis(grid, 16, 4, 1, False, None, 0)
    pixels, width, height, info = assemble_map(reader, 64, analysis=analysis)
    assert width == 12 * 3 and height == 12 * 2
    assert len(pixels) == width * height * 3
    assert info.source == "tiles"


# ---------------------------------------------------------------------------
# PNG
# ---------------------------------------------------------------------------
def _read_png(data: bytes) -> tuple[int, int, bytes]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    width = height = 0
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        assert crc == zlib.crc32(kind + payload) & 0xFFFFFFFF
        if kind == b"IHDR":
            width, height = struct.unpack(">II", payload[:8])
        elif kind == b"IDAT":
            idat += payload
        pos += 12 + length
    raw = zlib.decompress(bytes(idat))
    stride = width * 3 + 1
    pixels = bytearray()
    for y in range(height):
        assert raw[y * stride] == 0  # filtro 0
        pixels += raw[y * stride + 1:(y + 1) * stride]
    return width, height, bytes(pixels)


def test_png_roundtrip(tmp_path: Path):
    pixels = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255])
    blob = encode_png(2, 2, pixels, 3)
    width, height, decoded = _read_png(blob)
    assert (width, height) == (2, 2)
    assert decoded == pixels
    target = gamemap.write_png(tmp_path / "x.png", 2, 2, pixels, 3)
    assert target.read_bytes() == blob


def test_draw_crosses_marks_the_world_position():
    pixels = bytes(32 * 32 * 3)
    marked = draw_crosses(pixels, 32, 32, [(WORLD_SIZE / 2, WORLD_SIZE / 2)], arm=1)
    centre = (16 * 32 + 16) * 3
    assert marked[centre:centre + 3] == b"\xff\x00\x00"
    assert marked[:3] == b"\x00\x00\x00"


# ---------------------------------------------------------------------------
# PBO del servidor (stubs) y CLI
# ---------------------------------------------------------------------------
def stub_pbo(path: Path) -> Path:
    """Como el PBO del servidor: teselas de 8x8 sin detalle (8 KB en total)."""
    entries: dict[str, bytes] = {"texHeaders.bin": b"\x00" * 16}
    for i in range(2):
        for j in range(2):
            entries[f"layers\\S_{i:03d}_{j:03d}_lco.paa"] = build_paa(
                0xFF01, [(8, 8, flat_dxt1(8, 8, 0x001F), False)]
            )
    return write_pbo(path, entries)


def test_server_pbo_is_rejected_with_a_clear_error(tmp_path: Path):
    path = stub_pbo(tmp_path / "server.pbo")
    with pytest.raises(ServerTexturesError) as excinfo:
        generate_map(path, tmp_path / "mapa.png", 64)
    assert "servidor" in str(excinfo.value)
    assert not (tmp_path / "mapa.png").exists()


def test_cli_exit_codes(tmp_path: Path, monkeypatch):
    # 3: PBO del servidor (texturas stub).
    stub = stub_pbo(tmp_path / "server.pbo")
    assert gamemap.cli_main(["--pbo", str(stub), "--out", str(tmp_path / "a.png")]) == 3

    # 2: no hay DayZ instalado.
    monkeypatch.setattr(gamemap, "find_dayz_install", lambda: None)
    assert gamemap.cli_main(["--out", str(tmp_path / "b.png")]) == 2

    # 1: fichero que no es un PBO.
    broken = tmp_path / "roto.pbo"
    broken.write_bytes(b"no soy un pbo")
    assert gamemap.cli_main(["--pbo", str(broken), "--out", str(tmp_path / "c.png")]) == 1

    # 0: PBO sintético bueno.
    good = gradient_pbo(tmp_path / "good.pbo", tile=16, overlap=4, columns=3, rows=2)
    code = gamemap.cli_main(["--pbo", str(good), "--out", str(tmp_path / "d.png"), "--max-size", "64"])
    assert code == 0
    assert (tmp_path / "d.png").is_file()


# ---------------------------------------------------------------------------
# Servicio del mapa y endpoint del proxy
# ---------------------------------------------------------------------------
def test_map_service_marks_missing_game(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(gamemap, "find_dayz_install", lambda: None)
    service = MapService(tmp_path / "map.png", max_size=64)
    for _ in range(50):
        status, payload, retry = service.status()
        if status != 503:
            break
        import time

        time.sleep(0.02)
    assert status == 404
    assert payload is None
    assert retry is None


def test_proxy_serves_map_endpoint(tmp_path: Path, monkeypatch):
    good = gradient_pbo(tmp_path / "good.pbo", tile=16, overlap=4, columns=3, rows=2)
    proxy = client.LocalProxy(
        "127.0.0.1",
        9,
        "AA:BB:CC:DD",
        map_pbo=str(good),
        map_cache=str(tmp_path / "map.png"),
        map_max_size=64,
    )
    proxy.start()
    try:
        status = 0
        body = b""
        for _ in range(200):
            conn = http.client.HTTPConnection("127.0.0.1", proxy.local_port, timeout=5)
            try:
                conn.request("GET", client.MAP_PATH)
                response = conn.getresponse()
                status = response.status
                body = response.read()
                headers = dict(response.getheaders())
            finally:
                conn.close()
            if status != 503:
                break
            import time

            time.sleep(0.02)
        assert status == 200, body[:200]
        assert headers.get("Content-Type") == "image/png"
        assert body[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        proxy.stop()


def test_proxy_map_endpoint_404_without_game(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(gamemap, "find_dayz_install", lambda: None)
    proxy = client.LocalProxy(
        "127.0.0.1",
        9,
        "AA:BB:CC:DD",
        map_cache=str(tmp_path / "map.png"),
        map_max_size=64,
    )
    proxy.start()
    try:
        status = 0
        for _ in range(200):
            conn = http.client.HTTPConnection("127.0.0.1", proxy.local_port, timeout=5)
            try:
                conn.request("GET", client.MAP_PATH)
                response = conn.getresponse()
                status = response.status
                response.read()
            finally:
                conn.close()
            if status != 503:
                break
            import time

            time.sleep(0.02)
        assert status == 404
    finally:
        proxy.stop()


# ---------------------------------------------------------------------------
# Autodetección de la instalación (árbol de Steam sintético)
# ---------------------------------------------------------------------------
def _fake_steam(tmp_path: Path, *, client: bool, server: bool) -> tuple[Path, Path, Path]:
    """Árbol de Steam con `libraryfolders.vdf` y las carpetas DayZ que se pidan."""
    steam = tmp_path / "Steam"
    (steam / "steamapps").mkdir(parents=True)
    library = tmp_path / "Library"
    (library / "steamapps" / "common").mkdir(parents=True)
    (steam / "steamapps" / "libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n\t"1"\n\t{\n\t\t"path"\t\t"'
        + library.as_posix()
        + '"\n\t}\n}\n',
        encoding="utf-8",
    )

    good = gradient_pbo(tmp_path / "good.pbo", tile=16, overlap=4, columns=3, rows=2)
    good_bytes = good.read_bytes()
    stub_bytes = stub_pbo(tmp_path / "stub.pbo").read_bytes()

    client_dir = library / "steamapps" / "common" / "DayZ"
    server_dir = library / "steamapps" / "common" / "DayZServer"
    for install, present, payload in (
        (client_dir, client, good_bytes),
        (server_dir, server, stub_bytes),
    ):
        if not present:
            continue
        addons = install / "addons"
        addons.mkdir(parents=True)
        (addons / gamemap.DEFAULT_PBO_NAME).write_bytes(payload)
    return steam, client_dir, server_dir


def test_autodetect_prefers_the_client_install(tmp_path: Path, monkeypatch):
    steam, client_dir, _server_dir = _fake_steam(tmp_path, client=True, server=True)
    monkeypatch.setattr(gamemap, "_steam_roots", lambda: [steam])

    assert gamemap.find_dayz_install() == client_dir
    assert gamemap.find_map_pbo() == client_dir / "addons" / gamemap.DEFAULT_PBO_NAME
    # El PBO del cliente no es un stub: genera el mapa (exit 0 en la CLI).
    out = tmp_path / "mapa.png"
    assert gamemap.cli_main(["--out", str(out), "--max-size", "64"]) == 0
    assert out.is_file()


def test_autodetect_server_only_reports_stub_textures(tmp_path: Path, monkeypatch):
    steam, _client_dir, server_dir = _fake_steam(tmp_path, client=False, server=True)
    monkeypatch.setattr(gamemap, "_steam_roots", lambda: [steam])

    assert gamemap.find_dayz_install() == server_dir
    with pytest.raises(ServerTexturesError) as excinfo:
        gamemap.generate_map(gamemap.find_map_pbo(), tmp_path / "mapa.png", 64)
    assert "servidor" in str(excinfo.value)
    assert gamemap.cli_main(["--out", str(tmp_path / "b.png")]) == 3
    assert not (tmp_path / "b.png").exists()


def test_autodetect_without_dayz(tmp_path: Path, monkeypatch):
    steam = tmp_path / "Steam"
    (steam / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(gamemap, "_steam_roots", lambda: [steam])
    assert gamemap.find_dayz_install() is None
    with pytest.raises(gamemap.NoGameError):
        gamemap.find_map_pbo()


# ---------------------------------------------------------------------------
# Lectura por partes del PAA dentro del PBO
# ---------------------------------------------------------------------------
def test_read_paa_mipmap_reads_only_the_needed_mip(tmp_path: Path):
    big = solid_rgba(8, 8, (1, 2, 3, 255))
    medium = solid_rgba(4, 4, (9, 8, 7, 255))
    small = solid_rgba(2, 2, (200, 100, 50, 255))
    paa = build_paa(0x8888, [(8, 8, big, False), (4, 4, medium, False), (2, 2, small, False)])
    path = write_pbo(tmp_path / "mips.pbo", {"layers\\S_000_000_lco.paa": paa})
    reader = PboReader(path)
    entry = reader.find("layers\\S_000_000_lco.paa")
    assert entry is not None

    _type_code, infos = gamemap.read_paa_info(reader, entry)
    assert [mip.width for mip in infos] == [8, 4, 2]

    raster, index, width = gamemap.read_paa_mipmap(reader, entry, 4)
    assert (index, width) == (1, 4)
    assert raster.pixel(0, 0) == (9, 8, 7, 255)
    raster, index, width = gamemap.read_paa_mipmap(reader, entry, 64)
    assert (index, width) == (0, 8)
    assert raster.pixel(0, 0) == (1, 2, 3, 255)


# ---------------------------------------------------------------------------
# PBO real (solo si existe; no se guarda nada del juego)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not REAL_PBO.is_file(), reason="DayZ no instalado en este equipo")
def test_real_pbo_dimensions_and_variety():
    reader = PboReader(REAL_PBO)
    grid = discover_tiles(reader.names())
    assert grid.shape == (32, 32)
    analysis = analyse_tiles(reader, grid)
    assert analysis.tile_pixels == 512
    assert analysis.overlap == 32
    assert analysis.columns_index == 1
    assert analysis.flipped_rows is False
    pixels, width, height, info = assemble_map(reader, 256, analysis=analysis)
    assert (width, height) == (256, 256)
    assert len(pixels) == 256 * 256 * 3
    # La imagen no es uniforme: hay mar, tierra y núcleos urbanos.
    samples = {pixels[i:i + 3] for i in range(0, len(pixels), 3 * 97)}
    assert len(samples) > 16
