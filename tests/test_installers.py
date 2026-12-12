"""Instaladores de Windows: los fallos que salieron de un despliegue real.

Cubre lo que se puede comprobar sin administrador ni una máquina de verdad:

- los `.ps1` parsean en Windows PowerShell 5.1 y llevan BOM si tienen no-ASCII;
- `Set-PrivateAcl` deja ACL en un **fichero** (el fallo dejaba `panel.toml` sin ACE) y
  pone la herencia `(OI)(CI)` solo en carpetas;
- la comprobación final del panel no usa `curl.exe` (Schannel) y fija el certificado;
- `install-agent.ps1` deriva carpeta/tarea/puerto/id del `-ServerId`, escribe
  `[map] world_size` con su tabla y para el proceso por ruta exacta;
- `New-PanelServiceAccount.ps1` no borra la tarea anterior antes de registrar la nueva,
  no se pasa de los 48 caracteres de `New-LocalUser` y da lectura explícita a `panel.toml`;
- la documentación cuenta lo mismo.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
INSTALL_WINDOWS = DEPLOY / "install-windows.ps1"
INSTALL_AGENT = DEPLOY / "install-agent.ps1"
SERVICE_PS1 = DEPLOY / "New-PanelServiceAccount.ps1"
DEPLOY_MD = DEPLOY / "DEPLOY.md"
INSTALAR_MD = ROOT / "docs" / "INSTALAR-2.0.md"

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(POWERSHELL is None, reason="hace falta PowerShell")
needs_windows = pytest.mark.skipif(POWERSHELL is None, reason="hace falta Windows")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _run(script: str, timeout: float = 180.0) -> subprocess.CompletedProcess:
    assert POWERSHELL is not None
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )


# -- Parseo en Windows PowerShell 5.1 ----------------------------------------


@pytest.mark.parametrize("script", [INSTALL_WINDOWS, INSTALL_AGENT, SERVICE_PS1], ids=lambda p: p.name)
@needs_powershell
def test_installer_scripts_parse_on_windows_powershell(script: Path):
    """El parser de PowerShell 5.1 no puede dar ni un error (mejor: ni avisos)."""
    result = _run(
        "$errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{script.as_posix()}', "
        "[ref]$null, [ref]$errors); "
        "Write-Output $errors.Count"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "0", result.stdout + result.stderr


@pytest.mark.parametrize("script", [INSTALL_WINDOWS, INSTALL_AGENT, SERVICE_PS1], ids=lambda p: p.name)
def test_installer_scripts_with_non_ascii_are_saved_as_utf8_with_bom(script: Path):
    """Sin BOM, PowerShell 5.1 lee UTF-8 como ANSI y la raya «—» rompe las cadenas."""
    raw = script.read_bytes()
    if all(byte < 0x80 for byte in raw):
        pytest.skip(f"{script.name} es solo ASCII: da igual el BOM")
    assert raw.startswith(b"\xef\xbb\xbf"), f"{script.name}: falta el BOM"


# -- Set-PrivateAcl ----------------------------------------------------------


def _call_private_acl(tmp_path: Path) -> tuple[str, str]:
    """Aplica el `Set-PrivateAcl` del instalador a una carpeta y a un fichero temporales."""
    folder = tmp_path / "data"
    folder.mkdir()
    file = tmp_path / "panel.toml"
    file.write_text("[server]\nport = 8443\n", encoding="utf-8")

    script = f"""
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{INSTALL_WINDOWS.as_posix()}', [ref]$null, [ref]$errors)
if ($errors.Count -gt 0) {{ throw 'el instalador no parsea' }}
$found = $ast.FindAll({{ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Set-PrivateAcl' }}, $true)
function Write-Warn([string]$msg) {{ Write-Output "AVISO: $msg" }}
. ([scriptblock]::Create($found[0].Extent.Text))
Set-PrivateAcl '{folder.as_posix()}'
Set-PrivateAcl '{file.as_posix()}'
Write-Output '== CARPETA =='
icacls '{folder.as_posix()}'
Write-Output '== FICHERO =='
icacls '{file.as_posix()}'
Write-Output '== FIN =='
"""
    result = _run(script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AVISO:" not in result.stdout, f"icacls avisó de un fallo: {result.stdout}"
    body = result.stdout.split("== CARPETA ==")[1].split("== FIN ==")[0]
    folder_out, file_out = body.split("== FICHERO ==")
    return folder_out, file_out


@needs_windows
def test_private_acl_keeps_an_ace_on_a_file_and_inherits_only_in_folders(tmp_path: Path):
    """El fallo: `(OI)(CI)` sobre un fichero dejaba `panel.toml` sin ACL y `check-config` fallaba."""
    folder_out, file_out = _call_private_acl(tmp_path)

    # La carpeta recibe el permiso heredable para sus hijos nuevos.
    assert "(OI)(CI)(F)" in folder_out, folder_out
    # El fichero recibe un permiso explícito, sin banderas de herencia.
    assert "(F)" in file_out, file_out
    assert "(OI)" not in file_out and "(CI)" not in file_out, file_out


# -- Comprobación final sin curl.exe ----------------------------------------


def test_install_windows_checks_the_panel_without_curl_nor_schannel():
    """curl.exe daba 43/000 contra el TLS propio del panel: se usa Invoke-WebRequest con huella."""
    script = _text(INSTALL_WINDOWS)

    # Ni se invoca curl.exe ni se usa su -k (Schannel + certificado propio).
    assert not re.search(r"&\s*curl\.exe", script)
    assert "curl.exe -sk" not in script
    assert "Invoke-WebRequest" in script
    assert "cert-fingerprint.txt" in script
    # La validación acepta solo el certificado del panel: se compara su SHA-256.
    assert "SHA256" in script and "ServerCertificateValidationCallback" in script


def test_install_windows_stops_only_the_process_of_its_own_install_dir():
    """C:\\SGPanel no debe casar con C:\\SGPanel2\\sgpanel-server.exe."""
    script = _text(INSTALL_WINDOWS)

    assert "exePath.StartsWith" not in script
    assert "GetFullPath" in script
    assert "[StringComparison]::OrdinalIgnoreCase" in script


# -- install-agent.ps1 -------------------------------------------------------


def test_install_agent_derives_its_defaults_from_the_server_id():
    """Dos agentes en la misma máquina: carpeta, tarea, puerto e id salen del -ServerId."""
    script = _text(INSTALL_AGENT)

    assert 'C:\\SGPanel-Agent-$ServerId' in script
    assert '"${LegacyTaskName}-${ServerId}"' in script
    assert 'agent-$($env:COMPUTERNAME.ToLowerInvariant())-$ServerId' in script
    # El puerto por defecto es el primero libre desde 8444, no 8444 a secas.
    assert "$FirstPort = 8444" in script
    assert "Get-NetTCPConnection" in script
    # Y se reconoce el agente instalado con los valores de la 2.0 para actualizarlo donde está.
    assert '$LegacyInstallDir = "C:\\SGPanel-Agent"' in script
    assert '$LegacyTaskName = "SimpleGroupPanel-Agent"' in script


def test_install_agent_refuses_to_reuse_the_dir_of_another_server():
    """Si la carpeta ya es de otro servidor, se para y dice qué parámetros cambiar."""
    script = _text(INSTALL_AGENT)

    refusal = re.search(r"ya hay un agente del servidor.*?no se ha tocado\.", script, re.S)
    assert refusal is not None, "falta el mensaje de negativa"
    for parameter in ("-InstallDir", "-TaskName", "-Port", "-AgentId"):
        assert parameter in refusal.group(0), parameter


def test_install_agent_writes_world_size_from_the_known_maps_table():
    """Namalsk y Enoch no son 15360: sin `[map] world_size` el central coloca mal las posiciones."""
    script = _text(INSTALL_AGENT)

    assert '"chernarusplus" = 15360' in script
    assert '"enoch" = 12800' in script
    assert '"namalsk" = 12800' in script
    assert "[map]" in script
    assert "world_size = $WorldSize" in script
    # Un mapa que no está en la tabla exige -WorldSize en vez de asumir Chernarus.
    assert "-WorldSize" in script
    assert "No conozco el tamaño del mundo" in script


def test_install_agent_stops_the_process_by_exact_executable_path():
    """El prefijo de ruta mataba también C:\\SGPanel-Agent2 desde C:\\SGPanel-Agent."""
    script = _text(INSTALL_AGENT)

    assert "StartsWith" not in script
    assert "GetFullPath" in script
    assert "[string]::Equals" in script


# -- New-PanelServiceAccount.ps1 --------------------------------------------


def test_service_account_description_fits_new_localuser_limit():
    """`New-LocalUser` rechaza descripciones de más de 48 caracteres."""
    script = _text(SERVICE_PS1)

    descriptions = re.findall(r'-Description\s+"([^"]*)"', script)
    assert descriptions, "no se encontró la descripción de la cuenta"
    for description in descriptions:
        assert len(description) <= 48, f"{description!r} tiene {len(description)} caracteres"


def test_service_account_registers_the_new_task_before_deleting_the_old_one():
    """El fallo: con S4U «Acceso denegado», decía «Hecho», salía con 0 y la tarea anterior ya no estaba."""
    script = _text(SERVICE_PS1)

    register = script.index("Register-ScheduledTask -TaskName $TaskName -Action $action")
    # La definición anterior se guarda (para restaurarla) antes de tocar la tarea.
    assert script.index("Export-ScheduledTask") < register
    # Nada de borrar la tarea antes de registrar la nueva.
    assert "Unregister-ScheduledTask" not in script.split("function Restore-PanelTask")[0]
    # El registro con -Force sobreescribe sin dejar un hueco.
    assert re.search(r"Register-ScheduledTask[^\n]*-Force", script) or "-Force " in script
    # Y si falla: mensaje claro, restauración y código distinto de 0.
    assert "catch {" in script
    assert "Restore-PanelTask $previousXml" in script
    assert re.search(r"no se pudo registrar la tarea[\s\S]{0,1200}?exit 1", script), "no sale con error"


def test_service_account_offers_the_password_logon_prompted_never_as_a_plain_parameter():
    """Alternativa documentada al S4U: contraseña pedida con Read-Host -AsSecureString."""
    script = _text(SERVICE_PS1)

    assert "[switch]$Password" in script
    assert "[string]$Password" not in script, "la contraseña no se acepta en claro por parámetro"
    assert "Read-Host -AsSecureString" in script
    assert "-LogonType S4U" in script
    assert "-User $Account -Password $secure" in script


def test_service_account_grants_read_on_panel_toml_of_a_non_inheriting_install():
    """El instalador V2 deja panel.toml con /inheritance:r: hay que darlo explícito."""
    script = _text(SERVICE_PS1)

    assert re.search(r'Join-Path \$InstallDir "panel\.toml"', script)
    assert re.search(r'-Rights "R" -File', script)
    # `-File` es lo que evita las banderas de herencia en un fichero.
    assert "if ($File) { \"*$AccountSid`:$Rights\" }" in script


# -- Documentación -----------------------------------------------------------


def test_deploy_md_downloads_caddy_as_an_exe_not_a_zip():
    """Caddy para Windows se descarga ya compilado: `Expand-Archive` sobre el .exe no vale."""
    text = _text(DEPLOY_MD)

    assert "caddy.zip" not in text
    assert re.search(r'curl\.exe -L -o C:\\Caddy\\caddy\.exe "https://caddyserver\.com/api/download', text)
    assert "Expand-Archive" in text  # solo como nota para el zip de la release


def test_instalar_md_documents_world_size_and_two_agents_in_one_machine():
    """La guía del 2.0 explica `-WorldSize` y cómo instalar dos agentes en la misma máquina."""
    text = _text(INSTALAR_MD)

    assert "-WorldSize" in text
    assert "world_size" in text
    for size in ("15360", "12800"):
        assert size in text, size
    assert "Dos agentes en la misma máquina" in text
    assert "C:\\SGPanel-Agent-<ServerId>" in text
    assert "SimpleGroupPanel-Agent-<ServerId>" in text


def test_installer_docs_have_no_personal_paths():
    """Repo público: ni rutas de una máquina concreta."""
    personal = re.compile(r"[A-Za-z]:[\\/]Users[\\/]|/home/|/Users/")
    for path in (INSTALL_WINDOWS, INSTALL_AGENT, SERVICE_PS1, DEPLOY_MD, INSTALAR_MD):
        assert not personal.search(_text(path)), f"{path.name}: ruta personal"


# -- Prueba en seco con el exe (si está construido) -------------------------


def _dist_exe(tmp_path: Path) -> Path | None:
    """Saca `sgpanel-server.exe` del zip de distribución, si existe."""
    zips = sorted((ROOT / "dist").glob("SGPanel-Server-*.zip"))
    if not zips:
        return None
    target = tmp_path / "zip-exe"
    target.mkdir()
    with zipfile.ZipFile(zips[-1]) as archive:
        for info in archive.infolist():
            if info.filename.endswith("sgpanel-server.exe"):
                archive.extract(info, target)
                return target / info.filename
    return None


@needs_powershell
def test_two_agents_dry_run_do_not_collide_and_write_world_size(tmp_path: Path):
    """Dos agentes en una carpeta: cada uno con su puerto, su id y su `[map] world_size`."""
    exe = _dist_exe(tmp_path)
    if exe is None:
        pytest.skip("hace falta dist/SGPanel-Server-*.zip (build/build.ps1)")

    dayz = tmp_path / "DayZServer"
    (dayz / "mpmissions" / "dayzOffline.namalsk" / "storage_1").mkdir(parents=True)
    (dayz / "mpmissions" / "dayzOffline.namalsk" / "storage_1" / "players.db").write_bytes(b"")
    (dayz / "battleye").mkdir()
    profiles = dayz / "profiles"
    (profiles / "SimpleGroup").mkdir(parents=True)
    (profiles / "StorageLogger").mkdir()
    shutil.copy(ROOT / "tests" / "fixtures" / "groups.json", profiles / "SimpleGroup" / "groups.json")
    shutil.copy(ROOT / "tests" / "fixtures" / "sample.ADM", profiles / "sample.ADM")

    # El script copia el exe desde su propia carpeta: se monta el zip descomprimido.
    stage = tmp_path / "SGPanel-Server"
    stage.mkdir()
    shutil.copy(INSTALL_AGENT, stage / "install-agent.ps1")
    shutil.copy(exe, stage / "sgpanel-server.exe")

    def install(server_id: str, mission: str, extra: str = "") -> subprocess.CompletedProcess:
        install_dir = (tmp_path / "agents" / f"SGPanel-Agent-{server_id}").as_posix()
        return _run(
            f"& '{stage.as_posix()}/install-agent.ps1' -NoTask -ServerId {server_id} -Mission {mission} "
            f"-CentralUrl https://panel.example.duckdns.org "
            f"-DayZDir '{dayz.as_posix()}' -ProfileDir '{profiles.as_posix()}' "
            f"-InstallDir '{install_dir}' {extra}",
            timeout=240.0,
        )

    first = install("nexo-1", "dayzOffline.namalsk")
    assert first.returncode == 0, first.stdout + first.stderr
    second = install("nexo-2", "dayzOffline.deerisle", "-WorldSize 16384")
    assert second.returncode == 0, second.stdout + second.stderr

    one = _text(tmp_path / "agents" / "SGPanel-Agent-nexo-1" / "panel.toml")
    two = _text(tmp_path / "agents" / "SGPanel-Agent-nexo-2" / "panel.toml")
    assert "world_size = 12800" in one
    assert "world_size = 16384" in two
    port_one = re.search(r"(?m)^port = (\d+)$", one)
    port_two = re.search(r"(?m)^port = (\d+)$", two)
    assert port_one is not None and port_two is not None
    assert port_one.group(1) != port_two.group(1), "los dos agentes eligieron el mismo puerto"
    assert 'id = "agent-' in one and "nexo-1" in one
    assert 'id = "agent-' in two and "nexo-2" in two
    assert (tmp_path / "agents" / "SGPanel-Agent-nexo-1" / "agent.token").is_file()
    assert not (tmp_path / "agents" / "SGPanel-Agent-nexo-2" / "agent.token").read_text(
        encoding="utf-8"
    ) == (tmp_path / "agents" / "SGPanel-Agent-nexo-1" / "agent.token").read_text(encoding="utf-8")

    # Un mapa desconocido sin -WorldSize no instala nada.
    third = install("nexo-3", "dayzOffline.deerisle")
    assert third.returncode != 0
    assert "WorldSize" in third.stdout

