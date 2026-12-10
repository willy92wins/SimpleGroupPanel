"""Incidencias: bandeja, marcar vista y cerrar (V2c, docs/SPEC-V2.md §3 y §4).

Política por ruta (SPEC-V3 §7): lista con `incidents.view`; `seen`/`close` con
`incidents.manage`. El bloque de evidencia de una incidencia `panel_while_playing`
(IP, sesiones, acciones) solo se devuelve con `audit.view` (§7 «Campos por
permiso, también en las respuestas de los POST»).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import incidents
from ..deps import (
    Principal,
    form_or_json,
    get_config,
    get_panel,
    order_error,
    require_csrf,
    require_perm,
)
from .orders import actor_text

router = APIRouter()

#: Regla cuya evidencia es material de auditoría (§10).
EVIDENCE_RULE = "panel_while_playing"


def filter_incident(incident: dict[str, Any], principal: Principal) -> dict[str, Any]:
    """Quita la evidencia de `panel_while_playing` sin `audit.view`."""
    if incident.get("rule") == EVIDENCE_RULE and not principal.has("audit.view"):
        incident = {key: value for key, value in incident.items() if key != "evidence"}
    return incident


@router.get("/api/incidents")
async def api_incidents(
    request: Request,
    state: str = "open",
    severity: str | None = None,
    limit: int = 200,
    principal: Principal = Depends(require_perm("incidents.view")),
):
    panel = get_panel(request)
    state = (state or "open").strip().lower()
    if state not in incidents.STATE_VALUES:
        return order_error(
            f"state inválido: {state!r} (usa {', '.join(incidents.STATE_VALUES)})", 400
        )
    if severity is not None:
        severity = severity.strip().lower() or None
    if severity is not None and severity not in incidents.SEVERITY_VALUES:
        return order_error(
            f"severity inválida: {severity!r} (usa "
            f"{', '.join(incidents.SEVERITY_VALUES)})",
            400,
        )
    body = panel.incidents.snapshot(state=state, severity=severity, limit=limit)
    body["incidents"] = [filter_incident(item, principal) for item in body.get("incidents") or []]
    return JSONResponse(body)


@router.post("/api/incidents/{incident_id}/seen")
async def api_incident_seen(
    incident_id: int,
    request: Request,
    principal: Principal = Depends(require_perm("incidents.manage")),
):
    cfg = get_config(request)
    require_csrf(request)
    try:
        incident = incidents.mark_seen(cfg, incident_id, actor_text(principal))
    except incidents.IncidentsError as exc:
        return order_error(exc.detail, exc.status_code)
    return JSONResponse({"ok": True, "incident": filter_incident(incident, principal)})


@router.post("/api/incidents/{incident_id}/close")
async def api_incident_close(
    incident_id: int,
    request: Request,
    principal: Principal = Depends(require_perm("incidents.manage")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = await form_or_json(request)
    try:
        incident = incidents.close(cfg, incident_id, body, actor_text(principal))
    except incidents.IncidentsError as exc:
        return order_error(exc.detail, exc.status_code)
    return JSONResponse({"ok": True, "incident": filter_incident(incident, principal)})
