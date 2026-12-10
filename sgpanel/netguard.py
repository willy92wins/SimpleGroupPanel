"""IP real tras el proxy y límite de peticiones (SPEC-V3 §11 y §13).

Detrás de Caddy todas las peticiones llegan desde loopback, así que el peer TCP no identifica al cliente. La IP
real sale de ``X-Forwarded-For`` **solo** cuando el peer pertenece a ``server.trusted_proxies``; en ese caso vale
el primer salto, leído de derecha a izquierda, que no sea de confianza (lo que hay a la izquierda de ese salto lo
escribe el cliente y es falsificable).

``client_ip`` y ``RateLimiter`` no tocan red ni reloj: el peer, la cabecera y ``now`` llegan como parámetros, de
modo que se prueban sin sockets ni ``time.sleep``. El límite de cuerpo de 64 KB (§11) es una constante
(``MAX_BODY_BYTES``) para el middleware del integrador: aquí no hay servidor HTTP.
"""

from __future__ import annotations

import ipaddress
from collections import OrderedDict
from typing import Sequence

#: §11: tamaño máximo del cuerpo de una petición. Lo aplica el middleware de `app.py` (integración).
MAX_BODY_BYTES = 64 * 1024

#: Peticiones simultáneas máximas que atiende el servidor (revisión de Sol, hallazgo 14).
#: El límite de bytes no acota un cuerpo que llega gota a gota: `__main__.py` pasa este tope
#: a Uvicorn (`limit_concurrency`), que responde 503 por encima sin llegar a los routers.
MAX_CONCURRENT_REQUESTS = 64

#: Número máximo de saltos que se aceptan en `X-Forwarded-For`; más = cabecera mal formada.
#: (Basta para acotar también el tamaño: con 32 saltos la cabecera no pasa de ~1,5 KB.)
MAX_FORWARDED_HOPS = 32

#: Claves máximas vivas en un `RateLimiter` (memoria acotada frente a una inundación de IPs).
DEFAULT_MAX_KEYS = 10_000

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse_address(text: str) -> IPAddress | None:
    """Dirección IP plana o None. Rechaza puertos, corchetes y zonas (`fe80::1%eth0`)."""
    text = text.strip()
    if not text or "%" in text or "/" in text:
        return None
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _networks(trusted: Sequence[str]) -> list[IPNetwork]:
    """Redes de confianza. Una entrada inválida se ignora (no hace fallar la petición)."""
    networks: list[IPNetwork] = []
    for entry in trusted:
        try:
            networks.append(ipaddress.ip_network(str(entry).strip(), strict=False))
        except ValueError:
            continue
    return networks


def _is_trusted(address: IPAddress, networks: Sequence[IPNetwork]) -> bool:
    return any(address.version == network.version and address in network for network in networks)


def client_ip(peer: str, forwarded_for: str | None, trusted: Sequence[str]) -> str:
    """IP del cliente tal como la ve el panel (SPEC-V3 §11).

    - Si el peer no está en ``trusted`` (o no es una IP), la cabecera no se cree: devuelve el peer.
    - Si lo está, devuelve el primer salto de ``X-Forwarded-For`` que **no** es de confianza, recorriendo la
      cabecera de derecha a izquierda; lo que queda a su izquierda lo controla el cliente.
    - Cabecera ausente, vacía, con entradas no-IP, demasiado larga, o con todos los saltos de confianza: peer.
    """
    peer_address = _parse_address(peer)
    if peer_address is None:
        return peer

    networks = _networks(trusted)
    if not _is_trusted(peer_address, networks):
        return peer

    if not forwarded_for:
        return peer

    raw_hops = forwarded_for.split(",")
    if len(raw_hops) > MAX_FORWARDED_HOPS:
        return peer

    hops: list[IPAddress] = []
    for raw in raw_hops:
        hop = _parse_address(raw)
        if hop is None:  # entrada vacia o basura: cabecera mal formada
            return peer
        hops.append(hop)

    for hop in reversed(hops):
        if not _is_trusted(hop, networks):
            return str(hop)
    return peer


class RateLimiter:
    """Token bucket en memoria por clave (SPEC-V3 §11; firma exacta de §13).

    ``per_minute`` es la recarga sostenida en peticiones por minuto; ``burst`` la capacidad del cubo (por defecto,
    un minuto de recarga). El reloj se inyecta en ``allow``: nada de ``time.time()`` ni ``time.sleep``.

    Memoria acotada: las claves cuyo cubo ya se ha rellenado del todo no guardan información (valen lo mismo que
    una clave nueva) y se purgan en barridos periódicos; además el número de claves vivas tiene un tope
    (``max_keys``, ``DEFAULT_MAX_KEYS``) con desalojo del menos usado reciente. El desalojo **no** regala una
    ráfaga (revisión de Sol, hallazgo 13): la clave que entra hereda el presupuesto del cubo que desaloja
    (recargado hasta ``now``), de modo que rotar claves no multiplica las fichas disponibles.

    ``per_minute <= 0`` desactiva el límite (``allow`` siempre True); el valor se decide en la configuración, no
    aquí.
    """

    def __init__(self, per_minute: int, burst: int | None = None) -> None:
        self.per_minute = per_minute
        self._rate = max(per_minute, 0) / 60.0
        capacity = per_minute if burst is None else burst
        self._capacity = float(capacity) if capacity and capacity > 0 else 1.0
        # Tiempo de recarga completa: pasado ese tiempo sin usar, la clave no aporta nada.
        self._full_seconds = self._capacity / self._rate if self._rate > 0 else float("inf")
        self.max_keys = DEFAULT_MAX_KEYS
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()  # clave -> (fichas, ultima)
        self._next_sweep = float("-inf")

    def __len__(self) -> int:
        """Claves vivas (para tests de memoria acotada)."""
        return len(self._buckets)

    def allow(self, key: str, now: float) -> bool:
        """Consume una ficha para ``key``; False = limite superado (el llamador responde 429)."""
        if self._rate <= 0:
            return True

        self._sweep_if_due(now)

        bucket = self._buckets.get(key)
        if bucket is None:
            room = max(1, int(self.max_keys))
            # Revisión de Sol, hallazgo 13: la tabla está acotada por `max_keys`, así que un
            # cliente que rote claves puede empujar fuera a una clave que está gastando su
            # ráfaga. Si la clave desalojada volviera (o si la clave nueva es del mismo
            # atacante) y estrenara un cubo lleno, el desalojo regalaría una ráfaga por
            # cada clave nueva. La clave que entra hereda el presupuesto del cubo que
            # desaloja: como máximo lo que ese cubo tenía, nunca la capacidad entera.
            tokens = self._capacity
            while len(self._buckets) >= room:
                _, (evicted_tokens, evicted_last) = self._buckets.popitem(last=False)
                # El presupuesto heredado se recarga hasta `now` igual que si la clave
                # hubiera seguido viva: el desalojo no pierde ni regala fichas.
                refilled = evicted_tokens
                if now > evicted_last:
                    refilled = min(self._capacity, evicted_tokens + (now - evicted_last) * self._rate)
                tokens = min(tokens, refilled)
            last = now
        else:
            tokens, last = bucket
            if now > last:  # reloj hacia atras: no se regalan fichas
                tokens = min(self._capacity, tokens + (now - last) * self._rate)
                last = now
            self._buckets.move_to_end(key)

        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self._buckets[key] = (tokens, last)
        return allowed

    # -- purga -------------------------------------------------------------
    def _sweep_if_due(self, now: float) -> None:
        if now < self._next_sweep or self._full_seconds == float("inf"):
            return
        interval = min(60.0, max(1.0, self._full_seconds))
        self._next_sweep = now + interval
        stale = [key for key, (_, last) in self._buckets.items() if now - last >= self._full_seconds]
        for key in stale:
            del self._buckets[key]
