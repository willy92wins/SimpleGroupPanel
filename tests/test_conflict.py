"""conflict.py: solape «conectado al panel y jugando» (SPEC-V3 §10, §13).

Todo con reloj y fuentes inyectados: `overlaps` no mira ni el reloj ni la red.
Las sesiones de los tests imitan a `SessionInfo` de `sgpanel/sessions.py`,
que aquí todavía no existe (otro carril); el módulo no debe importarlo.
Steam64 sintéticos (§15): 7656119000000000x.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from sgpanel import conflict
from sgpanel.conflict import SOURCE_ADM, SOURCE_RCON, Overlap, overlaps

STEAM_A = "76561190000000001"
STEAM_B = "76561190000000002"
STEAM_C = "76561190000000003"
EMERGENCY = ""  # sesión de emergencia (§12): sin Steam64


@dataclass(frozen=True)
class Session:
    """Copia local de `SessionInfo` (§13) para no depender de sessions.py."""

    session_id: str
    steam64: str
    kind: str = "steam"
    ip: str = "203.0.113.7"
    created_at: float = 1_700_000_000.0
    last_activity: float = 1_700_000_100.0


def session(steam64: str, session_id: str, **kwargs: Any) -> Session:
    return Session(session_id=session_id, steam64=steam64, **kwargs)


def all_in_scope(_steam64: str) -> bool:
    return True


def only(*steam64s: str):
    """`in_scope` que solo alcanza a los Steam64 indicados."""

    def _in_scope(steam64: str) -> bool:
        return steam64 in steam64s

    return _in_scope


# -- sin solape ----------------------------------------------------------


def test_no_overlap_when_nobody_is_playing():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_B, "bbbb000000000002")]
    assert overlaps(sessions, set(), set(), all_in_scope) == []


def test_no_overlap_when_other_players_are_playing():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    assert overlaps(sessions, {STEAM_C}, {STEAM_C}, all_in_scope) == []


def test_no_sessions_with_a_live_source_is_empty_not_none():
    assert overlaps([], {STEAM_A}, set(), all_in_scope) == []
    assert overlaps([], None, set(), all_in_scope) == []


# -- solape por cada fuente ---------------------------------------------


def test_overlap_by_rcon_only():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    result = overlaps(sessions, {STEAM_A}, set(), all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,))]


def test_overlap_by_adm_only():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    result = overlaps(sessions, set(), {STEAM_A}, all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_ADM,))]


def test_overlap_by_both_sources_lists_them_in_fixed_order():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    result = overlaps(sessions, {STEAM_A}, {STEAM_A}, all_in_scope)
    assert result is not None
    assert len(result) == 1
    assert result[0].sources == (SOURCE_RCON, SOURCE_ADM) == conflict.SOURCES


def test_sources_order_does_not_depend_on_set_iteration():
    # Sets de muchos elementos: el orden de las fuentes sale del módulo, no del set.
    sessions = [session(STEAM_A, "aaaa000000000001")]
    rcon = {f"7656119000000{i:04d}" for i in range(50)} | {STEAM_A}
    adm = {f"7656119000001{i:04d}" for i in range(50)} | {STEAM_A}
    result = overlaps(sessions, rcon, adm, all_in_scope)
    assert result is not None
    assert result[0].sources == (SOURCE_RCON, SOURCE_ADM)


# -- salud de las fuentes ------------------------------------------------


def test_both_sources_down_returns_none():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    assert overlaps(sessions, None, None, all_in_scope) is None
    # Ni siquiera se consulta el alcance: la regla no se evalúa (§10).
    calls: list[str] = []
    assert overlaps(sessions, None, None, lambda steam64: calls.append(steam64) or True) is None
    assert calls == []


def test_rcon_down_still_evaluates_with_adm():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_B, "bbbb000000000002")]
    result = overlaps(sessions, None, {STEAM_B}, all_in_scope)
    assert result == [Overlap(steam64=STEAM_B, session_ids=("bbbb000000000002",), sources=(SOURCE_ADM,))]


def test_adm_down_still_evaluates_with_rcon():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_B, "bbbb000000000002")]
    result = overlaps(sessions, {STEAM_A}, None, all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,))]


def test_one_source_down_and_nobody_playing_is_empty_not_none():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    assert overlaps(sessions, None, set(), all_in_scope) == []


# -- agrupación y alcance ------------------------------------------------


def test_several_sessions_of_one_steam64_share_one_overlap():
    sessions = [
        session(STEAM_A, "aaaa000000000001"),
        session(STEAM_B, "bbbb000000000002"),
        session(STEAM_A, "aaaa000000000003"),
    ]
    result = overlaps(sessions, {STEAM_A}, set(), all_in_scope)
    assert result == [
        Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001", "aaaa000000000003"), sources=(SOURCE_RCON,))
    ]


def test_duplicate_session_id_is_not_repeated():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_A, "aaaa000000000001")]
    result = overlaps(sessions, {STEAM_A}, set(), all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,))]


def test_out_of_scope_account_is_ignored():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_B, "bbbb000000000002")]
    result = overlaps(sessions, {STEAM_A, STEAM_B}, {STEAM_A, STEAM_B}, only(STEAM_B))
    assert result == [Overlap(steam64=STEAM_B, session_ids=("bbbb000000000002",), sources=(SOURCE_RCON, SOURCE_ADM))]


def test_scope_is_only_asked_about_online_accounts():
    sessions = [
        session(STEAM_A, "aaaa000000000001"),  # en línea: se consulta
        session(STEAM_B, "bbbb000000000002"),  # fuera de línea: no
        session(EMERGENCY, "eeee000000000000"),  # emergencia: nunca
    ]
    calls: list[str] = []

    def in_scope(steam64: str) -> bool:
        calls.append(steam64)
        return True

    overlaps(sessions, {STEAM_A}, set(), in_scope)
    assert calls == [STEAM_A]


def test_emergency_session_is_ignored_even_if_a_source_lists_it():
    sessions = [session(EMERGENCY, "eeee000000000000")]
    assert overlaps(sessions, {EMERGENCY}, {EMERGENCY}, all_in_scope) == []


# -- contrato de entrada y orden de salida -------------------------------


def test_accepts_any_object_with_the_two_attributes():
    # El Protocol es estructural: no hace falta Session ni SessionInfo.
    sessions = [SimpleNamespace(session_id="xxxx000000000001", steam64=STEAM_A)]
    result = overlaps(sessions, {STEAM_A}, None, all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("xxxx000000000001",), sources=(SOURCE_RCON,))]


def test_overlaps_follow_first_appearance_order():
    sessions = [
        session(STEAM_C, "cccc000000000003"),
        session(STEAM_A, "aaaa000000000001"),
        session(STEAM_B, "bbbb000000000002"),
    ]
    result = overlaps(sessions, {STEAM_A, STEAM_B, STEAM_C}, set(), all_in_scope)
    assert result is not None
    assert [item.steam64 for item in result] == [STEAM_C, STEAM_A, STEAM_B]
    assert all(item.sources == (SOURCE_RCON,) for item in result)


def test_overlap_is_frozen():
    item = Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,))
    with pytest.raises(FrozenInstanceError):
        item.steam64 = STEAM_B  # type: ignore[misc]
