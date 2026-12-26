"""Rutas del chat de administración (BRIEF v2.1 §3).

Solo existen en modo central: en standalone y en el agente `/api/chat/*` es un
404 porque estos routers no se montan (ver `sgpanel/app.py`).

- Todas exigen `chat.use` (el dueño lo tiene siempre).
- Todo `POST` exige CSRF y deja su evento `chat_post` en la auditoría, **sin el
  texto** del mensaje.
- El nombre del autor se congela al escribir con `names.resolve` (DayZ y, si
  no, Steam, y si no el Steam64), tal como pide §2.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .. import audit
from ..deps import (
    Principal,
    form_or_json,
    get_config,
    now,
    require_csrf,
    require_perm,
)
from ..routes.orders import actor_text
from ..turns import ActionRoute
from .chat import CHANNELS, DEFAULT_CHANNEL, MAX_LIMIT, MAX_TEXT_CHARS, mention_ids

router = APIRouter(route_class=ActionRoute)

CHAT_PERM = "chat.use"

#: Mayor entero que SQLite guarda en una columna INTEGER (64 bits con signo).
MAX_CHAT_ID = 2**63 - 1


def _valid_channel(value: Any) -> str:
    """Canal de la petición: ausente = `admins`; cualquier otro valor = 400."""
    if value is None:
        return DEFAULT_CHANNEL
    if isinstance(value, str) and value in CHANNELS:
        return value
    raise HTTPException(400, "canal inválido (admins o nexobot)")


def _chat_id(value: Any, label: str) -> int:
    """Id de mensaje: entero ASCII de `0` a `MAX_CHAT_ID`; si no, 400.

    `str.isdigit()` acepta superíndices (`²`) y `int()` revienta con un
    `ValueError` (500); un entero de más de 64 bits revienta en SQLite con
    `OverflowError` (500). Los dos casos son un 400 del cliente (BRIEF §A11),
    así que la longitud se acota **antes** de `int()`: los ceros a la izquierda
    no cuentan.
    """
    if isinstance(value, str):
        text = value.strip()
        if not (text.isascii() and text.isdigit()):
            raise HTTPException(400, f"{label} inválido (entero >= 0)")
        digits = text.lstrip("0") or "0"
        if len(digits) > 19:  # 2**63 - 1 tiene 19 dígitos
            raise HTTPException(400, f"{label} fuera del rango de 64 bits")
        value = int(digits)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise HTTPException(400, f"{label} inválido (entero >= 0)")
    if value > MAX_CHAT_ID:
        raise HTTPException(400, f"{label} fuera del rango de 64 bits")
    return int(value)


def _central(request: Request) -> Any:
    return request.app.state.central


def _account(principal: Principal) -> str:
    """Id del autor: el Steam64; en modo password, `password`."""
    return principal.steam64 or principal.kind or "password"


def _pairs(participants: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(str(item["id"]), str(item["name"])) for item in participants]


@router.get("/api/chat/messages")
def api_chat_messages(
    request: Request,
    principal: Principal = Depends(require_perm(CHAT_PERM)),
    after_id: str | None = Query(None),
    before_id: str | None = Query(None),
    limit: int = Query(50),
    channel: str | None = Query(None),
) -> JSONResponse:
    """Página de mensajes del canal en orden ascendente (`after_id` sondeo, `before_id` historial)."""
    size = max(1, min(int(limit), MAX_LIMIT))
    canal = _valid_channel(channel)
    # Se validan como texto: un `²` o un entero de más de 64 bits es un 400 del
    # cliente, no un 500 del servidor (BRIEF §A11).
    after = None if after_id is None else _chat_id(after_id, "after_id")
    before = None if before_id is None else _chat_id(before_id, "before_id")
    central = _central(request)
    messages, has_more = central.chat.messages(
        after_id=after, before_id=before, limit=size, channel=canal
    )
    return JSONResponse(
        {
            "messages": messages,
            "has_more": has_more,
            "bot_busy": central.nexobot.busy,
            "bot_phase": central.nexobot.phase,
            "bot_tool": central.nexobot.tool,
        }
    )


@router.get("/api/chat/search")
def api_chat_search(
    request: Request,
    principal: Principal = Depends(require_perm(CHAT_PERM)),
    q: str = Query(""),
    channel: str | None = Query(None),
    before_id: str | None = Query(None),
    limit: int = Query(20),
) -> JSONResponse:
    """Busca en lo escrito y en quién lo escribió, de lo más nuevo a lo más viejo. Sin `channel`, en todo el chat."""
    query = q.strip()
    if not query:
        raise HTTPException(400, "escribe lo que quieres buscar")
    if len(query) > MAX_TEXT_CHARS:
        raise HTTPException(400, f"la búsqueda supera {MAX_TEXT_CHARS} caracteres")
    before = None if before_id is None else _chat_id(before_id, "before_id")
    central = _central(request)
    if channel is not None:
        channels = (_valid_channel(channel),)
    else:
        channels = CHANNELS if central.nexobot.enabled else (DEFAULT_CHANNEL,)
    results, has_more = central.chat.search(query, channels=channels, before_id=before, limit=limit)
    return JSONResponse({"results": results, "has_more": has_more})


@router.post("/api/chat/messages")
def api_chat_send(
    request: Request,
    principal: Principal = Depends(require_perm(CHAT_PERM)),
) -> JSONResponse:
    """Publica un mensaje (1–2000 caracteres tras quitar espacios; 20/minuto)."""
    require_csrf(request)
    central = _central(request)
    body = form_or_json(request)
    canal = _valid_channel(body.get("channel"))
    raw = body.get("text")
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        raise HTTPException(400, "el texto está vacío")
    if len(text) > MAX_TEXT_CHARS:
        raise HTTPException(400, f"el texto supera {MAX_TEXT_CHARS} caracteres")

    account = _account(principal)
    moment = now(request)
    if not central.chat.allow(account, moment):
        raise HTTPException(429, "demasiados mensajes (20 por minuto)")
    participants = central.chat_participants()
    mentions = mention_ids(text, _pairs(participants))
    known = {str(item["id"]): str(item["name"]) for item in participants}
    message = central.chat.add(
        author=account,
        author_name=known.get(account) or principal.name or account,
        text=text,
        mentions=mentions,
        channel=canal,
    )
    # Auditoría sin el texto: solo que se publicó, qué mensaje y en qué canal.
    audit.log_v3(
        get_config(request).db_path,
        "chat_post",
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        result="ok",
        detail=f"chat_message_id={message['id']} channel={canal}",
        at=moment,
    )
    central.nexobot.on_message(message)
    return JSONResponse({"message": message})


@router.get("/api/chat/participants")
def api_chat_participants(
    request: Request,
    principal: Principal = Depends(require_perm(CHAT_PERM)),
) -> JSONResponse:
    """Cuentas con `chat.use`, más los dueños, más NexoBot si está activado."""
    return JSONResponse({"participants": _central(request).chat_participants()})


@router.get("/api/chat/unread")
def api_chat_unread(
    request: Request,
    principal: Principal = Depends(require_perm(CHAT_PERM)),
) -> JSONResponse:
    """Menciones sin leer, última lectura, último mensaje y no leídos por canal."""
    return JSONResponse(_central(request).chat.unread_mentions(_account(principal)))


@router.post("/api/chat/read")
def api_chat_read(
    request: Request,
    principal: Principal = Depends(require_perm(CHAT_PERM)),
) -> JSONResponse:
    """Marca hasta `last_id` en el canal (por defecto `admins`); solo avanza."""
    require_csrf(request)
    body = form_or_json(request)
    canal = _valid_channel(body.get("channel"))
    value = _chat_id(body.get("last_id"), "last_id")
    central = _central(request)
    # Nunca por delante del último mensaje del canal: si no, una cuenta se
    # perdería menciones futuras.
    central.chat.mark_read(
        _account(principal),
        min(value, central.chat.latest_id(channel=canal)),
        channel=canal,
    )
    return JSONResponse({"ok": True})
