"""Incidencias: bandeja, marcar vista y cerrar (V2c, docs/SPEC-V2.md §3 y §4)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import incidents
from ..deps import actor, form_or_json, get_config, get_panel, order_error, require_csrf, require_session

router = APIRouter(dependencies=[Depends(require_session)])


@router.get("/api/incidents")
async def api_incidents(
    request: Request, state: str = "open", severity: str | None = None, limit: int = 200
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
    return JSONResponse(body)


@router.post("/api/incidents/{incident_id}/seen")
async def api_incident_seen(incident_id: int, request: Request):
    cfg = get_config(request)
    session = await require_session(request)
    require_csrf(request)
    try:
        incident = incidents.mark_seen(cfg, incident_id, actor(request, session))
    except incidents.IncidentsError as exc:
        return order_error(exc.detail, exc.status_code)
    return JSONResponse({"ok": True, "incident": incident})


@router.post("/api/incidents/{incident_id}/close")
async def api_incident_close(incident_id: int, request: Request):
    cfg = get_config(request)
    session = await require_session(request)
    require_csrf(request)
    body = await form_or_json(request)
    try:
        incident = incidents.close(cfg, incident_id, body, actor(request, session))
    except incidents.IncidentsError as exc:
        return order_error(exc.detail, exc.status_code)
    return JSONResponse({"ok": True, "incident": incident})
