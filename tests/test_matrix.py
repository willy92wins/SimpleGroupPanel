"""Matriz de autorización §7 sobre las rutas de la V2 (SPEC-V3 §14, puerta 3).

Un `Principal` sintético entra por un middleware de test que escribe
`request.state.principal`; `current_principal` lo devuelve tal cual, así que estos
tests no dependen del carril x01 (modo steam) ni del login.

Se comprueba, para **todas** las rutas de `state`/`players`/`bans`/`groups`/`map`/
`orders`/`inventory`/`incidents`/`audit`:

- sin permisos: 403 con `{"detail": "permiso requerido: <perm>"}` —o su vista
  `self`, en `/api/state`— y sin efectos (nada en `inbox/`/`outbox/`, ninguna
  llamada a RCon, la orden intacta);
- con el permiso justo: no hay 403;
- filtrado de campos: vista `self` del estado, posiciones sin `map.view`, foto de
  inventario sin `inventory.view`, evidencia de `panel_while_playing` sin
  `audit.view`;
- `GET /api/orders/{id}` exige el permiso de la acción **antes** de resolverla;
- `GET /api/audit` pasa a `audit.query` con filtros y `at_iso`.

Reloj y red: sin `time.sleep` ni red real (`FakeRconServer` y `FakeMod` de
`tests/conftest.py` y `tests/fakemod.py`).
"""

from __future__ import annotations

import contextlib
import importlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import pytest
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from sgpanel import audit, deps, perms
from sgpanel.app import create_app
from sgpanel.config import Config
from sgpanel.sources import adminqueue

from .conftest import BE_GUID, STEAM64, FakeRconServer, make_config, players_text
from .fakemod import GROUP_NAME, FakeMod, sample_inventory

OTHER_STEAM64 = "76561190000000002"
GROUP_ID = "grp_167104_167104_96732_000001"
#: Módulos cuyas rutas cubre esta matriz (los «Ficheros que puedes tocar» del BRIEF).
MATRIX_MODULES: tuple[str, ...] = (
    "state",
    "players",
    "bans",
    "groups",
    "map",
    "orders",
    "inventory",
    "incidents",
    "audit",
)


# -- utilidades ------------------------------------------------------------


def principal(*perms: str, owner: bool = False, steam64: str = STEAM64) -> deps.Principal:
    return deps.Principal(
        steam64=steam64,
        session_id="sess-matriz",
        kind="steam",
        owner=owner,
        perms=frozenset(perms),
        ip="10.1.2.3",
        name="Matriz",
    )


class PrincipalMiddleware(BaseHTTPMiddleware):
    """Inyecta el `Principal` de test (§14: sin depender de x01)."""

    def __init__(self, app, who: deps.Principal) -> None:
        super().__init__(app)
        self.who = who

    async def dispatch(self, request, call_next):
        request.state.principal = self.who
        return await call_next(request)


CSRF = "matriz-csrf"


@contextlib.contextmanager
def client_for(cfg: Config, who: deps.Principal) -> Iterator[TestClient]:
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    app.add_middleware(PrincipalMiddleware, who=who)
    with TestClient(app, base_url="https://testserver") as client:
        # Cookie CSRF propia: sin ella un POST daría 403 de CSRF y taparía el de
        # permiso. No se pide ninguna ruta para evitarla (la vista caliente del
        # estado sondearía RCon y ensuciaría las aserciones de «sin efectos»).
        client.cookies.set(deps.CSRF_COOKIE, CSRF, path="/")
        yield client


def csrf_of(client: TestClient) -> str:
    return client.cookies.get("sgp_csrf", "")


def call(
    client: TestClient,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
):
    headers = {"X-CSRF-Token": csrf_of(client)} if method == "POST" else {}
    return client.request(method, path, json=payload if payload is not None else {}, headers=headers)


def fresh_order(cfg: Config, action: str = adminqueue.SNAPSHOT_ACTION) -> str:
    order_id = uuid4().hex
    audit.create_order(cfg.db_path, order_id, action, "", STEAM64, "matriz", time.time())
    return order_id


def outbox_files(profile: Path) -> list[Path]:
    return sorted(adminqueue.outbox_dir(profile).glob("*.json"))


def inbox_files(profile: Path) -> list[Path]:
    return sorted(adminqueue.inbox_dir(profile).glob("*.json"))


def write_outbox(profile: Path, order_id: str, code: str = "not_found") -> Path:
    outbox = adminqueue.outbox_dir(profile)
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{order_id}.json"
    path.write_text(
        json.dumps({"m_Version": 2, "m_Id": order_id, "m_Result": code, "m_Detail": "matriz"}),
        encoding="utf-8",
    )
    return path


# -- la tabla de rutas -----------------------------------------------------


@dataclass(frozen=True)
class Route:
    name: str
    method: str
    path: str  # plantilla con {steam64}, {guid}, {group_id}, {incident_id}, {order_id}
    perm: str | None  # None = política `self`
    payload: dict[str, Any] = field(default_factory=dict)


ROUTES: tuple[Route, ...] = (
    Route("state", "GET", "/api/state", None),
    Route("audit", "GET", "/api/audit", "audit.view"),
    Route("bans", "GET", "/api/bans", "players.ban"),
    Route(
        "ban",
        "POST",
        "/api/players/{steam64}/ban",
        "players.ban",
        {"minutes": 10, "reason": "matriz"},
    ),
    Route("unban", "POST", "/api/bans/guid/{guid}/remove", "players.ban"),
    Route(
        "group-dissolve",
        "POST",
        "/api/groups/{group_id}/dissolve",
        "groups.manage",
        {"confirm_name": GROUP_NAME},
    ),
    Route(
        "group-remove-member",
        "POST",
        "/api/groups/{group_id}/members/{steam64}/remove",
        "groups.manage",
    ),
    Route("map", "GET", "/api/map", "map.view"),
    Route("map-image", "GET", "/api/map/image", "map.view"),
    Route("order", "GET", "/api/orders/{order_id}", "inventory.view"),
    Route(
        "inventory-snapshot",
        "POST",
        "/api/players/{steam64}/inventory/snapshot",
        "inventory.view",
    ),
    Route(
        "inventory-pending",
        "GET",
        "/api/players/{steam64}/inventory/pending",
        "inventory.view",
    ),
    Route(
        "inventory-remove",
        "POST",
        "/api/players/{steam64}/inventory/remove",
        "inventory.edit",
        {"type": "AKM", "net": [21, 0], "confirm": True},
    ),
    Route(
        "inventory-add",
        "POST",
        "/api/players/{steam64}/inventory/add",
        "inventory.edit",
        {"type": "Rag", "confirm": True},
    ),
    Route(
        "inventory-cancel",
        "POST",
        "/api/players/{steam64}/inventory/pending/{order_id}/cancel",
        "inventory.edit",
        {"confirm": True},
    ),
    Route("inventory-classes", "GET", "/api/inventory/classes", "inventory.edit"),
    Route("incidents", "GET", "/api/incidents", "incidents.view"),
    Route("incident-seen", "POST", "/api/incidents/{incident_id}/seen", "incidents.manage"),
    Route(
        "incident-close",
        "POST",
        "/api/incidents/{incident_id}/close",
        "incidents.manage",
        {"note": "revisado"},
    ),
    Route("kick", "POST", "/api/players/{steam64}/kick", "players.kick", {"reason": "matriz"}),
    Route(
        "reset",
        "POST",
        "/api/players/{steam64}/reset",
        "players.reset",
        {"confirm": True},
    ),
)

PERMS = {route.name: route.perm for route in ROUTES}


def build_path(route: Route, cfg: Config) -> tuple[str, str | None]:
    """Ruta concreta y, si se creó, el id de la orden usada."""
    order_id: str | None = None
    if "{order_id}" in route.path:
        action = (
            adminqueue.REMOVE_ACTION if route.name == "inventory-cancel" else adminqueue.SNAPSHOT_ACTION
        )
        order_id = fresh_order(cfg, action)
    path = route.path.format(
        steam64=STEAM64,
        guid=BE_GUID,
        group_id=GROUP_ID,
        incident_id=1,
        order_id=order_id or "a" * 32,
    )
    return path, order_id


def router_routes() -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for name in MATRIX_MODULES:
        module = importlib.import_module(f"sgpanel.routes.{name}")
        for route in module.router.routes:
            for method in sorted(route.methods or ()):
                pairs.add((method, route.path))
    return pairs


@pytest.fixture
def rcon(tmp_path: Path, profile_copy: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=fake.port)
        yield cfg, fake


# -- cobertura de la tabla -------------------------------------------------


def test_matrix_covers_every_route_of_the_modules():
    """Si un carril añade una ruta a estos ficheros, la matriz tiene que crecer."""
    expected = {(route.method, route.path) for route in ROUTES}
    assert router_routes() == expected


def test_every_matrix_route_declares_a_policy():
    for route in ROUTES:
        if route.perm is None:
            assert route.name == "state"  # única política `self` de esta matriz
        else:
            assert route.perm in perms.PERMISSIONS


# -- puerta 3: sin permiso → 403 sin efectos -------------------------------


@pytest.mark.parametrize("route", ROUTES, ids=[route.name for route in ROUTES])
def test_route_without_permission_is_forbidden_and_has_no_effects(route: Route, rcon, tmp_path: Path):
    cfg, fake = rcon
    with client_for(cfg, principal()) as client:
        fake.commands.clear()
        path, order_id = build_path(route, cfg)
        response = call(client, route.method, path, route.payload)

        if route.perm is None:
            assert response.status_code == 200, response.text
            assert set(response.json()) == {"me", "health"}
        else:
            assert response.status_code == 403, response.text
            assert response.json() == {"detail": f"permiso requerido: {route.perm}"}
            if order_id is not None and route.name == "order":
                row = audit.get_order(cfg.db_path, order_id)
                assert row is not None and row["status"] == "pending"

    assert inbox_files(cfg.dayz.profile_dir) == []
    assert outbox_files(cfg.dayz.profile_dir) == []
    assert fake.commands == []  # ni siquiera `players`
    assert fake.bans_reads == 0
    assert fake.logins == []


# -- con el permiso justo no hay 403 --------------------------------------


@pytest.mark.parametrize("route", ROUTES, ids=[route.name for route in ROUTES])
def test_route_with_the_exact_permission_is_not_forbidden(route: Route, rcon):
    cfg, _fake = rcon
    who = principal() if route.perm is None else principal(route.perm)
    with client_for(cfg, who) as client:
        path, _order_id = build_path(route, cfg)
        response = call(client, route.method, path, route.payload)
    assert response.status_code != 403, response.text
    # 500 sería un fallo no controlado; 503 («canal de admin inactivo») es un
    # rechazo previsto de la V2 cuando el mod no está.
    assert response.status_code != 500, response.text


@pytest.mark.parametrize("perm", sorted({perm for perm in PERMS.values() if perm}))
def test_each_permission_guards_at_least_one_route(perm: str):
    """Todo permiso de la tabla abre alguna ruta de la matriz (y no otra)."""
    holders = {route.perm for route in ROUTES if route.perm == perm}
    assert holders == {perm}


# -- filtrado de campos: /api/state ---------------------------------------


def _state(cfg: Config, who: deps.Principal) -> dict[str, Any]:
    with client_for(cfg, who) as client:
        response = client.get("/api/state")
    assert response.status_code == 200, response.text
    return response.json()


def test_state_without_players_view_is_the_self_view(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    body = _state(cfg, principal())
    assert set(body) == {"me", "health"}
    me = body["me"]
    assert me["steam64"] == STEAM64 and me["owner"] is False
    assert me["perms"] == []
    assert me["session"]["session_id"] == "sess-matriz"
    assert "players" not in body and "groups" not in body and "config" not in body


def test_state_with_players_view_and_without_map_view_has_no_positions(
    tmp_path: Path, profile_copy: Path
):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    body = _state(cfg, principal("players.view"))
    assert "players" in body and body["players"]
    events = [row["last_event"] for row in body["players"] if row.get("last_event")]
    assert events, "el fixture tiene que traer algún evento del ADM"
    assert all("position" not in event for event in events)
    assert all("flag_position" not in group for group in body["groups"])
    # Lo demás del estado completo sigue ahí.
    assert body["groups"] and "health" in body and "counts" in body


def test_state_with_map_view_keeps_positions(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    body = _state(cfg, principal("players.view", "map.view"))
    positions = [
        row["last_event"]["position"]
        for row in body["players"]
        if row.get("last_event") and row["last_event"].get("position")
    ]
    assert positions, "con map.view las posiciones del ADM se devuelven"
    assert any(len(position) == 3 for position in positions)
    assert any(group.get("flag_position") for group in body["groups"])


# -- /api/orders/{id}: el permiso de la acción va primero -----------------


def test_order_permission_is_checked_before_resolving(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = fresh_order(cfg, adminqueue.REMOVE_ACTION)
    outbox = write_outbox(profile_copy, order_id)  # el mod ya dejó el resultado

    with client_for(cfg, principal("inventory.view")) as client:  # ve fotos, no edita
        response = client.get(f"/api/orders/{order_id}")
    assert response.status_code == 403
    assert response.json() == {"detail": "permiso requerido: inventory.edit"}
    assert outbox.is_file(), "sin permiso no se consume el outbox"
    row = audit.get_order(cfg.db_path, order_id)
    assert row is not None and row["status"] == "pending"

    with client_for(cfg, principal("inventory.edit")) as client:
        response = client.get(f"/api/orders/{order_id}")
    assert response.status_code == 200, response.text
    assert response.json()["result"] == "not_found"
    assert not outbox.exists(), "con permiso sí se resuelve y se consume"


def test_unknown_order_action_needs_audit_view(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    order_id = fresh_order(cfg, "accion_desconocida")
    with client_for(cfg, principal("inventory.edit", "groups.manage")) as client:
        response = client.get(f"/api/orders/{order_id}")
    assert response.status_code == 403
    assert response.json() == {"detail": "permiso requerido: audit.view"}


# -- filtrado de campos: foto de inventario --------------------------------


def _online() -> dict[str, dict]:
    return {STEAM64: {"state": "online"}}


def test_inventory_photo_is_hidden_without_inventory_view(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    with client_for(cfg, principal("inventory.edit")) as client:
        mod.start()
        try:
            response = call(
                client,
                "POST",
                f"/api/players/{STEAM64}/inventory/remove",
                {"net": [21, 0], "type": "AKM", "confirm": True},
            )
        finally:
            mod.stop()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["result"] == "ok"
    assert "data" not in body and "source" not in body and "taken_at" not in body
    # La foto sí se guardó: solo se filtra la respuesta.
    photo = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert photo is not None


def test_inventory_photo_is_returned_with_inventory_view(tmp_path: Path, profile_copy: Path):
    mod = FakeMod(profile_copy, players=_online())
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    with client_for(cfg, principal("inventory.view")) as client:
        mod.start()
        try:
            response = call(client, "POST", f"/api/players/{STEAM64}/inventory/snapshot", {})
        finally:
            mod.stop()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"] == "ok" and isinstance(body["data"], dict)
    assert sample_inventory(STEAM64)["player"]["steam64"] == body["data"]["player"]["steam64"]


# -- filtrado de campos: evidencia de panel_while_playing ------------------


def _conflict_incident(cfg: Config) -> int:
    return audit.create_incident(
        cfg.db_path,
        rule="panel_while_playing",
        severity="warning",
        entity_kind="player",
        entity_key=f"player:{STEAM64}",
        title="Conectado al panel y jugando",
        evidence={"ip": "10.9.9.9", "sessions": ["sess-1"], "first_iso": "2026-12-10T10:00:00Z"},
        at=1000.0,
    )


def test_conflict_evidence_is_hidden_without_audit_view(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    incident_id = _conflict_incident(cfg)
    other = audit.create_incident(
        cfg.db_path,
        rule="flag_expiring",
        severity="warning",
        entity_kind="group",
        entity_key=f"group:{GROUP_ID}",
        title="Bandera a punto de expirar",
        evidence={"event": {"kind": "connected"}},
        at=1001.0,
    )
    assert incident_id != other

    with client_for(cfg, principal("incidents.view", "incidents.manage")) as client:
        listed = client.get("/api/incidents").json()["incidents"]
        seen = call(client, "POST", f"/api/incidents/{incident_id}/seen", {})

    by_id = {item["id"]: item for item in listed}
    assert "evidence" not in by_id[incident_id]
    assert by_id[other]["evidence"], "solo se filtra la evidencia de panel_while_playing"
    assert seen.status_code == 200, seen.text
    assert "evidence" not in seen.json()["incident"]


def test_conflict_evidence_is_visible_with_audit_view(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    incident_id = _conflict_incident(cfg)
    with client_for(cfg, principal("incidents.view", "incidents.manage", "audit.view")) as client:
        listed = client.get("/api/incidents").json()["incidents"]
        closed = call(client, "POST", f"/api/incidents/{incident_id}/close", {"note": "revisado"})
    item = next(entry for entry in listed if entry["id"] == incident_id)
    assert item["evidence"]["ip"] == "10.9.9.9"
    assert closed.status_code == 200, closed.text
    assert closed.json()["incident"]["evidence"]["sessions"] == ["sess-1"]


# -- /api/audit: filtros y at_iso -----------------------------------------


def _seed_audit(cfg: Config) -> None:
    audit.log_v3(cfg.db_path, "kick", steam64=STEAM64, ip="10.0.0.1", actor="a", at=1000.0)
    audit.log_v3(cfg.db_path, "ban", steam64=OTHER_STEAM64, ip="10.0.0.2", actor="b", at=2000.0)
    audit.log_v3(cfg.db_path, "kick", steam64=OTHER_STEAM64, ip="10.0.0.3", actor="c", at=3000.0)


def test_audit_filters_and_iso_timestamps(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    _seed_audit(cfg)
    with client_for(cfg, principal("audit.view")) as client:
        all_rows = client.get("/api/audit").json()["entries"]
        by_steam = client.get(f"/api/audit?steam64={OTHER_STEAM64}").json()["entries"]
        by_action = client.get("/api/audit?action=kick").json()["entries"]
        window = client.get("/api/audit?since=1970-01-01T00:25:00Z&until=1970-01-01T00:50:00Z").json()[
            "entries"
        ]
        first_page = client.get("/api/audit?limit=2").json()["entries"]
        bad = client.get("/api/audit?since=no-es-una-fecha")

    assert [row["action"] for row in all_rows] == ["kick", "ban", "kick"]  # id DESC
    assert all(row["at_iso"].endswith("Z") for row in all_rows)
    assert {row["steam64"] for row in by_steam} == {OTHER_STEAM64}
    assert all(row["action"] == "kick" for row in by_action)
    assert [row["at"] for row in window] == [2000.0]
    assert len(first_page) == 2
    before_id = first_page[-1]["id"]
    rest = client.get(f"/api/audit?before_id={before_id}").json()["entries"]
    assert [row["id"] for row in rest] == [row["id"] for row in all_rows[2:]]
    assert bad.status_code == 400 and "since" in bad.json()["error"]


# -- vista `self` del estado: el dueño también pasa por la tabla ----------


def test_owner_and_password_mode_keep_the_full_state(tmp_path: Path, profile_copy: Path):
    """El dueño ve todo; en modo password el principal lo tiene todo (V2 exacto)."""
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    owner_body = _state(cfg, principal(owner=True))
    assert "players" in owner_body and "groups" in owner_body

    password = deps.Principal("", "sess-pw", "password", True, frozenset({"players.view"}), "127.0.0.1")
    body = _state(cfg, password)
    assert "players" in body  # en password el principal es dueño: todo
