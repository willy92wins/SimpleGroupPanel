"""Catálogo de permisos y regla de concesión (SPEC-V3 §4 y §13).

Módulo puro: no toca base de datos ni reloj. El catálogo es cerrado (un permiso que no esté en
``PERMISSIONS`` es un error) y los roles son plantillas de interfaz que se expanden a permisos
sueltos antes de guardarlos; en la base solo hay permisos sueltos (§4).

Reglas de concesión y revocación (la misma regla para las dos, §4):

- Solo se modifica a otro: nadie se modifica a sí mismo.
- El dueño tiene todos los permisos implícitos y no se le revoca nada, así que no se modifica a un
  dueño (un permiso ya lo tiene; quitárselo lo debilitaría).
- Hace falta ``perms.grant``; el dueño lo tiene implícito.
- Solo se concede (o revoca) lo que uno tiene.
- ``perms.grant`` solo lo concede un dueño.
- Un permiso que el dueño revocó a esa cuenta (veto, §4) solo lo devuelve un dueño.
- Permiso desconocido: no.
"""

from __future__ import annotations

from collections.abc import Iterable

#: Permiso que habilita conceder y revocar (el dueño lo tiene implícito).
PERM_GRANT = "perms.grant"

#: Catálogo cerrado, en el orden de la tabla de SPEC-V3 §4.
PERMISSIONS: tuple[str, ...] = (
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
    # BRIEF v2.1 §2: chat de administración (solo en el central).
    "chat.use",
    # BRIEF v2.1 §4: listas de CFTools del servidor (solo en el central).
    "whitelist.manage",
    "priority.manage",
    # Chatty (PLAN-FINAL §4.E): ver canales, presentes, eventos y coincidencias
    # (y descargarlos) y gestionar canales y cuentas de Twitch.
    "chatty.view",
    "chatty.manage",
    # Kanban de tareas por servidor (Panel 2.0, solo en el central).
    "tasks.view",
    "tasks.edit",
    # Red social «Nexo» (fase 1, solo en el central): moderar.
    "social.moderate",
    # BRIEF player-notes: editar notas, Twitch y usuario del jugador.
    "players.notes",
    PERM_GRANT,
)

_PERMISSION_SET = frozenset(PERMISSIONS)

#: Plantillas de la interfaz (§4). No llevan ``perms.grant``: solo lo concede un dueño (§16), así
#: que un rol que lo incluyera prometería algo que la regla de concesión prohíbe después.
ROLE_TEMPLATES: dict[str, tuple[str, ...]] = {
    "Moderador": (
        "players.view",
        "map.view",
        "inventory.view",
        "incidents.view",
        "players.kick",
        # Kanban de tareas por servidor (Panel 2.0).
        "tasks.view",
        "tasks.edit",
    ),
    "Admin": (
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
        # BRIEF v2.1 §2: chat de administración (solo en el central).
        "chat.use",
        # BRIEF v2.1 §4: whitelist y cola de prioridad de CFTools (`Admin`, no
        # `Moderador`).
        "whitelist.manage",
        "priority.manage",
        # PLAN-FINAL §4.E: ver y gestionar Chatty (`Admin`, no `Moderador`); el
        # dueño puede concederlos sueltos.
        "chatty.view",
        "chatty.manage",
        # Kanban de tareas por servidor (Panel 2.0).
        "tasks.view",
        "tasks.edit",
        # Red social «Nexo» (fase 1).
        "social.moderate",
        # BRIEF player-notes: notas, Twitch y usuario del jugador.
        "players.notes",
    ),
}

# Motivos cortos y estables (van a la auditoría y al detalle del 403).
REASON_OK = "ok"
REASON_UNKNOWN = "permiso desconocido"
REASON_SELF = "nadie se modifica a sí mismo"
REASON_TARGET_OWNER = "el objetivo es dueño: sus permisos son irrevocables"
REASON_NEED_GRANT = f"permiso requerido: {PERM_GRANT}"
REASON_GRANT_OWNER_ONLY = f"solo un dueño concede {PERM_GRANT}"
REASON_NOT_HELD = "no puedes conceder un permiso que no tienes"
REASON_VETO = "el dueño revocó este permiso a esa cuenta (veto): solo un dueño puede volver a concederlo"


def effective(granted: Iterable[str], is_owner: bool) -> frozenset[str]:
    """Permisos efectivos de una cuenta: el dueño tiene el catálogo entero; el resto, lo concedido.

    Los permisos desconocidos que hubiera en la base se descartan: el catálogo es cerrado y una fila
    obsoleta no debe tumbar cada petición. Quien concede ya no puede crear filas así (``can_grant``).
    """
    if is_owner:
        return frozenset(PERMISSIONS)
    return frozenset(perm for perm in granted if perm in _PERMISSION_SET)


def can_grant(
    actor_perms: frozenset[str],
    actor_is_owner: bool,
    perm: str,
    target_is_owner: bool,
    actor_steam64: str,
    target_steam64: str,
    *,
    vetoed: bool = False,
) -> tuple[bool, str]:
    """¿Puede ``actor_steam64`` conceder o revocar ``perm`` a ``target_steam64``?

    Devuelve ``(ok, motivo)``; el motivo es ``"ok"`` o una descripción corta de la regla que lo
    impide (sin datos personales más allá de los Steam64 que ya recibe).

    ``vetoed`` dice si el dueño revocó antes ese permiso a esa cuenta (§4: veto). Solo se pasa al
    conceder: revocar no devuelve nada, y un veto vivo y una concesión viva se excluyen.
    """
    if perm not in _PERMISSION_SET:
        return False, f"{REASON_UNKNOWN}: {perm}"
    if actor_steam64 == target_steam64:
        return False, REASON_SELF
    if target_is_owner:
        return False, REASON_TARGET_OWNER
    if not actor_is_owner and PERM_GRANT not in actor_perms:
        return False, REASON_NEED_GRANT
    if perm == PERM_GRANT and not actor_is_owner:
        return False, REASON_GRANT_OWNER_ONLY
    if vetoed and not actor_is_owner:
        return False, REASON_VETO
    if not actor_is_owner and perm not in actor_perms:
        return False, REASON_NOT_HELD
    return True, REASON_OK
