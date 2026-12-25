"""Cliente RCon de BattlEye v2 sobre UDP, sin dependencias (SPEC §4.5).

Paquete: `b"BE" + CRC32(body) LE + body`, `body = b"\\xff" + tipo + payload`.
Tipos: 0x00 login (cliente) / respuesta de login (servidor), 0x01 comando y su
respuesta, 0x02 mensaje del servidor (el cliente lo ackea con el mismo seq).
"""

from __future__ import annotations

import re
import socket
import struct
import time
import zlib
from dataclasses import dataclass, field

type_login = 0x00
type_command = 0x01
type_message = 0x02

MAX_PACKET = 4096


class RconError(Exception):
    """Fallo de red, protocolo o timeout."""


class RconAuthError(RconError):
    """Contraseña RCon rechazada."""


def build_packet(packet_type: int, payload: bytes = b"") -> bytes:
    body = b"\xff" + bytes([packet_type & 0xFF]) + payload
    crc = zlib.crc32(body) & 0xFFFFFFFF
    return b"BE" + struct.pack("<I", crc) + body


def parse_packet(data: bytes) -> tuple[int, bytes] | None:
    if len(data) < 8 or data[:2] != b"BE":
        return None
    (crc,) = struct.unpack("<I", data[2:6])
    body = data[6:]
    if not body or body[0] != 0xFF:
        return None
    if zlib.crc32(body) & 0xFFFFFFFF != crc:
        return None
    return body[1], body[2:]


@dataclass(frozen=True)
class RconPlayer:
    num: int
    ip: str
    port: int
    ping: int | None
    guid: str
    name: str


_PLAYER_RE = re.compile(r"^\s*(\d+)\s+(\S+?):(\d+)\s+(?:(\d+)\s+)?([0-9a-fA-F]{32})\s*(.*?)\s*$")
_GUID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_BAN_SECTION_RE = re.compile(r"^\s*(GUID|IP)\s+bans?\s*:\s*$", re.IGNORECASE)
_BAN_ROW_RE = re.compile(r"^\s*(\d+)\s+(\S+)\s+(\S+)(?:\s+(.*?))?\s*$")


def parse_players(text: str) -> list[RconPlayer]:
    players: list[RconPlayer] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _PLAYER_RE.match(line)
        if not match:
            continue
        players.append(
            RconPlayer(
                num=int(match.group(1)),
                ip=match.group(2),
                port=int(match.group(3)),
                ping=int(match.group(4)) if match.group(4) is not None else None,
                guid=match.group(5).lower(),
                name=match.group(6),
            )
        )
    return players


def split_chunk_header(payload: bytes) -> tuple[int, int, bytes] | None:
    """Cabecera de troceo de BattlEye: `(total, índice, datos)` o `None`.

    Hipótesis del protocolo (no hay documentación de BattlEye en el repo): una
    respuesta larga viaja en varios paquetes y el cuerpo de cada uno, tras el
    byte de secuencia, empieza por `0x00`, el número total de trozos y el índice
    de este trozo (base 0). Una respuesta de un solo paquete no lleva cabecera;
    un texto nunca empieza por un NUL, así que la detección no confunde las dos.
    """
    if len(payload) < 3 or payload[0] != 0x00:
        return None
    total = payload[1]
    index = payload[2]
    if total == 0 or index >= total:
        return None
    return total, index, payload[3:]


def find_player(players: list[RconPlayer], guid: str) -> RconPlayer | None:
    wanted = guid.strip().lower()
    for player in players:
        if player.guid.lower() == wanted:
            return player
    return None


@dataclass(frozen=True)
class RconBan:
    index: int
    value: str  # GUID de 32 hex o dirección IP
    minutes_left: int | None  # None = permanente (perm o -)
    reason: str = ""


@dataclass
class RconBans:
    guid_bans: list[RconBan] = field(default_factory=list)
    ip_bans: list[RconBan] = field(default_factory=list)

    def find_guid(self, guid: str) -> RconBan | None:
        wanted = guid.strip().lower()
        for ban in self.guid_bans:
            if ban.value.lower() == wanted:
                return ban
        return None


def normalize_guid(value: str) -> str:
    """GUID BattlEye = 32 hex. Lanza ValueError si no lo es."""
    text = str(value or "").strip()
    if not _GUID_RE.match(text):
        raise ValueError(f"GUID inválido (se esperan 32 hex): {value!r}")
    return text.lower()


def _ban_minutes(token: str) -> int | None:
    lowered = token.strip().lower()
    if lowered in ("perm", "permanent", "permanente", "-"):
        return None
    if lowered.isdigit():
        return int(lowered)
    raise ValueError(token)


def parse_bans(text: str) -> RconBans:
    """Parser tolerante de la salida de `bans`.

    Acepta los bloques `GUID Bans:` / `IP Bans:`, ignora cabeceras
    (`[#] ...`), líneas de guiones y basura, y admite `perm`, `-` o minutos.
    Si no hay cabecera de bloque deduce el tipo por la forma del valor.
    """
    result = RconBans()
    section: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        header = _BAN_SECTION_RE.match(line)
        if header:
            section = header.group(1).upper()
            continue
        stripped = line.strip()
        if stripped.startswith("[") or set(stripped) <= {"-"}:
            continue
        match = _BAN_ROW_RE.match(line)
        if not match:
            continue
        try:
            minutes = _ban_minutes(match.group(3))
        except ValueError:
            continue
        value = match.group(2).strip()
        if not value:
            continue
        ban = RconBan(
            index=int(match.group(1)),
            value=value,
            minutes_left=minutes,
            reason=(match.group(4) or "").strip(),
        )
        is_guid = bool(_GUID_RE.match(value))
        if section == "IP":
            result.ip_bans.append(ban)
        elif section == "GUID":
            if is_guid:
                result.guid_bans.append(ban)
        elif is_guid:
            result.guid_bans.append(ban)
        else:
            result.ip_bans.append(ban)
    return result


class RconClient:
    def __init__(self, host: str, port: int, password: str, timeout: float = 2.5):
        self.host = host
        self.port = int(port)
        self.password = password or ""
        self.timeout = max(0.1, float(timeout))
        self._sock: socket.socket | None = None
        # BattlEye numera los comandos de cada sesión desde 0 e ignora una sesión
        # cuyo primer comando no lleva el 0: -1 hace que el primero sea 0.
        self._seq = -1
        self.messages: list[str] = []

    # -- ciclo de vida ----------------------------------------------------
    def __enter__(self) -> "RconClient":
        self.connect()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def connect(self) -> None:
        if not self.password:
            raise RconAuthError("contraseña RCon vacía: configura [rcon] password o SGPANEL_RCON_PASSWORD")
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except OSError as exc:  # pragma: no cover - entorno sin red
            raise RconError(f"no se puede crear el socket UDP: {exc}") from exc
        sock.settimeout(min(0.5, self.timeout))
        self._sock = sock
        self._seq = -1  # sesión nueva: el primer comando vuelve a llevar el 0
        deadline = time.monotonic() + self.timeout
        last_error = "sin respuesta"
        while time.monotonic() < deadline:
            try:
                sock.sendto(build_packet(type_login, self.password.encode("utf-8")), (self.host, self.port))
            except OSError as exc:
                raise RconError(f"RCon no responde en {self.host}:{self.port}: {exc}") from exc
            try:
                data, _addr = sock.recvfrom(MAX_PACKET)
            except socket.timeout:
                continue
            except OSError as exc:
                raise RconError(f"RCon no responde en {self.host}:{self.port}: {exc}") from exc
            packet = parse_packet(data)
            if packet is None:
                continue
            packet_type, payload = packet
            if packet_type != type_login:
                continue
            if payload[:1] == b"\x01":
                return
            raise RconAuthError("RCon rechazó la contraseña")
        raise RconError(f"RCon no responde en {self.host}:{self.port} ({last_error})")

    # -- comandos ---------------------------------------------------------
    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) % 256
        return self._seq

    def _send(self, packet_type: int, payload: bytes) -> None:
        if self._sock is None:
            raise RconError("cliente RCon no conectado")
        try:
            self._sock.sendto(build_packet(packet_type, payload), (self.host, self.port))
        except OSError as exc:
            raise RconError(f"envío RCon fallido: {exc}") from exc

    def command(self, command: str, idle_timeout: float = 0.3) -> str:
        """Envía un comando y devuelve la respuesta (reensamblada si viene troceada).

        BattlEye trocea las respuestas largas: cada paquete lleva, tras el byte de
        secuencia, `0x00` + total de trozos + índice (base 0). Los trozos se
        guardan por índice y se unen en orden; si al vencer el tiempo falta
        alguno, `RconError`. Un único paquete sin cabecera se devuelve tal cual.

        Si **no llega ninguna respuesta** antes de `self.timeout`, `RconError`
        (antes se devolvía `""` y el panel lo publicaba como «RCon correcto, 0
        jugadores»). Una respuesta vacía recibida sí es válida.
        """
        if not command.strip():
            raise ValueError("comando RCon vacío")
        if self._sock is None:
            raise RconError("cliente RCon no conectado")
        seq = self._next_seq()
        self._send(type_command, bytes([seq]) + command.encode("utf-8"))

        self._sock.settimeout(self.timeout)
        plain: list[bytes] = []
        pieces: dict[int, bytes] = {}
        total: int | None = None
        seen_empty = False
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._sock.settimeout(remaining)
            try:
                data, _addr = self._sock.recvfrom(MAX_PACKET)
            except socket.timeout:
                break
            except OSError as exc:
                raise RconError(f"RCon no responde: {exc}") from exc
            packet = parse_packet(data)
            if packet is None:
                continue
            packet_type, payload = packet
            if packet_type == type_message and payload:
                self.messages.append(payload[1:].decode("utf-8", errors="replace"))
                self._ack(payload[:1])
                continue
            if packet_type != type_command or not payload:
                continue
            if payload[0] != seq:
                continue
            body = payload[1:]
            if not body:
                # Confirma que hubo respuesta: a `kick` y `ban` se contesta así. Si no sigue nada, no hay más que esperar.
                seen_empty = True
                if plain or pieces:
                    break
                deadline = min(deadline, time.monotonic() + max(idle_timeout, 0.05))
                continue
            header = split_chunk_header(body)
            if header is not None:
                count, index, chunk = header
                if total is None:
                    total = count
                pieces[index] = chunk
                if len(pieces) >= total:
                    break
            elif not pieces:
                plain.append(body)
            # El servidor puede trocear: esperar más paquetes con timeout corto.
            deadline = time.monotonic() + max(idle_timeout, 0.05)

        if pieces:
            expected = total or 0
            missing = [index for index in range(expected) if index not in pieces]
            if missing:
                raise RconError(
                    f"RCon: respuesta incompleta ({len(pieces)} de {expected} trozos)"
                )
            return b"".join(pieces[index] for index in range(expected)).decode(
                "utf-8", errors="replace"
            )
        if plain:
            return b"".join(plain).decode("utf-8", errors="replace")
        if seen_empty:
            return ""
        raise RconError(f"RCon no respondió en {self.timeout:g} s")

    def _ack(self, seq_bytes: bytes) -> None:
        try:
            self._send(type_message, seq_bytes[:1])
        except RconError:
            pass

    def players(self) -> list[RconPlayer]:
        return parse_players(self.command("players"))

    def kick(self, number: int, reason: str) -> str:
        return self.command(f"kick {int(number)} {reason}".strip())

    # -- bans (SPEC V1.6 §1) ---------------------------------------------
    def bans(self) -> RconBans:
        return parse_bans(self.command("bans"))

    def ban(self, slot: int, minutes: int, reason: str) -> str:
        """Banea a un jugador online por su número de la lista `players`."""
        return self.command(f"ban {int(slot)} {int(minutes)} {reason}".strip())

    def add_ban(self, guid: str, minutes: int, reason: str) -> str:
        """Banea por GUID (jugador offline). El GUID se valida como 32 hex."""
        return self.command(f"addBan {normalize_guid(guid)} {int(minutes)} {reason}".strip())

    def remove_ban(self, index: int) -> str:
        return self.command(f"removeBan {int(index)}")
