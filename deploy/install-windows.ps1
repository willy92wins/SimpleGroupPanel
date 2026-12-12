<#
.SYNOPSIS
  Instala SimpleGroup Panel en el servidor Windows de DayZ: binario, panel.toml,
  tarea programada y regla de firewall.

.DESCRIPTION
  Se ejecuta en el servidor, desde la carpeta descomprimida del zip, en una
  PowerShell de administrador. Copia el contenido a C:\SGPanel (o -InstallDir);
  NO necesita Python. Volver a ejecutarlo actualiza el binario y la tarea sin
  perder la contraseña ni el certificado.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install-windows.ps1 -DayZDir "C:\DayZServer" -ProfileDir "C:\DayZServer\profiles"

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install-windows.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$DayZDir,
    [string]$ProfileDir,
    [string]$Mission = "dayzOffline.chernarusplus",
    [int]$Port = 8443,
    [string]$TaskName = "SimpleGroupPanel",
    [string]$BattlEyeCfg,
    [string]$InstallDir = "C:\SGPanel",
    [switch]$NoTask,
    [switch]$NoFirewall,
    [switch]$Uninstall,
    # Solo para pruebas automáticas: lee la contraseña de stdin en vez de Read-Host.
    [switch]$PasswordFromStdin
)

$ErrorActionPreference = "Stop"
$SourceDir = (Resolve-Path $PSScriptRoot).Path
$FirewallName = "SimpleGroup Panel ($TaskName)"

function Write-Step([string]$msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Warn([string]$msg) { Write-Host "AVISO: $msg" -ForegroundColor Yellow }
function Stop-Install([string]$msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Cadena TOML básica: escapa \ y "
function ConvertTo-TomlString([string]$s) {
    return '"' + ($s.Replace('\', '\\').Replace('"', '\"')) + '"'
}

function Write-Utf8NoBom([string]$path, [string]$text) {
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
}

# Solo Administradores (S-1-5-32-544) y SYSTEM (S-1-5-18); SIDs para no depender del idioma de Windows.
# Las banderas de herencia (OI)(CI) solo tienen sentido en una carpeta: aplicadas a un fichero,
# panel.toml se queda sin una ACE utilizable y `check-config` no puede leerlo.
function Set-PrivateAcl([string]$path) {
    $flags = ""
    if (Test-Path -LiteralPath $path -PathType Container) { $flags = "(OI)(CI)" }
    $rights = "${flags}F"
    & icacls $path /inheritance:r /grant:r "*S-1-5-32-544:$rights" "*S-1-5-18:$rights" | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Warn "icacls falló en $path (código $LASTEXITCODE)" }
}

# Validador del certificado del panel para Invoke-WebRequest: acepta SOLO el certificado
# cuya huella SHA-256 sea la de data\cert-fingerprint.txt. Se compila porque el callback
# tiene que ser un delegado .NET y un scriptblock de PowerShell 5.1 falla al invocarse
# durante el handshake TLS (la petición muere con «Error inesperado de envío»).
function Initialize-CertificatePinning {
    if ("SgpanelInstall.PanelTls" -as [type]) { return }
    Add-Type -Language CSharp -TypeDefinition @'
using System;
using System.Net.Security;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;

namespace SgpanelInstall
{
    public static class PanelTls
    {
        public static string Expected = null;

        private static bool Validate(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors errors)
        {
            if (certificate == null || String.IsNullOrEmpty(Expected)) return false;
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(certificate.GetRawCertData());
                StringBuilder text = new StringBuilder(hash.Length * 2);
                foreach (byte value in hash) text.Append(value.ToString("X2"));
                return String.Equals(text.ToString(), Expected, StringComparison.OrdinalIgnoreCase);
            }
        }

        public static RemoteCertificateValidationCallback Handler()
        {
            return new RemoteCertificateValidationCallback(Validate);
        }
    }
}
'@ | Out-Null
}

# ¿Responde el panel? HTTPS en loopback aceptando solo el certificado propio (huella fijada).
# No se usa curl.exe: en Windows valida con Schannel y contra el TLS propio del panel sale
# con 43/000 aunque el panel responda 200.
function Test-PanelHttps([string]$url, [string]$fingerprintFile) {
    if (-not (Test-Path -LiteralPath $fingerprintFile)) { return $false }
    $expected = ((Get-Content -LiteralPath $fingerprintFile -Raw) -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
    if ($expected.Length -ne 64) { return $false }
    Initialize-CertificatePinning
    [SgpanelInstall.PanelTls]::Expected = $expected
    $previousProtocol = [Net.ServicePointManager]::SecurityProtocol
    $previousCallback = [Net.ServicePointManager]::ServerCertificateValidationCallback
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    [Net.ServicePointManager]::ServerCertificateValidationCallback = [SgpanelInstall.PanelTls]::Handler()
    try {
        $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
        return ($response.StatusCode -eq 200)
    } catch {
        return $false
    } finally {
        [Net.ServicePointManager]::ServerCertificateValidationCallback = $previousCallback
        [Net.ServicePointManager]::SecurityProtocol = $previousProtocol
        [SgpanelInstall.PanelTls]::Expected = $null
    }
}

# Mata un panel en marcha de esta instalación para poder reemplazar el exe (actualizar sin reiniciar).
function Stop-PanelProcess {
    $target = [IO.Path]::GetFullPath((Join-Path $InstallDir "sgpanel-server.exe"))
    $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -eq "sgpanel-server.exe" }
    foreach ($proc in $procs) {
        $exePath = $proc.ExecutablePath
        if (-not $exePath) { continue }
        # Ruta exacta: C:\SGPanel no debe casar con C:\SGPanel2\sgpanel-server.exe.
        if ([string]::Equals([IO.Path]::GetFullPath($exePath), $target, [StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
            Write-Host "  Detenido sgpanel-server.exe (PID $($proc.ProcessId))"
        }
    }
}

if (-not $NoTask -or -not $NoFirewall -or $Uninstall) {
    if (-not (Test-Admin)) { Stop-Install "Ejecuta esta PowerShell como administrador (o usa -NoTask -NoFirewall)." }
}

if (-not (Test-Path $InstallDir)) {
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
}
$InstallDir = (Resolve-Path $InstallDir).Path
$ConfigPath = Join-Path $InstallDir "panel.toml"
$DataDir = Join-Path $InstallDir "data"
$Exe = Join-Path $InstallDir "sgpanel-server.exe"

if ($Uninstall) {
    Write-Step "Quitando tarea '$TaskName' y regla de firewall"
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    Stop-PanelProcess
    Get-NetFirewallRule -DisplayName $FirewallName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Write-Host "Hecho. panel.toml y data\ (certificado, panel.db, backups) se conservan en $InstallDir."
    exit 0
}

if (-not $DayZDir -or -not $ProfileDir) { Stop-Install "Faltan -DayZDir (carpeta del servidor) y -ProfileDir (carpeta de -profiles=)." }
$DayZDir = (Resolve-Path $DayZDir).Path
$ProfileDir = (Resolve-Path $ProfileDir).Path

# --- 1. Copia del binario a la carpeta de instalación (reejecutar = actualizar) ---
if ($InstallDir -ne $SourceDir) {
    Write-Step "Copiando el panel a $InstallDir"
    if (-not $NoTask) {
        if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        }
        Stop-PanelProcess
    }
    Get-ChildItem -LiteralPath $SourceDir -Force |
        Where-Object { ($_.Name -ne "panel.toml") -and ($_.Name -ne "data") } |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $InstallDir -Recurse -Force }
}
if (-not (Test-Path $Exe)) {
    Stop-Install "No encuentro sgpanel-server.exe en $InstallDir. Descomprime el zip completo antes de ejecutar install.cmd."
}

# --- 2. Rutas del servidor DayZ ---
Write-Step "Comprobando rutas del servidor DayZ"
$PlayersDb = Join-Path $DayZDir "mpmissions\$Mission\storage_1\players.db"
if (-not (Test-Path $PlayersDb)) { Write-Warn "No existe $PlayersDb. El panel mostrará players.db como no disponible hasta que exista." }
$GroupsJson = Join-Path $ProfileDir "SimpleGroup\groups.json"
if (-not (Test-Path $GroupsJson)) { Write-Warn "No existe $GroupsJson. ¿Es -ProfileDir la carpeta de -profiles= del servidor?" }
$adm = Get-ChildItem -Path $ProfileDir -Filter *.ADM -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($adm) { Write-Host "  Último .ADM: $($adm.Name)" } else { Write-Warn "No hay .ADM en $ProfileDir. ¿Arranca el servidor con -adminlog?" }

# --- 3. RCon desde la config de BattlEye ---
Write-Step "Buscando la config de BattlEye"
$rconPort = 0; $rconPassword = ""
$cfgCandidates = @()
if ($BattlEyeCfg) { $cfgCandidates += $BattlEyeCfg }
foreach ($dir in @((Join-Path $ProfileDir "BattlEye"), (Join-Path $DayZDir "battleye"), $ProfileDir)) {
    if (Test-Path $dir) {
        $cfgCandidates += Get-ChildItem -Path $dir -Filter "BEServer_x64*.cfg" -ErrorAction SilentlyContinue |
            Sort-Object @{ Expression = { $_.Name -like "*_active_*" } }, @{ Expression = "LastWriteTime"; Descending = $true } |
            ForEach-Object { $_.FullName }
    }
}
foreach ($cfgFile in $cfgCandidates) {
    if (-not (Test-Path $cfgFile)) { continue }
    foreach ($line in Get-Content -Path $cfgFile) {
        if ($line -match '^\s*RConPassword\s+(\S+)') { $rconPassword = $Matches[1] }
        if ($line -match '^\s*RConPort\s+(\d+)') { $rconPort = [int]$Matches[1] }
    }
    if ($rconPassword) { Write-Host "  RCon leído de $cfgFile (puerto $rconPort)"; break }
}
if (-not $rconPassword) { Write-Warn "No encontré RConPassword. Kick y reset quedarán denegados hasta rellenar [rcon] en panel.toml (o usa -BattlEyeCfg)." }
if ($rconPort -eq 0) { $rconPort = 2306; if ($rconPassword) { Write-Warn "Sin RConPort en la config; uso 2306." } }

# --- 4. Contraseña del panel y panel.toml ---
$passwordHash = ""
if (Test-Path $ConfigPath) {
    foreach ($line in Get-Content -Path $ConfigPath) {
        if ($line -match '^\s*password_hash\s*=\s*"(\$argon2[^"]+)"') { $passwordHash = $Matches[1] }
    }
    if ($passwordHash) { Write-Step "Conservo la contraseña del panel.toml existente" }
}
if (-not $passwordHash) {
    Write-Step "Contraseña del panel (la que usarán los admins)"
    if ($PasswordFromStdin) {
        $plain1 = [Console]::In.ReadLine()
        if (-not $plain1) { Stop-Install "Contraseña vacía." }
    } else {
        $p1 = Read-Host -AsSecureString "Nueva contraseña"
        $p2 = Read-Host -AsSecureString "Repite la contraseña"
        $plain1 = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p1))
        $plain2 = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p2))
        if (-not $plain1) { Stop-Install "Contraseña vacía." }
        if ($plain1 -ne $plain2) { Stop-Install "Las contraseñas no coinciden." }
        if ($plain1.Length -lt 12) { Write-Warn "Contraseña de menos de 12 caracteres: el panel queda expuesto a internet, usa una larga." }
        $plain2 = $null
    }
    # Por stdin, nunca como argumento (no queda en la lista de procesos).
    $passwordHash = ($plain1 | & $Exe hash-stdin).Trim()
    $plain1 = $null
    if (-not $passwordHash.StartsWith('$argon2')) { Stop-Install "No se pudo generar el hash de la contraseña." }
}

Write-Step "Escribiendo $ConfigPath"
$toml = @"
# Generado por install-windows.ps1 — se puede editar a mano.
[server]
bind = "0.0.0.0"
port = $Port
data_dir = $(ConvertTo-TomlString $DataDir)

[auth]
password_hash = $(ConvertTo-TomlString $passwordHash)
max_failures = 5
lockout_minutes = 15
session_hours = 12

[dayz]
profile_dir = $(ConvertTo-TomlString $ProfileDir)
players_db = $(ConvertTo-TomlString $PlayersDb)
adm_glob = "*.ADM"

[rcon]
host = "127.0.0.1"
port = $rconPort
password = $(ConvertTo-TomlString $rconPassword)

[reset]
mode = "delete"
"@
Write-Utf8NoBom $ConfigPath $toml
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
if (-not $NoTask) { Set-PrivateAcl $ConfigPath; Set-PrivateAcl $DataDir }

# Validación: el propio binario carga la config y comprueba que es servible.
& $Exe check-config --config $ConfigPath
if ($LASTEXITCODE -ne 0) { Stop-Install "panel.toml no valida (ver mensaje arriba)." }

# --- 5. Tarea programada (arranca con Windows, como SYSTEM, se reinicia si cae) ---
if (-not $NoTask) {
    Write-Step "Registrando la tarea programada '$TaskName'"
    $logPath = Join-Path $DataDir "panel.log"
    $cmdArgs = '/c ""' + $Exe + '" --config "' + $ConfigPath + '" >> "' + $logPath + '" 2>&1"'
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $cmdArgs -WorkingDirectory $InstallDir
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId "S-1-5-18" -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
        -Description "SimpleGroup Panel (HTTPS :$Port)" | Out-Null
    Start-ScheduledTask -TaskName $TaskName
}

# --- 6. Firewall ---
if (-not $NoFirewall) {
    Write-Step "Abriendo TCP $Port en el firewall de Windows"
    Get-NetFirewallRule -DisplayName $FirewallName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $FirewallName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Any | Out-Null
}

# --- 7. Comprobación final ---
if (-not $NoTask) {
    Write-Step "Esperando a que el panel responda"
    $fpFile = Join-Path $DataDir "cert-fingerprint.txt"
    $loginUrl = "https://127.0.0.1:$Port/login"
    $up = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        # El panel sirve su TLS propio y no tiene /healthz en modo servidor: se pide /login
        # por HTTPS aceptando solo su certificado (huella en data\cert-fingerprint.txt).
        if (Test-PanelHttps $loginUrl $fpFile) { $up = $true; break }
    }
    if (-not $up) { Stop-Install "El panel no responde en $loginUrl con el certificado de $fpFile. Mira $(Join-Path $DataDir 'panel.log')." }
    Write-Host ""
    Write-Host "Panel en marcha: https://<IP-publica-del-servidor>:$Port/login" -ForegroundColor Green
    if (Test-Path $fpFile) { Write-Host "Huella SHA-256 del certificado (pásala a los admins):"; Get-Content $fpFile }
    Write-Host "Si el servidor está detrás de un router o del firewall del proveedor, abre también allí TCP $Port."
} else {
    Write-Host ""
    Write-Host "Instalado sin tarea. Arranque manual:" -ForegroundColor Green
    Write-Host "  `"$Exe`" --config `"$ConfigPath`""
}
