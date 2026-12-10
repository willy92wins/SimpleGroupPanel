"""Eventos del servidor (`.ADM` y StorageLogger): `GET /api/server-events`.

Política (SPEC-V3 §7): `map.view`, porque cada evento lleva la posición del
jugador. El anillo en memoria lo alimenta el sondeo del `.ADM` que ya existe
(`Panel.tailer`, `sgpanel/app.py`); esta ruta no relee el fichero: solo dispara
ese mismo sondeo (el panel puede estar en el mapa sin abrir `/api/state`) y lee
el registro de `sources/serverlog.py`.

Respuesta: `{"events": [...], "categories": {...}}`, más nuevos primero. Cada
evento: `t` (unix), `kind`, `category`, `steam64`, `uid`, `name`, `pos` (`[x, z]`
o null), `text` (resumen en castellano) y `raw` (la línea original). `categories`
es el recuento de todo el anillo (no de lo filtrado), para las pestañas.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..deps import Principal, get_panel, now, require_perm
from ..sources import serverlog

router = APIRouter()


@router.get("/api/server-events")
async def api_server_events(
    request: Request,
    since: float | None = None,
    limit: int = 200,
    category: str | None = None,
    principal: Principal = Depends(require_perm("map.view")),
):
    panel = get_panel(request)
    selected = (category or "").strip().lower() or None
    if selected is not None and selected not in serverlog.CATEGORIES:
        return JSONResponse(
            {
                "ok": False,
                "error": f"categoría desconocida: {selected!r} "
                f"(usa {', '.join(serverlog.CATEGORIES)})",
            },
            status_code=400,
        )
    if limit < 0:
        return JSONResponse({"ok": False, "error": "limit no puede ser negativo"}, status_code=400)
    # Mismo sondeo del ADM que ya hace el panel (no hay segunda lectura del fichero).
    panel.tailer.poll(now(request))
    return JSONResponse(panel.serverlog.snapshot(since=since, limit=limit, category=selected))
