"""B3: reparto de la validación por esquema y rutas estáticas del visor.

Las cinco puertas que hoy llaman a `inventory.validate_snapshot` reparten por
`doc.get("schema") == 2` hacia `inventory_db.validate_doc` (PLAN §1). El esquema 1
-la foto del mod- sigue intacto. Cada test sirve un documento de esquema 2 por la
puerta real: si la puerta siguiera llamando a `validate_snapshot`, rechazaría el
documento (esquema cerrado de §1.1) y el test fallaría.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import playersdb_examples as ex  # noqa: E402

from sgpanel import audit, card, inventory, inventory_db as inv  # noqa: E402
from sgpanel.app import create_app  # noqa: E402
from sgpanel.sources import adminqueue, inventorysource, snapshots  # noqa: E402
from sgpanel.sources.playersdb_blob import decode_blob  # noqa: E402

from .conftest import STEAM64, logged_client, make_config  # noqa: E402
from .fakemod import FakeMod, realistic_inventory  # noqa: E402

FIXTURES = HERE / "fixtures" / "inventory_db"
OTHER = "76561190000000002"
CATALOG_META = {
    "state": "ready",
    "fingerprint": "test-catalog-min",
    "mods_source": "config",
    "mods": ["@ExampleMod"],
    "unreadable": [],
}
SAVED = {"saved_at": "2026-12-13T10:02:37Z", "precision_s": 5}


def catalog_min() -> dict[str, Any]:
    return json.loads((FIXTURES / "catalog_min.json").read_text(encoding="utf-8"))


def db_document(steam64: str = STEAM64, *, saved: dict | None = None) -> dict[str, Any]:
    """Documento §3 real (blob sintético + catálogo de prueba)."""
    entries = catalog_min()["classes"]
    return inv.build_doc(
        decode_blob(ex.nested()),
        lambda name: entries.get(str(name).lower()),
        steam64=steam64,
        read_at="2026-12-13T10:03:00Z",
        saved=SAVED if saved is None else saved,
        catalog_meta=CATALOG_META,
    )


def profile(tmp_path: Path) -> Path:
    path = tmp_path / "profile"
    path.mkdir()
    return path


def photo_file(base: Path, doc: dict[str, Any], *, steam64: str = STEAM64) -> Path:
    directory = base / "snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{steam64}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# El reparto
# --------------------------------------------------------------------------- #


def test_validate_photo_dispatches_each_schema() -> None:
    doc = db_document()
    assert inv.validate_doc(doc) == 4
    assert inventory.validate_photo(doc) == 4
    # El esquema 1 no cambia: misma cuenta que `validate_snapshot`.
    photo = realistic_inventory(STEAM64)
    assert inventory.validate_photo(photo) == inventory.validate_snapshot(photo)


def test_validate_photo_keeps_the_closed_schema_of_schema_2() -> None:
    doc = db_document()
    doc["nodes"][0]["extra"] = True
    with pytest.raises(inventory.SnapshotDataError) as error:
        inventory.validate_photo(doc)
    assert "nodes[0]" in str(error.value)

    broken = db_document()
    broken["nodes"][0]["children"] = [1, 1]
    with pytest.raises(inventory.SnapshotDataError):
        inventory.validate_photo(broken)


def test_validate_photo_rejects_a_document_that_is_not_an_object() -> None:
    with pytest.raises(inventory.SnapshotDataError):
        inventory.validate_photo("schema 2")


def test_photo_steam64_reads_both_schemas() -> None:
    assert inventory.photo_steam64(db_document()) == STEAM64
    assert inventory.photo_steam64(realistic_inventory(STEAM64)) == STEAM64
    assert inventory.photo_steam64(None) == ""
    assert inventory.photo_steam64({}) == ""


# -- puerta 1: `card._photo`, la foto del perfil -----------------------------


def test_card_accepts_a_schema_2_photo_from_the_profile(tmp_path: Path) -> None:
    cfg = make_config(tmp_path, profile_dir=profile(tmp_path))
    base = cfg.dayz.profile_dir / "StorageLogger" / "admin"
    photo_file(base, db_document())

    found = card._photo(cfg, cfg.db_path, STEAM64)

    assert found is not None
    assert found["count"] == 4
    assert found["doc"]["schema"] == 2
    assert found["source_mod"] == "storagelogger"


# -- puerta 2: `card._photo`, la última foto de la base ----------------------


def test_card_accepts_a_schema_2_photo_from_the_database(tmp_path: Path) -> None:
    cfg = make_config(tmp_path, profile_dir=profile(tmp_path))
    audit.init_db(cfg.db_path)
    audit.save_inventory_photo(cfg.db_path, STEAM64, db_document())

    found = card._photo(cfg, cfg.db_path, STEAM64)

    assert found is not None
    assert found["count"] == 4
    assert found["doc"]["schema"] == 2
    assert found["source"] == "disconnect"


# -- puerta 3: `inventorysource.request_snapshot` (el canal del mod) ---------


def test_the_mod_channel_accepts_a_schema_2_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_dir = profile(tmp_path)
    doc = db_document()
    with FakeMod(profile_dir, players={STEAM64: {"state": "online"}}) as mod:
        mod.start()
        monkeypatch.setattr(
            adminqueue, "read_result", lambda *args, **kwargs: {"m_Result": "ok", "m_Data": doc}
        )
        ok, detail, data = inventorysource.request_snapshot(profile_dir, STEAM64)

    assert ok is True, detail
    assert data["photo"] == doc
    assert data["pending"] is False


def test_the_mod_channel_rejects_a_broken_schema_2_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_dir = profile(tmp_path)
    doc = db_document()
    doc["roots"] = [99]
    with FakeMod(profile_dir, players={STEAM64: {"state": "online"}}) as mod:
        mod.start()
        monkeypatch.setattr(
            adminqueue, "read_result", lambda *args, **kwargs: {"m_Result": "ok", "m_Data": doc}
        )
        ok, detail, _data = inventorysource.request_snapshot(profile_dir, STEAM64)

    assert ok is False
    assert detail.startswith("bad_data: ")
    assert "roots" in detail


# -- puerta 4: `snapshots.read_saved` ---------------------------------------


def test_read_saved_accepts_a_schema_2_photo(tmp_path: Path) -> None:
    profile_dir = profile(tmp_path)
    base = profile_dir / "SimpleGroup" / "admin"
    photo_file(base, db_document())

    photo = snapshots.read_saved(profile_dir, STEAM64, base=base)

    assert photo is not None
    assert photo[snapshots.COUNT_KEY] == 4
    assert photo["schema"] == 2


def test_read_saved_still_rejects_another_players_schema_2_photo(tmp_path: Path) -> None:
    profile_dir = profile(tmp_path)
    base = profile_dir / "SimpleGroup" / "admin"
    photo_file(base, db_document(OTHER))

    assert snapshots.read_saved(profile_dir, STEAM64, base=base) is None


# -- puerta 5: `inventory._validated` ---------------------------------------


def test_the_order_validator_accepts_a_schema_2_document() -> None:
    assert inventory._validated(db_document(), {"player_uid": STEAM64}) == 4


def test_the_order_validator_rejects_another_players_document() -> None:
    with pytest.raises(inventory.SnapshotDataError):
        inventory._validated(db_document(OTHER), {"player_uid": STEAM64})


# --------------------------------------------------------------------------- #
# Rutas estáticas (PLAN §4)
# --------------------------------------------------------------------------- #


def test_the_inventory_view_static_files_need_a_session(tmp_path: Path) -> None:
    cfg = make_config(tmp_path, profile_dir=profile(tmp_path))
    with TestClient(create_app(cfg), base_url="https://testserver") as client:
        for name in ("inventory-db.js", "inventory-db.css"):
            response = client.get(f"/static/{name}", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"] == "/login"


def test_the_inventory_view_static_files_are_served_with_a_session(tmp_path: Path) -> None:
    cfg = make_config(tmp_path, profile_dir=profile(tmp_path))
    with logged_client(cfg) as client:
        js = client.get("/static/inventory-db.js")
        css = client.get("/static/inventory-db.css")
        app_js = client.get("/static/app.js")

    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert js.content == (HERE.parent / "sgpanel" / "static" / "inventory-db.js").read_bytes()

    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert css.content == (HERE.parent / "sgpanel" / "static" / "inventory-db.css").read_bytes()

    # Como `app.js`: el navegador pregunta cada vez (el visor cambia con el panel).
    assert js.headers["cache-control"] == "private, no-cache"
    assert app_js.status_code == 200
