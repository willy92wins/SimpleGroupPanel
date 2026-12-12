"""Modo local 1.x con StorageLogger: foto, órdenes y salud por canal.

El SimpleGroup nuevo deja de escribir la foto del inventario y de aceptar sus
órdenes; todo eso pasa al canal de StorageLogger (`$profile:StorageLogger/admin/`).
Este bloque congela el comportamiento del panel local (BRIEF de la rama
`lane/v21-local-sl`):

- la ficha lee la foto de StorageLogger primero y de SimpleGroup después, y dice
  de qué mod viene;
- las órdenes de inventario van al canal vivo que anuncia esa acción concreta
  (StorageLogger primero); las de grupo siguen yendo siempre a SimpleGroup;
- cada orden recuerda su canal y su `outbox`/`inbox` se mira en ese canal, con
  las órdenes antiguas —sin canal guardado— en SimpleGroup;
- `prune_outbox` limpia los dos canales;
- un junction en `StorageLogger/admin` o en su `outbox` no se sigue.

El mod es `tests/fakemod.py`; `FakeMod(base=...)` ya sabe hablar por la carpeta
de cualquiera de los dos mods.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, card, inventory, orders, perms
from sgpanel.app import create_app
from sgpanel.config import Config
from sgpanel.deps import Principal
from sgpanel.sources import adminqueue, inventorysource

from .conftest import FIXTURES, STEAM64, api_post, logged_client, make_config
from .fakemod import GROUP_ID, GROUP_NAME, FakeMod, realistic_inventory
from .test_v21_inv_review import _junction

OTHER = "76561190000000002"
INVENTORY_ACTIONS = (
    "inventory_snapshot",
    "inventory_remove",
    "inventory_add",
    "inventory_cancel",
)


# -- utilidades -------------------------------------------------------------


def sl_admin(profile: Path) -> Path:
    return profile / "StorageLogger" / "admin"


def sg_admin(profile: Path) -> Path:
    return profile / "SimpleGroup" / "admin"


def write_photo(
    profile: Path,
    base: Path,
    *,
    steam64: str = STEAM64,
    name: str = "Dev",
) -> Path:
    """Foto del mod en `base/snapshots/<steam64>.json`."""
    directory = base / "snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{steam64}.json"
    path.write_text(
        json.dumps(realistic_inventory(steam64, name=name)), encoding="utf-8"
    )
    return path


def write_status(
    base: Path,
    *,
    actions: tuple[str, ...] = ("remove_member", "dissolve_group"),
    poll: int = 5,
) -> Path:
    """`status.json` v2 del canal con las acciones que se le pidan."""
    base.mkdir(parents=True, exist_ok=True)
    path = base / "status.json"
    path.write_text(
        json.dumps({"m_Version": 2, "m_PollSeconds": poll, "m_Actions": list(actions)}),
        encoding="utf-8",
    )
    now = time.time()
    os.utime(path, (now, now))
    return path


def principal(*, granted: tuple[str, ...] = ("inventory.view", "inventory.edit")) -> Principal:
    return Principal(
        steam64=STEAM64,
        session_id="sess-local",
        kind="password",
        owner=True,
        perms=perms.effective(granted, True),
        ip="",
        name="Dev",
    )


def local_cfg(tmp_path: Path, profile: Path) -> Config:
    cfg = make_config(tmp_path / "cfg", profile_dir=profile)
    audit.init_db(cfg.db_path)
    return cfg


def order_row(cfg: Config, order_id: str) -> dict[str, Any]:
    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None
    return row


# -- la foto en la ficha local ---------------------------------------------


def test_the_local_card_reads_the_photo_from_storage_logger(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sl_admin(profile), name="DesdeStorageLogger")
    cfg = local_cfg(tmp_path, profile)

    body = card.build(cfg, cfg.db_path, principal(), STEAM64, time.time())

    assert body["equipment"] is not None
    assert body["equipment"]["source_mod"] == inventorysource.MOD_STORAGELOGGER
    assert body["equipment"]["items"]["player"]["name"] == "DesdeStorageLogger"


def test_the_local_card_reads_the_photo_from_simplegroup_when_storage_logger_is_absent(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sg_admin(profile), name="DesdeSimpleGroup")
    cfg = local_cfg(tmp_path, profile)

    body = card.build(cfg, cfg.db_path, principal(), STEAM64, time.time())

    assert body["equipment"] is not None
    assert body["equipment"]["source_mod"] == inventorysource.MOD_SIMPLEGROUP
    assert body["equipment"]["items"]["player"]["name"] == "DesdeSimpleGroup"


def test_storage_logger_wins_the_local_card_when_both_have_a_photo(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sg_admin(profile), name="SimpleGroupViejo")
    write_photo(profile, sl_admin(profile), name="StorageLoggerNuevo")
    cfg = local_cfg(tmp_path, profile)

    body = card.build(cfg, cfg.db_path, principal(), STEAM64, time.time())

    assert body["equipment"] is not None
    assert body["equipment"]["source_mod"] == inventorysource.MOD_STORAGELOGGER
    assert body["equipment"]["items"]["player"]["name"] == "StorageLoggerNuevo"


# -- las órdenes de inventario van al canal que anuncia la acción -----------


def test_snapshot_order_goes_to_storage_logger_when_only_it_announces(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    mod = FakeMod(
        profile,
        base=sl_admin(profile),
        players={STEAM64: {"state": "online"}},
    )
    cfg = local_cfg(tmp_path, profile)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, f"/api/players/{STEAM64}/inventory/snapshot", {})
        finally:
            mod.stop()

    assert response.status_code == 200, response.text
    assert response.json()["result"] == "ok"
    rows = audit.recent_inventory_ops(cfg.db_path, 10)
    assert len(rows) == 1
    row = order_row(cfg, rows[0]["order_id"])
    assert row["channel"] == inventorysource.MOD_STORAGELOGGER
    # La orden la ejecutó el mod de StorageLogger; SimpleGroup no se tocó.
    assert mod.executed and mod.executed[0]["m_Action"] == adminqueue.SNAPSHOT_ACTION
    assert not sg_admin(profile).exists()
    assert list((sl_admin(profile) / "outbox").glob("*.json")) == []


def test_snapshot_order_uses_simplegroup_when_storage_logger_does_not_announce_it(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile), actions=("inventory_remove",))
    mod = FakeMod(profile, players={STEAM64: {"state": "online"}})
    cfg = local_cfg(tmp_path, profile)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, f"/api/players/{STEAM64}/inventory/snapshot", {})
        finally:
            mod.stop()

    assert response.status_code == 200, response.text
    rows = audit.recent_inventory_ops(cfg.db_path, 10)
    assert order_row(cfg, rows[0]["order_id"])["channel"] == inventorysource.MOD_SIMPLEGROUP
    assert mod.executed and mod.executed[0]["m_Action"] == adminqueue.SNAPSHOT_ACTION
    # El canal de StorageLogger no recibió la orden.
    assert not (sl_admin(profile) / "inbox").exists()


def test_snapshot_with_storage_logger_without_the_action_is_409(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile), actions=("inventory_remove", "inventory_add"))
    cfg = local_cfg(tmp_path, profile)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/players/{STEAM64}/inventory/snapshot", {})

    assert response.status_code == 409, response.text
    assert "no soporta inventario" in response.json()["error"]


def test_snapshot_without_any_channel_is_503(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    cfg = local_cfg(tmp_path, profile)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/players/{STEAM64}/inventory/snapshot", {})

    assert response.status_code == 503, response.text
    assert "Canal de admin" in response.json()["error"]


def test_group_orders_still_go_to_simplegroup_when_storage_logger_is_alive(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    (profile / "SimpleGroup").mkdir(parents=True)
    shutil.copy2(FIXTURES / "groups.json", profile / "SimpleGroup" / "groups.json")
    sl = FakeMod(profile, base=sl_admin(profile))
    sg = FakeMod(profile)
    cfg = local_cfg(tmp_path, profile)
    with logged_client(cfg) as client:
        response = api_post(
            client, f"/api/groups/{GROUP_ID}/dissolve", {"confirm_name": GROUP_NAME}
        )
        order_id = response.json()["order_id"]
        assert response.status_code == 202, response.text
        sg.poll_once()

    assert order_row(cfg, order_id)["channel"] == inventorysource.MOD_SIMPLEGROUP
    assert sg.executed and sg.executed[0]["m_Action"] == "dissolve_group"
    assert list((sl_admin(profile) / "inbox").glob("*.json")) == []


# -- cada orden recuerda su canal -------------------------------------------


def test_a_storage_logger_order_is_resolved_in_its_own_outbox(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    mod = FakeMod(
        profile,
        base=sl_admin(profile),
        players={STEAM64: {"state": "online"}},
    )
    cfg = local_cfg(tmp_path, profile)
    order_id, _channel = inventory.start_snapshot(cfg, STEAM64, "panel")
    assert order_row(cfg, order_id)["channel"] == inventorysource.MOD_STORAGELOGGER
    mod.poll_once()

    row = orders.resolve_order(cfg, order_id)

    assert row is not None and row["status"] == "ok" and row["result"] == "ok"
    assert list((sl_admin(profile) / "outbox").glob("*.json")) == []
    assert list((sl_admin(profile) / "inbox").glob("*.json")) == []


def test_a_storage_logger_order_is_cancelled_in_its_own_inbox(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    mod = FakeMod(
        profile,
        base=sl_admin(profile),
        players={STEAM64: {"state": "offline", "photo": None}},
    )
    cfg = local_cfg(tmp_path, profile)
    pending_id, _channel = inventory.start_edit(
        cfg,
        STEAM64,
        "panel",
        inventory.REMOVE_ACTION,
        {"type": "AKM", "net": [21, 0]},
        item_type="AKM",
        net=[21, 0],
    )
    mod.poll_once()
    queued = orders.resolve_order(cfg, pending_id)
    assert queued is not None and queued["status"] == orders.QUEUED

    cancel_id = inventory.start_cancel(cfg, STEAM64, pending_id, "panel")
    assert (sl_admin(profile) / "inbox" / f"{cancel_id}.json").is_file()
    assert not sg_admin(profile).exists()
    mod.poll_once()

    row = orders.resolve_order(cfg, pending_id)
    assert row is not None and row["status"] == "cancelled"
    assert row["result"] == "cancelled"


def test_a_late_storage_logger_result_is_reconciled_in_its_own_channel(
    tmp_path: Path,
) -> None:
    """El resultado que llega tras cancelar por plazo se lee del canal guardado."""
    profile = tmp_path / "profile"
    mod = FakeMod(
        profile,
        base=sl_admin(profile),
        players={STEAM64: {"state": "online"}},
    )
    cfg = local_cfg(tmp_path, profile)
    order_id, _channel = inventory.start_edit(
        cfg,
        STEAM64,
        "panel",
        inventory.REMOVE_ACTION,
        {"type": "AKM", "net": [21, 0]},
        item_type="AKM",
        net=[21, 0],
    )
    created = order_row(cfg, order_id)["created"]
    deadline = adminqueue.result_wait_seconds(5)
    cancelled = orders.resolve_order(cfg, order_id, now=created + deadline + 1)
    assert cancelled is not None and cancelled["status"] == "cancelled"

    # El mod cogió la orden y escribe el resultado final justo después.
    outbox = sl_admin(profile) / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / f"{order_id}.json").write_text(
        json.dumps(
            {
                "m_Id": order_id,
                "m_Result": "ok",
                "m_Detail": "tarde",
                "m_Data": realistic_inventory(STEAM64),
            }
        ),
        encoding="utf-8",
    )

    reconciled = orders.reconcile_late(cfg)

    assert [item["order_id"] for item in reconciled] == [order_id]
    row = order_row(cfg, order_id)
    assert row["status"] == "ok" and row["channel"] == inventorysource.MOD_STORAGELOGGER
    assert list(outbox.glob("*.json")) == []


def test_a_legacy_order_without_channel_is_resolved_in_simplegroup(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    mod = FakeMod(profile, players={STEAM64: {"state": "online"}})
    cfg = local_cfg(tmp_path, profile)
    order_id = adminqueue.enqueue(
        profile, adminqueue.SNAPSHOT_ACTION, "", STEAM64, "panel", args={}
    )
    audit.create_order(cfg.db_path, order_id, adminqueue.SNAPSHOT_ACTION, "", STEAM64, "panel")
    # Fila de una versión anterior: el canal quedó vacío.
    conn = audit.connect(cfg.db_path)
    try:
        conn.execute("UPDATE admin_orders SET channel = '' WHERE id = ?", (order_id,))
        conn.commit()
    finally:
        conn.close()
    mod.poll_once()

    row = orders.resolve_order(cfg, order_id)

    assert row is not None and row["status"] == "ok"
    assert list((sg_admin(profile) / "outbox").glob("*.json")) == []


def test_a_legacy_database_gains_the_channel_column_as_simplegroup(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    try:
        conn.executescript(
            "CREATE TABLE admin_orders ("
            " id TEXT PRIMARY KEY, action TEXT NOT NULL, group_id TEXT NOT NULL,"
            " player_uid TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL DEFAULT '',"
            " created REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending',"
            " result TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',"
            " updated REAL NOT NULL);"
        )
        conn.execute(
            "INSERT INTO admin_orders (id, action, group_id, created, updated)"
            " VALUES (?, 'remove_member', 'grp_1', 1.0, 1.0)",
            ("a" * 32,),
        )
        conn.commit()
    finally:
        conn.close()

    audit.init_db(db)

    columns = {
        row["name"] for row in audit.connect(db).execute("PRAGMA table_info(admin_orders)")
    }
    assert "channel" in columns
    assert audit.get_order(db, "a" * 32)["channel"] == inventorysource.MOD_SIMPLEGROUP


# -- prune y salud ----------------------------------------------------------


def test_prune_outbox_cleans_both_channels(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    old = time.time() - 8 * 86400
    stale: list[Path] = []
    for base in (sl_admin(profile), sg_admin(profile)):
        outbox = base / "outbox"
        outbox.mkdir(parents=True, exist_ok=True)
        path = outbox / f"{'a' * 31}{len(stale)}.json"
        path.write_text(
            json.dumps({"m_Id": path.stem, "m_Result": "ok"}), encoding="utf-8"
        )
        import os

        os.utime(path, (old, old))
        stale.append(path)

    assert adminqueue.prune_outbox(profile) == 2
    assert all(not path.exists() for path in stale)


def test_state_shows_the_two_admin_channels(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    FakeMod(profile, base=sl_admin(profile))
    cfg = local_cfg(tmp_path, profile)
    with logged_client(cfg) as client:
        state = client.get("/api/state").json()

    assert state["admin_channel"]["alive"] is True
    assert state["admin_channel"]["mod"] == inventorysource.MOD_STORAGELOGGER
    channels = state["admin_channels"]
    assert channels[inventorysource.MOD_STORAGELOGGER]["alive"] is True
    assert channels[inventorysource.MOD_SIMPLEGROUP]["alive"] is False
    assert channels[inventorysource.MOD_SIMPLEGROUP]["reason"]


# -- junctions en StorageLogger --------------------------------------------


def test_a_storage_logger_admin_junction_is_not_followed(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    outside = tmp_path / "outside_admin"
    outside.mkdir(parents=True)
    write_photo(profile, outside)
    base = sl_admin(profile)
    base.parent.mkdir(parents=True)
    if not _junction(base, outside):
        pytest.skip("junctions no disponibles en este entorno")

    assert inventorysource.read_photo(profile, STEAM64) == (None, None)
    cfg = local_cfg(tmp_path, profile)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/players/{STEAM64}/inventory/snapshot", {})
    assert response.status_code == 503, response.text


def test_a_storage_logger_outbox_junction_is_not_read_or_consumed(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    (profile / "StorageLogger").mkdir(parents=True)
    outside = tmp_path / "outside"
    outbox = outside / "outbox"
    outbox.mkdir(parents=True)
    order_id = "b" * 32
    victim = outbox / f"{order_id}.json"
    victim.write_text(
        json.dumps({"m_Id": order_id, "m_Result": "ok"}), encoding="utf-8"
    )
    base = sl_admin(profile)
    if not _junction(base, outside):
        pytest.skip("junctions no disponibles en este entorno")

    assert adminqueue.read_result(profile, order_id, base=base) is None
    assert adminqueue.consume_result(profile, order_id, base=base) is False
    assert victim.exists()
