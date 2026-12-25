"""Rutas de Chatty (PLAN-FINAL §4, contrato de PLAN-BASE §5).

Solo existen en modo central. Todas exigen sesión y permiso:

- `chatty.view`: canales, presentes, eventos, coincidencias y descarga;
- `chatty.manage`: añadir/quitar canales, cambiar su cuenta y las cuentas de
  Twitch (device flow).

Lo que escribe exige CSRF y deja su evento en la auditoría `log_v3`. **Ningún
token, refresh token ni `device_code` sale en una respuesta**: las cuentas se
sirven con `ChattyAccounts._public` (nunca los blobs cifrados) y el
`device_code` vive solo en memoria del servidor.

Con `[central.chatty] enabled = false` todo da `503 {"ok":false,"error":…}`
salvo `GET /api/chatty/channels`, que responde `enabled:false` para que la vista
lo explique.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any, Iterable, Iterator, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import TypeAdapter
from starlette.concurrency import run_in_threadpool

from .. import audit
from ..config import STEAM64_RE
from ..deps import Principal, form_or_json, get_config, now, require_csrf, require_perm
from ..routes.orders import actor_text
from ..turns import ActionRoute, in_turn, run_in_turn
from .chatty import (
    KINDS,
    MATCH_KINDS,
    MAX_EVENT_PAGE,
    MAX_EVENT_QUERY,
    MAX_FILTER_CHANNELS,
    ChattyError,
    parse_stamp,
)
from .chatty_twitch import TwitchError

router = APIRouter(route_class=ActionRoute)

VIEW_PERM = "chatty.view"
MANAGE_PERM = "chatty.manage"

# Misma validación de enteros que el antiguo Query(int) de coincidencias.
_CHANNEL_ID = TypeAdapter(int)

#: Login de Twitch: `[A-Za-z0-9_]` de 3 a 25 (margen sobre los 4-25 de Twitch).
LOGIN_RE = re.compile(r"^[A-Za-z0-9_]{3,25}$")

DISABLED_ERROR = "Chatty no está activado en panel.toml"

#: Columnas del CSV de descarga (`[EXACT]` del plan).
CSV_COLUMNS = ("at_utc", "channel", "kind", "user_login", "user_name", "text")

#: Caracteres con los que una hoja de cálculo interpretaría una celda como
#: fórmula: los operadores ASCII, sus variantes de ancho completo (U+FF1D «＝»,
#: U+FF0B «＋», U+FF0D «－», U+FF20 «＠») y los de control que también se comen.
FORMULA_PREFIXES = (
    "=",
    "+",
    "-",
    "@",
    "\t",
    "\r",
    "\n",
    "\uff1d",
    "\uff0b",
    "\uff0d",
    "\uff20",
)


def _error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status)


def _central(request: Request) -> Any:
    return request.app.state.central


def _service(request: Request) -> Any:
    return _central(request).chatty


def _store(request: Request) -> Any:
    return _central(request).chatty_store


def _accounts(request: Request) -> Any:
    return _central(request).chatty_accounts


def _enabled(request: Request) -> bool:
    return bool(_service(request).enabled)


def _disabled() -> JSONResponse:
    return _error(DISABLED_ERROR, 503)


def _channel_json(request: Request, channel: dict[str, Any]) -> dict[str, Any]:
    """El canal con el `status` vivo del servicio."""
    status = _service(request).channel_status(int(channel["id"]))
    if status is not None:
        channel = dict(channel)
        channel["status"] = status
    return channel


def _channels_body(request: Request) -> dict[str, Any]:
    service = _service(request)
    channels = [_channel_json(request, item) for item in _store(request).channels()]
    return {
        "enabled": True,
        "capabilities": _accounts(request).capabilities(),
        "max_channels": int(_service(request).config.max_channels),
        "max_filter_channels": MAX_FILTER_CHANNELS,
        "notice": getattr(service, "_notice", ""),
        "channels": channels,
    }


# -- canales -----------------------------------------------------------------


@router.get("/api/chatty/channels")
def api_chatty_channels(
    request: Request,
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Canales seguidos con su estado. Con Chatty apagado: `enabled:false`."""
    if not _enabled(request):
        return JSONResponse({"enabled": False, "channels": []})
    return JSONResponse(_channels_body(request))


@router.post("/api/chatty/channels")
async def api_chatty_add_channel(
    request: Request,
    principal: Principal = Depends(require_perm(MANAGE_PERM)),
) -> JSONResponse:
    """Añade un canal (201) con una cuenta opcional ya comprobada como moderadora."""
    if not _enabled(request):
        return _disabled()
    require_csrf(request)
    body = form_or_json(request)
    raw_login = body.get("login")
    login = str(raw_login).strip().lower() if isinstance(raw_login, str) else ""
    if not LOGIN_RE.fullmatch(login):
        return _error("login inválido: 3-25 caracteres [A-Za-z0-9_]")
    platform = str(body.get("platform") or "twitch").strip().lower() or "twitch"
    if platform != "twitch":
        return _error("plataforma no soportada: solo `twitch`")
    steam64 = str(body.get("streamer_steam64") or "").strip()
    if steam64 and not STEAM64_RE.fullmatch(steam64):
        return _error("streamer_steam64 inválido")
    store = _store(request)
    existing = await run_in_threadpool(store.channel_by_login, login, platform=platform)
    if existing is not None and existing["enabled"]:
        return _error(f"ya se sigue el canal {login}", 409)

    account_id = body.get("account_id")
    role = ""
    broadcaster_id = ""
    if account_id is not None and str(account_id).strip() != "":
        if not _accounts(request).enabled:
            return _error("las cuentas de Twitch están desactivadas", 503)
        try:
            wanted = int(str(account_id))
        except (TypeError, ValueError):
            return _error("account_id inválido")
        row = await run_in_threadpool(_accounts(request).account_row, wanted)
        if row is None:
            return _error("cuenta de Twitch desconocida", 404)
        probe = {
            "id": 0,
            "login": login,
            "broadcaster_id": "",
            "account": {"id": int(row["id"]), "login": str(row["login"]), "role": ""},
        }
        role, broadcaster_id = await run_in_threadpool(
            _accounts(request).channel_role, probe
        )
        if not role:
            return _error(
                f"La cuenta {row['login']} no es moderadora de {login}; "
                "pide al streamer que la haga moderadora o sigue el canal sin cuenta"
            )
        account_id = int(row["id"])
    else:
        account_id = None

    def create() -> dict[str, Any]:
        return store.add_channel(
            login=login,
            platform=platform,
            display_name=login,
            broadcaster_id=broadcaster_id,
            streamer_steam64=steam64,
            added_by=principal.steam64 or principal.kind,
            account_id=account_id,
            account_role=role,
            now=now(request),
        )

    def save() -> JSONResponse:
        limit = int(_service(request).config.max_channels)
        if store.count_enabled() >= limit:
            return _error(f"límite de {limit} canales")
        try:
            if account_id is None:
                channel = create()
            else:
                # La comprobación de moderador esperó a Twitch: la cuenta puede
                # haberse borrado mientras tanto. Bajo el mismo lock que usa
                # `delete_account` se vuelve a leer y, si ya no está, no se asocia
                # una cuenta fantasma al canal (REVIEW-R2, sonda a).
                accounts = _accounts(request)
                with accounts._lock_for(account_id):
                    if accounts.account_row(account_id) is None:
                        return _error(
                            "la cuenta de Twitch se ha borrado mientras se comprobaba", 409
                        )
                    channel = create()
        except ChattyError as exc:
            return _error(exc.detail, exc.status_code)
        _service(request).refresh()
        audit.log_v3(
            get_config(request).db_path,
            "chatty_channel_add",
            steam64=principal.steam64,
            session_id=principal.session_id,
            ip=principal.ip,
            actor=actor_text(principal),
            target=f"chatty:{login}",
            result="ok",
            detail=f"channel={login}",
            at=now(request),
        )
        return JSONResponse({"channel": _channel_json(request, channel)}, status_code=201)

    return await run_in_turn(save)


@router.patch("/api/chatty/channels/{channel_id}")
async def api_chatty_patch_channel(
    channel_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MANAGE_PERM)),
) -> JSONResponse:
    """Cambia la cuenta asociada (con la misma comprobación de moderador) o el Steam64."""
    if not _enabled(request):
        return _disabled()
    require_csrf(request)
    store = _store(request)
    channel = await run_in_threadpool(store.channel, channel_id)
    if channel is None or not channel["enabled"]:
        return _error("canal desconocido", 404)
    body = form_or_json(request)
    role = ""
    broadcaster_id = ""
    account_id: int | None = None
    has_account = "account_id" in body
    if has_account:
        value = body.get("account_id")
        if value is None or str(value).strip() == "":
            account_id = None
        else:
            if not _accounts(request).enabled:
                return _error("las cuentas de Twitch están desactivadas", 503)
            try:
                wanted = int(str(value))
            except (TypeError, ValueError):
                return _error("account_id inválido")
            row = await run_in_threadpool(_accounts(request).account_row, wanted)
            if row is None:
                return _error("cuenta de Twitch desconocida", 404)
            probe = {
                "id": channel_id,
                "login": channel["login"],
                "broadcaster_id": "",
                "account": {"id": int(row["id"]), "login": str(row["login"]), "role": ""},
            }
            role, broadcaster_id = await run_in_threadpool(
                _accounts(request).channel_role, probe
            )
            if not role:
                return _error(
                    f"La cuenta {row['login']} no es moderadora de {channel['login']}; "
                    "pide al streamer que la haga moderadora o sigue el canal sin cuenta"
                )
            account_id = int(row["id"])
    steam64 = body.get("streamer_steam64")
    if steam64 is not None:
        steam64 = str(steam64).strip()
        if steam64 and not STEAM64_RE.fullmatch(steam64):
            return _error("streamer_steam64 inválido")
    changes: dict[str, Any] = {}
    if has_account:
        changes["account_id"] = account_id
        changes["account_role"] = role
    if steam64 is not None:
        changes["streamer_steam64"] = steam64
    if broadcaster_id:
        changes["broadcaster_id"] = broadcaster_id

    def apply() -> dict[str, Any] | None:
        return store.update_channel(channel_id, now=now(request), **changes)

    def save() -> JSONResponse:
        channel = store.channel(channel_id)
        if channel is None or not channel["enabled"]:
            return _error("canal desconocido", 404)  # lo han quitado mientras esto esperaba su turno
        if has_account and account_id is not None:
            # Mismo motivo que en el alta: entre el `channel_role` y la escritura la
            # cuenta puede haberse borrado (REVIEW-R2, sonda a).
            accounts = _accounts(request)
            with accounts._lock_for(int(account_id)):
                if accounts.account_row(int(account_id)) is None:
                    return _error(
                        "la cuenta de Twitch se ha borrado mientras se comprobaba", 409
                    )
                updated = apply()
        else:
            updated = apply()
        _service(request).refresh()
        audit.log_v3(
            get_config(request).db_path,
            "chatty_channel_update",
            steam64=principal.steam64,
            session_id=principal.session_id,
            ip=principal.ip,
            actor=actor_text(principal),
            target=f"chatty:{updated['login']}",
            result="ok",
            detail=f"channel={updated['login']} account={account_id}",
            at=now(request),
        )
        return JSONResponse({"channel": _channel_json(request, updated)})

    return await run_in_turn(save)


@router.delete("/api/chatty/channels/{channel_id}")
def api_chatty_remove_channel(
    channel_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MANAGE_PERM)),
) -> JSONResponse:
    """Deja de seguir el canal; sus datos se quedan hasta la retención."""
    if not _enabled(request):
        return _disabled()
    require_csrf(request)
    store = _store(request)
    channel = store.channel(channel_id)
    if channel is None or not channel["enabled"]:
        return _error("canal desconocido", 404)
    store.remove_channel(channel_id, now=now(request))
    _service(request).refresh()
    audit.log_v3(
        get_config(request).db_path,
        "chatty_channel_remove",
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target=f"chatty:{channel['login']}",
        result="ok",
        detail=f"channel={channel['login']}",
        at=now(request),
    )
    return JSONResponse({"ok": True})


def _parse_channels(
    request: Request, channel: list[str] | None, *, source: Literal["events", "present", "matches"]
) -> tuple[list[int], JSONResponse | None]:
    """Admite parámetros repetidos y comas. Conserva los errores de cada ruta."""
    items = [part.strip() for value in channel or [] for part in value.split(",")]
    if len(items) > MAX_FILTER_CHANNELS:
        return [], _error(f"channel admite como máximo {MAX_FILTER_CHANNELS} valores", 422)
    events = source == "events"
    try:
        if source == "matches" and len(items) == 1:
            # Compatibilidad con el parámetro escalar anterior (p. ej. «1.0»).
            values = [_CHANNEL_ID.validate_python(items[0])]
        else:
            if not all(item.isascii() and item.isdecimal() for item in items):
                raise ValueError
            values = [int(item) for item in items]
    except ValueError:
        return [], _error("channel debe ser un id numérico", 400 if events else 422)
    ids = list(dict.fromkeys(values))
    if any(i < 1 or i > 2**63 - 1 for i in ids) or not _store(request).has_channels(ids):
        return [], _error("canal desconocido", 400 if events else 404)
    return ids, None


# -- presencia ---------------------------------------------------------------


@router.get("/api/chatty/channels/{channel_id}/present")
def api_chatty_present(
    channel_id: int,
    request: Request,
    q: str | None = Query(None),
    limit: int = Query(500),
    offset: int = Query(0),
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Presentes en el chat de ese canal (aproximado: `approximate: true`)."""
    if not _enabled(request):
        return _disabled()
    if _store(request).channel(channel_id) is None:
        return _error("canal desconocido", 404)
    return _present_page(request, [channel_id], q, limit, offset)


@router.get("/api/chatty/present")
def api_chatty_present_channels(
    request: Request,
    channel: list[str] | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(500),
    offset: int = Query(0),
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Presentes de los canales elegidos, con un único límite para la página."""
    if not _enabled(request):
        return _disabled()
    ids, error = _parse_channels(request, channel, source="present")
    if error is not None:
        return error
    return _present_page(request, ids, q, limit, offset)


def _present_page(
    request: Request, ids: list[int], q: str | None, limit: int, offset: int
) -> JSONResponse:
    needle = str(q or "").strip()
    if len(needle) > MAX_EVENT_QUERY:
        return _error(f"q no puede pasar de {MAX_EVENT_QUERY} caracteres")
    if limit < 0 or offset < 0:
        return _error("limit y offset no pueden ser negativos")
    limit = min(limit, 1000)
    single = ids[0] if len(ids) == 1 else None
    if not ids:
        single = _store(request).only_enabled_channel_id()
    if single is not None:
        return JSONResponse(
            _service(request).present_body(single, q=needle or None, limit=limit, offset=offset)
        )
    viewers, total = _store(request).present(
        channel_ids=ids, q=needle or None, limit=limit, offset=offset
    )
    return JSONResponse(
        {"approximate": True, "as_of": now(request), "total": total, "viewers": viewers}
    )


# -- eventos -----------------------------------------------------------------


def _parse_filters(
    request: Request,
    *,
    channel: list[str] | None,
    kinds: str | None,
    q: str | None,
    user: str | None,
    since: str | None,
    until: str | None,
    suspects: str | None,
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Filtros comunes de eventos y descarga; `(filtros, error)`."""
    channel_ids, error = _parse_channels(request, channel, source="events")
    if error is not None:
        return None, error
    selected_kinds = [item.strip().lower() for item in str(kinds or "").split(",") if item.strip()]
    unknown = [item for item in selected_kinds if item not in KINDS]
    if unknown:
        return None, _error(f"kind desconocido: {unknown[0]!r} (usa {', '.join(KINDS)})")
    needle = str(q or "").strip()
    if len(needle) > MAX_EVENT_QUERY:
        return None, _error(f"q no puede pasar de {MAX_EVENT_QUERY} caracteres")
    exact_user = str(user or "").strip().lower()
    stamps: dict[str, float | None] = {"since": None, "until": None}
    for label, value in (("since", since), ("until", until)):
        text = str(value or "").strip()
        if not text:
            continue
        try:
            stamps[label] = parse_stamp(text)
        except ValueError:
            return None, _error(f"{label} no es un instante válido")
    return (
        {
            "channel_ids": channel_ids or None,
            "kinds": selected_kinds or None,
            "q": needle or None,
            "user": exact_user or None,
            "since": stamps["since"],
            "until": stamps["until"],
            "suspects": str(suspects or "").strip() in ("1", "true", "si", "sí"),
        },
        None,
    )


@router.get("/api/chatty/events")
def api_chatty_events(
    request: Request,
    channel: list[str] | None = Query(None),
    kinds: str | None = Query(None),
    q: str | None = Query(None),
    user: str | None = Query(None),
    since: str | None = Query(None),
    until: str | None = Query(None),
    before: str | None = Query(None),
    limit: int = Query(200),
    suspects: str | None = Query(None),
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Eventos capturados con keyset `(at DESC, id DESC)`, `matched` y `next_before`."""
    if not _enabled(request):
        return _disabled()
    filters, error = _parse_filters(
        request,
        channel=channel,
        kinds=kinds,
        q=q,
        user=user,
        since=since,
        until=until,
        suspects=suspects,
    )
    if error is not None or filters is None:
        return error or _error("filtros inválidos")
    if limit < 0:
        return _error("limit no puede ser negativo")
    cursor = str(before or "").strip() or None
    if cursor:
        from .store import decode_before

        try:
            decode_before(cursor)
        except ValueError:
            return _error("before no es un cursor válido")
    body = _store(request).events(
        channel_ids=filters["channel_ids"],
        kinds=filters["kinds"],
        q=filters["q"],
        user=filters["user"],
        since=filters["since"],
        until=filters["until"],
        before=cursor,
        limit=min(int(limit), MAX_EVENT_PAGE),
        suspects=filters["suspects"],
    )
    return JSONResponse(body)


def _csv_cell(value: Any) -> str:
    """Celda segura para Excel: lo que empieza por `= + - @` va con `'` delante."""
    text = "" if value is None else str(value)
    if text.startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


def _download_name(channel_login: str, filters: dict[str, Any], extension: str) -> str:
    since = filters.get("since")
    until = filters.get("until")
    start = "" if since is None else str(since)
    end = "" if until is None else str(until)
    try:
        import datetime as dt

        first = (
            dt.datetime.fromtimestamp(float(start), dt.timezone.utc).strftime("%Y%m%d")
            if start
            else "inicio"
        )
        second = (
            dt.datetime.fromtimestamp(float(end), dt.timezone.utc).strftime("%Y%m%d")
            if end
            else "hoy"
        )
    except (TypeError, ValueError, OverflowError):
        first, second = "inicio", "hoy"
    return f"chatty-{channel_login or 'all'}-{first}-{second}.{extension}"


@router.get("/api/chatty/download")
@in_turn  # queda en la auditoría
def api_chatty_download(
    request: Request,
    channel: list[str] | None = Query(None),
    kinds: str | None = Query(None),
    q: str | None = Query(None),
    user: str | None = Query(None),
    since: str | None = Query(None),
    until: str | None = Query(None),
    suspects: str | None = Query(None),
    format: str = Query("csv"),
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> Any:
    """Descarga en streaming (CSV con BOM o JSONL), auditada y con tope de filas."""
    if not _enabled(request):
        return _disabled()
    filters, error = _parse_filters(
        request,
        channel=channel,
        kinds=kinds,
        q=q,
        user=user,
        since=since,
        until=until,
        suspects=suspects,
    )
    if error is not None or filters is None:
        return error or _error("filtros inválidos")
    shape = str(format or "csv").strip().lower()
    if shape not in ("csv", "jsonl"):
        return _error("format debe ser csv o jsonl")
    store = _store(request)
    total = store.matched_count(
        channel_ids=filters["channel_ids"],
        kinds=filters["kinds"],
        q=filters["q"],
        user=filters["user"],
        since=filters["since"],
        until=filters["until"],
        suspects=filters["suspects"],
    )
    top = int(_service(request).config.download_max_rows)
    if total > top:
        return _error(
            f"la descarga tiene {total} filas y el tope es {top}: acota el periodo o los filtros",
            413,
        )
    logins = {int(item["id"]): str(item["login"]) for item in store.channels()}
    ids = filters["channel_ids"] or []
    selection = ""
    if len(ids) == 1:
        selection = logins.get(ids[0], "")
    elif ids:
        selection = f"{len(ids)}-canales"
    extension = "csv" if shape == "csv" else "jsonl"
    filename = _download_name(selection, filters, extension)
    media = (
        "text/csv; charset=utf-8" if shape == "csv" else "application/x-ndjson"
    )
    audit.log_v3(
        get_config(request).db_path,
        "chatty_download",
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target="chatty:download",
        result="ok",
        detail=(
            f"format={shape} channels={','.join(str(item) for item in filters['channel_ids'] or []) or 'all'} "
            f"kinds={','.join(filters['kinds'] or []) or 'all'} "
            f"q={'si' if filters['q'] else 'no'} user={filters['user'] or ''} "
            f"since={filters['since'] or ''} until={filters['until'] or ''} rows={total}"
        ),
        at=now(request),
    )
    rows = store.iter_events(
        channel_ids=filters["channel_ids"],
        kinds=filters["kinds"],
        q=filters["q"],
        user=filters["user"],
        since=filters["since"],
        until=filters["until"],
        suspects=filters["suspects"],
        # Tope total del iterador: si entra un evento entre el recuento (413) y
        # la lectura, la respuesta no puede exceder `download_max_rows`.
        max_rows=top,
    )
    if shape == "csv":
        body = _async_chunks(_csv_stream(rows, logins))
    else:
        body = _async_chunks(_jsonl_stream(rows))
    return StreamingResponse(
        body,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def _async_chunks(gen: Iterable[str]) -> Any:
    """Generador síncrono -> ASGI, cediendo el bucle entre trozos.

    Con el stack de middleware de este panel, un `StreamingResponse` con un
    generador **síncrono** (o iterado en un hilo aparte con `anyio.to_thread`)
    devuelve el cuerpo vacío; iterarlo aquí, cediendo el bucle entre trozos, sí
    entrega el fichero. Cada trozo son los eventos de un bloque de 5 000 (una
    consulta de SQLite), así que el bucle no se queda bloqueado.
    """
    import asyncio

    iterator = iter(gen)
    sentinel = object()
    while True:
        chunk = next(iterator, sentinel)
        if chunk is sentinel:
            return
        yield chunk
        await asyncio.sleep(0)


def _csv_stream(rows: Iterable[dict[str, Any]], logins: dict[int, str]) -> Iterator[str]:
    """CSV en streaming con BOM (Excel) y sin cargar la lista en memoria."""
    import datetime as dt

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    yield "\ufeff" + buffer.getvalue()
    buffer.seek(0)
    buffer.truncate(0)
    for event in rows:
        stamp = ""
        raw_at = event.get("at")
        if isinstance(raw_at, (int, float)) and not isinstance(raw_at, bool):
            stamp = dt.datetime.fromtimestamp(
                float(raw_at), dt.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
        channel = event.get("channel") or {}
        user = event.get("user") or {}
        try:
            channel_login = logins.get(int(channel.get("id") or 0), "")
        except (TypeError, ValueError):
            channel_login = ""
        writer.writerow(
            [
                stamp,
                _csv_cell(channel_login or channel.get("login") or ""),
                _csv_cell(event.get("kind")),
                _csv_cell(user.get("login")),
                _csv_cell(user.get("name")),
                _csv_cell(event.get("text")),
            ]
        )
        chunk = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        if chunk:
            yield chunk


def _jsonl_stream(rows: Iterable[dict[str, Any]]) -> Iterator[str]:
    for event in rows:
        yield json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"


# -- coincidencias -----------------------------------------------------------


@router.get("/api/chatty/matches")
def api_chatty_matches(
    request: Request,
    channel: list[str] | None = Query(None),
    steam64: str | None = Query(None),
    since: str | None = Query(None),
    kind: str | None = Query(None),
    limit: int = Query(500),
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Coincidencias aproximadas registradas (con su incidencia, si la hay)."""
    if not _enabled(request):
        return _disabled()
    channel_ids, error = _parse_channels(request, channel, source="matches")
    if error is not None:
        return error
    exact = str(steam64 or "").strip()
    if exact and not STEAM64_RE.fullmatch(exact):
        return _error("steam64 inválido")
    selected_kind = str(kind or "").strip().lower() or None
    if selected_kind is not None and selected_kind not in MATCH_KINDS:
        return _error(
            f"kind inválido: {selected_kind!r} (usa {', '.join(MATCH_KINDS)})"
        )
    moment = None
    if str(since or "").strip():
        try:
            moment = parse_stamp(since)
        except ValueError:
            return _error("since no es un instante válido")
    if limit < 0:
        return _error("limit no puede ser negativo")
    items = _store(request).matches(
        channel_ids=channel_ids,
        steam64=exact or None,
        since=moment,
        limit=min(int(limit), 1000),
        kind=selected_kind,
    )
    profiles = _central(request).identities.ids_by_steam64(row["steam64"] for row in items)
    for row in items:
        row["cftools_id"] = profiles.get(row["steam64"])
    return JSONResponse({"matches": items})


# -- cuentas de Twitch -------------------------------------------------------


@router.get("/api/chatty/accounts")
def api_chatty_accounts(
    request: Request,
    principal: Principal = Depends(require_perm(VIEW_PERM)),
) -> JSONResponse:
    """Cuentas conectadas, sin tokens (solo id, login, scopes, estado y canales)."""
    if not _enabled(request):
        return _disabled()
    accounts = _accounts(request)
    body: dict[str, Any] = {
        "accounts": accounts.accounts() if accounts.enabled else [],
        "capabilities": accounts.capabilities(),
    }
    missing = accounts.missing_env()
    if missing:
        body["missing_env"] = missing
    return JSONResponse(body)


@router.post("/api/chatty/accounts/device")
async def api_chatty_device(
    request: Request,
    principal: Principal = Depends(require_perm(MANAGE_PERM)),
) -> JSONResponse:
    """Arranca el device flow: código y enlace para el dueño de la cuenta."""
    if not _enabled(request):
        return _disabled()
    require_csrf(request)
    accounts = _accounts(request)
    if not accounts.enabled:
        missing = ", ".join(accounts.missing_env()) or "las variables de Twitch"
        return _error(f"las cuentas de Twitch están desactivadas: falta {missing}", 503)
    author = principal.steam64 or principal.kind or "password"
    try:
        flow = await run_in_threadpool(
            accounts.start_flow, author=author, now=now(request)
        )
    except TwitchError as exc:
        status = 503 if exc.status == 503 else (429 if exc.status == 429 else 502)
        return _error("no se pudo iniciar el flujo de Twitch", status)
    await run_in_turn(
        audit.log_v3,
        get_config(request).db_path,
        "chatty_account_device",
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target="chatty:account",
        result="ok",
        detail="device_flow",
        at=now(request),
    )
    return JSONResponse(flow, status_code=201)


@router.post("/api/chatty/accounts/device/{flow_id}")
async def api_chatty_device_status(
    flow_id: str,
    request: Request,
    principal: Principal = Depends(require_perm(MANAGE_PERM)),
) -> JSONResponse:
    """Estado del flujo y canje del código (POST con CSRF: persiste la cuenta).

    Sondea Twitch como mucho una vez por `interval`. Es POST porque el sondeo
    que termina bien **escribe** (guarda la cuenta con sus tokens): una petición
    que cambia estado no puede ir por GET sin CSRF. La UI lo llama con el mismo
    `call()` que el resto de escrituras.
    """
    if not _enabled(request):
        return _disabled()
    require_csrf(request)
    accounts = _accounts(request)
    author = principal.steam64 or principal.kind or "password"
    try:
        result = await run_in_threadpool(
            accounts.poll_flow, flow_id, author=author, now=now(request)
        )
    except TwitchError:
        return _error("las cuentas de Twitch están desactivadas", 503)
    if result is None:
        return _error("flujo desconocido", 404)
    return JSONResponse(result)


@router.delete("/api/chatty/accounts/{account_id}")
async def api_chatty_delete_account(
    account_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MANAGE_PERM)),
) -> JSONResponse:
    """Quita la cuenta: desasocia sus canales, revoca el token y borra."""
    if not _enabled(request):
        return _disabled()
    require_csrf(request)
    accounts = _accounts(request)
    row = await run_in_threadpool(accounts.account_row, account_id)
    if row is None:
        return _error("cuenta de Twitch desconocida", 404)
    channels = await run_in_threadpool(
        accounts.delete_account, account_id, now=now(request)
    )
    service = _service(request)
    moment = now(request)

    def note() -> None:
        for channel_id in channels:
            service.store.add_events(
                [
                    {
                        "channel_id": int(channel_id),
                        "at": moment,
                        "kind": "capture_degraded",
                        "extra": {"reason": "account_removed"},
                        "source": "system",
                        "dedup": f"sys:account_removed:{account_id}:{int(moment)}",
                    }
                ],
                now=moment,
            )
        service.refresh()
        audit.log_v3(
            get_config(request).db_path,
            "chatty_account_remove",
            steam64=principal.steam64,
            session_id=principal.session_id,
            ip=principal.ip,
            actor=actor_text(principal),
            target=f"chatty:account:{row['login']}",
            result="ok",
            detail=f"account={row['login']}",
            at=moment,
        )

    await run_in_turn(note)
    return JSONResponse({"ok": True})
