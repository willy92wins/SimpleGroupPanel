"""Grupos: disolver grupo y sacar un miembro (órdenes al mod).

Política por ruta (SPEC-V3 §7): `groups.manage` en las dos.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from .. import identity
from ..deps import Principal, form_or_json, get_config, order_error, require_csrf, require_perm
from ..sources import groups as groups_source
from .orders import enqueue_order

router = APIRouter()


def _group_by_id(cfg, group_id: str) -> groups_source.Group | None:
    gstate = groups_source.read_server_groups(cfg)
    return next((item for item in gstate.groups if item.id == group_id), None)


@router.post("/api/groups/{group_id}/dissolve")
async def api_group_dissolve(
    group_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("groups.manage")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = await form_or_json(request)
    group = _group_by_id(cfg, group_id)
    if group is None:
        return order_error("grupo desconocido en groups.json", 404)
    confirm_name = body.get("confirm_name")
    if not isinstance(confirm_name, str) or confirm_name != group.name:
        return order_error(
            "El grupo ha cambiado de nombre y no se ha disuelto. "
            "Cierra este diálogo y vuelve a abrirlo.",
            400,
        )
    return enqueue_order("dissolve_group", group, "", request, principal)


@router.post("/api/groups/{group_id}/members/{steam64}/remove")
async def api_group_remove_member(
    group_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("groups.manage")),
):
    cfg = get_config(request)
    require_csrf(request)
    await form_or_json(request)
    try:
        steam = str(identity.normalize_steam64(steam64))
    except identity.IdentityError:
        return order_error("Steam64 inválido", 400)
    group = _group_by_id(cfg, group_id)
    if group is None:
        return order_error("grupo desconocido en groups.json", 404)
    # El mod guarda el miembro por identity.GetPlainId() (Steam64) y RemoveMember
    # compara contra ese texto: se manda exactamente el m_PlayerUID de groups.json.
    member = next((item for item in group.members if item.uid == steam), None)
    if member is None:
        return order_error("ese jugador no es miembro de ese grupo", 404)
    return enqueue_order("remove_member", group, member.uid, request, principal)
