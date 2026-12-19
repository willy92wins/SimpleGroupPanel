"""perms.py: catálogo cerrado y regla de concesión/revocación (SPEC-V3 §4, §13).

``can_grant`` no distingue conceder de revocar: §4 dice que revocar sigue la misma regla, así que
la tabla de verdad cubre las dos operaciones a la vez.
"""

from __future__ import annotations

import itertools

import pytest

from sgpanel import perms

STEAM_A = "76561190000000001"
STEAM_B = "76561190000000002"

KICK = "players.kick"
GRANT = perms.PERM_GRANT
UNKNOWN = "players.fly"


# -- catálogo -------------------------------------------------------------


def test_catalog_is_the_spec_table_in_order():
    assert perms.PERMISSIONS == (
        "players.view",
        "map.view",
        "inventory.view",
        "inventory.edit",
        "players.kick",
        "players.ban",
        "players.reset",
        "groups.manage",
        "incidents.view",
        "incidents.manage",
        "audit.view",
        "users.view",
        # BRIEF v2.1 §2: permiso nuevo del chat del central.
        "chat.use",
        # BRIEF v2.1 §4: listas de CFTools del servidor.
        "whitelist.manage",
        "priority.manage",
        # PLAN-FINAL §4.E: Chatty (ver y gestionar).
        "chatty.view",
        "chatty.manage",
        # Kanban de tareas por servidor (Panel 2.0).
        "tasks.view",
        "tasks.edit",
        # Red social «Nexo» (fase 1): moderar.
        "social.moderate",
        # BRIEF player-notes: notas, Twitch y usuario del jugador.
        "players.notes",
        "perms.grant",
    )


def test_catalog_has_no_duplicates():
    assert len(set(perms.PERMISSIONS)) == len(perms.PERMISSIONS)


def test_role_templates_are_known_permissions():
    assert {"Moderador", "Admin"} <= set(perms.ROLE_TEMPLATES)
    for role, template in perms.ROLE_TEMPLATES.items():
        assert template, f"plantilla vacía: {role}"
        assert len(set(template)) == len(template), f"permiso repetido en {role}"
        desconocidos = set(template) - set(perms.PERMISSIONS)
        assert not desconocidos, f"{role} trae permisos fuera del catálogo: {desconocidos}"


def test_moderador_template_matches_spec():
    assert set(perms.ROLE_TEMPLATES["Moderador"]) == {
        "players.view",
        "map.view",
        "inventory.view",
        "incidents.view",
        "players.kick",
        "tasks.view",
        "tasks.edit",
    }


def test_admin_template_is_everything_but_perms_grant():
    # Solo el dueño concede `perms.grant` (§16): un rol que lo incluya no se podría aplicar.
    assert set(perms.ROLE_TEMPLATES["Admin"]) == set(perms.PERMISSIONS) - {GRANT}


# -- tabla de verdad de can_grant -----------------------------------------
#
# Variables independientes: permiso conocido o no; cuál es el permiso (uno normal, `perms.grant`,
# desconocido); el actor es dueño o no; el actor tiene `perms.grant` o no; el actor tiene el permiso
# o no; actor == objetivo; el objetivo es dueño o no.


def _casos() -> list[pytest.param]:
    casos = []
    for perm, is_owner, has_grant, holds, same, target_owner, vetoed in itertools.product(
        (KICK, GRANT, UNKNOWN),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
    ):
        casos.append(
            pytest.param(
                perm,
                is_owner,
                has_grant,
                holds,
                same,
                target_owner,
                vetoed,
                id=(
                    f"{perm}|dueño={int(is_owner)}|grant={int(has_grant)}|tiene={int(holds)}"
                    f"|mismo={int(same)}|objetivo-dueño={int(target_owner)}|veto={int(vetoed)}"
                ),
            )
        )
    return casos


@pytest.mark.parametrize("perm,is_owner,has_grant,holds,same,target_owner,vetoed", _casos())
def test_truth_table(perm, is_owner, has_grant, holds, same, target_owner, vetoed):
    actor_perms = frozenset(p for p, yes in ((KICK, holds), (GRANT, has_grant)) if yes)
    actor = STEAM_A
    target = STEAM_A if same else STEAM_B

    # Fórmula independiente del control flow del módulo.
    expected = (
        perm in perms.PERMISSIONS
        and not same
        and not target_owner
        and (is_owner or GRANT in actor_perms)
        and (perm != GRANT or is_owner)
        and (is_owner or not vetoed)
        and (is_owner or perm in actor_perms)
    )

    ok, reason = perms.can_grant(
        actor_perms, is_owner, perm, target_owner, actor, target, vetoed=vetoed
    )

    assert ok is expected
    if ok:
        assert reason == perms.REASON_OK
    else:
        assert reason and reason != perms.REASON_OK


@pytest.mark.parametrize("perm,is_owner,has_grant,holds,target_owner", [
    pytest.param(p, o, g, h, t, id=f"{p}|dueño={int(o)}|grant={int(g)}|tiene={int(h)}|objetivo={int(t)}")
    for p, o, g, h, t in itertools.product((KICK, GRANT, UNKNOWN), (False, True), (False, True), (False, True), (False, True))
])
def test_self_modification_always_denied(perm, is_owner, has_grant, holds, target_owner):
    actor_perms = frozenset(p for p, yes in ((KICK, holds), (GRANT, has_grant)) if yes)
    ok, reason = perms.can_grant(actor_perms, is_owner, perm, target_owner, STEAM_A, STEAM_A)
    assert ok is False
    # Un permiso desconocido se rechaza antes por el catálogo; el resto, por ser uno mismo.
    if perm in perms.PERMISSIONS:
        assert reason == perms.REASON_SELF


def test_another_owner_can_never_be_modified():
    # El dueño tiene todo implícito: concederle no cambia nada y revocarle lo debilitaría.
    for perm in perms.PERMISSIONS:
        ok, reason = perms.can_grant(frozenset(perms.PERMISSIONS), True, perm, True, STEAM_A, STEAM_B)
        assert not ok
        assert reason == perms.REASON_TARGET_OWNER


# -- motivos concretos (para el 403 y la auditoría) -----------------------


def test_owner_grants_any_permission_to_a_plain_user():
    for perm in perms.PERMISSIONS:
        ok, reason = perms.can_grant(frozenset(), True, perm, False, STEAM_A, STEAM_B)
        assert (ok, reason) == (True, perms.REASON_OK), perm


def test_delegate_with_grant_grants_a_permission_it_has():
    actor = frozenset({KICK, GRANT})
    assert perms.can_grant(actor, False, KICK, False, STEAM_A, STEAM_B) == (True, perms.REASON_OK)


def test_without_perms_grant_nothing_is_granted():
    actor = frozenset(perms.PERMISSIONS) - {GRANT}
    ok, reason = perms.can_grant(actor, False, KICK, False, STEAM_A, STEAM_B)
    assert not ok
    assert reason == perms.REASON_NEED_GRANT


def test_without_perms_grant_nothing_is_revoked():
    # Revocar sigue la misma regla que conceder (§4).
    actor = frozenset(perms.PERMISSIONS) - {GRANT}
    ok, reason = perms.can_grant(actor, False, "map.view", False, STEAM_A, STEAM_B)
    assert not ok
    assert reason == perms.REASON_NEED_GRANT


def test_only_owner_grants_perms_grant():
    ok, reason = perms.can_grant(frozenset({GRANT, KICK}), False, GRANT, False, STEAM_A, STEAM_B)
    assert not ok
    assert reason == perms.REASON_GRANT_OWNER_ONLY


def test_only_what_you_have():
    ok, reason = perms.can_grant(frozenset({GRANT}), False, KICK, False, STEAM_A, STEAM_B)
    assert not ok
    assert reason == perms.REASON_NOT_HELD


def test_unknown_permission_is_denied_even_for_the_owner():
    ok, reason = perms.can_grant(frozenset(perms.PERMISSIONS), True, UNKNOWN, False, STEAM_A, STEAM_B)
    assert not ok
    assert UNKNOWN in reason


# -- veto del dueño (hallazgo 3 de Sol) -------------------------------------


def test_a_veto_only_an_owner_lifts_it():
    # B tiene `perms.grant` y el permiso, pero el dueño lo revocó a ese objetivo: no vuelve.
    actor = frozenset({KICK, GRANT})
    assert perms.can_grant(actor, False, KICK, False, STEAM_A, STEAM_B, vetoed=True) == (
        False,
        perms.REASON_VETO,
    )
    # El dueño sí, y sin veto la misma concesión sigue permitida.
    assert perms.can_grant(frozenset(), True, KICK, False, STEAM_A, STEAM_B, vetoed=True) == (
        True,
        perms.REASON_OK,
    )
    assert perms.can_grant(actor, False, KICK, False, STEAM_A, STEAM_B) == (True, perms.REASON_OK)


def test_denials_have_distinct_reasons():
    motivos = [
        perms.can_grant(frozenset(), False, UNKNOWN, False, STEAM_A, STEAM_B)[1],
        perms.can_grant(frozenset(), False, KICK, False, STEAM_A, STEAM_A)[1],
        perms.can_grant(frozenset(), False, KICK, True, STEAM_A, STEAM_B)[1],
        perms.can_grant(frozenset(), False, KICK, False, STEAM_A, STEAM_B)[1],
        perms.can_grant(frozenset({GRANT}), False, GRANT, False, STEAM_A, STEAM_B)[1],
        perms.can_grant(frozenset({GRANT}), False, KICK, False, STEAM_A, STEAM_B)[1],
        perms.can_grant(frozenset({GRANT, KICK}), False, KICK, False, STEAM_A, STEAM_B, vetoed=True)[1],
    ]
    assert len(set(motivos)) == len(motivos)


# -- effective ------------------------------------------------------------


def test_owner_has_every_permission():
    assert perms.effective(frozenset(), True) == frozenset(perms.PERMISSIONS)
    assert perms.effective({KICK}, True) == frozenset(perms.PERMISSIONS)


def test_plain_user_gets_only_what_was_granted():
    assert perms.effective({KICK, "map.view"}, False) == frozenset({KICK, "map.view"})
    assert perms.effective([], False) == frozenset()


def test_effective_drops_unknown_permissions():
    # Una fila obsoleta en la base no debe romper cada petición; el catálogo cerrado actúa al conceder.
    assert perms.effective({KICK, UNKNOWN}, False) == frozenset({KICK})


def test_effective_is_order_insensitive_and_idempotent():
    a = perms.effective([KICK, GRANT, KICK], False)
    b = perms.effective({GRANT, KICK}, False)
    assert a == b == perms.effective(a, False)
