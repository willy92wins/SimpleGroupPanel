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
from .cftools import CftoolsError, profile_url
from .commands import BOT_ONLY_KINDS, INVENTORY_KINDS, InvalidCommand, command_perm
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


def _audit_order(request: Request, principal: Principal, server_id: str, kind: str, args, cid: str):
    """Auditoría de la emisión de una orden, con el servidor que la recibe."""
    cfg = get_config(request)
    target = str(args.get("steam64") or args.get("guid") or "")
    audit.log_v3(
        cfg.db_path,
        kind,
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target=target,
        result="queued",
        detail=f"command_id={cid}",
        server_id=server_id,
        at=now(request),
    )


async def _run_command(
    request: Request,
    server_id: str,
    kind: str,
    args: dict[str, Any],
    principal: Principal,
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
        _audit_order(request, principal, server_id, kind, command.args, command.id)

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


@router.post("/api/servers/{server_id}/players/{steam64}/ban")
async def api_server_ban(
    server_id: str,
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.ban")),
) -> JSONResponse:
    _server_or_404(request, server_id)
    require_csrf(request)
    body = await form_or_json(request)
    return await _run_command(
        request,
        server_id,
        "ban",
        {
            "steam64": steam64,
            "minutes": body.get("minutes"),
            "reason": "" if body.get("reason") is None else str(body.get("reason")),
        },
        principal,
    )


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
