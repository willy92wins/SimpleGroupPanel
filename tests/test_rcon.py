"""rcon.py contra un servidor UDP falso (SPEC 4.5)."""

from __future__ import annotations

import socket
import threading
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


# -- respuestas troceadas y silencio (BRIEF §1) -----------------------------


class ScriptedRconServer:
    """UDP mínimo: acepta el login y contesta a la orden con los cuerpos dados.

    `bodies` son los cuerpos de las respuestas (sin secuencia ni CRC), tal cual
    los manda BattlEye; `bodies=None` simula un servidor que no contesta nada.
    """

    PASSWORD = "test-rcon-not-real"

    def __init__(self, bodies: list[bytes] | None = None, gap: float = 0.02) -> None:
        self.bodies = bodies
        self.gap = gap
        self.commands: list[str] = []
        self.seqs: list[int] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.05)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def __enter__(self) -> "ScriptedRconServer":
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._sock.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            packet = rcon.parse_packet(data)
            if packet is None:
                continue
            packet_type, payload = packet
            if packet_type == rcon.type_login:
                ok = payload == self.PASSWORD.encode()
                self._sock.sendto(rcon.build_packet(rcon.type_login, b"\x01" if ok else b"\x00"), addr)
            elif packet_type == rcon.type_command and payload:
                self.seqs.append(payload[0])
                self.commands.append(payload[1:].decode("utf-8", errors="replace"))
                if self.bodies is None:
                    continue  # silencio: ni una respuesta
                seq = payload[:1]
                for body in self.bodies:
                    self._sock.sendto(rcon.build_packet(rcon.type_command, seq + body), addr)
                    time.sleep(self.gap)


def _client(server: ScriptedRconServer, timeout: float = 1.0) -> RconClient:
    return RconClient("127.0.0.1", server.port, ScriptedRconServer.PASSWORD, timeout=timeout)


def test_no_response_at_all_is_an_rcon_error():
    """Antes devolvía `""` y el agente publicaba «RCon correcto, 0 jugadores»."""
    with ScriptedRconServer(bodies=None) as server:
        with _client(server, timeout=0.3) as client:
            with pytest.raises(RconError, match="no respondió"):
                client.players()
    assert server.commands == ["players"]


def test_empty_response_that_arrives_is_still_valid():
    with ScriptedRconServer(bodies=[b""]) as server:
        with _client(server) as client:
            assert client.command("players") == ""
            assert client.players() == []


def test_an_empty_response_does_not_wait_for_the_whole_timeout():
    """BattlEye contesta así a `kick` y `ban`: cada uno tardaba los 2,5 s del tiempo máximo."""
    with ScriptedRconServer(bodies=[b""]) as server:
        with _client(server, timeout=30.0) as client:
            started = time.monotonic()
            assert client.kick(3, "motivo") == ""
            assert time.monotonic() - started < 15
    assert server.commands == ["kick 3 motivo"]


def test_single_packet_without_header_is_unchanged():
    text = players_text((BE_GUID, "Dev")).encode()
    with ScriptedRconServer(bodies=[text]) as server:
        with _client(server) as client:
            players = client.players()
    assert [(p.num, p.guid, p.name) for p in players] == [(1, BE_GUID, "Dev")]


def test_chunked_response_is_reassembled_in_order():
    bodies = [
        b"\x00\x03\x00Players on server:\n",
        b"\x00\x03\x01" + f"1 10.0.0.1:2304 42 {BE_GUID} Dev\n".encode(),
        b"\x00\x03\x02" + f"2 10.0.0.2:2304 {('ab' * 16)} Otro\n".encode(),
    ]
    with ScriptedRconServer(bodies=bodies) as server:
        with _client(server) as client:
            players = client.players()
    assert [p.name for p in players] == ["Dev", "Otro"]
    assert players[0].guid == BE_GUID


def test_chunked_response_arriving_out_of_order_is_sorted_by_index():
    bodies = [
        b"\x00\x03\x02TERCERO",
        b"\x00\x03\x00PRIMERO-",
        b"\x00\x03\x01SEGUNDO-",
    ]
    with ScriptedRconServer(bodies=bodies) as server:
        with _client(server) as client:
            assert client.command("bans") == "PRIMERO-SEGUNDO-TERCERO"


def test_chunk_without_its_header_leaks_into_the_text():
    """La cabecera (`00`, total, índice) no puede acabar dentro del texto."""
    bodies = [b"\x00\x02\x00primera ", b"\x00\x02\x01segunda"]
    with ScriptedRconServer(bodies=bodies) as server:
        with _client(server) as client:
            text = client.command("players")
    assert text == "primera segunda"
    assert "\x00" not in text


def test_missing_chunk_at_the_deadline_is_an_rcon_error():
    bodies = [b"\x00\x03\x00uno", b"\x00\x03\x02tres"]  # falta el índice 1
    with ScriptedRconServer(bodies=bodies) as server:
        with _client(server, timeout=0.6) as client:
            with pytest.raises(RconError, match="incompleta"):
                client.command("players")


def test_chunk_header_detection():
    assert rcon.split_chunk_header(b"\x00\x02\x01datos") == (2, 1, b"datos")
    assert rcon.split_chunk_header(b"Players on server:") is None
    assert rcon.split_chunk_header(b"\x00\x00") is None  # demasiado corta
    assert rcon.split_chunk_header(b"\x00\x02\x02") is None  # índice fuera de total
    assert rcon.split_chunk_header(b"\x00\x00\x00") is None  # total 0 no existe



def test_each_session_numbers_its_commands_from_zero():
    """BattlEye ignora una sesión cuyo primer comando no lleva el 0: el panel no
    recibía nunca la respuesta a `players` (informe del 2026-12-12, §2.1)."""
    with ScriptedRconServer(bodies=[b""]) as server:
        with _client(server) as client:
            client.command("players")
            client.command("players")
        with _client(server) as client:
            client.command("players")
    assert server.seqs == [0, 1, 0]


def test_sequence_wraps_from_255_to_0():
    client = RconClient("127.0.0.1", 1, "x")
    assert [client._next_seq() for _ in range(257)][-2:] == [255, 0]
