"""Buscar entre muchas líneas: por trozos, varios a la vez, y sin acabar lo que ya nadie espera.

Encontrar una palabra entre un millón de eventos es leerlos todos, y con un hilo son segundos. SQLite deja
trabajar a los demás hilos mientras lee: varios, cada uno con su trozo, tardan una parte.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from . import audit

T = TypeVar("T")
Part = TypeVar("Part")

#: Hilos que ayudan, los mismos para todas las búsquedas. En esa máquina también corre el juego: la mitad de los
#: núcleos como mucho. Con más de cuatro no va más rápido.
THREADS = max(1, min(4, (os.cpu_count() or 1) // 2))

#: Leer la base como memoria ahorra una llamada a Windows por página, que era la mitad del tiempo.
MAPPED = 1 << 40

#: Cada cuántos pasos de SQLite se mira si hay que parar: unas cuantas veces por segundo.
LOOK_EVERY = 100_000

_POOL = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="sgpanel-busquedas")


class Stopped(Exception):
    """Se ha cortado: quien lo pidió ya no lo espera."""


class Stop:
    """Aviso de que ya no lo espera nadie. Con `outer`, vale también el de fuera.

    Cada consulta lo mira de vez en cuando y se corta ella. `sqlite3.Connection.interrupt` no sirve: si llega justo antes de
    que la consulta empiece, no hace nada, y la consulta sigue hasta el final.
    """

    def __init__(self, outer: Stop | None = None) -> None:
        self._asked = False
        self._outer = outer

    def interrupt(self) -> None:
        self._asked = True

    def asked(self) -> bool:
        return self._asked or (self._outer is not None and self._outer.asked())

    @contextlib.contextmanager
    def watch(self, conn: Any) -> Iterator[None]:
        """Mientras dure, lo que lea `conn` se corta si se pide, haya empezado ya o no."""
        if self.asked():
            raise Stopped
        conn.set_progress_handler(self.asked, LOOK_EVERY)
        try:
            yield
        except sqlite3.OperationalError:
            if self.asked():
                raise Stopped from None
            raise
        finally:
            conn.set_progress_handler(None, 0)


def by_parts(
    db_path: Any,
    parts: Sequence[Part],
    look: Callable[[Any, Part], T],
    stop: Stop,
    enough: Callable[[list[T]], bool] = lambda found: False,
) -> list[T]:
    """Lo que da `look(conexión, trozo)` con cada trozo, en su orden. Cuando ya hay bastante, los demás no se miran."""
    mine = Stop(stop)

    def one(part: Part, mapped: bool = True) -> T:
        # Mientras alguien tiene la base como memoria, Windows no deja recortar el fichero: conexión propia, y se cierra.
        with contextlib.closing(audit.connect(db_path, pooled=not mapped)) as conn, mine.watch(conn):
            if mapped:
                conn.execute(f"PRAGMA mmap_size = {MAPPED}")
            return look(conn, part)

    if len(parts) == 1:
        return [one(parts[0], mapped=False)]
    jobs = [_POOL.submit(one, part) for part in parts]
    found: list[T] = []
    try:
        for part, job in zip(parts, jobs):
            # Si los hilos están con la búsqueda de otro, no les espera: la sigue el de quien la ha pedido.
            found.append(one(part) if job.cancel() else job.result())
            if enough(found):
                break
    finally:
        for job in jobs:
            job.cancel()
        mine.interrupt()
    return found
