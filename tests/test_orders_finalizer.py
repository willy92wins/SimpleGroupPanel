"""Finalizador único de órdenes y etiqueta de operador (BRIEF: hallazgos 8 y 9).

- **9**: sea quien sea quien encuentre el `outbox` (`GET /api/orders/{id}`, el
  sondeo de `queued` o la conciliación tardía), el estado final, la foto
  (`inventory_photos`), el cierre de `inventory_ops` y la auditoría se confirman
  en una transacción **antes** de borrar el fichero (SPEC-V3 §6).
- **8 (parte de órdenes)**: `pending[].actor` y `GET /api/orders/{id}` devuelven
  una etiqueta de operador (Steam64 o «panel»), nunca su IP ni su id de sesión,
  salvo con `audit.view`.

El mod es `tests/fakemod.py`; el reloj se inyecta y no hay red. Los clientes usan
un `Principal` sintético, como `tests/test_matrix.py`.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any, Iterator

import pytest
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from sgpanel import audit, deps, inventory, orders
from sgpanel.app import create_app
from sgpanel.config import Config
from sgpanel.sources import adminqueue

from .conftest import STEAM64, make_config
from .fakemod import FakeMod, sample_inventory

REMOVE_ACTION = adminqueue.REMOVE_ACTION
SNAPSHOT_ACTION = adminqueue.SNAPSHOT_ACTION
PENDING_URL = f"/api/players/{STEAM64}/inventory/pending"

#: Operador sintético y datos que NO deben salir en las respuestas.
OPERATOR = "76561190000000002"
SECRET_IP = "10.9.9.9"
SECRET_SESSION = "sess-secreta-8f2a"
ACTOR_TEXT = f"ip={SECRET_IP} session={SECRET_SESSION} steam={OPERATOR}"


# -- utilidades ------------------------------------------------------------


def principal(*perms: str) -> deps.Principal:
    return deps.Principal(
        steam64=STEAM64,
        session_id="sess-operador",
        kind="steam",
        owner=False,
        perms=frozenset(perms),
        ip=SECRET_IP,
        name="Operador",
    )


class PrincipalMiddleware(BaseHTTPMiddleware):
    """Inyecta el `Principal` de test (sin depender del login de Steam)."""

    def __init__(self, app, who: deps.Principal) -> None:
        super().__init__(app)
        self.who = who

    async def dispatch(self, request, call_next):
        request.state.principal = self.who
        return await call_next(request)


@contextlib.contextmanager
def client_for(cfg: Config, who: deps.Principal) -> Iterator[TestClient]:
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    app.add_middleware(PrincipalMiddleware, who=who)
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def _online() -> dict[str, dict]:
    return {STEAM64: {"state": "online"}}


def _start_edit(cfg: Config, actor: str = ACTOR_TEXT, action: str = REMOVE_ACTION) -> str:
    order_id, _channel = inventory.start_edit(
        cfg,
        STEAM64,
        actor,
        action,
        {"type": "AKM", "net": [21, 0]},
        item_type="AKM",
        net=[21, 0],
    )
    return order_id


def _start_snapshot(cfg: Config, actor: str = ACTOR_TEXT) -> str:
    order_id, _channel = inventory.start_snapshot(cfg, STEAM64, actor)
    return order_id


def _outbox(profile: Path, order_id: str) -> Path:
    return adminqueue.outbox_dir(profile) / f"{order_id}.json"


def _queued(cfg: Config, actor: str = ACTOR_TEXT) -> str:
    """Orden de edición en cola del mod (`queued`, §1.5)."""
    order_id = _start_edit(cfg, actor)
    assert audit.update_order(
        cfg.db_path,
        order_id,
        status="queued",
        result="queued",
        detail="el jugador no está conectado",
        expected=("pending",),
    )
    return order_id


def _audit_entries(cfg: Config, action: str) -> list[dict[str, Any]]:
    return [entry for entry in audit.recent(cfg.db_path, 500) if entry["action"] == action]


# -- 9: el GET de una orden heredada guarda la foto y cierra `inventory_ops` --


def test_get_of_inherited_edit_persists_photo_op_and_audit(tmp_path: Path, profile_copy: Path):
    """El escenario de Sol: edición heredada de V2 con el resultado ya en `outbox`."""
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _start_edit(cfg)

    # El mod ya la aplicó y dejó su resultado; el panel aún no lo ha visto.
    assert mod.poll_once() == [(order_id, "ok")]
    outbox = _outbox(profile_copy, order_id)
    assert outbox.is_file()
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is None
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["finished"] is None

    with client_for(cfg, principal("inventory.edit")) as client:
        response = client.get(f"/api/orders/{order_id}")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok" and response.json()["result"] == "ok"

    # El fichero se consumió… y la foto y el cierre ya están guardados.
    assert not outbox.exists()
    latest = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert latest is not None and latest["data"]["attachments"] == []
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None
    assert op["result"] == "ok" and op["finished"] is not None
    assert op["object_count"] == 3
    assert op["photo_after"] is not None
    # La auditoría de la orden va en la misma transacción (una sola vez).
    entries = _audit_entries(cfg, REMOVE_ACTION)
    assert len(entries) == 1 and entries[0]["result"] == "ok"
    # El sondeo posterior no tiene nada que perder ni que repetir.
    assert inventory.poll_queued_orders(cfg) == []


def test_get_of_inherited_snapshot_persists_photo_and_op(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _start_snapshot(cfg)
    assert mod.poll_once() == [(order_id, "ok")]

    with client_for(cfg, principal("inventory.view")) as client:
        response = client.get(f"/api/orders/{order_id}")

    assert response.status_code == 200, response.text
    assert not _outbox(profile_copy, order_id).exists()
    latest = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert latest is not None
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "ok" and op["finished"] is not None
    # Una foto de `snapshot` no deja foto «de después» (eso es de las ediciones).
    assert op["photo_after"] is None
    assert len(_audit_entries(cfg, SNAPSHOT_ACTION)) == 1


def test_outbox_stays_when_the_transaction_fails(tmp_path: Path, profile_copy: Path, monkeypatch):
    """Interrupción entre persistir y consumir: si la transacción falla, el fichero sigue.

    Se rompe el escritor de auditoría (cuarta pieza de la misma transacción): ni
    estado, ni foto, ni cierre, ni fichero consumido. Sin el fallo, el mismo
    finalizador lo confirma todo y solo entonces borra el `outbox`.
    """
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _start_edit(cfg)
    assert mod.poll_once() == [(order_id, "ok")]
    outbox = _outbox(profile_copy, order_id)
    assert outbox.is_file()

    real_writer = audit.writer

    def failing_writer(conn, entry):  # noqa: ANN001 - firma del AuditWriter
        raise RuntimeError("la auditoría falló")

    monkeypatch.setattr(audit, "writer", failing_writer)
    with pytest.raises(RuntimeError):
        orders.resolve_order(cfg, order_id)

    assert outbox.is_file(), "sin transacción confirmada el outbox no se consume"
    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None and row["status"] == "pending"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["finished"] is None
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is None
    assert _audit_entries(cfg, REMOVE_ACTION) == []

    # El reintento (ya sin el fallo) confirma las cuatro piezas y consume.
    monkeypatch.setattr(audit, "writer", real_writer)
    row = orders.resolve_order(cfg, order_id)
    assert row is not None and row["status"] == "ok"
    assert not outbox.exists()
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "ok" and op["finished"] is not None
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is not None
    assert len(_audit_entries(cfg, REMOVE_ACTION)) == 1


# -- 7 (ronda 2): confirmación tardía y fila de `inventory_ops` --------------
#
# Sol R2: una orden `unknown` que pasa a `ok` guardaba la foto pero dejaba su
# fila de `inventory_ops` en `unknown`; y si el panel cayó entre las dos altas
# (`admin_orders` e `inventory_ops`), los `UPDATE` afectaban cero filas y aun así
# se borraba el `outbox`. Ahora los resultados provisionales se sustituyen, la
# fila ausente se recupera en la MISMA transacción, y el fichero solo se consume
# si estado, foto, `inventory_ops` y auditoría han escrito filas.

#: Plazo del panel (`3 * m_PollSeconds + 10`) más la cortesía tras coger la orden.
DEADLINE = adminqueue.result_wait_seconds(5) + orders.EXTRA_GRACE_SECONDS


def _created(cfg: Config, order_id: str) -> float:
    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None
    return float(row["created"])


def _write_outbox(
    profile: Path, order_id: str, code: str, detail: str, data: Any = None
) -> Path:
    """`outbox/<id>.json` a mano (resultado que el mod deja al aplicarla)."""
    path = _outbox(profile, order_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc: dict[str, Any] = {
        "m_Version": 2,
        "m_Id": order_id,
        "m_Result": code,
        "m_Detail": detail,
    }
    if data is not None:
        doc["m_Data"] = data
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _take_from_inbox(profile: Path, order_id: str) -> None:
    """El mod se lleva la orden del `inbox` (aún no hay resultado en el `outbox`)."""
    (adminqueue.inbox_dir(profile) / f"{order_id}.json").unlink()


def test_late_ok_after_unknown_replaces_the_provisional_inventory_op(
    tmp_path: Path, profile_copy: Path
):
    """`unknown` -> `ok`: la fila de `inventory_ops` se sustituye por el resultado real."""
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _start_edit(cfg)

    # El mod cogió la orden y no dejó resultado a tiempo: el panel se rinde.
    _take_from_inbox(profile_copy, order_id)
    row = orders.resolve_order(cfg, order_id, now=_created(cfg, order_id) + DEADLINE + 1)
    assert row is not None and row["status"] == "unknown"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "unknown" and op["finished"] is not None

    # Pero el mod sí la había aplicado: su resultado real llega tarde.
    applied = sample_inventory(STEAM64)
    applied["attachments"] = []  # el AKM ya no está (edición aplicada)
    _write_outbox(profile_copy, order_id, "ok", "objeto borrado con su contenido", applied)
    row = orders.resolve_order(cfg, order_id)

    assert row is not None and row["status"] == "ok" and row["result"] == "ok"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None
    assert op["result"] == "ok", "el resultado provisional `unknown` se sustituye"
    assert op["finished"] is not None and op["object_count"] == 3
    after = audit.unpack_photo(op["photo_after"])
    assert after["attachments"] == []
    latest = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert latest is not None and latest["data"]["attachments"] == []
    assert not _outbox(profile_copy, order_id).exists()
    # Dos transiciones auditadas (cierre provisional y resultado real), sin
    # duplicar la segunda al volver a resolver la orden.
    assert [entry["result"] for entry in _audit_entries(cfg, REMOVE_ACTION)] == ["ok", "unknown"]
    again = orders.resolve_order(cfg, order_id)
    assert again is not None and again["status"] == "ok"
    assert len(_audit_entries(cfg, REMOVE_ACTION)) == 2


def test_confirmed_result_recovers_a_missing_inventory_op_row(
    tmp_path: Path, profile_copy: Path
):
    """El panel cayó entre las dos altas: la fila se recupera al confirmar el resultado."""
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _start_edit(cfg)

    conn = audit.connect(cfg.db_path)
    try:
        conn.execute("DELETE FROM inventory_ops WHERE order_id = ?", (order_id,))
        conn.commit()
    finally:
        conn.close()
    assert audit.get_inventory_op(cfg.db_path, order_id) is None

    assert mod.poll_once() == [(order_id, "ok")]
    row = orders.resolve_order(cfg, order_id)

    assert row is not None and row["status"] == "ok"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None, "la fila ausente se recupera en la misma transacción"
    assert op["result"] == "ok" and op["finished"] is not None
    assert op["object_count"] == 3
    assert op["action"] == REMOVE_ACTION and op["steam64"] == STEAM64
    assert op["actor"] == ACTOR_TEXT
    after = audit.unpack_photo(op["photo_after"])
    assert after["attachments"] == []
    latest = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert latest is not None
    assert not _outbox(profile_copy, order_id).exists()
    entries = _audit_entries(cfg, REMOVE_ACTION)
    assert len(entries) == 1 and entries[0]["result"] == "ok"


def test_outbox_stays_when_a_piece_of_the_transaction_writes_nothing(
    tmp_path: Path, profile_copy: Path, monkeypatch
):
    """Sin filas afectadas en una pieza, la transacción no se confirma ni se consume."""
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _start_edit(cfg)
    assert mod.poll_once() == [(order_id, "ok")]
    outbox = _outbox(profile_copy, order_id)
    assert outbox.is_file()

    real_finish_op = audit._finish_op

    def nothing_written(*_args: Any, **_kwargs: Any) -> int:
        return 0  # como un `UPDATE` que no casa con ninguna fila

    monkeypatch.setattr(audit, "_finish_op", nothing_written)
    row = orders.resolve_order(cfg, order_id)

    assert row is not None and row["status"] == "pending", "no se confirmó el estado"
    assert outbox.is_file(), "sin todas las piezas confirmadas el outbox no se consume"
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["finished"] is None
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is None
    assert _audit_entries(cfg, REMOVE_ACTION) == []

    # El reintento, con la pieza arreglada, confirma y solo entonces consume.
    monkeypatch.setattr(audit, "_finish_op", real_finish_op)
    row = orders.resolve_order(cfg, order_id)
    assert row is not None and row["status"] == "ok"
    assert not outbox.exists()
    op = audit.get_inventory_op(cfg.db_path, order_id)
    assert op is not None and op["result"] == "ok" and op["finished"] is not None
    assert len(_audit_entries(cfg, REMOVE_ACTION)) == 1


# -- 8: etiqueta de operador en pendientes y en la orden ---------------------


def test_pending_actor_is_a_label_not_ip_or_session(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())  # canal vivo; no procesa nada
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _queued(cfg)

    with client_for(cfg, principal("inventory.view")) as client:
        response = client.get(PENDING_URL)

    assert response.status_code == 200, response.text
    item = response.json()["pending"][0]
    assert item["id"] == order_id
    assert item["actor"] == OPERATOR
    assert SECRET_IP not in response.text and SECRET_SESSION not in response.text


def test_order_actor_is_a_label_without_audit_view(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _queued(cfg)

    with client_for(cfg, principal("inventory.edit")) as client:
        response = client.get(f"/api/orders/{order_id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["actor"] == OPERATOR
    dumped = json.dumps(body)
    assert SECRET_IP not in dumped and SECRET_SESSION not in dumped


def test_order_actor_is_the_full_text_with_audit_view(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _queued(cfg)

    with client_for(cfg, principal("inventory.edit", "audit.view")) as client:
        response = client.get(f"/api/orders/{order_id}")

    assert response.status_code == 200, response.text
    assert response.json()["actor"] == ACTOR_TEXT


def test_operator_label_of_a_password_session_is_panel(tmp_path: Path, profile_copy: Path):
    """Modo password: el texto de auditoría no lleva Steam64 → «panel»."""
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = _queued(cfg, actor=f"ip={SECRET_IP} session={SECRET_SESSION}")

    with client_for(cfg, principal("inventory.edit")) as client:
        response = client.get(f"/api/orders/{order_id}")

    assert response.status_code == 200, response.text
    assert response.json()["actor"] == "panel"
    assert SECRET_IP not in response.text and SECRET_SESSION not in response.text
