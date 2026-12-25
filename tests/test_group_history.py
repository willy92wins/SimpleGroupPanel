"""Historial de los grupos: lo que el central deduce comparando fotos seguidas.

Contrato de `GET /api/servers/{id}/group-history` (permiso `players.view`):

- `items`, del más nuevo al más viejo: `id`, `at`, `not_before`, `kind`,
  `group_id`, `group_name`, `steam64`, `name` y `data`.
- `next_before`: lo que hay que mandar en `before` para la página siguiente.
- `started_at`: desde cuándo se guarda el historial de ese servidor.

Una foto solo tiene el estado de cada grupo, así que «quién echó a quién» o «quién
subió la bandera» no salen de aquí: los cuenta el registro del mod
(`test_group_history_mod.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sgpanel import audit

from .central_helpers import T0, central_client, iso, make_central_config, principal
from .chatty_helpers import Clock
from .groups_helpers import GROUP, OTHER_GROUP, SnapshotBench, group_row, member, steam

URL = "/api/servers/nexo-1/group-history"
HOUR = 3600.0
DAY = 86400.0
ANA, BETO, CARLA = member(1, "Ana"), member(2, "Beto"), member(3, "Carla")


class Bench(SnapshotBench):
    """`see` manda una foto y adelanta el reloj lo que tarda la siguiente."""

    def see(self, *groups: dict[str, Any], after: float = 10.0, **options: Any) -> None:
        self.snapshot(*groups, **options)
        self.clock.advance(after)

    def items(self, query: str = f"group_id={GROUP}", *, url: str = URL) -> list[dict[str, Any]]:
        response = self.client.get(f"{url}?{query}")
        assert response.status_code == 200, response.text
        return response.json()["items"]

    def kinds(self, query: str = f"group_id={GROUP}") -> list[str]:
        """Tipos en orden cronológico, sin el registro inicial."""
        return [item["kind"] for item in reversed(self.items(query)) if item["kind"] != "first_seen"]


@pytest.fixture
def bench(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        yield Bench(client, cfg, clock)


# -- miembros, líder, nombre y nivel -----------------------------------------


def test_the_first_photo_is_the_starting_point_and_not_a_creation(bench: Bench):
    bench.see(group_row([ANA, BETO], tier=2))
    items = bench.items()
    assert [item["kind"] for item in items] == ["first_seen"]
    first = items[0]
    assert (first["at"], first["not_before"]) == (iso(T0), None)
    assert (first["group_id"], first["group_name"]) == (GROUP, "Los Lobos")
    assert first["data"]["tier"] == 2
    assert first["data"]["leader"] == {"steam64": steam(1), "name": "Ana"}
    assert first["data"]["members"] == [
        {"steam64": steam(1), "name": "Ana"},
        {"steam64": steam(2), "name": "Beto"},
    ]


def test_a_group_that_appears_later_was_created(bench: Bench):
    bench.see(group_row([ANA]))
    bench.see(group_row([ANA]), group_row([CARLA], group_id=OTHER_GROUP, name="Osos"))
    items = bench.items(f"group_id={OTHER_GROUP}")
    assert [item["kind"] for item in items] == ["created"]
    assert (items[0]["steam64"], items[0]["name"]) == (steam(3), "Carla")
    assert items[0]["at"] == iso(T0 + 10)
    assert items[0]["data"]["members"] == [{"steam64": steam(3), "name": "Carla"}]


def test_joining_and_leaving(bench: Bench):
    bench.see(group_row([ANA]))
    bench.see(group_row([ANA, BETO]))
    bench.see(group_row([ANA, BETO, CARLA]))
    bench.see(group_row([ANA, CARLA]))
    items = [item for item in reversed(bench.items()) if item["kind"] != "first_seen"]
    assert [(item["kind"], item["steam64"], item["name"], item["at"]) for item in items] == [
        ("joined", steam(2), "Beto", iso(T0 + 10)),
        ("joined", steam(3), "Carla", iso(T0 + 20)),
        ("left", steam(2), "Beto", iso(T0 + 30)),
    ]


def test_connecting_and_disconnecting_is_not_group_history(bench: Bench):
    bench.see(group_row([ANA, BETO]))
    bench.see(group_row([ANA, member(2, "Beto", online=False)]))
    bench.see(group_row([ANA, BETO]))
    assert bench.kinds() == []


def test_leader_name_and_tier_changes(bench: Bench):
    bench.see(group_row([ANA, BETO]))
    bench.see(group_row([ANA, BETO], leader=2))
    bench.see(group_row([ANA, BETO], leader=2, name="Lobos Grises"))
    bench.see(group_row([ANA, BETO], leader=2, name="Lobos Grises", tier=2))
    leader, renamed, tier = list(reversed(bench.items()))[1:]
    assert (leader["kind"], leader["steam64"], leader["name"]) == ("leader", steam(2), "Beto")
    assert leader["data"]["from"] == {"steam64": steam(1), "name": "Ana"}
    assert (renamed["kind"], renamed["data"]) == ("renamed", {"from": "Los Lobos", "to": "Lobos Grises"})
    assert renamed["group_name"] == "Lobos Grises"
    assert (tier["kind"], tier["data"]) == ("tier", {"from": 1, "to": 2})


def test_several_changes_in_one_photo_are_all_kept(bench: Bench):
    bench.see(group_row([ANA, BETO]))
    bench.see(group_row([BETO, CARLA], leader=2, name="Grises", tier=2))
    assert sorted(bench.kinds()) == ["joined", "leader", "left", "renamed", "tier"]


def test_a_dissolved_group_keeps_its_history(bench: Bench):
    bench.see(group_row([ANA, BETO], tier=3))
    bench.see()
    items = bench.items()
    assert [item["kind"] for item in items] == ["dissolved", "first_seen"]
    assert items[0]["group_name"] == "Los Lobos"
    assert items[0]["data"]["members"] == [
        {"steam64": steam(1), "name": "Ana"},
        {"steam64": steam(2), "name": "Beto"},
    ]
    bench.see()
    assert len(bench.items()) == 2


# -- bandera ------------------------------------------------------------------


def test_raising_the_flag_moves_its_expiry_forward(bench: Bench):
    before, after = T0 + 46 * DAY, T0 + 46 * DAY + 20 * HOUR
    bench.see(group_row([ANA], expires=before))
    bench.see(group_row([ANA], expires=after))
    assert bench.kinds() == ["flag_raised"]
    assert bench.items()[0]["data"] == {"from": iso(before), "to": iso(after)}


def test_lowering_the_flag_moves_its_expiry_back(bench: Bench):
    before, after = T0 + 46 * DAY, T0 + 46 * DAY - 4 * HOUR
    bench.see(group_row([ANA], expires=before))
    bench.see(group_row([ANA], expires=after))
    assert bench.kinds() == ["flag_lowered"]
    assert bench.items()[0]["data"] == {"from": iso(before), "to": iso(after)}


def test_raising_it_in_steps_is_one_event(bench: Bench):
    base = T0 + 46 * DAY
    bench.see(group_row([ANA], expires=base))
    bench.see(group_row([ANA], expires=base + 7 * HOUR), after=60)
    bench.see(group_row([ANA], expires=base + 14 * HOUR), after=60)
    bench.see(group_row([ANA], expires=base + 21 * HOUR))
    raised = [item for item in bench.items() if item["kind"] == "flag_raised"]
    assert len(raised) == 1
    assert raised[0]["at"] == iso(T0 + 10)
    assert raised[0]["data"] == {"from": iso(base), "to": iso(base + 21 * HOUR)}


def test_two_raises_on_different_days_are_two_events(bench: Bench):
    """Subirla del todo cada día mueve la caducidad justo lo que ha pasado."""
    full = 48 * HOUR + 45 * DAY
    bench.see(group_row([ANA], expires=T0 + full))
    for day in (1, 2):
        # El servidor guarda a menudo por otros motivos: la bandera no se mueve.
        while bench.clock() < T0 + day * DAY:
            count = int(bench.clock() // 600) % 7
            row = {**group_row([ANA], expires=T0 + (day - 1) * DAY + full), "deployed_count": count}
            bench.see(row, after=600)
        bench.see(group_row([ANA], expires=T0 + day * DAY + full))
    assert bench.kinds() == ["flag_raised", "flag_raised"]


def test_a_powered_flag_does_not_look_raised(bench: Bench):
    """Con corriente no decae: cada guardado mueve la caducidad lo que ha pasado."""
    full = 168 * HOUR + 45 * DAY
    for step in range(24):
        row = group_row([ANA], tier=3, expires=bench.clock() + full)
        bench.see({**row, "deployed_count": step}, after=1800)
    assert bench.kinds() == []


def test_a_stopped_server_does_not_look_like_a_raise(bench: Bench):
    """El reloj de la bandera solo corre con el servidor encendido."""
    bench.see(group_row([ANA], expires=T0 + 46 * DAY), after=3 * HOUR)
    bench.see(group_row([ANA], expires=T0 + 46 * DAY + 3 * HOUR))
    assert bench.kinds() == []


def test_upgrading_does_not_also_count_as_raising(bench: Bench):
    bench.see(group_row([ANA], tier=1, expires=T0 + 46 * DAY))
    bench.see(group_row([ANA], tier=2, expires=T0 + 50 * DAY))
    assert bench.kinds() == ["tier"]


def test_an_unknown_expiry_is_not_a_change(bench: Bench):
    bench.see(group_row([ANA], expires=T0 + 46 * DAY))
    bench.see(group_row([ANA], expires=0))
    bench.see({**group_row([ANA]), "flag_expires_at": None})
    bench.see(group_row([ANA], expires=T0 + 46 * DAY))
    assert bench.kinds() == []


# -- huecos, reinicios y lecturas malas --------------------------------------


@pytest.mark.parametrize("status", ["backup", "unreadable", "missing", "absent"])
def test_a_bad_reading_of_the_file_invents_nothing(bench: Bench, status: str):
    bench.see(group_row([ANA, BETO]))
    bench.see(status=status)
    bench.see(group_row([ANA]), status=status)
    bench.see(group_row([ANA, BETO]))
    assert bench.kinds() == []


def test_after_a_gap_it_says_between_when_and_when(bench: Bench):
    bench.see(group_row([ANA]), after=2 * HOUR)  # el agente estuvo parado dos horas
    bench.see(group_row([ANA, BETO]))
    joined = bench.items()[0]
    assert (joined["at"], joined["not_before"]) == (iso(T0 + 2 * HOUR), iso(T0))


def test_with_photos_on_time_there_is_no_range(bench: Bench):
    bench.see(group_row([ANA]), after=60)
    bench.see(group_row([ANA, BETO]))
    assert bench.items()[0]["not_before"] is None


def test_a_restart_of_the_central_neither_repeats_nor_loses_events(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.see(group_row([ANA]))
        bench.see(group_row([ANA, BETO]))
    clock.advance(HOUR)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.see(group_row([ANA, BETO, CARLA]))
        bench.see(group_row([ANA, BETO, CARLA]))
        assert bench.kinds() == ["joined", "joined"]
        assert [item["name"] for item in bench.items()][:2] == ["Carla", "Beto"]
        assert bench.items()[0]["not_before"] is not None


def test_a_failure_in_the_history_does_not_reject_the_photo(bench: Bench, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(bench.central.history, "record", broken)
    bench.see(group_row([ANA]))
    state = bench.client.get("/api/servers/nexo-1/state").json()
    assert [group["id"] for group in state["groups"]] == [GROUP]


# -- la ruta ------------------------------------------------------------------


def test_the_feed_of_the_server_mixes_all_its_groups_and_no_other_server(bench: Bench):
    bench.see(group_row([ANA]))
    bench.see(group_row([ANA]), group_row([CARLA], group_id=OTHER_GROUP, name="Osos"))
    bench.see(group_row([CARLA], group_id=OTHER_GROUP, name="Osos"))
    bench.see(group_row([BETO], group_id="grp_1", name="Zorros"), server_id="nexo-2")
    items = bench.items("")
    assert [(item["kind"], item["group_name"]) for item in items] == [
        ("dissolved", "Los Lobos"),
        ("created", "Osos"),
        ("first_seen", "Los Lobos"),
    ]
    other = bench.items("", url="/api/servers/nexo-2/group-history")
    assert [item["group_name"] for item in other] == ["Zorros"]


def test_filter_by_player_finds_what_happened_to_them(bench: Bench):
    bench.see(group_row([ANA]))
    bench.see(group_row([ANA, BETO]))
    bench.see(group_row([ANA, BETO, CARLA]))
    bench.see(group_row([ANA, BETO, CARLA], leader=2))
    bench.see()
    assert bench.kinds(f"steam64={steam(2)}") == ["joined", "leader", "dissolved"]
    assert bench.kinds(f"steam64={steam(3)}") == ["joined", "dissolved"]
    # A Ana le quitan el liderazgo: también es suyo, y antes ya estaba en el grupo.
    assert bench.kinds(f"steam64={steam(1)}") == ["leader", "dissolved"]
    assert bench.items(f"steam64={steam(1)}")[-1]["kind"] == "first_seen"


def test_pages_go_backwards_without_repeating(bench: Bench):
    bench.see(group_row([ANA]))
    for turn in range(6):
        bench.see(group_row([ANA, BETO] if turn % 2 == 0 else [ANA]))
    seen: list[int] = []
    before = ""
    for _ in range(10):
        body = bench.client.get(f"{URL}?group_id={GROUP}&limit=3{before}").json()
        assert len(body["items"]) <= 3
        seen += [item["id"] for item in body["items"]]
        if body["next_before"] is None:
            break
        before = f"&before={body['next_before']}"
    assert len(seen) == 7
    assert seen == sorted(set(seen), reverse=True)


def test_it_says_since_when_there_is_history(bench: Bench):
    assert bench.client.get(URL).json() == {
        "server_id": "nexo-1",
        "started_at": None,
        "items": [],
        "next_before": None,
    }
    bench.see(group_row([ANA]))
    bench.see(group_row([ANA, BETO]))
    assert bench.client.get(URL).json()["started_at"] == iso(T0)


@pytest.mark.parametrize(
    "query", ["steam64=123", "limit=0", "limit=-1", "before=abc", "before=7", "group_id=" + "g" * 201]
)
def test_bad_parameters_are_a_400(bench: Bench, query: str):
    response = bench.client.get(f"{URL}?{query}")
    assert response.status_code == 400
    assert response.json()["ok"] is False and response.json()["error"]


def test_a_huge_limit_is_capped(bench: Bench):
    assert bench.client.get(f"{URL}?limit=100000").status_code == 200


def test_unknown_server_and_missing_permission(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        assert client.get(URL).status_code == 200
        assert client.get("/api/servers/otro/group-history").status_code == 404
    with central_client(cfg, principal("map.view")) as client:
        assert client.get(URL).status_code == 403


def test_a_page_does_not_sort_everything_kept(bench: Bench):
    conn = audit.connect(bench.cfg.db_path)
    try:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM group_events WHERE server_id = ? ORDER BY at DESC, id DESC LIMIT 51", ("nexo-1",)
        ).fetchall()
    finally:
        conn.close()
    assert ["idx_group_events_at" in row[-1] for row in plan] == [True], [row[-1] for row in plan]


def test_names_with_symbols_travel_as_they_are(bench: Bench):
    odd = member(9, "«Ñandú» <b>&\"'")
    bench.see(group_row([ANA]))
    bench.see(group_row([ANA, odd], name="Clan <script>"))
    joined = next(item for item in bench.items() if item["kind"] == "joined")
    assert joined["name"] == "«Ñandú» <b>&\"'"
    assert joined["group_name"] == "Clan <script>"
