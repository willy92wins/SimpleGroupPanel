"""Routers de la aplicación, uno por área (R0: extraídos de `app.py` sin cambios).

`ALL_ROUTERS` es la lista que registra `create_app`, en este orden. Los cinco
últimos están vacíos a propósito: son los huecos que rellenan los carriles de V3
(`docs/SPEC-V3.md` §3, §7, §8 y §13), y ya se registran para que cada carril
solo tenga que añadir rutas a su fichero.
"""

from fastapi import APIRouter

from . import (
    access,
    audit,
    bans,
    card,
    groups,
    incidents,
    inventory,
    map,
    me,
    orders,
    players,
    sessions,
    state,
    steam_auth,
)
from .auth_pages import router as auth_pages_router

ALL_ROUTERS: tuple[APIRouter, ...] = (
    auth_pages_router,
    state.router,
    players.router,
    bans.router,
    groups.router,
    map.router,
    orders.router,
    inventory.router,
    incidents.router,
    audit.router,
    # -- huecos de V3, todavía sin rutas ---------------------------------
    steam_auth.router,
    me.router,
    access.router,
    sessions.router,
    card.router,
)
