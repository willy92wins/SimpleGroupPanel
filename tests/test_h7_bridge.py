"""BRIEF H7 de punta a punta: `/api/state` con latido y recuento, y páginas Steam."""

from __future__ import annotations

import contextlib
import json
from datetime import datetime, timezone
from pathlib import Path

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from sgpanel import deps
from sgpanel.app import create_app
from sgpanel.routes import steam_auth
from sgpanel.sources.storagecounts import OTHERS

from .conftest import STEAM64, logged_client, make_config

GROUP_ID = "grp_167104_167104_96732_000001"


class PrincipalMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, who: deps.Principal) -> None:
        super().__init__(app)
        self.who = who

    async def dispatch(self, request, call_next):
        request.state.principal = self.who
        return await call_next(request)


def principal(*perms: str) -> deps.Principal:
    return deps.Principal(
        steam64=STEAM64,
        session_id="sess-h7",
        kind="steam",
        owner=False,
        perms=frozenset(perms),
        ip="10.1.2.3",
        name="H7",
    )


@contextlib.contextmanager
def client_for(cfg, who: deps.Principal):
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    app.add_middleware(PrincipalMiddleware, who=who)
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def _write_heartbeat(profile: Path, **overrides) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = {
        "schema": 1,
        "state": "running",
        "seq": 7,
        "ts_utc": ts,
        "uptime_s": 90,
        "fps_avg": 58.3,
        "fps_min": -1,
        "players": 1,
        "identities": 2,
        "world": "chernarusplus",
        "interval_s": 10,
    }
    doc.update(overrides)
    path = profile / "StorageLogger" / "status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _write_storage(profile: Path) -> None:
    doc = {
        "v": 1,
        "written_at": "2026-12-11T12:12:00Z",
        "scope": "furniture_limit",
        "scan_interval_s": 60,
        "groups": [
            {
                "group": GROUP_ID,
                "scanned_at": "2026-12-11T12:12:00Z",
                "deployed_total": 3,
                "garden_total": 0,
                "deployed_by_type": {"SeaChest": 1, "Barrel_Green": 1, "WoodenCrate": 1},
                "garden_by_type": {},
                "vehicles_total": 1,
                "vehicles_by_type": {"OffroadHatchback": 1},
                "vehicles_unbound": 0,
            },
            # Grupo que groups.json no conoce: no se cuelga de ninguna fila.
            {
                "group": "grp_test_9999",
                "deployed_total": 9,
                "deployed_by_type": {"SeaChest": 9},
            },
        ],
    }
    path = profile / "SimpleGroup" / "admin" / "storage_counts.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_state_adds_server_health_and_group_storage(tmp_path: Path, profile_copy: Path):
    import shutil

    _write_heartbeat(profile_copy)
    _write_storage(profile_copy)
    # Layout real del mod: storage_counts.json crea `SimpleGroup/`, y el lector
    # de grupos prefiere esa carpeta; groups.json tiene que estar también dentro.
    shutil.copy2(profile_copy / "groups.json", profile_copy / "SimpleGroup" / "groups.json")
    cfg = make_config(tmp_path, profile_dir=profile_copy)

    with logged_client(cfg) as client:
        body = client.get("/api/state").json()

    server = body["health"]["server"]
    assert server["status"] == "online"
    assert server["fps_avg"] == 58.3
    assert server["fps_min"] is None
    assert server["players"] == 2  # identities, no el players=1 de la muestra
    assert server["seq"] == 7 and server["world"] == "chernarusplus"

    group = next(row for row in body["groups"] if row["id"] == GROUP_ID)
    storage = group["storage"]
    assert storage["deployed_total"] == 3
    assert storage["garden_total"] == 0
    assert storage["by_type"] == {"SeaChest": 1, "Barrel_Green": 1, "WoodenCrate": 1}
    assert storage["by_category"] == {"Bidones": 1, "Cajas": 1, "Cofres": 1, OTHERS: 0}
    assert storage["vehicles_total"] == 1
    assert storage["vehicles_by_type"] == {"OffroadHatchback": 1}
    assert storage["vehicles_unbound"] == 0

    assert body["storage_meta"] == {
        "written_at": "2026-12-11T12:12:00Z",
        "scan_interval_s": 60,
        "scope": "furniture_limit",
        "available": True,
    }
    # El grupo que el panel no conoce no aparece en la respuesta de grupos.
    assert all(row["id"] != "grp_test_9999" for row in body["groups"])


def test_state_without_bridge_files_is_null_and_unknown(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)

    with logged_client(cfg) as client:
        body = client.get("/api/state").json()

    assert body["health"]["server"]["status"] == "unknown"
    assert all(row["storage"] is None for row in body["groups"])
    assert body["storage_meta"]["available"] is False


def test_self_view_also_carries_the_server_heartbeat(tmp_path: Path, profile_copy: Path):
    _write_heartbeat(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)

    with client_for(cfg, principal()) as client:
        body = client.get("/api/state").json()

    assert set(body) == {"me", "health"}
    assert body["health"]["server"]["status"] == "online"
    assert body["health"]["server"]["fps_avg"] == 58.3


def test_steam_pages_use_the_login_theme():
    for page in (
        steam_auth.SUCCESS_PAGE,
        steam_auth.ERROR_PAGE,
        steam_auth.TIMEOUT_PAGE,
        steam_auth.BUSY_PAGE,
    ):
        assert 'href="/static/login.css"' in page
        assert "Panel de control <span>·</span> Nexo" in page


def test_steam_return_pages_keep_their_status_codes_and_theme(tmp_path: Path):
    from .test_steam_routes import idle_params, make_client, request_return, steam_config

    cfg = steam_config(tmp_path)
    with make_client(cfg) as client:
        good = request_return(client, idle_params())
        bad = request_return(client, idle_params(state="otro-estado"))

    assert good.status_code == 200
    assert 'href="/static/login.css"' in good.text
    assert "Panel de control <span>·</span> Nexo" in good.text
    assert bad.status_code == 403
    assert 'href="/static/login.css"' in bad.text
    assert "Panel de control <span>·</span> Nexo" in bad.text
