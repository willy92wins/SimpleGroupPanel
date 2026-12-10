"""Órdenes panel -> mod: encolado por el canal vivo y consulta de estado.

El encolado lo comparten grupos e inventario (`enqueue_order`, con el mismo texto
y códigos que tenía `app.create_app`), y `GET /api/orders/{id}` resuelve el
resultado (`docs/ADMIN-QUEUE.md`, `sgpanel/orders.py`).

V3 §6/§7: `GET /api/orders/{id}` lee primero la **acción** de la orden y exige su
permiso (mapa cerrado acción → permiso) antes de resolverla/consumirla. El
`actor_text` compartido mantiene el texto de auditoría de la V2 (`ip=... session=...`)
y añade el Steam64 cuando lo hay (modo steam).
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import audit, orders
from ..deps import Principal, current_principal, get_config, order_error
from ..sources import adminqueue
from ..sources import groups as groups_source

router = APIRouter()

#: Mapa cerrado acción de orden → permiso (SPEC-V3 §7). Fuera del mapa, la orden
#: solo se puede leer con `audit.view` (las órdenes son material de auditoría).
ACTION_PERMS: dict[str, str] = {
    "remove_member": "groups.manage",
    "dissolve_group": "groups.manage",
    adminqueue.SNAPSHOT_ACTION: "inventory.view",
    adminqueue.REMOVE_ACTION: "inventory.edit",
    adminqueue.ADD_ACTION: "inventory.edit",
    adminqueue.CANCEL_ACTION: "inventory.edit",
}
UNKNOWN_ACTION_PERM = "audit.view"


def actor_text(principal: Principal) -> str:
    """Texto de auditoría V2 (`ip=... session=...`), con el Steam64 si lo hay."""
    text = f"ip={principal.ip} session={principal.session_id}"
    return text + f" steam={principal.steam64}" if principal.steam64 else text


def perm_for_action(action: str) -> str:
    return ACTION_PERMS.get(action, UNKNOWN_ACTION_PERM)


def order_body(row: dict[str, Any], principal: Principal) -> dict[str, Any]:
    """Fila de la orden para la API.

    `actor` sale como etiqueta de operador (nombre/Steam64, «panel» en modo
    password); el texto completo `ip=... session=...` solo con `audit.view`
    (`BRIEF` 8).
    """
    body = dict(row)
    actor = str(row.get("actor") or "")
    body["actor"] = actor if principal.has("audit.view") else orders.operator_label(actor)
    return body


def enqueue_order(
    action: str,
    group: groups_source.Group,
    player_uid: str,
    request: Request,
    principal: Principal,
) -> JSONResponse:
    """Encuela (canal vivo), registra `pending` y audita. 202 o error."""
    cfg = get_config(request)
    channel = adminqueue.channel_status(cfg.dayz.profile_dir)
    if not channel["alive"]:
        return order_error(f"Canal de admin inactivo: {channel['reason']}", 503)
    who = actor_text(principal)
    try:
        order_id = adminqueue.enqueue(cfg.dayz.profile_dir, action, group.id, player_uid, who)
    except adminqueue.AdminQueueError as exc:
        return order_error(f"no se puede encolar la orden: {exc}", 400)
    except OSError as exc:
        return order_error(f"no se puede encolar la orden: {exc}", 503)
    created = time.time()
    audit.create_order(cfg.db_path, order_id, action, group.id, player_uid, who, created)
    orders.remember_poll_seconds(cfg, channel["poll_seconds"])
    target = group.id if not player_uid else f"{group.id}/{player_uid}"
    audit.log(
        cfg.db_path,
        action,
        who,
        target=target,
        result="pending",
        detail=f"orden={order_id} encolada para el mod (grupo={group.name!r})",
    )
    return JSONResponse({"ok": True, "order_id": order_id}, status_code=202)


@router.get("/api/orders/{order_id}")
async def api_order(
    order_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
):
    """Resuelve la orden **después** de comprobar el permiso de su acción."""
    cfg = get_config(request)
    if not adminqueue.valid_id(order_id):
        return order_error("id de orden inválido", 400)
    # Metadatos primero: la acción decide el permiso (§7) y la orden no se toca.
    pending = audit.get_order(cfg.db_path, order_id)
    if pending is None:
        return order_error("orden desconocida", 404)
    perm = perm_for_action(str(pending.get("action") or ""))
    if not principal.has(perm):
        raise HTTPException(403, f"permiso requerido: {perm}")
    row = orders.resolve_order(cfg, order_id)
    if row is None:
        return order_error("orden desconocida", 404)
    return JSONResponse({"ok": True, **order_body(row, principal)})
