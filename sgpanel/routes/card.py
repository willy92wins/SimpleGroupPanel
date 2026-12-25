"""Ficha única del jugador (SPEC-V3 §8 y §7).

- `GET /api/me/card`: la ficha del propio jugador. Política `self`; en modo
  `password` no hay Steam64 de sesión y responde 404 (§2).
- `GET /api/players/{steam64}/card`: `self` si es el propio Steam64; si no,
  `players.view` (403 `{"detail": "permiso requerido: players.view"}`). Un
  Steam64 inválido es 400.

Abrir la ficha de un tercero es una lectura sensible (§6): se audita una vez por
sesión e objetivo cada 10 minutos, no en cada refresco. La propia ficha no se
audita. Si la auditoría falla, la ficha se sirve igual.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import audit, card, identity
from ..config import STEAM64_RE
from ..deps import Principal, current_principal, get_config, get_panel
from ..turns import in_turn

router = APIRouter()

#: §6: una lectura sensible por sesión y objetivo cada 10 minutos.
FOREIGN_CARD_AUDIT_SECONDS = 600.0

_audit_lock = threading.Lock()
_last_audit: dict[tuple[str, str], float] = {}


def _audit_foreign_card(cfg, principal: Principal, steam64: str, now: float) -> None:
    """Registra la lectura de una ficha ajena (deduplicada por ventana)."""
    key = (principal.session_id, steam64)
    with _audit_lock:
        last = _last_audit.get(key)
        if last is not None and 0.0 <= now - last < FOREIGN_CARD_AUDIT_SECONDS:
            return
        _last_audit[key] = now
        if len(_last_audit) > 1024:  # no crecer sin límite en un proceso largo
            cutoff = now - FOREIGN_CARD_AUDIT_SECONDS
            for stale, stamp in list(_last_audit.items()):
                if stamp < cutoff:
                    del _last_audit[stale]
    try:
        audit.log_v3(
            cfg.db_path,
            "card_view",
            steam64=principal.steam64,
            session_id=principal.session_id,
            ip=principal.ip,
            actor=principal.actor().label,
            target=steam64,
            at=now,
        )
    except (sqlite3.Error, OSError):
        pass  # la ficha no se cae por no poder auditar


def _online_from_rcon(panel: Any, steam64: str) -> bool | None:
    """`online` por RCon si responde; `None` si la fuente no sabe (§8)."""
    try:
        players, error = panel.rcon_snapshot()
    except Exception:  # noqa: BLE001 - sin RCon la ficha se sirve igual
        return None
    if error:
        return None
    try:
        # `identity` se importa arriba; aquí solo se calcula el GUID.

        guid = identity.steam64_to_guid(steam64)
    except ValueError:
        return None
    return any(player.guid.lower() == guid for player in players)


def _card_response(request: Request, principal: Principal, steam64: str) -> JSONResponse:
    cfg = get_config(request)
    panel = get_panel(request)
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    now = time.time()
    body = card.build(
        cfg,
        cfg.db_path,
        principal,
        steam64,
        now,
        online=_online_from_rcon(panel, steam64),
    )
    if steam64 != str(principal.steam64).strip():
        _audit_foreign_card(cfg, principal, steam64, now)
    return JSONResponse(body)


@router.get("/api/me/card")
def api_me_card(request: Request, principal: Principal = Depends(current_principal)):
    steam64 = str(principal.steam64 or "").strip()
    if not steam64:
        # Modo password (V2): no hay Steam64 de sesión (§2).
        raise HTTPException(404, "la sesión no tiene Steam64")
    return _card_response(request, principal, steam64)


@router.get("/api/players/{steam64}/card")
@in_turn  # queda en la auditoría
def api_player_card(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    own = str(principal.steam64 or "").strip()
    if not (own and steam64 == own) and not principal.has("players.view"):
        raise HTTPException(403, "permiso requerido: players.view")
    return _card_response(request, principal, steam64)
