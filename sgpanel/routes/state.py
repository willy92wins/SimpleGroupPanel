"""Estado completo del panel (`GET /api/state`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..deps import get_panel, require_session

router = APIRouter(dependencies=[Depends(require_session)])


@router.get("/api/state")
async def api_state(request: Request):
    return JSONResponse(get_panel(request).build_state())
