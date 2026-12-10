"""Fixtures y utilidades de test (servidor RCon UDP falso incluido)."""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import rcon
from sgpanel.app import create_app
from sgpanel.auth import hash_password
from sgpanel.config import AuthConfig, Config, DayzConfig, RconConfig, ResetConfig, ServerConfig

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# Contraseña de pruebas: se genera al vuelo en cada sesión de pytest.
PASSWORD = "sgpanel-test-only"
STEAM64 = "76561190000000001"
PLAYER_UID = "WZp_byq7TJ985mzZG0hKuPk86Hve32JiIAxUJDAAmQE="
BE_GUID = "8bbad58d9432569bd027e6c7346a95d3"  # md5(b"BE" + steam64 LE)


class FakeRconServer:
    """Servidor BattlEye RCon mínimo sobre UDP para los tests.

    Entiende `players`, `kick`, `bans`, `ban`, `addBan` y `removeBan` con estado
    de bans en memoria (SPEC V1.6 §1). `on_bans` permite mutar ese estado entre
    dos lecturas (para probar que `unban` relee el índice).
    """

    def __init__(
        self,
        password: str = "test-rcon-not-real",
        players_text: str = "",
        accept: bool = True,
        guid_bans: list[tuple[str, int | None, str]] | None = None,
        ip_bans: list[tuple[str, int | None, str]] | None = None,
        store_bans: bool = True,
    ):
        self.password = password
        self.players_text = players_text
        self.accept = accept
        self.commands: list[str] = []
        self.acks: list[bytes] = []
        self.logins: list[bytes] = []
        self.last_addr: tuple[str, int] | None = None
        # Bans con estado: [valor, minutos (None = perm), motivo].
        self.guid_bans = [list(item) for item in (guid_bans or [])]
        self.ip_bans = [list(item) for item in (ip_bans or [])]
        self.store_bans = store_bans  # False: acepta la orden pero no la refleja
        self.bans_reads = 0
        self.on_bans = None  # callable(read_number) tras construir el texto
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.05)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # -- ciclo de vida ----------------------------------------------------
    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._sock.close()

    def __enter__(self) -> "FakeRconServer":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- servidor ---------------------------------------------------------
    def send_message(self, text: str, seq: int = 7) -> None:
        if self.last_addr:
            self._sock.sendto(rcon.build_packet(rcon.type_message, bytes([seq]) + text.encode()), self.last_addr)

    # -- bans con estado (V1.6) -------------------------------------------
    @staticmethod
    def _minutes_text(minutes: object) -> str:
        return "perm" if minutes is None else str(minutes)

    @staticmethod
    def _parse_minutes(token: str) -> int | None:
        lowered = token.strip().lower()
        if lowered in ("perm", "permanent", "-"):
            return None
        return int(lowered)

    def render_bans(self) -> str:
        """Salida con el formato de la spec (dos bloques, numeración continua)."""
        lines = ["GUID Bans:", "[#] [GUID] [Minutes left] [Reason]", "-" * 60]
        index = 0
        for value, minutes, reason in self.guid_bans:
            index += 1
            lines.append(f"{index}   {value}   {self._minutes_text(minutes)}   {reason}".rstrip())
        lines += ["", "IP Bans:", "[#] [IP Address] [Minutes left] [Reason]", "-" * 60]
        for value, minutes, reason in self.ip_bans:
            index += 1
            lines.append(f"{index}   {value}   {self._minutes_text(minutes)}   {reason}".rstrip())
        return "\n".join(lines) + "\n"

    def _store_ban(self, value: str, minutes: int | None, reason: str) -> str:
        if self.store_bans:
            target = self.ip_bans if ":" in value else self.guid_bans
            target.append([value.lower(), minutes, reason])
        return "OK"

    def _guid_for_slot(self, slot: int) -> str | None:
        for player in rcon.parse_players(self.players_text):
            if player.num == slot:
                return player.guid
        return None

    def _handle_ban(self, command: str) -> str:
        parts = command.split(" ", 3)
        if len(parts) < 3:
            return "ERROR"
        guid = self._guid_for_slot(int(parts[1]))
        if guid is None:
            return "ERROR: player not found"
        return self._store_ban(guid, self._parse_minutes(parts[2]), parts[3] if len(parts) > 3 else "")

    def _handle_add_ban(self, command: str) -> str:
        parts = command.split(" ", 3)
        if len(parts) < 3:
            return "ERROR"
        return self._store_ban(parts[1], self._parse_minutes(parts[2]), parts[3] if len(parts) > 3 else "")

    def _handle_remove_ban(self, command: str) -> str:
        parts = command.split(" ", 1)
        if len(parts) < 2 or not parts[1].strip().isdigit():
            return "ERROR"
        index = int(parts[1].strip())
        total = len(self.guid_bans) + len(self.ip_bans)
        if index <= 0 or index > total:
            return "ERROR: ban not found"
        if index <= len(self.guid_bans):
            self.guid_bans.pop(index - 1)
        else:
            self.ip_bans.pop(index - 1 - len(self.guid_bans))
        return "OK"

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            self.last_addr = addr
            packet = rcon.parse_packet(data)
            if packet is None:
                continue
            packet_type, payload = packet
            if packet_type == rcon.type_login:
                self.logins.append(payload)
                ok = self.accept and payload == self.password.encode()
                self._sock.sendto(rcon.build_packet(rcon.type_login, b"\x01" if ok else b"\x00"), addr)
            elif packet_type == rcon.type_command and payload:
                seq = payload[:1]
                command = payload[1:].decode("utf-8", errors="replace")
                self.commands.append(command)
                if command.startswith("players"):
                    text = self.players_text
                elif command.startswith("kick"):
                    text = "OK"
                elif command.strip() == "bans":
                    self.bans_reads += 1
                    text = self.render_bans()
                    hook = self.on_bans
                    if hook is not None:
                        hook(self.bans_reads)
                elif command.startswith("ban "):
                    text = self._handle_ban(command)
                elif command.startswith("addBan "):
                    text = self._handle_add_ban(command)
                elif command.startswith("removeBan "):
                    text = self._handle_remove_ban(command)
                else:
                    text = ""
                self._sock.sendto(rcon.build_packet(rcon.type_command, seq + text.encode()), addr)
            elif packet_type == rcon.type_message:
                self.acks.append(payload)


def players_text(*guids_and_names: tuple[str, str]) -> str:
    lines = []
    for index, (guid, name) in enumerate(guids_and_names, start=1):
        lines.append(f"{index}  127.0.0.1:2304  {guid}  {name}")
    return "\n".join(lines) + ("\n" if lines else "")


def make_config(
    tmp_path: Path,
    *,
    mode: str = "pending",
    rcon_port: int = 1,
    profile_dir: Path = FIXTURES,
    players_db: Path | None = None,
    password: str = PASSWORD,
    password_hash: str | None = None,
) -> Config:
    cfg = Config(path=tmp_path / "panel.toml")
    cfg.server = ServerConfig(bind="127.0.0.1", port=0, data_dir=tmp_path / "data")
    cfg.auth = AuthConfig(
        password_hash=password_hash if password_hash is not None else hash_password(password),
        max_failures=5,
        lockout_minutes=15,
        session_hours=12,
    )
    cfg.dayz = DayzConfig(
        profile_dir=profile_dir,
        players_db=players_db or (FIXTURES / "players.db"),
        adm_glob="*.ADM",
    )
    cfg.rcon = RconConfig(host="127.0.0.1", port=rcon_port, password="test-rcon-not-real", timeout=0.6)
    cfg.reset = ResetConfig(mode=mode)
    cfg.ensure_dirs()
    return cfg


@contextlib.contextmanager
def logged_client(cfg: Config, password: str = PASSWORD, **app_kwargs):
    app = create_app(cfg, **app_kwargs)
    with TestClient(app, base_url="https://testserver") as client:
        csrf = client.get("/login").cookies.get("sgp_csrf")
        response = client.post(
            "/login",
            data={"password": password, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        yield client


def csrf_of(client: TestClient) -> str:
    return client.cookies.get("sgp_csrf") or ""


def api_post(client: TestClient, path: str, payload: dict):
    return client.post(
        path,
        json=payload,
        headers={"X-CSRF-Token": csrf_of(client)},
        follow_redirects=False,
    )


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_port(port: int, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.1)
    return False


@pytest.fixture
def profile_copy(tmp_path: Path) -> Path:
    """Copia de los fixtures para tests que mutan ficheros (nunca el original)."""
    import shutil

    target = tmp_path / "profile"
    target.mkdir()
    for name in ("groups.json", "vehicles.json", "config.json", "sample.ADM"):
        shutil.copy2(FIXTURES / name, target / name)
    return target


@pytest.fixture
def players_db_copy(tmp_path: Path) -> Path:
    import shutil

    target = tmp_path / "players.db"
    shutil.copy2(FIXTURES / "players.db", target)
    return target
