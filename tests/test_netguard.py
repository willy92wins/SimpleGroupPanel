"""netguard.py: IP real tras el proxy y token bucket (SPEC-V3 §11 y §13).

Sin red y sin `time.sleep`: peer, cabecera y `now` son parámetros. Las IPs salen de los rangos de documentación
(RFC 5737 / RFC 3849), nada real.
"""

from __future__ import annotations

from collections import OrderedDict

import pytest

from sgpanel import netguard
from sgpanel.netguard import RateLimiter, client_ip

LOOPBACK = ["127.0.0.1/32", "::1/128"]
CADDY_LAN = ["127.0.0.1/32", "10.0.0.0/8"]


# -- client_ip: el peer no es de confianza ---------------------------------
def test_untrusted_peer_never_believes_the_header():
    # Spoofing: el cliente escribe su propia cabecera, pero el peer no es un proxy de confianza.
    assert client_ip("203.0.113.9", "1.2.3.4", LOOPBACK) == "203.0.113.9"
    assert client_ip("203.0.113.9", None, LOOPBACK) == "203.0.113.9"
    assert client_ip("127.0.0.1", "198.51.100.7", []) == "127.0.0.1"


def test_peer_that_is_not_an_ip_is_returned_verbatim():
    assert client_ip("desconocida", "198.51.100.7", LOOPBACK) == "desconocida"
    assert client_ip("", None, LOOPBACK) == ""


# -- client_ip: el peer sí es de confianza ---------------------------------
def test_trusted_peer_takes_client_from_header():
    assert client_ip("127.0.0.1", "198.51.100.7", LOOPBACK) == "198.51.100.7"


def test_trusted_peer_via_bare_ip_entry_in_trusted():
    # Una entrada sin máscara vale como /32.
    assert client_ip("10.20.30.40", "198.51.100.7", ["10.20.30.40"]) == "198.51.100.7"


def test_chain_of_proxies_takes_rightmost_untrusted_hop():
    # XFF = cliente, proxy... , el más cercano a nosotros al final.
    header = "203.0.113.5, 198.51.100.7, 10.1.2.3"
    assert client_ip("127.0.0.1", header, CADDY_LAN) == "198.51.100.7"


def test_spoofed_left_prefix_does_not_change_the_answer():
    # Lo que el cliente meta a la izquierda es suyo: manda el salto no confiable más a la derecha.
    header = "6.6.6.6, 203.0.113.5, 10.1.2.3"
    assert client_ip("127.0.0.1", header, CADDY_LAN) == "203.0.113.5"


def test_header_whitespace_around_hops_is_tolerated():
    assert client_ip("127.0.0.1", "  198.51.100.7 ,  10.1.2.3 ", CADDY_LAN) == "198.51.100.7"


def test_all_hops_trusted_falls_back_to_peer():
    # Sin ningún salto no confiable no hay cliente que deducir: no se inventa una IP.
    assert client_ip("127.0.0.1", "10.1.2.3, 10.9.9.9", CADDY_LAN) == "127.0.0.1"


# -- client_ip: IPv6 ------------------------------------------------------
def test_ipv6_peer_and_ipv6_client():
    assert client_ip("::1", "2001:db8::1, fd00::2", ["::1/128", "fd00::/8"]) == "2001:db8::1"


def test_ipv6_trusted_peer_inside_network():
    assert client_ip("fd00::5", "2001:db8::abcd", ["fd00::/8"]) == "2001:db8::abcd"


def test_mixed_families_are_matched_by_version():
    # Peer IPv6 de confianza; el salto IPv4 no está en ninguna red IPv6 -> es el cliente.
    assert client_ip("::1", "198.51.100.7", ["::1/128"]) == "198.51.100.7"
    # Y al contrario: una lista solo IPv6 no hace de confianza a un peer IPv4.
    assert client_ip("127.0.0.1", "2001:db8::1", ["::1/128"]) == "127.0.0.1"


# -- client_ip: cabecera basura -------------------------------------------
@pytest.mark.parametrize(
    "header",
    [
        "",
        "   ",
        "basura",
        "198.51.100.7, basura",
        "198.51.100.7,,203.0.113.5",
        "198.51.100.7,",
        ",198.51.100.7",
        "198.51.100.7:5678",
        "unknown",
        "198.51.100.7, ::ffff:zz",
    ],
)
def test_malformed_header_falls_back_to_peer(header):
    assert client_ip("127.0.0.1", header, LOOPBACK) == "127.0.0.1"


def test_too_many_hops_falls_back_to_peer():
    # 33 saltos con un cliente no confiable al final: sin tope se devolvería esa IP.
    header = ",".join(["10.0.0.1"] * netguard.MAX_FORWARDED_HOPS + ["198.51.100.7"])
    assert client_ip("127.0.0.1", header, CADDY_LAN) == "127.0.0.1"


def test_hop_count_at_the_limit_is_accepted():
    header = ",".join(["10.0.0.1"] * (netguard.MAX_FORWARDED_HOPS - 1) + ["198.51.100.7"])
    assert client_ip("127.0.0.1", header, CADDY_LAN) == "198.51.100.7"


def test_invalid_entry_in_trusted_is_ignored_not_fatal():
    assert client_ip("127.0.0.1", "198.51.100.7", ["no-es-una-red", "127.0.0.1/32"]) == "198.51.100.7"


def test_body_limit_constant_is_64_kib():
    assert netguard.MAX_BODY_BYTES == 65536


# -- RateLimiter: ráfaga y recarga ----------------------------------------
def test_burst_then_deny():
    limiter = RateLimiter(per_minute=60, burst=5)
    assert [limiter.allow("198.51.100.7", 1000.0) for _ in range(5)] == [True] * 5
    assert limiter.allow("198.51.100.7", 1000.0) is False


def test_refill_is_sustained_per_minute():
    limiter = RateLimiter(per_minute=60, burst=1)  # 1 ficha/s
    assert limiter.allow("k", 0.0) is True
    assert limiter.allow("k", 0.0) is False
    assert limiter.allow("k", 0.999) is False  # todavía no hay una ficha entera
    assert limiter.allow("k", 1.0) is True
    assert limiter.allow("k", 1.5) is False


def test_bucket_never_exceeds_capacity():
    limiter = RateLimiter(per_minute=60, burst=3)
    for _ in range(3):
        assert limiter.allow("k", 0.0)
    # Mucho tiempo parado: se rellena hasta la capacidad, no más.
    assert sum(limiter.allow("k", 3600.0) for _ in range(10)) == 3


def test_bucket_does_not_accumulate_credit_across_short_calls():
    limiter = RateLimiter(per_minute=120, burst=1)  # 2 fichas/s, capacidad 1
    assert limiter.allow("k", 0.0) is True
    assert limiter.allow("k", 0.4) is False  # 0.8 fichas
    assert limiter.allow("k", 0.8) is True  # 1.6 -> se recorta a 1
    # Si el cubo se hubiera quedado con 0.6 de sobra, aquí habría ficha; no la hay.
    assert limiter.allow("k", 1.2) is False


def test_default_burst_is_one_minute_of_rate():
    limiter = RateLimiter(per_minute=120)  # 2/s, ráfaga por defecto = 120
    assert sum(limiter.allow("k", 0.0) for _ in range(121)) == 120


def test_fractional_rate_accumulates():
    limiter = RateLimiter(per_minute=120, burst=1)  # 2/s
    assert limiter.allow("k", 0.0) is True
    assert limiter.allow("k", 0.25) is False  # 0.5 fichas
    assert limiter.allow("k", 0.5) is True  # 1.0 ficha


def test_keys_are_independent():
    limiter = RateLimiter(per_minute=60, burst=1)
    assert limiter.allow("a", 0.0) is True
    assert limiter.allow("a", 0.0) is False
    assert limiter.allow("b", 0.0) is True


def test_clock_going_backwards_does_not_grant_tokens():
    limiter = RateLimiter(per_minute=60, burst=1)
    assert limiter.allow("k", 100.0) is True
    assert limiter.allow("k", 50.0) is False  # reloj hacia atrás: no regala fichas
    assert limiter.allow("k", 100.0) is False  # el cubo sigue vacío: no hay crédito por ir y volver
    # La base de recarga no retrocede: a 101 s solo hay 1 ficha desde el último uso real.
    assert limiter.allow("k", 101.0) is True


def test_zero_rate_disables_the_limit():
    limiter = RateLimiter(per_minute=0)
    assert all(limiter.allow("k", 0.0) for _ in range(100))
    assert len(limiter) == 0


# -- RateLimiter: memoria acotada -----------------------------------------
def test_stale_keys_are_purged_after_full_refill():
    limiter = RateLimiter(per_minute=60, burst=2)  # recarga completa = 2 s
    for index in range(50):
        assert limiter.allow(f"198.51.100.{index}", 0.0)
    assert len(limiter) == 50
    # Pasado el tiempo de recarga completa, esas claves no aportan nada y se tiran.
    assert limiter.allow("nueva", 120.0) is True
    assert len(limiter) == 1


def test_active_keys_survive_the_sweep():
    limiter = RateLimiter(per_minute=60, burst=2)
    assert limiter.allow("activa", 0.0)
    assert limiter.allow("otra", 0.0)
    # La activa se usa justo antes del barrido: su cubo no está lleno, no se purga.
    assert limiter.allow("activa", 1.9) is True
    assert limiter.allow("tercera", 2.0) is True
    assert len(limiter) == 2  # "activa" sigue viva; "otra" sí se fue


def test_key_count_is_capped_without_handing_out_new_bursts():
    limiter = RateLimiter(per_minute=60, burst=1)
    limiter.max_keys = 10
    # Misma marca de tiempo: no hay purga por inactividad, solo el tope duro de claves.
    for index in range(100):
        limiter.allow(f"key-{index}", 0.0)
    assert len(limiter) == 10
    assert limiter.allow("key-99", 0.0) is False  # nunca entró: presupuesto común vacío
    # Sol #13: la clave desalojada no se reabre con el cubo lleno; sigue en la tabla
    # con su ficha gastada (ya no se desaloja un cubo con recarga pendiente).
    assert limiter.allow("key-0", 0.0) is False
    assert len(limiter) == 10


# -- RateLimiter: el desalojo no regala ráfagas (revisión de Sol, R1 #13 y R2 P2) ----


def test_eviction_does_not_hand_a_full_bucket_to_a_new_key():
    """Con la tabla saturada, una clave nueva no estrena ráfaga."""
    limiter = RateLimiter(per_minute=60, burst=5)  # 1 ficha/s, capacidad 5
    limiter.max_keys = 3
    for ip in ("198.51.100.1", "198.51.100.2", "198.51.100.3"):
        for _ in range(5):
            assert limiter.allow(ip, 0.0) is True
        assert limiter.allow(ip, 0.0) is False  # cubo agotado

    # La cuarta IP no hereda fichas: con todos los cubos pendientes de recarga,
    # las claves nuevas comparten un presupuesto conservador que arranca vacío.
    assert sum(limiter.allow("198.51.100.99", 0.0) for _ in range(5)) == 0
    # Y la agotada, que sigue en la tabla, tampoco recupera nada antes de su recarga.
    assert sum(limiter.allow("198.51.100.1", 0.0) for _ in range(5)) == 0
    # La recarga sigue valiendo: 5 s después hay 5 fichas, ni una más.
    assert sum(limiter.allow("198.51.100.1", 5.0) for _ in range(6)) == 5


def test_a_full_table_keeps_buckets_with_pending_refill():
    """P2 de Sol R2: no se desaloja un cubo que aún puede recargarse."""
    limiter = RateLimiter(per_minute=60, burst=3)  # 1 ficha/s
    limiter.max_keys = 2
    assert limiter.allow("a", 0.0) is True  # a: 2 fichas
    assert limiter.allow("b", 0.0) is True  # b: 2 fichas
    assert limiter.allow("a", 0.0) is True  # a: 1 ficha
    # "c" no cabe y no hay ningún cubo lleno que ceder: no se desaloja a nadie.
    assert limiter.allow("c", 0.0) is False
    assert len(limiter) == 2
    # El saldo de "a" sigue siendo suyo, no de la clave que no entró.
    assert limiter.allow("a", 0.0) is True
    assert limiter.allow("a", 0.0) is False


def test_a_flood_of_new_keys_does_not_walk_the_table_for_each_one():
    """Cien mil direcciones en un minuto paraban el panel 83 segundos: cada una recorría las 10.000 guardadas."""

    class Table(OrderedDict):
        walks = 0

        def items(self):
            self.walks += 1
            return super().items()

    limiter = RateLimiter(per_minute=60, burst=5)  # 1 ficha/s
    limiter.max_keys = 50
    limiter._buckets = table = Table()
    limiter._sweep_if_due(0.0)
    table.walks = 0
    for index in range(1000):
        limiter.allow(f"key-{index}", 0.5)
    assert len(limiter) == 50 and table.walks <= 1
    # Un segundo después los 50 están llenos y ceden su sitio, uno por clave nueva.
    assert [limiter.allow(f"later-{index}", 1.5) for index in range(50)] == [True] * 50


def test_a_fully_refilled_bucket_can_still_be_evicted():
    """Un cubo ya recargado no guarda información: su hueco sí se puede ceder."""
    limiter = RateLimiter(per_minute=60, burst=2)  # 1 ficha/s; recarga completa = 2 s
    limiter.max_keys = 1
    assert limiter.allow("a", 0.0) is True  # a: 1 ficha
    # A los 1 s "a" ya está lleno (2 fichas): cederlo no regala nada.
    assert limiter.allow("b", 1.0) is True
    assert limiter.allow("b", 1.0) is True
    assert limiter.allow("b", 1.0) is False
    assert len(limiter) == 1


def test_exhausted_ip_cannot_recover_by_rotating_other_keys():
    """P2 de Sol R2: la IP agotada no recupera fichas por el desalojo de otra clave.

    Reloj fijo y tabla de dos claves, el escenario de Sol: A se agota, B entra con
    una ficha y una tercera clave rota la tabla. Con el desalojo de la ronda 1,
    A era la clave expulsada y al volver heredaba la ficha que le quedaba a B.
    """
    limiter = RateLimiter(per_minute=60, burst=2)  # 1 ficha/s
    limiter.max_keys = 2
    assert limiter.allow("A", 0.0) is True
    assert limiter.allow("A", 0.0) is True
    assert limiter.allow("A", 0.0) is False  # A agotada
    assert limiter.allow("B", 0.0) is True  # B conserva 1 ficha
    assert limiter.allow("C", 0.0) is False  # la tabla está llena de cubos con saldo
    assert limiter.allow("A", 0.0) is False, "A no ha recargado: no debe volver a pasar"
    assert len(limiter) == 2


def test_new_keys_share_a_conservative_budget_when_the_table_is_full():
    """Las claves nuevas comparten un único cubo conservador (1 ficha)."""
    limiter = RateLimiter(per_minute=60, burst=5)  # 1 ficha/s
    limiter.max_keys = 1
    for _ in range(3):
        assert limiter.allow("A", 0.0) is True  # A conserva 2 fichas (no está lleno)
    assert limiter.allow("n1", 0.0) is False  # el presupuesto común arranca vacío
    assert limiter.allow("n2", 0.0) is False
    # La recarga es compartida: en un segundo hay una ficha para una sola de las dos.
    assert limiter.allow("n1", 1.0) is True
    assert limiter.allow("n2", 1.0) is False
    # Y la clave que ya estaba conserva intacto su propio saldo.
    assert sum(limiter.allow("A", 0.0) for _ in range(5)) == 2
