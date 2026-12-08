"""Identidades: Steam64 -> UID (DayZ) y Steam64 -> GUID BattlEye (SPEC §4.3, §4.5).

- `steam64_to_uid`: UID del motor = `urlsafe_b64encode(sha256(str(steam64)))`
  con padding. **Verificado** con pares reales (tests/test_identity.py).
- `steam64_to_guid`: GUID de BattlEye = md5(b"BE" + int64 LE). **Hipótesis**;
  el panel se autoverifica cruzando los GUID de RCon con los calculados.
"""

from __future__ import annotations

import base64
import hashlib
import struct


class IdentityError(ValueError):
    pass


def normalize_steam64(steam64: str | int) -> int:
    if isinstance(steam64, bool):
        raise IdentityError("Steam64 inválido")
    if isinstance(steam64, int):
        value = steam64
    else:
        text = str(steam64).strip()
        if not text.isdigit():
            raise IdentityError(f"Steam64 no numérico: {steam64!r}")
        value = int(text)
    if value <= 0 or value >= 2**64:
        raise IdentityError(f"Steam64 fuera de rango: {value}")
    return value


def steam64_to_uid(steam64: str | int) -> str:
    """UID de DayZ: base64 urlsafe (con padding) de sha256 del Steam64 decimal."""
    value = normalize_steam64(steam64)
    digest = hashlib.sha256(str(value).encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")


def steam64_to_guid(steam64: str | int) -> str:
    """GUID BattlEye: md5(b"BE" + Steam64 como uint64 little-endian)."""
    value = normalize_steam64(steam64)
    return hashlib.md5(b"BE" + struct.pack("<Q", value)).hexdigest()


def is_uid(value: str) -> bool:
    """44 caracteres base64 urlsafe con padding que decodifican a 32 bytes."""
    if not isinstance(value, str) or len(value) != 44 or not value.endswith("="):
        return False
    try:
        raw = base64.urlsafe_b64decode(value.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
    return len(raw) == 32


def uid_to_steam64(uid: str, candidates: list[str | int]) -> str | None:
    """Inversa por fuerza bruta sobre candidatos conocidos (los Steam64 de groups.json)."""
    for candidate in candidates:
        if steam64_to_uid(candidate) == uid:
            return str(normalize_steam64(candidate))
    return None
