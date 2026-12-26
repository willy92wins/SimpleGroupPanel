"""Import and serve mission-specific loot tier layers."""

import json
import struct
import zlib
from pathlib import Path

import pytest

from sgpanel import loottiers
from sgpanel.__main__ import main
from sgpanel.central import config as central_config
from sgpanel.config import ConfigError, load_config
from sgpanel.gamemap import write_png

from .central_helpers import bearer, central_client, make_central_config, principal, snapshot_payload
from .conftest import logged_client, make_config


@pytest.fixture
def imported(tmp_path):
    source = tmp_path / "ce"
    layers = source / "layers"
    layers.mkdir(parents=True)
    project = source / "terrain.xml"
    project.write_text(
        """<zg-config>
        <global><world size="15360"/><layer size="4"/></global>
        <areas><values><value name="Unique"/><value name="Tier1"/></values></areas>
        <layers>
          <layer name="south" value_flags="2"/>
          <layer name="north" value_flags="3"/>
        </layers>
        </zg-config>""",
        encoding="utf-8",
    )
    header = bytearray(18)
    header[2] = 11
    struct.pack_into("<HHBB", header, 12, 4, 4, 8, 0x10)  # Bottom-right origin.
    (layers / "south.tga").write_bytes(header + bytes([0, 255, 0x8E, 0]))
    (layers / "north.tga").write_bytes(header + bytes([0x8E, 0, 0, 255]))
    target = tmp_path / "loot"
    args = ["map-loot-tiers", "--project", str(project), "--out", str(target), "--max-size", "2"]
    assert main(args) == 0
    return target / loottiers.MANIFEST


def _alpha(path):
    # The panel encoder writes a single IDAT chunk with filter 0.
    blob = path.read_bytes()
    length = struct.unpack_from(">I", blob, 33)[0]
    assert blob[37:41] == b"IDAT"
    raw = zlib.decompress(blob[41:41 + length])
    return [raw[4], raw[8], raw[13], raw[17]]


def test_import_preserves_orientation_and_small_zones(imported):
    catalog = loottiers.load(imported)
    assert catalog.world_size == 15360
    assert [tier.label for tier in catalog.tiers] == ["Especial", "Tier 1"]
    assert catalog.tiers[1].color == "#22c55e"
    assert catalog.tiers[0].color == "#c084fc"
    assert _alpha(catalog.image("tier1")) == [112, 0, 0, 112]
    assert _alpha(catalog.image("unique")) == [112, 0, 0, 0]


def _packed(cells, bits):
    """Cells go in 32-bit numbers, the first one in the high end."""
    each = 32 // bits
    groups = [cells[at:at + each] for at in range(0, len(cells), each)]
    return struct.pack(f"<{len(groups)}I", *(int("".join(f"{cell:0{bits}b}" for cell in group), 2) for group in groups))


def _mission(folder, cells, values, usage_bits=32, value_bits=8):
    """A server mission: `areaflags.map` goes row by row from the south-west corner, usages first and then values."""
    folder.mkdir()
    names = "".join(f'<value name="{name}"/>' for name in values)
    (folder / "cfglimitsdefinition.xml").write_text(
        f'<lists><usageflags><usage name="Town"/></usageflags><valueflags>{names}</valueflags></lists>', encoding="utf-8"
    )
    usages = b"\xff" * (len(cells) * usage_bits // 8)
    (folder / "areaflags.map").write_bytes(struct.pack("<6I", 4, 4, 15360, 15360, usage_bits, 0) + usages + _packed(cells, value_bits))
    return folder


#: The same zones as the `imported` project: Tier 1 in the south-east and north-west corners, Unique in the north-west one.
SAME_CELLS = [0, 0, 0, 2, *[0] * 8, 3, 0, 0, 0]


@pytest.mark.parametrize(("usage_bits", "value_bits"), [(32, 8), (32, 4), (0, 4)], ids=["chernarus", "livonia", "namalsk"])
def test_the_mission_of_the_server_gives_the_same_zones_as_its_project(tmp_path, imported, usage_bits, value_bits):
    """At full size: halving the map hides two neighbouring cells swapped. Namalsk names seven tiers and paints four."""
    values = ["Unique", "Tier1", *(f"Tier{tier}" for tier in range(2, 7))]
    mission = _mission(tmp_path / "mission", SAME_CELLS, values, usage_bits, value_bits)
    results = []
    for option, source in (("--mission", mission), ("--project", tmp_path / "ce" / "terrain.xml")):
        target = tmp_path / "maps" / option
        assert main(["map-loot-tiers", option, str(source), "--out", str(target)]) == 0
        results.append({path.name: path.read_bytes() for path in target.iterdir()})
    assert results[0] == results[1] and sorted(results[0]) == [loottiers.MANIFEST, "tier1.png", "unique.png"]


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda data: data[:20], "cabecera"),
        (lambda data: struct.pack("<I", 8) + data[4:], "cabecera"),
        (lambda data: data[:-1], "tamaño inesperado"),
        (lambda data: data + data[-16:], "tamaño inesperado"),
        (lambda data: data[:-16] + bytes(16), "no contiene capas"),
    ],
    ids=["a-medias", "no-es-cuadrado", "falta-una-casilla", "16-bits-por-casilla", "sin-pintar"],
)
def test_a_mission_file_that_cannot_be_read_leaves_nothing(tmp_path, capsys, change, error):
    mission = _mission(tmp_path / "mission", SAME_CELLS, ["Unique", "Tier1"])
    area = mission / "areaflags.map"
    area.write_bytes(change(area.read_bytes()))
    with pytest.raises(SystemExit) as stopped:
        main(["map-loot-tiers", "--mission", str(mission), "--out", str(tmp_path / "loot")])
    assert stopped.value.code == 2 and error in capsys.readouterr().err
    assert [path.name for path in tmp_path.iterdir()] == ["mission"]


def test_standalone_loot_tiers_from_panel_config(tmp_path, imported):
    cfg = make_config(tmp_path)
    cfg.path.write_text('[map]\nloot_tiers = "loot/loot-tiers.json"\n', encoding="utf-8")
    cfg.map = load_config(cfg.path).map
    with logged_client(cfg) as client:
        assert client.get("/api/map").json()["loot_tiers"] == cfg.map.loot_tiers.public()
        response = client.get("/api/map/loot-tiers/tier1")
        assert response.headers["content-type"] == "image/png"
        assert response.content == cfg.map.loot_tiers.image("tier1").read_bytes()
        assert client.get("/api/map/loot-tiers/not-present").status_code == 404


def test_central_loot_tiers_resolve_by_terrain_and_server(tmp_path, imported):
    cfg = make_central_config(tmp_path)
    cfg.raw["servers"][1]["map"] = "chernarusplus"
    cfg.raw["servers"][1]["loot_tiers"] = "custom/loot-tiers.json"
    cfg.raw["central"]["loot_tiers"] = {"ChernarusPlus": "loot/loot-tiers.json"}
    custom = tmp_path / "custom"
    custom.mkdir()
    catalog = loottiers.load(imported)
    (custom / "bunker.png").write_bytes(catalog.image("unique").read_bytes())
    (custom / loottiers.MANIFEST).write_text(
        '{"world_size": 15360, "tiers": [{"id": "bunker", "label": "Zona especial", "color": "#c084fc"}]}',
        encoding="utf-8",
    )

    with central_client(cfg, principal("map.view")) as client:
        for server, agent in (("nexo-1", "machine-a"), ("nexo-2", "machine-b")):
            response = client.post(
                "/agent/v1/snapshot",
                json=snapshot_payload(server, agent_id=agent),
                headers=bearer(f"tok-{agent}"),
            )
            assert response.status_code == 200
        assert client.get("/api/servers/nexo-1/map").json()["loot_tiers"] == catalog.public()
        custom_catalog = loottiers.load(custom / loottiers.MANIFEST)
        assert client.get("/api/servers/nexo-2/map").json()["loot_tiers"] == custom_catalog.public()
        response = client.get("/api/servers/nexo-2/map/loot-tiers/bunker")
        assert response.status_code == 200
        assert response.content == catalog.image("unique").read_bytes()
        assert client.get("/api/servers/nexo-2/map/loot-tiers/tier1").status_code == 404
    with central_client(cfg, principal("players.view")) as client:
        assert client.get("/api/servers/nexo-1/map/loot-tiers/tier1").status_code == 403


def test_loot_catalog_rejects_non_local_layer_id(tmp_path):
    config = tmp_path / "panel.toml"
    config.write_text('[map]\nloot_tiers = "loot-tiers.json"\n', encoding="utf-8")
    (tmp_path / loottiers.MANIFEST).write_text(
        '{"world_size": 15360, "tiers": [{"id": "../tier1", "label": "Tier 1", "color": "#22c55e"}]}',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=r"map\.loot_tiers:.*id de capa inválido"):
        load_config(config)


# --- Lo que va en el repositorio -----------------------------------------------------------------

MAPS = Path(__file__).resolve().parents[1] / "maps"


def test_every_bundled_catalog_loads_and_says_whose_it_is():
    manifests = sorted(MAPS.glob("*/" + loottiers.MANIFEST))
    assert [item.parent.name for item in manifests] == ["chernarus-loot"]
    for manifest in manifests:
        catalog = loottiers.load(manifest)
        assert catalog.world_size == 15360
        assert sorted(path.stem for path in manifest.parent.glob("*.png")) == sorted(tier.id for tier in catalog.tiers)
        notice = (manifest.parent / "NOTICE.md").read_text(encoding="utf-8")
        assert "BOHEMIA INTERACTIVE" in notice and "ADPL-SA" in notice


def test_bundled_images_carry_nothing_but_pixels():
    """Sin textos, fechas ni datos de quien los generó: solo cabecera, imagen y final."""
    for path in MAPS.glob("*/*.png"):
        blob, at, chunks = path.read_bytes(), 8, []
        while at < len(blob):
            length, kind = struct.unpack_from(">I4s", blob, at)
            chunks.append(kind)
            at += 12 + length
        assert at == len(blob) and chunks == [b"IHDR", b"IDAT", b"IEND"], path


# --- Catálogos que no valen ----------------------------------------------------------------------


def _catalog(folder, tiers, world_size=15360, side=(2, 2)):
    folder.mkdir(parents=True, exist_ok=True)
    for tier in tiers:
        name = tier.get("id")
        if isinstance(name, str) and loottiers.TIER_ID.fullmatch(name):
            write_png(folder / f"{name}.png", *side, bytes(side[0] * side[1] * 4), channels=4)
    (folder / loottiers.MANIFEST).write_text(json.dumps({"world_size": world_size, "tiers": tiers}), encoding="utf-8")
    return folder / loottiers.MANIFEST


GOOD = {"id": "tier1", "label": "Tier 1", "color": "#22c55e"}


@pytest.mark.parametrize(
    ("tiers", "world_size", "side", "error"),
    [
        ([GOOD, GOOD], 15360, (2, 2), "repetido"),
        ([GOOD | {"id": "Tier1"}], 15360, (2, 2), "id de capa inválido"),
        ([GOOD | {"id": "a/b"}], 15360, (2, 2), "id de capa inválido"),
        ([GOOD | {"id": "tier1\n"}], 15360, (2, 2), "id de capa inválido"),
        ([GOOD | {"id": 1}], 15360, (2, 2), "id de capa inválido"),
        ([GOOD | {"label": "  "}], 15360, (2, 2), "falta label"),
        ([GOOD | {"color": "red;background:url(x)"}], 15360, (2, 2), "color inválido"),
        ([GOOD], True, (2, 2), "world_size"),
        ([GOOD], 0, (2, 2), "world_size"),
        ([GOOD], 15360, (2, 1), "cuadrado"),
        ([], 15360, (2, 2), "lista de capas"),
    ],
)
def test_bad_catalogs_are_rejected(tmp_path, tiers, world_size, side, error):
    with pytest.raises(ValueError, match=error):
        loottiers.load(_catalog(tmp_path / "loot", tiers, world_size, side))


def test_a_missing_or_fake_image_is_rejected(tmp_path):
    manifest = _catalog(tmp_path / "loot", [GOOD])
    (manifest.parent / "tier1.png").write_bytes(b"<svg onload=alert(1)>" * 4)
    with pytest.raises(ValueError, match="no es un PNG"):
        loottiers.load(manifest)
    (manifest.parent / "tier1.png").unlink()
    with pytest.raises(OSError):
        loottiers.load(manifest)


def test_the_central_says_which_entry_is_wrong(tmp_path):
    """No arranca con un catálogo roto, y el mensaje junta todos los fallos con su sitio."""
    cfg = make_central_config(tmp_path)
    cfg.raw["servers"][1]["loot_tiers"] = "no-esta/loot-tiers.json"
    cfg.raw["central"]["loot_tiers"] = {"chernarusplus": ""}
    with pytest.raises(ConfigError) as caught:
        central_config.load(cfg)
    message = str(caught.value)
    assert "servers[2].loot_tiers" in message and "no-esta" in message
    assert "central.loot_tiers.chernarusplus" in message


def test_the_same_terrain_twice_is_an_error(tmp_path, imported):
    cfg = make_central_config(tmp_path)
    cfg.raw["central"]["loot_tiers"] = {"Namalsk": "loot/loot-tiers.json", "namalsk": "loot/loot-tiers.json"}
    with pytest.raises(ConfigError, match="repetido"):
        central_config.load(cfg)


def test_an_image_deleted_while_running_is_a_404(tmp_path, imported):
    cfg = make_config(tmp_path)
    cfg.path.write_text('[map]\nloot_tiers = "loot/loot-tiers.json"\n', encoding="utf-8")
    cfg.map = load_config(cfg.path).map
    with logged_client(cfg) as client:
        (imported.parent / "tier1.png").unlink()
        assert client.get("/api/map/loot-tiers/tier1").status_code == 404
        assert client.get("/api/map/loot-tiers/..%2Fpanel").status_code == 404


# --- Proyectos de CE Tool que no valen -----------------------------------------------------------


def _project(tmp_path, *, layer="zona", flags="1", values=("Tier1",), size=2, mask=bytes([255, 0, 0, 0]), kind=3):
    folder = tmp_path / "ce"
    (folder / "layers").mkdir(parents=True)
    names = "".join(f'<value name="{name}"/>' for name in values)
    (folder / "terrain.xml").write_text(
        f'''<zg-config><global><world size="12800"/><layer size="{size}"/></global>
        <areas><values>{names}</values></areas><layers><layer name="{layer}" value_flags="{flags}"/></layers></zg-config>''',
        encoding="utf-8",
    )
    header = bytearray(18)
    header[2] = kind
    struct.pack_into("<HHBB", header, 12, 2, 2, 8, 0x20)
    (folder / "layers" / "zona.tga").write_bytes(bytes(header) + mask)
    return folder / "terrain.xml"


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"layer": "../../secreto"}, "nombre de capa CE inválido"),
        ({"layer": "C:zona"}, "nombre de capa CE inválido"),
        ({"flags": "0"}, "no contiene capas"),
        ({"mask": bytes(4)}, "no contiene capas"),
        ({"values": ("Tier1", "tier1"), "flags": "3"}, "repetido"),
        ({"mask": bytes(3)}, "tamaño inesperado"),
        ({"kind": 11, "mask": bytes([0x83])}, "incompleto"),
        ({"kind": 11, "mask": bytes([0x84, 255])}, "tamaño inesperado"),
        ({"kind": 2}, "máscara TGA"),
        ({"size": 4}, "máscara TGA"),
        ({"size": 100000}, "tamaño de mundo o de máscara"),
    ],
)
def test_bad_projects_leave_nothing_behind(tmp_path, changes, error):
    out = tmp_path / "salida" / "loot"
    with pytest.raises(ValueError, match=error):
        loottiers.import_project(_project(tmp_path, **changes), out)
    assert not out.exists() and not list(out.parent.glob("*")), "no queda nada a medias"


def test_the_importer_never_overwrites_a_folder(tmp_path, capsys):
    out = tmp_path / "loot"
    out.mkdir()
    (out / "mia.txt").write_text("no tocar", encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        main(["map-loot-tiers", "--project", str(_project(tmp_path)), "--out", str(out)])
    assert stop.value.code == 2 and "ya existe" in capsys.readouterr().err
    assert [path.name for path in out.iterdir()] == ["mia.txt"]
