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

import asyncio
import contextlib
import importlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import pytest
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from sgpanel import audit, deps, inventory, perms, sessions, users
from sgpanel.app import create_app
from sgpanel.auditmodel import Actor, null_writer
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


def principal(
    *perms: str, owner: bool = False, steam64: str = STEAM64, session: str = "sess-matriz"
) -> deps.Principal:
    return deps.Principal(
        steam64=steam64,
        session_id=session,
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
def client_for(cfg: Config, who: deps.Principal, **app_kwargs: Any) -> Iterator[TestClient]:
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0, **app_kwargs)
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
    path: str  # plantilla con {steam64}, {guid}, {group_id}, {incident_id}, {order_id}, {tier_id}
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
    Route("map-loot-tier", "GET", "/api/map/loot-tiers/{tier_id}", "map.view"),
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
        tier_id="tier1",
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


# -- hallazgo 5 de Sol: la foto en curso no sale tras revocar ---------------

OWNER_STEAM64 = "76561190000000009"


def _owner_actor() -> Actor:
    return Actor(steam64=OWNER_STEAM64, session_id="sess-owner", ip="10.0.0.1")


def open_steam_session(
    cfg: Config, grants: tuple[str, ...], now: float
) -> deps.Principal:
    """Modo steam con sesión y concesiones reales: el `Principal` del inicio del POST."""
    cfg.auth.mode = "steam"
    users.init(cfg.db_path)
    sessions.init(cfg.db_path)
    users.record_login(cfg.db_path, STEAM64, "Matriz", now - 60.0)
    for perm in grants:
        users.grant(cfg.db_path, STEAM64, perm, _owner_actor(), now - 60.0, null_writer)
    _token, info = sessions.open_session(
        cfg.db_path, STEAM64, "steam", "10.1.2.3", "pytest", now - 30.0, null_writer
    )
    return deps.Principal(
        steam64=STEAM64,
        session_id=info.session_id,
        kind="steam",
        owner=False,
        perms=frozenset(grants),
        ip="10.1.2.3",
        name="Matriz",
    )


def _fake_await(monkeypatch: pytest.MonkeyPatch, revoke) -> None:
    """Sustituye la espera al mod: revoca lo que toque y devuelve un resultado válido."""

    async def await_result(cfg: Config, order_id: str, *, interval: float = 0.2):
        await asyncio.to_thread(revoke, cfg)  # lo hace otra persona, con su petición
        row = await asyncio.to_thread(audit.get_order, cfg.db_path, order_id)
        doc = {
            "m_Version": 2,
            "m_Id": order_id,
            "m_Result": "ok",
            "m_Detail": "",
            "m_Data": sample_inventory(STEAM64),
        }
        return row, doc

    monkeypatch.setattr(inventory, "await_result", await_result)


INVENTORY_CALLS: tuple[tuple[str, tuple[str, ...], str, dict[str, Any]], ...] = (
    ("snapshot", ("inventory.view",), "snapshot", {}),
    ("remove", ("inventory.edit", "inventory.view"), "remove", {"type": "AKM", "net": [21, 0], "confirm": True}),
    ("add", ("inventory.edit", "inventory.view"), "add", {"type": "Rag", "confirm": True}),
)


def _revoke_grant(cfg: Config) -> None:
    """El dueño retira `inventory.view` mientras la orden espera al mod."""
    users.revoke(cfg.db_path, STEAM64, "inventory.view", _owner_actor(), time.time(), null_writer)


def _close_session(cfg: Config) -> None:
    """El dueño cierra la sesión del solicitante mientras la orden espera."""
    conn = audit.connect(cfg.db_path)
    try:
        session_id = conn.execute(
            "SELECT session_id FROM user_sessions WHERE ended_at IS NULL"
        ).fetchone()["session_id"]
    finally:
        conn.close()
    sessions.close(cfg.db_path, str(session_id), "revoked", time.time(), _owner_actor(), null_writer)


@pytest.mark.parametrize(
    "revocation", [("grant", _revoke_grant), ("session", _close_session)], ids=["grant", "session"]
)
@pytest.mark.parametrize("route", INVENTORY_CALLS, ids=[item[0] for item in INVENTORY_CALLS])
def test_photo_is_withheld_when_the_permission_is_revoked_while_the_mod_waits(
    route: tuple[str, tuple[str, ...], str, dict[str, Any]],
    revocation: tuple[str, Callable[[Config], None]],
    tmp_path: Path,
    profile_copy: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _name, grants, path, payload = route
    _kind, revoke = revocation
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    who = open_steam_session(cfg, grants, now)
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})  # status.json: canal vivo
    _fake_await(monkeypatch, revoke)

    with client_for(cfg, who, clock=lambda: now) as client:
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/{path}", payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True, body
    assert "data" not in body and "source" not in body and "taken_at" not in body
    # El resultado de la orden sí se persiste: solo se retira la foto de ESTA respuesta.
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is not None


@pytest.mark.parametrize("route", INVENTORY_CALLS, ids=[item[0] for item in INVENTORY_CALLS])
def test_photo_still_arrives_when_the_session_keeps_its_permission(
    route: tuple[str, tuple[str, ...], str, dict[str, Any]],
    tmp_path: Path,
    profile_copy: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    name, grants, path, payload = route
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    who = open_steam_session(cfg, grants, now)
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})
    _fake_await(monkeypatch, lambda _cfg: None)

    with client_for(cfg, who, clock=lambda: now) as client:
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/{path}", payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and isinstance(body.get("data"), dict), body


# -- ronda 2 de Sol: sesión vencida, emergencia revocada y coordenadas ------

ABSOLUTE_S = 12 * 3600.0  # auth.absolute_hours = 12
PHOTO_POS = [6712.5, 142.3, 2510.7]  # `sample_inventory(STEAM64)["player"]["pos"]


def _seed_session(
    cfg: Config,
    session_id: str,
    *,
    kind: str = "steam",
    steam64: str = STEAM64,
    created_at: float,
    last_activity: float | None = None,
    grants: tuple[str, ...] = (),
) -> None:
    """Fila de `user_sessions` con horas a mano (el barrido no la ha tocado)."""
    sessions.init(cfg.db_path)
    if kind == "steam":
        # Cuenta y concesiones como las dejaría el login, para que la
        # revalidación encuentre algo que leer.
        users.init(cfg.db_path)
        users.record_login(cfg.db_path, steam64, "Matriz", created_at)
        for perm in grants:
            users.grant(
                cfg.db_path, steam64, perm, _owner_actor(), created_at + 1.0, null_writer
            )
    seen = created_at if last_activity is None else last_activity
    conn = audit.connect(cfg.db_path)
    try:
        conn.execute(
            "INSERT INTO user_sessions (session_id, token_hash, steam64, kind, ip, user_agent,"
            " created_at, last_activity, last_seen, ended_at, end_reason)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            (
                session_id,
                f"hash-{session_id}",
                steam64,
                kind,
                "10.1.2.3",
                "pytest-agent/1.0",
                created_at,
                seen,
                seen,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _await_with(monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]) -> None:
    """Sustituye la espera al mod por un resultado `ok` con `data` (foto de después)."""

    async def await_result(cfg: Config, order_id: str, *, interval: float = 0.2):
        row = await asyncio.to_thread(audit.get_order, cfg.db_path, order_id)
        doc = {
            "m_Version": 2,
            "m_Id": order_id,
            "m_Result": "ok",
            "m_Detail": "",
            "m_Data": data,
        }
        return row, doc

    monkeypatch.setattr(inventory, "await_result", await_result)


def _photo_with_nested_position() -> dict[str, Any]:
    """La foto de ejemplo más una posición anidada que no es `player.pos`."""
    data = sample_inventory(STEAM64)
    data["vehicle"] = {"type": "OffroadHatchback", "position": [7.0, 8.0, 9.0]}
    return data


@pytest.mark.parametrize(
    "route", INVENTORY_CALLS, ids=[item[0] for item in INVENTORY_CALLS]
)
def test_inventory_post_hides_foreign_positions_without_map_view(
    route: tuple[str, tuple[str, ...], str, dict[str, Any]],
    tmp_path: Path,
    profile_copy: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Hallazgo P1 de la ronda 2: ninguna `pos`/`position` de un tercero sin `map.view`."""
    _name, grants, path, payload = route
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    cfg.auth.mode = "steam"
    who = principal(*grants, steam64=OTHER_STEAM64, session="sess-coords")
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})
    _await_with(monkeypatch, _photo_with_nested_position())

    with client_for(cfg, who, clock=lambda: now, sweep_interval=0) as client:
        _seed_session(
            cfg, "sess-coords", steam64=OTHER_STEAM64, created_at=now - 30.0, grants=grants
        )
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/{path}", payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body.get("data"), dict), body
    assert body["data"]["player"]["steam64"] == STEAM64
    text = json.dumps(body["data"])
    assert '"pos"' not in text and "position" not in text
    assert "OffroadHatchback" in text, "el resto de la foto se sirve igual"
    # En la BD la foto se guarda completa.
    stored = audit.latest_inventory_photo(cfg.db_path, STEAM64)
    assert stored is not None
    assert stored["data"]["player"]["pos"] == PHOTO_POS
    assert stored["data"]["vehicle"]["position"] == [7.0, 8.0, 9.0]


def test_inventory_post_keeps_the_own_position_without_map_view(
    tmp_path: Path, profile_copy: Path, monkeypatch: pytest.MonkeyPatch
):
    """La posición propia no es información de terceros: viaja siempre."""
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    cfg.auth.mode = "steam"
    who = principal("inventory.view", session="sess-propia")
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})
    _await_with(monkeypatch, _photo_with_nested_position())

    with client_for(cfg, who, clock=lambda: now, sweep_interval=0) as client:
        _seed_session(
            cfg,
            "sess-propia",
            created_at=now - 30.0,
            grants=("inventory.view",),
        )
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/snapshot", {})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["player"]["pos"] == PHOTO_POS


def test_inventory_post_keeps_the_foreign_position_with_map_view(
    tmp_path: Path, profile_copy: Path, monkeypatch: pytest.MonkeyPatch
):
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    cfg.auth.mode = "steam"
    who = principal("inventory.view", "map.view", steam64=OTHER_STEAM64, session="sess-mapa")
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})
    _await_with(monkeypatch, _photo_with_nested_position())

    with client_for(cfg, who, clock=lambda: now, sweep_interval=0) as client:
        _seed_session(
            cfg,
            "sess-mapa",
            steam64=OTHER_STEAM64,
            created_at=now - 30.0,
            grants=("inventory.view", "map.view"),
        )
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/snapshot", {})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["player"]["pos"] == PHOTO_POS


def test_steam_session_expired_without_sweep_withholds_the_photo(
    tmp_path: Path, profile_copy: Path, monkeypatch: pytest.MonkeyPatch
):
    """Hallazgo P1 de la ronda 2: sesión vencida y aún sin `ended_at` → sin foto.

    El tope absoluto venció entre el `Depends` y la respuesta; el barrido todavía
    no ha escrito `ended_at`, así que solo la revalidación al responder lo ve.
    """
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    cfg.auth.mode = "steam"
    who = principal("inventory.view", session="sess-vencida")
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})
    _fake_await(monkeypatch, lambda _cfg: None)

    with client_for(cfg, who, clock=lambda: now, sweep_interval=0) as client:
        _seed_session(
            cfg,
            "sess-vencida",
            created_at=now - ABSOLUTE_S - 60.0,
            last_activity=now - 60.0,  # sin vencimiento por inactividad
            grants=("inventory.view",),
        )
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/snapshot", {})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"] == "ok"
    assert "data" not in body
    assert body["has_photo"] is False and body["photo_withheld"] == "permission"
    # La foto sí queda guardada: solo se retira de esta respuesta.
    assert audit.latest_inventory_photo(cfg.db_path, STEAM64) is not None


def test_emergency_session_revoked_during_the_wait_gets_no_photo(
    tmp_path: Path, profile_copy: Path, monkeypatch: pytest.MonkeyPatch
):
    """Hallazgo P1 de la ronda 2: el dueño cierra la sesión de emergencia al esperar."""
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    cfg.auth.mode = "steam"
    cfg.auth.emergency_link = True
    who = deps.Principal(
        steam64="",
        session_id="sess-emerg",
        kind="emergency",
        owner=True,
        perms=frozenset(perms.PERMISSIONS),
        ip="10.1.2.3",
    )
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})

    def revoke(cfg: Config) -> None:
        sessions.close(
            cfg.db_path, "sess-emerg", "revoked", time.time(), _owner_actor(), null_writer
        )

    _fake_await(monkeypatch, revoke)

    with client_for(cfg, who, clock=lambda: now, sweep_interval=0) as client:
        _seed_session(cfg, "sess-emerg", kind="emergency", steam64="", created_at=now - 30.0)
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/snapshot", {})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"] == "ok"
    assert "data" not in body
    assert body["has_photo"] is False and body["photo_withheld"] == "permission"


# -- hallazgo P2 de la ronda 2: recibo sin foto por permisos ----------------

@pytest.mark.parametrize("route", INVENTORY_CALLS[1:], ids=["remove", "add"])
def test_edit_receipt_keeps_applied_when_the_photo_is_withheld(
    route: tuple[str, tuple[str, ...], str, dict[str, Any]],
    tmp_path: Path,
    profile_copy: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """La edición se aplicó; la foto se omite por permisos y el recibo lo dice."""
    _name, grants, path, payload = route
    now = time.time()
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    who = open_steam_session(cfg, grants, now)
    FakeMod(profile_copy, players={STEAM64: {"state": "online"}})
    _fake_await(monkeypatch, _revoke_grant)

    with client_for(cfg, who, clock=lambda: now) as client:
        response = call(client, "POST", f"/api/players/{STEAM64}/inventory/{path}", payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["result"] == "ok"
    assert body["applied"] is True
    assert body["has_photo"] is False
    assert body["photo_withheld"] == "permission"
    assert "data" not in body


# -- hallazgo 8 de Sol (incidencias): `closed_by` ---------------------------

def _open_incident(cfg: Config, value: str) -> int:
    return audit.create_incident(
        cfg.db_path,
        rule="save_failed",
        severity="critical",
        entity_kind="player",
        entity_key=f"player:{value}",
        title="Fallo al guardar",
        evidence={"count": 2},
        at=1000.0,
    )


def _closed_incident(cfg: Config, closed_by: str, value: str = OTHER_STEAM64) -> int:
    incident_id = _open_incident(cfg, value)
    audit.close_incident(cfg.db_path, incident_id, by=closed_by, note="revisada", at=1001.0)
    return incident_id


def test_incidents_tray_redacts_closed_by_without_audit_view(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, OTHER_STEAM64, "Operadora", 1000.0)
    raw = f"ip=10.9.9.9 session=aaaa0000aaaa0000 steam={OTHER_STEAM64}"
    incident_id = _closed_incident(cfg, raw)

    with client_for(cfg, principal("incidents.view")) as client:
        listed = client.get("/api/incidents", params={"state": "closed"}).json()["incidents"]
    item = next(entry for entry in listed if entry["id"] == incident_id)
    assert item["closed_by"] == "Operadora"
    blob = json.dumps(listed)
    assert "10.9.9.9" not in blob and "session=" not in blob and f"steam={OTHER_STEAM64}" not in blob

    with client_for(cfg, principal("incidents.view", "audit.view")) as client:
        listed_raw = client.get("/api/incidents", params={"state": "closed"}).json()["incidents"]
    assert next(entry for entry in listed_raw if entry["id"] == incident_id)["closed_by"] == raw


def test_incident_close_response_redacts_closed_by_without_audit_view(
    tmp_path: Path, profile_copy: Path
):
    cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=1)
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, STEAM64, "Matriz", 1000.0)

    mine = _open_incident(cfg, STEAM64)
    with client_for(cfg, principal("incidents.manage")) as client:
        closed = call(client, "POST", f"/api/incidents/{mine}/close", {"note": "revisado"})

    assert closed.status_code == 200, closed.text
    item = closed.json()["incident"]
    assert item["closed_by"] == "Matriz"
    assert "session=" not in item["closed_by"] and "10.1.2.3" not in item["closed_by"]

    other = _open_incident(cfg, OTHER_STEAM64)
    with client_for(cfg, principal("incidents.manage", "audit.view")) as client:
        raw = call(client, "POST", f"/api/incidents/{other}/close", {"note": "revisado"})

    assert raw.status_code == 200, raw.text
    assert "session=" in raw.json()["incident"]["closed_by"]
