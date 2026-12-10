"""Inventario: foto en vivo y edición (V2a/V2b, docs/SPEC-V2.md §1 y §2).

Política por ruta (SPEC-V3 §7): `snapshot` y `pending` → `inventory.view`;
`remove`, `add`, `cancel` y `classes` → `inventory.edit`. La foto solo viaja en la
respuesta si el principal tiene `inventory.view` (recibo mínimo sin ella).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import audit, identity, inventory, orders, typesxml
from ..deps import Principal, form_or_json, get_config, order_error, require_csrf, require_perm
from ..sources import adminqueue
from .orders import actor_text

router = APIRouter()


def _inventory_steam(steam64: str) -> str | None:
    try:
        return str(identity.normalize_steam64(steam64))
    except identity.IdentityError:
        return None


def _receipt(body: dict[str, Any], principal: Principal) -> dict[str, Any]:
    """Recibo de una edición: la foto (`data`) solo con `inventory.view` (§7)."""
    if principal.has("inventory.view"):
        return body
    receipt = {
        key: body[key] for key in ("ok", "status", "result", "detail", "order_id") if key in body
    }
    for key in ("id", "pending", "cancel_order_id"):
        if key in body:
            receipt[key] = body[key]
    return receipt


def _edit_response(result: tuple[int, dict[str, Any]], principal: Principal) -> JSONResponse:
    status_code, body = result
    if not body.get("ok"):
        body.setdefault("error", body.get("detail") or "sin resultado del mod")
        return JSONResponse(body, status_code=status_code)
    return JSONResponse(_receipt(body, principal), status_code=status_code)


@router.post("/api/players/{steam64}/inventory/snapshot")
async def api_inventory_snapshot(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.view")),
):
    cfg = get_config(request)
    require_csrf(request)
    await form_or_json(request)
    steam = _inventory_steam(steam64)
    if steam is None:
        return order_error("Steam64 inválido", 400)
    who = actor_text(principal)
    try:
        order_id, _channel = inventory.start_snapshot(cfg, steam, who)
    except inventory.InventoryError as exc:
        return order_error(exc.detail, exc.status_code)
    row, doc = await inventory.await_result(cfg, order_id)
    status_code, body = inventory.complete(cfg, order_id, row, doc)
    if not body.get("ok"):
        body.setdefault("error", body.get("detail") or "sin resultado del mod")
    return JSONResponse(body, status_code=status_code)


@router.post("/api/players/{steam64}/inventory/remove")
async def api_inventory_remove(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = await form_or_json(request)
    steam = _inventory_steam(steam64)
    if steam is None:
        return order_error("Steam64 inválido", 400)
    who = actor_text(principal)
    try:
        inventory.check_confirm(body)
        item_type = inventory.request_type(body.get("type"))
        has_net = body.get("net") is not None
        has_path = body.get("path") is not None
        if has_net == has_path:
            raise inventory.InventoryError(
                "se espera 'net' o 'path' (exactamente uno)", 400
            )
        net = inventory.request_net(body.get("net")) if has_net else None
        path = inventory.request_path(body.get("path")) if has_path else None
        args: dict[str, Any] = {"type": item_type}
        if net is not None:
            args["net"] = net
        else:
            args["path"] = path
        order_id, _channel = inventory.start_edit(
            cfg,
            steam,
            who,
            inventory.REMOVE_ACTION,
            args,
            item_type=item_type,
            net=net,
            item_path=path,
        )
    except inventory.InventoryError as exc:
        return order_error(exc.detail, exc.status_code)
    row, doc = await inventory.await_result(cfg, order_id)
    return _edit_response(inventory.complete_edit(cfg, order_id, row, doc), principal)


@router.post("/api/players/{steam64}/inventory/add")
async def api_inventory_add(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = await form_or_json(request)
    steam = _inventory_steam(steam64)
    if steam is None:
        return order_error("Steam64 inválido", 400)
    who = actor_text(principal)
    try:
        inventory.check_confirm(body)
        item_type = inventory.request_type(body.get("type"))
        parent_net = (
            inventory.request_net(body["parent_net"])
            if body.get("parent_net") is not None
            else None
        )
        parent_path = (
            inventory.request_path(body["parent_path"])
            if body.get("parent_path") is not None
            else None
        )
        if parent_net is not None and parent_path is not None:
            raise inventory.InventoryError(
                "'parent_net' y 'parent_path' no pueden ir juntos", 400
            )
        quantity = inventory.request_quantity(body.get("quantity"))
        args: dict[str, Any] = {
            "type": item_type,
            "parent_net": parent_net,
            "parent_path": parent_path,
            "quantity": quantity,
        }
        order_id, _channel = inventory.start_edit(
            cfg,
            steam,
            who,
            inventory.ADD_ACTION,
            args,
            item_type=item_type,
            net=parent_net,
            item_path=parent_path,
        )
    except inventory.InventoryError as exc:
        return order_error(exc.detail, exc.status_code)
    row, doc = await inventory.await_result(cfg, order_id)
    return _edit_response(inventory.complete_edit(cfg, order_id, row, doc), principal)


@router.post("/api/players/{steam64}/inventory/pending/{order_id}/cancel")
async def api_inventory_cancel(
    steam64: str,
    order_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = await form_or_json(request)
    steam = _inventory_steam(steam64)
    if steam is None:
        return order_error("Steam64 inválido", 400)
    who = actor_text(principal)
    try:
        inventory.check_confirm(body)
    except inventory.InventoryError as exc:
        return order_error(exc.detail, exc.status_code)
    if not adminqueue.valid_id(order_id):
        return order_error("id de orden inválido", 400)
    pending = audit.get_order(cfg.db_path, order_id)
    if (
        pending is None
        or pending["player_uid"] != steam
        or pending["status"] != orders.QUEUED
        or pending["action"] not in inventory.EDIT_ACTIONS
    ):
        return order_error("orden pendiente desconocida para ese jugador", 404)
    try:
        cancel_id = inventory.start_cancel(cfg, steam, order_id, who)
    except inventory.InventoryError as exc:
        return order_error(exc.detail, exc.status_code)
    return JSONResponse(
        {
            "ok": True,
            "pending": True,
            "result": orders.QUEUED,
            "id": order_id,
            "cancel_order_id": cancel_id,
        },
        status_code=202,
    )


@router.get("/api/players/{steam64}/inventory/pending")
async def api_inventory_pending(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.view")),
):
    cfg = get_config(request)
    steam = _inventory_steam(steam64)
    if steam is None:
        return order_error("Steam64 inválido", 400)
    items = inventory.pending_orders(cfg, steam)
    return JSONResponse({"ok": True, "pending": items, "count": len(items)})


@router.get("/api/inventory/classes")
async def api_inventory_classes(
    request: Request,
    q: str = "",
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    return JSONResponse(typesxml.list_classes(cfg, q))
