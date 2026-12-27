"""Buscar entre muchas líneas: por trozos, varios a la vez, y sin acabar lo que ya nadie espera.

Encontrar una palabra entre un millón de eventos es leerlos todos, y con un hilo son segundos. SQLite deja
trabajar a los demás hilos mientras lee: varios, cada uno con su trozo, tardan una parte.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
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

_POOL = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="sgpanel-busquedas")


class Stopped(Exception):
    """Se ha cortado: quien lo pidió ya no lo espera."""


class Stop:
    """Lo que se está mirando para alguien, para poder cortarlo desde otro hilo."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy: list[Any] = []
        self._asked = False

    def interrupt(self) -> None:
        """Corta lo que haya en marcha, y lo que venga después no llega a empezar."""
        with self._lock:
            self._asked = True
            for one in self._busy:
                one.interrupt()

    @contextlib.contextmanager
    def watch(self, one: Any) -> Iterator[None]:
        """Mientras dure, `interrupt` corta también a `one`: una conexión u otro `Stop`."""
        with self._lock:
            if self._asked:
                raise Stopped
            self._busy.append(one)
        try:
            yield
        except sqlite3.OperationalError:
            if self._asked:
                raise Stopped from None
            raise
        finally:
            with self._lock:
                self._busy.remove(one)


def by_parts(
    db_path: Any,
    parts: Sequence[Part],
    look: Callable[[Any, Part], T],
    stop: Stop,
    enough: Callable[[list[T]], bool] = lambda found: False,
) -> list[T]:
    """Lo que da `look(conexión, trozo)` con cada trozo, en su orden. Cuando ya hay bastante, los demás no se miran."""
    mine = Stop()

    def one(part: Part, size: int = 0) -> T:
        conn = audit.connect(db_path)
        try:
            with mine.watch(conn):
                conn.execute(f"PRAGMA mmap_size = {size}")
                return look(conn, part)
        finally:
            # La conexión vuelve a las que usan todos: que no se quede con la base entera a la vista.
            try:
                conn.execute("PRAGMA mmap_size = 0")
            finally:
                conn.close()

    with stop.watch(mine):
        if len(parts) == 1:
            return [one(parts[0])]
        jobs = [_POOL.submit(one, part, MAPPED) for part in parts]
        found: list[T] = []
        try:
            for part, job in zip(parts, jobs):
                # Si los hilos están con la búsqueda de otro, no les espera: la sigue el de quien la ha pedido.
                found.append(one(part, MAPPED) if job.cancel() else job.result())
                if enough(found):
                    break
        finally:
            for job in jobs:
                job.cancel()
            mine.interrupt()
        return found
