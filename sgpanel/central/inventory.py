"""Peticiones de refresco de inventario del central (BRIEF v2.1 §2).

El central no guarda fotos de inventario: cada `GET …/inventory` pregunta al
agente por la foto guardada y, si hay un refresco en curso, mira el estado de
la orden en `CommandQueue` (el resultado de la orden puede traer una foto más
nueva). Este módulo solo lleva dos cosas por `(server_id, steam64)`:

- el id de la **última** orden de refresco, para que el GET sepa si sigue
  pendiente y pueda devolver su foto;
- el instante del último refresco aceptado, para el límite de 30 s (429).

Vive en memoria y con cerrojo porque las rutas son `async` y esperan al agente
en hilos (`asyncio.to_thread`): dos peticiones simultáneas del mismo jugador no
deben poder saltarse el límite.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

#: Como mucho una petición de foto por jugador cada 30 s (BRIEF §2).
REFRESH_INTERVAL_SECONDS = 30.0

#: Antigüedad máxima de un registro; pasado eso ya no dice nada de nadie.
STALE_SECONDS = 3600.0


class RefreshOrders:
    """Última orden de refresco por jugador y límite de 30 s."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.time
        self._lock = threading.Lock()
        # (server_id, steam64) -> {"order_id": str | None, "at": float}
        self._orders: dict[tuple[str, str], dict[str, Any]] = {}

    def claim(self, server_id: str, steam64: str) -> tuple[bool, float]:
        """Reserva el turno de refresco. `(True, 0.0)` o `(False, segundos)`.

        Quien recibe `True` **debe** llamar a `note` con el id de la orden (o
        soltar el turno con `release` si encolarla falló).
        """
        key = (str(server_id), str(steam64))
        with self._lock:
            moment = float(self._clock())
            current = self._orders.get(key)
            if current is not None:
                elapsed = moment - float(current.get("at") or 0.0)
                if 0 <= elapsed < REFRESH_INTERVAL_SECONDS:
                    return False, REFRESH_INTERVAL_SECONDS - elapsed
            self._orders[key] = {"order_id": None, "at": moment}
            return True, 0.0

    def note(self, server_id: str, steam64: str, order_id: str) -> None:
        """Asocia al jugador la orden que se acaba de encolar."""
        key = (str(server_id), str(steam64))
        with self._lock:
            entry = self._orders.setdefault(key, {"at": float(self._clock())})
            entry["order_id"] = str(order_id)

    def release(self, server_id: str, steam64: str) -> None:
        """Olvida el turno de ese jugador (no llegó a haber foto pedida).

        Sirve para una reserva que no encoló nada y para una orden que el agente
        rechazó (409/502): no hay refresco en curso, así que ni `pending` ni el
        límite de 30 s deben quedarse apuntando a ella.
        """
        key = (str(server_id), str(steam64))
        with self._lock:
            self._orders.pop(key, None)

    def last(self, server_id: str, steam64: str) -> dict[str, Any] | None:
        """Última orden de ese jugador (`{"order_id", "at"}`), o None."""
        key = (str(server_id), str(steam64))
        with self._lock:
            entry = self._orders.get(key)
            if entry is None:
                return None
            if float(self._clock()) - float(entry.get("at") or 0.0) > STALE_SECONDS:
                return None
            return dict(entry)
