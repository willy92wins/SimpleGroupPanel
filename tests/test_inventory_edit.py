"""Edición de inventario V2b (`docs/SPEC-V2.md` §1.2-§1.5 y §2).

El mod es `tests/fakemod.py` en modo v2 (o v1 para el 409). Los tests del
endpoint arrancan el sondeo del mod falso en un hilo; los de la cola pueden
usar el sondeo en segundo plano de la app (`queued_poll_interval=`) o llamar a
`inventory.poll_queued_orders` directamente.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, inventory, orders, typesxml
from sgpanel.app import create_app
from sgpanel.config import Config
from sgpanel.sources import adminqueue

from .conftest import FIXTURES, STEAM64, api_post, logged_client, make_config
from .fakemod import FakeMod, sample_inventory

REMOVE_URL = f"/api/players/{STEAM64}/inventory/remove"
ADD_URL = f"/api/players/{STEAM64}/inventory/add"
PENDING_URL = f"/api/players/{STEAM64}/inventory/pending"
CLASSES_URL = "/api/inventory/classes"


def _online(**state) -> dict[str, dict]:
    return {STEAM64: {"state": "online", **state}}


def _offline(**state) -> dict[str, dict]:
    return {STEAM64: {"state": "offline", **state}}


def _cancel_url(order_id: str) -> str:
    return f"{PENDING_URL}/{order_id}/cancel"


def _ops(cfg: Config, limit: int = 20) -> list[dict]:
    return audit.recent_inventory_ops(cfg.db_path, limit)


def _wait_status(cfg: Config, order_id: str, timeout: float = 8.0) -> dict | None:
    deadline = time.monotonic() + timeout
    row = audit.get_order(cfg.db_path, order_id)
    while time.monotonic() < deadline and (row is None or row["status"] not in orders.TERMINAL):
        time.sleep(0.02)
        row = audit.get_order(cfg.db_path, order_id)
    return row


# -- autenticación y validación de la petición ------------------------------


def test_edit_requires_session(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with TestClient(create_app(cfg), base_url="https://testserver") as client:
        assert client.post(REMOVE_URL, json={"net": [21, 0], "type": "AKM"}).status_code == 401
        assert client.post(ADD_URL, json={"type": "Rag"}).status_code == 401
        assert client.get(PENDING_URL).status_code == 401
        assert client.get(CLASSES_URL).status_code == 401


def test_edit_requires_csrf(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        assert client.post(REMOVE_URL, json={"net": [21, 0], "type": "AKM", "confirm": True}).status_code == 403
        assert client.post(ADD_URL, json={"type": "Rag", "confirm": True}).status_code == 403
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


@pytest.mark.parametrize(
    "payload",
    [
        {"net": [21, 0], "type": "AKM"},  # sin confirm
        {"net": [21, 0], "type": "AKM", "confirm": False},
        {"net": [21, 0], "type": "AKM", "confirm": "no"},
    ],
)
def test_remove_without_confirm_is_400(tmp_path: Path, profile_copy: Path, payload: dict):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, REMOVE_URL, payload)
        assert response.status_code == 400
        assert "confirm" in response.json()["error"]
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "AKM", "confirm": True},
        {"path": [{"slot": "Back"}], "confirm": True},
        {"net": "21", "type": "AKM", "confirm": True},
        {"net": [21], "type": "AKM", "confirm": True},
        {"net": [-1, 0], "type": "AKM", "confirm": True},
        {"net": [21, 0], "type": "AKM!", "confirm": True},
        {"net": [21, 0], "type": "", "confirm": True},
        {"net": [21, 0], "path": [{"slot": "Back"}], "type": "AKM", "confirm": True},
        {"path": [], "type": "AKM", "confirm": True},
        {"path": [{"slot": ""}], "type": "AKM", "confirm": True},
        {"path": [{"cargo": [0]}], "type": "AKM", "confirm": True},
        {"path": [{"slot": "Back", "cargo": [0, 0]}], "type": "AKM", "confirm": True},
    ],
)
def test_remove_bad_format_is_400(tmp_path: Path, profile_copy: Path, payload: dict):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, REMOVE_URL, payload)
        assert response.status_code == 400, response.text
        assert response.json()["ok"] is False
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_bad_steam64_is_400(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(
            client, "/api/players/no-numerico/inventory/remove", {"net": [21, 0], "type": "AKM", "confirm": True}
        )
        assert response.status_code == 400


def test_add_bad_format_is_400(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        for payload in (
            {"type": "Rag", "quantity": 0, "confirm": True},
            {"type": "Rag", "quantity": "3", "confirm": True},
            {"type": "Rag", "quantity": True, "confirm": True},
            {"type": "Rag", "parent_net": [1], "confirm": True},
            {"type": "Rag", "parent_net": [21, 0], "parent_path": [{"slot": "Back"}], "confirm": True},
            {"type": "Rag"},
        ):
            response = api_post(client, ADD_URL, payload)
            assert response.status_code == 400, payload
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_edit_dead_channel_is_503(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True})
        assert response.status_code == 503
        assert "Canal de admin" in response.json()["error"]
        response = api_post(client, ADD_URL, {"type": "Rag", "confirm": True})
        assert response.status_code == 503
    assert not adminqueue.admin_dir(profile_copy).exists()


def test_edit_with_v1_mod_is_409(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, version=1, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True})
        assert response.status_code == 409
        assert "no soporta inventory_remove" in response.json()["error"]
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_edit_when_mod_does_not_announce_the_action_is_409(tmp_path: Path, profile_copy: Path):
    FakeMod(
        profile_copy,
        actions=["remove_member", "dissolve_group", "inventory_snapshot"],
        players=_online(),
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, ADD_URL, {"type": "Rag", "confirm": True})
        assert response.status_code == 409
        assert "inventory_add" in response.json()["error"]


# -- remove / add en vivo ---------------------------------------------------


def test_remove_ok_returns_new_photo(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            snapshot = api_post(client, f"/api/players/{STEAM64}/inventory/snapshot", {})
            assert snapshot.status_code == 200, snapshot.text
            assert snapshot.json()["result"] == "ok"

            response = api_post(client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True})
        finally:
            mod.stop()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["result"] == "ok" and body["status"] == "ok"
    assert body["source"] == "live"
    assert body["applied"] is True and body["has_photo"] is True
    assert body["data"]["attachments"] == []  # el AKM y su contenido ya no están
    assert body["data"]["hands"]["type"] == "Mag_STANAG_30Rnd"
    assert isinstance(body["order_id"], str) and len(body["order_id"]) == 32

    op = _ops(cfg)[0]
    assert op["action"] == "inventory_remove"
    assert op["item_type"] == "AKM"
    assert json.loads(op["net"]) == [21, 0]
    assert op["result"] == "ok" and op["object_count"] == 3
    assert op["has_before"] and op["has_after"]

    stored = audit.get_inventory_op(cfg.db_path, op["order_id"])
    assert stored is not None
    before = audit.unpack_photo(stored["photo_before"])
    after = audit.unpack_photo(stored["photo_after"])
    assert any(item["type"] == "AKM" for item in before["attachments"])
    assert after["attachments"] == []
    # La foto de después también queda como «última foto» del jugador.
    latest = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert latest is not None and latest["data"]["attachments"] == []


def test_remove_by_path_works(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(
                client, REMOVE_URL, {"path": [{"slot": "Back"}], "type": "AKM", "confirm": True}
            )
        finally:
            mod.stop()
    assert response.status_code == 200, response.text
    assert response.json()["result"] == "ok"
    assert response.json()["data"]["attachments"] == []
    op = _ops(cfg)[0]
    assert json.loads(op["item_path"]) == [{"slot": "Back"}]
    assert op["net"] == ""


def test_remove_missing_net_is_not_found(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, REMOVE_URL, {"net": [999, 0], "type": "AKM", "confirm": True})
        finally:
            mod.stop()
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["result"] == "not_found"
    assert body["data"] is None
    assert body["applied"] is False and body["has_photo"] is False
    op = _ops(cfg)[0]
    assert op["result"] == "not_found" and op["finished"] is not None
    assert not op["has_after"]
    # Tras `not_found` no se reintenta: no hay nada más en el canal.
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_remove_type_mismatch(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "BandageDressing", "confirm": True}
            )
        finally:
            mod.stop()
    assert response.status_code == 200
    assert response.json()["result"] == "type_mismatch"
    assert _ops(cfg)[0]["result"] == "type_mismatch"


def test_add_ok_top_level(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, ADD_URL, {"type": "BandageDressing", "confirm": True})
        finally:
            mod.stop()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["result"] == "ok"
    assert body["applied"] is True and body["has_photo"] is True
    added = [item for item in body["data"]["attachments"] if item["type"] == "BandageDressing"]
    assert len(added) == 1
    assert added[0]["path"] == [{"slot": "Body"}]
    assert body["result"] == "ok" and _ops(cfg)[0]["item_type"] == "BandageDressing"


def test_add_ok_into_container_with_quantity(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(
                client,
                ADD_URL,
                {"type": "Rag", "parent_net": [21, 0], "quantity": 3, "confirm": True},
            )
        finally:
            mod.stop()
    assert response.status_code == 200, response.text
    akm = next(item for item in response.json()["data"]["attachments"] if item["type"] == "AKM")
    entries = akm["cargo"]["items"]
    assert len(entries) == 2
    rag = entries[-1]["item"]
    assert rag["type"] == "Rag" and rag["quantity"] == 3
    assert rag["path"] == [{"slot": "Back"}, {"cargo": [0, 1]}]


def test_add_bad_class(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(client, ADD_URL, {"type": "NoSuchClass", "confirm": True})
        finally:
            mod.stop()
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["result"] == "bad_class"
    assert body["data"] is None
    assert _ops(cfg)[0]["result"] == "bad_class"


def test_add_no_space(tmp_path: Path, profile_copy: Path):
    # El contenedor ya tiene un objeto y el mod falso admite uno solo.
    mod = FakeMod(profile_copy, players=_online(), capacity=1)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(
                client, ADD_URL, {"type": "Rag", "parent_net": [21, 0], "confirm": True}
            )
        finally:
            mod.stop()
    assert response.status_code == 200
    assert response.json()["result"] == "no_space"
    assert _ops(cfg)[0]["result"] == "no_space"


def test_add_to_missing_parent_is_not_found(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(
                client, ADD_URL, {"type": "Rag", "parent_net": [999, 0], "confirm": True}
            )
        finally:
            mod.stop()
    assert response.status_code == 200
    assert response.json()["result"] == "not_found"


# -- cola de jugador desconectado (§1.5) ------------------------------------


def _edit_with_outbox(
    cfg: Config,
    profile: Path,
    *,
    code: str = "ok",
    detail: str = "",
    data: Any = None,
) -> tuple[int, dict, str]:
    """Cierra una edición con el `outbox` del contrato escrito a mano.

    El mod falso siempre manda foto en `ok`; el caso «aplicada sin foto»
    (§1.1: `ok` sin `m_Data`, `m_Detail` terminado en «; snapshot too large»)
    solo lo produce el mod real, así que aquí se construye su documento.
    Devuelve `(http_status, cuerpo, order_id)`.
    """
    FakeMod(profile, players=_online())  # solo el latido: el canal queda vivo
    order_id, _channel = inventory.start_edit(
        cfg,
        STEAM64,
        "ip=127.0.0.1 session=test",
        inventory.REMOVE_ACTION,
        {"type": "AKM", "net": [21, 0]},
        item_type="AKM",
        net=[21, 0],
    )
    doc: dict[str, Any] = {"m_Version": 2, "m_Id": order_id, "m_Result": code, "m_Detail": detail}
    if data is not None:
        doc["m_Data"] = data
    outbox = adminqueue.outbox_dir(profile) / f"{order_id}.json"
    outbox.write_text(json.dumps(doc), encoding="utf-8")

    row = orders.resolve_order(cfg, order_id)
    assert row is not None and row["status"] == "ok"
    status_code, body = inventory.complete_edit(cfg, order_id, row, doc)
    return status_code, body, order_id


# -- edición aplicada sin foto nueva (> 256 KB, §1.1) -----------------------


def test_edit_ok_without_photo_is_ok_without_snapshot(tmp_path: Path, profile_copy: Path):
    """`ok` sin `m_Data`: la edición se aplicó; no hay foto «de después»."""
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    status_code, body, order_id = _edit_with_outbox(
        cfg,
        profile_copy,
        detail="objeto borrado con su contenido; snapshot too large",
    )

    assert status_code == 200
    assert body["ok"] is True and body["result"] == "ok" and body["status"] == "ok"
    assert body["order_id"] == order_id
    # Los dos campos que lee la interfaz: se aplicó y no hay foto nueva.
    assert body["applied"] is True and body["has_photo"] is False
    assert body["data"] is None and body["source"] is None and body["taken_at"] is None
    assert body["detail"] == "objeto borrado con su contenido; snapshot too large"

    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None
    assert op["result"] == "ok" and op["finished"] is not None
    assert op["object_count"] is None and op["photo_after"] is None
    assert op["item_type"] == "AKM"

    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None and row["status"] == "ok" and row["result"] == "ok"
    # Sin foto nueva no se inventa una «última foto» del jugador.
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is None


def test_edit_ok_without_photo_and_without_detail_says_so(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    status_code, body, _order_id = _edit_with_outbox(cfg, profile_copy, detail="")

    assert status_code == 200
    assert body["applied"] is True and body["has_photo"] is False
    assert body["detail"] == inventory.APPLIED_WITHOUT_PHOTO_DETAIL
    assert "aplicada" in body["detail"]


def test_edit_ok_with_invalid_data_is_still_bad_data(tmp_path: Path, profile_copy: Path):
    """`ok` CON `m_Data` inválido sigue siendo `bad_data` (502), no `ok`."""
    broken = {
        "player": {"steam64": "no-es-steam64", "name": "Dev", "type": "SurvivorM_Mirek",
                   "pos": [0, 0, 0], "alive": True},
        "taken_at_tick": 1,
        "hands": None,
        "attachments": [],
    }
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    status_code, body, order_id = _edit_with_outbox(
        cfg, profile_copy, detail="objeto borrado con su contenido", data=broken
    )

    assert status_code == 502
    assert body["ok"] is False and body["result"] == "bad_data"
    assert body["data"] is None and body["has_photo"] is False
    assert "m_Data inválido" in body["detail"]

    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None
    assert op["result"] == "bad_data" and op["finished"] is not None
    assert op["object_count"] is None and op["photo_after"] is None


def test_queued_edit_applied_without_photo_closes_as_ok(tmp_path: Path, profile_copy: Path):
    """Al reconectar, un `ok` sin foto cierra la pendiente como `ok`, no `bad_data`."""
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            queued = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True}
            ).json()
        finally:
            mod.stop()
    assert queued["result"] == "queued"
    assert queued["applied"] is False and queued["has_photo"] is False
    order_id = queued["id"]

    # El mod aplica la pendiente al reconectar, pero no puede mandar la foto.
    pending = mod.pending_files(STEAM64)
    assert len(pending) == 1
    pending[0].unlink()
    doc = {
        "m_Version": 2,
        "m_Id": order_id,
        "m_Result": "ok",
        "m_Detail": "objeto borrado con su contenido; snapshot too large",
    }
    (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").write_text(
        json.dumps(doc), encoding="utf-8"
    )

    assert inventory.poll_queued_orders(cfg)

    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None and row["status"] == "ok" and row["result"] == "ok"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None
    assert op["result"] == "ok" and op["finished"] is not None and op["photo_after"] is None
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is None


def test_queued_is_not_final_and_does_not_expire(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(
                client, REMOVE_URL, {"path": [{"slot": "Back"}], "type": "AKM", "confirm": True}
            )
            assert response.status_code == 202, response.text
            body = response.json()
            assert body["ok"] is True and body["result"] == "queued" and body["pending"] is True
            assert body["applied"] is False and body["has_photo"] is False
            order_id = body["id"]
            assert body["order_id"] == order_id

            # El outbox con `queued` sigue ahí (no se consume)…
            outbox = adminqueue.outbox_dir(profile_copy) / f"{order_id}.json"
            assert json.loads(outbox.read_text(encoding="utf-8"))["m_Result"] == "queued"

            # …y el plazo de cancelación/unknown no se le aplica (§1.5),
            # ni siquiera aunque hayan pasado días.
            later = orders.resolve_order(cfg, order_id, now=time.time() + 3 * 86400)
            assert later is not None and later["status"] == "queued"
            assert outbox.is_file()

            pending = client.get(PENDING_URL).json()
            assert pending["count"] == 1
            item = pending["pending"][0]
            assert item["id"] == order_id
            assert item["action"] == "inventory_remove"
            assert item["type"] == "AKM"
            assert item["path"] == [{"slot": "Back"}]
            assert item["net"] is None
            assert isinstance(item["created_iso"], str)
        finally:
            mod.stop()

    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None and row["status"] == "queued"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "queued" and op["finished"] is None


def test_reconnect_applies_pending_and_closes_the_row(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            queued = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True}
            ).json()
        finally:
            mod.stop()
        order_id = queued["id"]
        assert queued["result"] == "queued"

        assert mod.reconnect(STEAM64) == [(order_id, "ok")]
        assert inventory.poll_queued_orders(cfg)  # el sondeo en segundo plano

        row = _wait_status(cfg, order_id)
        assert row is not None and row["status"] == "ok" and row["result"] == "ok"
        assert client.get(PENDING_URL).json()["count"] == 0

    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None
    assert op["result"] == "ok" and op["finished"] is not None and op["object_count"] == 3
    after = audit.unpack_photo(op["photo_after"])
    assert after["attachments"] == []
    assert not (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").exists()
    assert not mod.pending_files(STEAM64)


def test_queued_poller_closes_in_the_background(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, queued_poll_interval=0.05) as client:
        mod.start()
        try:
            queued = api_post(client, ADD_URL, {"type": "Rag", "confirm": True}).json()
        finally:
            mod.stop()
        assert queued["result"] == "queued"
        order_id = queued["id"]

        mod.reconnect(STEAM64)
        row = _wait_status(cfg, order_id)

    assert row is not None and row["status"] == "ok"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "ok" and op["photo_after"] is not None


def test_new_character_is_not_found(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            queued = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True}
            ).json()
        finally:
            mod.stop()
        order_id = queued["id"]
        assert mod.reconnect(STEAM64, same_character=False) == [(order_id, "not_found")]
        inventory.poll_queued_orders(cfg)

    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None and row["status"] == "error" and row["result"] == "not_found"
    assert "character changed" in row["detail"]
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "not_found" and op["finished"] is not None


def test_expired_pending(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            order_id = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True}
            ).json()["id"]
        finally:
            mod.stop()
        for path in mod.pending_files(STEAM64):
            old = time.time() - 40 * 86400
            os.utime(path, (old, old))
        assert mod.reconnect(STEAM64) == [(order_id, "expired")]
        inventory.poll_queued_orders(cfg)

    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None and row["result"] == "expired"
    assert _ops(cfg)[0]["result"] == "expired"


def test_cancel_pending(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            order_id = api_post(
                client, REMOVE_URL, {"path": [{"slot": "Back"}], "type": "AKM", "confirm": True}
            ).json()["id"]
        finally:
            mod.stop()

        response = api_post(client, _cancel_url(order_id), {"confirm": True})
        assert response.status_code == 202, response.text
        body = response.json()
        assert body["ok"] is True and body["id"] == order_id
        assert body["pending"] is True and body["result"] == "queued"

        # El mod procesa la cancelación: borra la pendiente y deja cancelled.
        mod.poll_once()  # el cancel
        assert mod.pending_files(STEAM64) == []
        outbox = adminqueue.outbox_dir(profile_copy) / f"{order_id}.json"
        assert json.loads(outbox.read_text(encoding="utf-8"))["m_Result"] == "cancelled"

        inventory.poll_queued_orders(cfg)
        row = _wait_status(cfg, order_id)
        assert row is not None and row["status"] == "cancelled" and row["result"] == "cancelled"
        assert client.get(PENDING_URL).json()["count"] == 0

    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "cancelled" and op["finished"] is not None


def test_cancel_unknown_or_not_pending_is_404(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        assert api_post(client, _cancel_url("0" * 32), {"confirm": True}).status_code == 404
        assert api_post(client, _cancel_url("zzz"), {"confirm": True}).status_code == 400
        # Una orden ya cerrada (no está en cola) tampoco se puede cancelar.
        mod.start()
        try:
            order_id = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True}
            ).json()["order_id"]
        finally:
            mod.stop()
        assert api_post(client, _cancel_url(order_id), {"confirm": True}).status_code == 404
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_cancel_requires_confirm(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            order_id = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True}
            ).json()["id"]
            assert api_post(client, _cancel_url(order_id), {}).status_code == 400
        finally:
            mod.stop()


def test_cancel_with_v1_mod_is_409(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            order_id = api_post(
                client, REMOVE_URL, {"net": [21, 0], "type": "AKM", "confirm": True}
            ).json()["id"]
        finally:
            mod.stop()
    # El mod «se actualiza» a v1 justo antes del cancel: canal sin inventory_cancel.
    mod.version = 1
    mod.heartbeat()
    with logged_client(cfg) as client:
        assert api_post(client, _cancel_url(order_id), {"confirm": True}).status_code == 409


# -- migración de la tabla de auditoría ------------------------------------


def test_inventory_ops_migration_from_v2a(tmp_path: Path):
    db = tmp_path / "panel.db"
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(
            "CREATE TABLE inventory_ops ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL DEFAULT '',"
            " at REAL NOT NULL, finished REAL, actor TEXT NOT NULL DEFAULT '',"
            " steam64 TEXT NOT NULL DEFAULT '', action TEXT NOT NULL DEFAULT '',"
            " result TEXT NOT NULL DEFAULT 'pending', object_count INTEGER,"
            " detail TEXT NOT NULL DEFAULT '');"
            "INSERT INTO inventory_ops (order_id, at, result) VALUES ('abc', 1.0, 'ok');"
        )
        conn.commit()
    finally:
        conn.close()

    audit.init_db(db)  # migra
    conn = sqlite3.connect(str(db))
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(inventory_ops)")}
        assert {"item_type", "net", "item_path", "photo_before", "photo_after"} <= columns
        row = conn.execute("SELECT order_id, item_type FROM inventory_ops").fetchone()
        assert row == ("abc", "")
    finally:
        conn.close()


# -- clases desde types.xml (§8, decisión 3) --------------------------------


def test_classes_without_types_xml(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        body = client.get(f"{CLASSES_URL}?q=test").json()
    assert body["available"] is False
    assert body["classes"] == []


def test_classes_search_and_limit(tmp_path: Path, profile_copy: Path):
    typesxml.clear_cache()
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    cfg.dayz.types_xml = FIXTURES / "types.xml"
    with logged_client(cfg) as client:
        body = client.get(f"{CLASSES_URL}?q=bandage").json()
        assert body["available"] is True and body["skipped"] == 0 and body["files"] == 1
        assert body["classes"] == ["TestBandage", "TestBandageSmall"]
        assert body["total"] == 2

        todo = client.get(CLASSES_URL).json()
        assert len(todo["classes"]) == 7 and todo["total"] == 7
        assert todo["classes"] == sorted(todo["classes"], key=str.casefold)

        none = client.get(f"{CLASSES_URL}?q=BANDAGE").json()
        assert none["classes"] == ["TestBandage", "TestBandageSmall"]  # sin mayúsculas
        assert client.get(f"{CLASSES_URL}?q=inexistente").json()["classes"] == []


def test_classes_glob_skips_corrupt_file(tmp_path: Path, profile_copy: Path):
    typesxml.clear_cache()
    mission = tmp_path / "mission"
    mission.mkdir()
    (mission / "types.xml").write_text(
        (FIXTURES / "types.xml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (mission / "types_broken.xml").write_text("<types><type name=", encoding="utf-8")
    (mission / "types_doctype.xml").write_text(
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><types/>', encoding="utf-8"
    )

    cfg = make_config(tmp_path, profile_dir=profile_copy)
    cfg.dayz.types_xml = mission / "types*.xml"
    with logged_client(cfg) as client:
        body = client.get(f"{CLASSES_URL}?q=test").json()
    assert body["available"] is True
    assert body["files"] == 3 and body["skipped"] == 2
    assert "TestRifle" in body["classes"]


def test_classes_glob_caches_by_mtime(tmp_path: Path, profile_copy: Path):
    typesxml.clear_cache()
    mission = tmp_path / "mission"
    mission.mkdir()
    target = mission / "types.xml"
    target.write_text("<types><type name=\"Uno\"/></types>", encoding="utf-8")
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    cfg.dayz.types_xml = target

    assert typesxml.list_classes(cfg)["classes"] == ["Uno"]
    stamp = time.time() + 5
    target.write_text("<types><type name=\"Dos\"/></types>", encoding="utf-8")
    os.utime(target, (stamp, stamp))  # mtime nuevo: se relee
    assert typesxml.list_classes(cfg)["classes"] == ["Dos"]


def test_classes_ignores_missing_file(tmp_path: Path, profile_copy: Path):
    typesxml.clear_cache()
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    cfg.dayz.types_xml = tmp_path / "no-existe.xml"
    body = typesxml.list_classes(cfg)
    assert body["available"] is True and body["classes"] == [] and body["files"] == 0


def test_types_xml_from_panel_toml(tmp_path: Path):
    mission = tmp_path / "mission"
    mission.mkdir()
    (mission / "types.xml").write_text("<types><type name=\"DesdeToml\"/></types>", encoding="utf-8")
    toml = tmp_path / "panel.toml"
    toml.write_text(
        "[dayz]\n"
        f'profile_dir = "{tmp_path.as_posix()}/profile"\n'
        'types_xml = "mission/types.xml"\n',
        encoding="utf-8",
    )
    from sgpanel.config import load_config

    cfg = load_config(toml)
    assert cfg.dayz.types_xml is not None
    assert Path(cfg.dayz.types_xml) == (mission / "types.xml").resolve()
    typesxml.clear_cache()
    assert typesxml.list_classes(cfg)["classes"] == ["DesdeToml"]


# -- contrato del canal -----------------------------------------------------


def test_add_args_shape(tmp_path: Path, profile_copy: Path):
    """`m_Args` de add lleva type, parent_net/parent_path y quantity (§1.3)."""
    mod = FakeMod(profile_copy, players=_offline())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        mod.start()
        try:
            response = api_post(
                client, ADD_URL, {"type": "Rag", "parent_net": [21, 0], "quantity": 2, "confirm": True}
            )
        finally:
            mod.stop()
    assert response.status_code == 202, response.text
    # Lo que el mod recibió: la orden que quedó en la cola del jugador.
    pending = mod.pending_files(STEAM64)
    assert len(pending) == 1
    doc = json.loads(pending[0].read_text(encoding="utf-8"))
    assert doc["m_Version"] == 2 and doc["m_Action"] == "inventory_add"
    assert doc["m_GroupId"] == "" and doc["m_PlayerUid"] == STEAM64
    assert doc["m_Args"] == {
        "type": "Rag",
        "parent_net": [21, 0],
        "parent_path": None,
        "quantity": 2,
    }
    assert doc["m_Actor"].startswith("ip=")
    assert sample_inventory(STEAM64)["player"]["steam64"] == STEAM64
