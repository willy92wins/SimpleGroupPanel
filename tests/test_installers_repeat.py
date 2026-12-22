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
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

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
    shared_functions,
    toml,
    unzipped_release,
)

pytestmark = needs_powershell

PANEL = "install-windows.ps1"
AGENT = "install-agent.ps1"
#: Vale como hash para `check-config`; estas pruebas no inician sesión.
PASSWORD_HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdC1kZS1wcnVlYmE$aGFzaC1kZS1wcnVlYmE"
OLD_EXE = b"el exe de la version anterior"
TOKEN = "token-de-prueba-" + "0123456789abcdef" * 2


@pytest.fixture(scope="session")
def release(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return unzipped_release(tmp_path_factory.mktemp("zip") / "SGPanel-Server")


@pytest.fixture
def server(tmp_path: Path) -> DayzServer:
    return dayz_server(tmp_path / "DayZServer")


def _installed(folder: Path, config: str, token: str | None = None) -> Path:
    """Una instalación que ya existe: su exe, sus datos y un `panel.toml` escrito por el dueño."""
    (folder / "data").mkdir(parents=True)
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

    result = run_installer(release / PANEL, "-NoTask", "-NoFirewall", "-InstallDir", folder)

    assert result.returncode == 0, _output(result)
    _assert_kept(config, before)
    assert zones.read_bytes() == (ROOT / "maps" / "chernarus-loot" / "loot-tiers.json").read_bytes()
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
    # Lo heredado no lo puso el instalador, y esa orden no lo quitaría.
    powershell(f"icacls '{tmp_path}' /grant '*S-1-5-32-545:(OI)(CI)RX' | Out-Null")
    result = run_installer(*update)
    assert "BU" in accounts(config)
    assert result.returncode == 0 and "icacls" not in result.stdout, _output(result)
    assert "solo Administradores" not in result.stdout, "no es verdad"
    powershell(f"icacls '{tmp_path}' /remove:g '*S-1-5-32-545' | Out-Null")

    for path in [config, folder / "data"] if script == PANEL else [folder]:
        inherit = "(OI)(CI)" if path.is_dir() else ""
        powershell(f"icacls '{path}' /grant '*S-1-5-32-545:{inherit}RX' '*S-1-5-11:{inherit}M' | Out-Null")
    result = run_installer(*update)
    assert result.returncode == 0, _output(result)
    assert {"BU", "AU"} <= accounts(config), "actualizar no cambia permisos"
    commands = re.findall("icacls .*", result.stdout)
    assert len(commands) == (2 if script == PANEL else 1), _output(result)
    for command in commands:
        powershell(command)

    (copy,) = _copies(config)
    assert not any({"BU", "AU"} & accounts(path) for path in (copy, *secrets))
    assert "icacls" not in run_installer(*update).stdout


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
    for file in release.iterdir():
        shutil.copy(file, folder / file.name)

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
function Write-Warn([string]$msg) { Write-Host "AVISO: $msg" }
function Stop-Install([string]$msg) { Write-Host "ERROR: $msg"; exit 1 }
function Get-ScheduledTask($TaskName, $TaskPath, $ErrorAction) { $Tasks | Where-Object { -not $TaskName -or $_.TaskName -eq $TaskName } }
function Stop-ScheduledTask { process { Write-Host "parada: $($_.TaskName)" } }
function Start-ScheduledTask { process { Write-Host "arrancada: $($_.TaskName)" } }
function Get-CimInstance { [pscustomobject]@{ Name = 'sgpanel-server.exe'; ProcessId = 0; ExecutablePath = $env:FAKE_PROCESS } }
function Start-Sleep { }
"""
EXE = r"C:\SGPanel\sgpanel-server.exe"
RUN_BY_CMD = {"Execute": "cmd.exe", "Arguments": rf'/c ""{EXE}" --config "C:\SGPanel\panel.toml" >> "C:\SGPanel\data\panel.log" 2>&1"'}


def _fake_task(name: str, state: str = "Ready", **action: str) -> dict:
    return {"TaskName": name, "TaskPath": "\\", "State": state, "Actions": [action or RUN_BY_CMD]}


def _with_fake_scheduler(tmp_path: Path, call: str, tasks: list[dict], process: str = "") -> tuple[int, str]:
    script = tmp_path / "funciones.ps1"
    script.write_text(FAKE_SCHEDULER + "#" + shared_functions(PANEL) + call, encoding="utf-8-sig")
    result = run_installer(script, env={"FAKE_TASKS": json.dumps(tasks), "FAKE_PROCESS": process})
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


def test_permissions_that_cannot_be_read_do_not_stop_the_update(tmp_path: Path):
    call = f"function Get-ExactAcl {{ throw 'acceso denegado' }}; Show-OpenToUsers @('{tmp_path}'); 'sigue'"
    assert _with_fake_scheduler(tmp_path, call, []) == (0, "sigue")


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


@on_a_clean_machine
def test_install_cmd_updates_a_central_without_asking_and_keeps_its_account(release: Path):
    """Con las carpetas y la tarea de la guía: `C:\\SGPanel`, cuenta sin privilegios y Caddy delante."""
    folder = Path("C:/SGPanel")
    assert not folder.exists()
    assert subprocess.run(["net", "session"], capture_output=True).returncode == 0, "install.cmd pediría permisos"
    port = _free_port()
    login = f"http://127.0.0.1:{port}/login"
    config = _installed(folder, _central_config(port))
    before = config.read_bytes()
    (folder / "data" / "panel.db").unlink()
    exe, log = folder / "sgpanel-server.exe", folder / "data" / "panel.log"
    exe.write_bytes((release / "sgpanel-server.exe").read_bytes())
    try:
        powershell(
            rf"""
            icacls '{folder}' /grant:r '*S-1-5-19:(OI)(CI)RX' | Out-Null
            icacls '{folder / "data"}' /grant:r '*S-1-5-19:(OI)(CI)M' | Out-Null
            $command = '/c ""{exe}" --config "{config}" >> "{log}" 2>&1"'
            $action = New-ScheduledTaskAction -Execute cmd.exe -Argument $command -WorkingDirectory '{folder}'
            $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
            Register-ScheduledTask -TaskName SimpleGroupPanel -Action $action -Principal $principal | Out-Null
            Start-ScheduledTask -TaskName SimpleGroupPanel
            """
        )
        assert _answers(login), _log(folder)
        account = _task("SimpleGroupPanel").split("|")[1]
        assert account != "SYSTEM"

        # La guía dice de pararlo antes, pero tampoco pasa nada si sigue en marcha.
        for stopped in (False, True):
            process = powershell("(Get-Process sgpanel-server).Id")
            if stopped:
                powershell("Stop-ScheduledTask -TaskName SimpleGroupPanel")
            result = subprocess.run(
                ["cmd.exe", "/c", str(release / "install.cmd")],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=300.0,
                # Con el PSModulePath del CI, que viene de PowerShell 7: como quien lance install.cmd desde allí.
                env=installer_env(PSModulePath=os.environ["PSModulePath"]),
            )
            assert result.returncode == 0, _output(result) + _log(folder)
            assert "-DayZDir" not in result.stdout, "no debe preguntar ni pasar nada"
            assert config.read_bytes() == before
            assert [copy.read_bytes() for copy in _copies(config)] == [before]
            assert _task("SimpleGroupPanel") == f"SimpleGroupPanel|{account}|Running"
            assert _answers(login), _log(folder)
            assert powershell("(Get-Process sgpanel-server).Id") != process, "sigue en marcha el programa de antes"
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
