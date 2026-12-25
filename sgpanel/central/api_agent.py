"""Rutas del agente en el central: `/agent/v1/*` (Panel 2.0, F1).

Implementa el transporte del contrato (`docs/AGENT-PROTOCOL.md`):

- `POST /agent/v1/snapshot` — última foto + eventos + incidencias del agente;
- `GET  /agent/v1/commands` — long-poll de órdenes (≤ 25 s);
- `POST /agent/v1/results`  — resultados idempotentes.

Autenticación: `Authorization: Bearer <token>`. El central guarda solo
`sha256(token)` y lo compara en tiempo constante (`hmac.compare_digest`). Un
token ausente o desconocido es **401**; un `server_id` que no está en la lista
del agente es **403** con fila de auditoría `agent_server_denied`. Estas rutas
no miran cookies ni CSRF: la cookie de sesión no vale como credencial.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import audit
from ..deps import client_ip, get_config
from ..turns import run_in_turn, wait_apart
from .config import COMMAND_WAIT_MAX, AgentSpec

router = APIRouter()

#: Tope del cuerpo de una petición de agente (contrato: 4 MiB).
MAX_BODY_BYTES = 4 * 1024 * 1024

#: El de una foto. Lleva a todos los de `players.db`, unos 300 bytes cada uno: con 4 MiB, un
#: servidor con 14.000 personajes dejaba de entrar para siempre y salía caído en el panel.
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024

#: Rutas que no exigen sesión en modo central: se protegen con el Bearer.
UNPROTECTED: tuple[tuple[str, str], ...] = (
    ("/agent/v1/snapshot", "POST"),
    ("/agent/v1/commands", "GET"),
    ("/agent/v1/results", "POST"),
)


def _central(request: Request) -> Any:
    return request.app.state.central


def token_digest(token: str) -> str:
    """sha256 en hex minúsculas del token presentado (lo que se compara)."""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.strip().lower() != "bearer":
        return ""
    return value.strip()


async def require_agent(request: Request) -> AgentSpec:
    """Dependencia: identifica al agente por su token. 401 si no vale.

    Solo la cabecera `Authorization` cuenta. Sin token, con una cookie de sesión
    o con un token desconocido, la respuesta es 401 sin detalle.
    """
    token = _bearer(request)
    if not token:
        raise HTTPException(401, "")
    digest = token_digest(token)
    for agent in _central(request).spec.agents:
        if hmac.compare_digest(digest, agent.token_sha256):
            return agent
    raise HTTPException(401, "")


async def require_server(agent: AgentSpec, server_id: str, request: Request) -> None:
    """403 (y auditoría) si el servidor no está en la lista de ese agente."""
    if agent.owns(server_id):
        return
    cfg = get_config(request)
    await run_in_turn(
        audit.log_v3,
        cfg.db_path,
        "agent_server_denied",
        actor=f"agent={agent.id}",
        target=server_id,
        result="denied",
        detail=f"agent={agent.id} server={server_id}",
        server_id=server_id,
        ip=client_ip(request),
    )
    raise HTTPException(403, "servidor ajeno")


async def _json_object(request: Request, limit: int = MAX_BODY_BYTES) -> dict[str, Any]:
    """Cuerpo JSON (objeto). 400 si no es JSON válido o no es un objeto.

    El tope de tamaño ya lo aplicó `NetGate` (413) antes de leer; aquí se vuelve
    a mirar `Content-Length` solo como defensa para un llamador sin middleware.
    """
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "cuerpo demasiado grande")
    raw = await request.body()
    if len(raw) > limit:
        raise HTTPException(413, "cuerpo demasiado grande")
    if not raw:
        raise HTTPException(400, "cuerpo vacío")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # `JSONDecodeError` es `ValueError`; `ValueError` también cubre enteros
        # de más de 4300 dígitos y `RecursionError` un JSON muy anidado. Los
        # tres son un cuerpo inválido (400), no un 500 del central
        # (sospecha 2 de la revisión de Neon).
        raise HTTPException(400, "JSON inválido") from None
    if not isinstance(doc, dict):
        raise HTTPException(400, "el cuerpo debe ser un objeto JSON")
    return doc


def _required_server_id(body: dict[str, Any]) -> str:
    value = body.get("server_id")
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(400, "falta server_id")
    return value.strip()


@router.post("/agent/v1/snapshot")
async def api_agent_snapshot(
    request: Request, agent: AgentSpec = Depends(require_agent)
) -> JSONResponse:
    """Guarda la última foto y devuelve los últimos cursores de eventos almacenados."""
    body = await _json_object(request, MAX_SNAPSHOT_BYTES)
    server_id = _required_server_id(body)
    await require_server(agent, server_id, request)

    # Tipos del contrato: los contenedores que se guardan, estrictos; las
    # cadenas informativas (agent_id/version, sent_at) se aceptan tal cual.
    for key, kind in (
        ("state", dict),
        ("map", dict),
        ("events", dict),
        ("incidents", list),
        ("mod_events", dict),
    ):
        value = body.get(key)
        if value is not None and not isinstance(value, kind):
            raise HTTPException(400, f"{key} inválido")
    seq = body.get("seq")
    if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int)):
        raise HTTPException(400, "seq inválido")

    central = _central(request)
    # Identidad impuesta por el token (`docs/AGENT-PROTOCOL.md`): el cuerpo
    # nunca decide su propio `agent_id` ni el `server_id` con espacios.
    payload = dict(body)
    payload["server_id"] = server_id
    payload["agent_id"] = agent.id
    cursors = await asyncio.to_thread(central.ingest_snapshot, payload)
    return JSONResponse({"ok": True, **cursors})


@router.get("/agent/v1/commands")
async def api_agent_commands(
    request: Request,
    server_id: str | None = None,
    wait: str | None = None,
    agent: AgentSpec = Depends(require_agent),
) -> JSONResponse:
    """Long-poll de órdenes. `wait` (segundos) se acota a [0, 25]."""
    if not server_id or not server_id.strip():
        raise HTTPException(400, "falta server_id")
    server_id = server_id.strip()
    await require_server(agent, server_id, request)
    try:
        seconds = COMMAND_WAIT_MAX if wait is None else float(wait)
    except (TypeError, ValueError):
        raise HTTPException(400, "wait inválido") from None
    seconds = max(0.0, min(seconds, COMMAND_WAIT_MAX))
    central = _central(request)
    commands = await wait_apart(central.commands.wait_commands, server_id, seconds)
    return JSONResponse({"commands": commands})


@router.post("/agent/v1/results")
async def api_agent_results(
    request: Request, agent: AgentSpec = Depends(require_agent)
) -> JSONResponse:
    """Resultados de órdenes. Idempotente: ignora ids desconocidos o ya cerrados."""
    body = await _json_object(request)
    server_id = _required_server_id(body)
    await require_server(agent, server_id, request)
    results = body.get("results")
    if not isinstance(results, list):
        raise HTTPException(400, "results debe ser una lista")
    # Cada elemento es un resultado del contrato, es decir un objeto. Un cuerpo
    # cuyo `results` es una lista anidada de listas (miles de niveles) no es un
    # lote de resultados y se rechaza con 400 en vez de aceptarlo en silencio:
    # hasta Python 3.13 lo cortaba `json.loads` con `RecursionError`, y desde
    # 3.14 ese anidamiento se parsea sin más (sospecha 2 de Neon).
    for index, result in enumerate(results):
        if not isinstance(result, dict):
            raise HTTPException(400, f"results[{index}] debe ser un objeto")
    central = _central(request)
    await asyncio.to_thread(central.commands.record_results, server_id, results)
    return JSONResponse({"ok": True})


__all__ = [
    "MAX_BODY_BYTES",
    "MAX_SNAPSHOT_BYTES",
    "UNPROTECTED",
    "api_agent_commands",
    "api_agent_results",
    "api_agent_snapshot",
    "require_agent",
    "require_server",
    "token_digest",
]
