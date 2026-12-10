"""Incidencias: bandeja, marcar vista y cerrar (V2c, docs/SPEC-V2.md §3 y §4).

Política por ruta (SPEC-V3 §7): lista con `incidents.view`; `seen`/`close` con
`incidents.manage`. La proyección de cada incidencia es una sola y vive en
`incidents.project` (hallazgos 7 y 8 de la revisión de Sol): con `audit.view`
sale la evidencia de `panel_while_playing`, el actor de `closed_by` y el resto;
sin él, la evidencia no aparece y `closed_by` se queda en una etiqueta de
operador (su nombre o «system»), sin IP, ID de sesión ni Steam64.
"""

from __future__ import annotations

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


@router.get("/api/incidents")
async def api_incidents(
    request: Request,
    state: str = "open",
    severity: str | None = None,
    limit: int = 200,
    principal: Principal = Depends(require_perm("incidents.view")),
):
    cfg = get_config(request)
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
    body["incidents"] = [
        incidents.project(item, principal, db=cfg.db_path)
        for item in body.get("incidents") or []
    ]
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
    return JSONResponse(
        {"ok": True, "incident": incidents.project(incident, principal, db=cfg.db_path)}
    )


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
    return JSONResponse(
        {"ok": True, "incident": incidents.project(incident, principal, db=cfg.db_path)}
    )
