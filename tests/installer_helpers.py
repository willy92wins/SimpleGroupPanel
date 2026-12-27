"""Utilidades para ejecutar de verdad los instaladores de `deploy/` en carpetas temporales."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(POWERSHELL is None, reason="hace falta PowerShell")


def make_exe(folder: Path, name: str, entry: str) -> Path:
    """Un `<name>.exe` que ejecuta una función de Python (`módulo:función`), como los de pip."""
    from pip._vendor.distlib.scripts import ScriptMaker

    maker = ScriptMaker(None, str(folder))
    maker.executable = sys.executable
    maker.variants = {""}
    maker.make(f"{name} = {entry}")
    exe = folder / f"{name}.exe"
    assert exe.is_file()
    return exe


def make_server_exe(folder: Path) -> Path:
    """Un `sgpanel-server.exe` que arranca el código de este repo, sin empaquetarlo.

    `SGPANEL_TEST_EXE` pasa las mismas pruebas con el ejecutable de la release.
    """
    packaged = os.environ.get("SGPANEL_TEST_EXE")
    if packaged:
        return Path(shutil.copy(packaged, folder / "sgpanel-server.exe"))
    return make_exe(folder, "sgpanel-server", "sgpanel.__main__:main")


def unzipped_release(folder: Path) -> Path:
    """La carpeta `SGPanel-Server` tal como queda al descomprimir el zip."""
    folder.mkdir(parents=True)
    make_server_exe(folder)
    for name in ("install-windows.ps1", "install-agent.ps1", "install.cmd", "uninstall.cmd", "LEEME.txt"):
        shutil.copy(DEPLOY / name, folder / name)
    guide = folder / "v3-deploy"
    guide.mkdir()
    for name in ("Caddyfile", "DEPLOY.md", "New-PanelServiceAccount.ps1"):
        shutil.copy(DEPLOY / name, guide / name)
    shutil.copy(ROOT / "panel.example.toml", guide / "panel.example.toml")
    shutil.copytree(ROOT / "maps" / "chernarus-loot", folder / "maps" / "chernarus-loot")
    return folder


def installer_env(**extra: str) -> dict[str, str]:
    """Sin las variables `SGPANEL_*` de quien lanza las pruebas y con este código a mano.

    Tampoco `PSModulePath`: heredada de PowerShell 7, la 5.1 no encuentra sus propios módulos.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("SGPANEL_") and key.upper() != "PSMODULEPATH"
    }
    return {**env, "PYTHONPATH": str(ROOT), **extra}


def run_installer(
    script: Path, *args: object, stdin: str = "", shell: str | None = POWERSHELL, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """`powershell -File <script> …`, como dicen las guías."""
    assert shell is not None
    return subprocess.run(
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *map(str, args)],
        cwd=str(script.parent),
        env=installer_env(**(env or {})),
        input=stdin,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=180.0,
    )


def powershell(command: str, **env: str) -> str:
    """Ejecuta un comando y devuelve su salida; falla si PowerShell da error."""
    assert POWERSHELL is not None
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", f"$ErrorActionPreference = 'Stop'; {command}"],
        env=installer_env(**env),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120.0,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


def shared_functions(script: str) -> str:
    """Las funciones comunes, que los dos instaladores llevan iguales: para probarlas sueltas."""
    text = (DEPLOY / script).read_text(encoding="utf-8-sig")
    return text.split("# --- Actualizar sin reescribir panel.toml")[1].split("# --- Fin de las funciones comunes ---")[0]


def permissions(path: Path) -> str:
    """Los permisos en SDDL. Sin Get-Acl: a un usuario normal no le deja mirar dentro de una carpeta privada."""
    return powershell(
        "$type = if ([IO.Directory]::Exists($env:TARGET)) { [IO.Directory] } else { [IO.File] };"
        "$type::GetAccessControl($env:TARGET, 'Access').GetSecurityDescriptorSddlForm('Access')",
        TARGET=str(path),
    )


def set_access(access: dict[Path, str]) -> None:
    """Deja en cada cosa justo esos permisos, en SDDL. Sin icacls: en el CI, `/inheritance:r` no quita los heredados."""
    powershell(
        """
        foreach ($item in ($env:ACCESS | ConvertFrom-Json)) {
            $kind = if ([IO.Directory]::Exists($item.path)) { 'Directory' } else { 'File' }
            $acl = New-Object "Security.AccessControl.${kind}Security"
            $acl.SetSecurityDescriptorSddlForm($item.sddl, 'Access')
            ("IO.$kind" -as [type])::SetAccessControl($item.path, $acl)
        }
        """,
        ACCESS=json.dumps([{"path": str(path), "sddl": sddl} for path, sddl in access.items()]),
    )


def accounts(path: Path) -> set[str]:
    """Quién tiene algún permiso: `SY` es SYSTEM; `BA`, Administradores; `BU`, Usuarios.

    `LA` es el Administrador de la máquina, que en el CI es quien pasa las pruebas: ahí no sale su SID.
    """
    return set(re.findall(r"\(A;[^)]*;;;([^)]+)\)", permissions(path)))


@dataclass(frozen=True)
class Access:
    """Los permisos de algo en SDDL y quién (su SID) puede cambiarlo. El dueño cuenta: siempre puede darse permisos."""

    sddl: str
    writers: frozenset[str]


def tree_access(folder: Path) -> dict[Path, Access]:
    """Los permisos de una carpeta y de todo lo que tiene dentro."""
    lines = powershell(
        """
        $write = [int][Security.AccessControl.FileSystemRights]'Write, Delete, DeleteSubdirectoriesAndFiles, ChangePermissions, TakeOwnership'
        $write = $write -bor 0x50000000  # GENERIC_WRITE y GENERIC_ALL
        @(Get-Item -LiteralPath $env:TARGET) + @(Get-ChildItem -LiteralPath $env:TARGET -Recurse -Force) | ForEach-Object {
            $type = if ($_.PSIsContainer) { [IO.Directory] } else { [IO.File] }
            $sddl = $type::GetAccessControl($_.FullName, 'Access, Owner').GetSecurityDescriptorSddlForm('Access, Owner')
            $security = New-Object Security.AccessControl.RawSecurityDescriptor $sddl
            $rules = $security.DiscretionaryAcl | Where-Object { $_.AceType -like 'AccessAllowed*' -and ($_.AccessMask -band $write) }
            $who = @($security.Owner.Value) + @($rules | ForEach-Object { $_.SecurityIdentifier.Value })
            if ($null -eq $security.DiscretionaryAcl) { $who += 'S-1-1-0' }  # sin lista de permisos, todos pueden todo
            $_.FullName + '|' + $sddl + '|' + ($who -join ' ')
        }
        """,
        TARGET=str(folder),
    ).splitlines()
    return {Path(path): Access(sddl, frozenset(who.split())) for path, sddl, who in (line.split("|") for line in lines)}


def toml(value: object) -> str:
    """Cadena TOML básica (una cadena JSON lo es)."""
    return json.dumps(str(value))


@dataclass(frozen=True)
class DayzServer:
    """Carpeta de un servidor DayZ de mentira: misión, perfiles y BattlEye."""

    dir: Path
    profiles: Path
    mission: str
    battleye_cfg: Path

    @property
    def players_db(self) -> Path:
        return self.dir / "mpmissions" / self.mission / "storage_1" / "players.db"


def dayz_server(folder: Path, mission: str = "dayzOffline.chernarusplus") -> DayzServer:
    storage = folder / "mpmissions" / mission / "storage_1"
    (storage / "SimpleGroup").mkdir(parents=True)
    (storage / "players.db").write_bytes(b"")
    shutil.copy(ROOT / "tests" / "fixtures" / "groups.json", storage / "SimpleGroup" / "groups.json")
    profiles = folder / "profiles"
    (profiles / "StorageLogger").mkdir(parents=True)
    (profiles / "BattlEye").mkdir()
    battleye = profiles / "BattlEye" / "BEServer_x64.cfg"
    battleye.write_text("RConPassword clave-de-battleye\nRConPort 2310\n", encoding="ascii")
    return DayzServer(folder, profiles, mission, battleye)
