<#
.SYNOPSIS
  Instala o actualiza SimpleGroup Panel en el servidor Windows de DayZ: binario,
  panel.toml, tarea programada y regla de firewall.

.DESCRIPTION
  Se ejecuta en el servidor, desde la carpeta descomprimida del zip, en una
  PowerShell de administrador. Copia el contenido a C:\SGPanel (o -InstallDir);
  NO necesita Python.

  Si en esa carpeta ya hay un panel.toml, ACTUALIZA: cambia el binario y deja el fichero
  como está, con una copia al lado (panel.toml.<fecha>.bak). Manda el fichero: -DayZDir,
  -ProfileDir y los demás valores no hacen falta. Vale también para un panel detrás de Caddy
  y para un central: su tarea se para y se arranca, sin cambiar la cuenta.

  Con -RewriteConfig guarda la copia y escribe panel.toml de nuevo, como en una instalación
  nueva: solo conserva la contraseña. No vale para un central ni para un panel detrás de Caddy.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install-windows.ps1 -DayZDir "C:\DayZServer" -ProfileDir "C:\DayZServer\profiles"

.EXAMPLE
  # Actualizar el que ya está instalado en C:\SGPanel.
  powershell -ExecutionPolicy Bypass -File install-windows.ps1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install-windows.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$DayZDir,
    [string]$ProfileDir,
    [string]$Mission = "dayzOffline.chernarusplus",
    [ValidateRange(0, 2147483647)][int]$InstanceId = 1,
    [int]$Port = 8443,
    [string]$TaskName = "SimpleGroupPanel",
    [string]$BattlEyeCfg,
    [string]$InstallDir = "C:\SGPanel",
    [switch]$NoTask,
    [switch]$NoFirewall,
    [switch]$RewriteConfig,
    [switch]$Uninstall,
    # Solo para pruebas automáticas: lee la contraseña de stdin en vez de Read-Host.
    [switch]$PasswordFromStdin
)

$ErrorActionPreference = "Stop"
$SourceDir = $PSScriptRoot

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

# --- Actualizar sin reescribir panel.toml (funciones iguales en los dos instaladores) ---

# Los permisos de un fichero o una carpeta, en SDDL. Sin Get-Acl ni Set-Acl, que fallan en la 5.1 abierta
# desde PowerShell 7; en la 7, estos métodos están en otra clase.
function Get-ExactAcl([string]$path) {
    $kind = if (Test-Path -LiteralPath $path -PathType Container) { "Directory" } else { "File" }
    $api = "System.IO.FileSystemAclExtensions" -as [type]
    if (-not $api) { $api = "System.IO.$kind" -as [type] }
    return $api::GetAccessControl((New-Object "IO.${kind}Info" $path), "Access").GetSecurityDescriptorSddlForm("Access")
}

# Deja en un fichero o una carpeta estos permisos y ninguno más. Sin icacls: en Windows Server 2025,
# `/inheritance:r` convierte en propios los permisos heredados en vez de quitarlos.
function Set-ExactAcl([string]$path, [string]$sddl) {
    $kind = if (Test-Path -LiteralPath $path -PathType Container) { "Directory" } else { "File" }
    $acl = New-Object "Security.AccessControl.${kind}Security"
    $acl.SetSecurityDescriptorSddlForm($sddl, "Access")
    $api = "System.IO.FileSystemAclExtensions" -as [type]
    if (-not $api) { $api = "System.IO.$kind" -as [type] }
    $api::SetAccessControl((New-Object "IO.${kind}Info" $path), $acl)
}

# Solo SYSTEM (SY) y Administradores (BA); en una carpeta, también para lo que tenga dentro (OICI).
function Set-PrivateAcl([string]$path) {
    $flags = if (Test-Path -LiteralPath $path -PathType Container) { "OICI" } else { "" }
    try { Set-ExactAcl $path "D:P(A;$flags;FA;;;SY)(A;$flags;FA;;;BA)" }
    catch { Write-Warn "No he podido limitar los permisos de ${path}: $($_.Exception.Message)" }
}

# Lo que dice un panel.toml según el propio panel, o $null si no es válido (el motivo sale por pantalla).
function Read-PanelConfig([string]$exe, [string]$path) {
    $json = & $exe check-config --config $path --json
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($json | Out-String | ConvertFrom-Json)
}

# standalone, central o agent; si el fichero no es válido, se busca en el texto.
function Get-ConfigRole($config, [string]$path) {
    if ($config) { return $config.role }
    if ([IO.File]::ReadAllText($path) -match '(?m)^\s*mode\s*=\s*["''](agent|central)["'']') { return $Matches[1] }
    return "standalone"
}

# Copia panel.toml a su lado y devuelve la ruta; si ya hay una copia igual, vale esa. Lleva la clave
# de RCon: tiene los permisos del original, y hasta entonces nadie más la puede abrir.
function Save-ConfigCopy([string]$path) {
    $bytes = [IO.File]::ReadAllBytes($path)
    $sddl = Get-ExactAcl $path
    foreach ($old in Get-ChildItem -LiteralPath (Split-Path -Parent $path) -Filter "panel.toml.*.bak") {
        if ([Convert]::ToBase64String([IO.File]::ReadAllBytes($old.FullName)) -ceq [Convert]::ToBase64String($bytes)) {
            Set-ExactAcl $old.FullName $sddl
            return $old.FullName
        }
    }
    $copy = "$path.$(Get-Date -Format 'yyyyMMdd-HHmmss').bak"
    $stream = [IO.File]::Open($copy, "CreateNew", "Write", "None")
    try {
        Set-ExactAcl $copy $sddl
        $stream.Write($bytes, 0, $bytes.Length)
    } finally { $stream.Dispose() }
    return $copy
}

# Los procesos de este exe, por ruta exacta: C:\SGPanel no debe casar con C:\SGPanel2\sgpanel-server.exe.
function Get-ProgramProcess([string]$exe) {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -eq "sgpanel-server.exe" -and $_.ExecutablePath -and
        [string]::Equals([IO.Path]::GetFullPath($_.ExecutablePath), [IO.Path]::GetFullPath($exe), [StringComparison]::OrdinalIgnoreCase)
    }
}

function Stop-Program([string]$exe) {
    foreach ($process in Get-ProgramProcess $exe) {
        Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
        Wait-Process -Id $process.ProcessId -Timeout 15 -ErrorAction SilentlyContinue
        Write-Host "  Detenido $exe (PID $($process.ProcessId))"
    }
}

# La tarea que arranca este exe, se llame como se llame, o $null si no hay. Antes la que está en marcha
# y la última la deshabilitada. Si no está claro quién lo arranca, para: otra tarea lo pondría dos veces.
function Find-InstalledTask([string]$exe) {
    $folder = Split-Path -Parent $exe
    $task = Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object {
        @($_.Actions | Where-Object {
            $command = "$($_.Execute) $($_.Arguments)".Replace('/', '\')
            $command.IndexOf($exe, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
                ("$($_.WorkingDirectory)".Replace('/', '\').TrimEnd('\') -eq $folder -and $command -match 'sgpanel-server\.exe')
        })
    } | Sort-Object { $_.State -ne "Running" }, { $_.State -eq "Disabled" }, { $_.TaskName -ne $TaskName } | Select-Object -First 1
    if ($task -and $task.State -eq "Disabled") {
        Stop-Install "La tarea '$($task.TaskName)' arranca $exe, pero está deshabilitada. Habilítala y repite, o pasa -NoTask si ya se arranca de otra forma. No he tocado nada."
    }
    if ($task) { return $task }
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-Install "La tarea '$TaskName' no arranca ${exe}. Pasa otro -TaskName, o -NoTask si se arranca de otra forma. No he tocado nada."
    }
    if (Get-ProgramProcess $exe) {
        Stop-Install "$exe está en marcha, pero no encuentro la tarea que lo arranca. Si lo abriste a mano, ciérralo y repite; si lo arranca otra cosa, páralo y repite con -NoTask. No he tocado nada."
    }
}

# Para la tarea y espera a que termine: con `IgnoreNew`, arrancarla antes no hace nada.
function Stop-InstalledTask($task) {
    $task | Stop-ScheduledTask -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt 20; $i++) {
        if ((Get-ScheduledTask -TaskPath $task.TaskPath -TaskName $task.TaskName).State -ne "Running") { return }
        Start-Sleep -Milliseconds 500
    }
    Stop-Install "La tarea '$($task.TaskName)' sigue en marcha después de pararla, así que no he cambiado el programa. Párala en el Programador de tareas y repite."
}

# Deja el programa nuevo al lado del que hay (.new), que sigue en marcha. Si no cabe, no queda a medias.
function Copy-NewProgram([string]$from, [string]$exe) {
    try { Copy-Item -LiteralPath $from -Destination "$exe.new" -Force }
    catch {
        $why = $_.Exception.Message.Trim()
        Remove-Item -LiteralPath "$exe.new" -Force -ErrorAction SilentlyContinue
        Stop-Install "No he podido copiar el programa nuevo: $why No he parado nada: lo que hubiera sigue en marcha."
    }
}

# Pone en su sitio el programa nuevo. Si no puede, vuelve el de antes y se arranca otra vez su tarea:
# un fallo al actualizar no deja el panel parado.
function Switch-Program([string]$exe, $task) {
    $old = "$exe.old"
    try {
        # Recién parado, el programa puede tardar unas décimas en soltar su fichero: se insiste 5 segundos.
        for ($i = 1; Test-Path -LiteralPath $exe; $i++) {
            try {
                # Windows deja cambiar de nombre un programa en marcha, y se rompería. Abrirlo para escribir, no.
                [IO.File]::Open($exe, "Open", "ReadWrite", "ReadWrite, Delete").Dispose()
                Set-ExactAcl "$exe.new" (Get-ExactAcl $exe)
                Move-Item -LiteralPath $exe -Destination $old -Force
            } catch {
                if ($i -ge 20) { throw }
                Start-Sleep -Milliseconds 250
            }
        }
        try { Move-Item -LiteralPath "$exe.new" -Destination $exe }
        catch {
            if (Test-Path -LiteralPath $old) { Move-Item -LiteralPath $old -Destination $exe }
            throw
        }
        Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue
    } catch {
        $why = $_.Exception.Message.Trim()
        Remove-Item -LiteralPath "$exe.new" -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $exe)) { Stop-Install "No he podido dejar el programa en ${exe}: $why Repite la instalación." }
        if ($task -and $task.State -eq "Running") { $task | Start-ScheduledTask }
        Stop-Install "No he podido cambiar ${exe}: $why Sigue el de antes: si está en marcha o algo lo tiene abierto, ciérralo y repite."
    }
}

# Dice qué va a cambiar. El instalador se copia a la carpeta del panel, y desde allí no trae programa nuevo.
function Show-UpdatePlan([string]$dir, [bool]$newProgram) {
    if ($newProgram) { Write-Step "Ya está instalado en ${dir}: actualizo el programa y dejo panel.toml como está"; return }
    Write-Step "Ya está instalado en ${dir}: dejo panel.toml como está"
    Write-Warn "Este instalador está en esa misma carpeta y usa el programa que hay en ella. Para poner otro, descomprime el zip nuevo en otra carpeta y ejecuta el suyo."
}

# Al actualizar manda panel.toml: los valores que se pasan no se usan, y se dice.
function Show-UnusedParameters($passed, [string[]]$names, [bool]$canRewrite) {
    $unused = @($names | Where-Object { $passed.ContainsKey($_) } | ForEach-Object { "-$_" })
    if ($unused) {
        $or = if ($canRewrite) { ", o repite con -RewriteConfig para escribirlo de nuevo" }
        Write-Warn "No uso $($unused -join ', '): vale lo que dice panel.toml. Para cambiarlo, edítalo y reinicia la tarea$or."
    }
}

# Avisa si los demás usuarios del equipo tienen permiso propio (no heredado) para abrir esto: así lo dejaban
# los instaladores de antes en Windows Server 2025. Actualizar no cambia permisos: dice cómo quitarlo.
function Show-OpenToUsers([string[]]$paths) {
    foreach ($path in $paths | Where-Object { $_ -and (Test-Path -LiteralPath $_) }) {
        try { $sddl = Get-ExactAcl $path } catch { continue }  # si no se dejan ni leer, no están abiertos a todos
        if ($sddl -notmatch '\(A;(OI|CI|NP|IO)*;[^;]*;;;(BU|AU)\)') { continue }
        $target = if (Test-Path -LiteralPath $path -PathType Container) { $path } else { "$path*" }  # con sus copias
        Write-Warn "Cualquier usuario de este equipo puede abrir $path, que lleva claves. Para quitárselo, en una consola de administrador:"
        Write-Host "  icacls `"$target`" /remove:g `"*S-1-5-32-545`" `"*S-1-5-11`""
    }
}

# --- Fin de las funciones comunes ---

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

# ¿Responde un panel que sirve HTTP detrás de un proxy (Caddy)?
function Test-PanelHttp([string]$url) {
    try { return ((Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200) } catch { return $false }
}

if (-not $NoTask -or -not $NoFirewall -or $Uninstall) {
    if (-not (Test-Admin)) { Stop-Install "Ejecuta esta PowerShell como administrador (o usa -NoTask -NoFirewall)." }
}

if (-not (Test-Path -LiteralPath $InstallDir)) {
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
}
$InstallDir = (Resolve-Path -LiteralPath $InstallDir).ProviderPath
$ConfigPath = Join-Path $InstallDir "panel.toml"
$DataDir = Join-Path $InstallDir "data"
$Exe = Join-Path $InstallDir "sgpanel-server.exe"

if ($Uninstall) {
    Write-Step "Quitando tarea '$TaskName' y regla de firewall"
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    Stop-Program $Exe
    Get-NetFirewallRule -DisplayName "SimpleGroup Panel ($TaskName)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Write-Host "Hecho. panel.toml y data\ (certificado, panel.db, backups) se conservan en $InstallDir."
    exit 0
}

# --- 1. ¿Instalación nueva o actualización? ---
$NewExe = Join-Path $SourceDir "sgpanel-server.exe"
if (-not (Test-Path -LiteralPath $NewExe)) {
    Stop-Install "No encuentro sgpanel-server.exe en $SourceDir. Descomprime el zip completo antes de ejecutar install.cmd."
}
$Config = $null
if (Test-Path -LiteralPath $ConfigPath) {
    $Config = Read-PanelConfig $NewExe $ConfigPath
    $role = Get-ConfigRole $Config $ConfigPath
    if ($role -eq "agent") {
        Stop-Install "En $InstallDir hay un agente, no un panel: se actualiza con install-agent.ps1. No he tocado nada."
    }
    # Lo que se perdería al escribirlo de nuevo como un panel local. Si no es válido, se busca en el texto.
    $behindCaddy = $Config.tls -eq "proxy" -or [IO.File]::ReadAllText($ConfigPath) -match '(?m)^\s*tls\s*=\s*["'']proxy["'']'
    $loses = if ($role -eq "central") { "hay un central y -RewriteConfig borraría sus servidores y agentes" }
        elseif ($behindCaddy) { "hay un panel detrás de Caddy y -RewriteConfig lo dejaría con contraseña y abierto a internet" }
    if ($loses -and $RewriteConfig) { Stop-Install "En $InstallDir $loses. Repite sin -RewriteConfig. No he tocado nada." }
    if (-not $Config -and -not $RewriteConfig) {
        $or = if (-not $loses) { ", o usa -RewriteConfig para escribirlo como en una instalación nueva" }
        Stop-Install "$ConfigPath no es válido (el motivo está arriba). Corrígelo y repite$or. No he tocado nada."
    }
}
$Keep = $Config -and -not $RewriteConfig
$SameFolder = $Exe -eq $NewExe

if (-not $Keep) {
    if (-not $DayZDir -or -not $ProfileDir) { Stop-Install "Faltan -DayZDir (carpeta del servidor) y -ProfileDir (carpeta de -profiles=)." }
    $DayZDir = (Resolve-Path -LiteralPath $DayZDir).ProviderPath
    $ProfileDir = (Resolve-Path -LiteralPath $ProfileDir).ProviderPath
}

# Al actualizar, la tarea también se queda como está: con su nombre y su cuenta.
$Task = $null
if ((Test-Path -LiteralPath $ConfigPath) -and -not $NoTask) {
    $Task = Find-InstalledTask $Exe
    if ($Task) { $TaskName = $Task.TaskName }
}
$NewTask = -not $NoTask -and -not ($Keep -and $Task)
$FirewallName = "SimpleGroup Panel ($TaskName)"

if (Test-Path -LiteralPath $ConfigPath) {
    # Si la tarea se registra más abajo, panel.toml se hace privado antes de copiarlo.
    if ($NewTask) { Set-PrivateAcl $ConfigPath }
    $copy = Save-ConfigCopy $ConfigPath
    if ($Keep) { Show-UpdatePlan $InstallDir (-not $SameFolder) }
    Write-Host "  Copia de panel.toml: $copy"
}
if ($Keep) {
    Show-UnusedParameters $PSBoundParameters @("DayZDir", "ProfileDir", "Mission", "InstanceId", "Port", "BattlEyeCfg") (-not $loses)
    Show-OpenToUsers @($ConfigPath, $Config.data_dir)
}

# --- 2. Copia del binario a la carpeta de instalación ---
if (-not $SameFolder) {
    # Se copia todo antes de parar el panel: si algo falla, sigue en marcha como estaba.
    Write-Step "Copiando el panel a $InstallDir"
    Get-ChildItem -LiteralPath $SourceDir -Force |
        Where-Object { $_.Name -notin @("panel.toml", "data", "sgpanel-server.exe") } |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $InstallDir -Recurse -Force }
    Copy-NewProgram $NewExe $Exe
}
if (-not $NoTask) {
    if ($Task) { Stop-InstalledTask $Task }
    elseif (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    }
    Stop-Program $Exe
}
if (-not $SameFolder) { Switch-Program $Exe $Task }

if (-not $Keep) {
    # --- 3. Rutas del servidor DayZ ---
    Write-Step "Comprobando rutas del servidor DayZ"
    $PlayersDb = Join-Path $DayZDir "mpmissions\$Mission\storage_$InstanceId\players.db"
    if (-not (Test-Path -LiteralPath $PlayersDb)) { Write-Warn "No existe $PlayersDb. El panel mostrará players.db como no disponible hasta que exista." }
    $GroupsJson = Join-Path (Split-Path -Parent $PlayersDb) "SimpleGroup\groups.json"
    if (-not (Test-Path -LiteralPath $GroupsJson)) { Write-Warn "No existe $GroupsJson. Comprueba -Mission e -InstanceId si el guardado ya tiene grupos." }
    $adm = Get-ChildItem -LiteralPath $ProfileDir -Filter *.ADM -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($adm) { Write-Host "  Último .ADM: $($adm.Name)" } else { Write-Warn "No hay .ADM en $ProfileDir. ¿Arranca el servidor con -adminlog?" }

    # --- 4. RCon desde la config de BattlEye ---
    Write-Step "Buscando la config de BattlEye"
    $rconPort = 0; $rconPassword = ""
    $cfgCandidates = @()
    if ($BattlEyeCfg -and (Test-Path -LiteralPath $BattlEyeCfg)) { $cfgCandidates += $BattlEyeCfg }
    elseif ($BattlEyeCfg) { $cfgCandidates += @(Resolve-Path $BattlEyeCfg -ErrorAction SilentlyContinue | ForEach-Object { $_.ProviderPath }) }
    foreach ($dir in @((Join-Path $ProfileDir "BattlEye"), (Join-Path $DayZDir "battleye"), $ProfileDir)) {
        if (Test-Path -LiteralPath $dir) {
            $cfgCandidates += Get-ChildItem -LiteralPath $dir -Filter "BEServer_x64*.cfg" -ErrorAction SilentlyContinue |
                Sort-Object @{ Expression = { $_.Name -like "*_active_*" } }, @{ Expression = "LastWriteTime"; Descending = $true } |
                ForEach-Object { $_.FullName }
        }
    }
    foreach ($cfgFile in $cfgCandidates) {
        foreach ($line in Get-Content -LiteralPath $cfgFile) {
            if ($line -match '^\s*RConPassword\s+(\S+)') { $rconPassword = $Matches[1] }
            if ($line -match '^\s*RConPort\s+(\d+)') { $rconPort = [int]$Matches[1] }
        }
        if ($rconPassword) { Write-Host "  RCon leído de $cfgFile (puerto $rconPort)"; break }
    }
    if (-not $rconPassword) { Write-Warn "No encontré RConPassword. Kick y reset quedarán denegados hasta rellenar [rcon] en panel.toml (o usa -BattlEyeCfg)." }
    if ($rconPort -eq 0) { $rconPort = 2306; if ($rconPassword) { Write-Warn "Sin RConPort en la config; uso 2306." } }

    # --- 5. Contraseña del panel y panel.toml ---
    $passwordHash = ""
    if (Test-Path -LiteralPath $ConfigPath) {
        foreach ($line in Get-Content -LiteralPath $ConfigPath) {
            if ($line -match '^\s*password_hash\s*=\s*["''](\$argon2[^"'']+)["'']') { $passwordHash = $Matches[1] }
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
    if (-not $NoTask) { Set-PrivateAcl $ConfigPath }

    # Validación: el propio binario carga la config y comprueba que es servible.
    $Config = Read-PanelConfig $Exe $ConfigPath
    if (-not $Config) { Stop-Install "panel.toml no valida (ver mensaje arriba)." }
}

# --- 6. Tarea programada (arranca con Windows, como SYSTEM, se reinicia si cae) ---
$DataDir = $Config.data_dir
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
if ($Task -and -not $NewTask) {
    Write-Step "Arrancando la tarea '$TaskName' con la cuenta que tenía ($($Task.Principal.UserId))"
    $Task | Start-ScheduledTask
} elseif ($NewTask) {
    Write-Step "Registrando la tarea programada '$TaskName'"
    Set-PrivateAcl $DataDir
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
        -Description "SimpleGroup Panel ($($Config.url))" | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    if ($Config.tls -eq "proxy") {
        Write-Warn "La tarea corre como SYSTEM. Para pasarla a la cuenta sin privilegios de la guía: New-PanelServiceAccount.ps1 (DEPLOY.md, apartado 5)."
    }
}

# --- 7. Firewall (nada que abrir si el panel solo escucha en esta máquina) ---
$Port = $Config.port
if (-not $NoFirewall -and -not $Config.loopback) {
    $rule = Get-NetFirewallRule -DisplayName $FirewallName -ErrorAction SilentlyContinue
    if ($Keep -and $rule) {
        # Puede estar limitada a unas IP: solo se le pone el puerto de panel.toml.
        $rule | Set-NetFirewallRule -Protocol TCP -LocalPort $Port
    } elseif ($Keep) {
        Write-Warn "No está la regla de firewall '$FirewallName' y al actualizar no la creo. Si los admins entran desde fuera, abre TCP $Port."
    } else {
        Write-Step "Abriendo TCP $Port en el firewall de Windows"
        if ($rule) { $rule | Remove-NetFirewallRule }
        New-NetFirewallRule -DisplayName $FirewallName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Any | Out-Null
    }
}

# --- 8. Comprobación final ---
if (-not $NoTask) {
    Write-Step "Esperando a que el panel responda"
    $fpFile = Join-Path $DataDir "cert-fingerprint.txt"
    $loginUrl = "$($Config.url)/login"
    $proxied = $Config.tls -eq "proxy"
    $up = $false
    for ($i = 0; $i -lt 30 -and -not $up; $i++) {
        Start-Sleep -Seconds 1
        # El panel no tiene /healthz en modo servidor: se pide /login. Con su TLS propio se
        # acepta solo su certificado (huella en data\cert-fingerprint.txt).
        if ($proxied) { $up = Test-PanelHttp $loginUrl } else { $up = Test-PanelHttps $loginUrl $fpFile }
    }
    if (-not $up) {
        $how = if ($proxied) { "" } else { " con el certificado de $fpFile" }
        Stop-Install "El panel no responde en $loginUrl$how. Mira $(Join-Path $DataDir 'panel.log')."
    }
    Write-Host ""
    if ($proxied) {
        Write-Host "Panel en marcha detrás del proxy: $($Config.public_url)" -ForegroundColor Green
    } else {
        Write-Host "Panel en marcha: https://<IP-publica-del-servidor>:$Port/login" -ForegroundColor Green
        if (Test-Path -LiteralPath $fpFile) { Write-Host "Huella SHA-256 del certificado (pásala a los admins):"; Get-Content -LiteralPath $fpFile }
        Write-Host "Si el servidor está detrás de un router o del firewall del proveedor, abre también allí TCP $Port."
    }
} else {
    Write-Host ""
    Write-Host "Instalado sin tarea. Arranque manual:" -ForegroundColor Green
    Write-Host "  `"$Exe`" --config `"$ConfigPath`""
}
