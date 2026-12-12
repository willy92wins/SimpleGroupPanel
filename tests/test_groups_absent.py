"""Servidores sin SimpleGroup (BRIEF §B): estado `absent` de la fuente de grupos.

Recorrido que se prueba aquí, de la fuente a la foto:

1. `sources.groups.read_groups` devuelve `absent` (ni `SimpleGroup/` ni
   `groups.json`, o `profile_dir` sin configurar) y `red` es `false`.
2. `incidents.Engine` no abre nada y cierra lo abierto con la nota
   «SimpleGroup no está instalado».
3. `Panel.build_state` y el snapshot del agente exponen
   `health.groups.status = "absent"`.
4. El central sirve ese mismo `health.groups.status` en
   `GET /api/servers/{id}/state` (la interfaz esconde la pestaña con él).

Con la carpeta `SimpleGroup/` pero sin `groups.json` (`missing`) todo sigue
como antes: incidencia y rojo.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

from sgpanel import audit, incidents
from sgpanel.agent.config import AgentConfig
from sgpanel.agent.snapshot import SnapshotBuilder
from sgpanel.app import create_app
from sgpanel.sources import events as events_source
from sgpanel.sources import groups as groups_source

from .central_helpers import (
    central_client,
    make_central_config,
    principal,
    snapshot_payload,
)
from .conftest import make_config

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC).timestamp()

AGENT = AgentConfig(
    id="machine-a",
    central_url="https://central.example.org",
    server_id="nexo-1",
    publish_seconds=5,
    token="T" * 43,
)


def _engine(cfg) -> incidents.Engine:
    tailer = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)
    return incidents.Engine(
        cfg,
        events=tailer,
        rcon=lambda: ([], ""),
        clock=lambda: NOW,
    )


def _open_read_only(cfg) -> int:
    return audit.create_incident(
        cfg.db_path,
        rule=incidents.RULE_MOD_READ_ONLY,
        severity="critical",
        entity_kind="mod",
        entity_key="mod:mod",
        title="groups.json ilegible o ausente (salud V1)",
        evidence={},
        at=NOW - 60,
    )


# -- 1. la fuente ----------------------------------------------------------


def test_read_groups_without_simplegroup_is_absent(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()

    state = groups_source.read_groups(profile)

    assert state.status == "absent"
    assert state.absent is True
    assert state.readable is False
    assert state.red is False
    assert groups_source.read_groups(None).status == "absent"


def test_read_groups_with_the_folder_but_without_the_file_is_missing(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    (profile / "SimpleGroup").mkdir(parents=True)

    state = groups_source.read_groups(profile)

    assert state.status == "missing"
    assert state.absent is False
    assert state.red is True


# -- 2. las reglas de incidencias -----------------------------------------


def test_absent_groups_do_not_open_an_incident(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    cfg = make_config(tmp_path, profile_dir=profile)

    _engine(cfg).evaluate(NOW)

    assert audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY) == []
    assert audit.active_incidents(cfg.db_path, incidents.RULE_SAVE_FAILED) == []


def test_absent_groups_close_an_open_incident_with_a_note(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    cfg = make_config(tmp_path, profile_dir=profile)
    _open_read_only(cfg)

    _engine(cfg).evaluate(NOW)

    assert audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY) == []
    closed = audit.list_incidents(cfg.db_path, state="closed")
    assert closed and closed[0]["rule"] == incidents.RULE_MOD_READ_ONLY
    assert closed[0]["note"] == "SimpleGroup no está instalado"
    assert closed[0]["closed_by"] == "system"


def test_absent_groups_make_the_flag_rule_unavailable_without_opening_anything(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    cfg = make_config(tmp_path, profile_dir=profile)
    engine = _engine(cfg)

    engine.evaluate(NOW)

    assert audit.active_incidents(cfg.db_path, incidents.RULE_FLAG_EXPIRING) == []
    rule = next(item for item in engine.rules() if item["rule"] == incidents.RULE_FLAG_EXPIRING)
    assert rule["available"] is False
    assert "SimpleGroup" in rule["reason"]


def test_simplegroup_without_groups_json_still_opens_the_incident(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    (profile / "SimpleGroup").mkdir(parents=True)
    cfg = make_config(tmp_path, profile_dir=profile)

    _engine(cfg).evaluate(NOW)

    found = audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY)
    assert len(found) == 1
    assert found[0]["severity"] == "critical"
    assert "salud V1" in found[0]["title"]


# -- 2b. P1-R2-1: `absent` solo si no hay ni rastro del mod ----------------

def _write_events(profile: Path, *events: dict) -> None:
    """Deja un `events-AAAAMMDD.jsonl` con los eventos dados."""
    folder = profile / "events"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "events-20261210.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )


READ_ONLY_EVENT = {
    "v": 1,
    "t": "2026-12-10T11:55:00Z",
    "type": "read_only",
    "reason": "m_GroupsLoadFailed",
}
SAVE_FAILED_EVENT = {
    "v": 1,
    "t": "2026-12-10T11:56:00Z",
    "type": "save_failed",
    "detail": "disk full",
}


def test_p1_r2_1a_corrupt_marker_keeps_the_mod_installed_and_red(tmp_path: Path) -> None:
    """1A: despliegue plano con `groups.json.corrupt` y sin `groups.json`."""
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "groups.json.corrupt").write_text("corrupted", encoding="utf-8")
    (profile / "config.json").write_text('{"m_ConfigVersion": 1}', encoding="utf-8")
    cfg = make_config(tmp_path, profile_dir=profile)

    state = groups_source.read_groups(profile)
    assert state.status != "absent"
    assert state.absent is False
    assert state.corrupt_marker is True
    assert state.red is True

    _engine(cfg).evaluate(NOW)

    found = audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY)
    assert len(found) == 1
    assert found[0]["severity"] == "critical"


def test_p1_r2_1b_flat_events_are_ingested_and_open_alerts(tmp_path: Path) -> None:
    """1B: despliegue plano con `events/` del mod y sin `groups.json`."""
    base = tmp_path
    profile = base / "SimpleGroup"
    profile.mkdir()
    _write_events(profile, READ_ONLY_EVENT, SAVE_FAILED_EVENT)
    cfg = make_config(base, profile_dir=profile)

    state = groups_source.read_groups(profile)
    assert state.absent is False

    _engine(cfg).evaluate(NOW)

    assert len(audit.events_of_type(cfg.db_path, incidents.EVENT_READ_ONLY)) == 1
    assert len(audit.events_of_type(cfg.db_path, incidents.EVENT_SAVE_FAILED)) == 1
    assert len(audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY)) == 1
    assert len(audit.active_incidents(cfg.db_path, incidents.RULE_SAVE_FAILED)) == 1


def test_p1_r2_1c_losing_the_mod_folder_does_not_close_the_alert(tmp_path: Path) -> None:
    """1C: layout anidado y, después, `SimpleGroup/` desaparece."""
    base = tmp_path
    profile = base / "profiles"
    sg_dir = profile / "SimpleGroup"
    (sg_dir / "events").mkdir(parents=True)
    (sg_dir / "events" / "events-20261210.jsonl").write_text(
        json.dumps(READ_ONLY_EVENT) + "\n", encoding="utf-8"
    )
    cfg = make_config(base, profile_dir=profile)
    engine = _engine(cfg)

    engine.evaluate(NOW)
    before = audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY)
    assert len(before) == 1

    shutil.rmtree(sg_dir)
    assert groups_source.read_groups(profile).absent is True
    engine.evaluate(NOW + 60)

    after = audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY)
    assert len(after) == 1, "la incidencia se autocerró al desaparecer la carpeta"
    closed = audit.list_incidents(cfg.db_path, state="closed")
    assert all(row["note"] != "SimpleGroup no está instalado" for row in closed)


def test_p1_r2_1_absent_without_mod_events_still_closes(tmp_path: Path) -> None:
    """Un perfil de verdad sin nada del mod sigue siendo `absent` y cierra."""
    profile = tmp_path / "profile"
    profile.mkdir()
    cfg = make_config(tmp_path, profile_dir=profile)
    _open_read_only(cfg)

    _engine(cfg).evaluate(NOW)

    assert groups_source.read_groups(profile).absent is True
    assert audit.active_incidents(cfg.db_path, incidents.RULE_MOD_READ_ONLY) == []
    closed = audit.list_incidents(cfg.db_path, state="closed")
    assert closed and closed[0]["note"] == "SimpleGroup no está instalado"


# -- 3. la salud y la foto del agente -------------------------------------


def test_build_state_and_snapshot_expose_absent(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    cfg = make_config(tmp_path, profile_dir=profile)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    panel = app.state.panel

    state = panel.build_state()
    assert state["health"]["groups"]["status"] == "absent"
    assert state["health"]["groups"]["red"] is False
    assert state["groups"] == []

    body = SnapshotBuilder(clock=lambda: NOW).build(panel, AGENT)
    assert body["state"]["health"]["groups"]["status"] == "absent"
    assert body["state"]["health"]["groups"]["red"] is False


# -- 4. el central sirve el estado nuevo ----------------------------------


def test_central_state_forwards_the_absent_status(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        central = client.app.state.central
        payload = snapshot_payload("nexo-1")
        payload["state"]["health"]["groups"] = {
            "status": "absent",
            "source": "",
            "error": "SimpleGroup no está instalado",
            "corrupt_marker": False,
            "red": False,
        }
        central.store.apply_snapshot(payload)

        state = client.get("/api/servers/nexo-1/state").json()

    assert state["health"]["groups"]["status"] == "absent"
    assert state["health"]["groups"]["red"] is False
