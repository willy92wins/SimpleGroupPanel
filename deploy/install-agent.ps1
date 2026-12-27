<#
.SYNOPSIS
  Instala o actualiza el AGENTE del Panel 2.0 en la máquina de un servidor DayZ: binario,
  token, panel.toml, tarea programada y comprobación de que publica en el central.

.DESCRIPTION
  Se ejecuta en la máquina del servidor DayZ, desde la carpeta descomprimida del zip
  SGPanel-Server, en una PowerShell de administrador. NO necesita Python ni abrir puertos:
  el agente solo hace conexiones salientes HTTPS al central y responde /healthz en loopback.

  - Convive con el panel local (C:\SGPanel) y con OTROS agentes de esta misma máquina:
    cada -ServerId tiene su carpeta (C:\SGPanel-Agent-<id>), su tarea
    (SimpleGroupPanel-Agent-<id>), su puerto (el primero libre desde 8444) y su id de
    agente (agent-<equipo>-<id>). Así dos agentes no chocan con solo cambiar -ServerId.
  - Un agente instalado con los valores de la 2.0 (C:\SGPanel-Agent, tarea
    SimpleGroupPanel-Agent, puerto 8444) se reconoce por el server_id de su panel.toml:
    reejecutar con el mismo -ServerId lo actualiza donde está, sin duplicarlo.
  - Si la carpeta de destino ya tiene un agente de OTRO servidor, el script se niega y
    dice qué parámetros cambiar (-InstallDir, -TaskName, -Port y -AgentId).
  - Al instalar cierra la carpeta antes de copiar nada: solo Administradores y SYSTEM pueden abrirla, y se para si no
    puede o si dentro hay algo de otra cuenta o un enlace. Al actualizar no cambia permisos: si está abierta, avisa y
    da las órdenes.
  - El token se genera aquí y no se imprime nunca; al final se imprime el bloque
    [[servers]] + [[agents]] (con el sha256 del token) para pegar en el panel.toml del central.
  - Si el agente ya está instalado, lo ACTUALIZA: cambia el binario y deja panel.toml como
    está, con una copia al lado (panel.toml.<fecha>.bak). Basta con -ServerId o -InstallDir:
    manda el fichero. Conserva el token (salvo -RotateToken) y la tarea con su cuenta.
  - Con -RewriteConfig guarda la copia y escribe panel.toml de nuevo, como en una instalación
    nueva: solo conserva el puerto, el id y el token.
  - [map] world_size sale de -WorldSize o, si no se da, de la tabla de mapas conocidos;
    con un mapa que no está en la tabla hay que pasar -WorldSize.

.PARAMETER ServerId
  Identificador corto y único del servidor (minúsculas, cifras, '-' y '_'). Es la base de
  los valores por defecto de -InstallDir, -TaskName y -AgentId.

.PARAMETER WorldSize
  Tamaño del mundo en metros (lo usa el central para colocar las posiciones en el mapa).
  Si no se da: chernarusplus 15360, enoch 12800, namalsk 12800. Para cualquier otro mapa
  es obligatorio.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install-agent.ps1 `
    -DayZDir "C:\DayZServer" -ProfileDir "C:\DayZServer\profiles" `
    -CentralUrl "https://panel.example.duckdns.org" -ServerId "nexo-1" -ServerName "Nexo Chernarus"

.EXAMPLE
  # Segundo agente en la misma máquina con otro -ServerId: carpeta, tarea, puerto e id salen de él.
  powershell -ExecutionPolicy Bypass -File install-agent.ps1 `
    -DayZDir "C:\DayZServer2" -ProfileDir "C:\DayZServer2\profiles" `
    -CentralUrl "https://panel.example.duckdns.org" -ServerId "nexo-2" -Mission "dayzOffline.namalsk"

.EXAMPLE
  # Actualizar un agente ya instalado.
  powershell -ExecutionPolicy Bypass -File install-agent.ps1 -ServerId nexo-1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install-agent.ps1 -ServerId nexo-1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$DayZDir,
    [string]$ProfileDir,
    [string]$CentralUrl,
    [string]$ServerId,
    [string]$ServerName,
    # Por defecto: el del panel.toml existente o agent-<equipo>-<ServerId>.
    [string]$AgentId,
    [string]$Mission = "dayzOffline.chernarusplus",
    [ValidateRange(0, 2147483647)][int]$InstanceId = 1,
    [string]$Map,
    # 0 o sin valor: el del panel.toml existente o el primero libre desde 8444.
    [int]$Port = 0,
    # Por defecto: SimpleGroupPanel-Agent-<ServerId> (SimpleGroupPanel-Agent en un agente de la 2.0).
    [string]$TaskName,
    # 0 o sin valor: la tabla de mapas conocidos (chernarusplus 15360, enoch 12800, namalsk 12800).
    [int]$WorldSize = 0,
    [string]$BattlEyeCfg,
    # Por defecto: C:\SGPanel-Agent-<ServerId> (C:\SGPanel-Agent en un agente de la 2.0).
    [string]$InstallDir,
    [switch]$RotateToken,
    [switch]$RewriteConfig,
    [switch]$NoTask,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$SourceDir = $PSScriptRoot

# Valores de la 2.0: se siguen reconociendo para actualizar un agente ya instalado.
$LegacyInstallDir = "C:\SGPanel-Agent"
$LegacyTaskName = "SimpleGroupPanel-Agent"
$FirstPort = 8444

# Tamaño del mundo por mapa (metros). Si el mapa no está aquí, hace falta -WorldSize.
$WorldSizes = @{
    "chernarusplus" = 15360
    "enoch" = 12800
    "namalsk" = 12800
}

function Write-Step([string]$msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Warn([string]$msg) { Write-Host "AVISO: $msg" -ForegroundColor Yellow }
function Stop-Install([string]$msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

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

# Al parar su tarea, el programa se cierra solo en un par de segundos: acaba lo que tenga a medias y borra su carpeta temporal.
# Si no lo hace, se corta.
function Stop-Program([string]$exe) {
    for ($i = 0; $i -lt 20 -and (Get-ProgramProcess $exe); $i++) { Start-Sleep -Milliseconds 500 }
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

# Los argumentos de cmd.exe en la tarea: el programa y, cuando se cierra, otra vez a los 5 segundos. Los reinicios de la tarea no
# sirven para eso: solo cuentan si Windows no consigue arrancarla. Al pararla se cierra también el bucle, y no vuelve.
function Get-TaskArguments([string]$command) {
    return '/c "for /l %i in (0,0,1) do @(' + $command + ' & ' + [Environment]::SystemDirectory + '\ping.exe -n 6 127.0.0.1 >nul)"'
}

# Las tareas de antes no arrancaban otra vez el programa si se caía: se les cambian los argumentos, y lo demás se queda como está.
# Las que guardan una contraseña no se dejan cambiar sin ella, y las que no son como las del instalador no se tocan: se dice qué hacer.
# $command es lo que ejecutaría una tarea nueva, y $order, si la hay, la orden que registra otra vez esta.
function Update-InstalledTask($task, [string]$command, [string]$order) {
    $action = @($task.Actions)[0]
    if ($action.Arguments -match '^/c "for /l ') { return }
    $why = "no es como la que pone el instalador"
    if ($action.Arguments -match '^/c "("[^"]+" --config "[^"]+" >> "[^"]+" 2>&1)"$') {
        $command = $Matches[1]
        $why = "Windows pide la contraseña de $($task.Principal.UserId)"
        if ($task.Principal.LogonType -notmatch "Password|S4U") {
            try {
                $action.Arguments = Get-TaskArguments $command
                $task | Set-ScheduledTask -ErrorAction Stop | Out-Null
                return
            } catch { $why = $_.Exception.Message.Trim().TrimEnd('.') }
        }
    }
    Write-Warn "Si el programa se cae, puede que la tarea '$($task.TaskName)' no lo arranque otra vez, y no he podido cambiarla: $why."
    if ($order) { Write-Host "  Cuando esto acabe, ejecuta en una consola de administrador:`n  $order" }
    else { Write-Host "  En el Programador de tareas, su acción tiene que ser cmd.exe con estos argumentos:`n  $(Get-TaskArguments $command)" }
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

# La cuenta que arranca el programa, si no es SYSTEM: puede estar usando los permisos que se quitan a los demás.
function Get-TaskAccount($task) {
    $account = $task.Principal.UserId
    if (-not $account) { $account = "<la cuenta que lo arranca>" }
    if ($account -ne "SYSTEM") { return $account }
}

# Los usuarios del equipo a los que sus permisos dejan abrir algo de esto: Usuarios, Usuarios autentificados y Todos. Lo que no
# se deja ni mirar no está abierto a todos.
function Get-OpenUser([string[]]$paths, [switch]$own) {
    foreach ($path in $paths) {
        try { Get-Writer $path -own:$own -read | Where-Object { $_ -in "S-1-5-32-545", "S-1-5-11", "S-1-1-0" } } catch {}
    }
}

# Avisa si los demás usuarios del equipo pueden abrir esto, que lleva claves: así lo dejaban los instaladores de antes en
# Windows Server 2025, y así queda en un panel montado a mano, que lo hereda de su carpeta. Actualizar no cambia permisos:
# dice cómo quitarlo. Va después de Show-OpenFolder, porque al dejar de heredar cada cosa se queda con los permisos que tenga
# la carpeta en ese momento. La de un agente ($private) es privada: si está abierta, las órdenes de esa función cierran también
# lo que hereda de ella.
function Show-OpenToUsers([string[]]$paths, $task, [string[]]$dayz, [string]$private) {
    $account = Get-TaskAccount $task
    $closes = $private -and -not (Test-SharedFolder $private $dayz)
    $open, $orders = @(), @()
    foreach ($path in $paths | Where-Object { $_ -and (Test-Path -LiteralPath $_) }) {
        $folder = Test-Path -LiteralPath $path -PathType Container
        $files = @($path)
        if (-not $folder) {  # con sus copias (panel.toml.<fecha>.bak): llevan lo mismo, y pueden tener otros permisos
            $files += Get-ChildItem -LiteralPath (Split-Path -Parent $path) -Filter "$(Split-Path -Leaf $path)*" -File -Force -ErrorAction SilentlyContinue |
                ForEach-Object { $_.FullName }
        }
        $own, $all = @(Get-OpenUser $files -own), @(Get-OpenUser $files)
        $inside = $closes -and $path.StartsWith($private.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
        if ($inside -and (Get-OpenUser $private)) { $all = $own }
        if (-not $all) { continue }
        if ($folder -and (Test-SharedFolder $path $dayz)) {
            Write-Warn "Cualquier usuario de este equipo puede abrir $path, que lleva claves. No cierres esa carpeta: ahí hay más cosas. Pon data_dir en una solo para eso."
            continue
        }
        $open += if (Get-OpenUser $path) { $path } else { "las copias de $path" }
        $target, $full, $rights = if ($folder) { $path, "(OI)(CI)F", "(OI)(CI)M" } else { "$path*", "F", "R" }
        $keep = if ($account) { " `"${account}:$rights`"" }
        # En dos órdenes: juntas, icacls dice que ha ido bien y no quita nada.
        if ($all.Count -gt $own.Count) { $orders += "icacls `"$target`" /inheritance:d" }
        $orders += "icacls `"$target`" /remove:g `"*S-1-5-32-545`" `"*S-1-5-11`" `"*S-1-1-0`" /grant `"*S-1-5-18:$full`" `"*S-1-5-32-544:$full`"$keep"
    }
    if ($orders) {
        Write-Warn "Cualquier usuario de este equipo puede abrir $($open -join ', '), y ahí hay claves. Para quitárselo, en una consola de administrador y en este orden:"
        $orders | ForEach-Object { Write-Host "  $_" }
    }
}

# --- Que solo los administradores puedan cambiar el programa ---

# Los dueños que valen: SYSTEM, los administradores y quien instala, que es uno de ellos.
function Get-AdminSid { "S-1-5-18", "S-1-5-32-544", [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }

function Get-OwnerSid([string]$path) {
    return (New-Object Security.AccessControl.FileSecurity $path, "Owner").GetOwner([Security.Principal.SecurityIdentifier]).Value
}

function Test-ForeignOwner([string]$path) { return (Get-OwnerSid $path) -notin (Get-AdminSid) }

# Lo que hay en la carpeta del programa y es de otra cuenta, que siempre podrá cambiarlo, o es un enlace, que lleva a algo
# de fuera. No se miran los datos de un panel que ya estaba ($dataDir): ahí escribe la cuenta que lo arranca, y no hay nada
# que ejecutar. Con $close, cada cosa se cierra antes de mirar lo que tiene dentro: después ya nadie puede añadir nada.
function Get-ForeignItem([string]$dir, [string]$dataDir, [scriptblock]$close) {
    $items = @(Get-Item -LiteralPath $dir -Force)
    while ($items) {
        $foreign = @($items | Where-Object {
            ($_.LinkType -and $_.LinkType -ne "HardLink") -or (Test-ForeignOwner $_.FullName)
        } | ForEach-Object { $_.FullName })
        $foreign
        if ($close) {
            if ($foreign) { return }
            $items | ForEach-Object $close
        }
        $items = @($items | Where-Object { $_.PSIsContainer -and -not $_.LinkType } | Get-ChildItem -Force |
            Where-Object { $_.FullName -ne $dataDir -or $_.LinkType })
    }
}

# Sin `takeown /R`: seguiría los enlaces y cambiaría el dueño de lo que hay al otro lado.
function Format-ForeignItem([string[]]$paths, [string]$what) {
    return "Esto es de otra cuenta, o es un enlace, y el $what podría acabar ejecutándolo: $($paths -join ', '). Borra los enlaces y lo que no conozcas. Lo que sea de otro administrador, ponlo a nombre de todos ellos, de uno en uno, con «takeown /F `"<ruta>`" /A»."
}

# Las cuentas a las que sus permisos dejan cambiar algo: escribir, crear o borrar, y cambiar permisos o dueño. Con -own
# no cuentan los heredados; con -read cuentan también los que solo pueden leer.
function Get-Writer([string]$path, [switch]$own, [switch]$read) {
    $acl = (New-Object Security.AccessControl.RawSecurityDescriptor (Get-ExactAcl $path)).DiscretionaryAcl
    if ($null -eq $acl) { return "S-1-1-0" }  # sin lista de permisos, todos pueden todo
    $mask = if ($read) { 0xD00D0047 } else { 0x500D0046 }
    $acl | Where-Object { $_.AceType -like "AccessAllowed*" -and ($_.AccessMask -band $mask) -and -not ($own -and $_.IsInherited) } |
        ForEach-Object { $_.SecurityIdentifier.Value }
}

# De estas cuentas, las que no son de un administrador ni las pone Windows: para el dueño (S-1-3-…), las aplicaciones de la
# Tienda (S-1-15-…) y TrustedInstaller. Tampoco una que ya no existe: nadie puede entrar con ella, e icacls, si se le nombra
# una, no hace nada con las demás.
function Select-OtherAccount([string[]]$sids) {
    $known = @(Get-AdminSid) + "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
    $sids | Where-Object { $_ -and $_ -notin $known -and $_ -notmatch '^S-1-(3|15)-' } | Select-Object -Unique | Where-Object {
        try { (New-Object Security.Principal.SecurityIdentifier $_).Translate([Security.Principal.NTAccount]) } catch {}
    }
}

# Las cuentas sueltas que pueden cambiar una carpeta o, con -read, también las que solo la leen.
function Get-NamedAccount([string]$path, [switch]$read) {
    Select-OtherAccount (Get-Writer $path -read:$read) | Where-Object { $_ -notin "S-1-5-32-545", "S-1-5-11", "S-1-1-0" }
}

# Al dueño Windows siempre le deja cambiar los permisos: que sean los administradores, y no quien lo creó.
function Set-AdminOwner([string]$path) {
    takeown.exe /F $path /A | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "takeown no ha podido con $path." }
}

# La carpeta se cierra con todo lo que tenga dentro. Un disco entero, no; ni donde esté el servidor DayZ ($dayz), que no
# podría guardar la partida.
function Test-SharedFolder([string]$dir, [string[]]$dayz) {
    $inside = $dir.TrimEnd('\') + '\'
    return -not (Split-Path -Parent $dir) -or [bool]($dayz | Where-Object { "$_\".StartsWith($inside, [StringComparison]::OrdinalIgnoreCase) })
}

# Lo que cuelga de C:\ lo puede cambiar cualquier usuario, y la tarea arranca este programa como SYSTEM. La carpeta
# del panel queda como «Archivos de programa»: escriben SYSTEM (SY) y Administradores (BA), y Usuarios (BU) solo lee.
# La del agente es privada entera, porque dentro están su token y la clave de RCon. Lo de dentro lo hereda, menos
# panel.toml y data del panel, que son privados.
function Protect-ProgramFolder([string]$dir, [string]$dataDir, [string[]]$dayz, [switch]$agent) {
    $what, $can = if ($agent) { "agente", "abrir" } else { "panel", "cambiar" }
    if (Test-SharedFolder $dir $dayz) {
        Stop-Install "En la carpeta del $what solo pueden escribir los administradores, y en $dir hay más cosas. Elige con -InstallDir una solo para el $what. No he tocado nada."
    }
    $dir = $dir.TrimEnd('\')  # con espacios y la barra al final, takeown no la entiende
    $private = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
    Write-Step "Solo los administradores podrán $can lo que hay en $dir"
    try {
        $foreign = @(Get-ForeignItem $dir $dataDir)
        if (-not $foreign) {
            Set-AdminOwner $dir
            Set-ExactAcl $dir $(if ($agent) { $private } else { "$private(A;OICI;0x1200a9;;;BU)" })
            # Otra vez, porque hasta aquí cualquiera podía añadir algo, y cerrando también lo de dentro.
            $foreign = @(Get-ForeignItem $dir $dataDir {
                Set-AdminOwner $_.FullName
                if (Get-Writer $_.FullName -read:$agent | Where-Object { $_ -notin "S-1-5-18", "S-1-5-32-544" }) {
                    # Quedan los de la carpeta. En la del panel, que se puede leer, lo que no podía leer cualquiera sigue
                    # siendo privado: puede tener claves.
                    $acl = Get-ExactAcl $_.FullName
                    $public = $acl -match '^$|;(BU|AU|WD)\)' -and $acl -notmatch '\(X?D;'
                    Set-ExactAcl $_.FullName $(if ($agent -or $public) { "D:" } else { $private })
                }
            })
        }
    } catch {
        Stop-Install "No he podido cambiar los permisos de ${dir}: $($_.Exception.Message.Trim()) SYSTEM arrancaría un programa que puede cambiar cualquiera, así que no sigo. No he copiado ni parado nada."
    }
    if ($foreign) { Stop-Install "$(Format-ForeignItem $foreign $what) O elige otra carpeta con -InstallDir. No he copiado ni parado nada." }
}

# Avisa si alguien que no es administrador puede cambiar el programa (o, en el agente, leer lo que lleva claves): así
# quedaba con los instaladores de antes. Actualizar no cambia permisos: dice cómo hacerlo.
function Show-OpenFolder([string]$dir, [string]$exe, [string]$dataDir, $task, [string[]]$dayz, [switch]$agent) {
    $users = "S-1-5-32-545", "S-1-5-11", "S-1-1-0"  # Usuarios, Usuarios autentificados y Todos
    $what = if ($agent) { "agente" } else { "panel" }
    $shared = Test-SharedFolder $dir $dayz
    try {
        $open = Get-Writer $dir -read:$agent | Where-Object { $_ -in $users }
        $writes = Get-Writer $dir | Where-Object { $_ -in $users }
        # El programa nuevo se queda con los permisos del de antes, y la carpeta puede haberla cerrado para sí quien la creó.
        $openExe = if (Test-Path -LiteralPath $exe) { Get-Writer $exe -own | Where-Object { $_ -notin (Get-AdminSid) } }
        $taken = (Test-ForeignOwner $dir) -or (Get-NamedAccount $dir)
        # Las que pueden con la carpeta de encima: con /reset lo heredarían también en esta.
        $above = Split-Path -Parent $dir
        $named = @(if ($above) { Get-NamedAccount $above -read })
        $foreign = if (-not $shared) { Get-ForeignItem $dir $dataDir }
    } catch {
        Write-Warn "No he podido comprobar quién puede cambiar el programa que hay en ${dir}: $($_.Exception.Message.Trim())"
        return
    }
    $who = if ($open) { "Cualquier usuario" } else { "Otra cuenta" }
    $can = if ($open -and -not $writes) { "leer lo que hay en $dir, que lleva claves" } else { "cambiar el programa que hay en $dir" }
    $warning = "$who de este equipo puede $can."
    if ($shared) {
        if ($open -or $taken -or $openExe) { Write-Warn "$warning No cierres esa carpeta: ahí hay más cosas, como el servidor DayZ, que no podría guardar la partida. Pon el $what en una solo para él." }
        return
    }
    $dir = $dir.TrimEnd('\')
    $orders = @(
        if ($open -or $taken) {
            $account = Get-TaskAccount $task
            if ($account) { "icacls `"$dataDir`" /grant `"${account}:(OI)(CI)M`"" }
            # Si la carpeta la creó otra cuenta, tiene un permiso con su nombre: lo quita /reset, cuando ya no es la dueña.
            "takeown /F `"$dir`" /A"
            "icacls `"$dir`" /reset"
            "icacls `"$dir`" /inheritance:d"
            $reader = if ($agent) { $account } else { "*S-1-5-32-545" }
            $read = if ($reader) { " `"${reader}:(OI)(CI)RX`"" }
            $remove = @("S-1-5-32-545", "S-1-5-11", "S-1-1-0", "S-1-3-0") + $named | ForEach-Object { "`"*$_`"" }
            "icacls `"$dir`" /remove:g $remove /grant `"*S-1-5-18:(OI)(CI)F`" `"*S-1-5-32-544:(OI)(CI)F`"$read"
        }
        if ($openExe) { "icacls `"$exe`" /reset" }
    )
    if ($orders) {
        Write-Warn "$warning Para que solo puedan los administradores, en una consola de administrador y en este orden:"
        $orders | ForEach-Object { Write-Host "  $_" }
    }
    if ($foreign) { Write-Warn (Format-ForeignItem $foreign $what) }
}

# Las carpetas de encima con las que otra cuenta puede apartar la del programa, aunque esta esté cerrada. Para mover una hay
# que poder borrarla (0x10000), o borrar lo que tiene dentro la de más arriba (0x40). Y quien puede cambiar los permisos
# (0x40000) o el dueño (0x80000), se da lo que le falte.
function Get-MovableParent([string]$dir) {
    for ($path = [IO.Path]::GetDirectoryName($dir.TrimEnd('\')); $path; $path = $above) {
        if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { throw "$path es un enlace." }
        $above = [IO.Path]::GetDirectoryName($path)
        $mask = if ($above) { 0xD0040 } else { 0xC0040 }  # la raíz de un disco no se puede mover
        $owner = Get-OwnerSid $path
        $acl = (New-Object Security.AccessControl.RawSecurityDescriptor (Get-ExactAcl $path)).DiscretionaryAcl
        $who = @(
            if ($above -or $owner -ne "S-1-5-20") { $owner }  # un disco recién formateado puede ser del servicio de red
            if ($null -eq $acl) { "S-1-1-0" }  # sin lista de permisos, todos pueden todo
            foreach ($ace in $acl) {
                if ($ace.PropagationFlags -match "InheritOnly") { continue }  # es para lo de dentro
                if ($ace.AceType -eq "AccessDenied" -and $ace.SecurityIdentifier.Value -eq "S-1-1-0") { $mask = $mask -band -bnot $ace.AccessMask }
                elseif ($ace.AceType -like "AccessAllowed*" -and ($ace.AccessMask -band $mask)) { $ace.SecurityIdentifier.Value }
            }
        )
        if (Select-OtherAccount $who) { $path }
    }
}

# Cerrar la carpeta del programa no basta si otra cuenta puede mover la de encima: con el programa parado, la aparta y pone
# otra, y la tarea arranca lo que haya en ella. No la cierra, porque puede tener más cosas: dice cómo impedir solo eso. La
# orden no la hereda lo que tiene dentro, y Todos incluye a los administradores, que la pueden quitar.
function Show-MovableParent([string]$dir, [switch]$agent) {
    $what = if ($agent) { "agente" } else { "panel" }
    $parents = @()
    try { Get-MovableParent $dir | ForEach-Object { $parents += $_ } }
    catch { Write-Warn "No he podido comprobar quién puede mover las carpetas que hay encima de ${dir}: $($_.Exception.Message.Trim())" }
    if (-not $parents) { return }
    Write-Warn "Otra cuenta de este equipo puede apartar la carpeta del $what y poner otra en su sitio, y arrancaría el programa que hubiera en ella. Se lo permiten los permisos de $($parents -join ', '). No los cambio, porque ahí puede haber más cosas. Para impedir solo eso, en una consola de administrador y en este orden:"
    foreach ($path in $parents) {
        $target = if ($path.EndsWith('\')) { $path } else { "`"$path`"" }  # con comillas, la barra final de D:\ se las comería
        Write-Host "  takeown /F $target /A"
        Write-Host "  icacls $target /deny `"*S-1-1-0:(DE,DC,WDAC,WO)`""
    }
}

# --- Fin de las funciones comunes ---

function New-AgentToken([string]$exe) {
    foreach ($line in & $exe agent-token) { if ($line -match '^token:\s*(\S+)') { return $Matches[1] } }
    Stop-Install "No se pudo generar el token."
}

# Datos del panel.toml del agente que hacen falta para no duplicar ni pisar otra instalación.
# Se lee por secciones: `port` también existe en [rcon] y ahí es el de BattlEye, no el del agente.
function Read-AgentConfig([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    $info = @{ Path = (Resolve-Path -LiteralPath $path).Path }
    $section = ""
    foreach ($line in Get-Content -LiteralPath $path) {
        if ($line -match '^\s*\[([^\]]+)\]') { $section = $Matches[1].Trim().ToLowerInvariant(); continue }
        if ($section -eq "server" -and $line -match '^\s*port\s*=\s*(\d+)') { $info.Port = [int]$Matches[1] }
        if ($section -eq "agent" -and $line -match '^\s*server_id\s*=\s*["'']([^"'']*)["'']') { $info.ServerId = $Matches[1] }
        if ($section -eq "agent" -and $line -match '^\s*id\s*=\s*["'']([^"'']*)["'']') { $info.AgentId = $Matches[1] }
    }
    return $info
}

# Primer puerto libre desde 8444: ni lo usa otro agente instalado en esta máquina (las
# carpetas SGPanel-Agent* de C:\ y las hermanas de la de este agente) ni está escuchando algo.
function Get-FreeAgentPort([string]$installDir) {
    $used = @{}
    $roots = @("C:\")
    $parent = Split-Path -Parent $installDir -ErrorAction SilentlyContinue
    if ($parent) { $roots += $parent }
    foreach ($root in ($roots | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $agentDirs = Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like "SGPanel-Agent*" }
        foreach ($dir in @($agentDirs)) {
            $cfg = Read-AgentConfig (Join-Path $dir.FullName "panel.toml")
            if ($cfg -and $cfg.Port) { $used[[int]$cfg.Port] = $true }
        }
    }
    try {
        foreach ($conn in Get-NetTCPConnection -State Listen -ErrorAction Stop) { $used[[int]$conn.LocalPort] = $true }
    } catch { }
    $candidate = $FirstPort
    while ($used.ContainsKey($candidate)) { $candidate++ }
    return $candidate
}

if (-not $NoTask -or $Uninstall) {
    if (-not (Test-Admin)) { Stop-Install "Ejecuta esta PowerShell como administrador (o usa -NoTask)." }
}

# --- 0. Carpeta, tarea, puerto e id: se derivan de -ServerId si no se dan ---
$existing = $null
if ($InstallDir) {
    $existing = Read-AgentConfig (Join-Path $InstallDir "panel.toml")
} elseif ($ServerId) {
    $legacy = Read-AgentConfig (Join-Path $LegacyInstallDir "panel.toml")
    if ($legacy -and $legacy.ServerId -eq $ServerId) {
        # Agente instalado con los valores de la 2.0: se actualiza donde está.
        $InstallDir = $LegacyInstallDir
        $existing = $legacy
    } else {
        $InstallDir = "C:\SGPanel-Agent-$ServerId"
        $existing = Read-AgentConfig (Join-Path $InstallDir "panel.toml")
    }
} else {
    # Sin -ServerId ni -InstallDir: la carpeta de la 2.0.
    $InstallDir = $LegacyInstallDir
    $existing = Read-AgentConfig (Join-Path $InstallDir "panel.toml")
}

if (-not $ServerId -and $existing) { $ServerId = $existing.ServerId }
if ($existing -and $existing.ServerId -and $ServerId -and $existing.ServerId -ne $ServerId) {
    Stop-Install ("En '$InstallDir' ya hay un agente del servidor '$($existing.ServerId)' y este es '$ServerId'. " +
        "Dos agentes en la misma máquina necesitan valores distintos: pasa -InstallDir, -TaskName, -Port y -AgentId " +
        "(o usa otro -ServerId solo, para que salgan de él). La instalación anterior no se ha tocado.")
}

if (-not $TaskName) {
    if ($InstallDir.TrimEnd('\') -eq $LegacyInstallDir) { $TaskName = $LegacyTaskName }
    else { $TaskName = "${LegacyTaskName}-${ServerId}" }
}
if ($Port -le 0) {
    if ($existing -and $existing.Port) { $Port = [int]$existing.Port }
    else { $Port = Get-FreeAgentPort $InstallDir }
}
if (-not $AgentId) {
    if ($existing -and $existing.AgentId) { $AgentId = $existing.AgentId }
    else { $AgentId = "agent-$($env:COMPUTERNAME.ToLowerInvariant())-$ServerId" }
}

if ($Uninstall) {
    if (Test-Path -LiteralPath $InstallDir) { $InstallDir = (Resolve-Path -LiteralPath $InstallDir).ProviderPath }
    Write-Step "Quitando la tarea '$TaskName'"
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    Stop-Program (Join-Path $InstallDir "sgpanel-server.exe")
    Write-Host "Hecho. $InstallDir se conserva (bórrala a mano si ya no la quieres). Quita también sus bloques del central."
    exit 0
}

# --- 1. ¿Instalación nueva o actualización? ---
$NewExe = Join-Path $SourceDir "sgpanel-server.exe"
if (-not (Test-Path -LiteralPath $NewExe)) { Stop-Install "No encuentro sgpanel-server.exe. Ejecuta el script desde la carpeta descomprimida del zip SGPanel-Server." }
$Config = $null
$newToken = ""
if ($existing) {
    # Con -RotateToken se valida ya con el token nuevo: vale aunque se haya perdido el fichero del viejo.
    $envToken = $env:SGPANEL_AGENT_TOKEN
    if ($RotateToken) { $newToken = New-AgentToken $NewExe; $env:SGPANEL_AGENT_TOKEN = $newToken }
    try { $Config = Read-PanelConfig $NewExe $existing.Path } finally { $env:SGPANEL_AGENT_TOKEN = $envToken }
    if ((Get-ConfigRole $Config $existing.Path) -ne "agent") {
        Stop-Install "En $InstallDir hay un panel, no un agente: se actualiza con install-windows.ps1. No he tocado nada."
    }
    if (-not $Config -and -not $RewriteConfig) {
        Stop-Install ("$($existing.Path) no es válido (el motivo está arriba). Corrígelo y repite, usa -RotateToken si lo que falla " +
            "es el token, o -RewriteConfig para escribirlo como en una instalación nueva. No he tocado nada.")
    }
}
$Keep = $Config -and -not $RewriteConfig
if ($Keep -and $RotateToken -and ($envToken -or -not $Config.token_file)) {
    Stop-Install "El token de este agente no sale de un fichero, sino de la variable SGPANEL_AGENT_TOKEN: cámbialo allí. No he tocado nada."
}

if (-not $Keep) {
    if (-not $DayZDir -or -not $ProfileDir) { Stop-Install "Faltan -DayZDir (carpeta del servidor) y -ProfileDir (carpeta de -profiles=)." }
    if (-not $CentralUrl) { Stop-Install "Falta -CentralUrl (p. ej. https://panel.example.duckdns.org)." }
    if (-not $ServerId) { Stop-Install "Falta -ServerId (identificador corto y único del servidor, p. ej. nexo-1)." }
    if ($ServerId -notmatch '^[a-z0-9][a-z0-9_-]{0,63}$') { Stop-Install "-ServerId solo admite minúsculas, cifras, '-' y '_' (es '$ServerId')." }
    if ($AgentId -notmatch '^[a-z0-9][a-z0-9_-]{0,63}$') { Stop-Install "-AgentId solo admite minúsculas, cifras, '-' y '_' (es '$AgentId')." }
    $CentralUrl = $CentralUrl.TrimEnd('/')
    if ($CentralUrl -notmatch '^https://' -and $CentralUrl -notmatch '^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$') {
        Stop-Install "-CentralUrl debe ser https:// (solo se admite http:// en loopback)."
    }
    if (-not $ServerName) { $ServerName = $ServerId }
    if (-not $Map) { $Map = ($Mission -split '\.')[-1] }
    $mapKey = $Map.ToLowerInvariant()
    if ($WorldSize -le 0) {
        if ($WorldSizes.ContainsKey($mapKey)) { $WorldSize = [int]$WorldSizes[$mapKey] }
        else {
            Stop-Install ("No conozco el tamaño del mundo del mapa '$Map', y sin él el central coloca mal las " +
                "posiciones. Pasa -WorldSize (metros). Conocidos: chernarusplus 15360, enoch 12800, namalsk 12800.")
        }
    }
    $DayZDir = (Resolve-Path -LiteralPath $DayZDir).ProviderPath
    $ProfileDir = (Resolve-Path -LiteralPath $ProfileDir).ProviderPath
}

# La carpeta se crea con los parámetros ya validados: si falta -WorldSize (o cualquier otro),
# el script se para sin dejar una instalación a medias.
if (-not (Test-Path -LiteralPath $InstallDir)) { New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null }
$InstallDir = (Resolve-Path -LiteralPath $InstallDir).ProviderPath
$ConfigPath = Join-Path $InstallDir "panel.toml"
$TokenPath = Join-Path $InstallDir "agent.token"
$DataDir = Join-Path $InstallDir "data"
$Exe = Join-Path $InstallDir "sgpanel-server.exe"
$SameFolder = $Exe -eq $NewExe

# Al actualizar, la tarea también se queda como está: con su nombre y su cuenta.
$Task = $null
if ($existing -and -not $NoTask) {
    $Task = Find-InstalledTask $Exe
    if ($Task) { $TaskName = $Task.TaskName }
}
$NewTask = -not $NoTask -and -not ($Keep -and $Task)

$DayZ = @($DayZDir, $ProfileDir) + $Config.dayz  # lo que dice panel.toml, si ya existe
if ($NewTask) {
    # Antes de copiar, para que lo nuevo nazca cerrado.
    Protect-ProgramFolder $InstallDir $Config.data_dir $DayZ -agent
}
if ($existing) {
    $copy = Save-ConfigCopy $ConfigPath
    if ($Keep) { Show-UpdatePlan $InstallDir (-not $SameFolder) }
    Write-Host "  Copia de panel.toml: $copy"
}
if ($Keep) {
    Show-UnusedParameters $PSBoundParameters @("DayZDir", "ProfileDir", "CentralUrl", "AgentId", "Mission", "InstanceId", "Port", "WorldSize", "BattlEyeCfg") $true
    Show-OpenFolder $InstallDir $Exe $Config.data_dir $Task $DayZ -agent
    # Con una tarea nueva, data la cierra el instalador más abajo, y a lo que quede fuera de su carpeta solo entra SYSTEM.
    $data, $starts = if ($NewTask) { $null, @{ Principal = @{ UserId = "SYSTEM" } } } else { $Config.data_dir, $Task }
    Show-OpenToUsers @($ConfigPath, $Config.token_file, $data) $starts $DayZ $InstallDir
}
if ($NewTask -or $Keep) { Show-MovableParent $InstallDir -agent }

# --- 2. Binario ---
if (-not $SameFolder) {
    # Se copia antes de parar el agente: si algo falla, sigue en marcha como estaba.
    Write-Step "Copiando el agente a $InstallDir"
    Copy-NewProgram $NewExe $Exe
}
if (-not $NoTask) {
    if ($Task) { Stop-InstalledTask $Task }
    elseif (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    }
}
if (-not $SameFolder) {
    Stop-Program $Exe
    Switch-Program $Exe $Task
}

if (-not $Keep) {
    # --- 3. Rutas del servidor DayZ ---
    Write-Step "Comprobando rutas del servidor DayZ"
    $PlayersDb = Join-Path $DayZDir "mpmissions\$Mission\storage_$InstanceId\players.db"
    if (-not (Test-Path -LiteralPath $PlayersDb)) { Write-Warn "No existe $PlayersDb. ¿Es -Mission la misión del servidor?" }
    $GroupsJson = Join-Path (Split-Path -Parent $PlayersDb) "SimpleGroup\groups.json"
    if (-not (Test-Path -LiteralPath $GroupsJson)) { Write-Warn "No existe $GroupsJson. Comprueba -Mission e -InstanceId si el guardado ya tiene grupos." }
    $adm = Get-ChildItem -LiteralPath $ProfileDir -Filter *.ADM -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($adm) { Write-Host "  Último .ADM: $($adm.Name)" } else { Write-Warn "No hay .ADM en $ProfileDir. ¿Arranca el servidor con -adminlog?" }
    $heartbeat = Join-Path $ProfileDir "StorageLogger\status.json"
    if (-not (Test-Path -LiteralPath $heartbeat)) { Write-Warn "No existe ${heartbeat}: sin StorageLogger (-servermod) el central no sabrá si el servidor está encendido ni quién está conectado." }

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
    if (-not $rconPassword) { Write-Warn "No encontré RConPassword. Kick y ban desde el central fallarán hasta rellenar [rcon] en $ConfigPath (o usa -BattlEyeCfg)." }
    if ($rconPort -eq 0) { $rconPort = 2306; if ($rconPassword) { Write-Warn "Sin RConPort en la config; uso 2306." } }

    # --- 5. Token (se conserva al reinstalar; nunca se imprime) ---
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    $token = ""
    if ((Test-Path -LiteralPath $TokenPath) -and -not $RotateToken) {
        $token = "$(Get-Content -Raw -LiteralPath $TokenPath)".Trim()
        if ($token.Length -ge 32) { Write-Step "Conservo el token existente (usa -RotateToken para cambiarlo)" } else { $token = "" }
    }
    if (-not $token) {
        Write-Step "Generando un token nuevo para el agente"
        Write-Utf8NoBom $TokenPath (New-AgentToken $Exe)
    }
    $token = $null

    # --- 6. panel.toml del agente ---
    Write-Step "Escribiendo $ConfigPath (puerto $Port, mapa $mapKey, mundo $WorldSize m)"
    $toml = @"
# Generado por install-agent.ps1 — se puede editar a mano. Guía: docs/INSTALAR-2.0.md
[role]
mode = "agent"

[server]
bind = "127.0.0.1"
port = $Port
data_dir = $(ConvertTo-TomlString $DataDir)

[dayz]
profile_dir = $(ConvertTo-TomlString $ProfileDir)
players_db = $(ConvertTo-TomlString $PlayersDb)
server_dir = $(ConvertTo-TomlString $DayZDir)
adm_glob = "*.ADM"

[map]
world_size = $WorldSize

[rcon]
host = "127.0.0.1"
port = $rconPort
password = $(ConvertTo-TomlString $rconPassword)

[agent]
id = $(ConvertTo-TomlString $AgentId)
server_id = $(ConvertTo-TomlString $ServerId)
central_url = $(ConvertTo-TomlString $CentralUrl)
token_file = "agent.token"
publish_seconds = 5
"@
    Write-Utf8NoBom $ConfigPath $toml

    $Config = Read-PanelConfig $Exe $ConfigPath
    if (-not $Config) { Stop-Install "panel.toml no valida (ver mensaje arriba)." }
} elseif ($RotateToken) {
    Write-Step "Token nuevo en $($Config.token_file)"
    Write-Utf8NoBom $Config.token_file $newToken
}
$newToken = $null

# --- 7. Tarea programada (arranca con Windows, como SYSTEM, y otra vez si se cae) ---
$DataDir = $Config.data_dir
$logPath = Join-Path $DataDir "agent.log"
$command = '"' + $Exe + '" --config "' + $ConfigPath + '" >> "' + $logPath + '" 2>&1'
if ($Task -and -not $NewTask) {
    Write-Step "Arrancando la tarea '$TaskName' con la cuenta que tenía ($($Task.Principal.UserId))"
    Update-InstalledTask $Task $command
    $Task | Start-ScheduledTask
} elseif ($NewTask) {
    Write-Step "Registrando la tarea programada '$TaskName'"
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    Set-PrivateAcl $DataDir
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument (Get-TaskArguments $command) -WorkingDirectory $InstallDir
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId "S-1-5-18" -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
        -Description "SimpleGroup Panel 2.0 — agente de $($Config.server_id) ($($Config.url)/healthz)" | Out-Null
    Start-ScheduledTask -TaskName $TaskName
}

if (-not $NoTask) {
    Write-Step "Esperando a que el agente responda"
    $health = $null
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try { $health = Invoke-RestMethod -Uri "$($Config.url)/healthz" -TimeoutSec 2; break } catch { }
    }
    if (-not $health) { Stop-Install "El agente no responde en $($Config.url)/healthz. Mira $logPath." }
    Start-Sleep -Seconds 6
    try { $health = Invoke-RestMethod -Uri "$($Config.url)/healthz" -TimeoutSec 2 } catch { }
    Write-Host "  /healthz: ok=$($health.ok) last_publish=$($health.last_publish) last_error=$($health.last_error)"
    if ($health.last_error) {
        Write-Warn "El agente aún no publica en el central (normal hasta que el central tenga el bloque de abajo y se reinicie)."
    }
}

# --- 8. Bloque para el central ---
Write-Host ""
Write-Host "Agente instalado en $InstallDir (tarea '$TaskName', puerto $($Config.port), id '$($Config.agent_id)')." -ForegroundColor Green
if (-not $Keep) {
    Write-Host "Pega esto en el panel.toml del CENTRAL y reinícialo:"
    Write-Host ""
    Write-Host "[[servers]]"
    Write-Host "id = $(ConvertTo-TomlString $Config.server_id)"
    Write-Host "name = $(ConvertTo-TomlString $ServerName)"
    Write-Host "map = $(ConvertTo-TomlString $Map)"
} elseif ($RotateToken) {
    Write-Host "El token es nuevo: cambia token_sha256 en el panel.toml del CENTRAL y reinícialo. Queda así:"
} else {
    Write-Host "En el panel.toml del CENTRAL va así. Si ya lo tienes igual, no cambies nada:"
}
Write-Host ""
Write-Host "[[agents]]"
Write-Host "id = $(ConvertTo-TomlString $Config.agent_id)"
Write-Host "token_sha256 = `"$($Config.token_sha256)`""
Write-Host "servers = [$(ConvertTo-TomlString $Config.server_id)]"
if ($Config.token_file) {
    Write-Host ""
    $who = if ($NewTask) { " (solo Administradores y SYSTEM)" }  # al registrar la tarea, la carpeta se hace privada
    Write-Host "El token está en $($Config.token_file)$who. No lo copies a ningún otro sitio."
}
