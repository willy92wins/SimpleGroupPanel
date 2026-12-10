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
