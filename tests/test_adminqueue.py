"""Canal de órdenes panel -> mod (V1.5): contrato, plazos y endpoints.

El mod es falso y vive en este fichero: procesa `inbox/` según
`docs/ADMIN-QUEUE.md` §Ejecución en el mod y deja `outbox/` + `status.json`.
Los plazos se prueban inyectando el reloj, sin dormir.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, identity, orders
from sgpanel.app import create_app
from sgpanel.config import Config
from sgpanel.sources import adminqueue

from .conftest import STEAM64, api_post, logged_client, make_config
from .fakemod import GROUP_ID, GROUP_NAME, FakeMod
from .groups_helpers import TEMP

PLAYER_UID = STEAM64  # m_PlayerUID del mod = identity.GetPlainId() = Steam64


def _enqueue(cfg: Config, profile: Path, action: str = "dissolve_group", uid: str = "") -> str:
    """Encola sin HTTP y registra la orden como hace el endpoint."""
    order_id = adminqueue.enqueue(profile, action, GROUP_ID, uid, "test")
    audit.create_order(cfg.db_path, order_id, action, GROUP_ID, uid, "test", time.time())
    return order_id


def _audit_entries(cfg: Config, action: str) -> list[dict]:
    return [entry for entry in audit.recent(cfg.db_path, 100) if entry["action"] == action]


# -- enqueue ---------------------------------------------------------------


def test_enqueue_writes_exact_contract_json(tmp_path: Path, profile_copy: Path):
    order_id = adminqueue.enqueue(profile_copy, "remove_member", GROUP_ID, PLAYER_UID, "x" * 90)
    path = adminqueue.inbox_dir(profile_copy) / f"{order_id}.json"
    assert path.is_file()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert list(doc) == ["m_Version", "m_Id", "m_Action", "m_GroupId", "m_PlayerUid", "m_Actor"]
    assert doc["m_Version"] == 1
    assert doc["m_Id"] == order_id
    assert doc["m_Action"] == "remove_member"
    assert doc["m_GroupId"] == GROUP_ID
    assert doc["m_PlayerUid"] == PLAYER_UID
    assert doc["m_Actor"] == "x" * 64  # truncado
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.tmp"))
    assert len(order_id) == 32 and int(order_id, 16) >= 0  # uuid4().hex

    dissolve_id = adminqueue.enqueue(profile_copy, "dissolve_group", GROUP_ID, "", "panel")
    dissolve = json.loads((adminqueue.inbox_dir(profile_copy) / f"{dissolve_id}.json").read_text(encoding="utf-8"))
    assert dissolve["m_PlayerUid"] == "" and dissolve["m_Action"] == "dissolve_group"


@pytest.mark.parametrize(
    "action,group_id,uid",
    [
        ("kick", GROUP_ID, PLAYER_UID),
        ("", GROUP_ID, PLAYER_UID),
        ("remove_member", "", PLAYER_UID),
        ("remove_member", "../escape", PLAYER_UID),
        ("remove_member", "a/b", PLAYER_UID),
        ("remove_member", "x" * 65, PLAYER_UID),
        ("remove_member", GROUP_ID, ".."),
        ("remove_member", GROUP_ID, identity.steam64_to_uid(STEAM64)),
        ("remove_member", GROUP_ID, "7656119000000000"),
        ("remove_member", GROUP_ID, "765611900000000011"),
        ("dissolve_group", GROUP_ID, PLAYER_UID),
    ],
)
def test_enqueue_rejects_invalid_input_without_creating_files(
    profile_copy: Path, action: str, group_id: str, uid: str
):
    with pytest.raises(ValueError):
        adminqueue.enqueue(profile_copy, action, group_id, uid, "actor")
    assert not adminqueue.admin_dir(profile_copy).exists()


# -- channel_status --------------------------------------------------------


def test_channel_status_without_admin_folder(tmp_path: Path):
    status = adminqueue.channel_status(tmp_path / "falta", now=1000.0)
    assert status["alive"] is False
    assert status["poll_seconds"] is None and status["age_seconds"] is None
    assert status["reason"]


def test_channel_status_without_status_file(profile_copy: Path):
    status = adminqueue.channel_status(profile_copy)
    assert status["alive"] is False
    assert "m_AdminQueueEnabled" in status["reason"]
    assert status["poll_seconds"] is None and status["age_seconds"] is None


def test_channel_status_corrupt_json(profile_copy: Path):
    path = adminqueue.status_path(profile_copy)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{no es json", encoding="utf-8")
    status = adminqueue.channel_status(profile_copy, now=path.stat().st_mtime + 1)
    assert status["alive"] is False and "ilegible" in status["reason"]


def test_channel_status_rejects_unknown_version(profile_copy: Path):
    path = adminqueue.status_path(profile_copy)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"m_Version": 2, "m_PollSeconds": 5}), encoding="utf-8")
    status = adminqueue.channel_status(profile_copy, now=path.stat().st_mtime + 1)
    assert status["alive"] is False and "m_Version" in status["reason"]


def test_channel_status_alive_with_recent_mtime(profile_copy: Path):
    mod = FakeMod(profile_copy)
    stamp = time.time()
    os.utime(mod.heartbeat(), (stamp - 2.0, stamp - 2.0))
    status = adminqueue.channel_status(profile_copy, now=stamp)
    assert status["alive"] is True
    assert status["poll_seconds"] == 5
    assert status["age_seconds"] == pytest.approx(2.0, abs=0.5)
    assert "activo" in status["reason"]


def test_channel_status_stale_mtime_is_not_alive(profile_copy: Path):
    mod = FakeMod(profile_copy)
    stamp = time.time()
    os.utime(mod.heartbeat(), (stamp - 21.0, stamp - 21.0))  # límite = 3*5+5 = 20 s
    status = adminqueue.channel_status(profile_copy, now=stamp)
    assert status["alive"] is False
    assert "latido" in status["reason"] and status["age_seconds"] >= 20


# -- endpoints -------------------------------------------------------------


def test_order_endpoints_require_session(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    app = create_app(cfg)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post(f"/api/groups/{GROUP_ID}/dissolve", json={"confirm_name": GROUP_NAME}).status_code == 401
        assert client.post(f"/api/groups/{GROUP_ID}/members/{STEAM64}/remove").status_code == 401
        assert client.get("/api/orders/" + "a" * 32).status_code == 401


def test_order_endpoints_require_csrf(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = client.post(f"/api/groups/{GROUP_ID}/dissolve", json={"confirm_name": GROUP_NAME})
        assert response.status_code == 403
        response = client.post(f"/api/groups/{GROUP_ID}/members/{STEAM64}/remove")
        assert response.status_code == 403
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_dead_channel_refuses_with_503_and_writes_nothing(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/groups/{GROUP_ID}/dissolve", {"confirm_name": GROUP_NAME})
        assert response.status_code == 503
        assert "Canal de admin" in response.json()["error"]
        response = api_post(client, f"/api/groups/{GROUP_ID}/members/{STEAM64}/remove", {})
        assert response.status_code == 503
    assert not adminqueue.admin_dir(profile_copy).exists()


def test_unknown_group_is_404(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, "/api/groups/grp_inexistente/dissolve", {"confirm_name": "X"})
        assert response.status_code == 404
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_wrong_confirm_name_is_400(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        for wrong in ("nexo", "", "Nexo "):
            response = api_post(client, f"/api/groups/{GROUP_ID}/dissolve", {"confirm_name": wrong})
            assert response.status_code == 400
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_a_group_named_with_the_dialog_open_is_not_dissolved(tmp_path: Path, profile_copy: Path):
    """El líder le pone nombre mientras el administrador confirma con el de antes."""
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/groups/{GROUP_ID}/dissolve", {"confirm_name": TEMP})
    assert response.status_code == 400
    assert response.json()["error"] == (
        "El grupo ha cambiado de nombre y no se ha disuelto. Cierra este diálogo y vuelve a abrirlo."
    )
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_remove_member_outside_group_is_404(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/groups/{GROUP_ID}/members/76561190000000002/remove", {})
        assert response.status_code == 404
        response = api_post(client, f"/api/groups/{GROUP_ID}/members/no-numerico/remove", {})
        assert response.status_code == 400
    assert not list(adminqueue.inbox_dir(profile_copy).glob("*.json"))


def test_order_id_format_and_unknown(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        assert client.get("/api/orders/zzz").status_code == 400
        assert client.get("/api/orders/" + "A" * 32).status_code == 400  # solo hex minúscula
        assert client.get("/api/orders/" + "0" * 31).status_code == 400
        assert client.get("/api/orders/" + "0" * 32).status_code == 404


def test_state_exposes_admin_channel(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        state = client.get("/api/state").json()
    assert state["admin_channel"]["alive"] is True
    assert state["admin_channel"]["poll_seconds"] == 5


def test_dissolve_happy_path_with_fake_mod(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/groups/{GROUP_ID}/dissolve", {"confirm_name": GROUP_NAME})
        assert response.status_code == 202, response.text
        order_id = response.json()["order_id"]
        assert (adminqueue.inbox_dir(profile_copy) / f"{order_id}.json").is_file()
        pending = client.get(f"/api/orders/{order_id}").json()
        assert pending["status"] == "pending" and pending["action"] == "dissolve_group"

        assert mod.poll_once() == [(order_id, "ok")]
        done = client.get(f"/api/orders/{order_id}").json()
        assert done["status"] == "ok" and done["result"] == "ok"
        assert not (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").exists()
        # idempotente: repetir la consulta no duplica auditoría ni toca el canal
        assert client.get(f"/api/orders/{order_id}").json()["status"] == "ok"
    assert mod.executed and mod.executed[0]["m_Action"] == "dissolve_group"
    entries = [entry for entry in _audit_entries(cfg, "dissolve_group") if entry["result"] == "ok"]
    assert len(entries) == 1
    assert "m_Result=ok" in entries[0]["detail"] and GROUP_ID in entries[0]["target"]


def test_remove_happy_path_with_fake_mod(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/groups/{GROUP_ID}/members/{STEAM64}/remove", {})
        assert response.status_code == 202, response.text
        order_id = response.json()["order_id"]
        queued = json.loads((adminqueue.inbox_dir(profile_copy) / f"{order_id}.json").read_text(encoding="utf-8"))
        assert queued["m_Action"] == "remove_member"
        assert queued["m_PlayerUid"] == PLAYER_UID  # el Steam64 tal cual, como en groups.json

        assert mod.poll_once() == [(order_id, "ok")]
        done = client.get(f"/api/orders/{order_id}").json()
        assert done["status"] == "ok"
        assert not (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").exists()
    assert mod.groups[GROUP_ID]["members"] == []
    entries = [entry for entry in _audit_entries(cfg, "remove_member") if entry["result"] == "ok"]
    assert len(entries) == 1 and PLAYER_UID in entries[0]["target"]


# -- plazos ----------------------------------------------------------------


def test_without_mod_order_is_cancelled_after_deadline(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)  # latido vivo, pero nadie procesa el inbox
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _enqueue(cfg, profile_copy)
    created = audit.get_order(cfg.db_path, order_id)["created"]

    assert orders.resolve_order(cfg, order_id, now=created + 5)["status"] == "pending"
    row = orders.resolve_order(cfg, order_id, now=created + 26)  # plazo = 3*5+10 = 25 s
    assert row["status"] == "cancelled" and row["result"] == "cancelled"
    assert not (adminqueue.inbox_dir(profile_copy) / f"{order_id}.json").exists()
    entries = [entry for entry in _audit_entries(cfg, "dissolve_group") if entry["result"] == "cancelled"]
    assert entries and order_id in entries[0]["detail"]


def test_dead_channel_keeps_the_poll_remembered_at_enqueue(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, poll=60)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/groups/{GROUP_ID}/dissolve", {"confirm_name": GROUP_NAME})
        assert response.status_code == 202
        order_id = response.json()["order_id"]
    created = audit.get_order(cfg.db_path, order_id)["created"]
    adminqueue.status_path(profile_copy).unlink()  # el mod se cae: sin latido

    assert orders.resolve_order(cfg, order_id, now=created + 30)["status"] == "pending"
    assert orders.resolve_order(cfg, order_id, now=created + 189)["status"] == "pending"
    row = orders.resolve_order(cfg, order_id, now=created + 191)  # plazo = 3*60+10
    assert row["status"] == "cancelled"


def test_order_taken_but_unanswered_becomes_unknown(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _enqueue(cfg, profile_copy)
    created = audit.get_order(cfg.db_path, order_id)["created"]
    (adminqueue.inbox_dir(profile_copy) / f"{order_id}.json").unlink()  # el mod la cogió

    assert orders.resolve_order(cfg, order_id, now=created + 26)["status"] == "pending"
    assert orders.resolve_order(cfg, order_id, now=created + 54)["status"] == "pending"
    row = orders.resolve_order(cfg, order_id, now=created + 56)  # 25 + 30 s de cortesía
    assert row["status"] == "unknown"
    assert "comprueba la lista de grupos" in row["detail"]


def test_result_not_member_is_error_with_detail(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, groups={GROUP_ID: {"name": GROUP_NAME, "members": []}})
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _enqueue(cfg, profile_copy, action="remove_member", uid=PLAYER_UID)
    assert mod.poll_once() == [(order_id, "not_member")]

    row = orders.resolve_order(cfg, order_id, now=time.time() + 1)
    assert row["status"] == "error" and row["result"] == "not_member"
    assert "no es miembro" in row["detail"]
    assert not (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").exists()
    entries = [entry for entry in _audit_entries(cfg, "remove_member") if entry["result"] == "not_member"]
    assert entries and "m_Result=not_member" in entries[0]["detail"]


def test_unparseable_outbox_is_ignored_until_deadline(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _enqueue(cfg, profile_copy)
    (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").write_text("no soy json", encoding="utf-8")
    assert orders.resolve_order(cfg, order_id)["status"] == "pending"


def test_prune_outbox_removes_only_older_than_seven_days(profile_copy: Path):
    outbox = adminqueue.outbox_dir(profile_copy)
    outbox.mkdir(parents=True, exist_ok=True)
    old = outbox / ("a" * 32 + ".json")
    fresh = outbox / ("b" * 32 + ".json")
    old.write_text("{}", encoding="utf-8")
    fresh.write_text("{}", encoding="utf-8")
    stamp = time.time()
    os.utime(old, (stamp - 8 * 86400, stamp - 8 * 86400))
    os.utime(fresh, (stamp - 6 * 86400, stamp - 6 * 86400))

    assert adminqueue.prune_outbox(profile_copy, now=stamp) == 1
    assert not old.exists() and fresh.exists()


def test_resolve_unknown_order_returns_none(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    assert orders.resolve_order(cfg, "0" * 32) is None
