"""Auditoría: últimas entradas (`GET /api/audit`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import audit
from ..deps import get_config, require_session

router = APIRouter(dependencies=[Depends(require_session)])


@router.get("/api/audit")
async def api_audit(request: Request, limit: int = 200):
    cfg = get_config(request)
    return JSONResponse({"entries": audit.recent(cfg.db_path, limit)})
