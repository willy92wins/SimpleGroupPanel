"""R0: inventario de rutas de la app.

Congela el contrato de V2 (`feat/v2c-panel`): la app registra exactamente las 28
rutas (método, ruta) que tenía `sgpanel/app.py` antes de partirla en routers,
y los cinco routers de V3 (rutas de §7) están registrados.

Desde el Panel 2.0 congela también la lista del **modo central**: es
otra app, con las rutas globales, las propias del central y las del agente.
"""

from __future__ import annotations

import importlib
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.routing import APIRoute
from starlette.applications import Starlette

from sgpanel import routes
from sgpanel.app import create_app
from sgpanel.deps import require_session

from .conftest import make_config

# Copiada de sgpanel/app.py ANTES del refactor (28 pares), no de los routers nuevos.
EXPECTED_ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/"),
    ("GET", "/api/audit"),
    ("GET", "/api/bans"),
    ("GET", "/api/incidents"),
    ("GET", "/api/inventory/classes"),
    ("GET", "/api/map"),
    ("GET", "/api/map/image"),
    ("GET", "/api/map/loot-tiers/{tier_id}"),
    ("GET", "/api/orders/{order_id}"),
    ("GET", "/api/players/{steam64}/inventory/pending"),
    ("GET", "/api/state"),
    ("GET", "/login"),
    ("GET", "/static/app.css"),
    ("GET", "/static/app.js"),
    ("GET", "/static/chatty.css"),
    ("GET", "/static/chatty.js"),
    ("GET", "/static/favicon.svg"),
    ("GET", "/static/heat.css"),
    ("GET", "/static/heat.js"),
    ("GET", "/static/inventory-db.css"),
    ("GET", "/static/inventory-db.js"),
    ("GET", "/static/login.css"),
    ("GET", "/static/login.js"),
    ("GET", "/static/social.css"),
    ("GET", "/static/social.js"),
    ("GET", "/static/tasks.css"),
    ("POST", "/api/bans/guid/{guid}/remove"),
    ("POST", "/api/groups/{group_id}/dissolve"),
    ("POST", "/api/groups/{group_id}/members/{steam64}/remove"),
    ("POST", "/api/incidents/{incident_id}/close"),
    ("POST", "/api/incidents/{incident_id}/seen"),
    ("POST", "/api/players/{steam64}/ban"),
    ("POST", "/api/players/{steam64}/inventory/add"),
    ("POST", "/api/players/{steam64}/inventory/pending/{order_id}/cancel"),
    ("POST", "/api/players/{steam64}/inventory/remove"),
    ("POST", "/api/players/{steam64}/inventory/snapshot"),
    ("POST", "/api/players/{steam64}/kick"),
    ("POST", "/api/players/{steam64}/reset"),
    ("POST", "/login"),
    ("POST", "/logout"),
)


# Rutas que añade la V3 (docs/SPEC-V3.md §7), en sus routers de V3.
V3_ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/auth/steam"),
    ("GET", "/auth/steam/return"),
    ("GET", "/auth/emergency"),
    ("POST", "/api/session/touch"),
    ("GET", "/api/me"),
    ("GET", "/api/me/card"),
    ("GET", "/api/me/sessions"),
    ("GET", "/api/players/{steam64}/card"),
    ("GET", "/api/users"),
    ("POST", "/api/users/{steam64}/grants"),
    ("DELETE", "/api/users/{steam64}/grants/{perm}"),
    ("POST", "/api/users/{steam64}/disable"),
    ("GET", "/api/sessions"),
    ("POST", "/api/sessions/{session_id}/close"),
    # BRIEF h2-events: eventos del servidor (ADM + StorageLogger).
    ("GET", "/api/server-events"),
    # BRIEF h5-alts: cuentas alternativas de juego (propias y de otra cuenta).
    ("GET", "/api/me/alts"),
    ("POST", "/api/me/alts"),
    ("DELETE", "/api/me/alts/{alt}"),
    ("GET", "/api/users/{steam64}/alts"),
    ("POST", "/api/users/{steam64}/alts"),
    ("DELETE", "/api/users/{steam64}/alts/{alt}"),
)

V3_ROUTER_MODULES: tuple[str, ...] = ("steam_auth", "me", "access", "sessions", "card")


# Rutas del modo central (Panel 2.0): las globales que se montan (auth, `/api/me`,
# usuarios, sesiones, auditoría, chat), las propias del central
# (`sgpanel/central/routes.py`, incluida la ficha propia `…/me/card` y el atajo a
# CFTools del BRIEF v2.1) y las del agente. También va congelada la lista: una
# ruta de más o de menos en el central falla aquí.
CENTRAL_ROUTES: tuple[tuple[str, str], ...] = (
    ("DELETE", "/api/cftools/bans/{ban_id}"),
    ("DELETE", "/api/chatty/accounts/{account_id}"),
    ("DELETE", "/api/chatty/channels/{channel_id}"),
    ("DELETE", "/api/icons/{classname}"),
    ("DELETE", "/api/me/alts/{alt}"),
    ("DELETE", "/api/servers/{server_id}/priority/{steam64}"),
    ("DELETE", "/api/servers/{server_id}/whitelist/{steam64}"),
    # Red social «Nexo» (fases 1 y 2).
    ("DELETE", "/api/social/comments/{comment_id}"),
    ("DELETE", "/api/social/follow/{handle}"),
    ("DELETE", "/api/social/mute/{handle}"),
    ("DELETE", "/api/social/posts/{post_id}"),
    ("DELETE", "/api/social/posts/{post_id}/like"),
    ("DELETE", "/api/social/posts/{post_id}/repost"),
    ("DELETE", "/api/users/{steam64}/alts/{alt}"),
    ("DELETE", "/api/users/{steam64}/grants/{perm}"),
    ("GET", "/"),
    ("GET", "/agent/v1/commands"),
    ("GET", "/api/audit"),
    ("GET", "/api/bans"),
    ("GET", "/api/cftools/bans"),
    ("GET", "/api/cftools/banlist"),
    ("GET", "/api/cftools/{steam64}"),
    ("GET", "/api/chat/messages"),
    ("GET", "/api/chat/participants"),
    ("GET", "/api/chat/search"),
    ("GET", "/api/chat/unread"),
    # PLAN-FINAL §4: Chatty (canales, presentes, eventos, descarga, cuentas).
    ("GET", "/api/chatty/accounts"),
    ("POST", "/api/chatty/accounts/device/{flow_id}"),  # sondeo del flujo, con CSRF
    ("GET", "/api/chatty/channels"),
    ("GET", "/api/chatty/channels/{channel_id}/present"),
    ("GET", "/api/chatty/download"),
    ("GET", "/api/chatty/events"),
    ("GET", "/api/chatty/matches"),
    ("GET", "/api/chatty/present"),
    ("GET", "/api/icons"),
    ("GET", "/api/icons/{classname}.png"),
    ("GET", "/api/incidents"),
    ("GET", "/api/inventory/classes"),
    ("GET", "/api/map"),
    ("GET", "/api/map/image"),
    ("GET", "/api/me"),
    ("GET", "/api/me/alts"),
    ("GET", "/api/me/card"),
    ("GET", "/api/me/sessions"),
    ("GET", "/api/orders/{order_id}"),
    ("GET", "/api/players/{steam64}/card"),
    ("GET", "/api/players/{steam64}/inventory/pending"),
    ("GET", "/api/server-events"),
    ("GET", "/api/servers"),
    ("GET", "/api/servers/{server_id}/bans"),
    ("GET", "/api/servers/{server_id}/cftools/bans-online"),
    ("GET", "/api/servers/{server_id}/cftools/info"),
    ("GET", "/api/servers/{server_id}/commands/{command_id}"),
    # Historial de los grupos del mod.
    ("GET", "/api/servers/{server_id}/group-history"),
    ("GET", "/api/servers/{server_id}/heat"),
    ("GET", "/api/servers/{server_id}/incidents"),
    ("GET", "/api/servers/{server_id}/leaderboard"),
    ("GET", "/api/servers/{server_id}/map"),
    ("GET", "/api/servers/{server_id}/map/image"),
    ("GET", "/api/servers/{server_id}/map/loot-tiers/{tier_id}"),
    ("GET", "/api/servers/{server_id}/me/card"),
    ("GET", "/api/servers/{server_id}/players/{steam64}/cftools"),
    # Sesiones, recorrido y eventos de un jugador.
    ("GET", "/api/servers/{server_id}/players/{steam64}/history"),
    # BRIEF v2.2: nombre y foto de Steam de cualquier jugador de ese servidor.
    ("GET", "/api/servers/{server_id}/players/{steam64}/identity"),
    ("GET", "/api/servers/{server_id}/players/{steam64}/names"),
    ("GET", "/api/servers/{server_id}/players/{steam64}/inventory"),
    ("GET", "/api/servers/{server_id}/priority"),
    ("GET", "/api/servers/{server_id}/server-events"),
    ("GET", "/api/servers/{server_id}/state"),
    # Kanban de tareas por servidor (Panel 2.0).
    ("GET", "/api/servers/{server_id}/tasks"),
    ("GET", "/api/servers/{server_id}/tasks/attachments/{attachment_id}"),
    ("GET", "/api/servers/{server_id}/tasks/{task_id}"),
    ("GET", "/api/servers/{server_id}/whitelist"),
    ("GET", "/api/sessions"),
    ("GET", "/api/state"),
    # Red social «Nexo» (fases 1 y 2): feeds, perfiles, posts, fotos, comentarios y avisos.
    ("GET", "/api/social/alerts"),
    ("GET", "/api/social/alerts/count"),
    ("GET", "/api/social/feed"),
    ("GET", "/api/social/handles"),
    ("GET", "/api/social/me"),
    ("GET", "/api/social/media/{media_id}"),
    ("GET", "/api/social/posts/{post_id}"),
    ("GET", "/api/social/posts/{post_id}/comments"),
    ("GET", "/api/social/profiles/{handle}"),
    ("GET", "/api/social/reports"),
    ("GET", "/api/social/tags/{tag}"),
    # Avisos de menciones en comentarios de tareas.
    ("GET", "/api/tasks/mentions"),
    ("GET", "/api/users"),
    ("GET", "/api/users/{steam64}/alts"),
    ("GET", "/auth/emergency"),
    ("GET", "/auth/steam"),
    ("GET", "/auth/steam/return"),
    ("GET", "/login"),
    ("GET", "/static/app.css"),
    ("GET", "/static/app.js"),
    ("GET", "/static/chatty.css"),
    ("GET", "/static/chatty.js"),
    ("GET", "/static/favicon.svg"),
    ("GET", "/static/heat.css"),
    ("GET", "/static/heat.js"),
    ("GET", "/static/inventory-db.css"),
    ("GET", "/static/inventory-db.js"),
    ("GET", "/static/login.css"),
    ("GET", "/static/login.js"),
    ("GET", "/static/social.css"),
    ("GET", "/static/social.js"),
    ("GET", "/static/tasks.css"),
    ("POST", "/agent/v1/results"),
    ("POST", "/agent/v1/snapshot"),
    ("POST", "/api/bans/guid/{guid}/remove"),
    ("POST", "/api/chat/messages"),
    ("POST", "/api/chat/read"),
    # PLAN-FINAL §4: Chatty (alta de canal y device flow de la cuenta).
    ("POST", "/api/chatty/accounts/device"),
    ("POST", "/api/chatty/channels"),
    ("PATCH", "/api/chatty/channels/{channel_id}"),
    # Red social «Nexo» (fase 1).
    ("PATCH", "/api/social/me"),
    ("PATCH", "/api/social/posts/{post_id}"),
    ("POST", "/api/groups/{group_id}/dissolve"),
    ("POST", "/api/groups/{group_id}/members/{steam64}/remove"),
    # BRIEF sniping-history: seen/close de incidencias del central (Chatty…).
    ("POST", "/api/incidents/{incident_id}/close"),
    ("POST", "/api/incidents/{incident_id}/seen"),
    ("POST", "/api/me/alts"),
    ("POST", "/api/players/{steam64}/ban"),
    ("POST", "/api/players/{steam64}/inventory/add"),
    ("POST", "/api/players/{steam64}/inventory/pending/{order_id}/cancel"),
    ("POST", "/api/players/{steam64}/inventory/remove"),
    ("POST", "/api/players/{steam64}/inventory/snapshot"),
    ("POST", "/api/players/{steam64}/kick"),
    ("POST", "/api/players/{steam64}/reset"),
    ("POST", "/api/servers/{server_id}/bans/guid/{guid}/remove"),
    ("POST", "/api/servers/{server_id}/players/{steam64}/ban"),
    ("POST", "/api/servers/{server_id}/players/{steam64}/inventory/snapshot"),
    ("POST", "/api/servers/{server_id}/players/{steam64}/kick"),
    ("POST", "/api/servers/{server_id}/priority"),
    # Kanban de tareas por servidor (Panel 2.0).
    ("POST", "/api/servers/{server_id}/tasks"),
    ("POST", "/api/servers/{server_id}/tasks/{task_id}"),
    ("POST", "/api/servers/{server_id}/tasks/{task_id}/assign"),
    ("POST", "/api/servers/{server_id}/tasks/{task_id}/comments"),
    ("POST", "/api/servers/{server_id}/tasks/{task_id}/comments/{comment_id}/delete"),
    ("POST", "/api/servers/{server_id}/tasks/{task_id}/delete"),
    ("POST", "/api/servers/{server_id}/tasks/{task_id}/mentions/read"),
    ("POST", "/api/servers/{server_id}/tasks/{task_id}/move"),
    ("POST", "/api/servers/{server_id}/whitelist"),
    ("POST", "/api/session/touch"),
    ("POST", "/api/sessions/{session_id}/close"),
    # Red social «Nexo» (fases 1 y 2).
    ("POST", "/api/social/alerts/read"),
    ("POST", "/api/social/comments/{comment_id}/hide"),
    ("POST", "/api/social/comments/{comment_id}/unhide"),
    ("POST", "/api/social/follow/{handle}"),
    ("POST", "/api/social/mention-profiles"),
    ("POST", "/api/social/mute/{handle}"),
    ("POST", "/api/social/posts"),
    ("POST", "/api/social/posts/{post_id}/comments"),
    ("POST", "/api/social/posts/{post_id}/hide"),
    ("POST", "/api/social/posts/{post_id}/like"),
    ("POST", "/api/social/posts/{post_id}/repost"),
    ("POST", "/api/social/posts/{post_id}/unhide"),
    ("POST", "/api/social/reports"),
    ("POST", "/api/social/reports/{report_id}/resolve"),
    ("POST", "/api/users/{steam64}/alts"),
    ("POST", "/api/users/{steam64}/disable"),
    ("POST", "/api/users/{steam64}/grants"),
    ("POST", "/login"),
    ("POST", "/logout"),
    ("PUT", "/api/icons/{classname}"),
    # BRIEF player-notes: notas, Twitch y usuario del jugador.
    ("PUT", "/api/players/{steam64}/notes"),
)


def _route_pairs(app: Starlette) -> list[tuple[str, str]]:
    """(método, ruta) de cada `APIRoute` registrado, sin deduplicar."""
    pairs: list[tuple[str, str]] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods or ()):
            pairs.append((method, route.path))
    return pairs


def test_app_registers_exactly_the_v2_and_v3_routes(tmp_path: Path):
    app = create_app(make_config(tmp_path))

    actual = _route_pairs(app)

    # Listas ordenadas, no conjuntos: una ruta repetida o una de más/de menos falla aquí.
    assert sorted(actual) == sorted(EXPECTED_ROUTES + V3_ROUTES)
    assert len(actual) == len(EXPECTED_ROUTES) + len(V3_ROUTES) == 40 + 21


def test_the_central_app_registers_exactly_its_routes(tmp_path: Path):
    """El central monta otras rutas (ninguna de 1.x que dependa de un servidor)."""
    from .central_helpers import make_central_config

    app = create_app(
        make_central_config(tmp_path), queued_poll_interval=None, incidents_interval=0
    )

    actual = _route_pairs(app)

    assert sorted(actual) == sorted(CENTRAL_ROUTES)
    assert len(actual) == len(CENTRAL_ROUTES) == 166


def test_v3_routers_are_registered(tmp_path: Path, monkeypatch):
    for name in V3_ROUTER_MODULES:
        module = importlib.import_module(f"sgpanel.routes.{name}")
        router = getattr(module, "router", None)
        assert isinstance(router, APIRouter), f"sgpanel/routes/{name}.py no expone `router`"
        assert router.routes, f"sgpanel/routes/{name}.py no tiene rutas"
        # Identidad, no `in`: `Router.__eq__` compara solo `routes`, y todos los
        # routers con las mismas rutas serían iguales.
        assert any(router is candidate for candidate in routes.ALL_ROUTERS), (
            f"el router de {name}.py no está registrado"
        )

    # Prueba de que `create_app` registra de verdad los routers de `ALL_ROUTERS`:
    # un router marcador añadido a la lista aparece en la app resultante.
    marker = APIRouter()

    @marker.get("/__r0_marker__", dependencies=[Depends(require_session)])
    def _marker() -> dict[str, bool]:
        return {"ok": True}

    monkeypatch.setattr(routes, "ALL_ROUTERS", routes.ALL_ROUTERS + (marker,))
    app = create_app(make_config(tmp_path))

    assert "/__r0_marker__" in {route.path for route in app.routes}
