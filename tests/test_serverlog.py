"""Eventos del servidor: parser puro, anillo, cableado con el tailer y la ruta.

BRIEF h2-events. Sin red y sin `time.sleep`: las líneas se fabrican con los
formatos documentados (vanilla vistos en ADM reales + StorageLogger) y el
`.ADM` del fixture se lee con el `AdmTailer` de verdad; el reloj de la ruta es
el del panel.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import deps
from sgpanel.app import create_app
from sgpanel.sources import adm, serverlog

from .conftest import FIXTURES, make_config

DATE = dt.date(2026, 12, 3)
UTC = dt.timezone.utc
DEV = "WZp_byq7TJ985mzZG0hKuPk86Hve32JiIAxUJDAAmQE="
ANA = "aCmkbGGjbvoEOXGJd7ayb9tbbk1JaGudM2p8oG7rLwg="
BERTO = "JL2qQ5PYSSI7tCs28PtW5a3amGbqF4Oam2oiye4sQXc="
DEV_STEAM = "76561190000000001"
ANA_STEAM = "76561190000000002"
BERTO_STEAM = "76561190000000003"
SAMPLE = FIXTURES / "serverlog"

STORAGE_PREFIX = f'[StorageLog] [{DEV_STEAM}] "Dev" [<8089.30, 3332.20, 6.63>] '


def _at(hms: str, text: str) -> str:
    return f"{hms} | {text}"


def _parse(line: str, date: dt.date = DATE) -> serverlog.ServerEvent | None:
    # Zona inyectada: el epoch esperado no depende del huso de la máquina.
    return serverlog.parse_line(date, line, UTC)


def _storage(action: str, body: str) -> serverlog.ServerEvent:
    line = f"18:00:10 | [StorageLog] [{action}] [{DEV_STEAM}] " f'"Dev" [<8089.30, 3332.20, 6.63>] {body}'
    event = _parse(line)
    assert event is not None, line
    return event


def _feed(lines: list[str], **kwargs: object) -> serverlog.ServerLog:
    registry = serverlog.ServerLog(zone=UTC, **kwargs)  # type: ignore[arg-type]
    registry.feed([(dt.datetime(2026, 12, 3, 18, 0, i % 60), line) for i, line in enumerate(lines)])
    return registry


# -- conexiones ------------------------------------------------------------


@pytest.mark.parametrize(
    "tail, kind, text",
    [
        ("is connecting", "connecting", "conectando"),
        ("is connected", "connected", "se conectó"),
        ("has been disconnected", "disconnected", "se desconectó"),
    ],
)
def test_connection_lines(tail: str, kind: str, text: str):
    event = _parse(_at("18:00:02", f'Player "Dev" (id={DEV} pos=<8090.86, 3332.24, 6.66>) {tail}'))
    assert event is not None
    assert (event.kind, event.category, event.name, event.uid) == (kind, "connection", "Dev", DEV)
    assert event.text == text
    # La posición es <x, z, altura>: se queda x y z (el mapa usa position[1] como z).
    assert event.pos == [8090.86, 3332.24]
    assert event.t == dt.datetime(2026, 12, 3, 18, 0, 2, tzinfo=UTC).timestamp()
    assert event.raw.startswith("18:00:02 | Player")


def test_connection_without_position():
    event = _parse(_at("18:00:01", f'Player "Dev" (id={DEV}) is connecting'))
    assert event is not None and event.pos is None


# -- interacción -----------------------------------------------------------


def test_emote_is_interaction():
    event = _parse(_at("18:00:05", f'Player "Dev" (id={DEV} pos=<1, 2, 3>) performed EmoteThroat'))
    assert event is not None
    assert (event.kind, event.category) == ("emote", "interaction")
    assert "EmoteThroat" in event.text


# -- muertes y golpes ------------------------------------------------------


HIT_DEATH = (
    "Player \"Dev\" (DEAD) (id={uid} pos=<4179.6, 7403.3, 288.4>)[HP: 0] hit by FallDamageHealth"
)
DIED_LINE = (
    "Player \"Dev\" (DEAD) (id={uid} pos=<4179.6, 7403.3, 288.4>) "
    "died. Stats> Water: 1234 Energy: 1234 Bleed sources: 0"
)


def _death_lines(at: dt.datetime, offset_second: int = 0) -> tuple[str, str]:
    hit = _at(at.strftime("%H:%M:%S"), HIT_DEATH.format(uid=DEV))
    died_at = at + dt.timedelta(seconds=offset_second)
    died = _at(died_at.strftime("%H:%M:%S"), DIED_LINE.format(uid=DEV))
    return hit, died


@pytest.mark.parametrize(
    "hit_first,offset",
    [(True, 0), (False, 0), (True, 1), (False, 1)],
    ids=["hit_antes", "died_antes", "hit_antes_segundo_siguiente", "died_antes_segundo_siguiente"],
)
def test_a_death_is_one_event_whatever_the_order(hit_first: bool, offset: int):
    """Una caída son dos líneas del ADM: un solo evento `death`, con causa."""
    at = dt.datetime(2026, 12, 3, 18, 1, 0)
    hit, died = _death_lines(at, offset)
    at_died = at + dt.timedelta(seconds=offset)
    lines = (
        [(at, hit), (at_died, died)]
        if hit_first
        else [(at_died, died), (at, hit)]
    )
    registry = serverlog.ServerLog(zone=UTC)
    registry.feed(lines)

    snapshot = registry.snapshot(limit=50)
    deaths = [event for event in snapshot["events"] if event["category"] == "death"]
    assert len(deaths) == 1
    assert deaths[0]["kind"] == "died"
    assert deaths[0]["text"] == "murió por FallDamageHealth"
    # El golpe mortal no sale ni como `death` ni como `hit`.
    assert not [event for event in snapshot["events"] if event["kind"] in ("hit_dead", "hit")]
    # Y los recuentos cuentan una muerte.
    assert snapshot["categories"]["death"] == 1
    assert snapshot["categories"]["hit"] == 0


def test_lethal_hit_without_died_line_is_not_published():
    """Sin `died` (fichero truncado) el golpe mortal tampoco se inventa como evento."""
    hit, _died = _death_lines(dt.datetime(2026, 12, 3, 18, 1, 0))
    registry = _feed([hit])
    snapshot = registry.snapshot(limit=10)
    assert snapshot["events"] == []
    assert snapshot["categories"]["death"] == 0


def test_died_line_with_a_different_player_keeps_its_hit_counted():
    """El golpe mortal se une solo con el `died` del mismo UID."""
    at = dt.datetime(2026, 12, 3, 18, 1, 0)
    hit = _at(at.strftime("%H:%M:%S"), HIT_DEATH.format(uid=DEV))
    other = _at(
        at.strftime("%H:%M:%S"),
        f'Player "Ana" (DEAD) (id={ANA} pos=<1, 2, 3>) died. Stats> Energy: 0',
    )
    registry = _feed([hit, other])
    kinds = sorted(event["kind"] for event in registry.snapshot(limit=10)["events"])
    assert kinds == ["died"]


def test_died_without_hit_is_unknown_cause():
    registry = _feed([_at("18:01:00", f'Player "Dev" (DEAD) (id={DEV} pos=<1, 2, 3>) died. Stats> Energy: 0')])
    (event,) = registry.snapshot(limit=10)["events"]
    assert (event["kind"], event["category"]) == ("died", "death")
    assert event["text"] == "murió (causa desconocida)"


def test_hit_without_death_is_hit():
    event = _parse(
        _at("18:00:50", f'Player "Dev" (id={DEV} pos=<1, 2, 3>)[HP: 87.5] hit by FallDamageHealth')
    )
    assert event is not None
    assert (event.kind, event.category) == ("hit", "hit")
    assert event.text == "golpeado por FallDamageHealth"


def test_hit_with_hp_zero_is_a_death():
    event = _parse(
        _at("18:01:00", f'Player "Dev" (DEAD) (id={DEV} pos=<1, 2, 3>)[HP: 0] hit by FallDamageHealth')
    )
    assert event is not None
    assert (event.kind, event.category) == ("hit_dead", "death")
    assert "FallDamageHealth" in event.text


def test_killed_by_player_with_weapon_and_distance():
    event = _parse(
        _at(
            "18:02:00",
            f'Player "Berto" (id={BERTO} pos=<12953.8, 8421.8, 5.6>) killed by Player "Ana" '
            f"(id={ANA} pos=<12940.1, 8410.2, 6.1>) with AKM from 45.2 meters",
        )
    )
    assert event is not None
    assert (event.kind, event.category, event.name) == ("killed", "death", "Berto")
    assert 'el jugador "Ana"' in event.text and "AKM" in event.text and "45.2 m" in event.text


def test_killed_by_zombie():
    event = _parse(
        _at("18:02:05", f'Player "Berto" (id={BERTO} pos=<1, 2, 3>) killed by ZmbM_CitizenASkinny_Blue')
    )
    assert event is not None and event.category == "death"
    assert "ZmbM_CitizenASkinny_Blue" in event.text


def test_hit_by_player_into_body_part():
    event = _parse(
        _at(
            "18:02:10",
            f'Player "Berto" (id={BERTO} pos=<1, 2, 3>) hit by Player "Ana" (id={ANA} pos=<4, 5, 6>) '
            "into Head(0) for 35 damage (Bullet_762x39) with AKM from 45 meters",
        )
    )
    assert event is not None
    assert event.category == "hit"
    assert 'el jugador "Ana"' in event.text and "AKM" in event.text


def test_hit_by_infected_converts_the_subject():
    event = _parse(_at("18:02:15", f'Player "Berto" (id={BERTO} pos=<1, 2, 3>) hit by Infected into LeftArm(0)'))
    assert event is not None and "un infectado" in event.text


@pytest.mark.parametrize(
    "tail, kind, fragment",
    [
        ("committed suicide", "suicide", "se suicidó"),
        ("bled out", "bled_out", "desangrado"),
    ],
)
def test_suicide_and_bled_out(tail: str, kind: str, fragment: str):
    event = _parse(_at("18:02:20", f'Player "Dev" (DEAD) (id={DEV} pos=<1, 2, 3>) {tail}'))
    assert event is not None
    assert (event.kind, event.category) == (kind, "death")
    assert fragment in event.text


# -- inconsciencia ---------------------------------------------------------


@pytest.mark.parametrize(
    "tail, kind",
    [("is unconscious", "unconscious"), ("regained consciousness", "conscious")],
)
def test_consciousness_lines_are_interactions(tail: str, kind: str):
    event = _parse(_at("18:02:40", f'Player "Dev" (id={DEV} pos=<1, 2, 3>) {tail}'))
    assert event is not None
    assert (event.kind, event.category) == (kind, "interaction")


# -- construcción y objetos vanilla ---------------------------------------


def test_built_and_dismantled_are_build():
    built = _parse(_at("18:02:55", f'Player "Dev" (id={DEV} pos=<1, 2, 3>) Built WoodenWall on Fence with Hammer'))
    dismantled = _parse(
        _at("18:03:00", f'Player "Dev" (id={DEV} pos=<1, 2, 3>) Dismantled WoodenWall from Fence with Hammer')
    )
    assert built is not None and dismantled is not None
    assert (built.kind, built.category) == ("built", "build")
    assert built.text == "construyó WoodenWall en Fence con Hammer"
    assert (dismantled.kind, dismantled.category) == ("dismantled", "build")
    assert dismantled.text == "desmontó WoodenWall de Fence con Hammer"


@pytest.mark.parametrize(
    "tail, kind, fragment",
    [("placed FenceKit", "placed", "colocó FenceKit"), ("Folded Fence", "folded", "plegó Fence")],
)
def test_placed_and_folded_are_items(tail: str, kind: str, fragment: str):
    event = _parse(_at("18:02:50", f'Player "Dev" (id={DEV} pos=<1, 2, 3>) {tail}'))
    assert event is not None
    assert (event.kind, event.category) == (kind, "item")
    assert event.text == fragment


# -- StorageLogger: un test por tipo de línea -----------------------------


@pytest.mark.parametrize(
    "action, body, kind, category, fragment",
    [
        (
            "ACTION",
            "ActionOpenBarrel on Barrel_Blue [<8089.3, 3332.2, 6.63>] at a distance of [1.55943] m.",
            "action",
            "interaction",
            "interactuó con Barrel_Blue (ActionOpenBarrel)",
        ),
        (
            "DETACH",
            "SparkPlug from PowerGenerator [<8089.3, 3332.2, 6.63>] (attached:SparkPlug) "
            "TO CHARACTER (hands) at a distance of [1.6641] m.",
            "detach",
            "item",
            "desenganchó SparkPlug de PowerGenerator",
        ),
        (
            "ATTACH",
            "SparkPlug from CHARACTER (hands) TO PowerGenerator [<8089.3, 3332.2, 6.63>] "
            "(attached:SparkPlug) at a distance of [1.6641] m.",
            "attach",
            "item",
            "enganchó SparkPlug en PowerGenerator",
        ),
        (
            "PICKUP",
            "Apple (125/125) from ground [<8089.31, 3332.18, 6.60>] TO CHARACTER (hands) "
            "at a distance of [1.41422] m.",
            "pickup",
            "item",
            "cogió Apple (125/125) del suelo",
        ),
        (
            "DROP",
            "Ammo_762x39 (20/20) from CHARACTER (hands) TO ground [<8089.30, 3332.19, 6.61>] "
            "at a distance of [0.00299072] m.",
            "drop",
            "item",
            "tiró Ammo_762x39 (20/20) al suelo",
        ),
        (
            "TAKE",
            "Mag_AKM_30Rnd (30/30) from WoodenCrate [<8089.29, 3332.21, 6.62>] (cargo) "
            "TO CHARACTER (cargo) at a distance of [1.2] m.",
            "take",
            "item",
            "sacó Mag_AKM_30Rnd (30/30) de WoodenCrate",
        ),
        (
            "PUT",
            "Ammo_762x39 (20/20) from CHARACTER (hands) TO Barrel_Blue [<8089.3, 3332.2, 6.63>] "
            "(cargo) at a distance of [1.1] m.",
            "put",
            "item",
            "guardó Ammo_762x39 (20/20) en Barrel_Blue",
        ),
        (
            "MOVE",
            "Apple (125/125) from WoodenCrate [<8089.29, 3332.21, 6.62>] (cargo) "
            "TO ground [<8089.30, 3332.19, 6.61>] at a distance of [1.58136] / [0.016191] m.",
            "move",
            "item",
            "movió Apple (125/125) de WoodenCrate al suelo",
        ),
        (
            "MOVE?nearest",
            "WoodenCrate +1 items inside from UndergroundStash [<8089.29, 3332.21, 6.62>] (cargo) "
            "TO ground [<8089.30, 3332.19, 6.61>] at a distance of [1.80407] / [1.80278] m.",
            "move_nearest",
            "item",
            "movió WoodenCrate +1 items inside de UndergroundStash al suelo",
        ),
    ],
)
def test_storage_lines(action: str, body: str, kind: str, category: str, fragment: str):
    event = _storage(action, body)
    assert (event.kind, event.category) == (kind, category)
    assert event.text == fragment
    assert (event.steam64, event.name) == (DEV_STEAM, "Dev")
    assert event.uid == DEV  # el UID del motor se deriva del Steam64 (identity.steam64_to_uid)
    assert event.pos == [8089.30, 3332.20]
    assert event.raw.startswith(f"18:00:10 | [StorageLog] [{action}]")


def test_storage_suspicious_is_marked_and_kept_in_raw():
    event = _storage(
        "DROP",
        "Rag (1/1) from CHARACTER (hands) TO ground [<8089.30, 3332.19, 6.61>] "
        "at a distance of [0.5] m. [SUSPICIOUS]",
    )
    assert event.category == "item"
    assert event.text.endswith("(sospechoso)")
    assert "[SUSPICIOUS]" in event.raw


def test_unknown_storage_action_is_an_item_line():
    event = _storage(
        "FLIP",
        "Fence from ground [<8089.30, 3332.19, 6.61>] TO ground [<8089.31, 3332.18, 6.60>] "
        "at a distance of [2.0] m.",
    )
    assert (event.kind, event.category) == ("flip", "item")
    assert event.text.startswith("flip: Fence")


def test_malformed_storage_line_does_not_crash():
    event = _parse(_at("18:00:10", "[StorageLog] sin corchetes"))
    assert event is not None and event.category == "other"


# -- líneas desconocidas y rotas ------------------------------------------


def test_unknown_line_is_other_and_keeps_its_raw():
    line = _at("18:04:00", "[COT] tick 4242")
    event = _parse(line)
    assert event is not None
    assert (event.kind, event.category) == ("other", "other")
    assert "tick 4242" in event.text
    assert event.raw == line


def test_unknown_player_tail_keeps_name_and_is_other():
    event = _parse(_at("18:04:03", f'Player "Berto" (id={BERTO} pos=<1.0, 2.0, 3.0>) did something unknown'))
    assert event is not None
    assert (event.category, event.name, event.pos) == ("other", "Berto", [1.0, 2.0])


def test_lines_that_are_not_events():
    assert _parse("AdminLog started on 2026-12-03 at 18:00:00") is None
    assert _parse("esto no es una linea del ADM") is None
    assert _parse(_at("99:99:99", f'Player "Dev" (id={DEV}) is connected')) is None
    assert _parse(_at("12:00:00", "")) is None


def test_truncated_player_line_is_kept_as_other():
    line = _at("18:04:03", 'Player "Berto" (id=')
    event = _parse(line)
    assert event is not None and event.category == "other"
    assert event.raw == line


# -- anillo ----------------------------------------------------------------


def test_ring_discards_the_oldest_when_it_passes_capacity():
    lines = [
        _at(f"18:00:{second:02d}", f'Player "Dev" (id={DEV} pos=<1, 2, 3>) performed Emote{second}')
        for second in range(5)
    ]
    registry = _feed(lines, capacity=3)
    assert len(registry) == 3
    texts = [event["text"] for event in registry.snapshot(limit=10)["events"]]
    assert texts == ["emote Emote4", "emote Emote3", "emote Emote2"]  # más nuevos primero


def test_feed_is_idempotent_on_rereading_the_file():
    line = _at("18:00:02", f'Player "Dev" (id={DEV} pos=<1, 2, 3>) is connected')
    registry = serverlog.ServerLog(zone=UTC)
    at = dt.datetime(2026, 12, 3, 18, 0, 2)
    assert registry.feed([(at, line)]) == 1
    assert registry.feed([(at, line)]) == 0  # la rotación relee el fichero: ni una fila doble
    assert len(registry) == 1


def test_capacity_must_be_positive():
    with pytest.raises(ValueError):
        serverlog.ServerLog(capacity=0)


# -- resolución de Steam64 -------------------------------------------------


def test_steam64_is_resolved_once_per_uid():
    lines = [
        (dt.datetime(2026, 12, 3, 18, 0, 2), _at("18:00:02", f'Player "Dev" (id={DEV}) is connected')),
        (dt.datetime(2026, 12, 3, 18, 0, 3), _at("18:00:03", f'Player "Dev" (id={DEV}) performed EmoteThroat')),
        (dt.datetime(2026, 12, 3, 18, 0, 4), _at("18:00:04", f'Player "Dev" (id={DEV}) is connecting')),
    ]
    calls: list[str] = []

    def resolve(uid: str) -> str | None:
        calls.append(uid)
        return DEV_STEAM if uid == DEV else None

    registry = serverlog.ServerLog(zone=UTC)
    registry.feed(lines, resolve=resolve)
    snapshot = registry.snapshot(limit=10)
    assert {event["steam64"] for event in snapshot["events"]} == {DEV_STEAM}
    assert calls == [DEV]  # cacheado por UID, no una vez por línea


def test_a_broken_resolver_does_not_lose_the_event():
    def resolve(_uid: str) -> str | None:
        raise RuntimeError("groups.json roto")

    registry = serverlog.ServerLog(zone=UTC)
    registry.feed([(dt.datetime(2026, 12, 3, 18, 0, 2), _at("18:00:02", f'Player "Dev" (id={DEV}) is connected'))], resolve=resolve)
    (event,) = registry.snapshot(limit=1)["events"]
    assert event["steam64"] == "" and event["uid"] == DEV


# -- cableado con el tailer del ADM ---------------------------------------


def test_adm_tailer_feeds_the_registry_with_the_lines_it_discards(tmp_path: Path):
    path = tmp_path / "server.ADM"
    path.write_text(
        "\n".join(
            [
                "AdminLog started on 2026-12-03 at 18:00:00",
                f'18:00:02 | Player "Dev" (id={DEV} pos=<1, 2, 3>) is connected',
                f'18:00:03 | [StorageLog] [TAKE] [{DEV_STEAM}] "Dev" [<1, 2, 3>] '
                "Mag_AKM_30Rnd (30/30) from WoodenCrate [<1, 2, 2>] (cargo) TO CHARACTER (cargo) "
                "at a distance of [1.2] m.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    registry = serverlog.ServerLog(zone=UTC)
    tailer = adm.AdmTailer(tmp_path, "*.ADM", None, raw_sink=registry.feed)
    state = tailer.poll()
    # El parser de siempre sigue viendo solo la línea de `Player` (nada cambia).
    assert [event.kind for event in state.events] == ["connected"]
    kinds = [event["kind"] for event in registry.snapshot(limit=10)["events"]]
    assert kinds == ["take", "connected"]


def test_sample_adm_fixture_covers_every_category():
    registry = serverlog.ServerLog(zone=UTC)
    tailer = adm.AdmTailer(SAMPLE, "*.ADM", None, raw_sink=registry.feed)
    assert tailer.poll().status == "ok"

    snapshot = registry.snapshot(limit=500)
    assert snapshot["categories"] == {
        "connection": 3,  # connecting, connected, disconnected
        "death": 5,  # died (con la causa del golpe mortal) + killed x2 + suicide + bled_out
        "hit": 3,
        "build": 2,
        "item": 12,  # los 9 tipos StorageLogger + DROP sospechoso + FLIP + placed + folded
        "interaction": 4,  # emote + ACTION + inconsciente + consciencia
        "other": 4,  # [COT], [UpdateCheck], basura, cola desconocida de Player
    }
    # 33: el golpe mortal de las 18:01:00 no es un evento propio (una muerte,
    # un evento); la hora imposible y la basura sin hora tampoco son eventos.
    assert len(snapshot["events"]) == 33

    by_kind = {event["kind"] for event in snapshot["events"]}
    assert {"pickup", "drop", "take", "put", "attach", "detach", "move", "action"} <= by_kind
    died = next(event for event in snapshot["events"] if event["kind"] == "died")
    assert "FallDamageHealth" in died["text"]
    other = [event for event in snapshot["events"] if event["category"] == "other"]
    assert all(event["raw"] for event in other)

    # Los eventos de StorageLogger traen el Steam64 en la línea; las de jugador lo
    # resuelven con el mapa UID -> Steam64 del panel, que aquí no tiene grupos.
    take = next(event for event in snapshot["events"] if event["kind"] == "take")
    assert take["steam64"] == DEV_STEAM and take["name"] == "Dev"


def test_panel_backfills_the_ring_at_startup(tmp_path: Path):
    cfg = make_config(tmp_path, profile_dir=SAMPLE)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    panel = app.state.panel
    # Sin ninguna petición: el primer sondeo del arranque ya llenó el anillo.
    assert len(panel.serverlog) == 33
    assert app is not None


# -- ruta ------------------------------------------------------------------


def _principal(*grants: str) -> deps.Principal:
    return deps.Principal(
        steam64=DEV_STEAM,
        session_id="sess-serverlog",
        kind="steam",
        owner=False,
        perms=frozenset(grants),
        ip="10.0.0.9",
        name="Dev",
    )


def _client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *grants: str) -> TestClient:
    async def current(_request: object) -> deps.Principal:
        return _principal(*grants)

    monkeypatch.setattr(deps, "current_principal", current)
    cfg = make_config(tmp_path, profile_dir=SAMPLE)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    return TestClient(app, base_url="https://testserver")


def test_route_returns_newest_first_with_category_counts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    with _client(monkeypatch, tmp_path, "map.view") as client:
        response = client.get("/api/server-events")
    assert response.status_code == 200, response.text
    body = response.json()
    times = [event["t"] for event in body["events"]]
    assert times == sorted(times, reverse=True)
    assert len(body["events"]) == 33
    assert set(body["categories"]) == set(serverlog.CATEGORIES)
    assert sum(body["categories"].values()) == 33


def test_route_filters_since_limit_and_category(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    with _client(monkeypatch, tmp_path, "map.view") as client:
        all_events = client.get("/api/server-events?limit=500").json()["events"]
        items = client.get("/api/server-events?category=item").json()["events"]
        first_three = client.get("/api/server-events?limit=3").json()["events"]
        disconnected = next(event for event in all_events if event["kind"] == "disconnected")
        since = client.get(f"/api/server-events?since={disconnected['t']}").json()["events"]
        unknown = client.get("/api/server-events?category=noexiste")
        negative = client.get("/api/server-events?limit=-1")

    assert items and all(event["category"] == "item" for event in items)
    assert len(items) == 12
    assert [event["t"] for event in first_three] == [event["t"] for event in all_events[:3]]
    assert len(first_three) == 3
    # Desde el `disconnected` de 18:03:10: esa conexión y las cuatro `other`.
    assert len(since) == 5
    assert since[-1]["kind"] == "disconnected"
    assert min(event["t"] for event in since) == disconnected["t"]
    assert unknown.status_code == 400 and "noexiste" in unknown.json()["error"]
    assert negative.status_code == 400


def test_route_requires_map_view(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    with _client(monkeypatch, tmp_path) as client:
        response = client.get("/api/server-events")
    assert response.status_code == 403
    assert response.json()["detail"] == "permiso requerido: map.view"


def test_route_picks_up_lines_appended_after_startup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    profile = tmp_path / "profile"
    profile.mkdir()
    adm_path = profile / "server.ADM"
    adm_path.write_text(
        "AdminLog started on 2026-12-03 at 18:00:00\n"
        f'18:00:02 | Player "Dev" (id={DEV} pos=<1, 2, 3>) is connected\n',
        encoding="utf-8",
    )
    async def current(_request: object) -> deps.Principal:
        return _principal("map.view")

    monkeypatch.setattr(deps, "current_principal", current)
    cfg = make_config(tmp_path, profile_dir=profile)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    with TestClient(app, base_url="https://testserver") as client:
        assert len(client.get("/api/server-events").json()["events"]) == 1
        with adm_path.open("a", encoding="utf-8") as handle:
            handle.write(f'18:00:03 | Player "Dev" (id={DEV} pos=<1, 2, 3>) has been disconnected\n')
        body = client.get("/api/server-events").json()
    assert [event["kind"] for event in body["events"]] == ["disconnected", "connected"]


# -- StorageLogger [SPAWN] (línea real de TESTING.md de StorageLogger, 2026-12-11) --


@pytest.mark.parametrize(
    "body, text",
    [("respawn", "reapareció"), ("new", "apareció con un personaje nuevo")],
)
def test_spawn_is_a_connection_event(body, text):
    line = f'02:14:50 | [StorageLog] [SPAWN] [{DEV_STEAM}] "Dev" [<4600, 338.921, 10400>] {body}'
    event = _parse(line)
    assert event is not None
    assert (event.kind, event.category, event.text) == ("spawn", "connection", text)
    assert event.steam64 == DEV_STEAM and event.name == "Dev"
    assert event.pos is not None
