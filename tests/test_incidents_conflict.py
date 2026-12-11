"""incidents.py: regla «conectado al panel y jugando» (SPEC-V3 §10).

Todo con reloj y fuentes inyectados: `evaluate_conflict` no lee el reloj, ni
RCon, ni el ADM; solo escribe incidencias y el inicio del episodio en
`panel.db`. Steam64 sintéticos (§15): 7656119000000000x.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sgpanel import audit, identity, incidents, sessions
from sgpanel.auditmodel import Actor, null_writer
from sgpanel.config import Config
from sgpanel.incidents import (
    ConflictInputs,
    GameJoin,
    PanelLogout,
    evaluate_conflict,
)

from .conftest import make_config

STEAM_A = "76561190000000001"
STEAM_B = "76561190000000002"
STEAM_OWNER = "76561190000000009"

# 2027-01-15T08:00:00Z: instante fijo de todas las evaluaciones.
NOW = 1_800_000_000.0

GRACE = 60.0


@dataclass(frozen=True)
class Session:
    """Lo mínimo que exige `conflict.SessionInfoLike` (+ datos de evidencia)."""

    session_id: str
    steam64: str
    kind: str = "steam"
    ip: str = "203.0.113.7"
    created_at: float = NOW - 3600
    last_activity: float = NOW - 5


def config(tmp_path: Path, **conflict_overrides: Any) -> Config:
    cfg = make_config(tmp_path)
    for key, value in conflict_overrides.items():
        setattr(cfg.conflict, key, value)
    return cfg


def active(cfg: Config, rule: str = incidents.RULE_PANEL_WHILE_PLAYING) -> list[dict]:
    return audit.active_incidents(cfg.db_path, rule)


def of_player(cfg: Config, steam64: str, rule: str = incidents.RULE_PANEL_WHILE_PLAYING):
    for row in active(cfg, rule):
        if row["entity_key"] == f"player:{steam64}":
            return row
    return None


def perms(mapping: dict[str, frozenset[str]]):
    return lambda steam64: mapping.get(steam64, frozenset())


def playing(steam64: str, session_id: str = "aaaa000000000001", **kwargs: Any) -> ConflictInputs:
    """Un solo jugador: sesión viva en el panel y online por RCon.

    Con el alcance por defecto (`privileged`) hace falta algún permiso; el
    jugador de esta ayuda tiene `players.view`.
    """
    return ConflictInputs(
        sessions=[Session(session_id, steam64, **kwargs)],
        online_rcon={steam64},
        online_adm=set(),
        perms_of=lambda candidate: frozenset({"players.view"}),
    )


# -- ventana de gracia --------------------------------------------------------


def test_short_overlap_below_the_grace_window_is_silent(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=GRACE)
    inputs = playing(STEAM_A)

    first = evaluate_conflict(cfg, NOW, inputs)
    assert first["evaluated"] is True
    assert first["overlaps"] == [
        {
            "steam64": STEAM_A,
            "session_ids": ["aaaa000000000001"],
            "sources": ["rcon"],
            "playing": [STEAM_A],
            "start_at": NOW,
            "start_iso": incidents.iso(NOW),
            "alerted": False,
        }
    ]
    assert active(cfg) == []

    again = evaluate_conflict(cfg, NOW + GRACE - 1, inputs)
    assert again["opened"] == 0
    assert active(cfg) == []


def test_persistent_overlap_opens_one_critical_alert_after_the_grace_window(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=GRACE)
    inputs = playing(STEAM_A)
    evaluate_conflict(cfg, NOW, inputs)

    out = evaluate_conflict(cfg, NOW + GRACE, inputs)
    assert out["opened"] == 1
    found = active(cfg)
    assert len(found) == 1

    incident = found[0]
    assert incident["rule"] == "panel_while_playing"
    assert incident["severity"] == "critical"
    assert incident["entity_kind"] == "player"
    assert incident["entity_key"] == f"player:{STEAM_A}"
    assert incidents.incident_json(incident)["entity"] == {"kind": "player", "steam64": STEAM_A}

    body = incidents.incident_json(incident)
    # La incidencia se abre a los 60 s, pero el solape empezó a verse en NOW.
    assert body["opened_iso"] == incidents.iso(NOW + GRACE)
    assert body["first_event_iso"] == incidents.iso(NOW)
    assert body["last_event_iso"] == incidents.iso(NOW + GRACE)

    evidence = incident["evidence"]
    assert evidence["steam64"] == STEAM_A
    assert evidence["sources"] == ["rcon"]
    assert evidence["health"] == {"rcon": "ok", "adm": "ok"}
    assert evidence["ips"] == ["203.0.113.7"]
    assert evidence["sessions"] == [
        {
            "session_id": "aaaa000000000001",
            "kind": "steam",
            "ip": "203.0.113.7",
            "created_at": NOW - 3600,
            "last_activity": NOW - 5,
        }
    ]
    assert evidence["overlap"] == {
        "first_at": NOW,
        "first_iso": incidents.iso(NOW),
        "last_at": NOW + GRACE,
        "last_iso": incidents.iso(NOW + GRACE),
        "seconds": GRACE,
    }
    assert evidence["actions"] == []
    assert evidence["actions_total"] == 0
    assert evidence["actions_truncated"] is False


def test_grace_zero_alerts_on_the_first_observation(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    out = evaluate_conflict(cfg, NOW, playing(STEAM_A))
    assert out["opened"] == 1
    assert [row["evidence"]["overlap"]["first_at"] for row in active(cfg)] == [NOW]


# -- episodio ----------------------------------------------------------------


def test_continuing_overlap_updates_the_same_incident(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=GRACE)
    inputs = playing(STEAM_A)
    evaluate_conflict(cfg, NOW, inputs)
    evaluate_conflict(cfg, NOW + GRACE, inputs)
    first = active(cfg)[0]

    out = evaluate_conflict(cfg, NOW + 5 * GRACE, inputs)
    assert out["opened"] == 0
    again = active(cfg)
    assert [row["id"] for row in again] == [first["id"]]

    body = incidents.incident_json(again[0])
    assert body["first_event_iso"] == incidents.iso(NOW)  # no se mueve
    assert body["last_event_iso"] == incidents.iso(NOW + 5 * GRACE)
    assert body["updated_iso"] == incidents.iso(NOW + 5 * GRACE)
    assert again[0]["evidence"]["overlap"]["last_at"] == NOW + 5 * GRACE


def test_two_sessions_of_the_same_player_are_one_episode(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    inputs = ConflictInputs(
        sessions=[
            Session("aaaa000000000001", STEAM_A, ip="203.0.113.7"),
            Session("aaaa000000000002", STEAM_A, ip="198.51.100.4"),
        ],
        online_rcon={STEAM_A},
        online_adm=set(),
        perms_of=perms({STEAM_A: frozenset({"players.view"})}),
    )
    out = evaluate_conflict(cfg, NOW, inputs)
    assert out["opened"] == 1
    assert out["overlaps"][0]["session_ids"] == ["aaaa000000000001", "aaaa000000000002"]
    found = active(cfg)
    assert len(found) == 1
    assert [item["session_id"] for item in found[0]["evidence"]["sessions"]] == [
        "aaaa000000000001",
        "aaaa000000000002",
    ]
    assert found[0]["evidence"]["ips"] == ["198.51.100.4", "203.0.113.7"]


def test_overlap_that_ends_is_resolved_by_the_system(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    evaluate_conflict(cfg, NOW, playing(STEAM_A))
    incident = active(cfg)[0]

    # A los 90 s sin peticiones la sesión deja de estar viva: el llamador ya no
    # la pasa, y el jugador además consta desconectado.
    gone = ConflictInputs(sessions=[], online_rcon=set(), online_adm=set())
    out = evaluate_conflict(cfg, NOW + 90, gone)
    assert out["closed"] == 1
    assert active(cfg) == []

    closed = audit.list_incidents(cfg.db_path, state="closed")
    assert [row["id"] for row in closed] == [incident["id"]]
    assert closed[0]["closed_by"] == "system"
    assert closed[0]["closed_at"] == NOW + 90
    assert "el solape terminó" in closed[0]["note"]
    # El episodio se olvida: no queda estado en `kv`.
    assert incidents._episode_starts(cfg.db_path) == {}

    # Y un solape nuevo vuelve a esperar la ventana de gracia completa.
    cfg.conflict.grace_seconds = int(GRACE)
    fresh = evaluate_conflict(cfg, NOW + 120, playing(STEAM_A))
    assert fresh["overlaps"][0]["start_at"] == NOW + 120
    assert fresh["overlaps"][0]["alerted"] is False
    assert active(cfg) == []


def test_session_that_stops_being_live_closes_the_alert(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    evaluate_conflict(cfg, NOW, playing(STEAM_A))
    assert len(active(cfg)) == 1

    # Sigue «jugando» según RCon, pero ya no hay sesión viva en el panel.
    out = evaluate_conflict(
        cfg, NOW + 100, ConflictInputs(sessions=[], online_rcon={STEAM_A}, online_adm=None)
    )
    assert out["closed"] == 1
    assert active(cfg) == []


# -- salud de las fuentes -----------------------------------------------------


def test_both_sources_down_does_not_evaluate_nor_close(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    evaluate_conflict(cfg, NOW, playing(STEAM_A))
    incident = active(cfg)[0]

    down = ConflictInputs(
        sessions=[Session("aaaa000000000001", STEAM_A)],
        online_rcon=None,
        online_adm=None,
        health={"rcon": "error", "adm": "missing"},
    )
    out = evaluate_conflict(cfg, NOW + 300, down)
    assert out["evaluated"] is False
    assert out["opened"] == 0 and out["closed"] == 0
    assert out["overlaps"] == []
    assert out["health"] == {"rcon": "error", "adm": "missing"}
    assert [row["id"] for row in active(cfg)] == [incident["id"]]
    assert incidents._episode_starts(cfg.db_path) == {STEAM_A: NOW}

    rule = next(item for item in out["rules"] if item["rule"] == "panel_while_playing")
    assert rule["available"] is True
    assert "no se evalúa" in rule["reason"]
    assert "error" in rule["reason"] and "missing" in rule["reason"]

    # Al volver las fuentes el episodio sigue donde estaba: ni se duplica ni
    # reinicia la gracia.
    back = evaluate_conflict(cfg, NOW + 360, playing(STEAM_A))
    assert back["evaluated"] is True
    assert back["opened"] == 0
    assert [row["id"] for row in active(cfg)] == [incident["id"]]


def test_both_sources_down_without_history_opens_nothing(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    out = evaluate_conflict(
        cfg,
        NOW,
        ConflictInputs(sessions=[Session("aaaa000000000001", STEAM_A)], online_rcon=None, online_adm=None),
    )
    assert out["evaluated"] is False
    assert active(cfg) == []


def test_one_live_source_is_enough_to_evaluate(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    # RCon caído, ADM vivo: se evalúa con el ADM.
    out = evaluate_conflict(
        cfg,
        NOW,
        ConflictInputs(
            sessions=[Session("aaaa000000000001", STEAM_A)],
            online_rcon=None,
            online_adm={STEAM_A},
            perms_of=perms({STEAM_A: frozenset({"players.view"})}),
        ),
    )
    assert out["evaluated"] is True
    assert out["opened"] == 1
    assert active(cfg)[0]["evidence"]["sources"] == ["adm"]
    assert active(cfg)[0]["evidence"]["health"] == {"rcon": "unavailable", "adm": "ok"}


# -- alcance ------------------------------------------------------------------


def test_privileged_scope_only_alerts_accounts_with_permissions(tmp_path: Path):
    cfg = config(tmp_path, scope="privileged", include_owner=True, grace_seconds=0)
    inputs = ConflictInputs(
        sessions=[
            Session("aaaa000000000001", STEAM_A),
            Session("bbbb000000000002", STEAM_B),
            Session("oooo000000000009", STEAM_OWNER),
        ],
        online_rcon={STEAM_A, STEAM_B, STEAM_OWNER},
        online_adm=set(),
        perms_of=perms({STEAM_A: frozenset({"players.view"})}),
        owners=frozenset({STEAM_OWNER}),
    )
    out = evaluate_conflict(cfg, NOW, inputs)
    assert [item["steam64"] for item in out["overlaps"]] == [STEAM_A, STEAM_OWNER]
    assert out["opened"] == 2
    assert of_player(cfg, STEAM_A) is not None
    assert of_player(cfg, STEAM_B) is None
    # El dueño entra sin necesidad de permisos concedidos (§4: los tiene todos).
    assert of_player(cfg, STEAM_OWNER) is not None


def test_owner_can_be_left_out_of_scope(tmp_path: Path):
    cfg = config(tmp_path, scope="privileged", include_owner=False, grace_seconds=0)
    inputs = ConflictInputs(
        sessions=[
            Session("oooo000000000009", STEAM_OWNER),
            Session("aaaa000000000001", STEAM_A),
        ],
        online_rcon={STEAM_OWNER, STEAM_A},
        online_adm=set(),
        perms_of=perms({STEAM_A: frozenset({"map.view"})}),
        owners=frozenset({STEAM_OWNER}),
    )
    out = evaluate_conflict(cfg, NOW, inputs)
    assert [item["steam64"] for item in out["overlaps"]] == [STEAM_A]
    assert of_player(cfg, STEAM_OWNER) is None


def test_scope_all_alerts_any_account(tmp_path: Path):
    cfg = config(tmp_path, scope="all", grace_seconds=0)
    inputs = ConflictInputs(
        sessions=[Session("aaaa000000000001", STEAM_A), Session("bbbb000000000002", STEAM_B)],
        online_rcon={STEAM_A, STEAM_B},
        online_adm=set(),
    )
    out = evaluate_conflict(cfg, NOW, inputs)
    assert out["opened"] == 2
    assert of_player(cfg, STEAM_A) is not None and of_player(cfg, STEAM_B) is not None


def test_emergency_session_never_alerts(tmp_path: Path):
    cfg = config(tmp_path, scope="all", grace_seconds=0)
    # El alcance nunca acepta el Steam64 vacío de la sesión de emergencia (§12),
    # aunque la configuración sea `scope = "all"`.
    in_scope = incidents.scope_filter(cfg.conflict, None, ())
    assert in_scope("") is False
    out = evaluate_conflict(
        cfg,
        NOW,
        ConflictInputs(
            sessions=[Session("eeee000000000000", "")],
            online_rcon={""},
            online_adm={""},
        ),
    )
    assert out["overlaps"] == []
    assert out["opened"] == 0
    assert active(cfg) == []


# -- evidencia: acciones durante el solape -----------------------------------


def test_actions_of_the_sessions_during_the_overlap_go_to_the_evidence(tmp_path: Path):
    cfg = config(tmp_path, scope="all", grace_seconds=0)
    session_id = "aaaa000000000001"
    # Antes del episodio: no cuenta.
    audit.log_v3(cfg.db_path, "session_start", steam64=STEAM_A, session_id=session_id, at=NOW - 60)
    audit.log_v3(
        cfg.db_path,
        "card_view",
        steam64=STEAM_A,
        session_id=session_id,
        target=f"player:{STEAM_B}",
        at=NOW + 5,
    )
    audit.log_v3(
        cfg.db_path, "players.kick", steam64=STEAM_A, session_id=session_id, target=STEAM_B, at=NOW + 20
    )
    # Otra sesión en la misma ventana: no es de las implicadas.
    audit.log_v3(cfg.db_path, "map_view", steam64=STEAM_B, session_id="bbbb000000000002", at=NOW + 25)

    inputs = ConflictInputs(
        sessions=[Session(session_id, STEAM_A)],
        online_rcon={STEAM_A},
        online_adm=set(),
    )
    evaluate_conflict(cfg, NOW - 30, inputs)  # el episodio empieza a verse aquí
    evaluate_conflict(cfg, NOW + 30, inputs)  # se actualiza con lo auditado en la ventana

    evidence = active(cfg)[0]["evidence"]
    assert [item["action"] for item in evidence["actions"]] == ["card_view", "players.kick"]
    assert all(item["session_id"] == session_id for item in evidence["actions"])
    assert evidence["actions"][0]["target"] == f"player:{STEAM_B}"
    assert evidence["actions"][0]["at_iso"] == incidents.iso(NOW + 5)
    assert evidence["actions_total"] == 2
    assert evidence["actions_truncated"] is False


def test_action_evidence_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(incidents, "CONFLICT_ACTIONS_LIMIT", 2)
    cfg = config(tmp_path, scope="all", grace_seconds=0)
    session_id = "aaaa000000000001"
    for offset in range(3):
        audit.log_v3(cfg.db_path, "card_view", session_id=session_id, at=NOW + offset)

    inputs = ConflictInputs(
        sessions=[Session(session_id, STEAM_A)],
        online_rcon={STEAM_A},
        online_adm=set(),
    )
    evaluate_conflict(cfg, NOW, inputs)  # el episodio empieza en NOW
    evaluate_conflict(cfg, NOW + 10, inputs)

    evidence = active(cfg)[0]["evidence"]
    assert evidence["actions_total"] == 3
    assert evidence["actions_truncated"] is True
    # Se quedan las más recientes, en orden cronológico.
    assert [item["at"] for item in evidence["actions"]] == [NOW + 1, NOW + 2]


# -- aviso menor: del panel al juego -----------------------------------------


def test_recent_logout_minor_alert(tmp_path: Path):
    cfg = config(tmp_path, scope="all", recent_logout_minutes=5, grace_seconds=GRACE)
    logout = PanelLogout("aaaa000000000001", STEAM_A, NOW)
    out = evaluate_conflict(
        cfg,
        NOW + 180,
        ConflictInputs(
            recent_logouts=[logout],
            game_joins=[GameJoin(STEAM_A, NOW + 90)],
        ),
    )
    assert out["opened"] == 1
    assert out["minor"] == [
        {
            "steam64": STEAM_A,
            "session_id": "aaaa000000000001",
            "playing": STEAM_A,
            "joined_at": NOW + 90,
            "delay_s": 90.0,
        }
    ]

    found = active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT)
    assert len(found) == 1
    incident = found[0]
    assert incident["rule"] == "panel_while_playing_recent"
    assert incident["severity"] == "warning"
    assert incident["entity_key"].startswith(f"player:{STEAM_A}@")
    assert incidents.incident_json(incident)["entity"] == {"kind": "player", "steam64": STEAM_A}
    evidence = incident["evidence"]
    assert evidence["delay_s"] == 90.0
    assert evidence["logout_iso"] == incidents.iso(NOW)
    assert evidence["joined_iso"] == incidents.iso(NOW + 90)
    assert evidence["window_s"] == 300.0
    # La regla principal no se toca: no había solape.
    assert active(cfg) == []


def test_recent_logout_outside_the_window_or_before_it_is_ignored(tmp_path: Path):
    cfg = config(tmp_path, scope="all", recent_logout_minutes=5)
    logout = PanelLogout("aaaa000000000001", STEAM_A, NOW)
    for joined_at in (NOW + 300, NOW - 30):
        out = evaluate_conflict(
            cfg,
            NOW + 400,
            ConflictInputs(recent_logouts=[logout], game_joins=[GameJoin(STEAM_A, joined_at)]),
        )
        assert out["minor"] == []
        assert out["opened"] == 0
    assert active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT) == []


def test_recent_logout_alert_is_not_duplicated_nor_resurrected(tmp_path: Path):
    cfg = config(tmp_path, scope="all", recent_logout_minutes=5)
    inputs = ConflictInputs(
        recent_logouts=[PanelLogout("aaaa000000000001", STEAM_A, NOW)],
        game_joins=[GameJoin(STEAM_A, NOW + 60)],
    )
    assert evaluate_conflict(cfg, NOW + 120, inputs)["opened"] == 1
    assert evaluate_conflict(cfg, NOW + 150, inputs)["opened"] == 0
    assert len(active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT)) == 1

    incident_id = active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT)[0]["id"]
    audit.close_incident(cfg.db_path, incident_id, by="admin", note="revisado", at=NOW + 200)
    assert evaluate_conflict(cfg, NOW + 240, inputs)["opened"] == 0
    assert active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT) == []


def test_recent_logout_rule_is_disabled_by_default(tmp_path: Path):
    cfg = config(tmp_path, scope="all")  # recent_logout_minutes = 0
    out = evaluate_conflict(
        cfg,
        NOW,
        ConflictInputs(
            recent_logouts=[PanelLogout("aaaa000000000001", STEAM_A, NOW)],
            game_joins=[GameJoin(STEAM_A, NOW + 10)],
        ),
    )
    assert out["minor"] == []
    assert out["opened"] == 0
    rule = next(item for item in out["rules"] if item["rule"] == "panel_while_playing_recent")
    assert rule["available"] is False
    assert "recent_logout_minutes" in rule["reason"]


def test_recent_logout_respects_the_scope(tmp_path: Path):
    cfg = config(tmp_path, scope="privileged", include_owner=True, recent_logout_minutes=5)
    inputs = ConflictInputs(
        recent_logouts=[
            PanelLogout("aaaa000000000001", STEAM_A, NOW),
            PanelLogout("bbbb000000000002", STEAM_B, NOW),
        ],
        game_joins=[GameJoin(STEAM_A, NOW + 10), GameJoin(STEAM_B, NOW + 10)],
        perms_of=perms({STEAM_A: frozenset({"players.view"})}),
    )
    evaluate_conflict(cfg, NOW + 60, inputs)
    found = active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT)
    assert [row["evidence"]["steam64"] for row in found] == [STEAM_A]


# -- conversión de fuentes ----------------------------------------------------


def test_rcon_online_steam64_crosses_guids_without_case(tmp_path: Path):
    guid_a = identity.steam64_to_guid(STEAM_A)
    assert incidents.rcon_online_steam64([STEAM_A, STEAM_B], [guid_a.upper()]) == {STEAM_A}
    assert incidents.rcon_online_steam64([STEAM_A], None) is None
    assert incidents.rcon_online_steam64([STEAM_A], []) == set()
    # Un candidato que no es un Steam64 válido se salta, no rompe la regla.
    assert incidents.rcon_online_steam64(["no-es-steam64", STEAM_A], [guid_a]) == {STEAM_A}


def test_adm_online_steam64_crosses_uids():
    uid_a = identity.steam64_to_uid(STEAM_A)
    assert incidents.adm_online_steam64([STEAM_A, STEAM_B], [uid_a]) == {STEAM_A}
    assert incidents.adm_online_steam64([STEAM_A], None) is None
    assert incidents.adm_online_steam64([STEAM_A], ["uid-desconocido"]) == set()


def test_live_panel_sessions_uses_the_90_second_window(tmp_path: Path):
    cfg = config(tmp_path)
    now = NOW
    token, info = sessions.open_session(
        cfg.db_path, STEAM_A, "steam", "203.0.113.7", "ua", now - 200, null_writer
    )
    # La sesión lleva 200 s sin una petición autenticada: no está «viva» (§10).
    assert incidents.live_panel_sessions(cfg, now) == []

    sessions.validate(cfg.db_path, token, now - 10, 3600, 86400, False, null_writer)
    live = incidents.live_panel_sessions(cfg, now)
    assert [item.session_id for item in live] == [info.session_id]

    # 91 s después de la última petición vuelve a quedarse fuera.
    assert incidents.live_panel_sessions(cfg, now + 100) == []

    # Cerrada a mano: aunque acabara de hacer una petición, ya no está viva.
    _token_b, info_b = sessions.open_session(
        cfg.db_path, STEAM_B, "steam", "198.51.100.4", "ua", now - 30, null_writer
    )
    sessions.close(
        cfg.db_path,
        info_b.session_id,
        "logout",
        now - 5,
        Actor(steam64=STEAM_B, session_id=info_b.session_id, ip="198.51.100.4"),
        null_writer,
    )
    # Cerrada: fuera, aunque la otra sesión siga viva.
    assert [item.session_id for item in incidents.live_panel_sessions(cfg, now - 1)] == [
        info.session_id
    ]


# -- integración con Engine ---------------------------------------------------


def test_engine_runs_the_conflict_rule_only_when_a_provider_is_given(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    plain = incidents.Engine(cfg, clock=lambda: NOW)
    assert [item["rule"] for item in plain.rules()] == [
        "mod_read_only",
        "save_failed",
        "build_blocked_daily",
        "drop_blocked_daily",
        "flag_expiring",
    ]

    engine = incidents.Engine(
        cfg,
        clock=lambda: NOW,
        conflict_source=lambda now: playing(STEAM_A),
    )
    summary = engine.evaluate(NOW)
    assert summary["opened"] == 1
    assert summary["conflict"]["evaluated"] is True
    assert summary["conflict"]["opened"] == 1

    rules = {item["rule"]: item for item in engine.rules()}
    assert rules["panel_while_playing"]["severity"] == "critical"
    assert rules["panel_while_playing"]["available"] is True
    assert rules["panel_while_playing_recent"]["available"] is False
    assert len(engine.rules()) == 7


def test_engine_counts_the_close_of_the_episode(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    state = {"inputs": playing(STEAM_A)}
    engine = incidents.Engine(cfg, clock=lambda: NOW, conflict_source=lambda now: state["inputs"])
    assert engine.evaluate(NOW)["opened"] == 1

    state["inputs"] = ConflictInputs(sessions=[], online_rcon=set(), online_adm=set())
    summary = engine.evaluate(NOW + 60)
    assert summary["closed"] == 1
    assert summary["conflict"]["closed"] == 1
    assert active(cfg) == []


# -- cuentas alternativas de juego (BRIEF H5 §3) -----------------------------

ALT_A = "76561190000000011"  # nunca entra al panel: no tiene fila en `users`
ALT_A2 = "76561190000000012"


def linked_pairs(*pairs: tuple[str, str]):
    """`inputs.linked` simétrico, como lo arma `users.link_map` en `app.py`."""

    def linked(steam64: str) -> frozenset[str]:
        others = {
            alt if account == steam64 else account
            for account, alt in pairs
            if steam64 in (account, alt)
        }
        return frozenset(others - {steam64})

    return linked


def playing_alt(steam64: str, alt: str, *, session_id: str = "aaaa000000000001", **kwargs) -> ConflictInputs:
    """Sesión viva en el panel de `steam64` y la **alternativa** `alt` online por RCon."""
    return ConflictInputs(
        sessions=[Session(session_id, steam64, **kwargs)],
        online_rcon={alt},
        online_adm=set(),
        perms_of=lambda candidate: frozenset({"players.view"}),
        linked=linked_pairs((steam64, alt)),
    )


def test_panel_with_the_main_and_playing_with_the_alt_opens_the_alert(tmp_path: Path):
    """El caso que motivaba el encargo: la alternativa no tiene cuenta en el panel."""
    cfg = config(tmp_path, grace_seconds=0)
    out = evaluate_conflict(cfg, NOW, playing_alt(STEAM_A, ALT_A))
    assert out["opened"] == 1
    assert [item["steam64"] for item in out["overlaps"]] == [STEAM_A]
    assert out["overlaps"][0]["playing"] == [ALT_A]

    incident = of_player(cfg, STEAM_A)  # asociada a la cuenta del panel
    assert incident is not None
    assert incident["rule"] == incidents.RULE_PANEL_WHILE_PLAYING
    body = incidents.incident_json(incident)
    assert body["entity"] == {"kind": "player", "steam64": STEAM_A}
    # El título no nombra la alternativa: eso es evidencia (`audit.view`, Sol R1).
    assert ALT_A not in body["title"]
    evidence = incident["evidence"]
    assert evidence["steam64"] == STEAM_A
    assert evidence["playing"] == [ALT_A]
    assert evidence["playing_alts"] == [ALT_A]
    assert evidence["sources"] == ["rcon"]
    assert [item["session_id"] for item in evidence["sessions"]] == ["aaaa000000000001"]


def test_panel_with_the_alt_and_playing_with_the_main_opens_the_alert(tmp_path: Path):
    """El otro sentido: la alternativa entra al panel y la principal juega."""
    cfg = config(tmp_path, scope="all", grace_seconds=0)
    inputs = ConflictInputs(
        sessions=[Session("ffff000000000001", ALT_A)],
        online_rcon={STEAM_A},
        online_adm=set(),
        linked=linked_pairs((STEAM_A, ALT_A)),
    )
    out = evaluate_conflict(cfg, NOW, inputs)
    assert out["opened"] == 1
    incident = of_player(cfg, ALT_A)  # la incidencia sigue a la sesión del panel
    assert incident is not None
    evidence = incident["evidence"]
    assert evidence["steam64"] == ALT_A
    assert evidence["playing"] == [STEAM_A]
    assert evidence["playing_alts"] == [STEAM_A]


def test_a_foreign_account_online_with_the_group_does_not_open_the_alert(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    inputs = ConflictInputs(
        sessions=[Session("aaaa000000000001", STEAM_A)],
        online_rcon={STEAM_B},  # ni la principal ni su alternativa
        online_adm=set(),
        perms_of=perms({STEAM_A: frozenset({"players.view"})}),
        linked=linked_pairs((STEAM_A, ALT_A)),
    )
    out = evaluate_conflict(cfg, NOW, inputs)
    assert out["opened"] == 0
    assert active(cfg) == []


def test_main_and_alt_both_online_is_one_incident_with_both_accounts(tmp_path: Path):
    cfg = config(tmp_path, grace_seconds=0)
    inputs = ConflictInputs(
        sessions=[Session("aaaa000000000001", STEAM_A)],
        online_rcon={STEAM_A, ALT_A, ALT_A2},
        online_adm=set(),
        perms_of=perms({STEAM_A: frozenset({"players.view"})}),
        linked=linked_pairs((STEAM_A, ALT_A), (STEAM_A, ALT_A2)),
    )
    out = evaluate_conflict(cfg, NOW, inputs)
    assert out["opened"] == 1
    assert len(active(cfg)) == 1
    evidence = active(cfg)[0]["evidence"]
    assert evidence["playing"] == [STEAM_A, ALT_A, ALT_A2]
    assert evidence["playing_alts"] == [ALT_A, ALT_A2]


def test_deleting_the_alt_resolves_the_running_episode(tmp_path: Path):
    """Si la alternativa se borra, el episodio en curso termina en el siguiente ciclo."""
    cfg = config(tmp_path, grace_seconds=0)
    evaluate_conflict(cfg, NOW, playing_alt(STEAM_A, ALT_A))
    assert of_player(cfg, STEAM_A) is not None

    # La alternativa ya no está declarada: el grupo es solo la principal, que no
    # está online. Nadie más juega.
    unlinked = ConflictInputs(
        sessions=[Session("aaaa000000000001", STEAM_A)],
        online_rcon={ALT_A},
        online_adm=set(),
        perms_of=perms({STEAM_A: frozenset({"players.view"})}),
        linked=linked_pairs(),
    )
    out = evaluate_conflict(cfg, NOW + 60, unlinked)
    assert out["closed"] == 1
    assert active(cfg) == []
    assert incidents._episode_starts(cfg.db_path) == {}


def test_recent_logout_warning_with_an_alt(tmp_path: Path):
    """El aviso menor también cruza el grupo; queda asociado a la cuenta del panel."""
    cfg = config(tmp_path, scope="all", recent_logout_minutes=5)
    out = evaluate_conflict(
        cfg,
        NOW + 180,
        ConflictInputs(
            recent_logouts=[PanelLogout("aaaa000000000001", STEAM_A, NOW)],
            game_joins=[GameJoin(ALT_A, NOW + 90)],
            linked=linked_pairs((STEAM_A, ALT_A)),
        ),
    )
    assert out["opened"] == 1
    assert out["minor"] == [
        {
            "steam64": STEAM_A,
            "session_id": "aaaa000000000001",
            "playing": ALT_A,
            "joined_at": NOW + 90,
            "delay_s": 90.0,
        }
    ]
    found = active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT)
    assert [row["entity_key"] for row in found] == [f"player:{STEAM_A}@logout:aaaa000000000001"]
    evidence = found[0]["evidence"]
    assert evidence["steam64"] == STEAM_A  # la cuenta del panel
    assert evidence["playing"] == ALT_A
    assert evidence["playing_alt"] is True
    assert evidence["delay_s"] == 90.0
    assert ALT_A not in found[0]["title"]  # la cuenta que jugó va en la evidencia


def test_recent_logout_warning_ignores_joins_outside_the_group(tmp_path: Path):
    cfg = config(tmp_path, scope="all", recent_logout_minutes=5)
    out = evaluate_conflict(
        cfg,
        NOW + 120,
        ConflictInputs(
            recent_logouts=[PanelLogout("aaaa000000000001", STEAM_A, NOW)],
            game_joins=[GameJoin(STEAM_B, NOW + 60)],
            linked=linked_pairs((STEAM_A, ALT_A)),
        ),
    )
    assert out["opened"] == 0
    assert out["minor"] == []
    assert active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT) == []


# -- lo que se ve sin `audit.view` (revisión de Sol R1) ----------------------


class Viewer:
    """Principal mínimo para `incidents.project`: solo lo que esa función mira."""

    def __init__(self, *granted: str) -> None:
        self.perms = frozenset(granted)

    def has(self, perm: str) -> bool:
        return perm in self.perms


def test_the_projection_does_not_leak_the_alternative_without_audit_view(tmp_path: Path):
    """Con `incidents.view` y sin `audit.view`, ni el título ni nada dicen qué cuenta juega."""
    import json

    cfg = config(tmp_path, grace_seconds=0)
    evaluate_conflict(cfg, NOW, playing_alt(STEAM_A, ALT_A))
    incident = of_player(cfg, STEAM_A)
    assert incident is not None

    viewer = Viewer("incidents.view")
    view = incidents.project(incident, viewer, db=cfg.db_path)

    assert "evidence" not in view  # sigue oculta sin `audit.view`
    assert ALT_A not in json.dumps(view)
    assert STEAM_A in json.dumps(view)  # la cuenta del panel sí: es la incidencia

    # Con `audit.view` la evidencia (y la cuenta que juega) sí está.
    privileged = incidents.project(incident, Viewer("incidents.view", "audit.view"), db=cfg.db_path)
    assert privileged["evidence"]["playing"] == [ALT_A]


def test_the_recent_title_does_not_leak_the_alternative_either(tmp_path: Path):
    import json

    cfg = config(tmp_path, scope="all", recent_logout_minutes=5)
    evaluate_conflict(
        cfg,
        NOW + 180,
        ConflictInputs(
            recent_logouts=[PanelLogout("aaaa000000000001", STEAM_A, NOW)],
            game_joins=[GameJoin(ALT_A, NOW + 90)],
            linked=linked_pairs((STEAM_A, ALT_A)),
        ),
    )
    incident = active(cfg, incidents.RULE_PANEL_WHILE_PLAYING_RECENT)[0]

    view = incidents.project(incident, Viewer("incidents.view"), db=cfg.db_path)

    assert ALT_A not in json.dumps(view)
    assert STEAM_A in json.dumps(view)


def test_the_projection_redacts_a_persisted_title_that_names_an_alternative(tmp_path: Path):
    """Una fila ya escrita con la alternativa en el título tampoco se sirve sin `audit.view`.

    Es lo que pasa con una incidencia creada por una versión anterior del panel (o
    guardada a mano): `project` quita `evidence` pero conserva `title`, así que la
    redacción tiene que cubrir el título de las reglas de conflicto (Sol R2).
    """
    import json

    cfg = config(tmp_path, grace_seconds=0)
    incident_id = audit.create_incident(
        cfg.db_path,
        rule=incidents.RULE_PANEL_WHILE_PLAYING,
        severity="critical",
        entity_kind="player",
        entity_key=f"player:{STEAM_A}",
        title=f"Conectado al panel y jugando: {STEAM_A} (con la alternativa {ALT_A})",
        evidence={"steam64": STEAM_A, "playing": [ALT_A]},
        at=NOW,
        first_event_at=NOW,
        last_event_at=NOW,
    )
    stored = audit.get_incident(cfg.db_path, incident_id)
    assert stored is not None

    view = incidents.project(stored, Viewer("incidents.view"), db=cfg.db_path)

    assert ALT_A not in json.dumps(view)
    assert STEAM_A in view["title"]  # la entidad de la incidencia sí se ve
    assert view["entity"]["steam64"] == STEAM_A

    # Con `audit.view` se sirve tal cual (la evidencia lo dice de todos modos).
    privileged = incidents.project(stored, Viewer("incidents.view", "audit.view"), db=cfg.db_path)
    assert ALT_A in privileged["title"]
