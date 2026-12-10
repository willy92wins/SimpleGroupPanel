"""Órdenes panel -> mod: encolado por el canal vivo y consulta de estado.

El encolado lo comparten grupos e inventario (`enqueue_order`, con el mismo texto
y códigos que tenía `app.create_app`), y `GET /api/orders/{id}` resuelve el
resultado (`docs/ADMIN-QUEUE.md`, `sgpanel/orders.py`).
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import audit, orders
from ..deps import actor, get_config, order_error, require_session
from ..sources import adminqueue
from ..sources import groups as groups_source

router = APIRouter(dependencies=[Depends(require_session)])


def enqueue_order(
    action: str,
    group: groups_source.Group,
    player_uid: str,
    request: Request,
    session: Any,
) -> JSONResponse:
    """Encuela (canal vivo), registra `pending` y audita. 202 o error."""
    cfg = get_config(request)
    channel = adminqueue.channel_status(cfg.dayz.profile_dir)
    if not channel["alive"]:
        return order_error(f"Canal de admin inactivo: {channel['reason']}", 503)
    who = actor(request, session)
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
async def api_order(order_id: str, request: Request):
    cfg = get_config(request)
    if not adminqueue.valid_id(order_id):
        return order_error("id de orden inválido", 400)
    row = orders.resolve_order(cfg, order_id)
    if row is None:
        return order_error("orden desconocida", 404)
    return JSONResponse({"ok": True, **row})
