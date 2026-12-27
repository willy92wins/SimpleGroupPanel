"""Lo que escribe y lo que tarda en calcularse, a petición de alguien: en un hilo aparte y de uno en uno.

Un handler `async def` corre en el bucle de eventos. Si escribe en la base y el disco se para, el
panel entero deja de contestar. Aquí espera solo quien ha pedido algo que escribe.

Hay un hilo y no varios para que las acciones sigan pasando de una en una, como cuando corrían en
el bucle: entre lo que una comprueba y lo que escribe no se cuela otra (dos clics seguidos no son
dos órdenes).

Los cálculos largos tienen el suyo. Python solo corre un hilo a la vez: con varios calculando, tardan
más todos ellos y también el bucle, que es lo que atiende a los demás.

Quien espera a un agente también tiene los suyos. Con los de `asyncio.to_thread`, que en una máquina
de dos núcleos son seis, las esperas ocupaban el sitio de lo que esperaban: la respuesta del agente.

Y las búsquedas largas. Con los de las demás rutas, cuarenta a la vez dejaban el panel sin contestar a nadie.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from fastapi import Request
from fastapi.routing import APIRoute

from .scan import Stop, Stopped

T = TypeVar("T")

_THREAD = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sgpanel-acciones")
_LONG = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sgpanel-calculos")
_WAITING = ThreadPoolExecutor(max_workers=256, thread_name_prefix="sgpanel-esperas")
_SEARCHING = ThreadPoolExecutor(max_workers=8, thread_name_prefix="sgpanel-buscan")


async def run_in_turn(func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Corre `func` cuando le toque, sin parar el bucle. Para un handler que además espera a alguien."""
    call = functools.partial(func, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_THREAD, call)


async def wait_apart(func: Callable[..., T], /, *args: Any) -> T:
    """Espera a otro (una orden, la respuesta de un agente) sin ocupar los hilos que trabajan."""
    return await asyncio.get_running_loop().run_in_executor(_WAITING, func, *args)


async def compute_in_turn(request: Request, func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T | None:
    """Corre un cálculo largo cuando le toque. Si quien lo pidió se va antes de que empiece, no se hace: None."""
    job = _LONG.submit(func, *args, **kwargs)
    result = asyncio.wrap_future(job)
    leaving = asyncio.ensure_future(_leaves(request))
    try:
        await asyncio.wait({result, leaving}, return_when=asyncio.FIRST_COMPLETED)
        if not result.done() and leaving.exception() is None and job.cancel():
            return None
        return await result
    finally:
        leaving.cancel()


async def until_gone(request: Request, func: Callable[[Stop], T], /) -> T | None:
    """Corre una búsqueda larga. Si quien la pidió se va, se corta, o no llega a empezar: None."""
    stop = Stop()
    job = _SEARCHING.submit(func, stop)
    search = asyncio.wrap_future(job)
    leaving = asyncio.ensure_future(_leaves(request))
    try:
        await asyncio.wait({search, leaving}, return_when=asyncio.FIRST_COMPLETED)
        if not search.done() and leaving.exception() is None:
            stop.interrupt()
            if job.cancel():
                return None
        return await search
    except Stopped:
        return None
    finally:
        stop.interrupt()
        search.cancel()
        leaving.cancel()


async def _leaves(request: Request) -> None:
    """Acaba cuando el cliente cuelga. `request.is_disconnected()` no se entera detrás de un `BaseHTTPMiddleware`."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


def in_turn(handler: Callable[..., T]) -> Callable[..., Awaitable[T]]:
    """Decora un GET que escribe. Las demás rutas pasan por aquí solas (`ActionRoute`)."""

    @functools.wraps(handler)
    async def wrapper(*args: Any, **kwargs: Any) -> T:
        return await run_in_turn(handler, *args, **kwargs)

    return wrapper


class ActionRoute(APIRoute):
    """Ruta que no es GET: con `def`, su handler corre por turnos; con `async def`, en el bucle, y no debe escribir."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        if set(kwargs.get("methods") or ()) - {"GET", "HEAD"} and not inspect.iscoroutinefunction(endpoint):
            endpoint = in_turn(endpoint)
        super().__init__(path, endpoint, **kwargs)
