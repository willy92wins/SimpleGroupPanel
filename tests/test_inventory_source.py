"""Fuente del inventario del agente: StorageLogger primero, SimpleGroup después.

Congela la prioridad del BRIEF v2.1 §1: qué carpeta se lee, cuál se usa para
pedir una foto nueva y qué pasa con una foto corrupta, enorme o de otro
jugador. Todo con el perfil en `tmp_path`; nada toca el disco del repo.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from sgpanel import inventory
from sgpanel.sources import adminqueue, inventorysource

from .conftest import STEAM64
from .fakemod import FakeMod, realistic_inventory

OTHER = "76561190000000002"
SL_ACTIONS = ("inventory_snapshot", "inventory_remove", "inventory_add", "inventory_cancel")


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
    data: dict[str, Any] | None = None,
    raw: bytes | None = None,
) -> Path:
    """Escribe una foto en `base/snapshots/<steam64>.json` como el mod."""
    directory = base / "snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{steam64}.json"
    payload = raw
    if payload is None:
        payload = json.dumps(data if data is not None else realistic_inventory(steam64)).encode("utf-8")
    path.write_bytes(payload)
    return path


def write_status(
    base: Path,
    *,
    actions: tuple[str, ...] = SL_ACTIONS,
    poll: int = 5,
    version: int = 2,
    age: float = 0.0,
) -> Path:
    """`status.json` del canal, con la antigüedad que se pida."""
    base.mkdir(parents=True, exist_ok=True)
    path = base / "status.json"
    doc: dict[str, Any] = {"m_Version": version, "m_PollSeconds": poll}
    if version >= 2:
        doc["m_Actions"] = list(actions)
    path.write_text(json.dumps(doc), encoding="utf-8")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def answer_like_the_mod(
    profile: Path,
    base: Path,
    make_doc: Any,
    *,
    timeout: float = 5.0,
) -> threading.Thread:
    """Hilo que, como el mod, contesta al primer `inbox/*.json` de `base`."""
    inbox = base / "inbox"
    outbox = base / "outbox"

    def run() -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            orders = sorted(inbox.glob("*.json")) if inbox.is_dir() else []
            if orders:
                order_id = orders[0].stem
                doc = make_doc(json.loads(orders[0].read_text(encoding="utf-8")))
                outbox.mkdir(parents=True, exist_ok=True)
                (outbox / f"{order_id}.json").write_text(json.dumps(doc), encoding="utf-8")
                return
            time.sleep(0.01)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def ok_outbox(data: dict[str, Any]) -> Any:
    def make(request: dict[str, Any]) -> dict[str, Any]:
        return {"m_Version": 2, "m_Id": request["m_Id"], "m_Result": "ok", "m_Data": data}

    return make


# -- foto guardada ----------------------------------------------------------


def test_photo_comes_from_storage_logger_when_only_that_folder_exists(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sl_admin(profile))

    photo, mod = inventorysource.read_photo(profile, STEAM64)

    assert mod == inventorysource.MOD_STORAGELOGGER == "storagelogger"
    assert photo is not None
    # La foto llega validada y sin la anotación interna del lector.
    assert "_count" not in photo
    assert inventory.validate_snapshot(photo) == 14  # manos, cargador, 6 ranuras, 6 objetos
    assert photo["player"]["steam64"] == STEAM64
    assert photo["taken_at"] == "2026-12-12T18:00:00Z"
    assert photo["hands"]["type"] == "AKM"
    assert {item["slot"] for item in photo["attachments"]} == {
        "Body",
        "Vest",
        "Back",
        "Legs",
        "Feet",
        "Headgear",
    }
    backpack = next(item for item in photo["attachments"] if item["slot"] == "Back")
    assert (backpack["cargo"]["w"], backpack["cargo"]["h"]) == (6, 7)
    assert len(backpack["cargo"]["items"]) == 5
    jacket = next(item for item in photo["attachments"] if item["slot"] == "Body")
    assert jacket["cargo"]["items"][0]["item"]["type"] == "BakedBeansCan"


def test_photo_comes_from_simplegroup_when_storage_logger_is_absent(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sg_admin(profile))

    photo, mod = inventorysource.read_photo(profile, STEAM64)

    assert mod == inventorysource.MOD_SIMPLEGROUP == "simplegroup"
    assert photo is not None and photo["player"]["steam64"] == STEAM64


def test_storage_logger_wins_when_both_folders_have_a_photo(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sg_admin(profile), data=realistic_inventory(STEAM64, name="SimpleGroup"))
    write_photo(profile, sl_admin(profile), data=realistic_inventory(STEAM64, name="StorageLogger"))

    photo, mod = inventorysource.read_photo(profile, STEAM64)

    assert mod == "storagelogger"
    assert photo is not None and photo["player"]["name"] == "StorageLogger"


def test_a_broken_storage_logger_photo_falls_back_to_simplegroup(tmp_path: Path) -> None:
    """Una foto ilegible en StorageLogger no oculta la de SimpleGroup (va fechada)."""
    profile = tmp_path / "profile"
    write_photo(profile, sg_admin(profile), data=realistic_inventory(STEAM64, name="SimpleGroup"))
    write_photo(profile, sl_admin(profile), raw=b'{"source": "disconnect", ')

    photo, mod = inventorysource.read_photo(profile, STEAM64)

    assert mod == "simplegroup"
    assert photo is not None and photo["player"]["name"] == "SimpleGroup"


def test_oversized_photo_is_refused(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    data = realistic_inventory(STEAM64)
    data["padding"] = "x" * (inventorysource.MAX_PHOTO_BYTES + 1)
    write_photo(profile, sl_admin(profile), data=data)

    assert inventorysource.read_photo(profile, STEAM64) == (None, None)


def test_a_photo_of_another_player_is_refused(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sl_admin(profile), data=realistic_inventory(OTHER))

    assert inventorysource.read_photo(profile, STEAM64) == (None, None)


def test_invalid_steam64_is_refused(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_photo(profile, sl_admin(profile))

    for broken in ("../76561190000000001", "76561190000000", "", "x" * 17):
        assert inventorysource.read_photo(profile, broken) == (None, None)


def test_no_folders_means_no_photo_and_no_channel(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()

    assert inventorysource.read_photo(profile, STEAM64) == (None, None)
    assert inventorysource.snapshot_channel(profile) is None
    reason = inventorysource.channel_reason(profile)
    assert "StorageLogger/admin" in reason and "SimpleGroup" in reason
    # Leer no crea nada.
    assert list(profile.iterdir()) == []


def test_no_profile_dir_configured(tmp_path: Path) -> None:
    assert inventorysource.read_photo(None, STEAM64) == (None, None)
    assert inventorysource.snapshot_channel(None) is None
    assert "no hay canal de inventario" in inventorysource.channel_reason(None)


# -- canal ------------------------------------------------------------------


def test_snapshot_channel_prefers_storage_logger(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile))
    write_status(sg_admin(profile), actions=adminqueue.V2_ACTIONS)
    adminqueue.inbox_dir(profile).mkdir(parents=True, exist_ok=True)

    channel = inventorysource.snapshot_channel(profile)

    assert channel is not None
    mod, base, status = channel
    assert mod == "storagelogger"
    assert base == sl_admin(profile)
    assert status["poll_seconds"] == 5


def test_storage_logger_without_the_action_falls_back_to_simplegroup(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile), actions=("inventory_remove", "inventory_add"))
    write_status(sg_admin(profile), actions=adminqueue.V2_ACTIONS)

    channel = inventorysource.snapshot_channel(profile)

    assert channel is not None
    assert channel[0] == "simplegroup"
    assert channel[1] == sg_admin(profile)


def test_storage_logger_without_the_action_and_no_simplegroup_has_no_channel(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile), actions=("inventory_remove",))

    assert inventorysource.snapshot_channel(profile) is None
    reason = inventorysource.channel_reason(profile)
    assert "storagelogger" in reason
    assert "no anuncia inventory_snapshot" in reason


def test_a_stale_heartbeat_is_not_a_channel(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile), age=3 * 5 + 6)

    assert inventorysource.snapshot_channel(profile) is None


# -- pedir una foto nueva ---------------------------------------------------


def test_request_snapshot_uses_storage_logger_and_returns_the_photo(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    photo = realistic_inventory(STEAM64)
    with FakeMod(
        profile,
        base=sl_admin(profile),
        players={STEAM64: {"state": "online", "inventory": photo}},
    ) as mod:
        mod.start()
        ok, detail, data = inventorysource.request_snapshot(profile, STEAM64)

    assert ok is True, detail
    assert detail == ""
    assert data["source_mod"] == "storagelogger"
    assert data["pending"] is False
    assert adminqueue.valid_id(data["order_id"])
    assert data["taken_at"] == "2026-12-12T18:00:00Z"
    assert data["photo"]["hands"]["type"] == "AKM"
    # Fue por el canal de StorageLogger y el `outbox` se consumió.
    assert mod.executed and mod.executed[0]["m_Action"] == adminqueue.SNAPSHOT_ACTION
    assert list((sl_admin(profile) / "outbox").glob("*.json")) == []
    # Nada se escribió en la carpeta de SimpleGroup.
    assert not sg_admin(profile).exists()


def test_request_snapshot_uses_simplegroup_when_storage_logger_is_off(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    with FakeMod(profile, players={STEAM64: {"state": "online"}}) as mod:
        mod.poll_once()  # latido + carpetas de SimpleGroup
        write_status(sl_admin(profile), actions=("inventory_remove",))
        mod.start()
        ok, detail, data = inventorysource.request_snapshot(profile, STEAM64)

    assert ok is True, detail
    assert data["source_mod"] == "simplegroup"
    assert mod.executed and mod.executed[0]["m_Action"] == adminqueue.SNAPSHOT_ACTION
    # El canal de StorageLogger no se tocó: no tiene ni `inbox/`.
    assert not (sl_admin(profile) / "inbox").exists()


def test_request_snapshot_without_channel_is_a_no_channel_error(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()

    ok, detail, data = inventorysource.request_snapshot(profile, STEAM64)

    assert ok is False
    assert detail.startswith(inventorysource.CHANNEL_DETAIL_PREFIX + ":")
    assert "no hay canal de inventario" in detail
    assert data == {}
    assert list(profile.iterdir()) == []


def test_request_snapshot_without_an_answer_returns_pending(tmp_path: Path) -> None:
    """Sin mod que conteste, se cumple el plazo y la orden queda encolada."""
    profile = tmp_path / "profile"
    write_status(sl_admin(profile))
    start = time.time()
    ticks = iter([start, start, start + 60.0, start + 60.0])

    ok, detail, data = inventorysource.request_snapshot(
        profile,
        STEAM64,
        clock=lambda: next(ticks, start + 120.0),
        sleep=lambda _seconds: None,
    )

    assert ok is True
    assert detail == "pending"
    assert data["pending"] is True and data["photo"] is None
    assert data["source_mod"] == "storagelogger"
    orders = list((sl_admin(profile) / "inbox").glob("*.json"))
    assert [path.stem for path in orders] == [data["order_id"]]


def test_request_snapshot_rejects_a_photo_of_another_player(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile))
    answer_thread = answer_like_the_mod(
        profile, sl_admin(profile), ok_outbox(realistic_inventory(OTHER))
    )
    result: dict[str, Any] = {}

    def worker() -> None:
        result["value"] = inventorysource.request_snapshot(profile, STEAM64)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(10)
    answer_thread.join(5)

    ok, detail, _data = result["value"]
    assert ok is False
    assert detail.startswith("bad_data:")
    assert OTHER in detail


def test_request_snapshot_reports_a_mod_error(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    write_status(sl_admin(profile))

    def not_online(request: dict[str, Any]) -> dict[str, Any]:
        return {"m_Version": 2, "m_Id": request["m_Id"], "m_Result": "not_online"}

    answer_like_the_mod(profile, sl_admin(profile), not_online)
    result: dict[str, Any] = {}

    def worker() -> None:
        result["value"] = inventorysource.request_snapshot(profile, STEAM64)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(10)

    ok, detail, _data = result["value"]
    assert ok is False
    assert detail.startswith("mod: not_online")
