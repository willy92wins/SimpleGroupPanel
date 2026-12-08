"""rcon.py contra un servidor UDP falso (SPEC 4.5)."""

from __future__ import annotations

import time
import zlib

import pytest

from sgpanel import rcon
from sgpanel.rcon import RconAuthError, RconClient, RconError

from .conftest import BE_GUID, FakeRconServer, players_text


def test_packet_roundtrip_and_crc():
    packet = rcon.build_packet(rcon.type_command, b"\x01players")
    assert packet[:2] == b"BE" and packet[6] == 0xFF
    assert rcon.parse_packet(packet) == (rcon.type_command, b"\x01players")
    tampered = bytearray(packet)
    tampered[-1] ^= 0xFF
    assert rcon.parse_packet(bytes(tampered)) is None
    assert rcon.parse_packet(b"XX" + packet[2:]) is None
    assert rcon.parse_packet(b"BE") is None


def test_parse_players_with_and_without_ping():
    text = (
        "Players on server:\n"
        f"1 10.0.0.1:2304 42 {BE_GUID} Dev\n"
        "2 10.0.0.2:2304 abcdef0123456789abcdef0123456789 Otro Nombre\n"
    )
    players = rcon.parse_players(text)
    assert [(p.num, p.ping, p.name) for p in players] == [(1, 42, "Dev"), (2, None, "Otro Nombre")]
    assert rcon.find_player(players, BE_GUID.upper()).num == 1
    assert rcon.find_player(players, "0" * 32) is None


def test_login_players_and_kick_against_fake_server():
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as server:
        with RconClient("127.0.0.1", server.port, "test-rcon-not-real", timeout=1.0) as client:
            players = client.players()
            assert [(p.num, p.guid, p.name) for p in players] == [(1, BE_GUID, "Dev")]
            client.kick(1, "motivo de prueba")
    assert server.commands[0] == "players"
    assert any(cmd.startswith("kick 1 ") for cmd in server.commands)


def test_wrong_password_is_auth_error():
    with FakeRconServer() as server:
        with pytest.raises(RconAuthError):
            with RconClient("127.0.0.1", server.port, "incorrecta", timeout=1.0):
                pass


def test_unreachable_server_is_rcon_error():
    with pytest.raises(RconError):
        with RconClient("127.0.0.1", 1, "test-rcon-not-real", timeout=0.4):
            pass


def test_empty_password_rejected_before_network():
    with pytest.raises(RconAuthError):
        RconClient("127.0.0.1", 1, "", timeout=0.4).connect()


def test_server_message_is_acked():
    with FakeRconServer(players_text="") as server:
        with RconClient("127.0.0.1", server.port, "test-rcon-not-real", timeout=1.0) as client:
            server.send_message("mensaje del servidor", seq=7)
            client.players()
            deadline = time.time() + 2.0
            while time.time() < deadline and not server.acks:
                time.sleep(0.02)
    assert server.acks and server.acks[0][:1] == b"\x07"
    assert zlib.crc32(b"") == 0  # el CRC del protocolo es zlib.crc32 (ver build_packet)
