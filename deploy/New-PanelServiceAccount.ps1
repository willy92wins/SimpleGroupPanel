<#
.SYNOPSIS
  Crea la cuenta de servicio del panel, le da acceso solo a lo que necesita y
  registra la tarea que arranca el panel con esa cuenta.

.DESCRIPTION
  Sustituye al arranque como SYSTEM de la V2 (deploy/install-windows.ps1). Hace
  tres cosas, ninguna fuera de la maquina local:

    1. Crea una cuenta local sin privilegios (por defecto `svc-sgpanel`), sin
       inicio de sesion interactivo ni escritorio remoto, y le concede el
       derecho «iniciar sesion como tarea por lotes» que necesita el
       Programador de tareas. Su contrasena es aleatoria: el script no la
       ensena ni la escribe. Se la da al Programador de tareas, que la guarda
       en el Administrador de credenciales de Windows. Al repetirlo pone otra.
    2. Concede ACL solo sobre lo que el panel necesita: la carpeta de
       instalacion (lectura y ejecucion), el propio panel.toml (lectura
       explicita: el instalador V2 le quita la herencia), la carpeta de datos
       (escritura: panel.db, backups, log), el perfil del servidor DayZ
       (lectura) y la carpeta del mod para las ordenes y players.db
       (escritura).
    3. Registra (o reemplaza) la tarea programada que arranca el panel al
       iniciar Windows con esa cuenta, y otra vez si se cae.

  No toca el firewall ni Caddy: eso esta en DEPLOY.md, a su lado.

  El script no hace nada al importarse (dot-sourcing) ni sin permiso de
  administrador. Usa -DryRun para ver el plan sin cambiar nada.

.PARAMETER Account
  Nombre de la cuenta local de servicio.

.PARAMETER InstallDir
  Carpeta donde vive sgpanel-server.exe y panel.toml.

.PARAMETER ProfileDir
  Carpeta -profiles= del servidor DayZ (contiene SimpleGroup/ y los .ADM).

.PARAMETER PlayersDb
  Ruta a storage_1/players.db de la mision (el reset escribe en esa carpeta).

.PARAMETER DataDir
  Carpeta de datos del panel. Por defecto, <InstallDir>\data.

.PARAMETER NoTask
  Crea la cuenta y las ACL, pero no registra la tarea.

.PARAMETER Password
  Pide la contrasena de la cuenta en vez de generar una. Hace falta si la cuenta no la
  creo este script o si ya la usa otra tarea, porque entonces no se le cambia:
  escribe la que tiene. En otro caso se le pone la que escribas, y sirve para usar la
  cuenta tambien en otra tarea. Se pide con Read-Host -AsSecureString: no hay
  parametro para pasarla en claro.

.PARAMETER Uninstall
  Quita la tarea programada. La cuenta y las ACL se conservan.

.PARAMETER DryRun
  Ensenya el plan y termina sin tocar el sistema (no necesita administrador).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File C:\SGPanel\v3-deploy\New-PanelServiceAccount.ps1 `
      -ProfileDir C:\DayZServer\profiles `
      -PlayersDb C:\DayZServer\mpmissions\dayzOffline.chernarusplus\storage_1\players.db

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File C:\SGPanel\v3-deploy\New-PanelServiceAccount.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [string]$Account = "svc-sgpanel",
    [string]$InstallDir = "C:\SGPanel",
    [string]$ProfileDir,
    [string]$PlayersDb,
    [string]$DataDir,
    [string]$TaskName = "SimpleGroupPanel",
    [switch]$NoTask,
    [switch]$Password,
    [switch]$Uninstall,
    [switch]$DryRun
)

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }
function Write-Info([string]$Message) { Write-Host "    $Message" }
function Write-Warn([string]$Message) { Write-Host "AVISO: $Message" -ForegroundColor Yellow }
function Stop-Script([string]$Message) { Write-Host "ERROR: $Message" -ForegroundColor Red; exit 1 }

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# SID del nombre local; $null si la cuenta no existe. Se trabaja con SID y no con
# el nombre para que icacls no dependa del idioma de Windows.
function ConvertTo-AccountSid([string]$Name) {
    try {
        $account = New-Object Security.Principal.NTAccount($Name)
        return $account.Translate([Security.Principal.SecurityIdentifier]).Value
    } catch {
        return $null
    }
}

# La descripción de las cuentas que crea este script (`New-LocalUser` admite 48 caracteres). Por ella las reconoce después.
function Get-AccountDescription { "Cuenta de servicio de SimpleGroup Panel" }

# Contraseña aleatoria. Ni aquí ni al registrar la tarea se le pasa en claro a un cmdlet: con el registro de módulos de
# PowerShell activado, sus parámetros quedan en el visor de eventos, y eso lo lee cualquier usuario.
function New-RandomPassword {
    $bytes = New-Object byte[] 24
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $secret = New-Object Security.SecureString
    # El final cumple la directiva de complejidad salga lo que salga delante.
    foreach ($char in ([Convert]::ToBase64String($bytes) + "aA1!").ToCharArray()) { $secret.AppendChar($char) }
    return $secret
}

function Ensure-ServiceAccount([string]$Name) {
    $sid = ConvertTo-AccountSid $Name
    if ($sid) {
        $own = (Get-LocalUser -Name $Name -ErrorAction SilentlyContinue).Description -eq (Get-AccountDescription)
        if (-not ($own -or $Password -or $NoTask)) {
            Stop-Script "La cuenta '$Name' ya existe y no la creo este script, asi que no le cambio la contrasena. Repite con -Password y te la pedira, o usa otro nombre con -Account. No he tocado nada."
        }
        # Otra tarea con esta cuenta (otro panel, una copia) tiene guardada su contraseña: al cambiarla, no arrancaría más.
        $others = @(if (-not $NoTask) {
            Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $_.TaskName -ne $TaskName -and $_.Principal.LogonType -match "Password" -and (ConvertTo-AccountSid $_.Principal.UserId) -eq $sid }
        })
        if ($others -and -not $Password) {
            Stop-Script "La cuenta '$Name' la usa tambien esta tarea: $($others.TaskName -join ', '). Al cambiarle la contrasena dejaria de arrancar. Usa otra cuenta con -Account, o repite con -Password y escribe la que ya tiene. No he tocado nada."
        }
        $script:SetPassword = $own -and -not $others
        Write-Info "La cuenta local '$Name' ya existe ($sid)."
        return $sid
    }

    if (-not (Get-Command New-LocalUser -ErrorAction SilentlyContinue)) {
        Stop-Script "New-LocalUser no esta disponible (hace falta Windows 10 / Server 2016 o superior): crea la cuenta '$Name' a mano y vuelve a ejecutar con -Account."
    }

    Write-Step "Creando la cuenta local sin privilegios '$Name'"
    New-LocalUser -Name $Name -Password (New-RandomPassword) -PasswordNeverExpires -UserMayNotChangePassword `
        -AccountNeverExpires -Description (Get-AccountDescription) | Out-Null
    $script:SetPassword = $true

    $sid = ConvertTo-AccountSid $Name
    if (-not $sid) { Stop-Script "No se pudo crear la cuenta '$Name'." }
    Write-Info "Creada: $Name ($sid)"
    return $sid
}

# Codigo C# de advapi32 para conceder derechos de inicio de sesion (no hay
# cmdlet para esto). Devuelve $null si todo fue bien o el error como texto.
function Get-LsaSource {
    return @'
using System;
using System.Runtime.InteropServices;

namespace SgpanelDeploy
{
    [StructLayout(LayoutKind.Sequential)]
    public struct LsaUnicodeString
    {
        public ushort Length;
        public ushort MaximumLength;
        public IntPtr Buffer;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct LsaObjectAttributes
    {
        public int Length;
        public IntPtr RootDirectory;
        public IntPtr ObjectName;
        public uint Attributes;
        public IntPtr SecurityDescriptor;
        public IntPtr SecurityQualityOfService;
    }

    public static class Lsa
    {
        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern uint LsaOpenPolicy(IntPtr systemName, ref LsaObjectAttributes attributes, uint access, out IntPtr handle);

        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern uint LsaAddAccountRights(IntPtr handle, byte[] accountSid, LsaUnicodeString[] rights, uint count);

        [DllImport("advapi32.dll")]
        private static extern uint LsaClose(IntPtr handle);

        [DllImport("advapi32.dll")]
        private static extern int LsaNtStatusToWinError(uint status);

        public static string AddAccountRights(string sid, string[] rightNames)
        {
            LsaObjectAttributes attributes = new LsaObjectAttributes();
            attributes.Length = Marshal.SizeOf(typeof(LsaObjectAttributes));
            IntPtr policy;
            const uint CreateAccount = 0x00000010;
            const uint LookupNames = 0x00000800;

            uint status = LsaOpenPolicy(IntPtr.Zero, ref attributes, CreateAccount | LookupNames, out policy);
            if (status != 0) return ErrorText("LsaOpenPolicy", status);

            IntPtr[] buffers = new IntPtr[rightNames.Length];
            LsaUnicodeString[] entries = new LsaUnicodeString[rightNames.Length];
            try
            {
                for (int i = 0; i < rightNames.Length; i++)
                {
                    buffers[i] = Marshal.StringToHGlobalUni(rightNames[i]);
                    entries[i].Buffer = buffers[i];
                    entries[i].Length = (ushort)(rightNames[i].Length * 2);
                    entries[i].MaximumLength = (ushort)((rightNames[i].Length + 1) * 2);
                }
                status = LsaAddAccountRights(policy, SidToBytes(sid), entries, (uint)entries.Length);
                if (status != 0) return ErrorText("LsaAddAccountRights", status);
                return null;
            }
            finally
            {
                for (int i = 0; i < buffers.Length; i++)
                {
                    if (buffers[i] != IntPtr.Zero) Marshal.FreeHGlobal(buffers[i]);
                }
                LsaClose(policy);
            }
        }

        private static byte[] SidToBytes(string sid)
        {
            System.Security.Principal.SecurityIdentifier identifier = new System.Security.Principal.SecurityIdentifier(sid);
            byte[] bytes = new byte[identifier.BinaryLength];
            identifier.GetBinaryForm(bytes, 0);
            return bytes;
        }

        private static string ErrorText(string call, uint status)
        {
            return call + " NTSTATUS 0x" + status.ToString("X8") + " (Win32 " + LsaNtStatusToWinError(status) + ")";
        }
    }
}
'@
}

function Set-LogonRights([string]$AccountSid) {
    Write-Step "Concediendo derechos de inicio de sesion a $AccountSid"
    if (-not ("SgpanelDeploy.Lsa" -as [type])) {
        Add-Type -TypeDefinition (Get-LsaSource) -Language CSharp
    }
    $problem = [SgpanelDeploy.Lsa]::AddAccountRights($AccountSid, @(
        "SeBatchLogonRight",
        "SeDenyInteractiveLogonRight",
        "SeDenyRemoteInteractiveLogonRight"
    ))
    if ($problem) {
        Write-Warn "No se pudieron ajustar los derechos de inicio de sesion ($problem)."
        Write-Warn "Concedelos a mano en secpol.msc: Seguridad local > Asignacion de derechos de usuario"
        Write-Warn "-> 'Iniciar sesion como tarea por lotes' (anadir) y 'Denegar el inicio de sesion local'."
    } else {
        Write-Info "Lote concedido; inicio de sesion local y escritorio remoto denegados."
    }
}

# Permiso concreto sobre una ruta, con SID (independiente del idioma). /grant:r
# reemplaza el permiso previo de esa cuenta, asi que repetir el script es seguro.
function Grant-PathAcl {
    param(
        [string]$Path,
        [string]$AccountSid,
        [string]$Rights,
        [switch]$File
    )
    if (-not (Test-Path -LiteralPath $Path)) {
        Write-Warn "no existe $Path; se omite su ACL"
        return
    }
    $spec = if ($File) { "*$AccountSid`:$Rights" } else { "*$AccountSid`:(OI)(CI)$Rights" }
    & icacls $Path /grant:r $spec | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-Script "icacls fallo en $Path (codigo $LASTEXITCODE)." }
    Write-Info "ACL $Rights -> $Path"
}

# La tarea que arranca el panel, en el XML del Programador de tareas. La cuenta se le da al registrarla.
function Get-TaskXml([string]$Exe, [string]$Config, [string]$Log) {
    $service = New-Object -ComObject Schedule.Service
    $service.Connect()
    $task = $service.NewTask(0)
    $task.RegistrationInfo.Description = "SimpleGroup Panel como cuenta de servicio (loopback, detras de Caddy)"
    [void]$task.Triggers.Create(8)      # al iniciar Windows
    $action = $task.Actions.Create(0)   # ejecutar un programa
    $action.Path = "cmd.exe"
    # Cuando el programa se cierra, lo arranca otra vez a los 5 segundos: es la misma orden que en install-windows.ps1.
    $action.Arguments = '/c "for /l %i in (0,0,1) do @("' + $Exe + '" --config "' + $Config + '" >> "' + $Log + '" 2>&1 & ' +
        [Environment]::SystemDirectory + '\ping.exe -n 6 127.0.0.1 >nul)"'
    $action.WorkingDirectory = $InstallDir
    $settings = $task.Settings
    $settings.StartWhenAvailable = $true
    $settings.RestartCount = 999
    $settings.RestartInterval = "PT1M"
    $settings.ExecutionTimeLimit = "PT0S"
    $settings.DisallowStartIfOnBatteries = $false
    $settings.StopIfGoingOnBatteries = $false
    $settings.MultipleInstances = 2     # IgnoreNew
    return $task.XmlText
}

# Crea la tarea o cambia la que haya; si falla, la que había sigue igual. Usa la API del Programador de tareas porque
# Register-ScheduledTask recibe la contraseña en claro (ver New-RandomPassword). Windows la guarda. Con S4U («no almacenar
# contraseña») no lo haría, pero al parar la tarea el panel seguiría en marcha (medido en Windows Server 2025).
function Register-WithPassword([string]$Xml, [Security.SecureString]$Secret) {
    $service = New-Object -ComObject Schedule.Service
    $service.Connect()
    $plain = [Net.NetworkCredential]::new("", $Secret).Password
    # 6: crearla o cambiarla. 1: iniciar sesión con la contraseña.
    [void]$service.GetFolder("\").RegisterTask($TaskName, $Xml, 6, $Account, $plain, 1)
}

function Register-PanelTask([string]$AccountSid) {
    $exe = Join-Path $InstallDir "sgpanel-server.exe"
    $config = Join-Path $InstallDir "panel.toml"
    if (-not (Test-Path -LiteralPath $exe)) { Stop-Script "No encuentro $exe. Descomprime el panel en $InstallDir." }
    if (-not (Test-Path -LiteralPath $config)) { Write-Warn "No existe ${config}: la tarea arrancara el panel y este no arrancara hasta que exista." }

    # Si la tarea que hay corre con esta misma cuenta, tiene guardada su contraseña: al cambiarla, dejaría de arrancar.
    $previous = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $previousXml = $null
    if ($previous.Principal.LogonType -match "Password" -and (ConvertTo-AccountSid $previous.Principal.UserId) -eq $AccountSid) {
        $previousXml = Export-ScheduledTask -TaskName $TaskName
    }

    Write-Step "Registrando la tarea '$TaskName' con la cuenta '$Account'"
    $changed = $false
    try {
        $xml = Get-TaskXml $exe $config (Join-Path $script:DataDirResolved "panel.log")
        $secret = if ($Password) { Read-Host -AsSecureString "Contrasena de la cuenta local '$Account'" } else { New-RandomPassword }
        if ($secret.Length -eq 0) { Stop-Script "Contrasena vacia: no se registra la tarea." }
        if ($script:SetPassword) {
            Set-LocalUser -Name $Account -Password $secret
            $changed = $true
        }
        Register-WithPassword $xml $secret
    } catch {
        $why = $_.Exception.Message.Trim()
        $kept = if ($previous) { "La tarea que habia sigue como estaba." } else { "No habia otra tarea con ese nombre." }
        if ($changed -and $previousXml) {
            try { Register-WithPassword $previousXml $secret }
            catch { $kept = "La tarea que habia sigue registrada, pero con la contrasena de antes: cuando se pare, no volvera a arrancar hasta que este script acabe bien." }
        }
        Write-Host "ERROR: no se pudo registrar la tarea '$TaskName' con la cuenta '$Account': $why" -ForegroundColor Red
        Write-Host "  $kept"
        exit 1
    }

    # Si el panel ya estaba en marcha, sigue con la cuenta de antes, y arrancar la tarea no haría nada (`IgnoreNew`).
    # Al parar la tarea se cierra solo en un par de segundos, y así borra su carpeta temporal. Si la de antes era S4U, no: se corta
    # por su ruta, que no es la de otro panel o agente.
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    for ($i = 0; ; $i++) {
        $old = @(Get-Process -Name "sgpanel-server" -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq [IO.Path]::GetFullPath($exe) })
        if (-not $old -and (Get-ScheduledTask -TaskName $TaskName).State -ne "Running") { break }
        if ($i -ge 40) { Stop-Script "La tarea '$TaskName' ya es de '$Account', pero el panel de antes no se para. Paralo en el Programador de tareas y vuelve a arrancar la tarea." }
        if ($i -ge 20) { $old | Stop-Process -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Milliseconds 500
    }
    Start-ScheduledTask -TaskName $TaskName
    $state = "Unknown"
    # La primera vez tarda más: Windows crea el perfil de la cuenta.
    for ($i = 0; $i -lt 30; $i++) {
        $state = (Get-ScheduledTask -TaskName $TaskName).State
        if ($state -eq "Running" -or $state -eq "Queued") { break }
        Start-Sleep -Seconds 1
    }
    Write-Info "Tarea '$TaskName' registrada y arrancada; estado: $state"
    if ($state -eq "Queued") {
        Write-Info "Esta en cola: el Programador la arrancara en cuanto pueda."
        return
    }
    if ($state -ne "Running") {
        Write-Host "ERROR: la tarea '$TaskName' no esta en marcha (estado: $state)." -ForegroundColor Red
        Write-Host "  Revisa $(Join-Path $script:DataDirResolved 'panel.log') y que '$Account' tenga «Iniciar sesion como tarea por lotes»."
        exit 1
    }
}

function Remove-PanelTask {
    Write-Step "Quitando la tarea '$TaskName'"
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
        Write-Info "No existe la tarea '$TaskName'; nada que hacer."
        return
    }
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Info "Tarea quitada. La cuenta '$Account', sus permisos y data/ se conservan."
}

function Show-Plan {
    Write-Step "Plan (DryRun: no se cambia nada)"
    Write-Info "Cuenta de servicio: $Account"
    Write-Info "Cuenta: crear si no existe; sin inicio de sesion interactivo"
    Write-Info "Derechos: SeBatchLogonRight, SeDenyInteractiveLogonRight, SeDenyRemoteInteractiveLogonRight"
    Write-Info "ACL lectura+ejecucion: $InstallDir"
    Write-Info "ACL lectura: $(Join-Path $InstallDir 'panel.toml') (explicita: el instalador V2 le quita la herencia)"
    Write-Info "ACL escritura: $($script:DataDirResolved)"
    if ($ProfileDir) {
        Write-Info "ACL lectura: $ProfileDir (recursivo: SimpleGroup, events, .ADM)"
        Write-Info "ACL escritura: $(Join-Path $ProfileDir 'SimpleGroup\admin') (inbox/outbox/status.json)"
    } else {
        Write-Info "ACL del perfil DayZ: omitida (sin -ProfileDir)"
    }
    if ($PlayersDb) {
        Write-Info "ACL escritura: $(Split-Path -Parent $PlayersDb) y $PlayersDb (reset y ficheros -wal/-journal de SQLite)"
    } else {
        Write-Info "ACL de players.db: omitida (sin -PlayersDb)"
    }
    if ($NoTask) {
        Write-Info "Tarea '$TaskName': no se registra (-NoTask)"
    } elseif ($Password) {
        Write-Info "Contrasena: se pide con Read-Host"
    } else {
        Write-Info "Contrasena: aleatoria y nueva; no se ensena ni se escribe (la guarda el Programador de tareas)"
    }
    if (-not $NoTask) { Write-Info "Tarea '$TaskName': cuenta '$Account', al iniciar Windows, reinicio a los 1 min, ejecucion ilimitada" }
    Write-Info "No se toca el firewall ni Caddy (ver DEPLOY.md)."
}

function Invoke-Main {
    # Sin esto, un Register-ScheduledTask que falla sigue el guion y el script acababa
    # diciendo «Hecho» con codigo 0 y la tarea anterior ya borrada.
    $ErrorActionPreference = "Stop"

    if ($Uninstall) {
        if (-not (Test-Admin)) { Stop-Script "Ejecuta esta PowerShell como administrador para quitar la tarea." }
        Remove-PanelTask
        return
    }

    $script:DataDirResolved = if ($DataDir) { $DataDir } else { Join-Path $InstallDir "data" }

    if ($DryRun) {
        Show-Plan
        return
    }

    if (-not (Test-Admin)) { Stop-Script "Ejecuta esta PowerShell como administrador (o usa -DryRun para ver el plan)." }
    if (-not (Test-Path -LiteralPath $InstallDir)) { Stop-Script "No existe $InstallDir." }
    if (-not $ProfileDir) { Write-Warn "Sin -ProfileDir no doy permiso sobre el perfil de DayZ. Si la cuenta no lo tiene de antes, el panel no podra leer groups.json, vehicles.json ni los .ADM." }
    if (-not $PlayersDb) { Write-Warn "Sin -PlayersDb no doy permiso sobre su carpeta. Si la cuenta no lo tiene de antes, el reset de personaje no funcionara (y players.db no se podra leer)." }

    $sid = Ensure-ServiceAccount $Account
    Set-LogonRights $sid

    Write-Step "Permisos: solo lo que el panel necesita"
    Grant-PathAcl -Path $InstallDir -AccountSid $sid -Rights "RX"
    # El instalador deja panel.toml sin heredar (solo Administradores y SYSTEM):
    # lo que se concede a la carpeta no llega al fichero, asi que se da de forma explicita.
    $panelToml = Join-Path $InstallDir "panel.toml"
    if (Test-Path -LiteralPath $panelToml) {
        Grant-PathAcl -Path $panelToml -AccountSid $sid -Rights "R" -File
    } else {
        Write-Warn "No existe ${panelToml}: cuando exista, repite este script (la cuenta necesita leerlo)."
    }
    Grant-PathAcl -Path $script:DataDirResolved -AccountSid $sid -Rights "M"
    if ($ProfileDir) {
        Grant-PathAcl -Path $ProfileDir -AccountSid $sid -Rights "RX"
        $adminDir = Join-Path $ProfileDir "SimpleGroup\admin"
        if (-not (Test-Path -LiteralPath $adminDir)) {
            $simpleGroup = Join-Path $ProfileDir "SimpleGroup"
            if (Test-Path -LiteralPath $simpleGroup) {
                New-Item -ItemType Directory -Force -Path $adminDir | Out-Null
            } else {
                Write-Warn "No existe ${simpleGroup}: cuando el mod cree SimpleGroup\admin, repite este script."
            }
        }
        Grant-PathAcl -Path $adminDir -AccountSid $sid -Rights "M"
    }
    if ($PlayersDb) {
        Grant-PathAcl -Path (Split-Path -Parent $PlayersDb) -AccountSid $sid -Rights "M"
        Grant-PathAcl -Path $PlayersDb -AccountSid $sid -Rights "M" -File
    }

    if (-not $NoTask) { Register-PanelTask $sid }

    Write-Host ""
    if ($NoTask) {
        Write-Host "Hecho: la cuenta '$Account' y sus permisos. La tarea no se ha tocado (-NoTask)." -ForegroundColor Green
        return
    }
    Write-Host "Hecho. El panel corre como '$Account' (sin privilegios) y ya no como SYSTEM." -ForegroundColor Green
    Write-Host "Comprueba el acceso por el dominio:  curl.exe -sS -o NUL -w `"%{http_code}`" https://<tu-dominio>/login"
}

if ($MyInvocation.InvocationName -ne ".") { Invoke-Main }
