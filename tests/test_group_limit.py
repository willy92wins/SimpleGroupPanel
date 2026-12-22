"""Alerta «máximo de jugadores por grupo»: más de N conectados durante M minutos.

La regla vive en el central (`Central.evaluate_incidents`), usa la última foto de
cada servidor y deja historial: una incidencia por episodio. El reloj es el del
test y el ciclo se llama a mano, como hace el `lifespan` cada 30 segundos.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sgpanel import audit, config
from sgpanel.config import ConfigError

from .central_helpers import T0, central_client, make_central_config, post, principal
from .chatty_helpers import Clock
from .groups_helpers import GROUP, OTHER_GROUP, TEMP, SnapshotBench, group_row, member, steam

RULE = "group_online_limit"


def pack(online: int, *, group_id: str = GROUP, name: str = "Los Lobos", total: int = 6) -> dict[str, Any]:
    """Grupo de `total` miembros con los `online` primeros conectados."""
    members = [member(101 + n, f"Lobo {n + 1}", online=n < online) for n in range(total)]
    return group_row(members, group_id=group_id, name=name)


class Bench(SnapshotBench):
    """`tick` manda la foto, corre un ciclo de reglas y adelanta el reloj."""

    def evaluate(self) -> None:
        self.central.evaluate_incidents(self.clock())

    def tick(self, *groups, seconds: float = 30.0, **options) -> None:
        self.snapshot(*groups, **options)
        self.evaluate()
        self.clock.advance(seconds)

    def hold(self, online: int, seconds: float, **options) -> None:
        """Mantiene `online` conectados durante `seconds`, con un ciclo cada 30 s."""
        for _ in range(int(seconds // 30)):
            self.tick(pack(online), **options)

    def active(self) -> list[dict[str, Any]]:
        return audit.active_incidents(self.cfg.db_path, RULE)

    def every(self) -> list[dict[str, Any]]:
        rows = self.client.get("/api/servers/nexo-1/incidents?state=all").json()["incidents"]
        return [row for row in rows if row.get("rule") == RULE]


@pytest.fixture
def bench(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        yield Bench(client, cfg, clock)


def test_five_online_for_five_minutes_open_one_incident(bench: Bench):
    bench.hold(5, 300)  # ciclos de T0 a T0+270: aún no han pasado los 5 minutos
    assert bench.active() == []

    bench.tick(pack(5))  # T0+300
    found = bench.active()
    assert len(found) == 1
    incident = found[0]
    assert incident["severity"] == "critical"
    assert incident["server_id"] == "nexo-1"
    assert incident["entity_kind"] == "group"
    assert "Los Lobos" in incident["title"] and "5" in incident["title"] and "4" in incident["title"]
    assert float(incident["first_event_at"]) == T0

    proof = incident["evidence"]
    assert proof["group_id"] == GROUP
    assert proof["group_name"] == "Los Lobos"
    assert proof["server_id"] == "nexo-1"
    assert (proof["limit"], proof["online"], proof["peak"]) == (4, 5, 5)
    assert float(proof["since"]) == T0
    assert [item["steam64"] for item in proof["members"]] == [steam(101 + n) for n in range(5)]
    assert proof["members"][0]["name"] == "Lobo 1"


def test_the_incident_follows_the_group_and_keeps_the_peak(bench: Bench):
    bench.hold(5, 330)
    bench.tick(pack(6))
    bench.tick(pack(5))
    found = bench.active()
    assert len(found) == 1
    assert (found[0]["evidence"]["online"], found[0]["evidence"]["peak"]) == (5, 6)
    assert float(found[0]["last_event_at"]) == bench.clock() - 30


def test_exactly_the_limit_never_alerts(bench: Bench):
    bench.hold(4, 1200)
    assert bench.active() == []


def test_a_drop_before_the_five_minutes_restarts_the_count(bench: Bench):
    bench.hold(5, 270)
    bench.tick(pack(4))
    bench.hold(5, 300)
    assert bench.active() == []
    bench.tick(pack(5))
    assert len(bench.active()) == 1


def test_it_closes_alone_after_two_minutes_and_stays_in_the_history(bench: Bench):
    bench.hold(5, 330)
    bench.hold(4, 120)  # hasta T+90 s por debajo: puede ser una reconexión
    assert len(bench.active()) == 1
    bench.tick(pack(4))  # 120 s por debajo
    assert bench.active() == []
    history = bench.every()
    assert len(history) == 1
    assert history[0]["state"] == "closed"
    assert history[0]["closed_by"] == "system"
    assert history[0]["evidence"]["peak"] == 5


def test_a_reconnection_does_not_split_the_incident(bench: Bench):
    bench.hold(5, 330)
    bench.hold(4, 90)
    bench.hold(5, 600)
    assert len(bench.active()) == 1
    assert len(bench.every()) == 1


def test_a_group_that_disappears_closes_its_incident(bench: Bench):
    bench.hold(5, 330)
    for _ in range(5):
        bench.tick()  # la foto llega bien, pero el grupo ya no existe
    assert bench.active() == []
    assert bench.every()[0]["state"] == "closed"


def test_ignored_by_hand_stays_closed_until_the_next_episode(bench: Bench):
    bench.hold(5, 330)
    incident = bench.active()[0]
    closed = post(bench.client, f"/api/incidents/{incident['id']}/close", {"note": "es un evento"})
    assert closed.status_code == 200, closed.text

    bench.hold(6, 900)  # el mismo episodio sigue: no vuelve a salir
    assert bench.active() == []
    assert len(bench.every()) == 1

    bench.hold(3, 150)  # bajan de verdad y acaba el episodio
    bench.hold(5, 330)
    assert len(bench.active()) == 1
    assert len(bench.every()) == 2


@pytest.mark.parametrize(
    "unknown",
    [
        {"source": "heartbeat"},
        {"source": ""},
        {"status": "backup"},
        {"status": "unreadable"},
        {"source": None, "rcon_ok": False},
    ],
)
def test_without_a_reliable_list_it_neither_opens_nor_closes(bench: Bench, unknown: dict[str, Any]):
    bench.hold(5, 900, **unknown)
    assert bench.active() == []

    bench.hold(5, 330)
    assert len(bench.active()) == 1
    bench.hold(0, 600, **unknown)  # «0 conectados» sin confirmar no es una bajada
    assert len(bench.active()) == 1


def test_an_old_agent_without_the_source_field_still_counts(bench: Bench):
    bench.hold(5, 330, source=None)
    assert len(bench.active()) == 1


def test_a_stopped_agent_neither_opens_nor_closes(bench: Bench):
    bench.hold(5, 150)
    for _ in range(20):  # 10 minutos sin fotos nuevas: la última ya no vale
        bench.evaluate()
        bench.clock.advance(30)
    assert bench.active() == []

    # El rato sin datos no cuenta como tiempo por encima del límite.
    bench.hold(5, 300)
    assert bench.active() == []
    bench.tick(pack(5))
    assert len(bench.active()) == 1

    for _ in range(20):
        bench.evaluate()
        bench.clock.advance(30)
    assert len(bench.active()) == 1


def test_a_restart_of_the_central_keeps_the_count_and_the_incident(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        Bench(client, cfg, clock).hold(5, 240)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.hold(5, 90)  # 240 + 60 = 300 s desde el principio
        assert len(bench.active()) == 1
        assert float(bench.active()[0]["evidence"]["since"]) == T0
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.hold(5, 300)
        assert len(bench.every()) == 1


def test_each_server_has_its_own_incident(bench: Bench):
    for _ in range(11):
        bench.snapshot(pack(5))
        bench.snapshot(pack(6), server_id="nexo-2")
        bench.evaluate()
        bench.clock.advance(30)
    assert sorted(item["server_id"] for item in bench.active()) == ["nexo-1", "nexo-2"]
    assert len(bench.every()) == 1  # la bandeja de nexo-1 solo enseña la suya


def test_two_groups_of_the_same_server_do_not_mix(bench: Bench):
    for _ in range(11):
        bench.tick(pack(5), pack(5, group_id=OTHER_GROUP, name="Osos"))
    assert sorted(item["evidence"]["group_name"] for item in bench.active()) == ["Los Lobos", "Osos"]


@pytest.mark.parametrize("name", [TEMP, ""])
def test_a_group_nobody_has_named_yet_is_not_called_by_its_placeholder(bench: Bench, name: str):
    title = "Grupo sin nombre: 5 conectados (máximo 4)"
    for _ in range(11):
        bench.tick(pack(5, name=name))
    incident = bench.active()[0]
    assert incident["title"] == title
    # El dato lleva el nombre guardado: la interfaz traduce a partir de él.
    assert incident["evidence"]["group_name"] == name

    # La que dejó abierta una versión anterior cambia de título en el ciclo siguiente.
    audit.touch_incident(bench.cfg.db_path, incident["id"], title=f"{TEMP}: 5 conectados (máximo 4)")
    bench.tick(pack(5, name=name))
    assert [(item["id"], item["title"]) for item in bench.active()] == [(incident["id"], title)]


def test_the_inbox_links_to_the_group(bench: Bench):
    bench.hold(5, 330)
    item = bench.every()[0]
    assert item["entity"] == {"kind": "group", "id": GROUP}
    assert item["source"] == "central"
    counts = bench.client.get("/api/servers/nexo-1/incidents").json()["counts"]
    assert counts["open_critical"] == 1


def test_limit_and_minutes_come_from_the_config(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    cfg.incidents.group_online_max = 5
    cfg.incidents.group_online_minutes = 1.0
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.hold(5, 300)
        assert bench.active() == []
        bench.hold(6, 90)
        assert [item["evidence"]["limit"] for item in bench.active()] == [5]


def test_zero_turns_the_rule_off_and_closes_what_was_open(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        bench = Bench(client, cfg, clock)
        bench.hold(6, 330)
        assert len(bench.active()) == 1
        cfg.incidents.group_online_max = 0
        bench.hold(6, 600)
        assert bench.active() == []


def test_a_failure_of_the_rule_does_not_stop_the_other_rules(bench: Bench, monkeypatch):
    from sgpanel.central import group_limit

    calls: list[float] = []

    def broken(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(group_limit, "evaluate", broken)
    monkeypatch.setattr(bench.central.chatty, "evaluate", lambda now: calls.append(now) or {})
    bench.evaluate()
    assert calls == [T0]


# -- configuración ------------------------------------------------------------


def _toml(tmp_path: Path, incidents: str) -> Path:
    path = tmp_path / "panel.toml"
    path.write_text(f"[incidents]\n{incidents}\n", encoding="utf-8")
    return path


def test_defaults_are_four_players_and_five_minutes(tmp_path: Path):
    loaded = config.load_config(_toml(tmp_path, ""), env={})
    assert loaded.incidents.group_online_max == 4
    assert loaded.incidents.group_online_minutes == 5.0


def test_the_toml_changes_both_values(tmp_path: Path):
    loaded = config.load_config(
        _toml(tmp_path, "group_online_max = 6\ngroup_online_minutes = 2.5"), env={}
    )
    assert loaded.incidents.group_online_max == 6
    assert loaded.incidents.group_online_minutes == 2.5


@pytest.mark.parametrize("bad", ["group_online_max = -1", "group_online_minutes = 0"])
def test_impossible_values_are_rejected(tmp_path: Path, bad: str):
    with pytest.raises(ConfigError, match=bad.split(" ")[0]):
        config.load_config(_toml(tmp_path, bad), env={}).validate()
