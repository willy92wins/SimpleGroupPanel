"""Ficha única del personaje (SPEC-V3 §8 y §7; gate 6 de §14).

Todo con fuentes sintéticas y reloj inyectado: `players.db` de mentira,
`groups.json` del fixture (copia), foto del mod escrita a mano, ADM persistido
con eventos sintéticos y `panel.db` temporal. Nada de red real (RCon se
monkeypatchea) y nada de `time.sleep`.

El principal se pone con un middleware ASGI de test que escribe
`request.state.principal` antes de enrutar; `deps.current_principal` lo devuelve
tal cual (§ contrato de autorización).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, card, identity, identitymap, perms, users
from sgpanel.app import Panel, create_app
from sgpanel.deps import Principal
from sgpanel.sources import admstore
from sgpanel.sources.adm import AdmEvent

from .conftest import FIXTURES, make_config
from .fakemod import photo_inventory

STEAM_A = "76561190000000001"  # la cuenta propia
STEAM_B = "76561190000000002"  # otro jugador
STEAM_C = "76561190000000003"  # jugador sin grupo
STEAM_D = "76561190000000004"  # sin ninguna fuente

GROUP_ID = "grp_167104_167104_96732_000001"

NOW = dt.datetime(2026, 12, 10, 16, 0, 0, tzinfo=dt.timezone.utc).timestamp()
DAY = 86400.0

HEADER = "AdminLog started on 2026-12-10 at 10:00:00"
ADM_FILE = "DayZServer_2026-12-10_10-00-00.ADM"

ADMIN_KEYS = {
    "incidents.view": {"incidents", "build_blocked_30d"},
    "audit.view": {"admin_actions"},
    "inventory.view": {"inventory_ops"},
}


# -- utilidades -------------------------------------------------------------


def principal(
    steam64: str = STEAM_A,
    *,
    name: str = "Tester",
    owner: bool = False,
    granted: tuple[str, ...] = (),
    session: str = "s1",
) -> Principal:
    return Principal(
        steam64=steam64,
        session_id=session,
        kind="steam",
        owner=owner,
        perms=perms.effective(granted, owner),
        ip="10.0.0.7",
        name=name,
    )


def uid_of(steam64: str) -> str:
    return identity.steam64_to_uid(steam64)


def make_players_db(path: Path, alive_by_steam: dict[str, int | None]) -> Path:
    """`players.db` mínimo: Id, Alive, UID, Data (lo único que lee `playersdb`)."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE Players (Id INTEGER PRIMARY KEY, Alive INTEGER, UID TEXT, Data BLOB)"
        )
        for index, (steam64, alive) in enumerate(alive_by_steam.items(), start=1):
            conn.execute(
                "INSERT INTO Players (Id, Alive, UID, Data) VALUES (?, ?, ?, ?)",
                (index, alive, uid_of(steam64), b"blob"),
            )
        conn.commit()
    finally:
        conn.close()
    return path


def write_photo(
    profile: Path,
    steam64: str,
    *,
    taken_at: float | None = NOW - 3600.0,
    alive: bool = True,
    source: str = "disconnect",
    pos: list[float] | None = None,
) -> Path:
    """Foto del mod en el layout real (`SimpleGroup/admin/snapshots/`)."""
    doc = photo_inventory(steam64)
    doc["player"]["alive"] = alive
    if pos is not None:
        doc["player"]["pos"] = list(pos)
    if taken_at is not None:
        doc["taken_at"] = taken_at
    doc["source"] = source
    directory = profile / "SimpleGroup" / "admin" / "snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{steam64}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def seed_adm(
    db: Path,
    steam64: str,
    *,
    name: str = "Dev",
    connected: bool = True,
    position: tuple[float, float, float] = (100.0, 50.0, 200.0),
    at: float = NOW,
) -> str:
    """Generación vigente con una desconexión y, si toca, una conexión al final."""
    generation = admstore.generation_of(ADM_FILE, HEADER)
    base = dt.datetime.fromtimestamp(at, dt.timezone.utc)
    events = [
        AdmEvent(
            at=base - dt.timedelta(hours=2),
            name=name,
            uid=uid_of(steam64),
            kind="connected",
            text="is connected",
            position=None,
        ),
        AdmEvent(
            at=base - dt.timedelta(hours=1),
            name=name,
            uid=uid_of(steam64),
            kind="disconnected",
            text="has been disconnected",
            position=position,
        ),
    ]
    if connected:
        events.append(
            AdmEvent(
                at=base - dt.timedelta(minutes=30),
                name=name,
                uid=uid_of(steam64),
                kind="connected",
                text="is connected",
                position=position,
            )
        )
    admstore.ingest(db, ADM_FILE, generation, events)
    return generation


def seed_incident(db: Path, value: str, *, rule: str = "build_blocked_daily") -> int:
    return audit.create_incident(
        db,
        rule=rule,
        severity="warning",
        entity_kind="player",
        entity_key=f"player:{value}",
        title="incidencia sintética",
        evidence={"steam64": value},
        at=NOW,
    )


def seed_rule_incident(
    db: Path,
    value: str,
    *,
    rule: str,
    evidence: dict[str, Any],
    severity: str = "warning",
    close: str | None = None,
) -> int:
    """Incidencia de una regla concreta; `close` la cierra en nombre de ese actor."""
    incident_id = audit.create_incident(
        db,
        rule=rule,
        severity=severity,
        entity_kind="player",
        entity_key=f"player:{value}",
        title="incidencia sintética",
        evidence=evidence,
        at=NOW,
    )
    if close is not None:
        audit.close_incident(db, incident_id, by=close, note="revisada", at=NOW + 5.0)
    return incident_id


def seed_admin_action(db: Path, steam64: str, *, action: str = "kick") -> None:
    audit.log_v3(
        db,
        action,
        steam64=steam64,
        session_id="s-admin",
        ip="10.0.0.9",
        target=STEAM_C,
        at=NOW,
    )


def seed_inventory_op(db: Path, steam64: str) -> str:
    order_id = "0" * 31 + "1"
    audit.begin_inventory_op(db, order_id, "tester", steam64, "inventory_snapshot", at=NOW)
    audit.finish_inventory_op(db, order_id, "ok", 6, at=NOW)
    return order_id


def seed_build_blocked(db: Path, steam64: str, count: int, *, at: float = NOW - 100.0) -> None:
    audit.add_event(
        db,
        file="eventos.jsonl",
        pos=int(at),
        at=at,
        t="2026-12-10T10:00:00Z",
        kind="build_blocked",
        uid=steam64,
        payload=json.dumps({"v": 1, "count": count}),
    )


def tree(root: Path) -> dict[str, tuple[int, int]]:
    """Estado observable de un árbol: tamaño y mtime de cada entrada."""
    entries: dict[str, tuple[int, int]] = {}
    for path in sorted(root.rglob("*")):
        stat = path.stat()
        entries[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns)
    return entries


# -- entorno ----------------------------------------------------------------


class Env:
    """Config + panel.db + perfil del servidor de un test."""

    def __init__(self, tmp_path: Path, *, alive: dict[str, int | None] | None = None):
        self.tmp_path = tmp_path
        self.profile = tmp_path / "profile"
        self.profile.mkdir()
        # Layout real del mod: `<profile>/SimpleGroup/...` (adminqueue.admin_dir).
        self.mod = self.profile / "SimpleGroup"
        self.mod.mkdir()
        shutil.copy2(FIXTURES / "groups.json", self.mod / "groups.json")
        self.players_db = make_players_db(
            tmp_path / "players.db",
            {STEAM_A: 1, STEAM_B: 1} if alive is None else alive,
        )
        self.cfg = make_config(tmp_path, profile_dir=self.profile, players_db=self.players_db)
        self.cfg.rcon.timeout = 0.05
        self.db = self.cfg.db_path
        audit.init_db(self.db)
        admstore.init(self.db)
        identitymap.init(self.db)

    def build(self, who: Principal, steam64: str = STEAM_A, **kwargs: Any) -> dict:
        return card.build(self.cfg, self.db, who, steam64, NOW, **kwargs)

    def inbox(self) -> Path:
        return self.mod / "admin" / "inbox"


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


# -- middleware de test: el principal lo pone el test ------------------------


class _PrincipalMiddleware:
    """ASGI puro: deja `request.state.principal` antes de llegar a las rutas."""

    def __init__(self, app, principal: Principal):
        self.app = app
        self.principal = principal

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope.setdefault("state", {})["principal"] = self.principal
        await self.app(scope, receive, send)


@contextlib.contextmanager
def client_as(cfg, who: Principal):
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    app.add_middleware(_PrincipalMiddleware, principal=who)
    with TestClient(app, base_url="https://testserver") as client:
        yield client


@pytest.fixture(autouse=True)
def no_rcon(monkeypatch):
    """Sin red en los tests de ruta: RCon no responde y no bloquea."""
    monkeypatch.setattr(Panel, "rcon_snapshot", lambda self, force=False: ([], ""))


# -- la ficha propia --------------------------------------------------------


def test_own_card_matches_the_contract(env: Env) -> None:
    write_photo(env.profile, STEAM_A, pos=[1.0, 2.0, 3.0])
    seed_adm(env.db, STEAM_A, name="Dev")

    body = env.build(principal(STEAM_A, name="Dev"))

    assert list(body) == [
        "steam64",
        "uid",
        "name",
        "self",
        "alive",
        "online",
        "last_disconnect",
        "equipment",
        "group",
        "stats",
        "actions",
    ]
    assert body["steam64"] == STEAM_A and body["uid"] == uid_of(STEAM_A)
    assert body["self"] is True
    assert body["alive"] is True
    assert body["online"] is True  # última entrada del ADM: connected
    assert body["group"] == {"id": GROUP_ID, "name": "Nexo", "role": "leader", "tier": 3}
    assert body["equipment"]["count"] == 6
    assert body["equipment"]["items"]["player"]["steam64"] == STEAM_A
    assert body["equipment"]["stale"] is False
    assert body["actions"] == []  # sin permisos no hay acciones


def test_own_card_without_permissions_has_no_admin_block(env: Env) -> None:
    write_photo(env.profile, STEAM_A)
    seed_incident(env.db, STEAM_A)
    seed_admin_action(env.db, STEAM_A)
    seed_inventory_op(env.db, STEAM_A)

    body = env.build(principal(STEAM_A))

    assert "admin" not in body
    text = json.dumps(body)
    assert STEAM_B not in text and STEAM_C not in text
    # Tampoco el Steam64 propio ajeno a los bloques esperados: uid, jugador de la
    # foto y nada más (la lista de miembros del grupo no va en la ficha).
    assert body["group"].get("members") is None


def test_own_card_needs_no_mod_order_and_writes_nothing(env: Env) -> None:
    write_photo(env.profile, STEAM_A)
    env.inbox().mkdir(parents=True)
    (env.inbox() / "orden.json").write_bytes(b"{}")
    before = tree(env.profile)

    body = env.build(principal(STEAM_A, owner=True))

    assert body["equipment"] is not None
    assert tree(env.profile) == before
    assert sorted(path.name for path in env.inbox().iterdir()) == ["orden.json"]


def test_own_position_is_always_visible(env: Env) -> None:
    seed_adm(env.db, STEAM_A, position=(111.0, 22.0, 333.0))

    body = env.build(principal(STEAM_A))

    assert body["last_disconnect"]["source"] == "adm"
    assert body["last_disconnect"]["pos"] == [111.0, 22.0, 333.0]


# -- permisos: cada uno su bloque -------------------------------------------


@pytest.mark.parametrize(
    "granted,expected",
    [
        (( "players.view",), set()),
        (("players.view", "incidents.view"), ADMIN_KEYS["incidents.view"]),
        (("players.view", "audit.view"), ADMIN_KEYS["audit.view"]),
        (("players.view", "inventory.view"), ADMIN_KEYS["inventory.view"]),
        (
            ("players.view", "incidents.view", "audit.view", "inventory.view"),
            ADMIN_KEYS["incidents.view"] | ADMIN_KEYS["audit.view"] | ADMIN_KEYS["inventory.view"],
        ),
    ],
)
def test_admin_block_shows_only_its_permissions(
    env: Env, granted: tuple[str, ...], expected: set[str]
) -> None:
    write_photo(env.profile, STEAM_B)
    seed_incident(env.db, STEAM_B)
    seed_admin_action(env.db, STEAM_B)
    seed_inventory_op(env.db, STEAM_B)
    seed_build_blocked(env.db, STEAM_B, 2)

    body = env.build(principal(STEAM_A, granted=granted), STEAM_B)

    if not expected:
        assert "admin" not in body
        return
    assert set(body["admin"]) == expected
    if "incidents" in expected:
        assert [item["title"] for item in body["admin"]["incidents"]] == ["incidencia sintética"]
        assert body["admin"]["build_blocked_30d"] == 2
    if "admin_actions" in expected:
        assert [row["action"] for row in body["admin"]["admin_actions"]] == ["kick"]
    if "inventory_ops" in expected:
        assert body["admin"]["inventory_ops"][0]["result"] == "ok"


@pytest.mark.parametrize(
    "granted,action",
    [
        (("players.kick",), "kick"),
        (("players.ban",), "ban"),
        (("players.reset",), "reset"),
        (("inventory.view",), "inventory.snapshot"),
        (("inventory.edit",), "inventory.edit"),
        ((), None),
    ],
)
def test_actions_follow_permissions(env: Env, granted: tuple[str, ...], action: str | None) -> None:
    body = env.build(principal(STEAM_A, granted=granted))
    assert body["actions"] == ([action] if action else [])


def test_owner_has_every_action(env: Env) -> None:
    body = env.build(principal(STEAM_A, owner=True))
    assert body["actions"] == ["kick", "ban", "reset", "inventory.snapshot", "inventory.edit"]


# -- bloques que no se pueden ver: omitidos ---------------------------------


def test_equipment_of_a_third_party_needs_inventory_view(env: Env) -> None:
    write_photo(env.profile, STEAM_B)

    without = env.build(principal(STEAM_A, granted=("players.view",)), STEAM_B)
    assert "equipment" not in without
    assert without["last_disconnect"]["source"] == "snapshot"  # la hora sí

    with_view = env.build(principal(STEAM_A, granted=("players.view", "inventory.view")), STEAM_B)
    assert with_view["equipment"]["count"] == 6


def test_foreign_position_needs_map_view(env: Env) -> None:
    seed_adm(env.db, STEAM_B, position=(7.0, 8.0, 9.0))

    without = env.build(principal(STEAM_A, granted=("players.view",)), STEAM_B)
    assert without["last_disconnect"]["source"] == "adm"
    assert without["last_disconnect"]["pos"] is None

    with_map = env.build(principal(STEAM_A, granted=("players.view", "map.view")), STEAM_B)
    assert with_map["last_disconnect"]["pos"] == [7.0, 8.0, 9.0]


# -- stale ------------------------------------------------------------------


def test_photo_is_stale_after_seven_days(env: Env) -> None:
    write_photo(env.profile, STEAM_A, taken_at=NOW - 8 * DAY)
    body = env.build(principal(STEAM_A))
    assert body["equipment"]["stale"] is True


def test_photo_of_the_living_is_not_stale(env: Env) -> None:
    write_photo(env.profile, STEAM_A, taken_at=NOW - DAY)
    body = env.build(principal(STEAM_A))
    assert body["equipment"]["stale"] is False


def test_photo_is_stale_when_the_player_died_after_it(tmp_path: Path) -> None:
    # `players.db` dice Alive=0 y la foto se tomó con el jugador vivo.
    env = Env(tmp_path, alive={STEAM_A: 0, STEAM_B: 1})
    write_photo(env.profile, STEAM_A, taken_at=NOW - 3600.0, alive=True)

    body = env.build(principal(STEAM_A))

    assert body["alive"] is False
    assert body["equipment"]["stale"] is True


def test_photo_taken_already_dead_is_not_stale_by_death(tmp_path: Path) -> None:
    env = Env(tmp_path, alive={STEAM_A: 0, STEAM_B: 1})
    write_photo(env.profile, STEAM_A, taken_at=NOW - 3600.0, alive=False)

    body = env.build(principal(STEAM_A))

    assert body["alive"] is False
    assert body["equipment"]["stale"] is False  # no es anterior a la muerte


# -- fuentes caídas ---------------------------------------------------------


def test_failed_sources_become_null(tmp_path: Path) -> None:
    """Sin players.db, sin foto, sin ADM y con groups.json ilegible: la ficha sale."""
    env = Env(tmp_path)
    env.cfg.dayz.players_db = tmp_path / "no-existe.db"
    (env.mod / "groups.json").write_bytes(b"{ esto no es json")

    body = env.build(principal(STEAM_A))

    assert body["alive"] is None
    assert body["online"] is None
    assert body["equipment"] is None
    assert body["group"] is None
    assert body["stats"] is not None  # el ADM vacío da claves nulas, no rompe
    assert body["stats"]["connections_30d"] == 0
    assert body["last_disconnect"] is None
    assert body["name"] == "Tester"  # del principal: no hay otra fuente


def test_unknown_player_has_empty_stats(env: Env) -> None:
    body = env.build(
        principal(STEAM_A, granted=("players.view", "inventory.view")), STEAM_D
    )
    assert body["uid"] == uid_of(STEAM_D)
    assert body["alive"] is None
    assert body["equipment"] is None
    assert body["group"] is None
    assert body["stats"]["names"] == []


def test_equipment_falls_back_to_the_saved_photo_row(env: Env) -> None:
    """Sin foto en el perfil, la última de `inventory_photos` (V2b)."""
    audit.save_inventory_photo(
        env.db, STEAM_A, photo_inventory(STEAM_A), source="disconnect", at=NOW - 600.0
    )

    body = env.build(principal(STEAM_A))

    assert body["equipment"]["count"] == 6
    assert body["equipment"]["taken_at"] == "2026-12-10T15:50:00Z"
    assert body["last_disconnect"] == {
        "at": "2026-12-10T15:50:00Z",
        "pos": [6712.5, 142.3, 2510.7],
        "source": "snapshot",
    }


# -- identidad: jugador sin grupo -------------------------------------------


def test_player_without_group_is_resolved_by_uid_map(env: Env) -> None:
    identitymap.remember(env.db, STEAM_C, "event", NOW)
    seed_adm(env.db, STEAM_C, name="Carol")
    seed_incident(env.db, uid_of(STEAM_C))

    body = env.build(
        principal(STEAM_A, granted=("players.view", "incidents.view")),
        STEAM_C,
    )

    assert body["uid"] == uid_of(STEAM_C)
    assert body["group"] is None
    assert body["name"] == "Carol"
    assert body["stats"]["names"] == ["Carol"]
    assert body["online"] is True
    assert len(body["admin"]["incidents"]) == 1


def test_incident_keyed_by_a_mapped_uid_is_linked(env: Env) -> None:
    """`uid_map` es el puente entre un UID del ADM y el Steam64 de la ficha."""
    other_uid = "OtroUIDqueNoSaleDeLaFormula000000000000000="
    conn = sqlite3.connect(str(env.db))
    try:
        conn.execute(
            "INSERT INTO uid_map (uid, steam64, source, seen_at) VALUES (?, ?, 'event', ?)",
            (other_uid, STEAM_C, NOW),
        )
        conn.commit()
    finally:
        conn.close()
    seed_incident(env.db, other_uid)

    body = env.build(
        principal(STEAM_A, granted=("players.view", "incidents.view")),
        STEAM_C,
    )

    assert [item["title"] for item in body["admin"]["incidents"]] == ["incidencia sintética"]


def test_generation_rotation_decides_online(env: Env) -> None:
    seed_adm(env.db, STEAM_A, connected=False)
    assert env.build(principal(STEAM_A))["online"] is False

    # Otra generación más nueva sin eventos de este UID: no está jugando, pero
    # tampoco se sabe nada de ella.
    rotated = admstore.generation_of("DayZServer_2026-12-10_14-00-00.ADM", HEADER + " ")
    admstore.ingest(
        env.db,
        "DayZServer_2026-12-10_14-00-00.ADM",
        rotated,
        [
            AdmEvent(
                at=dt.datetime.fromtimestamp(NOW, dt.timezone.utc) + dt.timedelta(minutes=5),
                name="Otro",
                uid=uid_of(STEAM_B),
                kind="connected",
                text="is connected",
            )
        ],
    )
    assert env.build(principal(STEAM_A))["online"] is None


def test_injected_online_wins_over_adm(env: Env) -> None:
    seed_adm(env.db, STEAM_A, connected=True)
    assert env.build(principal(STEAM_A), online=False)["online"] is False


# -- rutas ------------------------------------------------------------------


def test_me_card_is_self(env: Env) -> None:
    write_photo(env.profile, STEAM_A)
    with client_as(env.cfg, principal(STEAM_A, name="Dev")) as client:
        response = client.get("/api/me/card")
    assert response.status_code == 200
    body = response.json()
    assert body["self"] is True and body["steam64"] == STEAM_A
    assert "admin" not in body


def test_me_card_in_password_mode_is_404(env: Env) -> None:
    without_steam = Principal("", "s2", "password", True, frozenset(perms.PERMISSIONS), "10.0.0.7")
    with client_as(env.cfg, without_steam) as client:
        response = client.get("/api/me/card")
    assert response.status_code == 404


def test_player_card_policy(env: Env) -> None:
    with client_as(env.cfg, principal(STEAM_A)) as client:
        own = client.get(f"/api/players/{STEAM_A}/card")
        foreign = client.get(f"/api/players/{STEAM_B}/card")
        invalid = client.get("/api/players/no-es-un-steam64/card")

    assert own.status_code == 200 and own.json()["self"] is True
    assert foreign.status_code == 403
    assert foreign.json() == {"detail": "permiso requerido: players.view"}
    assert invalid.status_code == 400


def test_player_card_with_players_view(env: Env) -> None:
    write_photo(env.profile, STEAM_B)
    with client_as(env.cfg, principal(STEAM_A, granted=("players.view",))) as client:
        response = client.get(f"/api/players/{STEAM_B}/card")
    assert response.status_code == 200
    body = response.json()
    assert body["steam64"] == STEAM_B and body["self"] is False
    assert "equipment" not in body  # sin inventory.view


def test_opening_a_foreign_card_is_audited_once(env: Env) -> None:
    with client_as(env.cfg, principal(STEAM_A, granted=("players.view",), session="sess-9")) as c:
        assert c.get(f"/api/players/{STEAM_B}/card").status_code == 200
        assert c.get(f"/api/players/{STEAM_B}/card").status_code == 200
        assert c.get("/api/me/card").status_code == 200

    rows = audit.query(env.db, action="card_view")
    assert len(rows) == 1  # una por sesión y objetivo cada 10 minutos
    assert rows[0]["steam64"] == STEAM_A
    assert rows[0]["session_id"] == "sess-9"
    assert rows[0]["target"] == STEAM_B


def test_own_card_read_is_not_audited(env: Env) -> None:
    with client_as(env.cfg, principal(STEAM_A)) as client:
        assert client.get("/api/me/card").status_code == 200
        assert client.get(f"/api/players/{STEAM_A}/card").status_code == 200
    assert audit.query(env.db, action="card_view") == []


def test_routes_write_nothing_in_inbox(env: Env) -> None:
    write_photo(env.profile, STEAM_A)
    env.inbox().mkdir(parents=True)
    before = tree(env.profile)
    with client_as(env.cfg, principal(STEAM_A, granted=("players.view",))) as client:
        client.get("/api/me/card")
        client.get(f"/api/players/{STEAM_A}/card")
        client.get(f"/api/players/{STEAM_B}/card")
    assert tree(env.profile) == before
    assert list(env.inbox().iterdir()) == []


# -- hallazgo 6 de Sol: la posición dentro de la foto de un tercero ----------

PHOTO_POS = [5120.25, 180.5, 9210.75]


def test_foreign_photo_hides_the_position_inside_the_equipment(env: Env) -> None:
    """Con `inventory.view` y sin `map.view`, la foto de otro no lleva posición."""
    write_photo(env.profile, STEAM_B, pos=PHOTO_POS, taken_at=NOW - 600.0)
    viewer = principal(STEAM_A, granted=("players.view", "inventory.view"))

    body = env.build(viewer, STEAM_B)

    assert body["equipment"]["items"]["player"]["steam64"] == STEAM_B
    assert "pos" not in body["equipment"]["items"]["player"]
    assert '"pos"' not in json.dumps(body["equipment"]["items"])
    assert body["last_disconnect"]["source"] == "snapshot"
    assert body["last_disconnect"]["pos"] is None


def test_foreign_photo_hides_any_other_nested_position(env: Env) -> None:
    """«Ninguna otra posición»: también las que no son `player.pos`."""
    path = write_photo(env.profile, STEAM_B, pos=PHOTO_POS, taken_at=NOW - 600.0)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["vehicle"] = {"type": "OffroadHatchback", "position": [7.0, 8.0, 9.0]}
    path.write_text(json.dumps(doc), encoding="utf-8")

    body = env.build(principal(STEAM_A, granted=("players.view", "inventory.view")), STEAM_B)

    text = json.dumps(body["equipment"]["items"])
    assert '"pos"' not in text and "position" not in text
    assert "OffroadHatchback" in text  # el resto de la foto se sirve igual


def test_foreign_photo_keeps_the_position_with_map_view(env: Env) -> None:
    write_photo(env.profile, STEAM_B, pos=PHOTO_POS, taken_at=NOW - 600.0)

    body = env.build(
        principal(STEAM_A, granted=("players.view", "inventory.view", "map.view")), STEAM_B
    )

    assert body["equipment"]["items"]["player"]["pos"] == PHOTO_POS
    assert body["last_disconnect"]["pos"] == PHOTO_POS


def test_own_photo_keeps_its_position(env: Env) -> None:
    write_photo(env.profile, STEAM_A, pos=PHOTO_POS, taken_at=NOW - 600.0)

    body = env.build(principal(STEAM_A))

    assert body["equipment"]["items"]["player"]["pos"] == PHOTO_POS


# -- hallazgo 7 de Sol: la ficha usa la proyección única de incidencias ------

CONFLICT_EVIDENCE = {
    "steam64": STEAM_B,
    "ips": ["203.0.113.9"],
    "sessions": [{"session_id": "sess-secreta", "ip": "203.0.113.9"}],
    "actions": [{"action": "card_view", "session_id": "sess-secreta"}],
    "overlap": {"first_iso": "2026-12-10T15:00:00Z", "last_iso": "2026-12-10T15:30:00Z"},
}


def test_card_hides_the_conflict_evidence_without_audit_view(env: Env) -> None:
    """`players.view` + `incidents.view` no bastan para la evidencia de §10."""
    seed_rule_incident(
        env.db,
        STEAM_B,
        rule="panel_while_playing",
        severity="critical",
        evidence=CONFLICT_EVIDENCE,
    )

    body = env.build(principal(STEAM_A, granted=("players.view", "incidents.view")), STEAM_B)

    incidents_block = body["admin"]["incidents"]
    assert [item["title"] for item in incidents_block] == ["incidencia sintética"]
    item = incidents_block[0]
    assert item["rule"] == "panel_while_playing"
    assert "evidence" not in item
    text = json.dumps(incidents_block)
    assert "203.0.113.9" not in text and "sess-secreta" not in text


def test_card_shows_the_conflict_evidence_with_audit_view(env: Env) -> None:
    seed_rule_incident(
        env.db,
        STEAM_B,
        rule="panel_while_playing",
        severity="critical",
        evidence=CONFLICT_EVIDENCE,
    )

    body = env.build(
        principal(STEAM_A, granted=("players.view", "incidents.view", "audit.view")), STEAM_B
    )

    assert body["admin"]["incidents"][0]["evidence"] == CONFLICT_EVIDENCE


def test_card_keeps_evidence_of_other_rules_without_audit_view(env: Env) -> None:
    seed_rule_incident(
        env.db,
        STEAM_B,
        rule="build_blocked_daily",
        evidence={"steam64": STEAM_B, "total": 22, "date": "2026-12-10"},
    )

    body = env.build(principal(STEAM_A, granted=("players.view", "incidents.view")), STEAM_B)

    assert body["admin"]["incidents"][0]["evidence"]["total"] == 22


def test_card_incident_keeps_the_player_entity(env: Env) -> None:
    """La ficha usa la misma proyección: la entidad sigue siendo el jugador."""
    seed_rule_incident(
        env.db,
        STEAM_B,
        rule="build_blocked_daily",
        evidence={"steam64": STEAM_B, "total": 22, "date": "2026-12-10"},
    )

    body = env.build(principal(STEAM_A, granted=("players.view", "incidents.view")), STEAM_B)

    assert body["admin"]["incidents"][0]["entity"] == {"kind": "player", "steam64": STEAM_B}


# -- hallazgo 8 de Sol (parte de incidencias): `closed_by` -------------------

CLOSED_BY_RAW = f"ip=10.1.2.3 session=abcd0000abcd0000 steam={STEAM_A}"


def test_closed_by_is_reduced_to_the_operator_name_without_audit_view(env: Env) -> None:
    users.init(env.db)
    users.record_login(env.db, STEAM_A, "Operadora", NOW - 3600.0)
    seed_rule_incident(env.db, STEAM_B, rule="save_failed", evidence={}, close=CLOSED_BY_RAW)

    body = env.build(principal(STEAM_A, granted=("players.view", "incidents.view")), STEAM_B)

    item = body["admin"]["incidents"][0]
    assert item["closed_by"] == "Operadora"
    text = json.dumps(body["admin"]["incidents"])
    assert "10.1.2.3" not in text
    assert "abcd0000abcd0000" not in text and "session=" not in text
    assert f"steam={STEAM_A}" not in text


def test_closed_by_keeps_the_actor_text_with_audit_view(env: Env) -> None:
    users.init(env.db)
    users.record_login(env.db, STEAM_A, "Operadora", NOW - 3600.0)
    seed_rule_incident(env.db, STEAM_B, rule="save_failed", evidence={}, close=CLOSED_BY_RAW)

    body = env.build(
        principal(STEAM_A, granted=("players.view", "incidents.view", "audit.view")), STEAM_B
    )

    assert body["admin"]["incidents"][0]["closed_by"] == CLOSED_BY_RAW


def test_closed_by_of_a_system_close_keeps_its_label(env: Env) -> None:
    """Un cierre del sistema ya es una etiqueta: ni nombre ni datos de operador."""
    seed_rule_incident(env.db, STEAM_B, rule="save_failed", evidence={}, close="system")

    body = env.build(principal(STEAM_A, granted=("players.view", "incidents.view")), STEAM_B)

    assert body["admin"]["incidents"][0]["closed_by"] == "system"


def test_closed_by_without_a_steam64_is_a_generic_label_without_audit_view(env: Env) -> None:
    """Un cierre de V2 (sin Steam64) no filtra IP ni sesión: etiqueta genérica."""
    seed_rule_incident(
        env.db,
        STEAM_B,
        rule="save_failed",
        evidence={},
        close="ip=198.51.100.4 session=eeee0000eeee0000",
    )

    body = env.build(principal(STEAM_A, granted=("players.view", "incidents.view")), STEAM_B)

    item = body["admin"]["incidents"][0]
    assert item["closed_by"] == "operador"
    assert "198.51.100.4" not in json.dumps(item)
