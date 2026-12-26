"""Pruebas de `deploy/New-PanelServiceAccount.ps1` con un Windows de mentira.

El script crea la cuenta local `svc-sgpanel`, le da permisos y registra la tarea que
arranca el panel con ella. Ninguna prueba es administrador: cada una carga el script
con punto, tapa con funciones de mentira lo que pide administrador y mira cómo queda
el estado (cuentas, tarea y qué corre), no el texto del script.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from .installer_helpers import DEPLOY, needs_powershell, powershell, run_installer

ROOT = Path(__file__).resolve().parents[1]
SERVICE_PS1 = DEPLOY / "New-PanelServiceAccount.ps1"
DEPLOY_MD = DEPLOY / "DEPLOY.md"
BUILD_PS1 = ROOT / "build" / "build.ps1"

ACCOUNT = "svc-sgpanel"
TASK = "SimpleGroupPanel"
FOREIGN_ACCOUNT = "Cuenta-Ajena"
OLD_PASSWORD = "Clave-Anterior-1!"
FOREIGN_PASSWORD = "Clave-Ajena-1!"
WRITTEN_PASSWORD = "Clave-Escrita-1!"
OLD_XML = (
    '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
    "<RegistrationInfo><Description>tarea de antes</Description></RegistrationInfo></Task>"
)

# El Programador de tareas y las cuentas de mentira. El estado vive en $script:FkState y se guarda
# en JSON cada vez que cambia; cada cambio se apunta en el fichero de sucesos.
FAKE_PRELUDE = r"""
$ErrorActionPreference = 'Stop'
$StatePath = $env:FAKE_STATE
$EventsPath = $env:FAKE_EVENTS
Add-Type -AssemblyName System.Web.Extensions
$FkJson = New-Object System.Web.Script.Serialization.JavaScriptSerializer
$FkJson.MaxJsonLength = 67108864
$FkUtf8 = New-Object System.Text.UTF8Encoding($false)

function Fk-SaveState {
    [IO.File]::WriteAllText($StatePath, $FkJson.Serialize($script:FkState), $FkUtf8)
}
function Fk-Event([string]$Name, $Fields) {
    $entry = @{ at = [DateTime]::UtcNow.Ticks; event = $Name }
    if ($Fields) { foreach ($k in $Fields.Keys) { $entry[$k] = $Fields[$k] } }
    [IO.File]::AppendAllText($EventsPath, $FkJson.Serialize($entry) + "`n", $FkUtf8)
}
function Fk-Plain($Secret) {
    if ($null -eq $Secret) { return "" }
    if ($Secret -is [string]) { return $Secret }
    return [Net.NetworkCredential]::new("", $Secret).Password
}
function Fk-Secret([string]$Plain) {
    $secret = New-Object Security.SecureString
    foreach ($c in $Plain.ToCharArray()) { $secret.AppendChar($c) }
    return $secret
}
function Fk-Account([string]$Name) {
    foreach ($a in $script:FkState["accounts"]) {
        if ($a["name"] -ieq $Name) { return $a }
    }
    return $null
}
$script:FkState = $FkJson.DeserializeObject([IO.File]::ReadAllText($StatePath, [Text.Encoding]::UTF8))
"""

# Lo que pide administrador (o toca Windows de verdad), tapado después de cargar el script con punto.
FAKE_FUNCTIONS = r"""
function Test-Admin { return $true }

function ConvertTo-AccountSid {
    param([string]$Name)
    if (-not $Name) { return $null }
    if ($Name -ieq 'SYSTEM') { return 'S-1-5-18' }
    if ($null -ne (Fk-Account $Name)) { return 'S-1-5-21-1111-2222-3333-1001' }
    return $null
}

function Set-LogonRights {
    param([string]$AccountSid)
    Fk-Event 'logon-rights' @{ sid = $AccountSid }
}

function icacls {
    $global:LASTEXITCODE = 0
    Fk-Event 'acl' @{ path = [string]$args[0]; grant = [string]$args[2] }
}

function New-LocalUser {
    param($Name, [Security.SecureString]$Password, $Description, [switch]$PasswordNeverExpires,
        [switch]$UserMayNotChangePassword, [switch]$AccountNeverExpires)
    $account = @{ name = $Name; description = [string]$Description; password = (Fk-Plain $Password) }
    $script:FkState["accounts"] = @($script:FkState["accounts"]) + $account
    Fk-SaveState
    Fk-Event 'new-user' @{ name = $Name }
    return [pscustomobject]@{ Name = $Name; Description = [string]$Description }
}

function Get-LocalUser {
    param($Name, $ErrorAction)
    $account = Fk-Account $Name
    if ($null -eq $account) { return $null }
    return [pscustomobject]@{ Name = $account["name"]; Description = $account["description"] }
}

function Set-LocalUser {
    param($Name, [Security.SecureString]$Password)
    $account = Fk-Account $Name
    if ($null -eq $account) { throw "No existe la cuenta local '$Name'." }
    $account["password"] = (Fk-Plain $Password)
    Fk-SaveState
    Fk-Event 'set-password' @{ name = $Name }
}

function Read-Host {
    param([switch]$AsSecureString, $Prompt)
    Fk-Event 'read-host' @{ prompt = [string]$Prompt }
    $plain = if ($env:FAKE_PASSWORD_INPUT) { $env:FAKE_PASSWORD_INPUT } else { "" }
    if ($AsSecureString) { return (Fk-Secret $plain) }
    return $plain
}

function Get-ScheduledTask {
    param($TaskName, $TaskPath, $ErrorAction)
    foreach ($task in $script:FkState["task"], $script:FkState["other"]) {
        if ($null -eq $task -or ($TaskName -and $task["name"] -ne $TaskName)) { continue }
        [pscustomobject]@{
            TaskName = $task["name"]
            TaskPath = '\'
            State = $task["state"]
            Principal = [pscustomobject]@{ UserId = $task["account"]; LogonType = $task["logonType"] }
        }
    }
}

function Export-ScheduledTask {
    param($TaskName, $ErrorAction)
    $task = $script:FkState["task"]
    if ($null -eq $task -or $task["name"] -ne $TaskName) { throw "No existe la tarea '$TaskName'." }
    Fk-Event 'export' @{ task = $TaskName }
    return $task["xml"]
}

function Stop-ScheduledTask {
    param($TaskName, $ErrorAction)
    $task = $script:FkState["task"]
    if ($null -eq $task) { Fk-Event 'stop' @{ task = $TaskName; stopped = $false; why = 'no-task' }; return }
    if ($null -eq $script:FkState["running"]) {
        Fk-Event 'stop' @{ task = $TaskName; stopped = $false; why = 'not-running' }
        return
    }
    if ($script:FkState["stop_works"]) {
        $script:FkState["running"] = $null
        $task["state"] = 'Ready'
        Fk-SaveState
        Fk-Event 'stop' @{ task = $TaskName; stopped = $true }
    } else {
        Fk-Event 'stop' @{ task = $TaskName; stopped = $false; why = 'stuck' }
    }
}

function Start-ScheduledTask {
    param($TaskName, $ErrorAction)
    $task = $script:FkState["task"]
    if ($null -eq $task -or $task["name"] -ne $TaskName) {
        Fk-Event 'start' @{ task = $TaskName; started = $false; why = 'no-task' }
        return
    }
    if ($null -ne $script:FkState["running"]) {
        Fk-Event 'start' @{ task = $TaskName; started = $false; why = 'already-running' }
        return
    }
    $account = Fk-Account $task["account"]
    $matches = if ($null -eq $account) { $task["account"] -ieq 'SYSTEM' } else { $task["password"] -ceq $account["password"] }
    if (-not $matches) {
        $task["state"] = 'Ready'
        Fk-SaveState
        Fk-Event 'start' @{ task = $TaskName; started = $false; why = 'wrong-password' }
        return
    }
    $script:FkState["running"] = @{ account = $task["account"]; password = $task["password"] }
    $task["state"] = 'Running'
    Fk-SaveState
    Fk-Event 'start' @{ task = $TaskName; started = $true; account = $task["account"] }
}

function Start-Sleep {
    param($Milliseconds, $Seconds, $Duration)
}
"""

# La prueba del visor de eventos deja la Register-WithPassword de verdad: esta parte sola no la tapa.
FAKE_REGISTER = r"""
function Register-WithPassword {
    param($Xml, [Security.SecureString]$Secret)
    $remaining = [int]$script:FkState["register_failures"]
    if ($remaining -gt 0) {
        $script:FkState["register_failures"] = $remaining - 1
        Fk-SaveState
        Fk-Event 'register' @{ ok = $false; account = $Account; task = $TaskName }
        throw 'Acceso denegado (de mentira).'
    }
    $plain = Fk-Plain $Secret
    if ($plain -cne (Fk-Account $Account)["password"]) {
        Fk-Event 'register' @{ ok = $false; account = $Account; task = $TaskName }
        throw 'El nombre de usuario o la contrasena no son correctos (de mentira).'
    }
    $task = $script:FkState["task"]
    if ($null -eq $task) {
        $task = @{ name = $TaskName; xml = [string]$Xml; account = $Account; password = $plain; state = 'Ready'; logonType = 'Password' }
        $script:FkState["task"] = $task
    } else {
        $task["xml"] = [string]$Xml
        $task["account"] = $Account
        $task["password"] = $plain
        $task["logonType"] = 'Password'
    }
    Fk-SaveState
    Fk-Event 'register' @{ ok = $true; account = $Account; task = $TaskName }
}
"""


def _q(value: object) -> str:
    """Cadena entre comillas simples de PowerShell."""
    return "'" + str(value).replace("'", "''") + "'"


_DESCRIPTION: str | None = None


def _own_description() -> str:
    """La descripción que pone el script a sus cuentas, pedida a la función de verdad."""
    global _DESCRIPTION
    if _DESCRIPTION is None:
        _DESCRIPTION = powershell(f". {_q(SERVICE_PS1.as_posix())}; Get-AccountDescription")
    return _DESCRIPTION


def _own_account(password: str = OLD_PASSWORD) -> dict:
    return {"name": ACCOUNT, "description": _own_description(), "password": password}


def _foreign_account() -> dict:
    return {"name": FOREIGN_ACCOUNT, "description": "Cuenta creada a mano para otra cosa", "password": FOREIGN_PASSWORD}


def _task(xml: str, account: str, password: str, logon_type: str, state: str = "Running", name: str = TASK) -> dict:
    return {"name": name, "xml": xml, "account": account, "password": password, "state": state, "logonType": logon_type}


def _state(accounts=(), task=None, running=None, register_failures: int = 0, stop_works: bool = True, other=None) -> dict:
    return {
        "accounts": list(accounts),
        "task": task,
        "other": other,
        "running": running,
        "register_failures": register_failures,
        "stop_works": stop_works,
    }


def _no_task() -> dict:
    return _state()


def _system_running(register_failures: int = 0, stop_works: bool = True) -> dict:
    return _state(
        task=_task(OLD_XML, "SYSTEM", "", "ServiceAccount"),
        running={"account": "SYSTEM", "password": ""},
        register_failures=register_failures,
        stop_works=stop_works,
    )


def _own_running(register_failures: int = 0, stop_works: bool = True) -> dict:
    return _state(
        accounts=[_own_account()],
        task=_task(OLD_XML, ACCOUNT, OLD_PASSWORD, "Password"),
        running={"account": ACCOUNT, "password": OLD_PASSWORD},
        register_failures=register_failures,
        stop_works=stop_works,
    )


def _foreign_running() -> dict:
    return _state(
        accounts=[_foreign_account()],
        task=_task(OLD_XML, "SYSTEM", "", "ServiceAccount"),
        running={"account": "SYSTEM", "password": ""},
    )


def _used_by_another_task(logon_type: str = "Password") -> dict:
    """La cuenta del script la usa ya la tarea de otro panel, que tiene guardada su contraseña."""
    return _state(
        accounts=[_own_account()], other=_task(OLD_XML, ACCOUNT, OLD_PASSWORD, logon_type, name="OtroPanel")
    )


def _harness(install: Path, account: str, password: bool, notask: bool, task_name: str, fakes: str, before: str) -> str:
    switches = ["-Password"] if password else []
    if notask:
        switches.append("-NoTask")
    dot_source = " ".join([
        ".", _q(SERVICE_PS1.as_posix()),
        "-Account", _q(account),
        "-InstallDir", _q(install),
        "-TaskName", _q(task_name),
        *switches,
    ])
    parts = [FAKE_PRELUDE, dot_source, fakes, before, "Invoke-Main"]
    return "\n".join(part for part in parts if part) + "\n"


def _events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _account(state: dict, name: str = ACCOUNT) -> dict:
    found = [a for a in state["accounts"] if a["name"].lower() == name.lower()]
    assert len(found) == 1, f"no está la cuenta {name}: {state['accounts']}"
    return found[0]


def _output(result: subprocess.CompletedProcess) -> str:
    return result.stdout + result.stderr


def _run(
    tmp_path: Path,
    state: dict,
    *,
    account: str = ACCOUNT,
    password: bool = False,
    notask: bool = False,
    task_name: str = TASK,
    fakes: str = FAKE_FUNCTIONS + FAKE_REGISTER,
    before: str = "",
    env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, dict, list[dict]]:
    install = tmp_path / "SGPanel"
    (install / "data").mkdir(parents=True, exist_ok=True)
    (install / "sgpanel-server.exe").write_bytes(b"")
    (install / "panel.toml").write_text("[server]\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    events_path = tmp_path / "events.jsonl"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    events_path.write_text("", encoding="utf-8")
    harness = tmp_path / "ejecuta.ps1"
    harness.write_text(
        _harness(install, account, password, notask, task_name, fakes, before), encoding="utf-8-sig"
    )
    result = run_installer(
        harness, env={"FAKE_STATE": str(state_path), "FAKE_EVENTS": str(events_path), **(env or {})}
    )
    return result, json.loads(state_path.read_text(encoding="utf-8")), _events(events_path)


def _resume_task(tmp_path: Path, state: dict) -> tuple[subprocess.CompletedProcess, dict]:
    """Con el estado tal cual quedó, para y arranca la tarea de mentira como haría Windows."""
    state_path = tmp_path / "state.json"
    events_path = tmp_path / "events.jsonl"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    resume = tmp_path / "reanuda.ps1"
    resume.write_text(
        FAKE_PRELUDE + "\n" + FAKE_FUNCTIONS + FAKE_REGISTER + "\n"
        + f"Stop-ScheduledTask -TaskName {_q(TASK)}\nStart-ScheduledTask -TaskName {_q(TASK)}\n",
        encoding="utf-8-sig",
    )
    result = run_installer(resume, env={"FAKE_STATE": str(state_path), "FAKE_EVENTS": str(events_path)})
    return result, json.loads(state_path.read_text(encoding="utf-8"))


# -- El panel acaba corriendo con la cuenta ---------------------------------


@pytest.mark.parametrize("scenario", ["sin-tarea", "system-en-marcha", "misma-cuenta-en-marcha"])
@needs_powershell
def test_the_panel_ends_running_with_the_service_account(tmp_path: Path, scenario: str):
    """Con IgnoreNew, si el panel de antes sigue en marcha la tarea nueva no arranca: tiene que acabar corriendo con la cuenta."""
    initial = {"sin-tarea": _no_task, "system-en-marcha": _system_running, "misma-cuenta-en-marcha": _own_running}[scenario]()
    result, state, _ = _run(tmp_path, initial)

    assert result.returncode == 0, _output(result)
    assert "Hecho" in result.stdout, _output(result)
    account = _account(state)
    assert account["description"] == _own_description()
    assert state["task"]["account"] == ACCOUNT
    assert state["task"]["state"] == "Running"
    assert state["task"]["password"] == account["password"]
    assert state["running"] == {"account": ACCOUNT, "password": account["password"]}
    if scenario == "misma-cuenta-en-marcha":
        assert account["password"] != OLD_PASSWORD
    assert account["password"] not in _output(result)


@needs_powershell
def test_repeating_the_script_puts_another_password_and_the_panel_runs_again(tmp_path: Path):
    """Repetirlo cambia la contraseña de la cuenta: la tarea tiene que quedarse con la de ahora o dejaría de arrancar."""
    first, state, _ = _run(tmp_path, _no_task())
    assert first.returncode == 0, _output(first)
    one = _account(state)["password"]
    second, state, _ = _run(tmp_path, state)
    assert second.returncode == 0, _output(second)
    two = _account(state)["password"]

    assert one != two
    for password in (one, two):
        assert len(password) >= 32, password
        assert any(c.isupper() for c in password), password
        assert any(c.islower() for c in password), password
        assert any(c.isdigit() for c in password), password
        assert any(not c.isalnum() for c in password), password
    assert state["task"]["password"] == two
    assert state["running"] == {"account": ACCOUNT, "password": two}
    assert state["task"]["state"] == "Running"
    assert one not in _output(second) and two not in _output(second)


# -- Una cuenta que ya existía y no creó el script --------------------------


@needs_powershell
def test_a_foreign_account_without_password_is_not_touched(tmp_path: Path):
    """Cambiar la contraseña de una cuenta ajena dejaría roto lo que ya la use: sin -Password no se toca nada."""
    initial = _foreign_running()
    result, state, events = _run(tmp_path, initial, account=FOREIGN_ACCOUNT)

    assert result.returncode == 1, _output(result)
    assert "Hecho" not in result.stdout
    assert "ERROR" in result.stdout
    assert state == initial
    assert events == []


@needs_powershell
def test_a_foreign_account_keeps_its_password_and_the_task_uses_the_typed_one(tmp_path: Path):
    """Con -Password se le da a la tarea la contraseña que ya tiene la cuenta, sin cambiarle ninguna."""
    initial = _foreign_running()
    result, state, events = _run(
        tmp_path, initial, account=FOREIGN_ACCOUNT, password=True, env={"FAKE_PASSWORD_INPUT": FOREIGN_PASSWORD}
    )

    assert result.returncode == 0, _output(result)
    assert "Hecho" in result.stdout, _output(result)
    assert _account(state, FOREIGN_ACCOUNT)["password"] == FOREIGN_PASSWORD
    assert state["task"]["account"] == FOREIGN_ACCOUNT
    assert state["task"]["password"] == FOREIGN_PASSWORD
    assert state["task"]["state"] == "Running"
    assert state["running"] == {"account": FOREIGN_ACCOUNT, "password": FOREIGN_PASSWORD}
    kinds = [e["event"] for e in events]
    assert "set-password" not in kinds
    assert "acl" in kinds and "logon-rights" in kinds
    assert FOREIGN_PASSWORD not in _output(result)


@needs_powershell
def test_a_foreign_account_with_notask_does_not_need_a_password(tmp_path: Path):
    """-NoTask solo deja la cuenta y sus permisos: con una cuenta ajena no hay que pedir ni tocar contraseñas."""
    initial = _foreign_running()
    result, state, events = _run(tmp_path, initial, account=FOREIGN_ACCOUNT, notask=True)

    assert result.returncode == 0, _output(result)
    assert "Hecho" in result.stdout, _output(result)
    assert state["task"] == initial["task"]
    assert state["running"] == initial["running"]
    assert _account(state, FOREIGN_ACCOUNT)["password"] == FOREIGN_PASSWORD
    kinds = [e["event"] for e in events]
    assert not {"read-host", "set-password", "register"} & set(kinds)
    assert "acl" in kinds and "logon-rights" in kinds


@pytest.mark.parametrize("logon_type", ["Password", "InteractiveOrPassword"])
@needs_powershell
def test_an_account_that_another_task_uses_keeps_its_password(tmp_path: Path, logon_type: str):
    """La otra tarea, por ejemplo la de otro panel, tiene guardada la contraseña: si se cambia, no vuelve a arrancar."""
    initial = _used_by_another_task(logon_type)
    result, state, events = _run(tmp_path, initial)

    assert result.returncode == 1 and "Hecho" not in result.stdout, _output(result)
    assert "esta tarea: OtroPanel." in result.stdout, _output(result)
    assert state == initial
    assert events == []


@pytest.mark.parametrize("typed", [OLD_PASSWORD, WRITTEN_PASSWORD], ids=["la-que-tiene", "otra"])
@needs_powershell
def test_password_switch_does_not_change_the_password_that_another_task_uses(tmp_path: Path, typed: str):
    """Se usa la que se escribe, sin ponérsela a la cuenta. Si no es la suya, Windows la rechaza y la otra tarea ni se entera."""
    initial = _used_by_another_task()
    result, state, _ = _run(tmp_path, initial, password=True, env={"FAKE_PASSWORD_INPUT": typed})

    right = typed == OLD_PASSWORD
    assert result.returncode == (0 if right else 1), _output(result)
    assert ("Hecho" in result.stdout) == right, _output(result)
    assert _account(state)["password"] == OLD_PASSWORD
    assert state["other"] == initial["other"]
    assert (state["task"] or {}).get("password") == (OLD_PASSWORD if right else None)


# -- -Password con la cuenta del script -------------------------------------


@needs_powershell
def test_password_switch_sets_the_typed_password_when_the_account_is_the_scripts(tmp_path: Path):
    """Si la cuenta la creó el script, -Password le pone la que se escribe para poder usarla en otra tarea."""
    initial = _own_running()
    result, state, _ = _run(tmp_path, initial, password=True, env={"FAKE_PASSWORD_INPUT": WRITTEN_PASSWORD})

    assert result.returncode == 0, _output(result)
    assert "Hecho" in result.stdout, _output(result)
    assert _account(state)["password"] == WRITTEN_PASSWORD
    assert state["task"]["password"] == WRITTEN_PASSWORD
    assert state["task"]["state"] == "Running"
    assert state["running"] == {"account": ACCOUNT, "password": WRITTEN_PASSWORD}
    assert WRITTEN_PASSWORD not in _output(result)


@needs_powershell
def test_an_empty_password_leaves_the_previous_task_as_it_was(tmp_path: Path):
    """Una contraseña vacía no se registra: la tarea de antes no puede quedarse tocada ni parada."""
    initial = _own_running()
    result, state, events = _run(tmp_path, initial, password=True, env={"FAKE_PASSWORD_INPUT": ""})

    assert result.returncode == 1, _output(result)
    assert "Hecho" not in result.stdout
    assert "Contrasena vacia" in result.stdout, _output(result)
    assert state == initial
    kinds = [e["event"] for e in events]
    assert not {"set-password", "register", "stop", "start"} & set(kinds)


# -- Fallos al registrar la tarea -------------------------------------------


@pytest.mark.parametrize("previous", ["system", "propia"])
@needs_powershell
def test_a_failed_registration_leaves_the_old_task_running(tmp_path: Path, previous: str):
    """Si registrar falla, la tarea de antes sigue en marcha con su definición; y con la cuenta propia tiene que poder volver a arrancar."""
    initial = _system_running(register_failures=1) if previous == "system" else _own_running(register_failures=1)
    result, state, events = _run(tmp_path, initial)

    assert result.returncode == 1, _output(result)
    assert "Hecho" not in result.stdout
    assert "no se pudo registrar" in result.stdout, _output(result)
    registers = [e for e in events if e["event"] == "register"]
    assert state["running"] == initial["running"]
    if previous == "system":
        assert state["task"] == initial["task"]
        assert len(registers) == 1 and registers[0]["ok"] is False
    else:
        assert [r["ok"] for r in registers] == [False, True]
        account = _account(state)
        assert account["password"] != OLD_PASSWORD
        assert state["task"]["xml"] == OLD_XML
        assert state["task"]["account"] == ACCOUNT
        assert state["task"]["password"] == account["password"]
        assert state["task"]["state"] == "Running"
        resumed, after = _resume_task(tmp_path, state)
        assert resumed.returncode == 0, _output(resumed)
        assert after["running"] == {"account": ACCOUNT, "password": account["password"]}
        assert after["task"]["state"] == "Running"


@needs_powershell
def test_when_the_old_task_cannot_be_restored_the_script_warns_it_will_not_start(tmp_path: Path):
    """Si tampoco se puede devolver la de antes, hay que avisar de que no volverá a arrancar cuando se pare."""
    initial = _own_running(register_failures=2)
    result, state, events = _run(tmp_path, initial)

    assert result.returncode == 1, _output(result)
    assert "Hecho" not in result.stdout
    assert "no volvera a arrancar" in result.stdout, _output(result)
    assert [e["ok"] for e in events if e["event"] == "register"] == [False, False]
    assert state["task"] == initial["task"]
    assert _account(state)["password"] != OLD_PASSWORD
    assert state["task"]["password"] != _account(state)["password"]
    assert state["running"] == initial["running"]


@needs_powershell
def test_a_panel_that_does_not_stop_is_an_error(tmp_path: Path):
    """Con IgnoreNew, arrancar la tarea mientras el panel de antes sigue en marcha no haría nada: hay que dar error."""
    initial = _system_running(stop_works=False)
    result, state, events = _run(tmp_path, initial)

    assert result.returncode == 1, _output(result)
    assert "Hecho" not in result.stdout
    assert "no se para" in result.stdout, _output(result)
    assert state["running"] == initial["running"]
    assert not [e for e in events if e["event"] == "start"]


# -- La definición de la tarea ----------------------------------------------


@needs_powershell
def test_the_task_definition_starts_the_panel_at_boot_and_again_when_it_ends(tmp_path: Path):
    """La tarea tiene que arrancar el panel al iniciar Windows y otra vez si se cierra, sin límite de tiempo y con IgnoreNew."""
    folder = tmp_path / "Mi Panel & Datos"
    (folder / "data").mkdir(parents=True)
    exe, config, log = folder / "sgpanel-server.exe", folder / "panel.toml", folder / "data" / "panel.log"
    harness = tmp_path / "tarea.ps1"
    harness.write_text(
        f". {_q(SERVICE_PS1.as_posix())} -InstallDir {_q(folder)}\n"
        f"Get-TaskXml {_q(exe)} {_q(config)} {_q(log)}\n",
        encoding="utf-8-sig",
    )
    result = run_installer(harness)

    assert result.returncode == 0, _output(result)
    root = ET.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", result.stdout.strip()))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.findtext("t:Actions/t:Exec/t:Command", namespaces=ns) == "cmd.exe"
    again = root.findtext("t:Actions/t:Exec/t:Arguments", namespaces=ns)
    assert f'("{exe}" --config "{config}" >> "{log}" 2>&1 & ' in again and again.startswith('/c "for /l %i in (0,0,1) do @(')
    assert root.findtext("t:Actions/t:Exec/t:WorkingDirectory", namespaces=ns) == str(folder)
    assert root.find("t:Triggers/t:BootTrigger", namespaces=ns) is not None
    assert root.findtext("t:Settings/t:RestartOnFailure/t:Count", namespaces=ns) == "999"
    assert root.findtext("t:Settings/t:RestartOnFailure/t:Interval", namespaces=ns) == "PT1M"
    assert root.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=ns) == "PT0S"
    assert root.findtext("t:Settings/t:DisallowStartIfOnBatteries", namespaces=ns) == "false"
    assert root.findtext("t:Settings/t:StopIfGoingOnBatteries", namespaces=ns) == "false"
    assert root.findtext("t:Settings/t:MultipleInstancesPolicy", namespaces=ns) == "IgnoreNew"


# -- La contraseña no sale del proceso --------------------------------------


@needs_powershell
def test_the_password_never_reaches_the_event_log(tmp_path: Path):
    """Con el registro de módulos activado, el visor de eventos guarda los parámetros de cada cmdlet: la contraseña no puede estar."""
    account = "sgp-fantasma-" + secrets.token_hex(4)
    task_name = "sgp-fantasma-" + secrets.token_hex(4)
    marker = "MARCA-" + secrets.token_hex(8)
    before = "\n".join([
        "Import-Module Microsoft.PowerShell.Utility",
        "Import-Module Microsoft.PowerShell.Security",
        "Import-Module ScheduledTasks",
        "Get-Module | ForEach-Object { $_.LogPipelineExecutionDetails = $true }",
        f"Write-Output -InputObject {_q(marker)}",
    ])
    started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 2))
    result, state, _ = _run(
        tmp_path, _state(), account=account, task_name=task_name, fakes=FAKE_FUNCTIONS, before=before
    )

    assert result.returncode == 1, _output(result)
    assert "no se pudo registrar" in result.stdout, _output(result)
    password = _account(state, account)["password"]
    assert password and len(password) >= 32

    log = tmp_path / "eventos.txt"
    powershell(
        """
        Import-Module ScheduledTasks
        if (@(Get-ScheduledTask -TaskName $env:TASK_CHECK -ErrorAction SilentlyContinue).Count -gt 0) {
            throw "la tarea se registro de verdad con la cuenta que no existe"
        }
        $since = [datetime]::ParseExact($env:EVENT_FROM, 'yyyy-MM-dd HH:mm:ss', $null)
        $events = @(Get-WinEvent -FilterHashtable @{ LogName = 'Windows PowerShell'; Id = 800; StartTime = $since } -ErrorAction SilentlyContinue)
        $messages = @($events | ForEach-Object { $_.Message })
        [IO.File]::WriteAllText($env:EVENT_OUT, ($messages -join "`n=====`n"), (New-Object Text.UTF8Encoding($false)))
        """,
        EVENT_FROM=started,
        EVENT_OUT=str(log),
        TASK_CHECK=task_name,
    )
    text = log.read_text(encoding="utf-8")
    assert marker in text, "la marca de control no llegó al visor de eventos: la prueba no valdría"
    assert password not in text, "la contraseña está en el visor de eventos"


@needs_powershell
def test_the_password_is_never_a_plain_text_parameter():
    """Un `-Password` de texto dejaría la contraseña en el historial de PowerShell y en la lista de procesos."""
    kind = powershell(f". {_q(SERVICE_PS1.as_posix())}; $Password.GetType().FullName")

    assert kind == "System.Management.Automation.SwitchParameter"
    assert "[string]$Password" not in SERVICE_PS1.read_text(encoding="utf-8-sig")


# -- Las rutas de la guía ---------------------------------------------------


def test_the_guide_paths_under_sgpanel_exist_in_the_zip():
    """La guía manda copiar ficheros desde C:\\SGPanel\\v3-deploy: tienen que ser los que el zip deja ahí."""
    guide = DEPLOY_MD.read_text(encoding="utf-8")
    referenced = {
        (folder, name)
        for folder, name in re.findall(r"C:\\SGPanel\\([A-Za-z0-9_.-]+)\\([A-Za-z0-9_.-]+)", guide)
        if folder.lower() != "data"
    }
    assert referenced, "la guía no nombra ninguna ruta C:\\SGPanel\\<carpeta>\\<fichero>"

    build = BUILD_PS1.read_text(encoding="utf-8")
    block = re.search(r"\$V3Deploy\s*=.*?\n\s*foreach\s*\(\$f in @\(([^)]*)\)\)", build, re.S)
    assert block is not None, "no se encuentra la lista de ficheros de v3-deploy en build/build.ps1"
    listed = set(re.findall(r'"([^"]+)"', block.group(1)))
    assert re.search(r"Copy-Item[^\n]*panel\.example\.toml[^\n]*-Destination \$V3Deploy", build)
    for name in sorted(listed):
        assert (DEPLOY / name).is_file(), f"build.ps1 copia deploy\\{name}, que no existe"
    assert (ROOT / "panel.example.toml").is_file()
    bundled = listed | {"panel.example.toml"}

    for folder, name in sorted(referenced):
        assert folder.lower() == "v3-deploy", f"C:\\SGPanel\\{folder}\\{name} no es v3-deploy"
        assert name in bundled, f"C:\\SGPanel\\{folder}\\{name} no está en el zip"
