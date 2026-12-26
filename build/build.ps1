<#
.SYNOPSIS
  Construye los dos zip de distribución: servidor (PyInstaller --onefile) y
  cliente portable, ambos sin Python en la máquina destino.

.DESCRIPTION
  Crea build\.venv-build desde cero, instala PyInstaller y el paquete, y
  deja dist\SGPanel-Server-<ver>.zip y dist\SGPanel-Client-<ver>.zip.
  Funciona con Windows PowerShell 5.1. No instala nada a nivel global.

  El CI empaqueta con este mismo script, y lo que se publica tiene que llevar lo mismo que
  prueba él: el Python de build\.python-version y ningún otro, y las librerías de hoy, no las
  de la construcción anterior.

.PARAMETER BasePython
  El python.exe de esa versión, si el del PATH es otro.
#>
[CmdletBinding()]
param([string]$BasePython = "python")

$ErrorActionPreference = "Stop"

$BuildDir = (Resolve-Path $PSScriptRoot).Path
$Root = (Resolve-Path (Join-Path $BuildDir "..")).Path
$Venv = Join-Path $BuildDir ".venv-build"
$Python = Join-Path $Venv "Scripts\python.exe"
$Work = Join-Path $BuildDir "work"
$Stage = Join-Path $Work "stage"
$PyiDist = Join-Path $Work "pyi-dist"
$SpecDir = Join-Path $Work "spec"
$Dist = Join-Path $Root "dist"

$Version = "2.0.0a31"
$initText = Get-Content -Raw (Join-Path $Root "sgpanel\__init__.py")
if ($initText -match '__version__\s*=\s*"([^"]+)"') { $Version = $Matches[1] }

function Step([string]$msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }
function Fail([string]$msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

Step "Preparando el venv de build"
$wanted = (Get-Content -Raw -LiteralPath (Join-Path $BuildDir ".python-version")).Trim()
$found = try { & $BasePython -c "import platform; print(platform.python_version())" } catch { }
if ($found -ne $wanted) {
    $what = if ($found) { "es la $found" } else { "no arranca" }
    Fail ("hace falta Python $wanted y '$BasePython' $what. Descomprime en una carpeta " +
        "https://www.python.org/ftp/python/$wanted/python-$wanted-amd64.zip y repite con " +
        "-BasePython <esa carpeta>\python.exe")
}
if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
& $BasePython -m venv $Venv
if ($LASTEXITCODE -ne 0) { Fail "no se pudo crear $Venv" }

Step "Instalando PyInstaller y el paquete"
& $Python -m pip install --disable-pip-version-check --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Fail "pip upgrade falló" }
& $Python -m pip install --disable-pip-version-check --quiet pyinstaller
if ($LASTEXITCODE -ne 0) { Fail "pip install pyinstaller falló" }
& $Python -m pip install --disable-pip-version-check --quiet --upgrade $Root
if ($LASTEXITCODE -ne 0) { Fail "pip install del paquete falló" }
& $Python -m PyInstaller --version

Step "Limpiando salidas anteriores"
if (Test-Path $Work) { Remove-Item -Recurse -Force $Work }
if (-not (Test-Path $Dist)) { New-Item -ItemType Directory -Force -Path $Dist | Out-Null }
foreach ($old in @("SGPanel-Server-$Version.zip", "SGPanel-Client-$Version.zip")) {
    $oldPath = Join-Path $Dist $old
    if (Test-Path $oldPath) { Remove-Item -Force $oldPath }
}
New-Item -ItemType Directory -Force -Path $PyiDist | Out-Null
New-Item -ItemType Directory -Force -Path $SpecDir | Out-Null

Step "Compilando sgpanel-server.exe (--onefile --console)"
& $Python -m PyInstaller --noconfirm --clean --onefile --console `
    --name "sgpanel-server" `
    --distpath $PyiDist `
    --workpath (Join-Path $Work "pyi-server") `
    --specpath $SpecDir `
    --paths $Root `
    --collect-all uvicorn `
    --collect-data tzdata `
    --add-data "$Root\sgpanel\static;sgpanel\static" `
    (Join-Path $BuildDir "entry_server.py")
if ($LASTEXITCODE -ne 0) { Fail "PyInstaller (servidor) falló" }

Step "Compilando sgpanel-client.exe (--onefile --windowed)"
& $Python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name "sgpanel-client" `
    --distpath $PyiDist `
    --workpath (Join-Path $Work "pyi-client") `
    --specpath $SpecDir `
    --paths $Root `
    --hidden-import sgpanel.gamemap `
    (Join-Path $BuildDir "entry_client.py")
if ($LASTEXITCODE -ne 0) { Fail "PyInstaller (cliente) falló" }

Step "Montando zips"
$ServerStage = Join-Path $Stage "SGPanel-Server"
$ClientStage = Join-Path $Stage "SGPanel-Client"
New-Item -ItemType Directory -Force -Path $ServerStage | Out-Null
New-Item -ItemType Directory -Force -Path $ClientStage | Out-Null

Copy-Item -LiteralPath (Join-Path $PyiDist "sgpanel-server.exe") -Destination $ServerStage -Force
Copy-Item -LiteralPath (Join-Path $Root "deploy\install-windows.ps1") -Destination $ServerStage -Force
# 2.0: agente por servidor (docs/INSTALAR-2.0.md).
Copy-Item -LiteralPath (Join-Path $Root "deploy\install-agent.ps1") -Destination $ServerStage -Force
Copy-Item -LiteralPath (Join-Path $Root "docs\INSTALAR-2.0.md") -Destination $ServerStage -Force
Copy-Item -LiteralPath (Join-Path $Root "deploy\install.cmd") -Destination $ServerStage -Force
Copy-Item -LiteralPath (Join-Path $Root "deploy\uninstall.cmd") -Destination $ServerStage -Force
Copy-Item -LiteralPath (Join-Path $Root "deploy\LEEME.txt") -Destination $ServerStage -Force
# Zonas de botín de Chernarus, con su licencia: el instalador las deja junto a panel.toml.
$Maps = Join-Path $ServerStage "maps"
New-Item -ItemType Directory -Force -Path $Maps | Out-Null
Copy-Item -LiteralPath (Join-Path $Root "maps\chernarus-loot") -Destination $Maps -Recurse -Force
# V3: despliegue tras Caddy (DEPLOY.md lo sigue el dueño en el servidor, sin el repo a mano).
$V3Deploy = Join-Path $ServerStage "v3-deploy"
New-Item -ItemType Directory -Force -Path $V3Deploy | Out-Null
foreach ($f in @("Caddyfile", "DEPLOY.md", "New-PanelServiceAccount.ps1")) {
    Copy-Item -LiteralPath (Join-Path $Root "deploy\$f") -Destination $V3Deploy -Force
}
Copy-Item -LiteralPath (Join-Path $Root "panel.example.toml") -Destination $V3Deploy -Force

Copy-Item -LiteralPath (Join-Path $PyiDist "sgpanel-client.exe") -Destination $ClientStage -Force

$ServerZip = Join-Path $Dist "SGPanel-Server-$Version.zip"
$ClientZip = Join-Path $Dist "SGPanel-Client-$Version.zip"
foreach ($pair in @(@($ServerStage, $ServerZip), @($ClientStage, $ClientZip))) {
    & $Python (Join-Path $BuildDir "make_zip.py") $pair[0] $pair[1]
    if ($LASTEXITCODE -ne 0) { Fail "no se pudo crear $($pair[1])" }
}

Step "Hecho (v$Version)"
foreach ($zip in @($ServerZip, $ClientZip)) {
    $size = (Get-Item -LiteralPath $zip).Length
    Write-Host ("  {0}  ({1:N1} MB)" -f $zip, ($size / 1MB))
}
exit 0
