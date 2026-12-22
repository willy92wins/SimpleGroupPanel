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
    """Las funciones para actualizar, que los dos instaladores llevan iguales: para probarlas sueltas."""
    text = (DEPLOY / script).read_text(encoding="utf-8-sig")
    return text.split("# --- Actualizar sin reescribir panel.toml")[1].split("# --- Fin de las funciones comunes ---")[0]


def permissions(path: Path) -> str:
    """Los permisos en SDDL. Sin Get-Acl: a un usuario normal no le deja mirar dentro de una carpeta privada."""
    return powershell(
        "$type = if ([IO.Directory]::Exists($env:TARGET)) { [IO.Directory] } else { [IO.File] };"
        "$type::GetAccessControl($env:TARGET, 'Access').GetSecurityDescriptorSddlForm('Access')",
        TARGET=str(path),
    )


def accounts(path: Path) -> set[str]:
    """Quién tiene algún permiso: `SY` es SYSTEM; `BA`, Administradores; `BU`, Usuarios."""
    return set(re.findall(r"\(A;[^)]*;;;([^)]+)\)", permissions(path)))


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
