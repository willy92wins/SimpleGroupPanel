"""Contrato de autorización V3 en modo password (SPEC-V3 §7): exactamente V2."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from sgpanel import deps, perms


def test_password_principal_has_every_permission():
    p = deps.Principal("", "s1", "password", True, frozenset(perms.PERMISSIONS), "127.0.0.1")
    assert all(p.has(perm) for perm in perms.PERMISSIONS)
    assert p.actor().label == "password"


def test_principal_without_perm_is_refused():
    p = deps.Principal("76561190000000001", "s2", "steam", False, frozenset({"map.view"}), "1.2.3.4")
    assert p.has("map.view") and not p.has("players.kick")
    assert p.actor().steam64 == "76561190000000001"


def test_require_perm_rejects_unknown_permission():
    with pytest.raises(ValueError):
        deps.require_perm("no.existe")


def test_require_perm_refuses_with_403(monkeypatch):
    weak = deps.Principal("76561190000000001", "s3", "steam", False, frozenset(), "1.2.3.4")

    async def fake_current(_request):
        return weak

    monkeypatch.setattr(deps, "current_principal", fake_current)
    dep = deps.require_perm("players.kick")
    assert dep.__name__ == "require_perm"
    request = Request({"type": "http", "method": "GET", "path": "/api/x", "headers": []})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(dep(request))
    assert exc.value.status_code == 403
    assert exc.value.detail == "permiso requerido: players.kick"
