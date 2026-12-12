"""Rutas de la interfaz en modo central (Panel 2.0, F1): `/api/servers/...`.

Todo cuelga del servidor: `/api/state`, `/api/map`, etc. de 1.x responden 404
con `{"detail": "use /api/servers/{id}/…"}` (el panel central no tiene un
servidor «propio»). Las excepciones son las rutas que no existían en 1.x:
`GET /api/servers/{id}/me/card` (ficha propia en ese servidor, BRIEF v2.1 §1),
`GET /api/cftools/{steam64}` (perfil de CFTools, §2) y las dos de inventario del
jugador (`GET …/players/{steam64}/inventory` y su `/snapshot`, BRIEF v2.1 §2).

Permisos: los mismos que las rutas 1.x equivalentes (`players.view`/`map.view`
en el estado y el mapa, `players.ban` en bans, `players.kick`/`players.ban` en
kick/ban). Los POST llevan CSRF. La auditoría de las órdenes lleva
`server_id`. Un servidor desconocido es 404 y no revela nada de otro.
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import json
import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import audit, names, users
from ..card import scrub_positions, taken_at_epoch
from ..config import STEAM64_RE
from ..deps import (
    Principal,
    current_principal,
    form_or_json,
    get_config,
    now,
    require_csrf,
    require_perm,
)
from ..routes.orders import actor_text
from ..routes.state import me_payload, strip_positions
from ..sources.serverlog import CATEGORIES
from .cftools import BAN_ID_RE, CFTOOLS_ID_RE, CftoolsError, profile_url
from .commands import (
    BOT_ONLY_KINDS,
    INVENTORY_KINDS,
    MAX_BAN_MINUTES,
    InvalidCommand,
    command_perm,
)
# El mismo formato ISO 8601 UTC con `Z` que `last_snapshot_at` (una sola regla).
from .store import _iso as snapshot_iso
from .inventory import REFRESH_INTERVAL_SECONDS

router = APIRouter()

#: Detalle de las rutas 1.x que dependen de un servidor (texto del BRIEF).
LEGACY_DETAIL = "use /api/servers/{id}/…"

#: Tipos de incidencia que la API acepta (`incidents.STATE_VALUES`).
INCIDENT_STATES = ("open", "seen", "closed", "all")
INCIDENT_SEVERITIES = ("critical", "warning")


def _central(request: Request) -> Any:
    return request.app.state.central


def _server_or_404(request: Request, server_id: str) -> Any:
    server = _central(request).spec.server(server_id)
    if server is None:
        raise HTTPException(404, "servidor desconocido")
    return server


def _legacy() -> JSONResponse:
    return JSONResponse({"detail": LEGACY_DETAIL}, status_code=404)


# -- rutas 1.x que dependen de un servidor: 404 con la pista ------------------
# Se registran en modo central en lugar de los routers de 1.x. Exigen sesión
# (no son públicas), pero no tocan ficheros, RCon ni un `Panel` que no existe.


@router.get("/api/state")
async def legacy_state(request: Request, principal: Principal = Depends(current_principal)):
    return _legacy()


@router.get("/api/map")
async def legacy_map(request: Request, principal: Principal = Depends(current_principal)):
    return _legacy()


@router.get("/api/map/image")
async def legacy_map_image(request: Request, principal: Principal = Depends(current_principal)):
    return _legacy()


@router.get("/api/server-events")
async def legacy_server_events(
    request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.get("/api/incidents")
async def legacy_incidents(request: Request, principal: Principal = Depends(current_principal)):
    return _legacy()


@router.get("/api/bans")
async def legacy_bans(request: Request, principal: Principal = Depends(current_principal)):
    return _legacy()


@router.post("/api/players/{steam64}/kick")
async def legacy_kick(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/players/{steam64}/ban")
async def legacy_ban(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/players/{steam64}/reset")
async def legacy_reset(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/bans/guid/{guid}/remove")
async def legacy_unban(
    guid: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


# El resto de rutas 1.x que dependen del servidor local (órdenes del mod,
# inventario, grupos y ficha) tampoco tienen sentido en el central: 404 con la
# misma pista en vez de un 500 por un `Panel` que aquí no existe.


@router.post("/api/groups/{group_id}/dissolve")
async def legacy_group_dissolve(
    group_id: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/groups/{group_id}/members/{steam64}/remove")
async def legacy_group_remove(
    group_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(current_principal),
):
    return _legacy()


@router.get("/api/orders/{order_id}")
async def legacy_order(
    order_id: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.get("/api/inventory/classes")
async def legacy_inventory_classes(
    request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.get("/api/players/{steam64}/inventory/pending")
async def legacy_inventory_pending(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/players/{steam64}/inventory/snapshot")
async def legacy_inventory_snapshot(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/players/{steam64}/inventory/remove")
async def legacy_inventory_remove(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/players/{steam64}/inventory/add")
async def legacy_inventory_add(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.post("/api/players/{steam64}/inventory/pending/{order_id}/cancel")
async def legacy_inventory_cancel(
    steam64: str,
    order_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
):
    return _legacy()


@router.get("/api/players/{steam64}/card")
async def legacy_player_card(
    steam64: str, request: Request, principal: Principal = Depends(current_principal)
):
    return _legacy()


@router.get("/api/me/card")
async def legacy_my_card(request: Request, principal: Principal = Depends(current_principal)):
    return _legacy()


# -- lateral ----------------------------------------------------------------


@router.get("/api/servers")
async def api_servers(
    request: Request, principal: Principal = Depends(current_principal)
) -> JSONResponse:
    """Lista de servidores con el estado del lateral (tabla del contrato)."""
    central = _central(request)
    return JSONResponse({"servers": central.servers_json()})


# -- estado ------------------------------------------------------------------


def _fill_players(central: Any, state: dict[str, Any]) -> None:
    """Rellena `steam_name`/`avatar_url`/`name` de `state.players` (in situ).

    `state.players[].steam_name`/`avatar_url` los pone el central (`users`),
    igual que `Panel.build_state` (app.py:613); el nombre visible se recalcula
    con la regla única de `names.resolve` (DayZ primero, si no Steam). Lo
    comparten el estado del servidor y la ficha propia del BRIEF v2.1 §1.
    """
    profiles = central.steam_profiles()
    for player in state.get("players") or []:
        if not isinstance(player, dict):
            continue
        steam64 = str(player.get("steam64") or "")
        profile = profiles.get(steam64) or {}
        dayz = player.get("dayz_name") or player.get("name") or ""
        player.update(
            names.resolve(dayz, profile.get("name", ""), profile.get("avatar_url", ""))
        )


def _fill_state(central: Any, server_id: str, snap: dict[str, Any]) -> dict[str, Any]:
    """Estado de la foto con lo que solo sabe el central: nombres, fotos y contadores."""
    raw = snap.get("state")
    state: dict[str, Any] = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    _fill_players(central, state)
    state["incidents"] = central.store.incident_counts(server_id)
    status = central.server_status(server_id)
    state["server_id"] = server_id
    state["server_name"] = status["name"]
    state["status"] = status["status"]
    return state


@router.get("/api/servers/{server_id}/state")
async def api_server_state(
    server_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """`GET /api/state` de un servidor; sin `players.view`, vista propia."""
    server = _server_or_404(request, server_id)
    central = _central(request)
    if not principal.has("players.view"):
        return JSONResponse(
            {
                "me": me_payload(principal, request),
                "server": central.server_status(server.id),
            }
        )
    snap = central.store.latest(server.id)
    if snap is None:
        raise HTTPException(404, "sin fotografía de ese servidor")
    state = _fill_state(central, server.id, snap)
    if not principal.has("map.view"):
        strip_positions(state)
    return JSONResponse(state)


# -- ficha propia ------------------------------------------------------------

#: `hidden` de una cuenta alternativa cuyos datos de juego no se enseñan.
HIDDEN_NO_PERMISSION = "sin permiso"


def _photo_players(central: Any, snap: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """`steam64 -> entrada` de `state.players` de la foto, ya con los nombres.

    Es la entrada tal cual la publica el agente (`_fill_players` solo le añade
    los nombres): sus claves son las de la ficha de 1.x (`alive`, `online`,
    `group_id`/`group_name`/`role`, `last_event` con su `position`…). Lo que la
    foto no traiga no se inventa: no se completa con `sgpanel/card.py`.
    """
    raw = snap.get("state")
    rows = raw.get("players") if isinstance(raw, dict) else None
    try:
        copied = copy.deepcopy(rows) if isinstance(rows, list) else []
    except RecursionError:
        # Una foto manipulada (anidamiento enorme) no puede tumbar la ficha.
        copied = []
    state: dict[str, Any] = {"players": copied}
    _fill_players(central, state)
    found: dict[str, dict[str, Any]] = {}
    for player in state["players"]:
        if not isinstance(player, dict):
            continue
        steam64 = str(player.get("steam64") or "").strip()
        if steam64 and steam64 not in found:
            found[steam64] = player
    return found


@router.get("/api/servers/{server_id}/me/card")
async def api_server_my_card(
    server_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Ficha propia en ese servidor (BRIEF v2.1 §1): política `self`, sin auditoría.

    No hay parámetro para pedir la de otro: la cuenta sale **siempre** de la
    sesión y, tras ella, solo sus alternativas **declaradas por ella**
    (`users.alts_of`). `users.linked_accounts` incluiría además a quien declaró
    esta cuenta como alternativa suya, y eso son datos de otra persona que
    `players.view` no autoriza aquí.

    Una alternativa declarada es una declaración sin verificar: se lista por su
    Steam64, pero sus datos de juego (estado, grupo, último evento, posición)
    solo salen con `players.view`, y la posición además con `map.view`. Sin
    `players.view` la entrada sale con `player: null` y
    `hidden: "sin permiso"` (decisión del dueño de producto tras la revisión
    de Neon, P0).
    """
    server = _server_or_404(request, server_id)
    own = str(principal.steam64 or "").strip()
    if not own:
        # Acceso de emergencia o modo contraseña: la sesión no tiene cuenta propia.
        raise HTTPException(404, "esta sesión no tiene Steam64")
    central = _central(request)
    snap = central.store.latest(server.id)
    if snap is None:
        raise HTTPException(503, "sin fotografía de ese servidor")
    players = _photo_players(central, snap)
    sees_players = principal.has("players.view")

    def account(steam64: str, alt: bool) -> dict[str, Any]:
        if alt and not sees_players:
            return {"steam64": steam64, "alt": True, "player": None, "hidden": HIDDEN_NO_PERMISSION}
        try:
            entry = copy.deepcopy(players.get(steam64))
        except RecursionError:  # una foto manipulada no puede tumbar la ficha
            entry = None
        if entry is not None and steam64 != own and not principal.has("map.view"):
            # Posiciones ajenas (§8): la alternativa es otra cuenta de juego, así
            # que su `position` solo viaja con `map.view`. La propia no: la ficha
            # propia de 1.x enseña dónde estás sin pedir `map.view`.
            entry = strip_positions({"players": [entry]})["players"][0]
        return {"steam64": steam64, "alt": alt, "player": entry}

    accounts = [account(own, False)]
    accounts.extend(
        account(steam64, True)
        for steam64 in users.alts_of(get_config(request).db_path, own)
    )
    return JSONResponse(
        {
            "server_id": server.id,
            "steam64": own,
            "updated_at": snapshot_iso(snap.get("received_at")),
            "accounts": accounts,
        }
    )


# -- inventario del jugador (BRIEF v2.1 §2) ----------------------------------

#: Ruta bajo el servidor; el jugador va en la ruta, nunca en una consulta.
INVENTORY_PATH = "/api/servers/{server_id}/players/{steam64}/inventory"


def _is_own_account(principal: Principal, steam64: str) -> bool:
    """Política `self` **del inventario**: solo el Steam64 de la sesión.

    `POST /api/me/alts` es una declaración sin verificar (decisión del dueño de
    producto tras la revisión de Neon, P0): una alternativa declarada **no** da
    acceso a datos de juego. Su inventario pide `inventory.view`, igual que el
    de cualquier tercero.
    """
    own = str(principal.steam64 or "").strip()
    return bool(own) and steam64 == own


def _inventory_access(principal: Principal, steam64: str) -> bool:
    """True si es la cuenta de la sesión; si no, exige `inventory.view`.

    Fail-closed: sin cuenta propia y sin `inventory.view` es 403, también para
    una sesión sin `steam64` (acceso de emergencia o modo contraseña).
    """
    if _is_own_account(principal, steam64):
        return True
    if not principal.has("inventory.view"):
        raise HTTPException(403, "permiso requerido: inventory.view")
    return False


async def _agent_command(
    central: Any,
    server_id: str,
    kind: str,
    args: dict[str, Any],
    principal: Principal,
) -> tuple[Any, dict[str, Any] | None]:
    """Encola una orden al agente y espera `command_wait_seconds` su resultado."""
    try:
        command = central.commands.submit(server_id, kind, args, issued_by=_issued_by(principal))
    except InvalidCommand as exc:  # pragma: no cover - args fijos y validados
        raise HTTPException(400, str(exc)) from None
    state = await asyncio.to_thread(
        central.commands.wait_result, command.id, central.spec.command_wait_seconds
    )
    return command, state


def _agent_data(state: dict[str, Any] | None) -> dict[str, Any]:
    """`data` del resultado del agente; 503 si no contestó y 502 si falló."""
    if state is None:
        raise HTTPException(503, "el agente del servidor no responde")
    result = state.get("result") or {}
    if not result.get("ok"):
        detail = str(result.get("detail") or "")
        raise HTTPException(
            502, f"el agente no pudo leer el inventario: {detail or 'sin detalle'}"
        )
    data = result.get("data")
    return data if isinstance(data, dict) else {}


def _no_channel_detail(detail: str) -> str:
    """Texto en castellano de un ``no_channel: …`` del agente (detalle del 409)."""
    text = detail.split(":", 1)[1].strip() if ":" in detail else ""
    return text or "no hay canal de inventario disponible en el servidor"


def _refresh_audit(
    request: Request,
    principal: Principal,
    server_id: str,
    steam64: str,
    command_id: str,
    *,
    result: str = "queued",
    extra: str = "",
) -> None:
    """Cada petición de refresco queda en auditoría (BRIEF §2).

    `result` es `queued` cuando la orden se encoló y `failed` cuando el mod la
    respondió con un error (`not_online`, `not_alive`, `bad_data`…). El 409 de
    canal apagado no pasa por aquí: no llegó a pedirse nada (revisión de Neon,
    P1 #3).
    """
    cfg = get_config(request)
    detail = f"command_id={command_id}"
    if extra:
        detail = f"{detail} {extra}"
    audit.log_v3(
        cfg.db_path,
        "inventory_snapshot",
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target=steam64,
        result=result,
        detail=detail,
        server_id=server_id,
        at=now(request),
    )


def _pending_refresh(
    central: Any,
    server_id: str,
    steam64: str,
    stored_taken_at: Any = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Orden de refresco en curso y su foto, si el mod ya contestó.

    - `pending` = `{"order_id", "status": "pending"}` mientras la orden está en
      la cola del central; `None` si no hay orden o ya terminó (o caducó).
    - La foto de una orden terminada solo manda si es **igual o más nueva** que
      la guardada (`taken_at`): una orden vieja no puede pisar una foto recién
      guardada por el mod (revisión de Neon, P2 1).
    """
    order = central.inventory.last(server_id, steam64)
    order_id = str((order or {}).get("order_id") or "")
    if not order_id:
        return None, None
    state = central.commands.get(order_id)
    status = str((state or {}).get("status") or "")
    if status == "pending":
        return {"order_id": order_id, "status": "pending"}, None
    if status == "done":
        result = (state or {}).get("result") or {}
        data = result.get("data") if isinstance(result, dict) else None
        photo = data.get("photo") if isinstance(data, dict) else None
        if result.get("ok") and isinstance(data, dict) and isinstance(photo, dict):
            fresh_at = taken_at_epoch(data.get("taken_at"))
            if fresh_at is None:
                fresh_at = taken_at_epoch(photo.get("taken_at"))
            stored_at = taken_at_epoch(stored_taken_at)
            # Igual de nueva o más: la de la orden manda. Solo una foto más
            # vieja que la guardada se queda fuera (P2 1).
            if fresh_at is not None and (stored_at is None or fresh_at >= stored_at):
                return None, data
    return None, None


@router.get(INVENTORY_PATH)
async def api_server_player_inventory(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Inventario guardado del jugador: 200 con la foto o `photo: null`.

    La foto la lee el agente de su propio perfil (StorageLogger primero) y la
    devuelve validada. Si hay un refresco pedido, manda el resultado de esa
    orden cuando ya llegó. Posiciones ajenas solo con `map.view` (§8), con la
    proyección única de la ficha (`card.scrub_positions`).
    """
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    server = _server_or_404(request, server_id)
    _inventory_access(principal, steam64)
    is_self = steam64 == str(principal.steam64 or "").strip()
    central = _central(request)

    _command, state = await _agent_command(
        central, server.id, "inventory_photo", {"steam64": steam64}, principal
    )
    data = _agent_data(state)
    photo = data.get("photo") if isinstance(data.get("photo"), dict) else None
    source_mod = str(data.get("source_mod") or "") or None
    taken_at = data.get("taken_at")
    can_refresh = data.get("can_refresh") is True

    stored_taken = taken_at
    if stored_taken is None and isinstance(photo, dict):
        stored_taken = photo.get("taken_at")
    pending, fresh = _pending_refresh(central, server.id, steam64, stored_taken)
    if fresh is not None:
        photo = fresh.get("photo") if isinstance(fresh.get("photo"), dict) else photo
        source_mod = str(fresh.get("source_mod") or "") or source_mod
        taken_at = fresh.get("taken_at", taken_at)

    if photo is not None and not is_self and not principal.has("map.view"):
        photo = scrub_positions(photo)

    return JSONResponse(
        {
            "steam64": steam64,
            "photo": photo,
            "source_mod": source_mod,
            "taken_at": taken_at if taken_at is not None else None,
            "can_refresh": can_refresh,
            "pending": pending,
        }
    )


@router.post(INVENTORY_PATH + "/snapshot")
async def api_server_inventory_snapshot(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Pide una foto nueva: 202 con `order_id`; 409 sin canal; 429 si va deprisa.

    La orden se entrega al agente, que la reenvía al mod por el canal elegido.
    Si el agente contesta dentro de `command_wait_seconds` se puede devolver el
    409 (no hay canal) o el 502 (el mod falló); si no, el 202 deja la orden en
    la cola y el cliente consulta `GET …/inventory` (con su `pending`).
    """
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    server = _server_or_404(request, server_id)
    _inventory_access(principal, steam64)
    require_csrf(request)
    await form_or_json(request)
    central = _central(request)

    allowed, wait = central.inventory.claim(server.id, steam64)
    if not allowed:
        raise HTTPException(
            429,
            f"como mucho una petición de foto cada {REFRESH_INTERVAL_SECONDS:.0f} s: "
            f"espera {math.ceil(wait)} s",
        )
    try:
        command, state = await _agent_command(
            central, server.id, "inventory_snapshot", {"steam64": steam64}, principal
        )
    except HTTPException:
        central.inventory.release(server.id, steam64)
        raise
    central.inventory.note(server.id, steam64, command.id)

    if state is not None:
        result = state.get("result") or {}
        if not result.get("ok"):
            detail = str(result.get("detail") or "")
            if detail.startswith("no_channel"):
                # Canal apagado: no se pidió nada al mod, así que no hay fila
                # de auditoría; el turno de 30 s sí queda gastado (revisión de
                # Neon, P1 #3: un bucle de POST no puede sondear a coste cero).
                raise HTTPException(409, _no_channel_detail(detail))
            # El mod recibió la orden y la respondió con un error (`not_online`,
            # `not_alive`, `bad_data`…): el turno queda gastado y la petición
            # deja constancia en auditoría.
            _refresh_audit(
                request,
                principal,
                server.id,
                steam64,
                command.id,
                result="failed",
                extra=detail,
            )
            raise HTTPException(
                502, f"el agente no pudo pedir la foto: {detail or 'sin detalle'}"
            )
    # Solo se audita la petición que llegó a encolarse como refresco.
    _refresh_audit(request, principal, server.id, steam64, command.id)
    return JSONResponse({"order_id": command.id}, status_code=202)


# -- perfil de CFTools -------------------------------------------------------


@router.get("/api/cftools/bans")
async def api_cftools_bans(
    request: Request,
    steam64: str = "",
    principal: Principal = Depends(require_perm("players.ban")),
) -> JSONResponse:
    """Baneos de esa cuenta en la banlist de CFTools (`players.ban`).

    Va **antes** que `GET /api/cftools/{steam64}`: si no, «bans» entraría por el
    parámetro de ruta del perfil y todo sería 400 «Steam64 inválido».
    Si CFTools falla (hoy el GET de bans da 500), la respuesta es
    `unknown: true` con la lista vacía: nunca «no baneado» sin saberlo.
    """
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    client = _central(request).cftools
    if not client.knows_banlist():
        return JSONResponse({"configured": False, "bans": [], "unknown": False})
    try:
        cftools_id = await _in_thread(client.lookup, steam64)
        rows, truncated = await _in_thread(
            client.list_bans, client.config.banlist_id, cftools_id
        )
    except CftoolsError as exc:
        _raise_if_waiting(exc)
        # Un cuerpo cortado por tamaño no se llegó a leer: se dice `truncated`.
        return JSONResponse(
            {
                "configured": True,
                "bans": [],
                "unknown": True,
                "truncated": bool(exc.too_large),
            }
        )
    bans = [
        _public_ban(row) for row in rows if row.get("identifier") == cftools_id
    ]
    return JSONResponse(
        {
            "configured": True,
            "bans": bans,
            "unknown": False,
            "truncated": bool(truncated),
        }
    )


@router.delete("/api/cftools/bans/{ban_id}")
async def api_cftools_ban_remove(
    ban_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.ban")),
) -> Response:
    """Quita un ban de la banlist (`players.ban` + CSRF), con auditoría."""
    require_csrf(request)
    # Alfanumérico, sin `/` ni `..`: un `ban_id` raro no llega a la URL.
    if not BAN_ID_RE.fullmatch(ban_id):
        raise HTTPException(400, "ban_id inválido")
    client = _central(request).cftools
    if not client.knows_banlist():
        raise HTTPException(503, "CFTools no está configurado")
    try:
        await _in_thread(client.remove_ban, client.config.banlist_id, ban_id)
    except CftoolsError as exc:
        _cftools_audit(
            request,
            principal,
            "cftools_ban_remove",
            server_id=None,
            target=ban_id,
            result="failed",
            detail=exc.detail,
        )
        raise _cftools_http(exc) from None
    _cftools_audit(
        request,
        principal,
        "cftools_ban_remove",
        server_id=None,
        target=ban_id,
        detail="via=cftools",
    )
    return Response(status_code=204)


@router.get("/api/cftools/{steam64}")
async def api_cftools_profile(
    steam64: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Atajo al perfil de CFTools: `players.view` o el propio Steam64 (BRIEF v2.1 §2).

    Los códigos son los del contrato: 400 Steam64 inválido, 403 sin permiso,
    404 CFTools no conoce la cuenta, 502 CFTools falló (o devolvió un id que no
    encaja con `^[0-9a-f]{24}$`), 503 desactivado / sin variables / 429.
    """
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    own = str(principal.steam64 or "").strip()
    if steam64 != own and not principal.has("players.view"):
        raise HTTPException(403, "permiso requerido: players.view")
    client = _central(request).cftools
    try:
        # La consulta es HTTP: fuera del bucle de eventos.
        cftools_id = await asyncio.to_thread(client.lookup, steam64)
    except CftoolsError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    return JSONResponse({"url": profile_url(cftools_id)})


# -- CFTools del servidor (BRIEF v2.1 §1, §3, §4 y §5) -----------------------

#: Texto de `detail` cuando ese servidor no tiene `cftools_server_api_id`.
CFTOOLS_NOT_CONFIGURED = "CFTools no está configurado para este servidor"

#: Tope de un `expires_at` de whitelist/cola: más allá de 2100 es un tecleo mal
#: hecho, no una fecha (revisión de Neon, P3).
MAX_EXPIRY_EPOCH = dt.datetime(2101, 1, 1, tzinfo=dt.timezone.utc).timestamp()

#: Lista cerrada de `stat` del ranking (BRIEF §2).
LEADERBOARD_STATS: tuple[str, ...] = (
    "kills",
    "deaths",
    "suicides",
    "playtime",
    "longest_kill",
    "longest_shot",
    "kdratio",
    "kdratio_pve",
    "kills_infected",
)

#: Las dos listas de admins: su permiso y los métodos del cliente.
LIST_KINDS: dict[str, dict[str, str]] = {
    "whitelist": {
        "perm": "whitelist.manage",
        "get": "list_whitelist",
        "add": "add_whitelist",
        "remove": "remove_whitelist",
    },
    "priority": {
        "perm": "priority.manage",
        "get": "list_priority",
        "add": "add_priority",
        "remove": "remove_priority",
    },
}


def _cftools_api(server: Any) -> str:
    """`cftools_server_api_id` del servidor (vacío = ese servidor no tiene CFTools)."""
    return str(getattr(server, "cftools_server_api_id", "") or "").strip()


def _cftools_http(exc: CftoolsError) -> HTTPException:
    """Un `CftoolsError` como respuesta HTTP, con su `detail` ya seguro."""
    return HTTPException(exc.status_code, exc.detail)


def _raise_if_waiting(exc: CftoolsError) -> None:
    """Un 429 de CFTools sale siempre como 503 «CFTools pide esperar»."""
    if exc.status_code == 503:
        raise _cftools_http(exc) from None


def _cftools_audit(
    request: Request,
    principal: Principal,
    action: str,
    *,
    server_id: str | None,
    target: str = "",
    result: str = "ok",
    detail: str = "",
) -> None:
    """Auditoría de una escritura en CFTools: quién, servidor, objetivo y resultado."""
    cfg = get_config(request)
    audit.log_v3(
        cfg.db_path,
        action,
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target=target,
        result=result,
        detail=detail,
        server_id=server_id,
        at=now(request),
    )


def _epoch_of(value: Any) -> float | None:
    """Instante de un ISO 8601 (con o sin `Z`); `None` si no se puede leer."""
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return None
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        moment = dt.datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    try:
        return moment.timestamp()
    except (OSError, OverflowError, ValueError):
        return None


def _future_expiry(value: Any, request: Request) -> str | None:
    """`expires_at` del cuerpo: ISO en el futuro, o `None` (sin caducidad)."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise HTTPException(400, "expires_at debe ser ISO 8601 o null")
    moment = _epoch_of(value)
    if moment is None:
        raise HTTPException(400, "expires_at debe ser ISO 8601 o null")
    if moment >= MAX_EXPIRY_EPOCH:
        # Un año de cuatro cifras mal tecleado no es una fecha: 400 y no 500.
        raise HTTPException(400, "expires_at debe ser anterior a 2101")
    if moment <= float(now(request)):
        raise HTTPException(400, "expires_at debe estar en el futuro")
    return snapshot_iso(moment)


async def _in_thread(fn: Any, *args: Any) -> Any:
    """La llamada a CFTools es HTTP: fuera del bucle de eventos."""
    return await asyncio.to_thread(fn, *args)


# -- 1. estadísticas y estado de un jugador ----------------------------------


def _known_names(central: Any) -> dict[str, str]:
    """`steam64 -> nombre` de lo que el panel ya sabe (usuarios y fotos)."""
    names_by_id: dict[str, str] = {}
    for steam64, profile in central.steam_profiles().items():
        name = str(profile.get("name") or "").strip()
        if steam64 and name:
            names_by_id[steam64] = name
    for steam64, name in central.dayz_names().items():
        text = str(name or "").strip()
        if steam64 and text:
            names_by_id.setdefault(steam64, text)
    return names_by_id


def _ban_for(
    rows: list[dict[str, Any]], cftools_id: str, *, show_id: bool
) -> dict[str, Any] | None:
    """El ban activo de esa cuenta (o `None`) con `ban_id` solo si se puede ver.

    Fail-closed: una fila **sin** `identifier` no es de este jugador, así que no
    se enseña su motivo ni sus fechas (revisión de Neon, P1-6).
    """
    for row in rows:
        if str(row.get("identifier") or "") != cftools_id:
            continue
        if row.get("active") is not True:
            continue
        return {
            "active": True,
            "reason": str(row.get("reason") or ""),
            "expires_at": row.get("expires_at"),
            # Nota interna de los admins: al propio jugador no se le da.
            "ban_id": str(row.get("ban_id") or "") if show_id else None,
        }
    return None


def _entry_status(
    entries: list[dict[str, Any]], cftools_id: str, *, show_comment: bool
) -> dict[str, Any] | None:
    """Entrada de whitelist/cola de esa cuenta; el `comment` solo con su permiso."""
    for entry in entries:
        if str(entry.get("cftools_id") or "") != cftools_id:
            continue
        return {
            "expires_at": entry.get("expires_at"),
            "comment": str(entry.get("comment") or "") if show_comment else None,
        }
    return None


@router.get("/api/servers/{server_id}/players/{steam64}/cftools")
async def api_server_player_cftools(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Estadísticas y estado de un jugador en CFTools (BRIEF v2.1 §1).

    Política `self` **estricta**: solo el Steam64 de la sesión, sin alternativas
    (la misma regla que `_inventory_access`). Para cualquier otro hace falta
    `players.view`. `comment` y `ban_id` son notas internas: cada uno con su
    permiso (`whitelist.manage`/`priority.manage` y `players.ban`), y el motivo
    del ban se le enseña también al propio jugador.
    """
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    server = _server_or_404(request, server_id)
    own = str(principal.steam64 or "").strip()
    is_own = bool(own) and steam64 == own
    if not is_own and not principal.has("players.view"):
        raise HTTPException(403, "permiso requerido: players.view")

    central = _central(request)
    client = central.cftools
    api_id = _cftools_api(server)
    ban_configured = client.knows_banlist()
    # `unconfigured` no es un fallo: es un panel sin `banlist_id` (BRIEF §5).
    # `unknown` queda solo para cuando CFTools no permitió saberlo.
    empty_status: dict[str, Any] = {
        "ban": "unknown" if ban_configured else "unconfigured",
        "whitelist": None,
        "priority": None,
    }
    if not client.knows_server(api_id):
        return JSONResponse(
            {
                "configured": False,
                "cftools_id": None,
                "stats": None,
                "status": None,
                "detail": CFTOOLS_NOT_CONFIGURED,
            }
        )

    try:
        cftools_id = await _in_thread(client.lookup, steam64)
    except CftoolsError as exc:
        if exc.status_code == 404:
            # CFTools no conoce la cuenta: se dice en `detail`, sin error 500.
            return JSONResponse(
                {
                    "configured": True,
                    "cftools_id": None,
                    "stats": None,
                    "status": empty_status,
                    "detail": exc.detail,
                }
            )
        raise _cftools_http(exc) from None

    failures: list[str] = []
    stats: dict[str, Any] | None = None
    try:
        stats = await _in_thread(client.player_stats, api_id, cftools_id)
    except CftoolsError as exc:
        _raise_if_waiting(exc)
        failures.append(exc.detail)

    ban: Any = "unknown" if ban_configured else "unconfigured"
    if ban_configured:
        try:
            rows, truncated = await _in_thread(
                client.list_bans, client.config.banlist_id, cftools_id
            )
            ban = _ban_for(
                rows,
                cftools_id,
                show_id=not is_own and principal.has("players.ban"),
            )
            if ban is None and truncated:
                # La lista se cortó por el tope de entradas y el ban podría
                # estar más allá: no se dice «no baneado» (revisión P1-1).
                ban = "unknown"
        except CftoolsError as exc:
            _raise_if_waiting(exc)
            # No se dice «no baneado» cuando no se sabe (BRIEF §1).
            failures.append(exc.detail)

    whitelist: dict[str, Any] | None = None
    priority: dict[str, Any] | None = None
    try:
        entries, _truncated = await _in_thread(client.list_whitelist, api_id)
        whitelist = _entry_status(
            entries,
            cftools_id,
            show_comment=not is_own and principal.has("whitelist.manage"),
        )
    except CftoolsError as exc:
        _raise_if_waiting(exc)
        failures.append(exc.detail)
    try:
        entries, _truncated = await _in_thread(client.list_priority, api_id)
        priority = _entry_status(
            entries,
            cftools_id,
            show_comment=not is_own and principal.has("priority.manage"),
        )
    except CftoolsError as exc:
        _raise_if_waiting(exc)
        failures.append(exc.detail)

    return JSONResponse(
        {
            "configured": True,
            "cftools_id": cftools_id,
            "stats": stats,
            "status": {"ban": ban, "whitelist": whitelist, "priority": priority},
            "detail": "; ".join(dict.fromkeys(failures)) or None,
        }
    )


# -- 2. ranking --------------------------------------------------------------


def _ranking_session(principal: Principal) -> None:
    """El ranking lo ve cualquier sesión con Steam64 o la de emergencia."""
    if str(principal.steam64 or "").strip():
        return
    if principal.kind == "emergency":
        return
    raise HTTPException(403, "esta sesión no tiene Steam64")


@router.get("/api/servers/{server_id}/leaderboard")
async def api_server_leaderboard(
    server_id: str,
    request: Request,
    stat: str = "kills",
    order: str = "-1",
    limit: str = "25",
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Ranking del servidor por CFTools: sin `cftools_id` ni Steam64 de nadie.

    Parámetros de lista cerrada; `limit` entre 1 y 100; cualquier otra cosa es
    400. Caché de 5 min por `(servidor, stat, order, limit)` en el cliente.
    """
    _ranking_session(principal)
    server = _server_or_404(request, server_id)
    if stat not in LEADERBOARD_STATS:
        raise HTTPException(
            400, f"stat inválido (usa {', '.join(LEADERBOARD_STATS)})"
        )
    try:
        order_value = int(str(order))
    except (TypeError, ValueError):
        raise HTTPException(400, "order debe ser 1 o -1") from None
    if order_value not in (1, -1):
        raise HTTPException(400, "order debe ser 1 o -1")
    try:
        limit_value = int(str(limit))
    except (TypeError, ValueError):
        raise HTTPException(400, "limit debe estar entre 1 y 100") from None
    if not 1 <= limit_value <= 100:
        raise HTTPException(400, "limit debe estar entre 1 y 100")

    client = _central(request).cftools
    api_id = _cftools_api(server)
    if not client.knows_server(api_id):
        return JSONResponse(
            {"configured": False, "stat": stat, "rows": [], "cached_at": None}
        )
    try:
        rows, cached_at = await _in_thread(
            client.leaderboard, api_id, stat, order_value, limit_value
        )
    except CftoolsError as exc:
        raise _cftools_http(exc) from None
    return JSONResponse(
        {"configured": True, "stat": stat, "rows": rows, "cached_at": cached_at}
    )


# -- 3. información del servidor ---------------------------------------------


@router.get("/api/servers/{server_id}/cftools/info")
async def api_server_cftools_info(
    server_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """`uptime`, `gametime` y próximo reinicio (caché de 60 s, BRIEF §3)."""
    server = _server_or_404(request, server_id)
    client = _central(request).cftools
    api_id = _cftools_api(server)
    if not client.knows_server(api_id):
        return JSONResponse(
            {
                "configured": False,
                "uptime_s": None,
                "gametime": None,
                "next_restart_utc": None,
            }
        )
    try:
        info = await _in_thread(client.server_info, api_id)
    except CftoolsError as exc:
        raise _cftools_http(exc) from None
    return JSONResponse({"configured": True, **info})


# -- 4. whitelist y cola de prioridad ---------------------------------------


def _list_entries(central: Any, client: Any, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entradas con `steam64`/`name` solo si el panel ya los conoce (BRIEF §4)."""
    names_by_id = _known_names(central)
    out: list[dict[str, Any]] = []
    for entry in entries:
        cftools_id = str(entry.get("cftools_id") or "")
        steam64 = client.steam64_of(cftools_id)
        out.append(
            {
                "steam64": steam64 or None,
                "cftools_id": cftools_id,
                "name": (names_by_id.get(steam64) or None) if steam64 else None,
                "comment": str(entry.get("comment") or ""),
                "expires_at": entry.get("expires_at"),
                "created_at": entry.get("created_at"),
                "from_api": entry.get("from_api") is True,
            }
        )
    return out


async def _list_response(request: Request, server_id: str, kind: str) -> JSONResponse:
    """Lista de admins del servidor, con caché de 60 s en el cliente."""
    server = _server_or_404(request, server_id)
    central = _central(request)
    client = central.cftools
    api_id = _cftools_api(server)
    if not client.knows_server(api_id):
        return JSONResponse({"configured": False, "entries": [], "truncated": False})
    try:
        entries, truncated = await _in_thread(
            getattr(client, LIST_KINDS[kind]["get"]), api_id
        )
    except CftoolsError as exc:
        raise _cftools_http(exc) from None
    return JSONResponse(
        {
            "configured": True,
            "entries": _list_entries(central, client, entries),
            "truncated": bool(truncated),
        }
    )


async def _list_add(
    request: Request, principal: Principal, server_id: str, kind: str, body: dict[str, Any]
) -> Response:
    """Alta en una lista de CFTools: validación, escritura y auditoría."""
    steam64 = str(body.get("steam64") or "").strip()
    if not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 inválido")
    comment = body.get("comment")
    if comment is None:
        comment = ""
    if not isinstance(comment, str):
        # Una lista o un objeto no son una nota: 400, no `str(...)` (P3).
        raise HTTPException(400, "comment debe ser texto")
    comment = comment.strip()
    if not 1 <= len(comment) <= 256:
        raise HTTPException(400, "comment debe tener de 1 a 256 caracteres")
    expires_at = _future_expiry(body.get("expires_at"), request)

    server = _server_or_404(request, server_id)
    client = _central(request).cftools
    api_id = _cftools_api(server)
    if not client.knows_server(api_id):
        raise HTTPException(503, CFTOOLS_NOT_CONFIGURED)
    action = f"cftools_{kind}_add"
    try:
        cftools_id = await _in_thread(client.lookup, steam64)
        await _in_thread(
            getattr(client, LIST_KINDS[kind]["add"]), api_id, cftools_id, expires_at, comment
        )
    except CftoolsError as exc:
        _cftools_audit(
            request,
            principal,
            action,
            server_id=server.id,
            target=steam64,
            result="failed",
            detail=exc.detail,
        )
        raise _cftools_http(exc) from None
    _cftools_audit(
        request, principal, action, server_id=server.id, target=steam64, detail=f"via=cftools"
    )
    return Response(status_code=204)


async def _list_remove(
    request: Request, principal: Principal, server_id: str, kind: str, steam64: str
) -> Response:
    """Baja de una lista de CFTools: validación, escritura y auditoría.

    `steam64` admite también el `cftools_id` de la entrada (24 hex): CFTools no
    devuelve el Steam64 en sus listas, así que sin esto las entradas que el
    panel no conoce no se podrían quitar.
    """
    by_cftools_id = bool(CFTOOLS_ID_RE.fullmatch(steam64))
    if not by_cftools_id and not STEAM64_RE.fullmatch(steam64):
        raise HTTPException(400, "Steam64 o ID de CFTools inválido")
    server = _server_or_404(request, server_id)
    client = _central(request).cftools
    api_id = _cftools_api(server)
    if not client.knows_server(api_id):
        raise HTTPException(503, CFTOOLS_NOT_CONFIGURED)
    action = f"cftools_{kind}_remove"
    try:
        cftools_id = steam64 if by_cftools_id else await _in_thread(client.lookup, steam64)
        await _in_thread(
            getattr(client, LIST_KINDS[kind]["remove"]), api_id, cftools_id
        )
    except CftoolsError as exc:
        _cftools_audit(
            request,
            principal,
            action,
            server_id=server.id,
            target=steam64,
            result="failed",
            detail=exc.detail,
        )
        raise _cftools_http(exc) from None
    _cftools_audit(
        request, principal, action, server_id=server.id, target=steam64, detail="via=cftools"
    )
    return Response(status_code=204)


def _write_audit_extra(*, via: str, fallback_reason: str = "") -> str:
    """`detail` de auditoría del baneo: con `via` y, si cayó al agente, el motivo."""
    text = f"via={via}"
    if fallback_reason:
        text = f"{text} fallback_reason={fallback_reason}"
    return text


def _ban_minutes(value: Any) -> int:
    """`minutes` del cuerpo normalizado **una sola vez** a `0..MAX_BAN_MINUTES`.

    `None` (o una cadena vacía) y `0` son ban permanente, que en todo el panel
    es `0`; una cadena numérica de formulario (`"30"`) es su entero. Cualquier
    otra cosa es 400 **antes** de tocar CFTools o el agente (revisión de Neon,
    P1-2).
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0
    if isinstance(value, bool):
        raise HTTPException(400, f"minutes debe ser un entero entre 0 y {MAX_BAN_MINUTES}")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        # Solo dígitos ASCII y cortos: un número de 5000 cifras no llega a `int`.
        if not (text.isascii() and text.isdigit() and len(text) <= 12):
            raise HTTPException(
                400, f"minutes debe ser un entero entre 0 y {MAX_BAN_MINUTES}"
            )
        number = int(text)
    else:
        raise HTTPException(400, f"minutes debe ser un entero entre 0 y {MAX_BAN_MINUTES}")
    if not 0 <= number <= MAX_BAN_MINUTES:
        raise HTTPException(400, f"minutes debe ser un entero entre 0 y {MAX_BAN_MINUTES}")
    return number


def _ban_expiry(minutes: int, request: Request) -> str | None:
    """`minutes` ya normalizado como `expires_at` ISO; `0` = permanente."""
    if minutes <= 0:
        return None
    return snapshot_iso(float(now(request)) + float(minutes) * 60.0)


@router.get("/api/servers/{server_id}/whitelist")
async def api_server_whitelist(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("whitelist.manage")),
) -> JSONResponse:
    """Whitelist del servidor en CFTools (`whitelist.manage`)."""
    return await _list_response(request, server_id, "whitelist")


@router.post("/api/servers/{server_id}/whitelist")
async def api_server_whitelist_add(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("whitelist.manage")),
) -> Response:
    require_csrf(request)
    body = await form_or_json(request)
    return await _list_add(request, principal, server_id, "whitelist", body)


@router.delete("/api/servers/{server_id}/whitelist/{steam64}")
async def api_server_whitelist_remove(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("whitelist.manage")),
) -> Response:
    require_csrf(request)
    return await _list_remove(request, principal, server_id, "whitelist", steam64)


@router.get("/api/servers/{server_id}/priority")
async def api_server_priority(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("priority.manage")),
) -> JSONResponse:
    """Cola de prioridad del servidor en CFTools (`priority.manage`)."""
    return await _list_response(request, server_id, "priority")


@router.post("/api/servers/{server_id}/priority")
async def api_server_priority_add(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("priority.manage")),
) -> Response:
    require_csrf(request)
    body = await form_or_json(request)
    return await _list_add(request, principal, server_id, "priority", body)


@router.delete("/api/servers/{server_id}/priority/{steam64}")
async def api_server_priority_remove(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("priority.manage")),
) -> Response:
    require_csrf(request)
    return await _list_remove(request, principal, server_id, "priority", steam64)


# -- 5. baneos: piezas compartidas ------------------------------------------
# Las rutas `GET /api/cftools/bans` y `DELETE /api/cftools/bans/{ban_id}` se
# registran **arriba**, antes de `GET /api/cftools/{steam64}` (si no, «bans»
# entraría por el parámetro de ruta del perfil).


def _public_ban(row: dict[str, Any]) -> dict[str, Any]:
    """Ban público del contrato: sin el `identifier` interno."""
    return {
        "ban_id": row.get("ban_id"),
        "reason": row.get("reason"),
        "expires_at": row.get("expires_at"),
        "created_at": row.get("created_at"),
        "active": row.get("active") is True,
    }


# -- mapa --------------------------------------------------------------------


@router.get("/api/servers/{server_id}/map")
async def api_server_map(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("map.view")),
) -> JSONResponse:
    server = _server_or_404(request, server_id)
    central = _central(request)
    snap = central.store.latest(server.id)
    if snap is None:
        raise HTTPException(404, "sin datos de mapa")
    doc = snap.get("map")
    if not isinstance(doc, dict) or not doc:
        raise HTTPException(404, "sin datos de mapa")
    # La imagen la sirve el central: `has_image` no es lo que ve el agente en su
    # máquina, sino si `[central.maps]` tiene imagen para este servidor.
    doc = dict(doc)
    doc["has_image"] = central.spec.map_image(server.map) is not None
    return JSONResponse(doc)


@router.get("/api/servers/{server_id}/map/image")
async def api_server_map_image(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("map.view")),
) -> Response:
    """Imagen del mapa del servidor según `[[servers]] map` y `[central.maps]`."""
    server = _server_or_404(request, server_id)
    target = _central(request).spec.map_image(server.map)
    if target is None:
        raise HTTPException(404, "no hay imagen de mapa configurada")
    path, media_type = target
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise HTTPException(404, f"no se puede leer la imagen del mapa: {exc}") from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


# -- eventos del servidor ----------------------------------------------------


@router.get("/api/servers/{server_id}/server-events")
async def api_server_events(
    server_id: str,
    request: Request,
    since: float | None = None,
    limit: int = 200,
    category: str | None = None,
    principal: Principal = Depends(require_perm("map.view")),
) -> JSONResponse:
    server = _server_or_404(request, server_id)
    selected = (category or "").strip().lower() or None
    if selected is not None and selected not in CATEGORIES:
        return JSONResponse(
            {
                "ok": False,
                "error": f"categoría desconocida: {selected!r} "
                f"(usa {', '.join(CATEGORIES)})",
            },
            status_code=400,
        )
    if limit < 0:
        return JSONResponse({"ok": False, "error": "limit no puede ser negativo"}, status_code=400)
    body = _central(request).store.events(
        server.id, since=since, limit=limit, category=selected
    )
    return JSONResponse(body)


# -- incidencias del servidor ------------------------------------------------


def _central_incident_rows(request: Request, server_id: str, state: str, severity: str | None):
    central = _central(request)
    rows = central.store.central_incidents(server_id)
    out = []
    for row in rows:
        if state == "open" and row.get("state") not in ("open", "seen"):
            continue
        if state == "seen" and row.get("state") != "seen":
            continue
        if state == "closed" and row.get("state") != "closed":
            continue
        if severity is not None and str(row.get("severity") or "") != severity:
            continue
        out.append(row)
    return out


@router.get("/api/servers/{server_id}/incidents")
async def api_server_incidents(
    server_id: str,
    request: Request,
    state: str = "open",
    severity: str | None = None,
    limit: int = 200,
    principal: Principal = Depends(require_perm("incidents.view")),
) -> JSONResponse:
    """Bandeja del servidor: incidencias del agente + las propias del central.

    Las incidencias del agente vienen abiertas por definición (el agente
    publica su conjunto abierto en cada foto). Las del central (la regla
    `panel_while_playing`) se filtran y proyectan como en 1.x.
    """
    server = _server_or_404(request, server_id)
    cfg = get_config(request)
    selected = (state or "open").strip().lower()
    if selected not in INCIDENT_STATES:
        return JSONResponse(
            {"ok": False, "error": f"state inválido: {selected!r} (usa {', '.join(INCIDENT_STATES)})"},
            status_code=400,
        )
    sev = (severity or "").strip().lower() or None
    if sev is not None and sev not in INCIDENT_SEVERITIES:
        return JSONResponse(
            {
                "ok": False,
                "error": f"severity inválida: {sev!r} (usa {', '.join(INCIDENT_SEVERITIES)})",
            },
            status_code=400,
        )
    size = max(0, min(int(limit), 1000))

    from .. import incidents as incidents_mod  # import perezoso: módulo del motor

    central = _central(request)
    items: list[dict[str, Any]] = []
    if selected in ("open", "all"):
        for item in central.store.agent_incidents(server.id):
            if sev is not None and str(item.get("severity") or "") != sev:
                continue
            items.append(item)
    for row in _central_incident_rows(request, server.id, selected, sev):
        item = incidents_mod.project(row, principal, db=cfg.db_path)
        item["server_id"] = row.get("server_id")
        item["source"] = "central"
        items.append(item)
    items = items[:size]
    return JSONResponse(
        {
            "server_id": server.id,
            "incidents": items,
            "count": len(items),
            "counts": central.store.incident_counts(server.id),
        }
    )


# -- órdenes ----------------------------------------------------------------


def _issued_by(principal: Principal) -> str:
    return principal.steam64 or (principal.kind or "")


def _audit_order(
    request: Request,
    principal: Principal,
    server_id: str,
    kind: str,
    args,
    cid: str,
    *,
    extra: str = "",
):
    """Auditoría de la emisión de una orden, con el servidor que la recibe."""
    cfg = get_config(request)
    target = str(args.get("steam64") or args.get("guid") or "")
    detail = f"command_id={cid}"
    if extra:
        detail = f"{detail} {extra}"
    audit.log_v3(
        cfg.db_path,
        kind,
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target=target,
        result="queued",
        detail=detail,
        server_id=server_id,
        at=now(request),
    )


async def _run_command(
    request: Request,
    server_id: str,
    kind: str,
    args: dict[str, Any],
    principal: Principal,
    *,
    audit_extra: str = "",
) -> JSONResponse:
    """Encuela una orden y espera su resultado hasta `command_wait_seconds`.

    Si vence, la respuesta es **202** con `{"command_id": …}`: la orden sigue en
    la cola y el cliente puede consultar `GET …/commands/{cid}`.
    """
    # BRIEF v2.1 §1: las órdenes `fs_*` solo las encola NexoBot, por código.
    # La API de usuarios no puede pedirlas, aunque el `kind` llegase por error.
    if kind in BOT_ONLY_KINDS:
        raise HTTPException(400, "las órdenes fs_* solo las emite NexoBot")
    central = _central(request)
    try:
        command = central.commands.submit(server_id, kind, args, issued_by=_issued_by(principal))
    except InvalidCommand as exc:
        raise HTTPException(400, str(exc)) from None
    if kind in ("kick", "ban", "unban"):
        _audit_order(
            request, principal, server_id, kind, command.args, command.id, extra=audit_extra
        )

    state = await asyncio.to_thread(
        central.commands.wait_result, command.id, central.spec.command_wait_seconds
    )
    if state is None:
        return JSONResponse({"command_id": command.id}, status_code=202)
    result = state.get("result") or {}
    return JSONResponse(
        {
            "ok": bool(result.get("ok")),
            "command_id": command.id,
            "status": state.get("status"),
            "detail": result.get("detail", ""),
            "data": result.get("data", {}),
        }
    )


def _bans_payload(state: dict[str, Any]) -> dict[str, Any]:
    """Desenvuelve el resultado de `bans_list` a la forma de `GET /api/bans`."""
    result = state.get("result") or {}
    if not result.get("ok"):
        return {"ok": False, "error": result.get("detail") or "el agente rechazó la orden"}
    data = result.get("data") or {}
    bans = data.get("bans") if isinstance(data, dict) else None
    if isinstance(bans, dict):
        return {"ok": True, **bans}
    if isinstance(bans, list):
        return {"ok": True, "guid_bans": bans, "ip_bans": []}
    if isinstance(data, dict) and ("guid_bans" in data or "ip_bans" in data):
        return {"ok": True, **data}
    return {"ok": True}


@router.get("/api/servers/{server_id}/bans")
async def api_server_bans(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.ban")),
) -> JSONResponse:
    """Bans del servidor por la orden `bans_list` (el central no habla RCon)."""
    server = _server_or_404(request, server_id)
    central = _central(request)
    try:
        command = central.commands.submit(
            server.id, "bans_list", {}, issued_by=_issued_by(principal)
        )
    except InvalidCommand as exc:  # pragma: no cover - args fijos
        raise HTTPException(400, str(exc)) from None
    state = await asyncio.to_thread(
        central.commands.wait_result, command.id, central.spec.command_wait_seconds
    )
    if state is None:
        return JSONResponse({"command_id": command.id}, status_code=202)
    return JSONResponse(_bans_payload(state))


@router.post("/api/servers/{server_id}/players/{steam64}/kick")
async def api_server_kick(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.kick")),
) -> JSONResponse:
    _server_or_404(request, server_id)
    require_csrf(request)
    body = await form_or_json(request)
    reason = body.get("reason")
    return await _run_command(
        request,
        server_id,
        "kick",
        {"steam64": steam64, "reason": "" if reason is None else str(reason)},
        principal,
    )


async def _ban_via_cftools(
    request: Request,
    principal: Principal,
    server: Any,
    client: Any,
    steam64: str,
    minutes: int,
    reason: str,
) -> tuple[JSONResponse | None, str]:
    """Baneo por la banlist de CFTools (BRIEF §5).

    Devuelve `(respuesta, "")` si CFTools lo hizo; `(None, motivo)` si hay que
    caer al agente (red, 5xx, plazo, o cuenta que CFTools no conoce); y lanza
    502 cuando CFTools lo rechaza con un 4xx, que **no** cae al agente.

    Un 404 del `lookup` no se da por bueno a la primera: la caché recuerda un
    «no lo conoce» una hora, así que se repite **sin caché** una vez. Solo si
    sigue en 404 se banea en local, con el motivo en `fallback_reason`.
    """
    expires_at = _ban_expiry(minutes, request)
    try:
        cftools_id = await _in_thread(client.lookup, steam64)
    except CftoolsError as exc:
        if exc.status_code != 404:
            if exc.retryable:
                return None, exc.detail
            _ban_failed_audit(request, principal, server, steam64, exc)
            raise _cftools_http(exc) from None
        try:
            # Sin caché: un 404 de hace una hora no deja el ban solo en local.
            cftools_id = await asyncio.to_thread(client.lookup, steam64, refresh=True)
        except CftoolsError as again:
            if again.status_code == 404 or again.retryable:
                return None, again.detail
            _ban_failed_audit(request, principal, server, steam64, again)
            raise _cftools_http(again) from None
    try:
        await _in_thread(
            client.add_ban, client.config.banlist_id, cftools_id, expires_at, reason
        )
    except CftoolsError as exc:
        if exc.retryable:
            return None, exc.detail
        # Auditoría del rechazo: `_list_add` y `_list_remove` ya la dejan (P2).
        _ban_failed_audit(request, principal, server, steam64, exc)
        raise _cftools_http(exc) from None
    _cftools_audit(
        request, principal, "ban", server_id=server.id, target=steam64, detail="via=cftools"
    )
    return JSONResponse({"ok": True, "via": "cftools"}), ""


def _ban_failed_audit(
    request: Request,
    principal: Principal,
    server: Any,
    steam64: str,
    exc: CftoolsError,
) -> None:
    """Fila `failed` del intento de baneo que CFTools rechazó (revisión P2)."""
    _cftools_audit(
        request,
        principal,
        "ban",
        server_id=server.id,
        target=steam64,
        result="failed",
        detail=exc.detail,
    )


@router.post("/api/servers/{server_id}/players/{steam64}/ban")
async def api_server_ban(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.ban")),
) -> JSONResponse:
    """Baneo: NexoBans manda, el agente es el respaldo (BRIEF v2.1 §5).

    Con `banlist_id` y el servidor en CFTools, primero la banlist (expulsa en el
    juego); si CFTools falla por red/5xx/plazo se usa el camino del agente y se
    añade `fallback_reason`. Un 4xx de CFTools es 502 y **no** cae al agente.
    Sin `banlist_id` todo sigue como hoy, con `minutes` ya normalizado.

    `minutes` se normaliza **una sola vez** (P1-2): `None`/`0` son permanente y
    el agente recibe siempre el entero, así que un ban permanente tampoco se
    pierde al caer al agente.
    """
    server = _server_or_404(request, server_id)
    require_csrf(request)
    body = await form_or_json(request)
    reason = "" if body.get("reason") is None else str(body.get("reason"))
    minutes = _ban_minutes(body.get("minutes"))
    args = {"steam64": steam64, "minutes": minutes, "reason": reason}

    client = _central(request).cftools
    if STEAM64_RE.fullmatch(steam64) and client.knows_banlist() and _cftools_api(server):
        answer, fallback_reason = await _ban_via_cftools(
            request, principal, server, client, steam64, minutes, reason
        )
        if answer is not None:
            return answer
        response = await _run_command(
            request,
            server.id,
            "ban",
            args,
            principal,
            audit_extra=_write_audit_extra(via="agent", fallback_reason=fallback_reason),
        )
        payload = json.loads(bytes(response.body).decode("utf-8") or "{}")
        payload["via"] = "agent"
        payload["fallback_reason"] = fallback_reason
        return JSONResponse(payload, status_code=response.status_code)

    return await _run_command(request, server.id, "ban", args, principal)


@router.post("/api/servers/{server_id}/bans/guid/{guid}/remove")
async def api_server_unban(
    server_id: str,
    guid: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.ban")),
) -> JSONResponse:
    _server_or_404(request, server_id)
    require_csrf(request)
    return await _run_command(request, server_id, "unban", {"guid": guid}, principal)


def _command_without_positions(command: dict[str, Any]) -> dict[str, Any]:
    """Copia de la orden con la `data` de su resultado sin posiciones.

    `scrub_positions` quita `pos`/`position` a cualquier profundidad: es la
    proyección única de la foto (revisión de Neon, P1 #2).
    """
    clean = dict(command)
    result = clean.get("result")
    if isinstance(result, dict):
        result = dict(result)
        data = result.get("data")
        result["data"] = scrub_positions(data) if isinstance(data, dict) else data
        clean["result"] = result
    return clean


@router.get("/api/servers/{server_id}/commands/{command_id}")
async def api_server_command(
    server_id: str,
    command_id: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Estado de una orden emitida por este central y este servidor.

    Solo la ve quien podría haberla emitido (su `issued_by` es esta sesión) o
    quien tiene el permiso de su tipo (`command_perm`): el estado de una orden
    no es un dato público, y su resultado puede llevar la foto de un jugador
    (revisión de Neon, P1 #2). Con `inventory.view` y sin `map.view`, la foto
    de un tercero se sirve sin posiciones.
    """
    _server_or_404(request, server_id)
    central = _central(request)
    command = central.commands.get(command_id)
    if command is None or command.get("server_id") != server_id:
        raise HTTPException(404, "orden desconocida")
    # Defensa en profundidad: las órdenes `fs_*` son solo de NexoBot y su
    # resultado (contenido de ficheros del servidor) no se sirve por aquí.
    kind = str(command.get("kind") or "")
    if kind in BOT_ONLY_KINDS:
        raise HTTPException(404, "orden desconocida")
    perm = command_perm(kind)
    own = str(principal.steam64 or "").strip()
    author = str(command.get("issued_by") or "")
    target = str((command.get("args") or {}).get("steam64") or "")
    # Sin el permiso, solo la orden de inventario que esta misma sesión pidió
    # sobre su propia cuenta (revisión de Neon, ronda 2, P1 #2): el permiso se
    # mira al leer, así que revocarlo corta también las órdenes ya lanzadas.
    own_inventory = bool(own) and author == own and kind in INVENTORY_KINDS and target == own
    if not principal.has(perm) and not own_inventory:
        raise HTTPException(403, f"permiso requerido: {perm}")
    if kind in INVENTORY_KINDS and not principal.has("map.view"):
        target = str((command.get("args") or {}).get("steam64") or "")
        if target and target != own:
            command = _command_without_positions(command)
    return JSONResponse({"ok": True, "command": command})
