"""conflict.py: solape «conectado al panel y jugando» (SPEC-V3 §10, §13).

Todo con reloj y fuentes inyectados: `overlaps` no mira ni el reloj ni la red.
Las sesiones de los tests imitan a `SessionInfo` de `sgpanel/sessions.py`,
que aquí todavía no existe (otro carril); el módulo no debe importarlo.
Steam64 sintéticos (§15): 7656119000000000x.
"""

from __future__ import annotations

import sqlite3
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
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,), accounts=(STEAM_A,))]


def test_overlap_by_adm_only():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    result = overlaps(sessions, set(), {STEAM_A}, all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_ADM,), accounts=(STEAM_A,))]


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
    assert result == [Overlap(steam64=STEAM_B, session_ids=("bbbb000000000002",), sources=(SOURCE_ADM,), accounts=(STEAM_B,))]


def test_adm_down_still_evaluates_with_rcon():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_B, "bbbb000000000002")]
    result = overlaps(sessions, {STEAM_A}, None, all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,), accounts=(STEAM_A,))]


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
        Overlap(
            steam64=STEAM_A,
            session_ids=("aaaa000000000001", "aaaa000000000003"),
            sources=(SOURCE_RCON,),
            accounts=(STEAM_A,),
        )
    ]


def test_duplicate_session_id_is_not_repeated():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_A, "aaaa000000000001")]
    result = overlaps(sessions, {STEAM_A}, set(), all_in_scope)
    assert result == [Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,), accounts=(STEAM_A,))]


def test_out_of_scope_account_is_ignored():
    sessions = [session(STEAM_A, "aaaa000000000001"), session(STEAM_B, "bbbb000000000002")]
    result = overlaps(sessions, {STEAM_A, STEAM_B}, {STEAM_A, STEAM_B}, only(STEAM_B))
    assert result == [Overlap(steam64=STEAM_B, session_ids=("bbbb000000000002",), sources=(SOURCE_RCON, SOURCE_ADM), accounts=(STEAM_B,))]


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
    assert result == [Overlap(steam64=STEAM_A, session_ids=("xxxx000000000001",), sources=(SOURCE_RCON,), accounts=(STEAM_A,))]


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
    item = Overlap(steam64=STEAM_A, session_ids=("aaaa000000000001",), sources=(SOURCE_RCON,), accounts=(STEAM_A,))
    with pytest.raises(FrozenInstanceError):
        item.steam64 = STEAM_B  # type: ignore[misc]


# -- cuentas alternativas (BRIEF H5 §3) --------------------------------------

ALT_A = "76561190000000011"
ALT_A2 = "76561190000000012"


def linked_map(mapping: dict[str, set[str]]):
    """`linked` de `overlaps`: grupo en los dos sentidos, como `users.link_map`."""

    def linked(steam64: str) -> frozenset[str]:
        return frozenset(mapping.get(steam64, set()))

    return linked


def mutual(pairs: list[tuple[str, str]]) -> dict[str, set[str]]:
    """Mapa simétrico a partir de pares «cuenta del panel, alternativa»."""
    out: dict[str, set[str]] = {}
    for account, alt in pairs:
        out.setdefault(account, set()).add(alt)
        out.setdefault(alt, set()).add(account)
    return out


def test_panel_with_the_main_account_and_playing_with_an_alt():
    """El caso que hoy no salta: panel con la principal, juego con la alternativa."""
    sessions = [session(STEAM_A, "aaaa000000000001")]
    linked = linked_map(mutual([(STEAM_A, ALT_A)]))
    result = overlaps(sessions, {ALT_A}, set(), all_in_scope, linked)
    assert result == [
        Overlap(
            steam64=STEAM_A,  # la incidencia queda en la cuenta del panel
            session_ids=("aaaa000000000001",),
            sources=(SOURCE_RCON,),
            accounts=(ALT_A,),
        )
    ]


def test_panel_with_the_alt_and_playing_with_the_main_account():
    """El otro sentido: sesión de la alternativa (que también entra al panel)."""
    sessions = [session(ALT_A, "ffff000000000001")]
    linked = linked_map(mutual([(STEAM_A, ALT_A)]))
    result = overlaps(sessions, {STEAM_A}, set(), all_in_scope, linked)
    assert result == [
        Overlap(
            steam64=ALT_A,
            session_ids=("ffff000000000001",),
            sources=(SOURCE_RCON,),
            accounts=(STEAM_A,),
        )
    ]


def test_the_group_reaches_the_declaring_account_too():
    """Alternativa de A que entra al panel: la sesión de A también cuenta."""
    # B declaró a A como su alternativa; la sesión del panel es de A.
    sessions = [session(STEAM_A, "aaaa000000000001")]
    linked = linked_map(mutual([(STEAM_B, STEAM_A)]))
    result = overlaps(sessions, {STEAM_B}, set(), all_in_scope, linked)
    assert result is not None and [item.accounts for item in result] == [(STEAM_B,)]


def test_main_and_alt_online_is_one_overlap_with_both_accounts_first_the_main():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    linked = linked_map(mutual([(STEAM_A, ALT_A), (STEAM_A, ALT_A2)]))
    result = overlaps(sessions, {ALT_A2, ALT_A, STEAM_A}, set(), all_in_scope, linked)
    assert result is not None and len(result) == 1
    assert result[0].accounts == (STEAM_A, ALT_A, ALT_A2)  # determinista
    assert result[0].sources == (SOURCE_RCON,)


def test_sources_are_unioned_across_the_group():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    linked = linked_map(mutual([(STEAM_A, ALT_A)]))
    result = overlaps(sessions, {STEAM_A}, {ALT_A}, all_in_scope, linked)
    assert result is not None and result[0].sources == (SOURCE_RCON, SOURCE_ADM)
    assert result[0].accounts == (STEAM_A, ALT_A)


def test_a_foreign_account_playing_with_the_main_in_the_panel_is_not_an_overlap():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    linked = linked_map(mutual([(STEAM_A, ALT_A)]))
    assert overlaps(sessions, {STEAM_C}, set(), all_in_scope, linked) == []


def test_scope_is_asked_about_the_panel_account_not_the_playing_alt():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    linked = linked_map(mutual([(STEAM_A, ALT_A)]))
    calls: list[str] = []

    def in_scope(steam64: str) -> bool:
        calls.append(steam64)
        return False  # la cuenta del panel no está en alcance

    assert overlaps(sessions, {ALT_A}, set(), in_scope, linked) == []
    assert calls == [STEAM_A]


def test_without_linked_the_group_is_the_account_alone():
    sessions = [session(STEAM_A, "aaaa000000000001")]
    assert overlaps(sessions, {ALT_A}, set(), all_in_scope) == []
    result = overlaps(sessions, {STEAM_A}, set(), all_in_scope)
    assert result is not None and result[0].accounts == (STEAM_A,)


def test_playing_order_follows_the_group_even_with_crossed_sources():
    """RCon y ADM pueden ver cuentas distintas: el orden no depende de la fuente."""
    sessions = [session(STEAM_A, "aaaa000000000001")]
    linked = linked_map(mutual([(STEAM_A, ALT_A)]))

    rcon_sees_alt = overlaps(sessions, {ALT_A}, {STEAM_A}, all_in_scope, linked)
    rcon_sees_main = overlaps(sessions, {STEAM_A}, {ALT_A}, all_in_scope, linked)

    assert rcon_sees_alt is not None and rcon_sees_alt[0].accounts == (STEAM_A, ALT_A)
    assert rcon_sees_main is not None and rcon_sees_main[0].accounts == (STEAM_A, ALT_A)
    assert rcon_sees_alt[0].sources == rcon_sees_main[0].sources == (SOURCE_RCON, SOURCE_ADM)


def test_account_group_is_deterministic_and_ignores_the_account_itself():
    assert conflict.account_group(STEAM_A, None) == (STEAM_A,)
    assert conflict.account_group(STEAM_A, linked_map({STEAM_A: {ALT_A2, ALT_A, STEAM_A}})) == (
        STEAM_A,
        ALT_A,
        ALT_A2,
    )


def test_a_broken_link_reader_does_not_break_the_rule():
    def linked(_steam64: str) -> frozenset[str]:
        raise sqlite3.OperationalError("no such table: user_alts")

    sessions = [session(STEAM_A, "aaaa000000000001")]
    result = overlaps(sessions, {STEAM_A}, set(), all_in_scope, linked)
    assert result is not None and result[0].accounts == (STEAM_A,)
