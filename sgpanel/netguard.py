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

#: Revisión de Sol R2 (P0): subidas con el cuerpo pendiente por IP en `NetGate`.
#: Sustituye al cupo global de Uvicorn (`limit_concurrency`, retirado): una IP sin
#: cuenta solo puede retener este número de lecturas a la vez y la quinta recibe 429;
#: el resto de peticiones del panel no compite por un cupo común.
MAX_PENDING_BODIES_PER_IP = 4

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
    ráfaga (revisión de Sol, hallazgos 13 y R2 P2): solo se cede el hueco de un cubo ya recargado del todo (no
    guarda nada); un cubo con saldo pendiente de recarga se conserva —una IP agotada no recupera fichas por
    rotar claves— y las claves nuevas, con la tabla llena, comparten un presupuesto común conservador (una ficha,
    recargada al ritmo normal). Rotar claves no multiplica las fichas disponibles.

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
        # Presupuesto común de las claves nuevas cuando la tabla está llena de cubos
        # con recarga pendiente: (fichas, ultima). Arranca vacío, capacidad 1.
        self._shared: tuple[float, float] | None = None
        self._next_sweep = float("-inf")
        # Antes de esta hora no hay ningún cubo lleno. Gastar fichas solo lo retrasa, así que basta con
        # mirarla al meter uno: sin ella, con la tabla llena, cada clave nueva la recorría entera.
        self._none_full_before = float("inf")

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
            # Revisión de Sol R2 (P2): la ronda 1 heredaba el presupuesto del cubo
            # expulsado, y una IP agotada recuperaba fichas en cuanto otra clave la
            # desalojaba. Ahora solo se cede el hueco de un cubo ya recargado del
            # todo (equivalente a una clave nueva: no guarda nada); los cubos con
            # recarga pendiente se conservan y las claves nuevas comparten un
            # presupuesto común conservador. Rotar claves no multiplica fichas.
            if len(self._buckets) < room:
                tokens, last = self._capacity, now
            else:
                victim = self._fully_refilled_key(now)
                if victim is None:
                    return self._allow_shared(now)
                del self._buckets[victim]
                tokens, last = self._capacity, now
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
        self._none_full_before = min(self._none_full_before, self._full_at(tokens, last))
        return allowed

    def _full_at(self, tokens: float, last: float) -> float:
        return last + (self._capacity - tokens) / self._rate

    def _fully_refilled_key(self, now: float) -> str | None:
        """Primera clave cuyo cubo ya está lleno (recargado hasta ``now``), si la hay.

        Un cubo lleno es indistinguible de una clave nueva: ceder su hueco no
        regala ninguna ficha. Los que aún pueden recargar no se tocan.
        """
        if now < self._none_full_before:
            return None
        for key, (tokens, last) in self._buckets.items():
            if self._full_at(tokens, last) <= now:
                return key
        self._none_full_before = min((self._full_at(*bucket) for bucket in self._buckets.values()), default=float("inf"))
        return None

    def _allow_shared(self, now: float) -> bool:
        """Presupuesto común (1 ficha) de las claves nuevas con la tabla llena.

        Conservador a propósito: arranca vacío en el primer uso y se recarga al
        ritmo normal, compartido por todas las claves que no caben. Así una
        inundación de claves nuevas no obtiene más de una ficha por unidad de
        recarga, ni una clave desalojada recupera su ráfaga.
        """
        capacity = 1.0
        tokens, last = self._shared if self._shared is not None else (0.0, now)
        if now > last:
            tokens = min(capacity, tokens + (now - last) * self._rate)
            last = now
        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self._shared = (tokens, last)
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
