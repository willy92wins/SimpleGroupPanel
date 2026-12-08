"""identity.py: Steam64 -> UID verificado y GUID BattlEye (hipotesis)."""

from __future__ import annotations

import hashlib
import struct

import pytest

from sgpanel import identity

from .conftest import BE_GUID, PLAYER_UID, STEAM64


def test_verified_pair_from_caja():
    # Par real verificado (sin xfail): manda sobre la hipotesis original de SPEC.
    assert identity.steam64_to_uid("76561190000000002") == "aCmkbGGjbvoEOXGJd7ayb9tbbk1JaGudM2p8oG7rLwg="


def test_verified_pair_from_fixtures():
    # UID de players.db == id= del ADM == sha256(steam64 de groups.json).
    assert identity.steam64_to_uid(STEAM64) == PLAYER_UID
    assert identity.steam64_to_uid(int(STEAM64)) == PLAYER_UID


def test_uid_format():
    uid = identity.steam64_to_uid(STEAM64)
    assert len(uid) == 44 and uid.endswith("=")
    assert identity.is_uid(uid)
    assert not identity.is_uid("corto")
    assert not identity.is_uid("a" * 44)


def test_guid_battleye_formula():
    expected = hashlib.md5(b"BE" + struct.pack("<Q", int(STEAM64))).hexdigest()
    assert identity.steam64_to_guid(STEAM64) == expected == BE_GUID
    assert len(BE_GUID) == 32


@pytest.mark.parametrize("bad", ["", "abc", "0", "-1", str(2**64)])
def test_normalize_rejects(bad):
    with pytest.raises(identity.IdentityError):
        identity.normalize_steam64(bad)


def test_normalize_rejects_bool():
    with pytest.raises(identity.IdentityError):
        identity.normalize_steam64(True)


def test_uid_to_steam64_roundtrip():
    assert identity.uid_to_steam64(PLAYER_UID, [STEAM64]) == STEAM64
    assert identity.uid_to_steam64(PLAYER_UID, ["76561190000000002"]) is None
