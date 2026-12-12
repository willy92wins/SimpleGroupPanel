"""R0: inventario de rutas de la app.

Congela el contrato de V2 (`feat/v2c-panel`): la app registra exactamente las 28
rutas (método, ruta) que tenía `sgpanel/app.py` antes de partirla en routers,
y los cinco routers de V3 (rutas de §7) están registrados.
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
    ("GET", "/api/orders/{order_id}"),
    ("GET", "/api/players/{steam64}/inventory/pending"),
    ("GET", "/api/state"),
    ("GET", "/login"),
    ("GET", "/static/app.css"),
    ("GET", "/static/app.js"),
    ("GET", "/static/favicon.svg"),
    ("GET", "/static/login.css"),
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
    assert len(actual) == len(EXPECTED_ROUTES) + len(V3_ROUTES) == 29 + 21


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
