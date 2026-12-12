"""Utilidades compartidas por los tests del modo central (Panel 2.0, F1)."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import time
from pathlib import Path
from typing import Any, Iterator

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from sgpanel import deps
from sgpanel.app import create_app
from sgpanel.config import AuthConfig, Config, ServerConfig

OWNER = "76561190000000001"
PLAYER = "76561190000000002"
OTHER = "76561190000000003"
IP = "10.0.0.7"

TOKEN_A = "tok-machine-a"
TOKEN_B = "tok-machine-b"
HASH_A = hashlib.sha256(TOKEN_A.encode("utf-8")).hexdigest()
HASH_B = hashlib.sha256(TOKEN_B.encode("utf-8")).hexdigest()

T0 = 1_800_000_000.0


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def principal(*perms: str, owner: bool = False, steam64: str = OWNER) -> deps.Principal:
    return deps.Principal(
        steam64=steam64,
        session_id="sess-central",
        kind="steam",
        owner=owner,
        perms=frozenset(perms),
        ip=IP,
        name="Central",
    )


class PrincipalMiddleware(BaseHTTPMiddleware):
    """Inyecta el `Principal` de test (mismo contrato que `tests/test_matrix.py`)."""

    def __init__(self, app, who: deps.Principal) -> None:
        super().__init__(app)
        self.who = who

    async def dispatch(self, request, call_next):
        request.state.principal = self.who
        return await call_next(request)


CSRF = "central-csrf"


@contextlib.contextmanager
def central_client(
    cfg: Config,
    who: deps.Principal | None,
    **app_kwargs: Any,
) -> Iterator[TestClient]:
    """App central con (o sin) principal de test y cookie CSRF."""
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0, **app_kwargs)
    if who is not None:
        app.add_middleware(PrincipalMiddleware, who=who)
    with TestClient(app, base_url="https://testserver") as client:
        if who is not None:
            client.cookies.set(deps.CSRF_COOKIE, CSRF, path="/")
        yield client


def post(client: TestClient, path: str, payload: dict[str, Any] | None = None):
    return client.post(
        path,
        json=payload if payload is not None else {},
        headers={"X-CSRF-Token": CSRF},
        follow_redirects=False,
    )


def make_central_config(
    tmp_path: Path,
    *,
    servers: list[dict[str, Any]] | None = None,
    agents: list[dict[str, Any]] | None = None,
    central: dict[str, Any] | None = None,
    conflict: dict[str, Any] | None = None,
) -> Config:
    """`Config` de modo central sin `dayz.profile_dir` ni claves reales."""
    cfg = Config(path=tmp_path / "panel.toml")
    cfg.role = "central"
    cfg.server = ServerConfig(bind="127.0.0.1", port=0, data_dir=tmp_path / "data")
    cfg.auth = AuthConfig(mode="steam", owner_steam64=(OWNER,), idle_minutes=30, absolute_hours=12)
    cfg.raw = {
        "central": dict(central or {}),
        "servers": servers
        if servers is not None
        else [
            {"id": "nexo-1", "name": "Nexo Chernarus", "map": "chernarusplus"},
            {"id": "nexo-2", "name": "Nexo Livonia", "map": "livonia"},
        ],
        "agents": agents
        if agents is not None
        else [
            {"id": "machine-a", "token_sha256": HASH_A, "servers": ["nexo-1"]},
            {"id": "machine-b", "token_sha256": HASH_B, "servers": ["nexo-2"]},
        ],
    }
    if conflict:
        cfg.conflict.scope = str(conflict.get("scope", cfg.conflict.scope))
        cfg.conflict.grace_seconds = int(conflict.get("grace_seconds", cfg.conflict.grace_seconds))
    return cfg


def snapshot_payload(
    server_id: str,
    *,
    agent_id: str = "machine-a",
    seq: int = 1,
    heartbeat: str = "online",
    players: list[dict[str, Any]] | None = None,
    groups: list[dict[str, Any]] | None = None,
    events: dict[str, Any] | None = None,
    incidents: list[dict[str, Any]] | None = None,
    sent_at: float = T0,
    fps_avg: float | None = None,
    fps_min: float | None = None,
    world_size: int = 15360,
) -> dict[str, Any]:
    """Foto mínima con la forma del contrato."""
    rows = players or []
    payload = {
        "server_id": server_id,
        "agent_id": agent_id,
        "agent_version": "2.0.0a1",
        "sent_at": iso(sent_at),
        "seq": seq,
        "state": {
            "now": sent_at,
            "health": {
                "groups": {"status": "ok", "source": "", "error": "", "corrupt_marker": False, "red": False},
                "rcon": {"ok": True, "error": "", "players": len(rows)},
                "players_db": {"ok": True, "error": "", "rows": 0},
                "adm": {"status": "ok", "file": "x.ADM", "last_event": None, "age_seconds": 1.0, "error": ""},
                "server": {
                    "status": heartbeat,
                    "state": "",
                    "seq": 1,
                    "fps_avg": fps_avg,
                    "fps_min": fps_min,
                },
            },
            "players": rows,
            "groups": groups or [],
            "config": {},
            "storage_meta": {},
            "admin_channel": {},
            "counts": {"players": len(rows), "groups": len(groups or []), "online": len(rows)},
        },
        "map": {"ok": True, "world_size": world_size, "has_image": False, "flags": [], "players": []},
        "events": events if events is not None else {"after": None, "items": [], "cursor": None},
        "incidents": incidents or [],
    }
    return payload


def online_player(steam64: str, *, name: str = "Dev", position: list[float] | None = None) -> dict[str, Any]:
    """Jugador con `online: true` (lo que el central cruza con las sesiones)."""
    return {
        "uid": "uid-" + steam64,
        "steam64": steam64,
        "name": name,
        "dayz_name": name,
        "group_id": "",
        "group_name": "",
        "role": "",
        "join_uptime_ms": None,
        "alive": None,
        "in_players_db": True,
        "online": True,
        "last_event": {
            "kind": "connected",
            "at": "2026-12-11T18:00:00",
            "text": "has been connected",
            "position": position,
        },
    }


def monotonic_clock(value: list[float]):
    """Reloj inyectable que lee/deja fijar un instante en una lista."""

    def clock() -> float:
        return float(value[0])

    return clock


def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()
