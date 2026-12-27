"""Repetir un instalador conserva el `panel.toml` que ya hay y guarda una copia.

Los dos `.ps1` corren de verdad en carpetas temporales. Lo que pide administrador (tarea
programada, cuenta de servicio y firewall) está al final y solo corre en el CI, que da una
máquina limpia cada vez.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import string
import subprocess
import threading
import time
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from sgpanel.central import config as central_config
from sgpanel.config import ConfigError, load_config

from .installer_helpers import (
    DEPLOY,
    ROOT,
    DayzServer,
    accounts,
    dayz_server,
    installer_env,
    make_exe,
    needs_powershell,
    permissions,
    powershell,
    run_installer,
    set_access,
    shared_functions,
    toml,
    tree_access,
    unzipped_release,
)

pytestmark = needs_powershell

PANEL = "install-windows.ps1"
AGENT = "install-agent.ps1"
#: Vale como hash para `check-config`; estas pruebas no inician sesión.
PASSWORD_HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdC1kZS1wcnVlYmE$aGFzaC1kZS1wcnVlYmE"
OLD_EXE = b"el exe de la version anterior"
TOKEN = "token-de-prueba-" + "0123456789abcdef" * 2
#: SYSTEM y Administradores.
ADMINS = {"S-1-5-18", "S-1-5-32-544"}
#: Las cuentas que son cualquiera: Usuarios, Usuarios autentificados y Todos.
ANYONE = {"S-1-5-32-545", "S-1-5-11", "S-1-1-0"}
#: Otra cuenta del equipo. Si es quien crea una carpeta en `C:\\`, Windows le da un permiso con su nombre.
STRANGER = "S-1-5-21-1111-2222-3333-1001"


@pytest.fixture(scope="session")
def release(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return unzipped_release(tmp_path_factory.mktemp("zip") / "SGPanel-Server")


@pytest.fixture
def server(tmp_path: Path) -> DayzServer:
    return dayz_server(tmp_path / "DayZServer")


def _installed(folder: Path, config: str, token: str | None = None) -> Path:
    """Una instalación que ya existe: su exe, sus datos y un `panel.toml` escrito por el dueño."""
    (folder / "data").mkdir(parents=True, exist_ok=True)
    (folder / "data" / "panel.db").write_bytes(b"datos")
    (folder / "sgpanel-server.exe").write_bytes(OLD_EXE)
    if token is not None:
        (folder / "agent.token").write_text(token, encoding="ascii")
    path = folder / "panel.toml"
    path.write_bytes(config.encode("utf-8"))
    return path


def _copies(config: Path) -> list[Path]:
    return sorted(config.parent.glob("panel.toml.*.bak"))


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _output(result: subprocess.CompletedProcess) -> str:
    return result.stdout + result.stderr


#: La carpeta de estas pruebas y las que tiene encima. En algunos equipos las puede mover otra cuenta, y el instalador lo dice.
OUTSIDE: set[str] = set()


@pytest.fixture(scope="session", autouse=True)
def _outside(tmp_path_factory: pytest.TempPathFactory) -> None:
    base = tmp_path_factory.getbasetemp()
    OUTSIDE.update(map(str, (base, *base.parents)))


def _orders(output: str) -> list[str]:
    """Las órdenes que da el instalador para cerrar lo que está abierto."""
    orders = re.findall(r"^ *((?:icacls|takeown) .*)$", output, re.MULTILINE)
    return [order for order in orders if not ('"' in order and order.split('"')[1] in OUTSIDE)]


def _follow(orders: list[str]) -> None:
    """Hace lo que piden, con LocalService como cuenta del programa. `takeown` pide administrador: ese, en el CI."""
    for order in orders:
        if order.startswith("icacls"):
            powershell(order.replace("<la cuenta que lo arranca>", "*S-1-5-19"))


def _assert_kept(config: Path, before: bytes) -> None:
    """El fichero sigue igual, hay una sola copia idéntica y el exe es el nuevo."""
    assert config.read_bytes() == before
    assert [copy.read_bytes() for copy in _copies(config)] == [before]
    assert (config.parent / "sgpanel-server.exe").read_bytes() != OLD_EXE
    assert (config.parent / "data" / "panel.db").read_bytes() == b"datos"


# -- panel.toml de ejemplo ---------------------------------------------------


def _local_config(server: DayzServer) -> str:
    return f"""# Mi panel — editado a mano: «no lo pises»
[server]
port = 9443
data_dir = "data"

[auth]
password_hash = '{PASSWORD_HASH}'

[dayz]
profile_dir = {toml(server.profiles)}
players_db = {toml(server.players_db)}

[rcon]
port = 2310
password = "clave-de-battleye"

[incidents]
group_online_max = 6
"""


def _steam_config(server: DayzServer) -> str:
    """El panel local de la guía de Caddy: entra por Steam y solo escucha en loopback."""
    return f"""[server]
bind = "127.0.0.1"
port = 8443
data_dir = "./data"
public_url = "https://panel.example.duckdns.org"
tls = "proxy"

[auth]
mode = "steam"
owner_steam64 = ["76561190000000001"]

[dayz]
profile_dir = {toml(server.profiles)}
players_db = {toml(server.players_db)}

[rcon]
password = "clave-de-battleye"
"""


def _central_config(port: int = 8443) -> str:
    return f"""[role]
mode = "central"

[server]
bind = "127.0.0.1"
port = {port}
data_dir = "./data"
public_url = "https://panel.example.duckdns.org"
tls = "proxy"

[auth]
mode = "steam"
owner_steam64 = ["76561190000000001"]

[central]
agent_stale_seconds = 45

[[servers]]
id = "nexo-1"
name = "Nexo Chernarus"
map = "chernarusplus"

[[agents]]
id = "maquina-nexo-1"
token_sha256 = "{'a' * 64}"
servers = ["nexo-1"]
"""


def _agent_config(server: DayzServer, *, extra_dayz: str = "", extra_map: str = "") -> str:
    return f"""# Agente editado a mano — «no lo pises»
[role]
mode = "agent"

[server]
port = 8461
data_dir = "data"

[dayz]
profile_dir = {toml(server.profiles)}
players_db = {toml(server.players_db)}
{extra_dayz}

{extra_map}

[rcon]
port = 2310
password = "clave-de-battleye"

[agent]
id = 'agente-propio'
server_id = 'nexo-1'
central_url = "https://panel.example.duckdns.org"
token_file = "agent.token"
publish_seconds = 12
"""


def _full_agent_config(server: DayzServer) -> str:
    return _agent_config(
        server, extra_dayz=f"server_dir = {toml(server.dir)}", extra_map="[map]\nworld_size = 15360"
    )


# -- Panel local y central ---------------------------------------------------


def test_installing_the_panel_twice_keeps_what_the_owner_edited(release: Path, server: DayzServer, tmp_path: Path):
    folder = tmp_path / "SGPanel"
    config = folder / "panel.toml"
    arguments = (
        "-NoTask", "-NoFirewall", "-InstallDir", folder, "-DayZDir", server.dir, "-ProfileDir", server.profiles,
    )

    first = run_installer(release / PANEL, *arguments, "-PasswordFromStdin", stdin="una-contrasena-larga\n")
    assert first.returncode == 0, _output(first)
    assert _copies(config) == []

    text = config.read_text(encoding="utf-8")
    assert 'password = "clave-de-battleye"' in text and "port = 8443" in text
    edited = text.replace("port = 8443", "port = 9443") + '\n# «A mi gusto»\n[incidents]\ngroup_online_max = 6\n'
    config.write_bytes(edited.encode("utf-8"))
    (folder / "sgpanel-server.exe").write_bytes(OLD_EXE)
    (folder / "data" / "panel.db").write_bytes(b"datos")

    for _ in range(2):  # la segunda vez no deja otra copia igual
        again = run_installer(release / PANEL, *arguments)
        assert again.returncode == 0, _output(again)
        _assert_kept(config, edited.encode("utf-8"))


@pytest.mark.parametrize("kind", ["steam", "central"])
def test_the_panel_installer_updates_a_panel_behind_caddy_without_rewriting_it(
    release: Path, server: DayzServer, tmp_path: Path, kind: str
):
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _steam_config(server) if kind == "steam" else _central_config())
    before = config.read_bytes()

    # Los mismos parámetros que pasa install.cmd.
    result = run_installer(
        release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder,
        "-DayZDir", server.dir, "-ProfileDir", server.profiles, "-Mission", server.mission,
        "-PasswordFromStdin", stdin="una-contrasena-larga\n",
    )

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    assert "-DayZDir, -ProfileDir, -Mission:" in result.stdout, "no dice que esos valores no se usan"
    assert "-RewriteConfig" not in result.stdout, "propone lo que luego niega"


def test_updating_the_panel_needs_no_parameters_nor_password(release: Path, server: DayzServer, tmp_path: Path):
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    before = config.read_bytes()

    result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    assert "-RewriteConfig" not in result.stdout


@pytest.mark.parametrize("problem", ["toml", "value", "agent"])
def test_the_panel_installer_stops_before_touching_a_config_it_cannot_use(
    release: Path, server: DayzServer, tmp_path: Path, problem: str
):
    folder = tmp_path / "SGPanel"
    text, reason = {
        "toml": (_local_config(server) + "\nesto no es toml\n", "TOML"),
        "value": (_local_config(server).replace("port = 9443", "port = 99443"), "server.port"),
        "agent": (_full_agent_config(server), "install-agent.ps1"),
    }[problem]
    _installed(folder, text, token=TOKEN)
    before = _snapshot(folder)

    result = run_installer(
        release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder,
        "-DayZDir", server.dir, "-ProfileDir", server.profiles,
        "-PasswordFromStdin", stdin="una-contrasena-larga\n",
    )

    assert result.returncode == 1, _output(result)
    assert reason in _output(result)
    assert _snapshot(folder) == before


def test_the_panel_config_is_only_rewritten_when_asked(release: Path, server: DayzServer, tmp_path: Path):
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    before = config.read_bytes()

    result = run_installer(
        release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder,
        "-DayZDir", server.dir, "-ProfileDir", server.profiles, "-RewriteConfig",
    )

    assert result.returncode == 0, _output(result)
    text = config.read_text(encoding="utf-8")
    assert "port = 8443" in text and "[incidents]" not in text
    assert PASSWORD_HASH in text
    assert [copy.read_bytes() for copy in _copies(config)] == [before]


@pytest.mark.parametrize("broken", [False, True], ids=["valido", "roto"])
@pytest.mark.parametrize("kind", ["steam", "central"])
def test_a_panel_behind_caddy_is_never_rewritten_as_a_local_one(
    release: Path, server: DayzServer, tmp_path: Path, kind: str, broken: bool
):
    """El central perdería sus servidores; el otro, la entrada por Steam, y quedaría abierto a internet."""
    folder = tmp_path / "SGPanel"
    text = _steam_config(server) if kind == "steam" else _central_config()
    _installed(folder, text + "\nesto no es toml\n" if broken else text)
    before = _snapshot(folder)
    arguments = ("-NoTask", "-NoFirewall", "-InstallDir", folder, "-DayZDir", server.dir, "-ProfileDir", server.profiles)

    result = run_installer(
        release / PANEL, *arguments, "-RewriteConfig", "-PasswordFromStdin", stdin="una-contrasena-larga\n"
    )

    assert result.returncode == 1, _output(result)
    assert "Repite sin -RewriteConfig" in _output(result)
    if broken:  # y sin esa opción, tampoco la propone
        result = run_installer(release / PANEL, *arguments)
        assert result.returncode == 1 and "TOML" in _output(result), _output(result)
        assert "-RewriteConfig" not in _output(result)
    assert _snapshot(folder) == before


def test_the_panel_installer_says_which_values_it_does_not_use(release: Path, server: DayzServer, tmp_path: Path):
    """Al actualizar manda el fichero, pero nada de lo que se pasa se ignora en silencio."""
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    before = config.read_bytes()
    other = dayz_server(tmp_path / "DayZServer2", "dayzOffline.enoch")

    result = run_installer(
        release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder, "-Port", 9555,
        "-DayZDir", other.dir, "-ProfileDir", other.profiles, "-Mission", other.mission,
    )

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    assert "-DayZDir, -ProfileDir, -Mission, -Port:" in result.stdout
    assert "-RewriteConfig" in result.stdout


def test_the_panel_gets_everything_in_the_zip_but_a_config_or_data(server: DayzServer, tmp_path: Path):
    """Las zonas de botín van junto a `panel.toml`. Lo del dueño no se pisa, aunque haya otro panel junto al zip."""
    release = unzipped_release(tmp_path / "SGPanel-Server")
    shutil.copytree(ROOT / "maps" / "chernarus-loot", release / "maps" / "chernarus-loot")
    (release / "panel.toml").write_text("[server]\n", encoding="ascii")
    (release / "data").mkdir()
    (release / "data" / "panel.db").write_bytes(b"los de otro panel")
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    before = config.read_bytes()
    zones = folder / "maps" / "chernarus-loot" / "loot-tiers.json"
    zones.parent.mkdir(parents=True)
    zones.write_text("las de la version anterior", encoding="ascii")
    own = folder / "maps" / "namalsk-loot" / "loot-tiers.json"
    own.parent.mkdir()
    own.write_text("las que saco el dueno de su mision", encoding="ascii")

    result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    assert zones.read_bytes() == (ROOT / "maps" / "chernarus-loot" / "loot-tiers.json").read_bytes()
    assert own.read_text(encoding="ascii") == "las que saco el dueno de su mision"
    assert (folder / "sgpanel-server.exe").read_bytes() == (release / "sgpanel-server.exe").read_bytes()
    assert {path.name for path in release.iterdir()} <= {path.name for path in folder.iterdir()}
    assert not _leftovers(folder)


def test_the_copy_is_as_private_as_the_original(release: Path, server: DayzServer, tmp_path: Path):
    """`panel.toml` lleva la clave de RCon y la carpeta la puede leer cualquiera de la máquina."""
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    powershell(f"icacls '{config}' /inheritance:r /grant:r '*{me}:F' '*S-1-5-18:F' '*S-1-5-19:R' | Out-Null")

    result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    assert result.returncode == 0, _output(result)
    (copy,) = _copies(config)
    original, copied = (permissions(path) for path in (config, copy))
    assert "S-1-5-19" in original or ";;;LS)" in original
    assert copied == original


def test_the_new_program_keeps_the_permissions_of_the_old_one(release: Path, server: DayzServer, tmp_path: Path):
    """Quien solo dejó a los administradores tocar el programa no pierde esa protección al actualizar."""
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    exe = folder / "sgpanel-server.exe"
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    powershell(f"icacls '{exe}' /inheritance:r /grant:r '*{me}:F' '*S-1-5-18:F' '*S-1-5-19:RX' | Out-Null")
    before = permissions(exe)
    assert "LS" in accounts(exe)

    result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    assert result.returncode == 0, _output(result)
    assert exe.read_bytes() != OLD_EXE and permissions(exe) == before
    assert permissions(config) != before


def test_an_equal_copy_from_before_becomes_as_private_as_the_original(
    release: Path, server: DayzServer, tmp_path: Path
):
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    old = folder / "panel.toml.20260101-000000.bak"
    old.write_bytes(config.read_bytes())
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    powershell(f"icacls '{config}' /inheritance:r /grant:r '*{me}:F' '*S-1-5-18:F' | Out-Null")

    result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    assert result.returncode == 0, _output(result)
    assert _copies(config) == [old]
    assert permissions(old) == permissions(config)


def test_nobody_can_open_the_copy_before_it_is_private(release: Path, server: DayzServer, tmp_path: Path):
    """Quien la abriera aún vacía, antes de que tuviera los permisos, leería después la clave."""
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    seen: list[int] = []
    finished = threading.Event()

    def watch() -> None:
        while not seen and not finished.is_set():
            for name in os.listdir(folder):
                if name.endswith(".bak"):
                    try:
                        with open(folder / name, "rb") as copy:
                            seen.append(os.fstat(copy.fileno()).st_size)
                    except PermissionError:  # el instalador la tiene abierta para él solo
                        pass

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)
    finally:
        finished.set()
        watcher.join()

    assert result.returncode == 0, _output(result)
    assert seen == [len(config.read_bytes())]


# -- Agente ------------------------------------------------------------------


def test_installing_the_agent_twice_keeps_what_the_owner_edited(release: Path, server: DayzServer, tmp_path: Path):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = folder / "panel.toml"
    arguments = (
        "-NoTask", "-InstallDir", folder, "-ServerId", "nexo-1", "-CentralUrl", "https://panel.example.duckdns.org/",
        "-DayZDir", server.dir, "-ProfileDir", server.profiles, "-Mission", server.mission,
    )

    first = run_installer(release / AGENT, *arguments)
    assert first.returncode == 0, _output(first)
    assert _copies(config) == []
    token = (folder / "agent.token").read_bytes()

    text = config.read_text(encoding="utf-8")
    edited = text.replace("publish_seconds = 5", "publish_seconds = 12 # «a mi gusto»")
    edited = edited.replace('adm_glob = "*.ADM"', 'adm_glob = "*.ADM"\nmods = ["@CF"]')
    assert edited.count("12 #") == 1 and edited.count("@CF") == 1
    config.write_bytes(edited.encode("utf-8"))
    (folder / "sgpanel-server.exe").write_bytes(OLD_EXE)
    (folder / "data" / "panel.db").write_bytes(b"datos")

    for _ in range(2):  # la segunda vez no deja otra copia igual
        again = run_installer(release / AGENT, *arguments)
        assert again.returncode == 0, _output(again)
        _assert_kept(config, edited.encode("utf-8"))
        assert (folder / "agent.token").read_bytes() == token
        assert "-DayZDir, -ProfileDir, -CentralUrl, -Mission:" in again.stdout, "no dice que esos valores no se usan"


def test_updating_the_agent_needs_only_its_folder(release: Path, server: DayzServer, tmp_path: Path):
    """Y el bloque para el central sale del fichero, no de los valores por defecto."""
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _agent_config(server), token=TOKEN)
    before = config.read_bytes()

    result = run_installer(release / AGENT, "-NoTask", "-InstallDir", folder)

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    assert "-RewriteConfig" not in result.stdout
    assert 'id = "agente-propio"' in result.stdout and 'servers = ["nexo-1"]' in result.stdout
    assert hashlib.sha256(TOKEN.encode()).hexdigest() in result.stdout
    assert TOKEN not in _output(result)


@pytest.mark.parametrize("problem", ["toml", "value", "token", "other server", "panel", "central"])
def test_the_agent_installer_stops_before_touching_a_config_it_cannot_use(
    release: Path, server: DayzServer, tmp_path: Path, problem: str
):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    text, reason = {
        "toml": (_full_agent_config(server) + "\nesto no es toml\n", "TOML"),
        "value": (_full_agent_config(server).replace("publish_seconds = 12", "publish_seconds = 0"), "publish_seconds"),
        "token": (_full_agent_config(server), "-RotateToken"),
        "other server": (_full_agent_config(server).replace("'nexo-1'", "'nexo-2'"), "nexo-2"),
        "panel": (_local_config(server), "install-windows.ps1"),
        "central": (_central_config(), "install-windows.ps1"),
    }[problem]
    _installed(folder, text, token=None if problem == "token" else TOKEN)
    before = _snapshot(folder)

    result = run_installer(
        release / AGENT, "-NoTask", "-InstallDir", folder, "-ServerId", "nexo-1",
        "-CentralUrl", "https://panel.example.duckdns.org", "-DayZDir", server.dir, "-ProfileDir", server.profiles,
    )

    assert result.returncode == 1, _output(result)
    assert reason in _output(result)
    assert _snapshot(folder) == before


def test_the_agent_config_is_only_rewritten_when_asked(release: Path, server: DayzServer, tmp_path: Path):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _full_agent_config(server), token=TOKEN)
    before = config.read_bytes()

    result = run_installer(
        release / AGENT, "-NoTask", "-InstallDir", folder, "-ServerId", "nexo-1", "-RewriteConfig",
        "-CentralUrl", "https://panel.example.duckdns.org", "-DayZDir", server.dir, "-ProfileDir", server.profiles,
    )

    assert result.returncode == 0, _output(result)
    text = config.read_text(encoding="utf-8")
    assert "publish_seconds = 5" in text
    # Lo que ya conoce el central no cambia: puerto, id y token.
    assert "port = 8461" in text and 'id = "agente-propio"' in text
    assert (folder / "agent.token").read_text(encoding="ascii") == TOKEN
    assert [copy.read_bytes() for copy in _copies(config)] == [before]


@pytest.mark.parametrize("lost", [False, True])
def test_a_new_token_does_not_rewrite_the_agent_config(
    release: Path, server: DayzServer, tmp_path: Path, lost: bool
):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    text = _full_agent_config(server).replace('"agent.token"', '"otro nombre.token"')
    config = _installed(folder, text)
    before = config.read_bytes()
    token_file = folder / "otro nombre.token"
    if not lost:
        token_file.write_text(TOKEN, encoding="ascii")

    result = run_installer(release / AGENT, "-NoTask", "-InstallDir", folder, "-RotateToken")

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    token = token_file.read_text(encoding="ascii")
    assert token != TOKEN and len(token) >= 32
    assert hashlib.sha256(token.encode()).hexdigest() in result.stdout
    assert token not in _output(result)
    assert not (folder / "agent.token").exists()


def test_a_token_that_comes_from_the_environment_is_not_rotated(release: Path, server: DayzServer, tmp_path: Path):
    """El agente no leería el fichero: cambiarlo dejaría en el central un hash que nadie usa."""
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    _installed(folder, _agent_config(server), token=TOKEN)
    before = _snapshot(folder)

    result = run_installer(
        release / AGENT, "-NoTask", "-InstallDir", folder, "-RotateToken", env={"SGPANEL_AGENT_TOKEN": "x" * 40},
    )

    assert result.returncode == 1, _output(result)
    assert "SGPANEL_AGENT_TOKEN" in _output(result)
    assert _snapshot(folder) == before


def test_the_agent_installer_says_which_values_it_does_not_use(release: Path, server: DayzServer, tmp_path: Path):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _agent_config(server), token=TOKEN)
    before = config.read_bytes()

    result = run_installer(
        release / AGENT, "-NoTask", "-InstallDir", folder, "-ServerId", "nexo-1", "-Port", 8499,
        "-CentralUrl", "https://otro.example.duckdns.org", "-AgentId", "agente-nuevo", "-WorldSize", 12800,
    )

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    assert "-CentralUrl, -AgentId, -Port, -WorldSize:" in result.stdout
    assert "-RewriteConfig" in result.stdout
    # El bloque para el central lleva lo que el agente usa de verdad.
    assert 'id = "agente-propio"' in result.stdout


# -- Lo que comparten los dos ------------------------------------------------


def test_both_installers_carry_the_same_update_functions():
    """Van sueltos en el zip, sin un tercer fichero: lo común se copia y tiene que seguir igual."""
    assert "function Save-ConfigCopy" in shared_functions(PANEL)
    assert "function Protect-ProgramFolder" in shared_functions(PANEL)
    assert shared_functions(PANEL) == shared_functions(AGENT)


def _switches(script: str) -> tuple[str, ...]:
    return ("-NoTask", "-NoFirewall") if script == PANEL else ("-NoTask",)


def _config_for(script: str, server: DayzServer) -> str:
    return _local_config(server) if script == PANEL else _agent_config(server)


@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_an_update_says_when_any_user_can_open_the_secrets(
    release: Path, server: DayzServer, tmp_path: Path, script: str
):
    """Así quedaba en Windows Server 2025. Los permisos no se tocan, pero la orden que da los arregla."""
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _config_for(script, server), token=TOKEN)
    secrets = [config, folder / "data", folder / "data" / "panel.db", folder / "agent.token"]
    update = (release / script, *_switches(script), "-InstallDir", folder)
    # Si solo pueden leer, y lo heredan: en la carpeta del panel puede cualquiera, así que se cierran las claves; la del
    # agente se cierra entera, y con ella lo que tiene dentro.
    powershell(f"icacls '{tmp_path}' /grant '*S-1-5-32-545:(OI)(CI)RX' | Out-Null")
    result = run_installer(*update)
    assert result.returncode == 0, _output(result)
    assert "solo Administradores" not in result.stdout, "no es verdad"
    assert all("BU" in accounts(path) for path in (folder, *secrets)), "actualizar no cambia permisos"
    if script == PANEL:
        assert [order.split('"')[1] for order in _orders(result.stdout)] == [f"{config}*"] * 2 + [str(folder / "data")] * 2
    else:
        assert "Cualquier usuario de este equipo puede leer lo que hay en" in result.stdout, _output(result)
        assert len(_orders(result.stdout)) == 5, _output(result)
    powershell(f"icacls '{tmp_path}' /remove:g '*S-1-5-32-545' | Out-Null")

    # Los ficheros no heredan nada: la cuenta que arranca el programa los lee gracias a los permisos que se van a quitar.
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    files = [config] if script == PANEL else [config, folder / "agent.token"]
    set_access({path: f"D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;BU)(A;;0x1301bf;;;AU)(A;;FA;;;{me})" for path in files})
    for path in [folder / "data"] if script == PANEL else [folder, folder / "data"]:
        powershell(f"icacls '{path}' /grant '*S-1-5-32-545:(OI)(CI)RX' '*S-1-5-11:(OI)(CI)M' | Out-Null")
    result = run_installer(*update)
    assert result.returncode == 0, _output(result)
    assert {"BU", "AU"} <= accounts(config), "actualizar no cambia permisos"
    orders = _orders(result.stdout)
    assert len(orders) == (2 if script == PANEL else 8), _output(result)
    _follow(orders)

    (copy,) = _copies(config)
    assert not any({"BU", "AU"} & accounts(path) for path in (copy, *secrets))
    assert all("LS" in accounts(path) for path in (*files, *secrets[1:3])), "la cuenta que lo arranca tiene que seguir pudiendo"
    assert not _orders(run_installer(*update).stdout)


def _commands(text: str) -> list[str]:
    return re.findall(r"```powershell\n(.*?)```", text, re.DOTALL)


def _guide_blocks(guide: Path) -> list[str]:
    return _commands(guide.read_text(encoding="utf-8"))


def _central_steps() -> dict[str, str]:
    """Los pasos con los que la guía monta un central: {"1.3": lo que dice, …}."""
    guide = (ROOT / "docs" / "INSTALAR-2.0.md").read_text(encoding="utf-8").split("\n### Actualizar el central\n")[0]
    _, *parts = re.split(r"^### (1\.\d) .*\n", guide, flags=re.MULTILINE)
    return dict(zip(parts[::2], parts[1::2], strict=True))


def _central_of_the_guide() -> str:
    """El `panel.toml` del paso 1.5, con lo que manda rellenar."""
    (config,) = re.findall(r"```toml\n(.*?)```", _central_steps()["1.5"], re.DOTALL)
    mine = {"7656119XXXXXXXXXX": "76561190000000001", "<equipo>": "equipo", "<los 64 caracteres que imprime>": "a" * 64}
    for blank, value in mine.items():
        assert config.count(blank) == 1, blank
        config = config.replace(blank, value)
    assert not re.search(r"<[^>\n]+>|XXX", config), "queda algo por rellenar que la guía no dice"
    return config


def test_the_steps_of_the_guide_leave_a_central_ready_to_start(release: Path, tmp_path: Path):
    """No decía de dónde sale el programa ni que `panel.toml` no vale hasta tener los bloques del agente."""
    folder, steps = tmp_path / "SGPanel", _central_steps()
    create, copy = (commands.replace(r"C:\SGPanel", str(folder)) for commands in _commands(steps["1.3"]))
    (check,) = (commands.replace(r"C:\SGPanel", str(folder)) for commands in _commands(steps["1.5"]))
    config = folder / "panel.toml"

    powershell(create)
    powershell(f"Set-Location -LiteralPath '{release}'; {copy}")

    named = re.findall(r"C:\\SGPanel\\((?:v3-deploy|maps)[^\s`]*)", "".join(steps.values()))
    assert named and all((folder / name).is_file() for name in named), named
    text = _central_of_the_guide()
    config.write_text(text.split("# Por cada servidor DayZ")[0], encoding="utf-8")
    with pytest.raises(ConfigError, match=r"\[\[servers\]\]"):  # por eso el agente va antes
        central_config.load(load_config(config))
    config.write_text(text, encoding="utf-8")
    assert str(config) in powershell(f"{check}; exit $LASTEXITCODE")


def test_an_update_says_how_to_close_the_secrets_of_a_panel_mounted_by_hand(
    release: Path, server: DayzServer, tmp_path: Path
):
    """La guía cerraba la carpeta y dejaba leerla a los usuarios: `panel.toml`, sus copias y `data` lo heredan."""
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    exe, data, old_copy = folder / "sgpanel-server.exe", folder / "data", folder / "panel.toml.20260101-000000.bak"
    old_copy.write_bytes(b"la clave de antes")
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    set_access({folder: f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)(A;OICI;FA;;;{me})"})
    before = tree_access(folder)
    assert all("BU" in accounts(path) for path in (config, old_copy, data, data / "panel.db"))
    update = (release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    result = run_installer(*update)

    assert result.returncode == 0, _output(result)
    after = tree_access(folder)
    assert {path: after[path] for path in before} == before, "actualizar no cambia permisos"
    assert f"puede abrir {config}, {data}, y " in result.stdout, _output(result)
    orders = _orders(result.stdout)
    as_in_guide = "\n".join(orders).replace(str(folder), r"C:\SGPanel").replace("<la cuenta que lo arranca>", "svc-sgpanel")
    assert len(orders) == 4 and any(block.endswith(f"{as_in_guide}\n") for block in _guide_blocks(DEPLOY / "DEPLOY.md")), orders
    _follow(orders)

    (copy,) = set(_copies(config)) - {old_copy}
    for path in (config, copy, old_copy):
        assert accounts(path) - {me, "LA"} == {"SY", "BA", "LS"}, f"{path}: {accounts(path)}"
        assert "S-1-5-19" not in tree_access(folder)[path].writers, "la cuenta del panel solo lo lee"
    for path in (data, data / "panel.db"):
        assert accounts(path) - {me, "LA"} == {"SY", "BA", "LS"}, f"{path}: {accounts(path)}"
        assert "S-1-5-19" in tree_access(folder)[path].writers, "la cuenta del panel tiene que escribir en data"
    assert "BU" in accounts(folder) and "BU" in accounts(exe), "el programa se sigue pudiendo leer"
    assert not _orders(run_installer(*update).stdout)


@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_a_program_that_cannot_be_replaced_stays_as_it_was(
    release: Path, server: DayzServer, tmp_path: Path, script: str
):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _config_for(script, server), token=TOKEN)
    before = config.read_bytes()
    exe = folder / "sgpanel-server.exe"

    with exe.open("rb"):  # como un antivirus: Windows no deja ni borrarlo ni cambiarlo
        result = run_installer(release / script, *_switches(script), "-InstallDir", folder)

    assert result.returncode == 1, _output(result)
    assert "Sigue el de antes" in result.stdout
    assert exe.read_bytes() == OLD_EXE and config.read_bytes() == before
    assert not _leftovers(folder)


@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_a_new_program_that_cannot_be_copied_leaves_nothing_behind(
    release: Path, server: DayzServer, tmp_path: Path, script: str
):
    """Medio programa en un disco lleno dejaría sin sitio al panel, que sigue en marcha."""
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _config_for(script, server), token=TOKEN)
    before = config.read_bytes()
    _unwritable(folder / "sgpanel-server.exe.new")

    result = run_installer(release / script, *_switches(script), "-InstallDir", folder)

    assert result.returncode == 1 and "No he parado nada" in result.stdout, _output(result)
    assert (folder / "sgpanel-server.exe").read_bytes() == OLD_EXE and config.read_bytes() == before
    assert not _leftovers(folder)


def _unwritable(path: Path) -> None:
    """Se puede borrar, pero no escribir, ni siendo administrador."""
    path.write_bytes(b"medio programa")
    powershell(f"icacls '{path}' /deny '*S-1-1-0:(WD)' | Out-Null")


def test_a_running_panel_without_a_task_is_not_changed(release: Path, server: DayzServer, tmp_path: Path):
    """Con -NoTask no se para nada. Windows deja cambiar de nombre un programa en marcha, y se rompería."""
    folder = tmp_path / "SGPanel"
    config = _installed(folder, _local_config(server))
    before = config.read_bytes()
    exe = folder / "sgpanel-server.exe"
    exe.unlink()
    make_exe(folder, "sgpanel-server", "code:interact")
    old = exe.read_bytes()

    running = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)
        assert running.poll() is None
    finally:
        running.communicate(timeout=30.0)  # sin entrada, acaba

    assert result.returncode == 1 and "Sigue el de antes" in result.stdout, _output(result)
    assert exe.read_bytes() == old and config.read_bytes() == before
    assert not _leftovers(folder)


def _leftovers(folder: Path) -> list[Path]:
    return [path for path in folder.iterdir() if path.suffix in (".new", ".old")]


@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_the_installer_of_the_same_folder_says_it_brings_no_new_program(
    release: Path, server: DayzServer, tmp_path: Path, script: str
):
    """install-windows.ps1 se copia a sí mismo a C:\\SGPanel: desde allí no hay nada que actualizar."""
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _config_for(script, server), token=TOKEN)
    before = config.read_bytes()
    shutil.copytree(release, folder, dirs_exist_ok=True)

    result = run_installer(folder / script, *_switches(script), "-InstallDir", f"{folder}\\")

    assert result.returncode == 0, _output(result)
    assert "zip nuevo" in result.stdout and "actualizo el programa" not in result.stdout
    _assert_kept(config, before)


@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_folders_with_brackets_are_not_patterns(tmp_path: Path, script: str):
    base = tmp_path / "[ES] Nexo"
    release = unzipped_release(base / "SGPanel-Server [1]")
    server = dayz_server(base / "DayZServer")
    (server.profiles / "DayZServer_x64.ADM").write_text("AdminLog\n", encoding="ascii")
    (server.profiles / "StorageLogger" / "status.json").write_text("{}", encoding="ascii")
    folder = base / "Panel [2]"
    arguments = [*_switches(script), "-InstallDir", folder, "-DayZDir", server.dir, "-ProfileDir", server.profiles]
    if script == PANEL:
        arguments.append("-PasswordFromStdin")
    else:
        arguments += ["-ServerId", "nexo-1", "-CentralUrl", "https://panel.example.duckdns.org"]

    for _ in range(2):
        result = run_installer(release / script, *arguments, stdin="una-contrasena-larga\n")
        assert result.returncode == 0, _output(result)
        assert "No existe" not in result.stdout and "No hay .ADM" not in result.stdout
    assert 'password = "clave-de-battleye"' in (folder / "panel.toml").read_text(encoding="utf-8")
    assert len(_copies(folder / "panel.toml")) == 1


# Las funciones comunes con un Programador de tareas de mentira: el de verdad está al final, en el CI.
FAKE_SCHEDULER = """
$ErrorActionPreference = 'Stop'
$TaskName = 'SimpleGroupPanel'
$Tasks = $env:FAKE_TASKS | ConvertFrom-Json
function Write-Step([string]$msg) { }
function Write-Warn([string]$msg) { Write-Host "AVISO: $msg" }
function Stop-Install([string]$msg) { Write-Host "ERROR: $msg"; exit 1 }
function Get-ScheduledTask($TaskName, $TaskPath, $ErrorAction) { $Tasks | Where-Object { -not $TaskName -or $_.TaskName -eq $TaskName } }
function Stop-ScheduledTask { process { Write-Host "parada: $($_.TaskName)" } }
function Start-ScheduledTask { process { Write-Host "arrancada: $($_.TaskName)" } }
function Set-ScheduledTask {
    [CmdletBinding()] param([Parameter(ValueFromPipeline)]$InputObject)
    process { if ($env:FAKE_REFUSES) { throw 'Acceso denegado.' }; Write-Host "cambiada: $($InputObject.Actions[0].Arguments)" }
}
function Get-CimInstance { [pscustomobject]@{ Name = 'sgpanel-server.exe'; ProcessId = 0; ExecutablePath = $env:FAKE_PROCESS } }
function Start-Sleep { }
"""
EXE = r"C:\SGPanel\sgpanel-server.exe"
RUN_BY_CMD = {"Execute": "cmd.exe", "Arguments": rf'/c ""{EXE}" --config "C:\SGPanel\panel.toml" >> "C:\SGPanel\data\panel.log" 2>&1"'}


#: La de ahora arranca otra vez el programa cuando se cierra.
PING = rf"{os.environ.get('SystemRoot')}\system32\ping.exe"
AGAIN = rf'/c "for /l %i in (0,0,1) do @({RUN_BY_CMD["Arguments"][4:-1]} & {PING} -n 6 127.0.0.1 >nul)"'


def _fake_task(name: str, state: str = "Ready", logon: str = "ServiceAccount", **action: str) -> dict:
    return {
        "TaskName": name, "TaskPath": "\\", "State": state, "Actions": [action or RUN_BY_CMD],
        "Principal": {"UserId": "SYSTEM" if logon == "ServiceAccount" else "svc-sgpanel", "LogonType": logon},
    }


def _with_fake_scheduler(
    tmp_path: Path, call: str, tasks: list[dict], process: str = "", shell: str = "powershell", **more: str
) -> tuple[int, str]:
    script = tmp_path / "funciones.ps1"
    script.write_text(FAKE_SCHEDULER + "#" + shared_functions(PANEL) + call, encoding="utf-8-sig")
    env = {"FAKE_TASKS": json.dumps(tasks), "FAKE_PROCESS": process, **more}
    result = run_installer(script, shell=shutil.which(shell), env=env)
    return result.returncode, _output(result).strip()


@pytest.mark.parametrize(
    ("tasks", "expected"),
    [
        ([_fake_task("Otra", Execute="notepad.exe"), _fake_task("SGPanel-Caddy")], "SGPanel-Caddy"),
        ([_fake_task("Con barras", Execute=EXE.replace("\\", "/"), Arguments="--config C:/SGPanel/panel.toml")], "Con barras"),
        ([_fake_task("Relativa", Execute="sgpanel-server.exe", WorkingDirectory="C:\\SGPanel\\")], "Relativa"),
        ([_fake_task("SimpleGroupPanel", "Disabled"), _fake_task("SGPanel-Caddy", "Running")], "SGPanel-Caddy"),
        ([_fake_task("Copia de seguridad", Execute="copiar.exe", Arguments=EXE), _fake_task("SGPanel-Caddy", "Running")], "SGPanel-Caddy"),
        ([_fake_task("SGPanel-Caddy"), _fake_task("SimpleGroupPanel")], "SimpleGroupPanel"),
        ([_fake_task("Un agente", Execute=r"C:\SGPanel-Agent\sgpanel-server.exe", WorkingDirectory=r"C:\SGPanel-Agent")], ""),
        ([], ""),
    ],
)
def test_the_task_is_the_one_that_starts_this_program(tmp_path: Path, tasks: list[dict], expected: str):
    assert _with_fake_scheduler(tmp_path, f"(Find-InstalledTask '{EXE}').TaskName", tasks) == (0, expected)


@pytest.mark.parametrize(
    ("tasks", "process", "reason"),
    [
        ([_fake_task("SimpleGroupPanel", Execute="notepad.exe")], "", "no arranca"),
        ([_fake_task("SimpleGroupPanel", "Disabled")], "", "deshabilitada"),
        # Lo arranca un .bat, un servicio o alguien a mano: registrar otra tarea lo pondría dos veces.
        ([_fake_task("Arrancar", Execute=r"C:\SGPanel\arrancar.bat")], EXE, "en marcha"),
    ],
)
def test_without_a_clear_task_the_installer_stops(tmp_path: Path, tasks: list[dict], process: str, reason: str):
    code, output = _with_fake_scheduler(tmp_path, f"Find-InstalledTask '{EXE}'", tasks, process)
    assert code == 1 and output.startswith("ERROR: ") and reason in output, output


def test_a_task_that_does_not_stop_is_an_error(tmp_path: Path):
    """Con `IgnoreNew`, arrancarla después no haría nada."""
    code, output = _with_fake_scheduler(
        tmp_path, f"Stop-InstalledTask (Find-InstalledTask '{EXE}'); 'sigue'", [_fake_task("SimpleGroupPanel", "Running")]
    )
    assert code == 1 and "ERROR: " in output and "sigue en marcha" in output, output


def test_the_task_starts_the_program_again_each_time_it_ends(tmp_path: Path):
    """La orden de la tarea con cmd.exe de verdad, en una carpeta con un nombre difícil. Aquí, sin esperar entre una vez y otra."""
    folder = tmp_path / "Mi Panel (1) & Datos"
    folder.mkdir()
    (tmp_path / "se_cierra.py").write_text("import sys\n\n\ndef main():\n    print(sys.argv[1:])\n    return 3\n", encoding="utf-8")
    exe, log = make_exe(folder, "sgpanel-server", "se_cierra:main"), folder / "panel.log"
    code, arguments = _with_fake_scheduler(tmp_path, f"Get-TaskArguments '\"{exe}\" --config \"{folder}\" >> \"{log}\" 2>&1'", [])
    assert code == 0 and arguments.count(" -n 6 ") == 1, arguments

    process = subprocess.Popen(
        f"cmd.exe {arguments.replace(' -n 6 ', ' -n 1 ')}", cwd=folder, env=installer_env(PYTHONPATH=str(tmp_path)),
        stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        limit = time.monotonic() + 60
        while process.poll() is None and time.monotonic() < limit and not (log.exists() and log.read_text().count("\n") >= 3):
            time.sleep(0.1)
        assert process.poll() is None, "se ha rendido"
    finally:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        process.wait(timeout=30)
    assert set(log.read_text().splitlines()[:3]) == {str(["--config", str(folder)])}


@pytest.mark.parametrize("logon", ["ServiceAccount", "Interactive"])
def test_a_task_from_before_starts_the_program_again_from_now_on(tmp_path: Path, logon: str):
    call = f"Update-InstalledTask (Find-InstalledTask '{EXE}') 'otra orden' 'otro guion'"
    code, output = _with_fake_scheduler(tmp_path, call, [_fake_task("SGPanel-Caddy", logon=logon)])
    assert (code, output.lower()) == (0, f"cambiada: {AGAIN}".lower())
    assert _with_fake_scheduler(tmp_path, call, [_fake_task("SGPanel-Caddy", Execute="cmd.exe", Arguments=AGAIN)]) == (0, "")


@pytest.mark.parametrize(
    ("task", "refuses", "why"),
    [
        (_fake_task("SGPanel-Caddy", logon="Password"), "", " de svc-sgpanel."),
        (_fake_task("SGPanel-Caddy", logon="S4U"), "", " de svc-sgpanel."),
        (_fake_task("A mano", Execute=EXE, Arguments=r"--config C:\SGPanel\panel.toml"), "", ": no es como la que pone el instalador."),
        (_fake_task("Protegida"), "si", ": Acceso denegado."),
    ],
    ids=["con-contraseña", "s4u", "otra-orden", "no-se-deja"],
)
def test_a_task_that_cannot_be_changed_says_what_to_do(tmp_path: Path, task: dict, refuses: str, why: str):
    """No para la actualización: el panel arranca como antes. Y si hay un guion que la registra otra vez, basta con él."""
    command = RUN_BY_CMD["Arguments"][4:-1]
    for order, expected in (("", AGAIN), ("el guion", "el guion")):
        call = f"Update-InstalledTask (Find-InstalledTask '{EXE}') '{command}' '{order}'; 'sigue'"
        code, output = _with_fake_scheduler(tmp_path, call, [task], FAKE_REFUSES=refuses)
        warning, _, what, goes_on = output.splitlines()
        assert code == 0 and goes_on == "sigue", output
        assert warning.startswith("AVISO: Si el programa se cae") and task["TaskName"] in warning and warning.endswith(why), output
        assert what.strip().lower() == expected.lower(), output


def test_the_guides_and_the_service_account_script_use_the_same_command(tmp_path: Path):
    """La tarea se registra en cuatro sitios: los dos instaladores, el guion de la cuenta de servicio y, a mano, con las guías."""
    script = DEPLOY / "New-PanelServiceAccount.ps1"
    folder = r"C:\SGPanel"
    xml = powershell(
        f". '{script}'; [xml](Get-TaskXml '{folder}\\sgpanel-server.exe' '{folder}\\panel.toml' '{folder}\\data\\panel.log') |"
        " ForEach-Object { $_.Task.Actions.Exec.Arguments }"
    )
    assert xml.lower() == AGAIN.lower()
    (by_hand,) = re.findall(r"^- acción: `cmd\.exe (.*)`,$", (DEPLOY / "DEPLOY.md").read_text(encoding="utf-8"), re.MULTILINE)
    assert by_hand.lower() == AGAIN.lower().replace(PING.lower(), r"c:\windows\system32\ping.exe")

    (agent,) = [block for block in _guide_blocks(ROOT / "docs" / "INSTALAR-2.0.md") if "New-ScheduledTaskAction" in block]
    lines = agent.split("$action = ")[0]
    expected = AGAIN.replace(folder, r"C:\SGPanel-Agent").replace("panel.log", "agent.log")
    assert powershell(f"{lines}; $cmdArgs").lower() == expected.lower()


def test_permissions_that_cannot_be_read_do_not_stop_the_update(tmp_path: Path):
    call = f"function Get-ExactAcl {{ throw 'acceso denegado' }}; Show-OpenToUsers @('{tmp_path}'); 'sigue'"
    assert _with_fake_scheduler(tmp_path, call, []) == (0, "sigue")


def test_the_secrets_outside_the_folder_of_the_agent_get_their_own_orders(tmp_path: Path):
    """Lo de dentro que solo heredan lo cierran las órdenes de la carpeta; lo de fuera, no. Y si dentro está DayZ, tampoco."""
    folder, outside = tmp_path / "SGPanel-Agent", tmp_path / "SGPanel-Agent-claves"
    for path in (folder, outside):
        path.mkdir()
        (path / "agent.token").write_bytes(b"x")
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    anyone_reads = f"D:P(A;OICI;FA;;;SY)(A;OICI;FR;;;WD)(A;OICI;FA;;;{me})"
    set_access({folder: anyone_reads, outside: anyone_reads})
    paths = f"@('{str(folder).upper()}\\agent.token', '{outside}\\agent.token')"  # en panel.toml puede estar escrita de otra forma

    def targets(dayz: str) -> list[str]:
        code, output = _with_fake_scheduler(tmp_path, f"Show-OpenToUsers {paths} $null @('{dayz}') '{folder}\\'", [])
        assert code == 0, output
        return [order.split('"')[1].replace(str(folder).upper(), str(folder)) for order in _orders(output)]

    assert targets(r"X:\DayZServer") == [rf"{outside}\agent.token*"] * 2
    assert targets(rf"{folder}\DayZServer") == [rf"{path}\agent.token*" for path in (folder, outside) for _ in range(2)]

    # Los permisos propios no se los quitan las órdenes de la carpeta.
    powershell(f"icacls '{folder}\\agent.token' /grant '*S-1-1-0:R' | Out-Null")
    assert targets(r"X:\DayZServer") == [rf"{folder}\agent.token*"] + [rf"{outside}\agent.token*"] * 2
    powershell(f"icacls '{folder}\\agent.token' /reset | Out-Null")

    # Con la carpeta ya cerrada no hay órdenes para ella, y un fichero que se mueve conserva lo que heredaba donde estaba.
    set_access({folder: f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;{me})"})
    (outside / "agent.token").replace(folder / "agent.token")
    assert "WD" in accounts(folder / "agent.token")
    assert targets(r"X:\DayZServer") == [rf"{folder}\agent.token*"] * 2


@pytest.mark.parametrize("own", [False, True], ids=["cerrado", "abierto-con-un-permiso-propio"])
def test_the_copies_of_the_config_are_closed_too(tmp_path: Path, own: bool):
    """Llevan la misma clave y pueden tener otros permisos: un instalador de antes cerraba `panel.toml` y no las copias que hubiera.

    Una de la que no se puedan leer los permisos no calla a las demás.
    """
    config, copy = tmp_path / "SGPanel" / "panel.toml", tmp_path / "SGPanel" / "panel.toml.20260101-000000.bak"
    config.parent.mkdir()
    config.write_bytes(b"la clave")
    copy.write_bytes(b"la clave de antes")
    config.with_name("panel.toml.20250101-000000.bak").write_bytes(b"la de mucho antes")
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    ours = f"(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})"
    set_access({config.parent: f"D:P{ours}(A;OICI;0x1200a9;;;BU)"})
    set_access({config: f"D:P{ours.replace('OICI', '')}{'(A;;FR;;;BU)' if own else ''}"})
    unreadable = "if ($path -like '*.2025*') { throw 'acceso denegado' }"
    fakes = f"$real = ${{function:Get-ExactAcl}}; function Get-ExactAcl($path) {{ {unreadable}; & $real $path }}"
    call = f"{fakes}; Show-OpenToUsers @('{config}')"

    code, output = _with_fake_scheduler(tmp_path, call, [])

    what = str(config) if own else f"las copias de {config}"
    assert code == 0 and output.startswith(f"AVISO: Cualquier usuario de este equipo puede abrir {what}, y "), output
    _follow(_orders(output))
    assert all("BU" not in accounts(path) for path in (config, copy))
    assert _with_fake_scheduler(tmp_path, call, []) == (0, "")


def test_the_folder_of_dayz_is_not_closed_even_if_the_data_is_there(tmp_path: Path):
    """El servidor no podría guardar la partida."""
    server = tmp_path / "DayZServer"
    server.mkdir()
    powershell(f"icacls '{server}' /grant '*S-1-5-11:(OI)(CI)M' | Out-Null")

    code, output = _with_fake_scheduler(tmp_path, f"Show-OpenToUsers @('{server}') $null @('', '{server}\\profiles')", [])

    assert code == 0 and output.startswith("AVISO: Cualquier usuario") and "No cierres esa carpeta" in output, output
    assert not _orders(output)


@pytest.mark.parametrize(("state", "started_again"), [("Running", True), ("Ready", False)])
def test_if_the_new_program_cannot_take_its_place_the_old_one_comes_back(tmp_path: Path, state: str, started_again: bool):
    """Con el de antes ya apartado. Y su tarea queda como estaba: en marcha solo si lo estaba."""
    exe = tmp_path / "sgpanel-server.exe"
    exe.write_bytes(OLD_EXE)
    new = tmp_path / "sgpanel-server.exe.new"
    new.write_bytes(b"el nuevo")
    with new.open("rb"):  # abierto así, Windows no deja moverlo
        code, output = _with_fake_scheduler(
            tmp_path, f"Switch-Program '{exe}' (Find-InstalledTask '{EXE}')", [_fake_task("SimpleGroupPanel", state)]
        )
    assert code == 1 and "Sigue el de antes" in output, output
    assert ("arrancada: SimpleGroupPanel" in output) is started_again
    assert exe.read_bytes() == OLD_EXE and _leftovers(tmp_path) == [new]


def test_a_program_just_stopped_gets_a_moment_to_let_go_of_its_file(tmp_path: Path):
    """Con el ejecutable empaquetado, Windows tarda a veces unas décimas: rendirse a la primera dejaba el de antes."""
    exe = tmp_path / "sgpanel-server.exe"
    exe.write_bytes(OLD_EXE)
    (tmp_path / "sgpanel-server.exe.new").write_bytes(b"el nuevo")
    call = (
        f"$busy = [IO.File]::Open('{exe}', 'Open', 'Read', 'Read'); $waits = 0; "
        "function Start-Sleep { if (++$script:waits -eq 3) { $busy.Dispose() } }; "
        f"Switch-Program '{exe}' $null; \"esperas: $waits\""
    )
    assert _with_fake_scheduler(tmp_path, call, []) == (0, "esperas: 3")
    assert exe.read_bytes() == b"el nuevo" and not _leftovers(tmp_path)


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="hace falta PowerShell 7")
@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_updating_from_powershell_7_works_too(release: Path, server: DayzServer, tmp_path: Path, script: str):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = _installed(folder, _config_for(script, server), token=TOKEN)
    powershell(f"icacls '{config}' /grant '*S-1-5-19:R' | Out-Null")
    opened = folder / "data" if script == PANEL else folder
    powershell(f"icacls '{opened}' /grant '*S-1-5-32-545:(OI)(CI)RX' | Out-Null")
    before = config.read_bytes()

    result = run_installer(release / script, *_switches(script), "-InstallDir", folder, shell=shutil.which("pwsh"))

    assert result.returncode == 0, _output(result)
    assert f'icacls "{opened}" /remove:g' in result.stdout, _output(result)
    _assert_kept(config, before)
    (copy,) = _copies(config)
    assert permissions(copy) == permissions(config)


# -- Quién puede escribir en la carpeta del programa -------------------------


#: Los permisos de `C:\`, que heredan las carpetas nuevas. Con los de Windows 11 y Server 2025 cualquiera puede cambiar
#: lo que hay dentro (AU). Con los segundos solo puede añadir ficheros (BU), y manda en los que añade (CO). Los últimos
#: son los de un disco abierto a todos (WD).
DISKS = {
    "cambiar": "(A;OICIIO;SDGXGWGR;;;AU)(A;;LC;;;AU)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)",
    "crear": "(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)(A;CI;LC;;;BU)(A;CIIO;DC;;;BU)(A;OICIIO;GA;;;CO)",
    "todos": "(A;OICI;FA;;;WD)",
}


def _disk(tmp_path: Path, disk: str, name: str = "Disco C") -> tuple[Path, str]:
    """La raíz de un disco así, y el SID de quien pasa la prueba, que ahí manda para poder deshacerla."""
    root = tmp_path / name
    root.mkdir()
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    set_access({root: f"D:P{DISKS[disk]}(A;OICI;FA;;;{me})"})
    return root, me


def _open_panel(tmp_path: Path, disk: str, server: DayzServer) -> tuple[Path, str]:
    root, me = _disk(tmp_path, disk)
    folder = root / "SGPanel"
    _installed(folder, _local_config(server))
    return folder, me


def _who_writes(folder: Path, *, outside: Path | None = None) -> set[str]:
    return set().union(*(
        access.writers for path, access in tree_access(folder).items() if outside is None or not path.is_relative_to(outside)
    ))


def _protect(
    folder: object, *dayz: object, data: object = "", agent: bool = False, takeown: str = "cmd.exe /c exit 0", fakes: str = ""
) -> str:
    """Con un `takeown` de mentira: el de verdad pide administrador y se prueba al final, en el CI."""
    names = ", ".join(f"'{path}'" for path in dayz)
    flag = " -agent" if agent else ""
    return (
        f"\nfunction takeown.exe {{ {takeown} }}\n{fakes}\n"
        f"Protect-ProgramFolder '{folder}' '{data}' @({names}){flag}; 'sigue'"
    )


@pytest.mark.parametrize("shell", ["powershell", "pwsh"])
@pytest.mark.parametrize("disk", DISKS)
def test_only_administrators_can_write_in_the_folder_of_the_program(
    server: DayzServer, tmp_path: Path, disk: str, shell: str
):
    if shutil.which(shell) is None:
        pytest.skip(f"hace falta {shell}")
    folder, me = _open_panel(tmp_path, disk, server)
    exe, config, data = folder / "sgpanel-server.exe", folder / "panel.toml", folder / "data"
    # Lo que ya había puede tener permisos propios, también con condiciones, o ninguno: entonces todos pueden todo.
    leftover, scripts = folder / "sgpanel-server.exe.new", folder / "v3-deploy"
    conditional, unlisted, mine = scripts / "condicional.ps1", scripts / "sin-lista.ps1", scripts / "de-quien-instala.ps1"
    private = [folder / f"panel.toml.2026010{day}-000000.bak" for day in (1, 2, 3)]
    scripts.mkdir()
    for path in (leftover, conditional, unlisted, mine, *private):
        path.write_bytes(b"x")
    os.link(server.battleye_cfg, folder / "enlace-duro.cfg")
    set_access({
        **{path: "D:(A;;0x1301bf;;;AU)" for path in (exe, leftover, scripts)},
        conditional: "D:(XA;;FA;;;WD;(Member_of {SID(BU)}))",
        unlisted: "D:NO_ACCESS_CONTROL",
        mine: f"D:(A;;FA;;;{me})",
        # Con claves: otra cuenta las puede cambiar, pero los usuarios no las leen, o porque no están o porque se les niega.
        private[0]: "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1301bf;;;LS)",
        private[1]: "D:(D;;FR;;;BU)(A;;0x1301bf;;;LS)",
        private[2]: "D:(XD;;FR;;;BU;(Member_of {SID(BU)}))(A;;0x1301bf;;;LS)",
        # panel.toml y data, como los deja el instalador, y con la cuenta que arranca el panel.
        config: "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;LS)",
        data: f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1301bf;;;LS)(A;OICI;FA;;;{me})",
    })
    before = tree_access(folder)
    assert all(before[path].writers & ANYONE for path in (folder, exe, leftover, scripts, conditional, unlisted))
    try:
        call = _protect(f"{folder}\\", server.dir, server.profiles, data=data)
        assert _with_fake_scheduler(tmp_path, call, [], shell=shell) == (0, "sigue")
        after = tree_access(folder)
        assert _who_writes(folder, outside=data) <= ADMINS | {me}
        for path in (folder, exe, leftover, scripts, conditional, unlisted, mine):
            assert accounts(path) == {"SY", "BA", "BU"}, f"{path}: los demás solo leen"
        for path in private:
            assert accounts(path) == {"SY", "BA"}, f"{path}: lo privado no se abre"
        assert {path: after[path] for path in (config, data)} == {path: before[path] for path in (config, data)}
    finally:
        powershell(f"icacls '{folder}' /reset | Out-Null")


@pytest.mark.parametrize("disk", DISKS)
def test_only_administrators_can_open_the_folder_of_the_agent(server: DayzServer, tmp_path: Path, disk: str):
    """Dentro están el token y la clave de RCon: la carpeta del agente es privada entera, también lo que ya había."""
    root, me = _disk(tmp_path, disk)
    folder = root / "SGPanel-Agent-nexo-1"
    _installed(folder, _full_agent_config(server), token=TOKEN)
    exe, config, token, data = folder / "sgpanel-server.exe", folder / "panel.toml", folder / "agent.token", folder / "data"
    set_access({
        exe: "D:(A;;0x1301bf;;;AU)",
        token: "D:(A;;FR;;;BU)",
        data: f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;LS)(A;OICI;FA;;;{me})",
    })
    before_data = {path: permissions(path) for path in (data, data / "panel.db")}
    assert "AU" in accounts(exe) and "BU" in accounts(token)
    # Al cerrarla, quien pasa la prueba dejaría de poder mirar dentro: se le deja también en la carpeta, sin que cuente.
    fakes = (
        "$set, $writers = ${function:Set-ExactAcl}, ${function:Get-Writer}\n"
        f"function Set-ExactAcl($path, $sddl) {{ if ($path -eq '{folder}') {{ $sddl += '(A;OICI;FA;;;{me})' }}; & $set $path $sddl }}\n"
        "function Get-Writer($path, [switch]$own, [switch]$read) "
        f"{{ & $writers $path -own:$own -read:$read | Where-Object {{ $_ -ne '{me}' }} }}"
    )
    try:
        call = _protect(folder, data=data, agent=True, fakes=fakes)
        assert _with_fake_scheduler(tmp_path, call, []) == (0, "sigue")
        for path in (folder, exe, token, config):
            assert accounts(path) - {me, "LA"} == {"SY", "BA"}, f"{path}: {accounts(path)}"
        assert {path: permissions(path) for path in (data, data / "panel.db")} == before_data, "data no se toca"
    finally:
        powershell(f"icacls '{folder}' /reset | Out-Null")


def test_a_folder_that_cannot_be_closed_stops_the_installation(server: DayzServer, tmp_path: Path):
    """Seguir dejaría a SYSTEM arrancando un programa que puede cambiar cualquiera."""
    folder, _ = _open_panel(tmp_path, "cambiar", server)
    before = permissions(folder)

    code, output = _with_fake_scheduler(tmp_path, _protect(folder, takeown="cmd.exe /c exit 1"), [])

    assert code == 1 and output.startswith("ERROR: No he podido cambiar los permisos"), output
    assert "sigue" not in output.splitlines() and permissions(folder) == before


@pytest.mark.parametrize("where", ["la carpeta", "dentro", "mientras se cierra", "data", "dentro de data"])
def test_a_link_in_the_folder_of_the_program_stops_the_installation(tmp_path: Path, where: str):
    """Lo de fuera sigue abierto, y un enlace lo crea cualquiera. En los datos de un panel que ya estaba, da igual."""
    folder = tmp_path / "SGPanel"
    # Uno lleva a la propia carpeta: seguirlo sería no acabar nunca.
    outside = folder if where == "dentro" else tmp_path / "otra"
    outside.mkdir()
    links = {"la carpeta": folder, "data": folder / "data", "dentro de data": folder / "data" / "copias"}
    link = links.get(where, folder / "v3-deploy" / "mas")
    link.parent.mkdir(parents=True, exist_ok=True)
    create, fakes = f"New-Item -ItemType Junction -Path '{link}' -Value '{outside}' | Out-Null", ""
    if where == "mientras se cierra":
        # En el último momento: al cerrar una subcarpeta con permisos propios.
        set_access({link.parent: "D:(A;OICI;0x1301bf;;;AU)"})
        fakes = (
            "$real = ${function:Set-ExactAcl}\n"
            f"function Set-ExactAcl($path, $sddl) {{ if ($path -eq '{link.parent}') {{ {create} }}; & $real $path $sddl }}"
        )
    else:
        powershell(create)
    takeown = 'Write-Host "takeown: $($args[1])"; cmd.exe /c exit 0'
    call = _protect(folder, data=folder / "data", takeown=takeown, fakes=fakes)
    before = permissions(outside)
    try:
        code, output = _with_fake_scheduler(tmp_path, call, [])
        *owned, last = output.splitlines()
        if where == "dentro de data":
            assert (code, last) == (0, "sigue")
        else:
            assert code == 1 and last.startswith("ERROR: Esto es de otra cuenta, o es un enlace"), output
            assert f": {link}. " in last
            # Si el enlace se pusiera a nombre de los administradores, la próxima vez pasaría por bueno.
            closed = {folder, link.parent} if where == "mientras se cierra" else set()
            assert set(owned) == {f"takeown: {path}" for path in closed}
        assert permissions(outside) == before
        assert (accounts(folder) == {"SY", "BA", "BU"}) == (where in ("mientras se cierra", "dentro de data"))
    finally:
        powershell(f"icacls '{folder}' /reset | Out-Null")


@pytest.mark.parametrize(
    ("where", "installed"), [("data", True), ("otra/data", True), ("data", False)],
    ids=["ya-habia-un-panel", "con-los-datos-mas-adentro", "nueva"],
)
def test_what_is_not_from_an_administrator_stops_the_installation(tmp_path: Path, where: str, installed: bool):
    """Su dueño siempre podrá cambiarlo. Los datos son de la cuenta que arrancaba el panel, si ya había uno."""
    folder = tmp_path / "SGPanel"
    data = folder / where
    for path in (data / "panel.db", folder / "v3-deploy" / "algo.ps1", folder / "otra.dll"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    before = tree_access(folder)
    # Todo es de quien pasa la prueba o, en el CI, de los administradores: dejan de valer como dueños.
    nobody = 'function Get-AdminSid { "S-1-5-18" }'

    code, output = _with_fake_scheduler(tmp_path, _protect(folder, data=data if installed else "", fakes=nobody), [])

    found = {path for path in before if not installed or not path.is_relative_to(data)}
    listed = re.fullmatch(r"ERROR: Esto es de otra cuenta, .*?: (.*?)\. Borra .*", output)
    assert code == 1 and listed, output
    assert {Path(path) for path in listed[1].split(", ")} == found
    assert tree_access(folder) == before


@pytest.mark.parametrize("agent", [False, True], ids=["panel", "agente"])
@pytest.mark.parametrize(
    ("folder", "dayz", "closes"),
    [
        ("C:\\", r"X:\DayZServer", False),
        ("c:\\dayzserver\\", r"C:\DayZServer", False),
        (r"C:\DayZServer\profiles", r"C:\DayZServer", False),
        (r"C:\DayZ", r"C:\DayZServer", True),
        (r"C:\DayZServer\SGPanel", r"C:\DayZServer", True),
    ],
)
def test_a_folder_with_more_than_the_panel_is_not_closed(
    tmp_path: Path, folder: str, dayz: str, closes: bool, agent: bool
):
    """El servidor DayZ no podría guardar la partida. Y en la raíz de un disco no podría escribir nadie."""
    fakes = 'function Get-ForeignItem {}; function Set-ExactAcl($path) { Write-Host "cerrada: $path" }'
    call = _protect(folder, dayz, rf"{dayz}\profiles", agent=agent, fakes=fakes)

    code, output = _with_fake_scheduler(tmp_path, call, [])

    what = "agente" if agent else "panel"
    expected = (0, f"cerrada: {folder}\nsigue") if closes else (1, f"ERROR: En la carpeta del {what} solo pueden escribir")
    assert (code, output[: len(expected[1])]) == expected


@pytest.mark.parametrize("disk", DISKS)
def test_an_update_says_how_to_close_a_folder_where_anyone_can_write(
    release: Path, server: DayzServer, tmp_path: Path, disk: str
):
    """Así están las instalaciones de antes. Los permisos no se tocan, pero las órdenes que da la cierran."""
    folder, me = _open_panel(tmp_path, disk, server)
    data, exe = folder / "data", folder / "sgpanel-server.exe"
    set_access({folder: f"D:(A;OICI;FA;;;{STRANGER})"})  # la creó otra cuenta
    open_exe = {exe: f"D:(A;;FA;;;{STRANGER})"}
    set_access(open_exe)
    before = tree_access(folder)
    assert all(STRANGER in access.writers for access in before.values())
    update = (release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    result = run_installer(*update)

    assert result.returncode == 0, _output(result)
    after = tree_access(folder)
    assert {path: after[path] for path in before} == before, "actualizar no cambia permisos"
    orders = _orders(result.stdout)
    above = _keep_in_place(folder.parent) if disk == "todos" else []  # ahí también pueden apartar la carpeta
    assert orders[10:] == above and orders[5] == f'icacls "{exe}" /reset', _output(result)
    usual = "\n".join(orders[:5] + orders[6:10]).replace(str(folder), r"C:\SGPanel")
    assert f"{usual}\n".replace("<la cuenta que lo arranca>", "svc-sgpanel") in _guide_blocks(DEPLOY / "DEPLOY.md"), "la guía da otras"
    _follow(orders)

    closed = tree_access(folder)
    assert _who_writes(folder, outside=data) <= ADMINS | {me}
    assert _who_writes(data) <= ADMINS | {me, "S-1-5-19"}
    assert all(ADMINS <= closed[path].writers for path in (folder, exe, data)), "los administradores tienen que poder"
    assert "S-1-5-19" in closed[data / "panel.db"].writers, "la cuenta del panel tiene que escribir en data"
    assert "BU" in accounts(exe), "y poder leer el programa"
    for path in (folder / "panel.toml", *_copies(folder / "panel.toml"), data, data / "panel.db"):
        assert accounts(path) - {me, "LA"} == {"SY", "BA", "LS"}, f"{path}: nadie más lo lee"
    assert not _orders(run_installer(*update).stdout)

    set_access(open_exe)
    assert _orders(run_installer(*update).stdout) == [f'icacls "{exe}" /reset']


@pytest.mark.parametrize("disk", DISKS)
def test_updating_a_manual_agent_says_how_to_close_its_folder(
    release: Path, server: DayzServer, tmp_path: Path, disk: str
):
    """La guía dejaba la carpeta heredando del disco. Actualizar no cambia permisos y da las órdenes para cerrarla."""
    root, me = _disk(tmp_path, disk)
    folder = root / "SGPanel-Agent"
    config = _installed(folder, _full_agent_config(server), token=TOKEN)
    data = folder / "data"
    set_access({folder: f"D:(A;OICI;FA;;;{STRANGER})"})  # la creó otra cuenta
    before = tree_access(folder)
    update = (release / AGENT, "-NoTask", "-InstallDir", folder)

    result = run_installer(*update)

    assert result.returncode == 0, _output(result)
    after = tree_access(folder)
    assert {path: after[path] for path in before} == before, "actualizar no cambia permisos"
    account = "<la cuenta que lo arranca>"
    writes, *orders = _orders(result.stdout)
    above = _keep_in_place(root) if disk == "todos" else []  # ahí también pueden apartar la carpeta
    assert writes == f'icacls "{data}" /grant "{account}:(OI)(CI)M"' and orders[4:] == above, _output(result)
    # La guía las da para SYSTEM, que no necesita un permiso aparte.
    guide = (ROOT / "docs" / "INSTALAR-2.0.md").read_text(encoding="utf-8")
    for_system = "\n".join(orders[:4]).replace(str(folder), r"C:\SGPanel-Agent").replace(f' "{account}:(OI)(CI)RX"', "")
    assert for_system in guide, "la guía da otras"
    _follow([writes, *orders])

    closed = tree_access(folder)
    assert _who_writes(folder, outside=data) <= ADMINS | {me}
    assert _who_writes(data) <= ADMINS | {me, "S-1-5-19"}
    assert all(accounts(path) <= {"SY", "BA", "LS", me, "LA"} for path in closed), "nadie más lo lee"
    assert "LS" in accounts(config), "la cuenta del agente tiene que poder leerlo"
    assert not _orders(run_installer(*update).stdout)


def _caddy_guide() -> tuple[str, str]:
    """Lo que la guía manda ejecutar para crear `C:\\Caddy` cerrada, y para cambiarla por otra si ya existía.

    Lo que descarga, abre o arranca, de mentira: del `caddy.exe` nuevo solo importa quién puede cambiarlo.
    """
    guide = (DEPLOY / "DEPLOY.md").read_text(encoding="utf-8")
    first, existing = guide.split("### Si ya tenías Caddy instalado\n")
    (create,) = [block for block in re.findall("```powershell\n(.*?)```", first, re.DOTALL) if 'icacls "C:\\Caddy"' in block]
    assert first.index(create) < first.index("schtasks.exe /Create") < first.index(r"curl.exe -L -o C:\Caddy\caddy.exe")
    prepare, swap, start = re.findall("```powershell\n(.*?)```", existing.split("\n### ")[0], re.DOTALL)
    assert "net start" not in swap and start == "net start caddy\n", "si no han cambiado de nombre, arrancaría la de antes"
    fakes = "function curl.exe { [IO.File]::WriteAllText($args[2], 'el nuevo') }; function notepad {}; function net {}\n"
    return create, fakes + re.sub(r"(?m)^C:\\Caddy-nueva\\caddy\.exe .*$", "", prepare) + swap


def _assert_only_for_administrators(folder: Path, me: str) -> None:
    access = tree_access(folder)
    assert _who_writes(folder) <= ADMINS | {me}
    for path in access:
        assert accounts(path) <= {"SY", "BA", me, "LA"}, f"{path}: nadie más puede leerlo"
        assert "S-1-5-18" in access[path].writers, f"{path}: SYSTEM tiene que poder, que es quien arranca Caddy"


@pytest.mark.parametrize("disk", DISKS)
def test_the_caddy_guide_creates_its_folder_closed(tmp_path: Path, disk: str):
    """C:\\Caddy cuelga de C:\\ y lo ejecuta SYSTEM. Entre crearla y cerrarla, otra cuenta puede dejar algo: se enseña."""
    root, me = _disk(tmp_path, disk, "C")
    folder = root / "Caddy"
    create, rest = _caddy_guide()[0].replace(r"C:\Caddy", str(folder)).split("\n", 1)
    powershell(create)
    assert accounts(folder) & {"BU", "AU", "WD"}, "sin cerrar, cualquier usuario puede"
    (folder / "intruso.dll").write_bytes(b"x")

    assert "intruso.dll" in powershell(rest)

    assert (folder / "logs").is_dir()
    _assert_only_for_administrators(folder, me)
    assert powershell(f"try {{ {create}; 'creada' }} catch {{ 'ya existe' }}") == "ya existe", "no puede ser la de otra cuenta"


@pytest.mark.parametrize("disk", DISKS)
def test_the_caddy_guide_replaces_the_folder_that_anyone_could_change(tmp_path: Path, disk: str):
    """Cerrar la de antes no quitaría el permiso de quien la creó, ni lo que haya dejado dentro."""
    root, me = _disk(tmp_path, disk, "C")
    folder = root / "Caddy"
    config = folder / "Caddyfile"
    (folder / "logs").mkdir(parents=True)
    (folder / "caddy.exe").write_bytes(b"el de antes")
    (folder / "intruso.dll").write_bytes(b"x")
    config.write_text("panel.example.duckdns.org # Configuración", encoding="utf-8")
    set_access({folder: f"D:(A;OICI;FA;;;{STRANGER})", config: f"D:(A;;FA;;;{STRANGER})"})

    powershell(_caddy_guide()[1].replace(r"C:\Caddy", str(folder)))

    assert {path.name for path in tree_access(folder)} == {"Caddy", "caddy.exe", "Caddyfile", "logs"}
    assert (folder / "caddy.exe").read_text(encoding="utf-8") == "el nuevo"
    assert config.read_text(encoding="utf-8") == "panel.example.duckdns.org # Configuración"
    _assert_only_for_administrators(folder, me)
    assert (root / "Caddy-antes" / "caddy.exe").read_bytes() == b"el de antes"


def _show(folder: Path, task: str = "$null", agent: bool = False, dayz: object = "") -> str:
    flag = " -agent" if agent else ""
    return f"\nShow-OpenFolder '{folder}' '{folder}\\sgpanel-server.exe' '{folder}\\data' {task} '{dayz}'{flag}; 'sigue'"


@pytest.mark.parametrize("agent", [False, True], ids=["panel", "agente"])
@pytest.mark.parametrize("account", ["SYSTEM", "svc-sgpanel"])
def test_the_account_of_the_task_keeps_its_access(server: DayzServer, tmp_path: Path, account: str, agent: bool):
    """Puede que escriba en data, y que lea lo demás, gracias a los permisos que se quitan. SYSTEM no depende de ellos."""
    folder, _ = _open_panel(tmp_path, "cambiar", server)
    config, data = folder / "panel.toml", folder / "data"
    powershell(f"icacls '{config}' /grant '*S-1-5-32-545:R' | Out-Null; icacls '{data}' /grant '*S-1-5-11:M' | Out-Null")
    task = {**_fake_task("SimpleGroupPanel"), "Principal": {"UserId": account}}
    find = f"(Find-InstalledTask '{EXE}')"

    private = folder if agent else ""
    code, output = _with_fake_scheduler(
        tmp_path, f"{_show(folder, find, agent=agent)}\nShow-OpenToUsers @('{config}', '{data}') {find} @() '{private}'", [task]
    )

    assert code == 0 and "<" not in output, output
    grants = [(order.split('"')[1], order.count(f'"{account}:')) for order in _orders(output)]
    keeps = int(account != "SYSTEM")
    closing = [(str(folder), 0)] * 3 + [(str(folder), keeps if agent else 0)]  # en la del panel leen todos los usuarios
    # En la del agente lo heredado ya no está, y queda lo propio; en la del panel, antes hay que dejar de heredar.
    secrets = [entry for path in (f"{config}*", str(data)) for entry in [(path, 0)] * (not agent) + [(path, keeps)]]
    assert grants == [*[(str(data), 1)] * keeps, *closing, *secrets], output


def test_an_update_says_how_to_close_a_folder_that_another_account_keeps_for_itself(tmp_path: Path):
    """No la pueden cambiar todos, pero sí su dueño, y con `takeown` solo no pierde su permiso."""
    folder = tmp_path / "SGPanel"
    folder.mkdir()
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    set_access({folder: f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})"})
    assert _with_fake_scheduler(tmp_path, _show(folder), []) == (0, "sigue")

    nobody = '\nfunction Get-AdminSid { "S-1-5-18" }'
    code, output = _with_fake_scheduler(tmp_path, nobody + _show(folder), [])

    assert code == 0 and output.startswith("AVISO: Otra cuenta de este equipo puede cambiar el programa"), output
    assert [order.split()[0] for order in _orders(output)] == ["icacls", "takeown", "icacls", "icacls", "icacls"], output


@pytest.mark.parametrize("agent", [False, True], ids=["panel", "agente"])
@pytest.mark.parametrize("own", [False, True], ids=["lo-hereda", "es-suyo"])
def test_an_update_says_how_to_take_a_single_account_out_of_the_folder(tmp_path: Path, own: bool, agent: bool):
    """Puede cambiar el programa sin ser la dueña. Al heredar otra vez, entrarían también las de la carpeta de encima."""
    parent = tmp_path / "Disco D"
    folder = parent / "SGPanel"
    (folder / "data").mkdir(parents=True)
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    admins = f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})"
    # STRANGER es una cuenta que ya no existe: si icacls recibe su SID, no hace nada con los demás.
    set_access({parent: f"{admins}(A;OICI;FA;;;NS)(A;OICI;FR;;;IU)(A;OICI;FA;;;{STRANGER})"})
    if own:
        set_access({folder: f"{admins}(A;OICI;0x1301bf;;;NS)"})

    code, output = _with_fake_scheduler(tmp_path, _show(folder, agent=agent), [])

    assert code == 0 and output.startswith("AVISO: Otra cuenta de este equipo puede cambiar el programa"), output
    _follow(_orders(output))
    assert not {"NS", "IU"} & accounts(folder)
    assert _with_fake_scheduler(tmp_path, _show(folder, agent=agent), []) == (0, "sigue")


def test_an_update_says_that_a_single_account_can_change_a_shared_folder(tmp_path: Path):
    """Con el servidor DayZ dentro no se dan órdenes: cerrarla no le dejaría guardar la partida."""
    folder = tmp_path / "DayZServer"
    folder.mkdir()
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    set_access({folder: f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})(A;OICI;0x1301bf;;;NS)"})

    code, output = _with_fake_scheduler(tmp_path, _show(folder, dayz=folder), [])

    assert code == 0 and output.startswith("AVISO: Otra cuenta de este equipo puede cambiar el programa"), output
    assert "No cierres esa carpeta" in output and not _orders(output), output


def test_what_windows_puts_in_a_folder_is_not_another_account(tmp_path: Path):
    """Como en Archivos de programa: el dueño, las aplicaciones de la Tienda y TrustedInstaller."""
    folder = tmp_path / "SGPanel"
    folder.mkdir()
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    trusted = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
    windows = "".join(f"(A;OICI;FA;;;{who})" for who in ("SY", "BA", me, "CO", "AC", trusted))
    set_access({folder: f"D:P{windows}(A;OICI;0x1200a9;;;BU)"})

    assert _with_fake_scheduler(tmp_path, _show(folder), []) == (0, "sigue")


def test_an_update_goes_on_if_it_cannot_look_at_the_folder(tmp_path: Path):
    folder = tmp_path / "SGPanel"
    private = folder / "privada"
    private.mkdir(parents=True)
    set_access({private: "D:P(A;OICI;FA;;;SY)"})
    try:
        code, output = _with_fake_scheduler(tmp_path, _show(folder), [])
    finally:
        powershell(f"icacls '{private}' /reset | Out-Null")
    assert code == 0 and output.startswith("AVISO: No he podido comprobar") and output.endswith("sigue"), output


# -- La carpeta de encima ----------------------------------------------------


def _keep_in_place(folder: Path) -> list[str]:
    """Las órdenes para que nadie aparte esa carpeta. La raíz de un disco va sin comillas, que se comerían la barra."""
    target = str(folder) if folder == Path(folder.anchor) else f'"{folder}"'
    return [f"takeown /F {target} /A", f'icacls {target} /deny "*S-1-1-0:(DE,DC,WDAC,WO)"']


#: Permisos de la carpeta de encima con los que otra cuenta puede apartar la del programa, aunque esta esté cerrada.
MOVABLE = {
    "borrarla": "(A;;SD;;;AU)",
    "borrar lo de dentro": "(A;;DT;;;BU)",
    "cambiar los permisos": "(A;;WD;;;WD)",
    "hacerse con ella": "(A;;WO;;;LS)",
    "todo": "(A;OICI;FA;;;AU)",
    "todo menos borrarla": "(D;;SD;;;WD)(A;;FA;;;AU)",
    "todo menos para otra": "(D;;FA;;;LS)(A;;FA;;;AU)",
    "todo si es jefe": '(XA;;FA;;;AU;(@User.Puesto == "jefe"))',
}
#: Y con los que no.
FIXED = {
    "leer": "(A;OICI;0x1200a9;;;BU)",
    "crear": "(A;CI;LC;;;BU)(A;CI;DC;;;BU)",
    "todo con lo de dentro": "(A;OICIIO;FA;;;AU)",
    "lo que pone Windows": "(A;;FA;;;OW)(A;OICIIO;GA;;;CO)(A;;FA;;;AC)"
    "(A;;FA;;;S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464)",
    "una cuenta borrada": f"(A;;FA;;;{STRANGER})",
    "con la orden": "(D;;DTSDWDWO;;;WD)(A;OICI;FA;;;WD)",
}


def test_which_folders_above_let_another_account_replace_the_program(tmp_path: Path):
    """Con el programa parado, quien aparta la de encima puede poner otra en su sitio, y la tarea arranca lo que haya en ella."""
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    ours = f"(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})"
    access = {name: f"D:P{extra}{ours}" for name, extra in {**MOVABLE, **FIXED}.items()}
    access["sin lista de permisos"] = "D:NO_ACCESS_CONTROL"
    for name in access:
        (tmp_path / name).mkdir()
    set_access({tmp_path / name: sddl for name, sddl in access.items()})
    ask = f"""
        foreach ($path in [IO.Directory]::GetDirectories('{tmp_path}')) {{
            if (@(Get-MovableParent "$path\\SGPanel\\") -contains $path) {{ Split-Path -Leaf $path }}
        }}
    """

    code, output = _with_fake_scheduler(tmp_path, ask, [])
    assert code == 0 and set(output.splitlines()) == {*MOVABLE, "sin lista de permisos"}, output

    # Su dueño puede en todas: siempre se puede dar los permisos que le falten, y quitar esa orden.
    code, output = _with_fake_scheduler(tmp_path, f"\nfunction Get-OwnerSid {{ 'S-1-5-20' }}\n{ask}", [])
    assert code == 0 and set(output.splitlines()) == set(access), output


@pytest.fixture
def disk_letter() -> str:
    """Una letra libre. La de una unidad de red sin conexión no existe, pero está cogida."""
    used = ctypes.windll.kernel32.GetLogicalDrives()
    return next(letter for n, letter in reversed([*enumerate(string.ascii_uppercase)]) if not used >> n & 1)


def test_the_root_of_a_data_disk_is_not_moved(tmp_path: Path, disk_letter: str):
    """`D:\\SGPanel` no da un aviso falso: en algunos discos cualquiera tiene permiso para borrar la raíz, pero no se puede mover."""
    disk, root = tmp_path / "disco", Path(f"{disk_letter}:/")
    (disk / "Datos").mkdir(parents=True)
    me = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    ours = f"(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})"
    call = f"""
        Set-ExactAcl '{disk}' 'D:P{DISKS["cambiar"]}(A;;0x1301bf;;;AU){ours}'
        "en la raiz: $(Get-MovableParent '{root}SGPanel')"
        Show-MovableParent '{root}SGPanel'
        "dentro de otra: $(Get-MovableParent '{root}Datos\\SGPanel')"
        $real = ${{function:Get-OwnerSid}}
        function Get-OwnerSid {{ 'S-1-5-20' }}
        "del servicio de red: $(Get-MovableParent '{root}SGPanel')"
        function Get-OwnerSid {{ 'S-1-5-19' }}
        "de otra cuenta: $(Get-MovableParent '{root}SGPanel')"
        ${{function:Get-OwnerSid}} = $real
        foreach ($right in 'DT', 'WD', 'WO') {{
            Set-ExactAcl '{disk}' "D:P(A;;$right;;;AU){ours}"
            "con ${{right}}: $(Get-MovableParent '{root}SGPanel')"
        }}
        Set-ExactAcl '{disk}' 'D:P{DISKS["todos"]}{ours}'
        Show-MovableParent '{root}SGPanel'
    """
    subprocess.run(["subst", f"{disk_letter}:", str(disk)], check=True)
    try:
        code, output = _with_fake_scheduler(tmp_path, call, [])
    finally:
        subprocess.run(["subst", f"{disk_letter}:", "/D"], check=True)

    found = [line.strip() for line in output.splitlines()[:7]]
    assert code == 0, output
    # Borrar lo que cuelga de ella (DT), o darse ese permiso (WD y WO), sí deja apartar la del programa.
    assert found == [
        "en la raiz:", f"dentro de otra: {root}Datos", "del servicio de red:", f"de otra cuenta: {root}",
        *(f"con {right}: {root}" for right in ("DT", "WD", "WO")),
    ], output
    assert _orders(output) == _keep_in_place(root), output


def test_a_link_above_the_program_is_said(tmp_path: Path):
    """Los permisos que se leen son los de la carpeta a la que lleva, no los suyos. De las que cuelgan de ella sí da las órdenes."""
    link, real = tmp_path / "enlace", tmp_path / "real"
    (real / "Datos").mkdir(parents=True)
    powershell(f"icacls '{real}\\Datos' /grant '*S-1-5-11:(OI)(CI)M' | Out-Null")
    create = f"New-Item -ItemType Junction -Path '{link}' -Value '{real}' | Out-Null"

    code, output = _with_fake_scheduler(tmp_path, f"{create}; Show-MovableParent '{link}\\Datos\\SGPanel' -agent; 'sigue'", [])

    assert code == 0 and output.startswith("AVISO: No he podido comprobar") and output.endswith("sigue"), output
    assert f"{link} es un enlace." in output and "apartar la carpeta del agente" in output, output
    assert _orders(output) == _keep_in_place(link / "Datos"), output


@pytest.mark.parametrize(("script", "disk"), [(PANEL, "cambiar"), (AGENT, "todos")], ids=["panel", "agente"])
def test_an_update_says_how_to_keep_the_folder_above_in_its_place(
    release: Path, server: DayzServer, tmp_path: Path, script: str, disk: str
):
    """La del programa ya está cerrada. La de encima no se cierra, porque puede tener más cosas: aquí, la partida."""
    root, me = _disk(tmp_path, disk)
    above = root / "Datos"
    folder, game = above / "SGPanel", above / "DayZServer" / "storage_1"
    game.mkdir(parents=True)
    (game / "players.db").write_bytes(b"la partida")
    _installed(folder, _config_for(script, server), token=TOKEN)
    set_access({folder: f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{me})"})
    before = tree_access(root)
    movable = [above] if disk == "cambiar" else [above, root]
    in_guide = "".join(f"{order}\n" for order in _keep_in_place(Path(r"C:\Datos")))
    assert in_guide in _guide_blocks(DEPLOY / "DEPLOY.md"), "la guía da otras"
    (undo,) = re.findall(r'`(icacls "C:\\Datos" /remove:d [^`]+)`', (DEPLOY / "DEPLOY.md").read_text(encoding="utf-8"))
    update = (release / script, *_switches(script), "-InstallDir", folder)

    try:
        result = run_installer(*update)
        after = tree_access(root)
        orders = _orders(result.stdout)
        assert result.returncode == 0 and orders == [order for path in movable for order in _keep_in_place(path)], _output(result)
        assert f"apartar la carpeta del {'agente' if script == AGENT else 'panel'} y poner otra" in result.stdout, _output(result)
        assert {path: after[path] for path in before} == before, "actualizar no cambia permisos"
        _follow(orders)

        after = tree_access(root)
        assert {path for path in before if after[path] != before[path]} == set(movable), "lo de dentro tiene que seguir igual"
        assert not _orders(run_installer(*update).stdout)
    finally:
        for path in reversed(movable):
            powershell(undo.replace(r"C:\Datos", str(path)) + " | Out-Null")
    after = tree_access(root)
    assert {path: after[path] for path in before} == before, "la guía dice que se puede deshacer"


# -- install.cmd y uninstall.cmd ---------------------------------------------


@pytest.fixture(scope="session")
def fake_commands(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`net.exe` y `powershell.exe` de mentira: los .cmd ni piden permisos ni instalan nada."""
    folder = tmp_path_factory.mktemp("comandos")
    (folder / "fake_commands.py").write_text(
        "import json, os, sys\n"
        "def net():\n    return int(os.environ['FAKE_NET'])\n"
        "def powershell():\n"
        "    with open(os.environ['FAKE_LOG'], 'w', encoding='utf-8') as log:\n        json.dump({'argv': sys.argv[1:], 'env': dict(os.environ)}, log)\n"
        "    return int(os.environ['FAKE_POWERSHELL'])\n",
        encoding="utf-8",
    )
    make_exe(folder, "net", "fake_commands:net")
    make_exe(folder, "powershell", "fake_commands:powershell")
    return folder


def _run_cmd(
    fake_commands: Path, log: Path, arguments: str, *, admin: bool, answers: str = "", powershell_code: int = 0
) -> subprocess.CompletedProcess:
    """Ejecuta `cmd.exe <arguments>`; en `log` queda con qué argumentos y variables llama el .cmd a PowerShell."""
    # Solo se ven los comandos de mentira: los de verdad pedirían permisos de administrador.
    env = {
        **installer_env(), "PATH": str(fake_commands), "PYTHONPATH": str(fake_commands),
        "FAKE_LOG": str(log), "FAKE_NET": "0" if admin else "2", "FAKE_POWERSHELL": str(powershell_code),
    }
    typed = log.with_suffix(".txt")  # en un fichero: de una tubería, `set /p` solo lee la primera línea
    typed.write_bytes(answers.encode())
    with typed.open("rb") as stdin:
        return subprocess.run(
            f'"{os.environ["COMSPEC"]}" {arguments}', cwd=str(fake_commands), env=env, stdin=stdin,
            capture_output=True, text=True, errors="replace", timeout=60.0,
        )


def _install_cmd(fake_commands: Path, log: Path, arguments: str, *, admin: bool, answers: str = "") -> dict:
    result = _run_cmd(fake_commands, log, arguments, admin=admin, answers=answers)
    assert result.returncode == 0, _output(result)
    return json.loads(log.read_text(encoding="utf-8"))


# `Start-Process -Verb RunAs` sin abrir la ventana de permisos: devuelve los argumentos de cmd.exe.
# Un .cmd se eleva con `cmd.exe /C "%1" %*` (HKCR\cmdfile\shell\runas\command).
FAKE_RUNAS = """function Start-Process($Verb, $FilePath, $ArgumentList) {
    if ($Verb -ne 'RunAs') { throw "sin permisos: $Verb" }
    if ($FilePath -like '*.cmd') { '/C "{0}" {1}' -f $FilePath, ($ArgumentList -join ' ') } else { "$ArgumentList" }
}
"""


@pytest.mark.skipif(os.name != "nt", reason="install.cmd es de Windows")
@pytest.mark.parametrize("admin", [True, False])
@pytest.mark.parametrize(
    "folder",
    [r"C:\DayZServer", r"C:\Program Files (x86)\Steam\steamapps\common\DayZServer", r"D:\Juegos & 100% L'Hospitalet\DayZServer"],
)
def test_install_cmd_hands_over_the_folders(fake_commands: Path, tmp_path: Path, folder: str, admin: bool):
    """El paréntesis de «(x86)» cerraba un bloque del .cmd y, al pedir permisos, las carpetas se perdían.

    En la ventana con permisos `net session` puede volver a fallar (sin el servicio «Servidor»): se pedían sin fin.
    """
    script = tmp_path / "SGPanel-Server (1)" / "install.cmd"
    script.parent.mkdir()
    shutil.copy(DEPLOY / "install.cmd", script)
    arguments = f'/c ""{script}" "{folder}" "{folder}\\profiles""'

    if not admin:
        asked = _install_cmd(fake_commands, tmp_path / "sin-permisos.json", arguments, admin=False)
        own = {name: asked["env"].get(name, "") for name in ("SELF", "DAYZDIR", "PROFILEDIR", "MISSION")}
        arguments = powershell(FAKE_RUNAS + asked["argv"][-1], **own)

    received = _install_cmd(fake_commands, tmp_path / "con-permisos.json", arguments, admin=admin)["argv"]
    assert "-File" in received, "vuelve a pedir permisos"
    assert received[received.index("-File") + 1:] == [
        str(script.parent / "install-windows.ps1"),
        "-DayZDir", folder, "-ProfileDir", folder + r"\profiles", "-Mission", "dayzOffline.chernarusplus",
    ]


@pytest.mark.skipif(os.name != "nt", reason="install.cmd es de Windows")
@pytest.mark.skipif(Path("C:/SGPanel/panel.toml").exists(), reason="con un panel instalado no pregunta: actualiza")
@pytest.mark.parametrize("typed", ["{}", '"{}"', "{}\\", '"{}\\"'])
def test_install_cmd_understands_a_pasted_folder(fake_commands: Path, tmp_path: Path, typed: str):
    """«Copiar como ruta de acceso» pone comillas; con ellas o con la barra final, la orden se partía."""
    script = tmp_path / "install.cmd"
    shutil.copy(DEPLOY / "install.cmd", script)
    folder = r"C:\Program Files (x86)\Steam\steamapps\common\DayZServer"
    answers = "".join(typed.format(path) + "\r\n" for path in (folder, folder + r"\profiles"))

    received = _install_cmd(fake_commands, tmp_path / "orden.json", f'/c ""{script}""', admin=True, answers=answers)["argv"]

    assert received[received.index("-File") + 2:] == [
        "-DayZDir", folder, "-ProfileDir", folder + r"\profiles", "-Mission", "dayzOffline.chernarusplus",
    ]


@pytest.mark.skipif(os.name != "nt", reason="uninstall.cmd es de Windows")
@pytest.mark.parametrize("folder", ["SGPanel", "SGPanel-Server(1)", "L'Hospitalet & 100%"])
def test_uninstall_cmd_survives_asking_forpermissions(fake_commands: Path, tmp_path: Path, folder: str):
    script = tmp_path / folder / "uninstall.cmd"
    script.parent.mkdir()
    shutil.copy(DEPLOY / "uninstall.cmd", script)

    asked = _install_cmd(fake_commands, tmp_path / "sin-permisos.json", f'/c ""{script}""', admin=False)
    arguments = powershell(FAKE_RUNAS + asked["argv"][-1], SELF=asked["env"].get("SELF", ""))
    received = _install_cmd(fake_commands, tmp_path / "con-permisos.json", arguments, admin=False)["argv"]

    assert received[-3:] == ["-File", str(script.parent / "install-windows.ps1"), "-Uninstall"]


@pytest.mark.skipif(os.name != "nt", reason="los .cmd son de Windows")
@pytest.mark.parametrize("name", ["install.cmd", "uninstall.cmd"])
def test_saying_no_to_the_permissions_window_is_an_error(fake_commands: Path, tmp_path: Path, name: str):
    result = _run_cmd(
        fake_commands, tmp_path / "orden.json", f'/c ""{DEPLOY / name}""', admin=False, powershell_code=1
    )
    assert result.returncode == 1, _output(result)


# -- Con la tarea programada de verdad (solo en el CI) -----------------------


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except AttributeError:
        return False


on_a_clean_machine = pytest.mark.skipif(
    not (os.environ.get("CI") and _is_admin()),
    reason="registra tareas y reglas de firewall: solo en el CI, como administrador",
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _answers(url: str, seconds: float = 60.0) -> bool:
    limit = time.monotonic() + seconds
    context = ssl._create_unverified_context() if url.startswith("https:") else None  # el certificado es suyo
    while time.monotonic() < limit:
        try:
            with urllib.request.urlopen(url, timeout=5, context=context) as response:
                return response.status == 200
        except OSError:
            time.sleep(0.5)
    return False


def _log(folder: Path) -> str:
    """Lo que escribió el panel o el agente: en el CI es lo único que dice por qué no arrancó."""
    return "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in (folder / "data").glob("*.log"))


def _task(name: str) -> str:
    return powershell(
        f"Get-ScheduledTask -TaskName '{name}' | ForEach-Object {{ $_.TaskName + '|' + $_.Principal.UserId + '|' + $_.State }}"
    )


@on_a_clean_machine
def test_a_running_panel_keeps_its_config_and_the_firewall_follows_the_file(
    release: Path, server: DayzServer, tmp_path: Path
):
    folder = tmp_path / "SGPanel"
    config = folder / "panel.toml"
    task = f"SGPanelPrueba-{uuid.uuid4().hex[:8]}"
    rule = f"SimpleGroup Panel ({task})"
    old_port, new_port = _free_port(), _free_port()
    arguments = (
        "-InstallDir", folder, "-TaskName", task, "-Port", old_port,
        "-DayZDir", server.dir, "-ProfileDir", server.profiles,
    )
    try:
        first = run_installer(release / PANEL, *arguments, "-PasswordFromStdin", stdin="una-contrasena-larga\n")
        assert first.returncode == 0, _output(first) + _log(folder)
        edited = config.read_bytes().replace(b"port = %d" % old_port, b"port = %d" % new_port)
        config.write_bytes(edited)
        powershell(f"Set-NetFirewallRule -DisplayName '{rule}' -RemoteAddress 192.0.2.7")

        # Sale con 0 solo si el panel contesta por HTTPS, con su certificado, en el puerto del fichero.
        again = run_installer(release / PANEL, *arguments)
        assert again.returncode == 0, _output(again) + _log(folder)
        assert config.read_bytes() == edited
        assert f":{new_port}/login" in again.stdout
        assert "-DayZDir, -ProfileDir, -Port:" in again.stdout

        (copy,) = _copies(config)
        assert copy.read_bytes() == edited
        assert permissions(copy) == permissions(config)
        assert accounts(copy) == accounts(folder / "data") == accounts(folder / "data" / "panel.db") == {"SY", "BA"}
        assert _task(task) == f"{task}|SYSTEM|Running"
        ports = powershell(f"Get-NetFirewallRule -DisplayName '{rule}' | Get-NetFirewallPortFilter | ForEach-Object LocalPort")
        assert ports == str(new_port)
        remote = powershell(f"Get-NetFirewallRule -DisplayName '{rule}' | Get-NetFirewallAddressFilter | ForEach-Object RemoteAddress")
        assert remote == "192.0.2.7"

        # Si el programa nuevo no se puede copiar, el panel ni se para.
        process = powershell("(Get-Process sgpanel-server).Id")
        _unwritable(folder / "sgpanel-server.exe.new")
        blocked = run_installer(release / PANEL, *arguments)
        assert blocked.returncode == 1 and "No he parado nada" in blocked.stdout, _output(blocked)
        assert powershell("(Get-Process sgpanel-server).Id") == process

        # Y si algo no deja cambiar el que hay, no se queda parado: arranca otra vez el de antes.
        with (folder / "sgpanel-server.exe").open("rb"):
            blocked = run_installer(release / PANEL, *arguments)
        assert blocked.returncode == 1 and "Sigue el de antes" in blocked.stdout, _output(blocked)
        assert _task(task) == f"{task}|SYSTEM|Running"
        assert _answers(f"https://127.0.0.1:{new_port}/login"), _log(folder)

        # Si el dueño quitó la regla, actualizar no vuelve a abrir el puerto. Y sin -TaskName vale la tarea que hay.
        powershell(f"Remove-NetFirewallRule -DisplayName '{rule}'")
        third = run_installer(release / PANEL, "-InstallDir", folder)
        assert third.returncode == 0, _output(third) + _log(folder)
        assert f"TCP {new_port}" in third.stdout
        assert powershell("@(Get-NetFirewallRule -DisplayName 'SimpleGroup Panel*' -ErrorAction SilentlyContinue).Count") == "0"
        assert _task(task) == f"{task}|SYSTEM|Running"
        assert powershell("@(Get-ScheduledTask -TaskName SimpleGroupPanel -ErrorAction SilentlyContinue).Count") == "0"
        assert _copies(config) == [copy]
    finally:
        run_installer(release / PANEL, "-InstallDir", folder, "-TaskName", task, "-Uninstall")


def _delete(folder: Path) -> None:
    for _ in range(20):  # el programa puede tardar en soltar sus ficheros
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            break
        time.sleep(0.5)


@pytest.fixture
def default_folder(release: Path) -> Iterator[Path]:
    """`C:\\SGPanel`, la carpeta de la guía. Al acabar se desinstala lo que haya y se borra."""
    folder = Path("C:/SGPanel")
    assert not folder.exists()
    yield folder
    run_installer(release / PANEL, "-Uninstall")
    _delete(folder)


#: Lo que cualquiera intentaría con un programa que arranca SYSTEM. Lo que crea, lo borra.
ATTACKS = {
    "cambiar el programa": "[IO.File]::Open($exe, 'Open', 'Write').Dispose()",
    "cambiarlo de nombre": '[IO.File]::Move($exe, "$exe.otro"); [IO.File]::Move("$exe.otro", $exe)',
    "ponerle una DLL al lado": '[IO.File]::WriteAllText("$dir\\prueba.dll", "x"); [IO.File]::Delete("$dir\\prueba.dll")',
    "crear una carpeta": '[void][IO.Directory]::CreateDirectory("$dir\\prueba"); [IO.Directory]::Delete("$dir\\prueba")',
    # Vuelve a poner los que hay: quien puede hacer eso, puede poner otros.
    "darse permisos": """
        $acl = [IO.Directory]::GetAccessControl($dir, 'Access')
        $acl.SetSecurityDescriptorSddlForm($acl.GetSecurityDescriptorSddlForm('Access'), 'Access')
        [IO.Directory]::SetAccessControl($dir, $acl)
    """,
}
LEAVE_A_DLL = {"dejar una DLL": '[IO.File]::WriteAllText("$dir\\otra.dll", "x")'}


def _as_account(sid: str, orders: dict[str, str], folder: Path, exe: str) -> dict[str, str]:
    """Cómo acaba cada orden sobre una carpeta de `C:\\` y su programa con una cuenta del sistema."""
    name = f"SGPanelPrueba-{uuid.uuid4().hex[:8]}"
    work = Path("C:/") / name
    work.mkdir()
    script, answer = work / "ordenes.ps1", work / "respuesta.txt"
    lines = "\n".join(
        f"try {{ {order}\n'{what}|hecho' }} catch {{ '{what}|' + $_.Exception.GetBaseException().GetType().Name }}"
        for what, order in orders.items()
    )
    script.write_text(
        f"$dir = '{folder}'; $exe = \"$dir\\{exe}\"\n& {{\n{lines}\n}} | Out-File -Encoding utf8 '{answer}.tmp'\n"
        f"Move-Item '{answer}.tmp' '{answer}'\n",
        encoding="utf-8-sig",
    )
    try:
        powershell(
            rf"""
            icacls '{work}' /grant '*{sid}:(OI)(CI)M' | Out-Null
            $action = New-ScheduledTaskAction -Execute powershell.exe -Argument '-NoProfile -ExecutionPolicy Bypass -File "{script}"'
            $principal = New-ScheduledTaskPrincipal -UserId '{sid}' -LogonType ServiceAccount -RunLevel Limited
            Register-ScheduledTask -TaskName {name} -Action $action -Principal $principal | Out-Null
            Start-ScheduledTask -TaskName {name}
            for ($i = 0; $i -lt 240 -and -not (Test-Path '{answer}'); $i++) {{ Start-Sleep -Milliseconds 250 }}
            Unregister-ScheduledTask -TaskName {name} -Confirm:$false
            """
        )
        return dict(line.split("|") for line in answer.read_text(encoding="utf-8-sig").splitlines())
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _as_local_service(
    orders: dict[str, str], folder: Path = Path("C:/SGPanel"), exe: str = "sgpanel-server.exe"
) -> dict[str, str]:
    """Con LocalService: no es administrador y está en cualquier Windows."""
    return _as_account("S-1-5-19", orders, folder, exe)


def _install_at_the_default_folder(source: Path, server: DayzServer, port: int | None = None) -> subprocess.CompletedProcess:
    return run_installer(
        source / PANEL, "-DayZDir", server.dir, "-ProfileDir", server.profiles, "-Port", port or _free_port(),
        "-PasswordFromStdin", stdin="una-contrasena-larga\n",
    )


def _assert_closed(folder: Path) -> None:
    assert _who_writes(folder) <= ADMINS
    done = _as_local_service({**ATTACKS, "leer las claves": '[IO.File]::OpenRead("$dir\\panel.toml").Dispose()'})
    assert set(done.values()) == {"UnauthorizedAccessException"}, done
    assert _as_local_service({"leer el programa": "[IO.File]::OpenRead($exe).Dispose()"}) == {"leer el programa": "hecho"}


@on_a_clean_machine
@pytest.mark.parametrize("unzipped_there", [False, True], ids=["nueva", "descomprimido-ahi"])
def test_only_administrators_can_change_what_system_starts(
    release: Path, server: DayzServer, default_folder: Path, unzipped_there: bool
):
    """Lo que cuelga de `C:\\` lo puede cambiar cualquiera, y siempre su dueño: el Explorador no lo crea como administrador."""
    source = release
    if unzipped_there:
        source = shutil.copytree(release, default_folder)
        powershell(f"icacls '{source}' /setowner \"*$([Security.Principal.WindowsIdentity]::GetCurrent().User)\" /T | Out-Null")
        assert not _who_writes(default_folder) <= ADMINS | ANYONE

    result = _install_at_the_default_folder(source, server)

    assert result.returncode == 0, _output(result) + _log(default_folder)  # sale con 0 solo si el panel contesta
    _assert_closed(default_folder)


@on_a_clean_machine
@pytest.mark.parametrize("folder_too", [False, True], ids=["un-fichero", "la-carpeta"])
def test_what_another_account_left_stops_the_installation(
    release: Path, server: DayzServer, default_folder: Path, folder_too: bool
):
    """SYSTEM podría cargar su DLL, y el dueño de la carpeta volver a abrirla."""
    left, names = LEAVE_A_DLL, [default_folder / "otra.dll"]
    if folder_too:
        left = {
            "crear la carpeta": '[void][IO.Directory]::CreateDirectory("$dir\\data")',
            "dejar un programa": "[IO.File]::WriteAllText($exe, 'x')",
            **left,
            **ATTACKS,
        }
        names = [default_folder, default_folder / "data", *names, default_folder / "sgpanel-server.exe"]
    else:
        default_folder.mkdir()
    done = _as_local_service(left)
    assert set(done.values()) == {"hecho"}, f"sin cerrar la carpeta, tendría que poder: {done}"
    before = tree_access(default_folder)

    result = _install_at_the_default_folder(release, server)

    assert result.returncode == 1 and f": {', '.join(map(str, names))}. Borra" in _output(result), _output(result)
    assert tree_access(default_folder) == before, "no tenía que tocar nada"
    assert powershell("@(Get-ScheduledTask -TaskName SimpleGroupPanel -ErrorAction SilentlyContinue).Count") == "0"

    # Lo que dice para lo de otro administrador también funciona.
    (command,) = re.findall('takeown /F "<ruta>" /A', _output(result))
    for name in names:
        powershell(f"{command.replace('<ruta>', str(name))} | Out-Null")
    result = _install_at_the_default_folder(release, server)
    assert result.returncode == 0, _output(result) + _log(default_folder)
    _assert_closed(default_folder)


@pytest.mark.parametrize(
    ("script", "data", "options"),
    [
        (PANEL, "data", ["-NoFirewall", "-NoTask"]),
        (PANEL, ".", ["-NoFirewall", "-NoTask"]),
        (AGENT, "data", ["-NoTask"]),
        pytest.param(PANEL, "data", ["-NoFirewall"], marks=on_a_clean_machine),
    ],
    ids=["actualizar", "con-los-datos-ahi-mismo", "el-agente", "registrar-la-tarea"],
)
def test_a_panel_in_the_folder_of_dayz_leaves_it_open(
    release: Path, server: DayzServer, script: str, data: str, options: list[str]
):
    """El servidor no podría guardar la partida. Dónde está, lo dice `panel.toml`. Las claves de dentro sí se cierran."""
    config = _full_agent_config(server) if script == AGENT else _local_config(server)
    config = config.replace('data_dir = "data"', f'data_dir = "{data}"')
    _installed(server.dir, config, token=TOKEN if script == AGENT else None)
    powershell(f"icacls '{server.dir}' /grant '*S-1-5-11:(OI)(CI)M' | Out-Null")
    before, no_task = tree_access(server.dir), "-NoTask" in options

    try:
        result = run_installer(release / script, *options, "-InstallDir", server.dir)
    finally:
        if not no_task:  # no tenía que registrar la tarea, pero si falla, que no se quede
            run_installer(release / script, "-InstallDir", server.dir, "-Uninstall")

    output, after = _output(result), tree_access(server.dir)
    assert result.returncode == (0 if no_task else 1), output
    assert ("No cierres esa carpeta" if no_task else "Elige con -InstallDir una solo para el panel") in output
    assert ("Pon data_dir en una solo para eso" in output) is (data == ".")
    secrets = ["panel.toml*", *(["agent.token*"] if script == AGENT else []), *(["data"] if data != "." else [])] if no_task else []
    assert [order.split('"')[1] for order in _orders(output)] == [rf"{server.dir}\{name}" for name in secrets for _ in range(2)], output
    assert {path: after[path] for path in before} == before


def _panel_processes() -> dict[str, str]:
    """El número de cada proceso del panel y la cuenta con la que corre."""
    lines = powershell(
        "Get-CimInstance Win32_Process -Filter \"Name = 'sgpanel-server.exe'\" | ForEach-Object {"
        " \"$($_.ProcessId)|\" + (Invoke-CimMethod -InputObject $_ -MethodName GetOwner).User }"
    )
    return dict(line.split("|") for line in lines.splitlines())


@pytest.fixture
def no_service_account() -> Iterator[None]:
    """Una máquina sin la cuenta de la guía. Al acabar se borra."""
    remove = "Get-LocalUser | Where-Object Name -eq svc-sgpanel | Remove-LocalUser"
    powershell(remove)
    yield
    powershell(remove)


@on_a_clean_machine
def test_the_script_of_the_guide_moves_the_panel_to_an_account_without_privileges(
    release: Path, server: DayzServer, tmp_path: Path, no_service_account: None, default_folder: Path
):
    """Crea la cuenta y la tarea, y el panel contesta con ella. Si Windows no deja registrarla, sigue el de antes."""
    port = _free_port()
    installed = _install_at_the_default_folder(release, server, port)
    assert installed.returncode == 0, _output(installed) + _log(default_folder)

    def script(*arguments: object) -> subprocess.CompletedProcess:
        return run_installer(
            default_folder / "v3-deploy" / "New-PanelServiceAccount.ps1",
            "-ProfileDir", server.profiles, "-PlayersDb", server.players_db, *arguments,
        )

    def assert_running_as(account: str) -> None:
        assert _answers(f"https://127.0.0.1:{port}/login"), _log(default_folder)
        assert set(_panel_processes().values()) == {account}
        assert _task("SimpleGroupPanel") == f"SimpleGroupPanel|{account}|Running"

    def refused(account: str) -> None:
        """Con la cuenta deshabilitada la tarea no se puede registrar. El panel de antes ni se para."""
        powershell("Disable-LocalUser svc-sgpanel")
        before = _panel_processes()
        result = script()
        assert result.returncode == 1 and "Hecho" not in result.stdout, _output(result)
        assert _panel_processes() == before
        assert_running_as(account)
        powershell("Enable-LocalUser svc-sgpanel")

    def accepted() -> None:
        before = _panel_processes()
        result = script()
        assert result.returncode == 0, _output(result) + _log(default_folder)
        assert_running_as("svc-sgpanel")
        assert _panel_processes() != before, "sigue en marcha el de antes"

    assert script("-NoTask").returncode == 0
    refused("SYSTEM")
    powershell("Remove-LocalUser svc-sgpanel")
    accepted()
    accepted()
    # Una tarea registrada a mano sin guardar la contraseña (S4U): al pararla, el panel sigue vivo y ocupa el puerto.
    powershell(
        """
        Set-LocalUser svc-sgpanel -Password (ConvertTo-SecureString $env:SECRET -AsPlainText -Force)
        Stop-ScheduledTask SimpleGroupPanel
        while ((Get-ScheduledTask SimpleGroupPanel).State -eq 'Running') { Start-Sleep -Milliseconds 250 }
        # El panel tarda algo más en cerrarse. Mientras tenga abierto panel.log, la tarea nueva no arranca.
        while (Get-Process sgpanel-server -ErrorAction SilentlyContinue) { Start-Sleep -Milliseconds 250 }
        $service = New-Object -ComObject Schedule.Service; $service.Connect()
        $tasks = $service.GetFolder('\\')
        $xml = $tasks.GetTask('SimpleGroupPanel').Xml.Replace('>Password<', '>S4U<')
        [void]$tasks.RegisterTask('SimpleGroupPanel', $xml, 6, 'svc-sgpanel', $env:SECRET, 2)
        Start-ScheduledTask SimpleGroupPanel
        """,
        SECRET=f"aA1!{uuid.uuid4()}",
    )
    kind = "(Get-ScheduledTask SimpleGroupPanel).Principal | ForEach-Object { \"$($_.LogonType)|$($_.RunLevel)\" }"
    assert powershell(kind) == "S4U|Limited"
    assert_running_as("svc-sgpanel")
    accepted()

    # Sin privilegios, sin ningún grupo y sin poder abrir una sesión.
    assert powershell(kind) == "Password|Limited"
    sid = powershell("(Get-LocalUser svc-sgpanel).SID.Value")
    policy = tmp_path / "derechos.inf"
    groups = powershell(
        f"secedit /export /areas USER_RIGHTS /cfg '{policy}' | Out-Null;"
        "(Get-LocalGroup | Where-Object {"
        f" Get-LocalGroupMember $_ -ErrorAction SilentlyContinue | Where-Object {{ $_.SID.Value -eq '{sid}' }} }}).Name"
    )
    assert groups == ""
    rights = policy.read_text(encoding="utf-16").splitlines()
    assert {line.split(" = ")[0] for line in rights if sid in line or "svc-sgpanel" in line} == {
        "SeBatchLogonRight", "SeDenyInteractiveLogonRight", "SeDenyRemoteInteractiveLogonRight",
    }
    assert _who_writes(default_folder, outside=default_folder / "data") <= ADMINS


def _run_the_service_account_script(folder: Path, *arguments: object) -> None:
    result = run_installer(DEPLOY / "New-PanelServiceAccount.ps1", "-InstallDir", folder, *arguments)
    assert result.returncode == 0, _output(result) + _log(folder)


@on_a_clean_machine
def test_the_guide_mounts_a_central_on_a_clean_machine(release: Path, default_folder: Path):
    """Las órdenes del apartado 1, tal cual y en su orden. Sin Caddy ni dominio, así que solo responde dentro de la máquina."""
    folder, steps = default_folder, _central_steps()
    create, copy = _commands(steps["1.3"])
    (check,), (mount, answers) = _commands(steps["1.5"]), _commands(steps["1.6"])

    powershell(create)
    powershell(f"Set-Location -LiteralPath '{release}'; {copy}")
    (folder / "panel.toml").write_text(_central_of_the_guide(), encoding="utf-8")
    powershell(f"{check}; exit $LASTEXITCODE")
    mounted = powershell(f"{mount}; exit $LASTEXITCODE")

    assert "Hecho." in mounted and mounted.count("AVISO: Sin -") == 2, mounted
    assert _answers("http://127.0.0.1:8443/login"), _log(folder)
    assert powershell(answers.splitlines()[0]) == "200"
    name, account, state = _task("SimpleGroupPanel").split("|")
    assert account.endswith("svc-sgpanel") and state == "Running"
    assert _who_writes(folder, outside=folder / "data") <= ADMINS


#: Las claves de un panel. Con el panel en marcha, `panel.db` está abierta para escribir.
SECRETS = {
    f"leer {name}": f"[IO.File]::Open(\"$dir\\{name}\", 'Open', 'Read', 'ReadWrite, Delete').Dispose()"
    for name in ("panel.toml", r"data\panel.db")
}
SECRETS["leer las copias"] = '[IO.Directory]::GetFiles($dir, "panel.toml.*.bak") | ForEach-Object { [IO.File]::OpenRead($_).Dispose() }'


@on_a_clean_machine
@pytest.mark.parametrize("how", ["guia-de-antes", "guia-de-ahora", "otra-cuenta"])
def test_install_cmd_updates_a_central_without_asking_and_keeps_its_account(release: Path, default_folder: Path, how: str):
    """Con las carpetas y la tarea de la guía: `C:\\SGPanel`, cuenta sin privilegios y Caddy delante.

    O con otra cuenta a la que nadie dio permisos: escribe en `data` porque en `C:\\` lo puede hacer cualquiera. Las dos
    siguen funcionando al cerrar la carpeta y las claves con las órdenes que da el instalador. Con la guía de ahora ya
    nacen cerradas.
    """
    folder, by_hand = default_folder, how == "otra-cuenta"
    if how == "guia-de-ahora":
        (create,) = [block for block in _guide_blocks(DEPLOY / "DEPLOY.md") if block.startswith(rf"New-Item -ItemType Directory {folder} ")]
        powershell(create)
    assert subprocess.run(["net", "session"], capture_output=True).returncode == 0, "install.cmd pediría permisos"
    port = _free_port()
    login = f"http://127.0.0.1:{port}/login"
    config = _installed(folder, _central_config(port))
    if by_hand:  # así lo dejaba un instalador de antes: no hereda, y la otra cuenta lo lee porque lo pueden leer todos
        set_access({config: "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;BU)"})
    before = config.read_bytes()
    (folder / "data" / "panel.db").unlink()
    exe, log = folder / "sgpanel-server.exe", folder / "data" / "panel.log"
    exe.write_bytes((release / "sgpanel-server.exe").read_bytes())

    def install_cmd() -> subprocess.CompletedProcess:
        return subprocess.run(
            ["cmd.exe", "/c", str(release / "install.cmd")],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=300.0,
            # Con el PSModulePath del CI, que viene de PowerShell 7: como quien lance install.cmd desde allí.
            env=installer_env(PSModulePath=os.environ["PSModulePath"]),
        )

    try:
        if by_hand:
            powershell(
                rf"""
                $command = '/c ""{exe}" --config "{config}" >> "{log}" 2>&1"'
                $action = New-ScheduledTaskAction -Execute cmd.exe -Argument $command -WorkingDirectory '{folder}'
                $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
                Register-ScheduledTask -TaskName SimpleGroupPanel -Action $action -Principal $principal | Out-Null
                Start-ScheduledTask -TaskName SimpleGroupPanel
                """
            )
        else:
            _run_the_service_account_script(folder)
        assert _answers(login), _log(folder)
        account = _task("SimpleGroupPanel").split("|")[1]
        assert account != "SYSTEM"

        # Un usuario cualquiera: ni es administrador ni es la cuenta del panel.
        anyone = "S-1-5-20" if by_hand else "S-1-5-19"
        is_open = how != "guia-de-ahora"
        done = _as_account(anyone, {**SECRETS, **LEAVE_A_DLL}, folder, exe.name)
        assert ("hecho" in done.values(), set(done.values()) == {"hecho"}) == (is_open, is_open), done

        # La guía dice de pararlo antes, pero tampoco pasa nada si sigue en marcha.
        for stopped in (False, True) if is_open else (False,):
            process = powershell("(Get-Process sgpanel-server).Id")
            if stopped:
                powershell("Stop-ScheduledTask -TaskName SimpleGroupPanel")
            result = install_cmd()
            assert result.returncode == 0, _output(result) + _log(folder)
            assert "-DayZDir" not in result.stdout, "no debe preguntar ni pasar nada"
            assert config.read_bytes() == before
            assert [copy.read_bytes() for copy in _copies(config)] == [before]
            assert _task("SimpleGroupPanel") == f"SimpleGroupPanel|{account}|Running"
            assert _answers(login), _log(folder)
            assert powershell("(Get-Process sgpanel-server).Id") != process, "sigue en marcha el programa de antes"

            # La primera vez la carpeta está abierta y otra cuenta ha dejado algo. Se hace lo que dice, y así arranca y
            # se actualiza la segunda. Cinco órdenes son para la carpeta, y dos para data. Para panel.toml, otras dos, o una
            # si no lo heredaba.
            orders, foreign = _orders(result.stdout), re.findall(r": (C:\\.*?)\. Borra", result.stdout)
            expected = (8 if by_hand else 9, [rf"{folder}\otra.dll"]) if is_open and not stopped else (0, [])
            assert (len(orders), foreign) == expected, _output(result)
            for order in orders:
                powershell(order)
            done = _as_account(anyone, SECRETS, folder, exe.name)
            assert "hecho" not in done.values(), done
            (folder / "otra.dll").unlink(missing_ok=True)
            if stopped and not by_hand:
                _run_the_service_account_script(folder, "-NoTask")  # el script de la guía se puede repetir después
            assert _who_writes(folder, outside=folder / "data") <= ADMINS
        if by_hand:
            # Sin la tarea se registra otra. Los datos siguen siendo de la cuenta de antes, y no estorban.
            powershell("Stop-ScheduledTask SimpleGroupPanel; Unregister-ScheduledTask SimpleGroupPanel -Confirm:$false")
            assert not _who_writes(folder / "data") <= ADMINS
            powershell(f"icacls '{folder}\\data' /reset")  # abierta otra vez: ahora la cierra el instalador, sin pedir nada
            result = install_cmd()
            assert result.returncode == 0 and _answers(login), _output(result) + _log(folder)
            assert not _orders(result.stdout), _output(result)
            assert _task("SimpleGroupPanel") == "SimpleGroupPanel|SYSTEM|Running"
            assert all(accounts(path) == {"SY", "BA"} for path in (config, *_copies(config), folder / "data")), "ahí hay claves"
        # Solo escucha en loopback: el puerto no se abre.
        assert powershell("@(Get-NetFirewallRule -DisplayName 'SimpleGroup Panel*' -ErrorAction SilentlyContinue).Count") == "0"
    finally:
        run_installer(release / PANEL, "-Uninstall")


@on_a_clean_machine
def test_a_running_agent_keeps_its_config_and_its_task(release: Path, server: DayzServer, tmp_path: Path):
    folder = tmp_path / "SGPanel-Agent-nexo-1"
    config = folder / "panel.toml"
    task = f"SGPanelPrueba-{uuid.uuid4().hex[:8]}"
    arguments = (
        "-InstallDir", folder, "-ServerId", "nexo-1", "-CentralUrl", f"http://127.0.0.1:{_free_port()}",
        "-DayZDir", server.dir, "-ProfileDir", server.profiles,
    )
    try:
        first = run_installer(release / AGENT, *arguments, "-TaskName", task)
        assert first.returncode == 0, _output(first) + _log(folder)
        edited = config.read_bytes().replace(b"publish_seconds = 5", b"publish_seconds = 12")
        config.write_bytes(edited)

        again = run_installer(release / AGENT, *arguments)

        assert again.returncode == 0, _output(again) + _log(folder)
        assert config.read_bytes() == edited
        (copy,) = _copies(config)
        assert copy.read_bytes() == edited
        assert "/healthz: ok=True" in again.stdout
        assert all(accounts(path) == {"SY", "BA"} for path in (folder, copy, config, folder / "agent.token"))
        # Sin -TaskName no aparece una segunda tarea para el mismo agente, ni al escribir panel.toml de nuevo.
        tasks = "Get-ScheduledTask | Where-Object { $_.Actions.Arguments -like '*SGPanel-Agent-nexo-1*' } | ForEach-Object TaskName"
        assert powershell(tasks) == task
        rewritten = run_installer(release / AGENT, *arguments, "-RewriteConfig")
        assert rewritten.returncode == 0, _output(rewritten) + _log(folder)
        assert b"publish_seconds = 12" not in config.read_bytes()
        assert powershell(tasks) == task and _task(task) == f"{task}|SYSTEM|Running"
    finally:
        run_installer(release / AGENT, "-InstallDir", folder, "-TaskName", task, "-Uninstall")


#: La carpeta del agente es privada: dentro están su token y la clave de RCon.
AGENT_ATTACKS = {
    **ATTACKS,
    "leer el programa": "[IO.File]::OpenRead($exe).Dispose()",
    "ver lo que hay": "[void][IO.Directory]::GetFileSystemEntries($dir)",
}


#: Cualquiera puede crear una carpeta en `C:\\` antes que el administrador, y quedarse con ella y con el programa.
TAKE_THE_FOLDER = {
    "crear la carpeta": """
        [void][IO.Directory]::CreateDirectory($dir)
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $acl.SetSecurityDescriptorSddlForm('D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;LS)', 'Access')
        [IO.Directory]::SetAccessControl($dir, $acl)
    """,
    "dejar un programa": """
        [IO.File]::WriteAllText($exe, 'x')
        $acl = New-Object Security.AccessControl.FileSecurity
        $acl.SetSecurityDescriptorSddlForm('D:(A;;FA;;;LS)', 'Access')
        [IO.File]::SetAccessControl($exe, $acl)
    """,
}


def _assert_open(folder: Path, orders: dict[str, str], exe: str = "sgpanel-server.exe", owner: bool = False) -> None:
    """Sin cerrar una carpeta de `C:\\`, cualquier cuenta puede con todo menos con sus permisos, que son del dueño."""
    done = _as_local_service(orders, folder, exe)
    assert {what for what, how in done.items() if how != "hecho"} == (set() if owner else {"darse permisos"}), done


def _assert_private(folder: Path) -> None:
    assert _who_writes(folder) <= ADMINS
    done = _as_local_service({**AGENT_ATTACKS, "leer el token": '[IO.File]::OpenRead("$dir\\agent.token").Dispose()'}, folder)
    assert "hecho" not in done.values() and done["leer el token"] == "UnauthorizedAccessException", done


@on_a_clean_machine
def test_only_administrators_can_open_the_folder_of_a_new_agent(release: Path, server: DayzServer):
    """Lo arranca SYSTEM. Si otra cuenta dejó algo dentro, la instalación se para sin tocar nada."""
    folder, outside = Path("C:/SGPanel-Agent-nexo-1"), Path("C:/SGPanelPrueba-claves")
    assert not folder.exists() and not outside.exists()

    def install() -> subprocess.CompletedProcess:
        return run_installer(
            release / AGENT, "-ServerId", "nexo-1", "-CentralUrl", f"http://127.0.0.1:{_free_port()}",
            "-DayZDir", server.dir, "-ProfileDir", server.profiles,
        )

    def uninstall() -> None:
        run_installer(release / AGENT, "-ServerId", "nexo-1", "-Uninstall")

    try:
        folder.mkdir()
        left = {"dejar un programa": "[IO.File]::WriteAllText($exe, 'x')", **LEAVE_A_DLL, **AGENT_ATTACKS}
        _assert_open(folder, left)
        before = tree_access(folder)

        stopped = install()

        names = [folder / "otra.dll", folder / "sgpanel-server.exe"]
        assert stopped.returncode == 1 and f": {', '.join(map(str, names))}. Borra" in _output(stopped), _output(stopped)
        assert tree_access(folder) == before, "no tenía que tocar nada"
        assert powershell("@(Get-ScheduledTask -TaskName SimpleGroupPanel-Agent-* -ErrorAction SilentlyContinue).Count") == "0"

        for name in names:
            name.unlink()
        result = install()
        assert result.returncode == 0 and "/healthz: ok=True" in result.stdout, _output(result) + _log(folder)
        _assert_private(folder)

        # Sin la tarea se registra otra, y las claves de dentro las cierra el instalador. Las de otra carpeta, no: da las órdenes.
        uninstall()
        outside.mkdir()
        token, config = outside / "agent.token", folder / "panel.toml"
        token.write_bytes((folder / "agent.token").read_bytes())
        config.write_bytes(config.read_bytes().replace(b'"agent.token"', f"'{token}'".encode()))
        powershell(f"icacls '{folder}\\data' /grant '*S-1-5-32-545:(OI)(CI)RX'")
        for orders in ([f'icacls "{token}*" /inheritance:d', f'icacls "{token}*" /remove:g '], []):
            result = run_installer(release / AGENT, "-ServerId", "nexo-1")
            assert result.returncode == 0 and "/healthz: ok=True" in result.stdout, _output(result) + _log(folder)
            given = _orders(result.stdout)
            assert len(given) == len(orders) and all(map(str.startswith, given, orders)), _output(result)
            for order in given:
                powershell(order)
        assert all(accounts(path) == {"SY", "BA"} for path in (token, folder / "data"))
    finally:
        uninstall()
        _delete(folder)
        _delete(outside)


@on_a_clean_machine
@pytest.mark.parametrize("stranger", [False, True], ids=["del-administrador", "de-otra-cuenta"])
def test_an_agent_mounted_by_hand_is_closed_with_the_orders_it_gets(release: Path, server: DayzServer, stranger: bool):
    """Así la dejaba la guía: abierta, y con la tarea de SYSTEM. Se actualiza y se cierra sin pararlo."""
    folder, task = Path("C:/SGPanel-Agent"), "SimpleGroupPanel-Agent"
    exe = folder / "sgpanel-server.exe"
    assert not folder.exists()
    config = _agent_config(server).replace("https://panel.example.duckdns.org", f"http://127.0.0.1:{_free_port()}")
    try:
        if stranger:
            assert set(_as_local_service(TAKE_THE_FOLDER, folder).values()) == {"hecho"}
        _installed(folder, config, token=TOKEN)
        (folder / "data" / "panel.db").unlink()
        exe.write_bytes((release / exe.name).read_bytes())
        powershell(f"icacls '{folder}\\agent.token' /grant '*S-1-5-32-545:R' | Out-Null")
        _assert_open(folder, AGENT_ATTACKS, owner=stranger)
        guide = (ROOT / "docs" / "INSTALAR-2.0.md").read_text(encoding="utf-8")
        powershell(guide.split("#### Arrancarlo con Windows")[1].split("```powershell")[1].split("```")[0])

        for first in (True, False):
            result = run_installer(release / AGENT, "-InstallDir", folder)
            assert result.returncode == 0 and "/healthz: ok=True" in result.stdout, _output(result) + _log(folder)
            assert _task(task) == f"{task}|SYSTEM|Running"
            orders, found = _orders(result.stdout), re.search(r": (C:\\.*?)\. Borra", result.stdout)
            foreign = found[1].split(", ") if found else []
            # Una es para el token y cuatro para la carpeta. Si el programa era de otra cuenta, otra le quita su permiso.
            theirs = [str(folder), str(exe)] if first and stranger else []
            assert (len(orders), foreign) == (5 + stranger if first else 0, theirs), _output(result)
            for order in orders:
                powershell(order)
            _assert_private(folder)
    finally:
        run_installer(release / AGENT, "-InstallDir", folder, "-TaskName", task, "-Uninstall")
        _delete(folder)


#: Con la carpeta del programa cerrada, otra cuenta la quita de en medio para poner otra. Aquí la devuelve.
ASIDE = {
    "apartar la del programa": '[IO.Directory]::Move($dir, "$dir-otra"); [IO.Directory]::Move("$dir-otra", $dir)',
    "apartar la de encima": """
        $above = [IO.Path]::GetDirectoryName($dir)
        [IO.Directory]::Move($above, "$above-otra"); [IO.Directory]::Move("$above-otra", $above)
    """,
}


def _install_at(folder: Path, release: Path, server: DayzServer, script: str, task: str) -> subprocess.CompletedProcess:
    own = ["-Port", _free_port(), "-NoFirewall", "-PasswordFromStdin"]
    if script == AGENT:
        own = ["-ServerId", "nexo-1", "-CentralUrl", f"http://127.0.0.1:{_free_port()}"]
    return run_installer(
        release / script, "-InstallDir", folder, "-TaskName", task, "-DayZDir", server.dir, "-ProfileDir", server.profiles, *own,
        stdin="una-contrasena-larga\n",
    )


def _stop(task: str) -> None:
    running = "Get-Process sgpanel-server -ErrorAction SilentlyContinue"
    powershell(f"Stop-ScheduledTask {task}; while ({running}) {{ Start-Sleep -Milliseconds 250 }}")


def _crash() -> None:
    """Como si se cayera. Empaquetado son dos procesos, y se cierran los dos."""
    powershell("Get-Process sgpanel-server | Stop-Process -Force")


def _restart(task: str) -> None:
    """La línea de la guía para reiniciarlo. Acaba cuando el de antes ya se ha cerrado."""
    old = ",".join(_panel_processes())
    powershell(
        f"Stop-ScheduledTask {task}; Start-ScheduledTask {task};"
        f" while (Get-Process -Id {old} -ErrorAction SilentlyContinue) {{ Start-Sleep -Milliseconds 250 }}"
    )


def _left_of_the_task() -> str:
    """Lo que podría arrancar otra vez el programa después de parar la tarea: el bucle de cmd.exe y su espera."""
    return powershell(
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'cmd.exe', 'ping.exe' -and"
        " $_.CommandLine -match 'sgpanel-server|-n 6 127' } | ForEach-Object CommandLine"
    )


def _unpacked() -> set[Path]:
    """Donde se descomprime el programa empaquetado cuando lo arranca SYSTEM. Al cerrarse borra su carpeta, si no lo cortan."""
    return {folder for temp in ("Temp", "SystemTemp") for folder in Path("C:/Windows", temp).glob("_MEI*")}


def _without_the_command(task: str) -> str:
    return re.sub("(?s)<Arguments>.*?</Arguments>", "", powershell(f"Export-ScheduledTask -TaskName '{task}'"))


@on_a_clean_machine
@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_a_program_that_dies_comes_back_unless_its_task_was_stopped(release: Path, server: DayzServer, tmp_path: Path, script: str):
    """También con la tarea de un instalador de antes, que no lo arrancaba otra vez: al actualizar se le cambia la orden y nada más."""
    folder, task = tmp_path / "SGPanel", f"SGPanelPrueba-{uuid.uuid4().hex[:8]}"
    arguments = f"(Get-ScheduledTask '{task}').Actions[0].Arguments"
    others = _unpacked()
    try:
        first = _install_at(folder, release, server, script, task)
        assert first.returncode == 0, _output(first) + _log(folder)
        port = re.search(r"(?m)^port = (\d+)", (folder / "panel.toml").read_text(encoding="utf-8"))[1]
        url = f"https://127.0.0.1:{port}/login" if script == PANEL else f"http://127.0.0.1:{port}/healthz"
        now = powershell(arguments)
        before = f'/c "{now.split("@(")[1].split(" & ")[0]}"'
        change = "$task.Actions[0].Arguments = $env:BEFORE; [void]($task | Set-ScheduledTask)"
        powershell(f"$task = Get-ScheduledTask '{task}'; {change}", BEFORE=before)
        rest = _without_the_command(task)

        updated = run_installer(release / script, "-InstallDir", folder)

        assert updated.returncode == 0 and "AVISO: Si el programa" not in updated.stdout, _output(updated) + _log(folder)
        assert powershell(arguments) == now and _without_the_command(task) == rest
        # Solo la del que está en marcha: el de antes ha borrado la suya.
        assert len(_unpacked() - others) == int("SGPANEL_TEST_EXE" in os.environ)
        _crash()
        assert _answers(url), _log(folder)
        # Mientras el de antes se cierra, el log está ocupado y el nuevo no puede arrancar: se quedaba parado.
        _restart(task)
        assert _answers(url), _log(folder)
        _stop(task)
        time.sleep(12)
        assert not _left_of_the_task() and not _panel_processes() and _task(task) == f"{task}|SYSTEM|Ready"
    finally:
        run_installer(release / script, "-InstallDir", folder, "-TaskName", task, "-Uninstall")


@on_a_clean_machine
def test_the_task_of_the_service_account_is_registered_again_with_the_order_it_gets(
    release: Path, server: DayzServer, no_service_account: None, default_folder: Path
):
    """Guarda una contraseña que no sabe nadie, y sin ella Windows no deja cambiarla. Mientras tanto, el panel sigue en marcha."""
    port = _free_port()
    assert _install_at_the_default_folder(release, server, port).returncode == 0, _log(default_folder)
    _run_the_service_account_script(default_folder, "-ProfileDir", server.profiles, "-PlayersDb", server.players_db)
    arguments = "(Get-ScheduledTask SimpleGroupPanel).Actions[0].Arguments"
    now = powershell(arguments)
    before = f'/c "{now.split("@(")[1].split(" & ")[0]}"'
    powershell(
        """
        Set-LocalUser svc-sgpanel -Password (ConvertTo-SecureString $env:SECRET -AsPlainText -Force)
        $service = New-Object -ComObject Schedule.Service; $service.Connect()
        $tasks = $service.GetFolder('\\')
        $task = $tasks.GetTask('SimpleGroupPanel').Definition
        $task.Actions.Item(1).Arguments = $env:BEFORE
        [void]$tasks.RegisterTaskDefinition('SimpleGroupPanel', $task, 6, 'svc-sgpanel', $env:SECRET, 1)
        """,
        SECRET=f"aA1!{uuid.uuid4()}", BEFORE=before,
    )

    updated = run_installer(release / PANEL, "-InstallDir", default_folder)

    assert updated.returncode == 0 and "AVISO: Si el programa se cae" in updated.stdout, _output(updated) + _log(default_folder)
    assert powershell(arguments) == before
    (order,) = re.findall(r"^  (powershell .*New-PanelServiceAccount.*)$", updated.stdout, re.MULTILINE)
    done = subprocess.run(order, shell=True, capture_output=True, text=True, errors="replace", timeout=180.0, env=installer_env())
    assert done.returncode == 0, done.stdout + done.stderr + _log(default_folder)
    assert powershell(arguments) == now and _task("SimpleGroupPanel") == "SimpleGroupPanel|svc-sgpanel|Running"
    assert _answers(f"https://127.0.0.1:{port}/login"), _log(default_folder)
    _crash()
    assert _answers(f"https://127.0.0.1:{port}/login"), _log(default_folder)
    assert set(_panel_processes().values()) == {"svc-sgpanel"}
    again = run_installer(release / PANEL, "-InstallDir", default_folder)
    assert again.returncode == 0 and "AVISO: Si el programa" not in again.stdout, _output(again)


@on_a_clean_machine
@pytest.mark.parametrize("script", [PANEL, AGENT])
def test_another_account_moves_the_folder_above_until_its_orders_are_followed(release: Path, server: DayzServer, script: str):
    """`C:\\Datos`, creada sin más. Las órdenes no la cierran: las demás cuentas siguen trabajando en ella."""
    above, task = Path("C:/SGPanelPrueba-Datos"), f"SGPanelPrueba-{uuid.uuid4().hex[:8]}"
    folder, game = above / "SGPanel", above / "DayZServer"
    assert not above.exists()
    game.mkdir(parents=True)
    (game / "players.db").write_bytes(b"la partida")
    blocked = dict.fromkeys(ASIDE, "IOException")
    try:
        result = _install_at(folder, release, server, script, task)
        orders = _orders(result.stdout)
        assert result.returncode == 0 and orders == _keep_in_place(above), _output(result) + _log(folder)

        assert _as_local_service(ASIDE, folder) == blocked, "con el programa en marcha, Windows no deja"
        _stop(task)
        assert _as_local_service(ASIDE, folder) == {**blocked, "apartar la de encima": "hecho"}

        for order in orders:
            powershell(order)
        others = {
            "guardar la partida": f"[IO.File]::Delete('{game}\\players.db'); [IO.File]::WriteAllText('{game}\\players.db', 'x')",
            "apartar otra carpeta": f"[IO.Directory]::Move('{game}', '{game}-otra'); [IO.Directory]::Move('{game}-otra', '{game}')",
        }
        assert _as_local_service({**ASIDE, **others}, folder) == {**blocked, **dict.fromkeys(others, "hecho")}
        result = run_installer(release / script, "-InstallDir", folder)
        assert result.returncode == 0 and not _orders(result.stdout), _output(result) + _log(folder)
    finally:
        run_installer(release / script, "-InstallDir", folder, "-TaskName", task, "-Uninstall")
        _delete(above)
    assert not above.exists(), "un administrador la tiene que poder borrar"


@pytest.fixture
def data_disk(tmp_path: Path, disk_letter: str) -> Iterator[Path]:
    """Un disco de datos recién formateado, en un fichero. Al acabar se quita."""
    image, script = Path("C:/SGPanelPrueba.vhdx"), tmp_path / "diskpart.txt"

    def diskpart(*orders: str) -> None:
        script.write_text("\n".join(orders), encoding="ascii")
        done = subprocess.run(["diskpart", "/s", str(script)], capture_output=True, text=True, errors="replace", timeout=120.0)
        assert done.returncode == 0, done.stdout

    diskpart(
        f"create vdisk file={image} maximum=1000 type=expandable", "attach vdisk", "create partition primary",
        "format fs=ntfs quick", f"assign letter={disk_letter}",
    )
    try:
        powershell(f"Format-Volume -DriveLetter {disk_letter} -FileSystem NTFS -Confirm:$false | Out-Null")
        yield Path(f"{disk_letter}:/")
    finally:
        diskpart(f"select vdisk file={image}", "detach vdisk")
        image.unlink()


@on_a_clean_machine
def test_a_data_disk_gets_orders_only_if_anyone_can_change_its_root(release: Path, server: DayzServer, data_disk: Path):
    """`D:\\SGPanel` no da un aviso falso, y ahí nadie aparta la carpeta. Con el disco abierto a todos, sí."""
    folder, task = data_disk / "SGPanel", f"SGPanelPrueba-{uuid.uuid4().hex[:8]}"
    aside = {"apartarla": ASIDE["apartar la del programa"]}
    owner = f"[IO.Directory]::GetAccessControl('{data_disk}').GetOwner([Security.Principal.SecurityIdentifier]).Value"
    assert powershell(owner) == "S-1-5-20", "la raíz de un disco recién formateado es del servicio de red"
    ours = "(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)"
    try:
        result = _install_at(folder, release, server, PANEL, task)
        assert result.returncode == 0 and not _orders(result.stdout), _output(result) + _log(folder)
        _stop(task)
        assert _as_local_service(aside, folder) == {"apartarla": "IOException"}

        # En otros discos cualquiera puede borrar la raíz, pero una raíz no se mueve.
        for anyone, orders in (("(A;OICIIO;SDGXGWGR;;;AU)(A;;0x1301bf;;;AU)", []), ("(A;OICI;FA;;;WD)", _keep_in_place(data_disk))):
            set_access({data_disk: f"D:P{anyone}{ours}"})
            result = run_installer(release / PANEL, "-InstallDir", folder)
            assert result.returncode == 0 and _orders(result.stdout) == orders, _output(result) + _log(folder)
            _stop(task)
            assert _as_local_service(aside, folder) == {"apartarla": "hecho" if orders else "IOException"}
            for order in orders:
                powershell(order)
        assert _as_local_service(aside, folder) == {"apartarla": "IOException"}
    finally:
        run_installer(release / PANEL, "-InstallDir", folder, "-TaskName", task, "-Uninstall")
        _delete(folder)


@on_a_clean_machine
@pytest.mark.parametrize("installed", [False, True], ids=["nueva", "ya-instalado"])
def test_only_administrators_can_change_what_caddy_starts(installed: bool):
    """Las órdenes de la guía en `C:\\Caddy`. SYSTEM, que es quien arranca Caddy, sigue escribiendo en `logs`."""
    folder, exe = Path("C:/Caddy"), Path("C:/Caddy/caddy.exe")
    folders = [folder, Path("C:/Caddy-nueva"), Path("C:/Caddy-antes")]
    assert not any(path.exists() for path in folders)
    create, replace = _caddy_guide()
    try:
        if installed:
            assert set(_as_local_service(TAKE_THE_FOLDER, folder, exe.name).values()) == {"hecho"}
            for name in ("caddy.exe", "Caddyfile"):
                (folder / name).write_bytes(b"caddy")
            (folder / "logs").mkdir()
            _assert_open(folder, ATTACKS, exe.name, owner=True)
        powershell(replace if installed else create)
        if not installed:
            exe.write_bytes(b"caddy")

        assert _who_writes(folder) <= ADMINS
        assert "hecho" not in _as_local_service(ATTACKS, folder, exe.name).values()
        log = {"escribir en logs": "[IO.File]::WriteAllText(\"$dir\\logs\\access.log\", 'x')"}
        assert _as_account("S-1-5-18", log, folder, exe.name) == {"escribir en logs": "hecho"}
    finally:
        for path in folders:
            _delete(path)
