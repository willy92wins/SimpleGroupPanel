"""V2q: conciliar un resultado tardío tras cancelar por plazo (BRIEF.md).

Carrera real: el mod ejecuta la orden, escribe el `outbox` y DESPUÉS borra el
`inbox` (`LFPG_AdminQueue.c`, paso 5). Si el panel borra el `inbox` justo en
medio, la orden sí se aplicó y su resultado quedaba sin leer.

El mod es `tests/fakemod.py`; el reloj se inyecta con `now=` en
`orders.resolve_order` (ni `time.sleep` ni red).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sgpanel import audit, inventory, orders
from sgpanel.config import Config
from sgpanel.sources import adminqueue

from .conftest import STEAM64, make_config
from .fakemod import FakeMod, sample_inventory

REMOVE_ACTION = adminqueue.REMOVE_ACTION
# 3 * m_PollSeconds + 10 con el sondeo por defecto del mod falso (5 s).
DEADLINE = adminqueue.result_wait_seconds(5)


def _online() -> dict[str, dict]:
    return {STEAM64: {"state": "online"}}


def _start_edit(cfg: Config) -> str:
    """Encola un `inventory_remove` por `net`, como hace la API (V2b)."""
    order_id, _channel = inventory.start_edit(
        cfg,
        STEAM64,
        "admin",
        REMOVE_ACTION,
        {"type": "AKM", "net": [21, 0]},
        item_type="AKM",
        net=[21, 0],
    )
    return order_id


def _start_snapshot(cfg: Config) -> str:
    order_id, _channel = inventory.start_snapshot(cfg, STEAM64, "admin")
    return order_id


def _created(cfg: Config, order_id: str) -> float:
    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None
    return float(row["created"])


def _cancel_by_deadline(cfg: Config, order_id: str) -> dict[str, Any]:
    """Vence el plazo (reloj inyectado) y devuelve la fila ya cerrada."""
    row = orders.resolve_order(cfg, order_id, now=_created(cfg, order_id) + DEADLINE + 1)
    assert row is not None
    return row


def _queued_doc(profile: Path, order_id: str) -> dict[str, Any]:
    """La orden tal como quedó en el `inbox` (lo que el mod ya había leído)."""
    path = adminqueue.inbox_dir(profile) / f"{order_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _apply_late(mod: FakeMod, profile: Path, order_id: str, doc: dict[str, Any]) -> None:
    """El mod aplica la orden que leyó antes del borrado y deja el `outbox`."""
    inbox = adminqueue.inbox_dir(profile) / f"{order_id}.json"
    inbox.write_text(json.dumps(doc), encoding="utf-8")
    assert mod.poll_once() == [(order_id, "ok")]


def _write_outbox(
    profile: Path,
    order_id: str,
    code: str,
    detail: str = "",
    data: dict[str, Any] | None = None,
) -> None:
    """`outbox/<id>.json` a mano (resultado que el mod falso no produce)."""
    outbox = adminqueue.outbox_dir(profile)
    outbox.mkdir(parents=True, exist_ok=True)
    doc: dict[str, Any] = {
        "m_Version": 2,
        "m_Id": order_id,
        "m_Result": code,
        "m_Detail": detail,
    }
    if data is not None:
        doc["m_Data"] = data
    (outbox / f"{order_id}.json").write_text(json.dumps(doc), encoding="utf-8")


def _audit(cfg: Config, action: str) -> list[dict[str, Any]]:
    return [entry for entry in audit.recent(cfg.db_path, 500) if entry["action"] == action]


# -- resultado que aparece tras el cierre por plazo -------------------------


def test_late_ok_result_is_reconciled(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_edit(cfg)
    queued_doc = _queued_doc(profile_copy, order_id)

    # El panel vence el plazo y retira la orden del inbox.
    row = _cancel_by_deadline(cfg, order_id)
    assert row["status"] == "cancelled" and row["result"] == "cancelled"
    assert row["detail"].startswith(orders.DEADLINE_CANCEL_PREFIX)
    assert not (adminqueue.inbox_dir(profile_copy) / f"{order_id}.json").exists()

    # Lo que la API devolvió en ese momento (cierra la fila de auditoría).
    status_code, body = inventory.complete_edit(cfg, order_id, row, None)
    assert status_code == 200 and body["result"] == "cancelled"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "cancelled" and op["finished"] is not None

    # Pero el mod sí la había leído: la aplica y escribe el outbox.
    _apply_late(mod, profile_copy, order_id, queued_doc)
    assert (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").is_file()

    # El sondeo del lifespan la concilia.
    closed = inventory.poll_queued_orders(cfg)
    assert [closed_row["id"] for closed_row in closed] == [order_id]

    row = audit.get_order(cfg.db_path, order_id)
    assert row["status"] == "ok" and row["result"] == "ok"
    assert row["detail"] == "objeto borrado con su contenido"
    assert not (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").exists()

    entries = _audit(cfg, orders.RECONCILED_ACTION)
    assert len(entries) == 1
    assert order_id in entries[0]["detail"]
    assert "cancelled (por plazo) -> ok" in entries[0]["detail"]
    assert entries[0]["result"] == "ok"

    # La foto «de después» de la V2b se guarda como en un resultado normal.
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "ok"
    assert op["finished"] is not None and op["object_count"] == 3
    after = audit.unpack_photo(op["photo_after"])
    assert after["attachments"] == []
    latest = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert latest is not None and latest["data"]["attachments"] == []


def test_late_failed_result_is_reconciled_as_error(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())  # latido vivo; no procesa el inbox
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_edit(cfg)
    row = _cancel_by_deadline(cfg, order_id)
    assert row["status"] == "cancelled"

    _write_outbox(profile_copy, order_id, "failed", "el mod reventó al aplicarla")

    closed = inventory.poll_queued_orders(cfg)
    assert [closed_row["id"] for closed_row in closed] == [order_id]

    row = audit.get_order(cfg.db_path, order_id)
    assert row["status"] == "error" and row["result"] == "failed"
    assert row["detail"] == "el mod reventó al aplicarla"
    entries = _audit(cfg, orders.RECONCILED_ACTION)
    assert len(entries) == 1 and entries[0]["result"] == "failed"
    assert "-> failed" in entries[0]["detail"]

    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "failed" and op["finished"] is not None
    assert op["photo_after"] is None


def test_late_snapshot_result_is_reconciled(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_snapshot(cfg)
    queued_doc = _queued_doc(profile_copy, order_id)

    row = _cancel_by_deadline(cfg, order_id)
    assert row["status"] == "cancelled"
    inventory.complete(cfg, order_id, row, None)  # lo que devolvió la API

    _apply_late(mod, profile_copy, order_id, queued_doc)
    closed = inventory.poll_queued_orders(cfg)
    assert [closed_row["id"] for closed_row in closed] == [order_id]

    row = audit.get_order(cfg.db_path, order_id)
    assert row["status"] == "ok" and row["result"] == "ok"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "ok" and op["finished"] is not None
    # Una foto normal no deja foto «de después» (eso es de las ediciones, V2b):
    # se guarda como última foto del jugador, igual que un snapshot al uso.
    assert op["photo_after"] is None
    latest = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert latest is not None and latest["data"]["hands"]["type"] == "Mag_STANAG_30Rnd"
    assert len(_audit(cfg, orders.RECONCILED_ACTION)) == 1


def test_without_late_result_the_order_stays_cancelled(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_edit(cfg)
    row = _cancel_by_deadline(cfg, order_id)
    assert row["status"] == "cancelled"

    assert inventory.poll_queued_orders(cfg) == []
    assert inventory.poll_queued_orders(cfg) == []

    row = audit.get_order(cfg.db_path, order_id)
    assert row["status"] == "cancelled" and row["result"] == "cancelled"
    assert row["detail"].startswith(orders.DEADLINE_CANCEL_PREFIX)
    assert _audit(cfg, orders.RECONCILED_ACTION) == []
    assert not (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").exists()


def test_reconciliation_happens_only_once(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_edit(cfg)
    queued_doc = _queued_doc(profile_copy, order_id)
    _cancel_by_deadline(cfg, order_id)
    _apply_late(mod, profile_copy, order_id, queued_doc)

    assert len(inventory.poll_queued_orders(cfg)) == 1
    assert len(_audit(cfg, orders.RECONCILED_ACTION)) == 1

    # Ni una segunda pasada sin outbox…
    assert inventory.poll_queued_orders(cfg) == []
    # …ni un outbox nuevo para la misma orden ya conciliada.
    _write_outbox(profile_copy, order_id, "failed", "resultado duplicado")
    assert inventory.poll_queued_orders(cfg) == []

    row = audit.get_order(cfg.db_path, order_id)
    assert row["status"] == "ok" and row["result"] == "ok"
    assert len(_audit(cfg, orders.RECONCILED_ACTION)) == 1
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "ok"


# -- resultado que ya está cuando el panel cancela --------------------------


def test_outbox_landing_at_the_cancel_wins_in_the_same_call(
    tmp_path: Path, profile_copy: Path, monkeypatch
):
    """El mod escribe el outbox justo antes de que el panel borre el inbox."""
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_edit(cfg)

    real_cancel = adminqueue.cancel

    def racing_cancel(profile: Any, oid: str, *, base: Any = None) -> bool:
        inbox = adminqueue.inbox_dir(profile, base) / f"{oid}.json"
        if inbox.exists():
            code, detail, data = mod._execute(inbox, oid)  # el mod ya la leyó
            mod._write_outbox(oid, code, detail, data)
        return real_cancel(profile, oid, base=base)

    monkeypatch.setattr(adminqueue, "cancel", racing_cancel)

    captured: dict[str, Any] = {}
    row = orders.resolve_order(
        cfg, order_id, now=_created(cfg, order_id) + DEADLINE + 1, capture=captured
    )

    assert row["status"] == "ok" and row["result"] == "ok"
    assert captured["doc"]["m_Result"] == "ok"
    assert row["detail"] == "objeto borrado con su contenido"
    assert not (adminqueue.inbox_dir(profile_copy) / f"{order_id}.json").exists()
    assert not (adminqueue.outbox_dir(profile_copy) / f"{order_id}.json").exists()
    # Se cerró con el resultado del mod: no hay nada que conciliar después.
    assert _audit(cfg, orders.RECONCILED_ACTION) == []


def test_mod_cancel_is_not_reconciled(tmp_path: Path, profile_copy: Path):
    """Un `cancelled` que puso el mod no es un cierre por plazo."""
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_edit(cfg)
    _write_outbox(profile_copy, order_id, "cancelled", "cancelada desde el panel")

    row = orders.resolve_order(cfg, order_id, now=_created(cfg, order_id) + 1)
    assert row["status"] == "cancelled" and row["result"] == "cancelled"
    assert row["detail"] == "cancelada desde el panel"
    assert not row["detail"].startswith(orders.DEADLINE_CANCEL_PREFIX)

    _write_outbox(profile_copy, order_id, "ok", "tarde", data=sample_inventory(STEAM64))
    assert inventory.poll_queued_orders(cfg) == []

    row = audit.get_order(cfg.db_path, order_id)
    assert row["status"] == "cancelled" and row["detail"] == "cancelada desde el panel"
    assert _audit(cfg, orders.RECONCILED_ACTION) == []


def test_reconcile_late_ignores_foreign_outbox(tmp_path: Path, profile_copy: Path):
    """Un outbox sin orden propia (o corrupto) no rompe el sondeo."""
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    order_id = _start_edit(cfg)
    _cancel_by_deadline(cfg, order_id)

    outbox = adminqueue.outbox_dir(profile_copy)
    (outbox / f"{order_id}.json").write_text("no soy json", encoding="utf-8")
    (outbox / ("f" * 32 + ".json")).write_text(
        json.dumps({"m_Id": "f" * 32, "m_Result": "ok"}), encoding="utf-8"
    )

    assert orders.reconcile_late(cfg) == []
    row = audit.get_order(cfg.db_path, order_id)
    assert row["status"] == "cancelled"
