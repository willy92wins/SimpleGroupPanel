"""Ficha de inventario V2a (docs/SPEC-V2.md §1.1, §2).

El mod es `tests/fakemod.py` en modo v2 (o v1 para el 409). El endpoint espera
el resultado; los tests arrancan el sondeo del mod falso en un hilo.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, inventory
from sgpanel.app import create_app
from sgpanel.config import Config
from sgpanel.sources import adminqueue

from .conftest import STEAM64, api_post, logged_client, make_config
from .fakemod import GROUP_ID, FakeMod, photo_inventory, sample_inventory

URL = f"/api/players/{STEAM64}/inventory/snapshot"


def _player(**state) -> dict[str, dict]:
    return {STEAM64: {"state": "online", **state}}


def _snapshot_url(steam64: str = STEAM64) -> str:
    return f"/api/players/{steam64}/inventory/snapshot"


def _inventory_ops(cfg: Config) -> list[dict]:
    return audit.recent_inventory_ops(cfg.db_path, 50)


# -- canal v2 ---------------------------------------------------------------


def test_channel_status_reads_v2_actions(profile_copy: Path):
    FakeMod(profile_copy)
    status = adminqueue.channel_status(profile_copy)
    assert status["alive"] is True
    assert status["version"] == 2
    assert "inventory_snapshot" in status["actions"]
    assert adminqueue.supports(status, "inventory_snapshot")


def test_channel_status_v2_requires_actions(profile_copy: Path):
    path = adminqueue.status_path(profile_copy)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"m_Version": 2, "m_PollSeconds": 5}), encoding="utf-8")
    status = adminqueue.channel_status(profile_copy, now=time.time() + 1)
    assert status["alive"] is False
    assert "m_Actions" in status["reason"] and status["version"] is None


def test_enqueue_snapshot_writes_v2_contract_json(profile_copy: Path):
    order_id = adminqueue.enqueue(profile_copy, "inventory_snapshot", "", STEAM64, "panel", args={})
    doc = json.loads((adminqueue.inbox_dir(profile_copy) / f"{order_id}.json").read_text(encoding="utf-8"))
    assert list(doc) == ["m_Version", "m_Id", "m_Action", "m_GroupId", "m_PlayerUid", "m_Actor", "m_Args"]
    assert doc["m_Version"] == 2
    assert doc["m_Action"] == "inventory_snapshot"
    assert doc["m_GroupId"] == ""
    assert doc["m_PlayerUid"] == STEAM64
    assert doc["m_Args"] == {}
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.tmp"))


@pytest.mark.parametrize(
    "action,group_id,uid,args",
    [
        ("inventory_snapshot", GROUP_ID, STEAM64, {}),
        ("inventory_snapshot", "", "..", {}),
        ("inventory_snapshot", "", STEAM64, []),
        ("remove_member", GROUP_ID, STEAM64, {}),
    ],
)
def test_enqueue_rejects_bad_v2_input(profile_copy: Path, action: str, group_id: str, uid: str, args):
    with pytest.raises(ValueError):
        adminqueue.enqueue(profile_copy, action, group_id, uid, "actor", args=args)
    assert not adminqueue.admin_dir(profile_copy).exists()


def test_outbox_over_256_kb_is_failed(profile_copy: Path):
    outbox = adminqueue.outbox_dir(profile_copy)
    outbox.mkdir(parents=True, exist_ok=True)
    order_id = "a" * 32
    (outbox / f"{order_id}.json").write_bytes(b"{" + b"x" * adminqueue.MAX_RESULT_BYTES + b"}")
    doc = adminqueue.read_result(profile_copy, order_id)
    assert doc is not None
    assert doc["m_Result"] == "failed" and doc["m_Detail"] == "snapshot too large"


# -- validación de m_Data ---------------------------------------------------


def _nested_item(depth: int) -> dict:
    item: dict = {"net": [1, 0], "type": "BandageDressing"}
    for _ in range(depth - 1):
        item = {
            "net": [2, 0],
            "type": "Backpack",
            "cargo": {"w": 1, "h": 1, "items": [{"row": 0, "col": 0, "w": 1, "h": 1, "item": item}]},
        }
    return item


def test_validate_snapshot_accepts_sample():
    data = sample_inventory(STEAM64)
    assert inventory.validate_snapshot(data) == 6


def test_validate_snapshot_depth_limit():
    data = sample_inventory(STEAM64)
    data["attachments"] = []
    data["hands"] = _nested_item(inventory.MAX_DEPTH)
    assert inventory.validate_snapshot(data) == inventory.MAX_DEPTH

    data["hands"] = _nested_item(inventory.MAX_DEPTH + 1)
    with pytest.raises(inventory.SnapshotDataError):
        inventory.validate_snapshot(data)


def test_validate_snapshot_object_limit():
    data = sample_inventory(STEAM64)
    data["hands"] = None
    data["attachments"] = [
        {"net": [index, 0], "type": "BandageDressing"} for index in range(inventory.MAX_OBJECTS)
    ]
    assert inventory.validate_snapshot(data) == inventory.MAX_OBJECTS

    data["attachments"].append({"net": [999, 0], "type": "BandageDressing"})
    with pytest.raises(inventory.SnapshotDataError):
        inventory.validate_snapshot(data)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.pop("player"),
        lambda data: data["player"].update({"pos": [1, 2]}),
        lambda data: data["player"].update({"alive": "si"}),
        lambda data: data.update({"taken_at_tick": -1}),
        lambda data: data.update({"hands": {"net": [1], "type": "X"}}),
        lambda data: data.update({"hands": {"net": [1, 0]}}),
        lambda data: data.update({"hands": {"net": [1, 0], "type": "X", "health01": 2.0}}),
        lambda data: data.update({"hands": {"net": [1, 0], "type": "X", "quantity": True}}),
        lambda data: data.update({"attachments": "no"}),
        lambda data: data.update({"hands": {"net": [1, 0], "type": "X", "cargo": {"w": 1, "h": 1, "items": [{"row": 0}]}}}),
    ],
)
def test_validate_snapshot_rejects_bad_types(mutate):
    data = sample_inventory(STEAM64)
    mutate(data)
    with pytest.raises(inventory.SnapshotDataError):
        inventory.validate_snapshot(data)


# -- endpoint ---------------------------------------------------------------


def test_snapshot_requires_session(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    app = create_app(cfg)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post(URL, json={}).status_code == 401


def test_snapshot_requires_csrf(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_player())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        assert client.post(URL, json={}).status_code == 403
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_snapshot_wrong_steam64_is_400(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_player())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, _snapshot_url("no-numerico"), {})
        assert response.status_code == 400
        assert "Steam64" in response.json()["error"]


def test_snapshot_dead_channel_is_503_and_writes_nothing(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, URL, {})
    assert response.status_code == 503
    assert "Canal de admin" in response.json()["error"]
    assert not adminqueue.admin_dir(profile_copy).exists()


def test_snapshot_with_v1_mod_is_409(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, version=1, players=_player())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, URL, {})
    assert response.status_code == 409
    assert "el mod no soporta inventario (actualízalo)" in response.json()["error"]
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_snapshot_when_mod_does_not_announce_action_is_409(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, actions=["remove_member", "dissolve_group"], players=_player())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, URL, {})
    assert response.status_code == 409
    assert "no soporta inventario" in response.json()["error"]


def test_snapshot_online_returns_live_photo(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_player())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, URL, {})
        finally:
            mod.stop()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["status"] == "ok" and body["result"] == "ok"
    assert body["source"] == "live"
    assert body["data"]["player"]["steam64"] == STEAM64
    assert isinstance(body["taken_at"], float) and body["taken_at"] > 0

    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))
    assert not list(adminqueue.outbox_dir(profile_copy).glob("*.json"))

    ops = _inventory_ops(cfg)
    assert len(ops) == 1
    op = ops[0]
    assert op["steam64"] == STEAM64
    assert op["action"] == "inventory_snapshot"
    assert op["result"] == "ok"
    assert op["object_count"] == 6
    assert op["finished"] is not None and op["actor"].startswith("ip=")
    order = audit.get_order(cfg.db_path, op["order_id"])
    assert order is not None and order["status"] == "ok" and order["action"] == "inventory_snapshot"


def test_snapshot_disconnect_photo_is_returned(tmp_path: Path, profile_copy: Path):
    taken = 1700000000.5
    mod = FakeMod(
        profile_copy,
        players={STEAM64: {"state": "offline", "photo": photo_inventory(STEAM64, taken_at=taken)}},
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, URL, {})
        finally:
            mod.stop()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"] == "ok" and body["ok"] is True
    assert body["source"] == "disconnect"
    assert body["taken_at"] == taken
    assert body["data"]["source"] == "disconnect"
    assert _inventory_ops(cfg)[0]["result"] == "ok"


def test_snapshot_offline_without_photo_is_not_online(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players={STEAM64: {"state": "offline", "photo": None}})
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, URL, {})
        finally:
            mod.stop()

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["result"] == "not_online"
    assert body["data"] is None and body["source"] is None and body["taken_at"] is None
    assert _inventory_ops(cfg)[0]["result"] == "not_online"


def test_snapshot_dead_player_is_not_alive(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players={STEAM64: {"state": "dead"}})
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, URL, {})
        finally:
            mod.stop()

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["result"] == "not_alive"
    assert body["data"] is None
    assert _inventory_ops(cfg)[0]["result"] == "not_alive"


def test_snapshot_oversized_outbox_is_failed(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_player(), padding=adminqueue.MAX_RESULT_BYTES + 1024)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, URL, {})
        finally:
            mod.stop()

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["result"] == "failed" and body["detail"] == "snapshot too large"
    assert body["data"] is None
    assert _inventory_ops(cfg)[0]["result"] == "failed"


def test_snapshot_malformed_data_is_controlled_502(tmp_path: Path, profile_copy: Path):
    broken = {"player": {"steam64": "no-es-steam64"}, "taken_at_tick": 1, "hands": None, "attachments": []}
    mod = FakeMod(profile_copy, players={STEAM64: {"state": "online", "inventory": broken}})
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, URL, {})
        finally:
            mod.stop()

    assert response.status_code == 502
    body = response.json()
    assert body["ok"] is False and body["result"] == "bad_data"
    assert "m_Data inválido" in body["error"]
    assert body["data"] is None
    op = _inventory_ops(cfg)[0]
    assert op["result"] == "bad_data" and op["object_count"] is None


def test_snapshot_of_another_player_is_bad_data(tmp_path: Path, profile_copy: Path):
    # El mod responde con el inventario de otro Steam64: el panel no lo acepta.
    other = "76561190000000002"
    mod = FakeMod(profile_copy, players=_player(inventory=sample_inventory(other)))
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, URL, {})
        finally:
            mod.stop()

    assert response.status_code == 502
    assert response.json()["result"] == "bad_data"


def test_path_hands_step_only_first():
    """Contrato del mod: el objeto en las manos se direcciona con {"hands": true} como primer paso."""
    assert inventory._path_problem([{"hands": True}]) is None
    assert inventory._path_problem([{"hands": True}, {"cargo": [0, 2]}]) is None
    assert inventory._path_problem([{"hands": True}, {"slot": "Mag"}]) is None
    assert inventory._path_problem([{"slot": "Back"}, {"hands": True}]) is not None
    assert inventory._path_problem([{"hands": False}]) is not None
    assert inventory._path_problem([{"hands": True, "slot": "Back"}]) is not None
