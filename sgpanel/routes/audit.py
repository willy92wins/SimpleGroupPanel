"""Auditoría: entradas con filtros (`GET /api/audit`, SPEC-V3 §6 y §7).

Política: `audit.view`. Pasa a `audit.query` con `steam64`, `action`, `since`,
`until`, `before_id` y `limit` (≤ 500), y devuelve `at_iso` en cada fila.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import audit
from ..deps import Principal, get_config, require_perm

router = APIRouter()


@router.get("/api/audit")
async def api_audit(
    request: Request,
    steam64: str | None = None,
    action: str | None = None,
    since: str | None = None,
    until: str | None = None,
    before_id: int | None = None,
    limit: int = 200,
    principal: Principal = Depends(require_perm("audit.view")),
):
    cfg = get_config(request)
    try:
        entries = audit.query(
            cfg.db_path,
            steam64=(steam64 or "").strip() or None,
            action=(action or "").strip() or None,
            since=since,
            until=until,
            before_id=before_id,
            limit=limit,
        )
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"entries": entries})
