"""Inventario: foto en vivo y edición (V2a/V2b, docs/SPEC-V2.md §1 y §2).

Política por ruta (SPEC-V3 §7): `snapshot` y `pending` → `inventory.view`;
`remove`, `add`, `cancel` y `classes` → `inventory.edit`. La foto solo viaja en la
respuesta si el principal tiene `inventory.view` **y**, al volver del mod, la
sesión sigue vigente y conserva `inventory.view` en la base (hallazgos 5 —ronda
1— y P1 —ronda 2— de la revisión de Sol: el `Principal` de la petición puede
haber quedado viejo mientras la orden esperaba). Sin foto, recibo mínimo que
conserva `applied` y añade `has_photo: false` + `photo_withheld: "permission"`.

Las respuestas de los POST aplican además la proyección ÚNICA de la foto
(`card.scrub_positions`): sin `map.view` y para un jugador ajeno, ninguna clave
`pos`/`position` **a ninguna profundidad**. En la BD la foto se guarda completa.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import audit, identity, inventory, orders, typesxml
from ..card import scrub_positions
from ..config import Config
from ..deps import Principal, form_or_json, get_config, order_error, require_csrf, require_perm
from ..sources import adminqueue
from ..turns import ActionRoute, run_in_turn
from .orders import actor_text

router = APIRouter(route_class=ActionRoute)

#: Campos de una respuesta de edición que no son la foto. `applied` y
#: `has_photo` viajan también sin foto: la interfaz necesita saber que la
#: edición se aplicó (ronda 2 de Sol, hallazgo P2).
RECEIPT_KEYS = (
    "ok",
    "status",
    "result",
    "detail",
    "order_id",
    "id",
    "pending",
    "cancel_order_id",
    "applied",
    "has_photo",
)

#: Valor de `photo_withheld` cuando la foto no viaja por permisos.
PHOTO_WITHHELD_PERMISSION = "permission"


def _inventory_steam(steam64: str) -> str | None:
    try:
        return str(identity.normalize_steam64(steam64))
    except identity.IdentityError:
        return None


def _session_still_authorized(cfg: Config, principal: Principal) -> bool:
    """Relee en BD la sesión y `inventory.view` antes de adjuntar la foto.

    Hallazgo 5 de Sol: entre el `Depends` y la respuesta, el handler espera al
    mod; en ese intervalo el dueño puede retirar el permiso, cerrar la sesión o
    deshabilitar la cuenta, y el `Principal` en memoria se queda viejo.

    Hallazgo P1 de la ronda 2: se revalidan **todas** las sesiones de V3,
    incluida la de emergencia (la omisión dejaba que una sesión de dueño
    cerrada durante la espera recibiera la foto), y se comprueban los plazos
    con el reloj actual: el barrido puede no haber escrito `ended_at` todavía.
    Solo el modo `password` (sesión V2) se queda como estaba.
    """
    if cfg.auth_mode != "steam" or principal.kind == "password":
        return True
    now = time.time()
    idle_s = float(cfg.auth.idle_minutes) * 60.0
    absolute_s = float(cfg.auth.absolute_hours) * 3600.0
    conn = audit.connect(cfg.db_path)
    try:
        row = conn.execute(
            "SELECT steam64, kind, created_at, last_activity, ended_at"
            " FROM user_sessions WHERE session_id = ?",
            (principal.session_id,),
        ).fetchone()
        if row is None or row["ended_at"] is not None:
            return False  # cerrada o desconocida: no hay sesión que autorice
        if now - float(row["last_activity"]) > idle_s:
            return False  # vencida por inactividad (el barrido puede no pasar aún)
        if now - float(row["created_at"]) > absolute_s:
            return False  # vencida en absoluto
        if str(row["kind"] or "") != "steam":
            return True  # emergencia: dueño sin concesiones que revisar
        steam64 = str(row["steam64"] or "")
        user = conn.execute(
            "SELECT disabled FROM users WHERE steam64 = ?", (steam64,)
        ).fetchone()
        if user is not None and int(user["disabled"]):
            return False
        if steam64 in tuple(cfg.auth.owner_steam64):
            return True  # los dueños tienen todos los permisos (§4)
        grants = {
            item["perm"]
            for item in conn.execute("SELECT perm FROM grants WHERE steam64 = ?", (steam64,))
        }
    except sqlite3.Error:
        return False  # sin poder comprobarlo, no se adjunta la foto
    finally:
        conn.close()
    return "inventory.view" in grants


def _photo_allowed(cfg: Config, principal: Principal) -> bool:
    """¿Va la foto en esta respuesta? (§7, también en las respuestas de los POST)."""
    if not principal.has("inventory.view"):
        return False
    return _session_still_authorized(cfg, principal)


def _receipt(body: dict[str, Any], may_see_photo: bool) -> dict[str, Any]:
    """Recibo de una edición: la foto (`data`) solo si sigue habiendo `inventory.view`.

    Sin foto, el recibo conserva `applied` (la edición **sí** se aplicó) y dice
    `has_photo: false` + `photo_withheld: "permission"` (hallazgo P2 de la
    ronda 2 de Sol): la interfaz necesita distinguir «no hay foto nueva» de «no
    la puedes ver» para no presentar la anterior como actual.
    """
    if may_see_photo:
        return body
    out = {key: body[key] for key in RECEIPT_KEYS if key in body}
    if body.get("data") is not None:
        out["has_photo"] = False
        out["photo_withheld"] = PHOTO_WITHHELD_PERMISSION
    return out


def _hides_positions(principal: Principal, steam64: str) -> bool:
    """§7/§8: las posiciones de un tercero solo viajan con `map.view`."""
    own = bool(principal.steam64) and str(principal.steam64).strip() == steam64
    return not own and not principal.has("map.view")


def _response_body(
    cfg: Config,
    body: dict[str, Any],
    principal: Principal,
    steam64: str,
) -> dict[str, Any]:
    """Cuerpo de los POST: foto solo con permiso vigente y sin posiciones ajenas.

    La proyección de coordenadas es la de la ficha (`card.scrub_positions`) y
    solo afecta a la respuesta: la foto se guardó completa en la BD.
    """
    may_see_photo = _photo_allowed(cfg, principal)
    out = _receipt(body, may_see_photo)
    if may_see_photo and isinstance(out.get("data"), dict) and _hides_positions(principal, steam64):
        out = dict(out)
        out["data"] = scrub_positions(out["data"])
    return out


def _edit_response(
    cfg: Config,
    result: tuple[int, dict[str, Any]],
    principal: Principal,
    steam64: str,
) -> JSONResponse:
    status_code, body = result
    if not body.get("ok"):
        body.setdefault("error", body.get("detail") or "sin resultado del mod")
        return JSONResponse(body, status_code=status_code)
    return JSONResponse(_response_body(cfg, body, principal, steam64), status_code=status_code)


@router.post("/api/players/{steam64}/inventory/snapshot")
async def api_inventory_snapshot(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.view")),
):
    cfg = get_config(request)
    require_csrf(request)
    form_or_json(request)
    steam = _inventory_steam(steam64)
    if steam is None:
        return order_error("Steam64 inválido", 400)
    who = actor_text(principal)
    try:
        order_id, _channel = await run_in_turn(inventory.start_snapshot, cfg, steam, who)
    except inventory.InventoryError as exc:
        return order_error(exc.detail, exc.status_code)
    row, doc = await inventory.await_result(cfg, order_id)
    status_code, body = await run_in_turn(inventory.complete, cfg, order_id, row, doc)
    if not body.get("ok"):
        body.setdefault("error", body.get("detail") or "sin resultado del mod")
        return JSONResponse(body, status_code=status_code)
    # Hallazgos 5 y P1: la foto solo si la sesión sigue vigente y con `inventory.view`;
    # sin `map.view`, ni una sola posición de la foto de otro jugador.
    return JSONResponse(await run_in_threadpool(_response_body, cfg, body, principal, steam), status_code=status_code)


@router.post("/api/players/{steam64}/inventory/remove")
async def api_inventory_remove(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = form_or_json(request)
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
        order_id, _channel = await run_in_turn(
            inventory.start_edit,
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
    result = await run_in_turn(inventory.complete_edit, cfg, order_id, row, doc)
    return await run_in_threadpool(_edit_response, cfg, result, principal, steam)


@router.post("/api/players/{steam64}/inventory/add")
async def api_inventory_add(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = form_or_json(request)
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
        order_id, _channel = await run_in_turn(
            inventory.start_edit,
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
    result = await run_in_turn(inventory.complete_edit, cfg, order_id, row, doc)
    return await run_in_threadpool(_edit_response, cfg, result, principal, steam)


@router.post("/api/players/{steam64}/inventory/pending/{order_id}/cancel")
def api_inventory_cancel(
    steam64: str,
    order_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = form_or_json(request)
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
def api_inventory_pending(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("inventory.view")),
):
    cfg = get_config(request)
    steam = _inventory_steam(steam64)
    if steam is None:
        return order_error("Steam64 inválido", 400)
    items = inventory.pending_orders(cfg, steam, with_details=principal.has("audit.view"))
    return JSONResponse({"ok": True, "pending": items, "count": len(items)})


@router.get("/api/inventory/classes")
def api_inventory_classes(
    request: Request,
    q: str = "",
    principal: Principal = Depends(require_perm("inventory.edit")),
):
    cfg = get_config(request)
    return JSONResponse(typesxml.list_classes(cfg, q))
