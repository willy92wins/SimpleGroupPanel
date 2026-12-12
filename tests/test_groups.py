"""Gate 2: groups.json — digest, bytes, corrupción y fallback a .bak."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from sgpanel.sources import groups
from sgpanel.sources.groups import IntegrityError, adler32_digest, load_groups_file, parse_groups_bytes, read_groups

from .conftest import FIXTURES


def test_real_fixture_verifies_digest_and_bytes():
    raw = (FIXTURES / "groups.json").read_bytes()
    doc = json.loads(raw)
    payload = "".join(doc["m_PayloadParts"])
    assert len(payload.encode("utf-8")) == doc["m_PayloadBytes"] == 349
    assert adler32_digest(payload.encode("utf-8")) == doc["m_Digest"] == "adler32:35188:25921"
    assert doc["m_Digest"].split(":")[0] == "adler32"
    # orden b:a (Adler-32 real de zlib = b << 16 | a)
    import zlib

    assert zlib.adler32(payload.encode("utf-8")) == (35188 << 16) | 25921


def test_real_fixture_parses_group():
    parsed = load_groups_file(FIXTURES / "groups.json")
    assert len(parsed) == 1
    group = parsed[0]
    assert group.name == "Nexo"
    assert group.leader_uid == "76561190000000001"
    assert group.tier == 3
    assert group.deployed_count == 0
    assert group.garden_plot_count == 0
    assert group.flag_position == pytest.approx([12913.6787109375, 5.233400344848633, 9299.7041015625])
    assert [m.uid for m in group.members] == ["76561190000000001"]
    assert group.members[0].name == "Dev"
    # ms desde el arranque del servidor, NO epoch
    assert group.members[0].join_timestamp_ms == 167104
    assert group.role("76561190000000001") == "leader"


def test_one_byte_changed_is_rejected(tmp_path: Path):
    path = tmp_path / "groups.json"
    raw = (FIXTURES / "groups.json").read_bytes()
    tampered = raw.replace(b"Nexo", b"Nex0", 1)
    assert tampered != raw and len(tampered) == len(raw)
    path.write_bytes(tampered)
    with pytest.raises(IntegrityError):
        parse_groups_bytes(tampered)
    state = read_groups(tmp_path)
    assert state.status == "unreadable"
    assert "digest" in state.error


def test_payload_bytes_mismatch_is_rejected():
    doc = json.loads((FIXTURES / "groups.json").read_bytes())
    doc["m_PayloadBytes"] += 1
    with pytest.raises(IntegrityError, match="m_PayloadBytes"):
        parse_groups_bytes(json.dumps(doc).encode())


def test_expected_groups_mismatch_is_rejected():
    doc = json.loads((FIXTURES / "groups.json").read_bytes())
    doc["m_ExpectedGroups"] = 2
    with pytest.raises(IntegrityError, match="m_ExpectedGroups"):
        parse_groups_bytes(json.dumps(doc).encode())


def test_empty_part_is_rejected():
    doc = json.loads((FIXTURES / "groups.json").read_bytes())
    doc["m_PayloadParts"].append("")
    with pytest.raises(IntegrityError):
        parse_groups_bytes(json.dumps(doc).encode())


def test_corrupt_without_backup_is_unreadable(tmp_path: Path):
    (tmp_path / "groups.json").write_bytes(b'{"m_Version": 2, "m_ExpectedGroups": 1, "m_Payl')
    state = read_groups(tmp_path)
    assert state.status == "unreadable"
    assert state.groups == []
    assert state.error


def test_backup_used_when_main_is_corrupt(tmp_path: Path):
    shutil.copy2(FIXTURES / "groups.json", tmp_path / "groups.json")
    shutil.copy2(FIXTURES / "groups.json", tmp_path / "groups.json.bak")
    (tmp_path / "groups.json").write_bytes(b"\x00" * 32)
    state = read_groups(tmp_path)
    assert state.status == "backup"
    assert state.source.endswith("groups.json.bak")
    assert state.groups[0].name == "Nexo"


def test_corrupt_and_bak_also_corrupt_is_unreadable(tmp_path: Path):
    (tmp_path / "groups.json").write_bytes(b"\x00garbage")
    (tmp_path / "groups.json.bak").write_bytes(b"\x00garbage too")
    state = read_groups(tmp_path)
    assert state.status == "unreadable"
    assert "bak" in state.error


def test_corrupt_marker_is_reported(tmp_path: Path):
    shutil.copy2(FIXTURES / "groups.json", tmp_path / "groups.json")
    (tmp_path / "groups.json.corrupt").write_text("marcador del mod")
    state = read_groups(tmp_path)
    assert state.status == "ok"
    assert state.corrupt_marker is True


def test_profile_without_simplegroup_is_absent(tmp_path: Path):
    # Ni carpeta SimpleGroup/ ni groups.json: SimpleGroup no está instalado, así
    # que no es un fallo (BRIEF §B): ni rojo ni incidencia.
    state = read_groups(tmp_path)
    assert state.status == groups.STATUS_ABSENT == "absent"
    assert not state.readable
    assert state.red is False
    assert read_groups(None).status == "absent"


def test_simplegroup_folder_without_file_is_missing(tmp_path: Path):
    # El mod está instalado (existe SimpleGroup/) pero falta groups.json: eso sí
    # es un problema real y sigue en rojo.
    (tmp_path / "SimpleGroup").mkdir()
    state = read_groups(tmp_path)
    assert state.status == "missing"
    assert not state.readable
    assert state.red is True


def test_v1_logical_file_is_accepted(tmp_path: Path):
    doc = json.loads((FIXTURES / "groups.json").read_bytes())
    payload = json.loads("".join(doc["m_PayloadParts"]))
    path = tmp_path / "groups.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    parsed = load_groups_file(path)
    assert parsed[0].name == "Nexo"


def test_nested_simplegroup_layout(tmp_path: Path):
    nested = tmp_path / "SimpleGroup"
    nested.mkdir()
    shutil.copy2(FIXTURES / "groups.json", nested / "groups.json")
    state = read_groups(tmp_path)
    assert state.status == "ok"
    assert state.source.endswith(str(Path("SimpleGroup") / "groups.json"))


def test_adler_matches_zlib_for_utf8():
    payload = "{\"nombre\": \"Ñandú\"}".encode("utf-8")
    a, b = 1, 0
    for octet in payload:
        a = (a + octet) % 65521
        b = (b + a) % 65521
    assert adler32_digest(payload) == f"adler32:{b}:{a}"


def test_module_constants():
    assert groups.FILE_VERSION == 2
    assert groups.MAX_BYTES == 100_000_000


# -- V2c: m_FlagExpiresAt (SPEC-V2 §4, corrección 2026-12-10) ----------------


def _envelope_with(group_extra: dict) -> bytes:
    payload = json.dumps(
        {
            "m_Version": 1,
            "m_Groups": [
                {
                    "m_GroupID": "grp_1",
                    "m_GroupName": "Nexo",
                    "m_LeaderUID": "76561190000000001",
                    "m_Members": [],
                    **group_extra,
                }
            ],
        },
        separators=(",", ":"),
    )
    raw = payload.encode("utf-8")
    envelope = {
        "m_Version": 2,
        "m_ExpectedGroups": 1,
        "m_Digest": adler32_digest(raw),
        "m_PayloadBytes": len(raw),
        "m_PayloadParts": [payload],
    }
    return json.dumps(envelope).encode("utf-8")


def test_flag_expires_at_is_parsed():
    parsed = parse_groups_bytes(_envelope_with({"m_FlagExpiresAt": 1796904000}))
    assert parsed[0].flag_expires_at == 1796904000
    assert parsed[0].flag_expires_at_set is True


def test_flag_expires_at_defaults_to_zero_when_absent():
    parsed = parse_groups_bytes(_envelope_with({}))
    assert parsed[0].flag_expires_at == 0
    assert parsed[0].flag_expires_at_set is False


def test_flag_expires_at_accepts_zero_and_ignores_garbage():
    zero = parse_groups_bytes(_envelope_with({"m_FlagExpiresAt": 0}))
    assert zero[0].flag_expires_at == 0
    assert zero[0].flag_expires_at_set is True  # el mod informa: no hay bandera
    garbage = parse_groups_bytes(_envelope_with({"m_FlagExpiresAt": "mañana"}))
    assert garbage[0].flag_expires_at == 0
    assert garbage[0].flag_expires_at_set is True
