"""Cuerpo del snapshot del agente (`docs/AGENT-PROTOCOL.md` §snapshot)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from sgpanel import audit, incidents
from sgpanel.agent.config import AgentConfig
from sgpanel.agent.snapshot import EVENTS_LIMIT, SnapshotBuilder, iso_z

from .agentfake import FakePanel
from .conftest import FIXTURES, make_config

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 11, 18, 0, 0, tzinfo=UTC).timestamp()

CONTRACT_KEYS = {
    "server_id",
    "agent_id",
    "agent_version",
    "sent_at",
    "seq",
    "state",
    "map",
    "events",
    "incidents",
}

AGENT = AgentConfig(
    id="machine-a",
    central_url="https://central.example.org",
    server_id="nexo-1",
    publish_seconds=5,
    token="T" * 43,
)


@pytest.fixture()
def panel(tmp_path: Path) -> FakePanel:
    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    audit.init_db(cfg.db_path)
    return FakePanel(cfg)


def _line(second: int, text: str) -> str:
    return f"18:00:{second:02d} | {text}"


def _feed(panel: FakePanel, lines: list[str]) -> None:
    base = dt.datetime(2026, 12, 3, 18, 0, 0)
    panel.serverlog.feed([(base + dt.timedelta(seconds=index), line) for index, line in enumerate(lines)])


def test_body_has_contract_keys_and_no_steam_profile(panel: FakePanel) -> None:
    builder = SnapshotBuilder(clock=lambda: NOW)

    body = builder.build(panel, AGENT)

    assert set(body) == CONTRACT_KEYS
    assert body["server_id"] == "nexo-1"
    assert body["agent_id"] == "machine-a"
    assert body["agent_version"]
    assert body["sent_at"] == "2026-12-11T18:00:00Z"
    assert body["seq"] == 1
    assert body["state"]["players"], "el fixture debe traer jugadores"
    for player in body["state"]["players"]:
        assert "steam_name" not in player
        assert "avatar_url" not in player
        assert "dayz_name" in player
    assert "incidents" not in body["state"]

    # `map` sale de build_map, sin imagen.
    assert set(body["map"]) >= {"ok", "world_size", "has_image", "flags", "players"}
    assert "image" not in body["map"]

    assert body["events"] == {"after": None, "items": [], "cursor": body["events"]["cursor"]}
    assert body["incidents"] == []


def test_seq_increments_per_snapshot(panel: FakePanel) -> None:
    builder = SnapshotBuilder(clock=lambda: NOW)
    assert builder.build(panel, AGENT)["seq"] == 1
    assert builder.build(panel, AGENT)["seq"] == 2
    assert SnapshotBuilder(clock=lambda: NOW).build(panel, AGENT)["seq"] == 1  # reinicio -> 1


def test_events_cursor_advances_and_does_not_drop(panel: FakePanel) -> None:
    builder = SnapshotBuilder(clock=lambda: NOW)
    _feed(
        panel,
        [
            _line(1, 'Player "Dev" (id=uid-1 pos=<1.0, 2.0, 3.0>) is connected'),
            _line(2, 'Player "Dev" (id=uid-1 pos=<1.0, 2.0, 3.0>) has been disconnected'),
        ],
    )

    first = builder.build(panel, AGENT)
    items = first["events"]["items"]
    assert len(items) == 2
    assert items[0]["kind"] == "connected"
    assert first["events"]["after"] is None
    cursor = first["events"]["cursor"]
    assert isinstance(cursor, str) and cursor

    # Respuesta perdida: el agente reenvía con el mismo `after` y el mismo
    # cursor (el central deduplica por `(server_id, cursor)`).
    retry = builder.build(panel, AGENT, after=None)
    assert retry["events"]["items"] == items
    assert retry["events"]["cursor"] == cursor

    # Cursor confirmado: nada nuevo y el cursor no retrocede.
    empty = builder.build(panel, AGENT, after=cursor)
    assert empty["events"]["items"] == []
    assert empty["events"]["cursor"] == cursor

    # Un evento nuevo entra solo él.
    _feed(panel, [_line(3, 'Player "Dev" (id=uid-1 pos=<1.0, 2.0, 3.0>) is connected')])
    fresh = builder.build(panel, AGENT, after=cursor)
    assert len(fresh["events"]["items"]) == 1
    assert fresh["events"]["items"][0]["raw"].startswith("18:00:03")
    assert fresh["events"]["cursor"] != cursor


def test_events_are_capped_at_500(panel: FakePanel) -> None:
    builder = SnapshotBuilder(clock=lambda: NOW)
    lines = [_line(0, f"Player \"Dev\" (id=uid-{index} pos=<1.0, 2.0, 3.0>) is connected") for index in range(520)]
    panel.serverlog.feed(
        [(dt.datetime(2026, 12, 3, 18, 0, 0) + dt.timedelta(seconds=index), line) for index, line in enumerate(lines)]
    )

    first = builder.build(panel, AGENT)
    assert len(first["events"]["items"]) == EVENTS_LIMIT == 500
    second = builder.build(panel, AGENT, after=first["events"]["cursor"])
    assert len(second["events"]["items"]) == 20


def test_cursor_from_another_boot_restarts_from_the_ring(panel: FakePanel) -> None:
    _feed(panel, [_line(1, 'Player "Dev" (id=uid-1 pos=<1.0, 2.0, 3.0>) is connected')])

    items, cursor = panel.serverlog.since("otroarranque:999")

    assert len(items) == 1
    assert cursor.endswith(":1")


def test_open_incidents_use_contract_kinds(tmp_path: Path) -> None:
    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    audit.init_db(cfg.db_path)
    audit.create_incident(
        cfg.db_path,
        rule=incidents.RULE_MOD_READ_ONLY,
        severity=incidents.SEVERITY[incidents.RULE_MOD_READ_ONLY],
        entity_kind="mod",
        entity_key="mod:mod",
        title="El mod no puede escribir",
        evidence={"events": 3},
        at=NOW,
    )
    closed_id = audit.create_incident(
        cfg.db_path,
        rule=incidents.RULE_SAVE_FAILED,
        severity="critical",
        entity_kind="mod",
        entity_key="mod:save",
        title="Falló el guardado",
        at=NOW - 10,
    )
    audit.close_incident(cfg.db_path, closed_id, by="system", at=NOW)
    builder = SnapshotBuilder(clock=lambda: NOW)

    body = builder.build(FakePanel(cfg), AGENT)

    assert len(body["incidents"]) == 1
    item = body["incidents"][0]
    assert set(item) == {"id", "kind", "severity", "title", "opened_at", "details"}
    assert item["kind"] == "read_only"
    assert item["severity"] == "critical"
    assert item["title"] == "El mod no puede escribir"
    assert item["opened_at"] == "2026-12-11T18:00:00Z"
    assert item["details"] == {"events": 3}


def test_iso_z_helper() -> None:
    assert iso_z(None) is None
    assert iso_z(NOW) == "2026-12-11T18:00:00Z"


def test_serverlog_keeps_as_dict_shape(panel: FakePanel) -> None:
    """El cursor nuevo no cambia `/api/server-events`: `as_dict` sigue igual."""
    _feed(panel, [_line(1, 'Player "Dev" (id=uid-1 pos=<1.0, 2.0, 3.0>) is connected')])
    event = next(iter(panel.serverlog._events))

    assert set(event.as_dict()) == {"t", "kind", "category", "steam64", "uid", "name", "pos", "text", "raw"}
    assert event.seq == 1


def test_serverlog_since_limit_advances_cursor(panel: FakePanel) -> None:
    _feed(panel, [_line(index % 60, f"Player \"Dev\" (id=uid-{index} pos=<1.0, 2.0, 3.0>) is connected") for index in range(5)])

    items, cursor = panel.serverlog.since(None, limit=2)
    assert len(items) == 2
    items2, cursor2 = panel.serverlog.since(cursor, limit=2)
    assert len(items2) == 2
    assert cursor2 != cursor
    assert items2[0]["uid"] != items[0]["uid"]


def test_each_event_item_carries_its_own_cursor(panel: FakePanel) -> None:
    # Contrato v1: el central deduplica por (server_id, item.cursor).
    _feed(
        panel,
        [
            _line(1, 'Player "Dev" (id=uid-1 pos=<1.0, 2.0, 3.0>) is connected'),
            _line(2, 'Player "Dev" (id=uid-1 pos=<1.0, 2.0, 3.0>) has been disconnected'),
        ],
    )
    body = SnapshotBuilder(clock=lambda: NOW).build(panel, AGENT)
    items = body["events"]["items"]
    assert len(items) == 2
    cursors = [item["cursor"] for item in items]
    assert len(set(cursors)) == 2
    assert cursors[-1] == body["events"]["cursor"]
