"""Huecos que dejaron los carriles de arreglo de la ronda 1 de Sol (8, 7 y 14)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from sgpanel import app as app_module
from sgpanel import incidents, netguard
from sgpanel.deps import Principal

from tests.test_orders_finalizer import (
    ACTOR_TEXT,
    PENDING_URL,
    _online,
    _queued,
    client_for,
    principal,
)
from tests.conftest import make_config
from tests.fakemod import FakeMod

SECRETS = {"ip": "203.0.113.9", "session_id": "S-secret", "steam64": "76561190000000009"}


def _row(rule: str) -> dict:
    return {
        "id": 1, "rule": rule, "severity": "warning", "entity_kind": "player",
        "entity_key": "player:76561190000000009", "title": "t", "evidence": dict(SECRETS),
        "state": "open", "opened_at": 1.0, "updated_at": 1.0, "closed_at": None,
        "closed_by": "", "note": "", "first_event_at": None, "last_event_at": None,
    }


def _who(*perms: str) -> Principal:
    return Principal(
        steam64="76561190000000003", session_id="s", kind="steam", owner=False,
        perms=frozenset(perms), ip="198.51.100.1",
    )


def test_pending_actor_is_the_full_text_with_audit_view(tmp_path: Path, profile_copy: Path):
    FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    _queued(cfg)
    with client_for(cfg, principal("inventory.view", "audit.view")) as client:
        response = client.get(PENDING_URL)
    assert response.status_code == 200, response.text
    assert response.json()["pending"][0]["actor"] == ACTOR_TEXT


def test_recent_conflict_evidence_needs_audit_view():
    hidden = incidents.project(_row("panel_while_playing_recent"), _who("incidents.view"))
    assert "evidence" not in hidden
    shown = incidents.project(_row("panel_while_playing_recent"), _who("incidents.view", "audit.view"))
    assert shown["evidence"] == SECRETS


def test_slow_body_is_cut_with_408(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(app_module, "BODY_READ_TIMEOUT_SECONDS", 0.05)
    sent: list[dict] = []

    async def receive():
        await asyncio.sleep(10)  # cliente que no termina de mandar el cuerpo
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):  # no debe llegar aquí
        raise AssertionError("la petición no debía llegar a la app")

    cfg = make_config(tmp_path)
    limiter = netguard.RateLimiter(1000, 1000)
    guard = app_module.NetGate(inner, cfg, lambda: 0.0, limiter, limiter)
    scope = {"type": "http", "method": "POST", "path": "/api/x", "headers": [], "client": ("127.0.0.1", 1)}
    asyncio.run(asyncio.wait_for(guard(scope, receive, send), 2))
    assert sent and sent[0]["status"] == 408


# -- P0 de Sol R2: el cupo es por IP y por cuerpo pendiente, nunca global -----


def test_pending_upload_cap_is_a_small_per_ip_number():
    assert netguard.MAX_PENDING_BODIES_PER_IP == 4


def _upload_scope(ip: str = "203.0.113.9") -> dict:
    return {
        "type": "http",
        "method": "POST",
        "path": "/api/x",
        "headers": [(b"content-length", b"2")],
        "client": (ip, 1000),
    }


def _steam_config(tmp_path: Path):
    """Configuración en modo `steam`: el cupo de subidas solo existe en esa exposición."""
    cfg = make_config(tmp_path)
    cfg.auth.mode = "steam"
    return cfg


def test_the_netgate_caps_pending_uploads_per_ip(tmp_path: Path):
    """Sol R2 P0: 4 subidas lentas por IP; la quinta recibe 429 sin esperar cupo global."""
    release = asyncio.Event()
    started = asyncio.Event()
    state = {"reads": 0, "inner": 0}
    sent: list[dict] = []

    async def receive():
        state["reads"] += 1
        if state["reads"] >= netguard.MAX_PENDING_BODIES_PER_IP:
            started.set()
        await release.wait()
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        state["inner"] += 1
        await receive()

    cfg = _steam_config(tmp_path)
    limiter = netguard.RateLimiter(0)  # sin límite de peticiones: solo se prueba el de subidas
    guard = app_module.NetGate(inner, cfg, lambda: 0.0, limiter, limiter)

    async def scenario():
        pending = [
            asyncio.create_task(guard(_upload_scope(), receive, send))
            for _ in range(netguard.MAX_PENDING_BODIES_PER_IP)
        ]
        try:
            await asyncio.wait_for(started.wait(), 2)
            try:
                await asyncio.wait_for(guard(_upload_scope(), receive, send), 2)
            except asyncio.TimeoutError:
                raise AssertionError("la subida número 5 no se rechazó: no hay tope por IP")
        finally:
            release.set()
            await asyncio.gather(*pending)

    asyncio.run(scenario())

    assert sent and sent[0].get("status") == 429, sent[:1]
    assert state["inner"] == netguard.MAX_PENDING_BODIES_PER_IP, "las rechazadas no llegan al router"


def test_pending_upload_cap_is_released_after_the_body_arrives(tmp_path: Path):
    """El cupo por IP se libera al terminar la lectura: no bloquea peticiones posteriores."""
    state = {"inner": 0}
    messages = [
        {"type": "http.request", "body": b"{}", "more_body": False},
        {"type": "http.request", "body": b"{}", "more_body": False},
        {"type": "http.request", "body": b"{}", "more_body": False},
        {"type": "http.request", "body": b"{}", "more_body": False},
        {"type": "http.request", "body": b"{}", "more_body": False},
    ]
    sent: list[dict] = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        state["inner"] += 1
        await receive()

    cfg = _steam_config(tmp_path)
    limiter = netguard.RateLimiter(0)
    guard = app_module.NetGate(inner, cfg, lambda: 0.0, limiter, limiter)

    async def scenario():
        for _ in range(netguard.MAX_PENDING_BODIES_PER_IP + 1):
            await guard(_upload_scope(), receive, send)

    asyncio.run(scenario())
    assert state["inner"] == netguard.MAX_PENDING_BODIES_PER_IP + 1


def test_pending_upload_cap_does_not_change_password_mode(tmp_path: Path):
    """Compatibilidad V2: en modo `password` no hay cupo de subidas (comportamiento intacto)."""
    release = asyncio.Event()
    started = asyncio.Event()
    state = {"reads": 0, "inner": 0}
    sent: list[dict] = []

    async def receive():
        state["reads"] += 1
        if state["reads"] >= 5:
            started.set()
        await release.wait()
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        state["inner"] += 1
        await receive()

    cfg = make_config(tmp_path)  # modo password/pending
    limiter = netguard.RateLimiter(0)
    guard = app_module.NetGate(inner, cfg, lambda: 0.0, limiter, limiter)

    async def scenario():
        pending = [asyncio.create_task(guard(_upload_scope(), receive, send)) for _ in range(5)]
        await asyncio.wait_for(started.wait(), 2)
        assert sent == [], "el modo password no debe recibir 429 por subidas"
        release.set()
        await asyncio.gather(*pending)

    asyncio.run(scenario())
    assert state["inner"] == 5


# -- P2 de Sol R2: cuerpo desconectado ---------------------------------------


def test_disconnect_with_a_partial_body_never_reaches_the_router(tmp_path: Path):
    """Sol R2 P2: un cuerpo incompleto no puede llegar al router como si estuviera entero."""
    events = iter(
        [
            {"type": "http.request", "body": b'{"a":', "more_body": True},
            {"type": "http.disconnect"},
        ]
    )
    delivered: list[object] = []
    sent: list[dict] = []

    async def receive():
        return next(events)

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        delivered.append(await receive())
        raise AssertionError("el router no debe recibir un cuerpo desconectado")

    cfg = make_config(tmp_path)
    limiter = netguard.RateLimiter(0)
    guard = app_module.NetGate(inner, cfg, lambda: 0.0, limiter, limiter)
    asyncio.run(
        asyncio.wait_for(guard(_upload_scope(), receive, send), 2)
    )
    assert delivered == []
    assert sent == []
