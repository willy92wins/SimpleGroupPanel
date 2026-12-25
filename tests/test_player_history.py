"""Historia de un jugador en el central: sesiones, recorrido y eventos.

`GET /api/servers/{server_id}/players/{steam64}/history`. Todas las horas de la
respuesta son epoch en segundos.

- El **recorrido** (`track`) sale de las líneas del registro que traen posición y,
  donde no hay ninguna cerca, de la posición en vivo de cada foto, que se guarda
  30 días, igual que los eventos: un punto cada 30 s si se mueve, uno cada 5 min
  si está quieto. Cómo se cuenta (días, runs y pasos), en `test_player_route.py`.
- Las **sesiones** se deducen de las líneas de conexión y desconexión y, cuando
  faltan, de cualquier otra huella (un evento o un punto del recorrido).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sgpanel import audit, incidents, users
from sgpanel.central import player_history
from sgpanel.identity import steam64_to_uid
from sgpanel.sources import serverlog

from .central_helpers import central_client, iso, make_central_config, principal
from .chatty_helpers import Clock
from .groups_helpers import GROUP, TEMP, group_row, member
from .history_helpers import (  # noqa: F401 - `bench` es una fixture
    ANA,
    BERTO,
    EVA,
    Bench,
    bench,
    connected,
    died,
    disconnected,
    emote,
    here,
    killed,
    kinds,
    log,
    spawned,
    who,
)


def spans(body: dict[str, Any]) -> list[tuple[Any, Any, bool, bool]]:
    return [
        (row["start"], row["end"], row["start_known"], row["end_known"]) for row in body["sessions"]
    ]


# -- recorrido -------------------------------------------------------------


def test_a_moving_player_leaves_a_point_every_30_seconds(bench: Bench) -> None:
    start = bench.clock()
    bench.walk(5)
    track = bench.history()["track"]
    assert [point[0] for point in track] == [start + 30 * n for n in range(11)]
    assert track[0] == [start, 1000, 2000]
    assert track[-1] == [start + 300, 1900, 2000]


def test_a_still_player_leaves_a_point_every_5_minutes(bench: Bench) -> None:
    start = bench.clock()
    for n in range(41):  # 20 min, con el cuerpo balanceándose menos de 5 m
        bench.photo(here(ANA, 1000.0 + (n % 2) * 2, 2000.0))
        bench.clock.advance(30)
    track = bench.history()["track"]
    assert [point[0] for point in track] == [start + 300 * n for n in range(5)]


def test_a_photo_only_gives_a_point_with_a_live_position(bench: Bench) -> None:
    """La que la foto copia del registro puede tener minutos: no dice dónde estaba al llegar."""
    start = bench.clock()
    from_log = here(ANA, 900.0, 240.0, last={"kind": "hit", "at": "2026-12-21T10:00:00"})
    from_log["position"] = [900.0, 1900.0, 240.0]
    from_log["last_event"]["position"] = [900.0, 1900.0, 240.0]
    bench.photo(from_log, events=[connected(bench.clock())])
    bench.clock.advance(60)
    bench.photo(here(ANA, 1000.0, 2000.0), source="rcon")
    bench.clock.advance(60)
    bench.photo(here(ANA, 1000.0, 2000.0, online=False))
    bench.clock.advance(60)
    bench.photo(here(ANA, 99999.0, 2000.0))
    body = bench.history()
    # Solo queda el de la línea de conexión, con su hora.
    assert body["track"] == [[start, 4500, 8200]] and body["track_since"] == start


def test_the_route_survives_a_restart(tmp_path: Path) -> None:
    clock = Clock()
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("map.view"), clock=clock) as client:
        first = Bench(client, cfg, clock)
        start = clock()
        first.walk(1)
    clock.advance(30)
    with central_client(cfg, principal("map.view"), clock=clock) as client:
        second = Bench(client, cfg, clock)
        second.walk(1, x=1300.0)
        body = second.history()
    assert [point[0] for point in body["track"]] == [start, start + 30, start + 60, start + 90, start + 120, start + 150]
    assert body["track_since"] == start
    assert len(body["sessions"]) == 1


# -- sesiones --------------------------------------------------------------


def test_sessions_come_from_the_connection_lines(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(
        here(ANA, 1000.0, 2000.0),
        events=[
            log(t0, f"{who(ANA)} is connecting"),
            connected(t0 + 20),
            disconnected(t0 + 3600),
            connected(t0 + 9900),
        ],
    )
    body = bench.history()
    # La más nueva, primero. Sigue conectada: sin hora de salida.
    assert body["sessions"] == [
        {"start": t0 + 9900, "end": None, "start_known": True, "end_known": False, "kills": 0, "deaths": 0},
        {"start": t0 + 20, "end": t0 + 3600, "start_known": True, "end_known": True, "kills": 0, "deaths": 0},
    ]
    assert body["steam64"] == ANA and body["server_id"] == "nexo-1" and body["name"] == "Ana"
    assert body["retention_days"] == 30


def test_a_session_without_a_goodbye_ends_at_its_last_trace(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(events=[connected(t0), emote(t0 + 600)])
    assert spans(bench.history()) == [(t0, t0 + 600, True, False)]


def test_two_connections_in_a_row_are_two_sessions(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(events=[connected(t0), emote(t0 + 600), connected(t0 + 5000), disconnected(t0 + 6000)])
    assert spans(bench.history()) == [
        (t0 + 5000, t0 + 6000, True, True),
        (t0, t0 + 600, True, False),
    ]


def test_a_trace_without_a_connection_line_opens_a_session(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(events=[emote(t0), disconnected(t0 + 300)])
    assert spans(bench.history()) == [(t0, t0 + 300, False, True)]


def test_lines_just_after_the_goodbye_belong_to_that_session(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(events=[connected(t0), disconnected(t0 + 300), emote(t0 + 305)])
    assert spans(bench.history()) == [(t0, t0 + 300, True, True)]


def test_a_quiet_player_without_a_route_stays_in_the_same_session(bench: Bench) -> None:
    """Sin el mod solo hay líneas del registro, y pueden pasar horas entre dos."""
    t0 = bench.clock() - 20_000
    bench.photo(events=[connected(t0), emote(t0 + 9000), disconnected(t0 + 18_000)])
    assert spans(bench.history()) == [(t0, t0 + 18_000, True, True)]


@pytest.mark.parametrize("photos", [True, False])
def test_a_long_hole_in_the_route_splits_the_session(bench: Bench, photos: bool) -> None:
    """Se fue sin línea de salida, o el central estuvo parado: no se unen los dos tramos."""
    start = bench.clock()
    end = bench.walk(5)
    for _ in range(20):
        bench.clock.advance(60)
        if photos:
            bench.photo()
    back = bench.clock()
    bench.walk(5, x=7000.0)
    body = bench.history()
    assert spans(body) == [(back, None, False, False), (start, end, False, False)]
    # Por defecto, la última sesión: el recorrido no arrastra el tramo anterior.
    assert body["track"][0] == [back, 7000, 2000]


def test_a_short_hole_does_not_split_it(bench: Bench) -> None:
    start = bench.clock()
    bench.walk(5)
    bench.clock.advance(600)
    bench.walk(5, x=2000.0)
    assert spans(bench.history()) == [(start, None, False, False)]


def test_a_few_seconds_of_drift_between_clocks_do_not_split_a_session(bench: Bench) -> None:
    """Las líneas llevan la hora del servidor de juego y el recorrido, la del central."""
    start = bench.clock()
    bench.photo(here(ANA, 1000.0, 2000.0))
    bench.clock.advance(30)
    bench.photo(here(ANA, 1100.0, 2000.0), events=[connected(start + 5)])
    bench.clock.advance(30)
    bench.photo(events=[disconnected(start + 25)])
    assert spans(bench.history()) == [(start + 5, start + 25, True, True)]


def test_the_last_session_closes_when_the_player_leaves(bench: Bench) -> None:
    start = bench.clock()
    end = bench.walk(5)
    assert spans(bench.history())[0][1] is None
    bench.clock.advance(6)
    bench.photo()
    assert spans(bench.history()) == [(start, end, False, False)]


def test_an_old_photo_does_not_keep_a_session_open(bench: Bench) -> None:
    start = bench.clock()
    end = bench.walk(5)
    bench.clock.advance(3600)
    assert spans(bench.history()) == [(start, end, False, False)]


def test_each_session_counts_kills_and_deaths(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(
        events=[
            connected(t0),
            killed(t0 + 100, BERTO, ANA),
            killed(t0 + 200, EVA, ANA),
            killed(t0 + 300, ANA, EVA),
            disconnected(t0 + 400),
            connected(t0 + 5000),
            log(t0 + 5100, f"{who(ANA)} committed suicide"),
            disconnected(t0 + 5200),
        ]
    )
    rows = bench.history()["sessions"]
    assert [(row["kills"], row["deaths"]) for row in rows] == [(0, 1), (2, 1)]


# -- ventana ---------------------------------------------------------------


def test_without_a_window_it_is_the_last_session(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(
        events=[connected(t0), emote(t0 + 60), disconnected(t0 + 300), connected(t0 + 5000), disconnected(t0 + 6000)]
    )
    body = bench.history()
    assert (body["since"], body["until"]) == (t0 + 5000, t0 + 6000)
    assert kinds(body) == ["connected", "disconnected"]

    old = bench.history(since=t0, until=t0 + 300)
    assert (old["since"], old["until"]) == (t0, t0 + 300)
    assert kinds(old) == ["connected", "emote", "disconnected"]
    assert [event["t"] for event in old["events"]] == [t0, t0 + 60, t0 + 300]
    # La lista de sesiones es siempre la completa.
    assert old["sessions"] == body["sessions"] and len(old["sessions"]) == 2


def test_a_window_cuts_the_route(bench: Bench) -> None:
    start = bench.clock()
    bench.walk(5)
    body = bench.history(since=start + 60, until=start + 150)
    assert [point[0] for point in body["track"]] == [start + 60, start + 90, start + 120, start + 150]
    now = bench.clock()
    assert bench.history(since=start + 270)["until"] == now


def test_a_player_nobody_has_seen_has_an_empty_history(bench: Bench) -> None:
    bench.photo()
    body = bench.history(EVA)
    assert body["sessions"] == [] and body["track"] == [] and body["events"] == []
    assert body["since"] is None and body["until"] is None and body["truncated"] is False


@pytest.mark.parametrize(
    "params",
    [{"since": "ayer"}, {"until": "nan"}, {"since": "inf"}, {"since": 200, "until": 100}],
)
def test_a_wrong_window_is_400(bench: Bench, params: dict[str, Any]) -> None:
    response = bench.get(**params)
    assert response.status_code == 400
    assert response.json()["ok"] is False and response.json()["error"]


def test_unknown_server_and_wrong_account(bench: Bench) -> None:
    assert bench.get(server_id="otro").status_code == 404
    assert bench.get("123").status_code == 400


def test_the_history_needs_map_view(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view", "incidents.view")) as client:
        response = client.get(f"/api/servers/nexo-1/players/{ANA}/history")
    assert response.status_code == 403


def test_each_server_keeps_its_own_history(bench: Bench) -> None:
    t0 = bench.clock() - 1000
    bench.photo(events=[connected(t0), disconnected(t0 + 60)])
    bench.photo(here(ANA, 1000.0, 2000.0), server_id="nexo-2")
    assert spans(bench.history()) == [(t0, t0 + 60, True, True)]
    assert {(x, z) for _t, x, z in bench.history()["track"]} == {(4500, 8200)}
    assert [(x, z) for _t, x, z in bench.history(server_id="nexo-2")["track"]] == [(1000, 2000)]


# -- eventos ---------------------------------------------------------------


def test_a_kill_shows_on_both_sides(bench: Bench) -> None:
    t0 = bench.clock() - 1000
    bench.photo(
        here(ANA, 1000.0, 2000.0, online=False),
        here(BERTO, 1000.0, 2000.0, online=False),
        events=[connected(t0), connected(t0, BERTO), killed(t0 + 100, BERTO, ANA)],
    )
    death = bench.history(BERTO)["events"][-1]
    assert death == {
        "t": t0 + 100,
        "kind": "killed",
        "category": "death",
        "role": "self",
        "important": True,
        "text": 'asesinado por el jugador "Ana" con AKM a 45.2 m',
        "pos": [5000.0, 6000.0],
        "other": {"steam64": ANA, "name": "Ana"},
    }
    kill = bench.history(ANA)["events"][-1]
    assert kill["t"] == t0 + 100 and kill["kind"] == "killed" and kill["category"] == "death"
    assert kill["role"] == "killer" and kill["important"] is True
    assert kill["other"] == {"steam64": BERTO, "name": "Berto"}
    # Dónde estaba Ana, no dónde cayó Berto.
    assert kill["pos"] == [5040.0, 6020.0]
    assert "Berto" in kill["text"] and "AKM" in kill["text"] and "45.2 m" in kill["text"]


@pytest.mark.parametrize("already_stored", [False, True])
def test_a_restarted_agent_does_not_double_the_history(bench: Bench, already_stored: bool) -> None:
    """Tras un reinicio el agente manda su registro otra vez, con otro sello en el cursor.

    `already_stored`: copias que dejó en la base una versión anterior del central.
    """
    start = bench.clock()
    lines = [connected(start), killed(start + 60, BERTO, ANA), disconnected(start + 120)]
    bench.clock.advance(180)
    bench.photo(events=lines)
    if already_stored:
        conn = audit.connect(bench.cfg.db_path)
        try:
            conn.execute(
                "INSERT INTO server_events (server_id, cursor, at, category, payload, received_at) "
                "SELECT server_id, 'otro:' || id, at, category, payload, received_at FROM server_events"
            )
            conn.commit()
        finally:
            conn.close()
    else:
        bench.photo(events=[{**item, "cursor": f"otro:{seq}"} for seq, item in enumerate(lines, 1)])
    body = bench.history()
    assert spans(body) == [(start, start + 120, True, True)]
    assert kinds(body) == ["connected", "killed", "disconnected"]
    assert body["sessions"][0]["kills"] == 1


def test_a_nickname_cannot_fake_a_kill(bench: Bench) -> None:
    """El nombre lo elige el jugador: el UID de otro dentro del nombre no es una baja suya."""
    t0 = bench.clock() - 1000
    fake = f"id={steam64_to_uid(ANA)} killed by Ana"
    bench.photo(
        events=[
            connected(t0),
            log(t0 + 50, f"{who(BERTO, name=fake, dead=True)} killed by ZmbM_CitizenASkinny_Blue"),
            log(t0 + 60, f"{who(BERTO, name=fake)} committed suicide"),
            log(
                t0 + 70,
                f"{who(BERTO, name=fake, dead=True)} killed by {who(EVA, 5040.0, 6020.0)} with AKM from 45.2 meters",
            ),
            disconnected(t0 + 100),
        ]
    )
    body = bench.history(ANA)
    assert kinds(body) == ["connected", "disconnected"]
    assert body["sessions"][0]["kills"] == 0


def test_killing_yourself_is_one_event(bench: Bench) -> None:
    t0 = bench.clock() - 1000
    bench.photo(events=[connected(t0), killed(t0 + 100, ANA, ANA), disconnected(t0 + 200)])
    body = bench.history()
    assert kinds(body) == ["connected", "killed", "disconnected"]
    assert body["events"][1]["role"] == "self"
    assert (body["sessions"][0]["kills"], body["sessions"][0]["deaths"]) == (0, 1)


@pytest.mark.parametrize("order", [("suicide", "died"), ("died", "suicide")])
def test_one_death_written_in_two_lines_counts_once(bench: Bench, order: tuple[str, str]) -> None:
    """El juego escribe «committed suicide» y, a la vez, «died. Stats>»: es una sola muerte."""
    t0 = bench.clock() - 1000
    lines = {
        "suicide": f"{who(ANA)} committed suicide",
        "died": f"{who(ANA, dead=True)} died. Stats> Water: 500 Energy: 300 Bleed sources: 0",
    }
    bench.photo(
        events=[
            connected(t0),
            *(log(t0 + 10 + n, lines[kind]) for n, kind in enumerate(order)),
            log(t0 + 200, lines["died"]),
            disconnected(t0 + 300),
        ]
    )
    body = bench.history()
    assert body["sessions"][0]["deaths"] == 2
    # De las dos líneas de la misma muerte destaca la que dice la causa.
    assert [event["kind"] for event in body["events"] if event["important"]] == [
        "connected",
        "suicide",
        "died",
        "disconnected",
    ]


@pytest.mark.parametrize(
    ("ending", "dead"),
    [
        (" with AKM from 45.2 meters ", False),
        (" with AKM from 45.2 meters ", True),
        (" with Cuchillo de caza", False),
        (" with (MeleeFist)", False),
        (" (OffroadHatchback)", False),
    ],
)
def test_every_way_of_killing_reaches_the_killer(bench: Bench, ending: str, dead: bool) -> None:
    """Las cuatro formas en que el juego nombra al autor: arma, cuerpo a cuerpo, puños y atropello."""
    t0 = bench.clock() - 1000
    killer = who(ANA, 5040.0, 6020.0, dead=dead)
    bench.photo(
        events=[connected(t0), log(t0 + 10, f"{who(BERTO, dead=True)} killed by {killer}{ending}"), disconnected(t0 + 60)]
    )
    body = bench.history()
    assert kinds(body) == ["connected", "killed", "disconnected"]
    assert body["events"][1]["role"] == "killer" and body["events"][1]["pos"] == [5040.0, 6020.0]
    assert body["sessions"][0]["kills"] == 1


def test_which_events_are_important(bench: Bench) -> None:
    t0 = bench.clock() - 1000
    bench.photo(
        events=[
            connected(t0),
            log(t0 + 1, f"{who(ANA)}[HP: 80] hit by {who(BERTO)} into Torso(10) for 20 damage (Bullet_762x39) with AKM from 45.2 meters"),
            log(t0 + 2, f"{who(ANA)} is unconscious"),
            log(t0 + 3, f"{who(ANA)} regained consciousness"),
            emote(t0 + 4),
            log(t0 + 5, f"{who(ANA)} built WoodenWall on Fence with Hammer"),
            log(t0 + 6, f"{who(ANA)} placed Fireplace"),
            log(t0 + 7, f"{who(ANA, dead=True)} bled out"),
            log(t0 + 8, f"{who(ANA)} committed suicide"),
            disconnected(t0 + 9),
        ]
    )
    marks = {event["kind"]: event["important"] for event in bench.history()["events"]}
    assert marks == {
        "connected": True,
        "hit": False,
        "unconscious": True,
        "conscious": False,
        "emote": False,
        "built": False,
        "placed": False,
        "bled_out": True,
        "suicide": True,
        "disconnected": True,
    }


def test_group_changes_are_part_of_the_history(bench: Bench) -> None:
    lobos = group_row([member(2)])
    with_ana = group_row([member(2), member(1, "Ana")])
    t0 = bench.clock()
    bench.photo(here(ANA, 1000.0, 2000.0), events=[connected(t0)], groups=[lobos])
    bench.clock.advance(30)
    joined_at = bench.clock()
    bench.photo(here(ANA, 1100.0, 2000.0), groups=[with_ana])
    bench.clock.advance(30)
    bench.photo(here(ANA, 1200.0, 2000.0), groups=[lobos])
    body = bench.history()
    assert kinds(body) == ["connected", "joined", "left"]
    joined = body["events"][1]
    assert joined["t"] == joined_at
    assert joined["category"] == "group" and joined["role"] == "self" and joined["important"] is True
    assert joined["group"] == {"id": lobos["id"], "name": "Los Lobos"}


def told(bench: Bench, steam64: str) -> list[tuple[str, dict[str, str] | None]]:
    """Lo que la ficha de un jugador cuenta de sus grupos."""
    events = bench.history(steam64)["events"]
    return [(e["text"], e.get("other")) for e in events if e["category"] == "group"]


def test_who_leads_or_creates_a_group_is_told_from_each_side(bench: Bench) -> None:
    ana, berto = member(1, "Ana"), member(2, "Berto")
    t0 = bench.clock()
    bench.photo(here(ANA, 1000.0, 2000.0), events=[connected(t0), connected(t0, BERTO)])
    for leader in (1, 2):
        bench.clock.advance(30)
        bench.photo(here(ANA, 1000.0, 2000.0), groups=[group_row([ana, berto], leader=leader)])

    assert told(bench, ANA) == [
        ('creó el grupo "Los Lobos"', None),
        (
            'dejó de ser el líder del grupo "Los Lobos"; ahora es "Berto"',
            {"steam64": BERTO, "name": "Berto"},
        ),
    ]
    assert told(bench, BERTO) == [
        ('se unió al grupo "Los Lobos", recién creado', None),
        ('es ahora el líder del grupo "Los Lobos"', None),
    ]


def test_an_expulsion_is_told_from_each_side(bench: Bench) -> None:
    """Con el registro del mod se sabe quién expulsó a quién (`docs/SPEC-V2.md` §3)."""
    ana, berto, eva = member(1, "Ana"), member(2, "Berto"), member(3, "Eva")
    t0 = bench.clock()
    group = group_row([ana, berto, eva])
    seen = [connected(t0, player) for player in (ANA, BERTO, EVA)]
    bench.photo(here(ANA, 1000.0, 2000.0), events=seen, groups=[group])
    bench.clock.advance(30)
    removed = {"v": 1, "t": iso(t0 + 20), "type": "member_removed", "group": group["id"]}
    lines = [
        {**removed, "uid": BERTO, "by": ANA, "reason": "kicked"},
        {**removed, "uid": EVA, "by": "admin", "reason": "admin"},
        {**removed, "uid": ANA, "by": ANA, "reason": "last_member"},
        {**removed, "type": "group_dissolved", "by": ANA, "reason": "last_member", "name": "Los Lobos"},
    ]
    batch = {"after": "", "items": lines, "cursor": "events-20270115.jsonl:4"}
    bench.photo(here(ANA, 1000.0, 2000.0), mod_events=batch)

    dissolved = ('se disolvió el grupo "Los Lobos"', None)
    assert told(bench, ANA) == [
        ('expulsó a "Berto" del grupo "Los Lobos"', {"steam64": BERTO, "name": "Berto"}),
        ('salió del grupo "Los Lobos"', None),
        dissolved,
    ]
    assert told(bench, BERTO) == [
        ('fue expulsado del grupo "Los Lobos" por "Ana"', {"steam64": ANA, "name": "Ana"}),
        dissolved,
    ]
    assert told(bench, EVA) == [('fue expulsado del grupo "Los Lobos" por un administrador', None), dissolved]


@pytest.mark.parametrize(("name", "group"), [(TEMP, "grupo sin nombre"), ("", "grupo")])
def test_a_group_nobody_has_named_yet_is_told_without_its_placeholder(
    bench: Bench, name: str, group: str
) -> None:
    ana, berto = member(1, "Ana"), member(2, "Berto")
    t0 = bench.clock()
    bench.photo(here(ANA, 1000.0, 2000.0), events=[connected(t0), connected(t0, BERTO)])
    for groups in ([group_row([ana], name=name)], [group_row([ana, berto], name=name)], []):
        bench.clock.advance(30)
        bench.photo(here(ANA, 1000.0, 2000.0), groups=groups)

    dissolved = (f"se disolvió el {group}", None)
    assert told(bench, ANA) == [(f"creó el {group}", None), dissolved]
    assert told(bench, BERTO) == [(f"se unió al {group}", None), dissolved]
    # El dato lleva el nombre guardado: la interfaz traduce a partir de él.
    linked = [e["group"] for e in bench.history(BERTO)["events"] if e["category"] == "group"]
    assert linked == [{"id": GROUP, "name": name}] * 2


@pytest.mark.parametrize(("author", "reason"), [(BERTO, "flag_deleted"), (ANA, "leader_destroy")])
def test_whoever_destroys_a_flag_is_told_so(bench: Bench, author: str, reason: str) -> None:
    """La bandera la puede tirar alguien de fuera, y su ficha no puede contarlo como si perdiera su grupo."""
    t0 = bench.clock()
    group = group_row([member(1, "Ana")])
    seen = [connected(t0, player) for player in (ANA, BERTO)]
    bench.photo(here(ANA, 1000.0, 2000.0), events=seen, groups=[group])
    bench.clock.advance(30)
    line = {
        "v": 1, "t": iso(t0 + 20), "type": "group_dissolved", "group": group["id"],
        "by": author, "reason": reason, "name": "Los Lobos", "tier": 1,
    }
    batch = {"after": "", "items": [line], "cursor": "events-20270115.jsonl:1"}
    bench.photo(here(ANA, 1000.0, 2000.0), mod_events=batch)
    texts = {ANA: 'se disolvió el grupo "Los Lobos"'}
    texts[author] = 'destruyó la bandera del grupo "Los Lobos"'
    for player, text in texts.items():
        assert told(bench, player) == [(text, None)]


def test_a_long_group_history_is_told_whole(bench: Bench) -> None:
    """El historial de grupos se lee por páginas de 200, y todas llegan a la ficha."""
    t0 = bench.clock()
    group = group_row([member(1, "Ana")])
    seen = [connected(t0, player) for player in (ANA, BERTO)]
    bench.photo(here(ANA, 1000.0, 2000.0), events=seen, groups=[group])
    bench.clock.advance(460)
    # Berto entra y sale entre las dos fotos: solo lo saben los eventos del mod.
    steps = [("member_added", {}), ("member_removed", {"reason": "left"})]
    lines = [
        {
            "v": 1, "t": iso(t0 + 1 + n), "type": steps[n % 2][0],
            "group": group["id"], "uid": BERTO, "by": BERTO, **steps[n % 2][1],
        }
        for n in range(450)
    ]
    batch = {"after": "", "items": lines, "cursor": "events-20270115.jsonl:450"}
    bench.photo(here(ANA, 1000.0, 2000.0), groups=[group], mod_events=batch)
    assert [text for text, _ in told(bench, BERTO)] == [
        'se unió al grupo "Los Lobos"', 'salió del grupo "Los Lobos"'
    ] * 225


def test_a_name_that_looks_like_a_steam_id_does_not_borrow_a_history(bench: Bench) -> None:
    impostor = member(3, ANA)  # Eva se llama como el Steam64 de Ana.
    t0 = bench.clock()
    bench.photo(here(ANA, 1000.0, 2000.0), events=[connected(t0)])
    for groups in ([group_row([impostor])], [group_row([impostor, member(2)], leader=2)], []):
        bench.clock.advance(30)
        bench.photo(here(ANA, 1000.0, 2000.0), groups=groups)
    assert kinds(bench.history()) == ["connected"]


def test_being_in_a_group_from_before_is_not_an_event(bench: Bench) -> None:
    t0 = bench.clock()
    bench.photo(
        here(ANA, 1000.0, 2000.0), events=[connected(t0)], groups=[group_row([member(1, "Ana")])]
    )
    assert kinds(bench.history()) == ["connected"]


def _open_incident(bench: Bench, steam64: str) -> None:
    now = bench.clock()
    key = incidents.entity_key("player", steam64)
    incidents._open_or_touch_incident(
        bench.cfg.db_path,
        rule="panel_while_playing",
        kind="player",
        key=key,
        title="Conectado al panel y jugando",
        evidence={},
        now=now,
        first_event_at=now,
        last_event_at=now,
    )
    bench.central.store.set_incident_server(key, "nexo-1", accounts=[steam64], now=now)


def test_incidents_need_their_own_permission(tmp_path: Path) -> None:
    clock = Clock()
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("map.view", "incidents.view"), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.photo(here(ANA, 1000.0, 2000.0), events=[connected(clock())])
        clock.advance(10)
        _open_incident(bench, ANA)
        _open_incident(bench, BERTO)
        clock.advance(10)
        bench.photo(here(ANA, 1000.0, 2000.0))
        found = bench.history()["events"][-1]
        assert found["kind"] == "panel_while_playing" and found["category"] == "incident"
        assert found["important"] is True and found["text"] == "Conectado al panel y jugando"
        assert found["t"] == clock() - 10 and isinstance(found["incident_id"], int)
        assert kinds(bench.history()) == ["connected", "panel_while_playing"]

    with central_client(cfg, principal("map.view"), clock=clock) as client:
        assert kinds(Bench(client, cfg, clock).history()) == ["connected"]


def test_a_huge_session_keeps_the_important_events(bench: Bench) -> None:
    t0 = bench.clock() - 10_000
    bench.photo(events=[connected(t0), killed(t0 + 1, BERTO, ANA)])
    for batch in range(5):
        bench.photo(events=[emote(t0 + 10 + batch * 500 + n) for n in range(500)])
    bench.photo(events=[disconnected(t0 + 5000)])
    body = bench.history()
    assert body["truncated"] is True
    assert len(body["events"]) == 2000
    assert [event["kind"] for event in body["events"] if event["important"]] == [
        "connected",
        "killed",
        "disconnected",
    ]
    # De lo demás se quedan las líneas más nuevas, y en orden.
    times = [event["t"] for event in body["events"]]
    assert times == sorted(times) and times[-2] == t0 + 10 + 2499


def test_players_without_a_group_have_a_history_too(bench: Bench) -> None:
    """Sus líneas llegan sin Steam64: se encuentran por el UID."""
    t0 = bench.clock() - 1000
    bench.photo(
        here(ANA, 1000.0, 2000.0, online=False),
        events=[connected(t0, linked=False), disconnected(t0 + 60, linked=False)],
    )
    body = bench.history()
    assert spans(body) == [(t0, t0 + 60, True, True)]
    assert kinds(body) == ["connected", "disconnected"]


def test_the_central_fills_in_the_account_of_an_event(bench: Bench) -> None:
    """La foto sabe de quién es cada UID: la vista de Eventos deja de tener líneas sin cuenta."""
    t0 = bench.clock() - 1000
    lines = [connected(t0, linked=False), connected(t0 + 1, EVA, linked=False)]
    bench.photo(here(ANA, 1000.0, 2000.0, online=False), events=lines)
    # Reenviar la misma foto no duplica nada.
    bench.photo(here(ANA, 1000.0, 2000.0, online=False), events=lines)
    body = bench.client.get("/api/servers/nexo-1/server-events", params={"steam64": ANA}).json()
    assert body["matched"] == 1 and body["events"][0]["steam64"] == ANA
    everyone = bench.client.get("/api/servers/nexo-1/server-events").json()
    assert [event["steam64"] for event in everyone["events"]] == ["", ANA]


# -- lo ya calculado ---------------------------------------------------------


@pytest.fixture
def counted(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """De quién se calcula la historia entera, cada vez que se hace. Aquí se guarda la de cualquiera."""
    monkeypatch.setattr(player_history, "KEEP_FROM", 1)
    seen: list[str] = []
    real = bench.central.player_history._tell

    def tell(central: Any, server_id: str, steam64: str, include_incidents: bool) -> Any:
        seen.append(steam64)
        return real(central, server_id, steam64, include_incidents)

    monkeypatch.setattr(bench.central.player_history, "_tell", tell)
    return seen


def test_a_kept_history_says_the_same_as_a_new_one(bench: Bench, counted: list[str]) -> None:
    t0 = bench.clock()
    group = group_row([member(1, "Ana"), member(2)], leader=2)
    bench.photo(here(ANA, 1000.0, 2000.0), events=[connected(t0), spawned(t0 + 1, 1000.0, 2000.0)])
    bench.walk(20)
    bench.photo(here(ANA, 4600.0, 2000.0), groups=[group], events=[killed(bench.clock(), BERTO, ANA), emote(bench.clock())])
    bench.walk(10, x=5000.0)
    bench.photo(events=[died(bench.clock(), 6800.0, 2000.0), disconnected(bench.clock() + 5)])
    bench.clock.advance(26 * 3600)
    bench.photo(here(ANA, 3000.0, 3000.0), events=[connected(bench.clock()), spawned(bench.clock() + 1, 3000.0, 3000.0)])
    bench.walk(15, x=3000.0)
    counted.clear()

    whole = bench.history()
    windows: list[dict[str, Any]] = [{}, {"last": "day"}, {"last": "run"}, {"last": "session"}, {"since": 0}, {"until": t0 + 700}]
    windows += [{"since": row["since"], "until": row["until"]} for row in whole["days"] + whole["runs"]]
    windows += [{"since": row["start"], "until": row["end"] or bench.clock()} for row in whole["sessions"]]
    windows += [{**window, "tz": "Pacific/Auckland"} for window in windows]
    assert len(whole["days"]) == 2 and len(whole["runs"]) >= 2 and len(whole["sessions"]) == 2
    kept = [bench.history(**window) for window in windows]
    assert counted == [ANA], "la historia guardada no se ha reutilizado"
    assert kept == [bench.history(**window, fresh=1) for window in windows]
    assert len(counted) == 1 + len(windows)


def test_what_is_happening_now_is_kept_for_a_moment(bench: Bench, counted: list[str]) -> None:
    bench.photo(events=[connected(bench.clock())])
    assert kinds(bench.history()) == ["connected"]
    bench.clock.advance(5)
    bench.photo(events=[emote(bench.clock())])
    assert kinds(bench.history()) == ["connected"]
    assert kinds(bench.history(fresh=1)) == ["connected", "emote"]
    bench.clock.advance(player_history.LIVE_SECONDS + 1)
    bench.photo(events=[disconnected(bench.clock())])
    assert kinds(bench.history()) == ["connected", "emote", "disconnected"]


def test_a_finished_window_is_kept_for_longer(bench: Bench, counted: list[str]) -> None:
    t0 = bench.clock()
    bench.photo(events=[connected(t0), disconnected(t0 + 60)])
    window = {"since": t0, "until": t0 + 60}
    # Recién acabado, aún puede llegar una línea suya: vale lo mismo que lo de ahora.
    bench.clock.advance(60 + player_history.LATE_SECONDS - 1)
    bench.history(**window)
    bench.clock.advance(player_history.LIVE_SECONDS + 1)
    bench.history(**window)
    assert len(counted) == 2
    bench.clock.advance(player_history.KEEP_SECONDS)
    bench.history(**window)
    assert len(counted) == 2, "un tramo acabado no cambia: no hacía falta calcularlo otra vez"
    bench.history()
    assert len(counted) == 3, "para lo de ahora no vale lo de hace diez minutos"
    bench.clock.advance(player_history.KEEP_SECONDS + 1)
    bench.history(**window)
    assert len(counted) == 4


def test_kept_histories_have_a_limit(bench: Bench, counted: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    now = bench.clock()
    bench.photo(events=[emote(now + n, who_) for who_ in (ANA, BERTO, EVA) for n in range(10)])
    monkeypatch.setattr(player_history, "KEEP_ROWS", 20)
    for steam64 in (ANA, BERTO, ANA, EVA, ANA, BERTO):
        bench.history(steam64)
    # Al llegar Eva sobra la de Ana, la más antigua; al volver Ana, la de Berto.
    assert counted == [ANA, BERTO, EVA, ANA, BERTO]
    monkeypatch.setattr(player_history, "KEEP_FROM", 11)
    bench.history(EVA, fresh=1)
    bench.history(EVA)
    assert counted[5:] == [EVA, EVA], "una historia corta no se guarda"
    bench.clock.advance(player_history.KEEP_SECONDS + 1)
    bench.central.evaluate_incidents()
    assert not bench.central.player_history._told, "el ciclo de reglas suelta las que ya no valen"


# -- caducidad -------------------------------------------------------------


def test_old_points_and_events_expire_together(tmp_path: Path) -> None:
    clock = Clock()
    cfg = make_central_config(tmp_path, central={"events_retention_days": 2})
    with central_client(cfg, principal("map.view"), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.photo(events=[connected(clock())])
        bench.walk(5)
        clock.advance(3 * 86400)
        back = clock()
        bench.walk(1, x=5000.0)
        bench.central.evaluate_incidents()
        body = bench.history()
        assert body["retention_days"] == 2
        assert spans(body) == [(back, None, False, False)]
        assert body["track_since"] == back
        assert bench.history(since=0)["track"][0][0] == back


def test_events_are_kept_30_days_by_default(tmp_path: Path) -> None:
    clock = Clock()
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("map.view"), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        t0 = clock()
        bench.photo(events=[connected(t0), disconnected(t0 + 60)])
        clock.advance(29 * 86400)
        bench.central.evaluate_incidents()
        assert spans(bench.history()) == [(t0, t0 + 60, True, True)]
        clock.advance(2 * 86400)
        bench.central.evaluate_incidents()
        assert bench.history()["sessions"] == []


def test_a_failure_saving_the_route_does_not_reject_the_photo(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("disco lleno")

    monkeypatch.setattr(bench.central.player_history, "record", broken)
    bench.photo(here(ANA, 1000.0, 2000.0), events=[connected(bench.clock())])
    assert kinds(bench.history()) == ["connected"]


def test_the_dayz_name_goes_before_the_steam_one(bench: Bench) -> None:
    users.record_name_attempt(bench.cfg.db_path, ANA, "AnaSteam", bench.clock(), avatar_url="", ok=True)
    nameless = {**here(ANA, 1000.0, 2000.0), "name": "", "dayz_name": ""}
    bench.photo(nameless)
    assert bench.history()["name"] == "AnaSteam"
    # Sin estar en la foto, vale el último con el que salió en el registro.
    bench.photo(nameless, events=[connected(bench.clock())])
    assert bench.history()["name"] == "Ana"
    bench.photo({**here(ANA, 1000.0, 2000.0), "name": "Anita", "dayz_name": "Anita"})
    assert bench.history()["name"] == "Anita"


def test_broken_rows_do_not_break_the_history(bench: Bench) -> None:
    t0 = bench.clock()
    bench.photo(
        None,  # type: ignore[arg-type]
        {"online": True, "position": [1, 2, 3]},
        {"online": True, "steam64": ANA, "uid": None, "position": ["a", None, 3]},
        here(ANA, 1000.0, 2000.0),
        events=[connected(t0)],
    )
    body = bench.history()
    # A la misma hora manda la línea del registro, que es exacta.
    assert body["track"] == [[t0, 4500, 8200]] and kinds(body) == ["connected"]
