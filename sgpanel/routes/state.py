"""Estado del panel (`GET /api/state`): política `self`, filtrada por permisos (SPEC-V3 §7).

Sin `players.view` la respuesta es la vista propia: `{"me": <como /api/me>,
"health": <mínima>}`. Con `players.view`, el estado completo; sin `map.view` se
omiten las posiciones (§8 «Posiciones ajenas»): `last_event.position` de cada
jugador y `flag_position` de cada grupo.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import names
from ..deps import Principal, current_principal, get_config, get_panel
from ..sources import groups as groups_source
from ..sources import heartbeat

router = APIRouter()


def me_payload(principal: Principal, request: Request) -> dict[str, Any]:
    """Misma forma que `GET /api/me` (§7) con lo que sabe el `Principal`.

    `created_at` de la sesión lo sirve `/api/me` (carril x03, `routes/me.py`);
    aquí no hay más fuente que el principal, así que no se inventa.

    `name` es el de DayZ y, si no hay, el de Steam (`principal.name` viene de
    `users.name`); además van `dayz_name`, `steam_name` y `avatar_url` (BRIEF H1
    §4, H3 §1). La foto no viaja en el principal: se lee de `users`.
    """
    auth = get_config(request).auth
    return {
        "steam64": principal.steam64,
        **names.resolve(
            names.dayz_names_of(request.app.state).get(principal.steam64),
            principal.name,
            names.avatars_of(get_config(request).db_path).get(principal.steam64, ""),
        ),
        "owner": principal.owner,
        "perms": sorted(principal.perms),
        "session": {
            "session_id": principal.session_id,
            "idle_minutes": getattr(auth, "idle_minutes", None),
            "absolute_hours": getattr(auth, "absolute_hours", None),
        },
    }


def minimal_health(request: Request) -> dict[str, Any]:
    """Salud mínima: estado de las fuentes locales, sin recuentos ni nombres.

    `rcon` y `players_db` van a `null` («no comprobado»): la vista propia no
    sondea RCon ni abre `players.db`, igual que el `online: null` de la ficha (§8).
    """
    cfg = get_config(request)
    gstate = groups_source.read_groups(cfg.dayz.profile_dir)
    adm_state = get_panel(request).tailer.poll()
    return {
        "groups": {
            "status": gstate.status,
            # `absent`: SimpleGroup no está instalado y no es un fallo (BRIEF §B).
            "red": gstate.red,
        },
        "adm": {
            "status": adm_state.status,
            "age_seconds": round(adm_state.age_seconds, 1) if adm_state.age_seconds is not None else None,
            "error": adm_state.error,
        },
        # BRIEF H7: FPS y jugadores no son datos personales; el latido va también
        # en la vista propia para que la cabecera pueda enseñar «servidor vivo».
        "server": heartbeat.read_heartbeat(cfg.dayz.profile_dir).to_json(),
        "rcon": {"ok": None, "error": ""},
        "players_db": {"ok": None, "error": ""},
        "server_time": dt.datetime.now().isoformat(timespec="seconds"),
    }


def strip_positions(state: dict[str, Any]) -> dict[str, Any]:
    """Quita las posiciones de terceros (§8) de un estado completo."""
    for row in state.get("players") or []:
        event = row.get("last_event")
        if isinstance(event, dict):
            event.pop("position", None)
    for group in state.get("groups") or []:
        group.pop("flag_position", None)
    return state


@router.get("/api/state")
async def api_state(request: Request, principal: Principal = Depends(current_principal)):
    if not principal.has("players.view"):
        return JSONResponse(
            {"me": me_payload(principal, request), "health": minimal_health(request)}
        )
    full = get_panel(request).build_state()
    if not principal.has("map.view"):
        strip_positions(full)
    return JSONResponse(full)
