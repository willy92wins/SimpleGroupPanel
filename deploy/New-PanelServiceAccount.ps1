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
       Programador de tareas. No guarda ninguna contrasena en ningun sitio:
       la tarea se registra con logon S4U («no guardar contrasena»).
    2. Concede ACL solo sobre lo que el panel necesita: la carpeta de
       instalacion (lectura y ejecucion), el propio panel.toml (lectura
       explicita: el instalador V2 le quita la herencia), la carpeta de datos
       (escritura: panel.db, backups, log), el perfil del servidor DayZ
       (lectura) y la carpeta del mod para las ordenes y players.db
       (escritura).
    3. Registra (o reemplaza) la tarea programada que arranca el panel al
       iniciar Windows con esa cuenta y lo reinicia si se cae.

  No toca el firewall ni Caddy: eso esta en deploy/DEPLOY.md.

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
  Registra la tarea guardando la contrasena de la cuenta (logon con contrasena) en vez
  de S4U. La contrasena se pide con Read-Host -AsSecureString: no hay parametro para
  pasarla en claro. Es la alternativa cuando el registro con S4U da «Acceso denegado».
  Si la cuenta la creo este script, se le pone la contrasena indicada.

.PARAMETER Uninstall
  Quita la tarea programada. La cuenta y las ACL se conservan.

.PARAMETER DryRun
  Ensenya el plan y termina sin tocar el sistema (no necesita administrador).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File deploy\New-PanelServiceAccount.ps1 `
      -ProfileDir C:\DayZServer\profiles `
      -PlayersDb C:\DayZServer\mpmissions\dayzOffline.chernarusplus\storage_1\players.db

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File deploy\New-PanelServiceAccount.ps1 -DryRun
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

function Ensure-ServiceAccount([string]$Name) {
    $sid = ConvertTo-AccountSid $Name
    if ($sid) {
        Write-Info "La cuenta local '$Name' ya existe ($sid); no se toca."
        return $sid
    }

    if (-not (Get-Command New-LocalUser -ErrorAction SilentlyContinue)) {
        Stop-Script "New-LocalUser no esta disponible (hace falta Windows 10 / Server 2016 o superior): crea la cuenta '$Name' a mano y vuelve a ejecutar con -Account."
    }

    Write-Step "Creando la cuenta local sin privilegios '$Name'"
    # Contrasena aleatoria que no se guarda: la tarea usa S4U y no la necesita.
    $bytes = New-Object byte[] 24
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $plain = [Convert]::ToBase64String($bytes)
    $secure = ConvertTo-SecureString $plain -AsPlainText -Force
    $plain = $null
    New-LocalUser -Name $Name -Password $secure -PasswordNeverExpires -UserMayNotChangePassword `
        -AccountNeverExpires -Description "Cuenta de servicio de SimpleGroup Panel" | Out-Null
    $secure = $null
    # La contraseña de la cuenta recién creada es aleatoria y no se guarda: si se registra
    # la tarea con contraseña (-Password) hay que ponerle la que se pida (ver Register-PanelTask).
    $script:AccountCreated = $true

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

function Register-PanelTask {
    $exe = Join-Path $InstallDir "sgpanel-server.exe"
    $config = Join-Path $InstallDir "panel.toml"
    if (-not (Test-Path -LiteralPath $exe)) { Stop-Script "No encuentro $exe. Descomprime el panel en $InstallDir." }
    if (-not (Test-Path -LiteralPath $config)) { Write-Warn "No existe ${config}: la tarea arrancara el panel y este no arrancara hasta que exista." }

    $log = Join-Path $script:DataDirResolved "panel.log"
    $command = '/c ""' + $exe + '" --config "' + $config + '" >> "' + $log + '" 2>&1"'
    $description = "SimpleGroup Panel como cuenta de servicio (loopback, detras de Caddy)"

    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $command -WorkingDirectory $InstallDir
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew

    # La tarea anterior NO se borra antes de registrar la nueva. Si el registro falla (con
    # S4U lo tipico es «Acceso denegado»), el servidor tiene que seguir con la tarea que
    # tenia: se guarda su definicion para poder restaurarla.
    $previousXml = $null
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        try { $previousXml = Export-ScheduledTask -TaskName $TaskName -ErrorAction Stop }
        catch { Write-Warn "No se pudo exportar la tarea actual '$TaskName' ($($_.Exception.Message)); si el registro falla habra que registrarla a mano." }
    }

    if ($Password) {
        # Alternativa documentada al S4U: la tarea guarda la contraseña de la cuenta. Se
        # pide con Read-Host -AsSecureString: no hay parámetro con la contraseña en claro.
        $secure = Read-Host -AsSecureString "Contrasena de la cuenta local '$Account'"
        if ($secure.Length -eq 0) { Stop-Script "Contrasena vacia: no se registra la tarea." }
        if ($script:AccountCreated) {
            # La cuenta creada por este script nace con una contraseña aleatoria que no se
            # guarda; para el logon con contraseña se le pone la que se acaba de pedir.
            Set-LocalUser -Name $Account -Password $secure
            Write-Info "Contrasena de '$Account' igual a la indicada (solo la usa el Programador de tareas)."
        }
        Write-Step "Registrando la tarea '$TaskName' con la cuenta '$Account' y contrasena"
        try {
            Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -User $Account -Password $secure `
                -RunLevel Limited -Settings $settings -Description $description -Force -ErrorAction Stop | Out-Null
        } catch {
            $why = $_.Exception.Message
            Restore-PanelTask $previousXml
            Write-Host "ERROR: no se pudo registrar la tarea '$TaskName' con la cuenta '$Account': $why" -ForegroundColor Red
            Write-Host "  La cuenta necesita «Iniciar sesion como tarea por lotes» (secpol.msc > Asignacion de derechos de usuario)."
            Write-Host "  Si la cuenta no existe o la contrasena no es la suya, corrigelo y vuelve a ejecutar el script."
            exit 1
        }
        $secure = $null
    } else {
        # S4U = «no guardar contrasena»: la cuenta no tiene contrasena util y la
        # tarea solo accede a recursos locales (el panel no usa credenciales de red).
        $principal = New-ScheduledTaskPrincipal -UserId $Account -LogonType S4U -RunLevel Limited
        Write-Step "Registrando la tarea '$TaskName' con la cuenta '$Account' (sin contrasena, S4U)"
        try {
            Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
                -Description $description -Force -ErrorAction Stop | Out-Null
        } catch {
            $why = $_.Exception.Message
            Restore-PanelTask $previousXml
            Write-Host "ERROR: no se pudo registrar la tarea '$TaskName' con la cuenta '$Account' y logon S4U («no guardar contrasena»): $why" -ForegroundColor Red
            Write-Host "  Con «Acceso denegado» casi siempre falta el derecho «Iniciar sesion como tarea por lotes»:"
            Write-Host "    secpol.msc > Seguridad local > Asignacion de derechos de usuario > «Iniciar sesion como tarea por lotes»."
            Write-Host "  Alternativa: registra la tarea con la contrasena de la cuenta ejecutando otra vez con -Password"
            Write-Host "  (te la pedira con Read-Host -AsSecureString; no hay parametro para pasarla en claro)."
            if ($previousXml) { Write-Host "  La tarea anterior '$TaskName' se ha restaurado." } else { Write-Host "  No habia tarea anterior que restaurar." }
            exit 1
        }
    }

    Start-ScheduledTask -TaskName $TaskName
    $state = "Unknown"
    for ($i = 0; $i -lt 5; $i++) {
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

# Vuelve a dejar la tarea que habia antes si el registro de la nueva falla.
function Restore-PanelTask([string]$Xml) {
    if (-not $Xml) { return }
    try {
        Register-ScheduledTask -TaskName $TaskName -Xml $Xml -Force -ErrorAction Stop | Out-Null
        Write-Info "Se ha restaurado la tarea anterior '$TaskName'."
    } catch {
        Write-Warn "No se pudo restaurar la tarea anterior '$TaskName' ($($_.Exception.Message)). Registrala a mano."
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
    Write-Info "Cuenta: crear si no existe; sin contrasena guardada; sin inicio de sesion interactivo"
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
        Write-Info "Tarea '$TaskName': cuenta '$Account' con logon por contrasena (se pide con Read-Host), al iniciar Windows"
    } else {
        Write-Info "Tarea '$TaskName': cuenta '$Account', logon S4U (sin contrasena), al iniciar Windows, reinicio a los 1 min, ejecucion ilimitada"
    }
    Write-Info "No se toca el firewall ni Caddy (ver deploy/DEPLOY.md)."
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
    if (-not $ProfileDir) { Write-Warn "Sin -ProfileDir el panel no podra leer groups.json, vehicles.json ni los .ADM." }
    if (-not $PlayersDb) { Write-Warn "Sin -PlayersDb el reset de personaje no funcionara (y players.db no se podra leer)." }

    $sid = Ensure-ServiceAccount $Account
    Set-LogonRights $sid

    Write-Step "Permisos: solo lo que el panel necesita"
    Grant-PathAcl -Path $InstallDir -AccountSid $sid -Rights "RX"
    # El instalador V2 deja panel.toml con /inheritance:r (solo Administradores y SYSTEM):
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

    if (-not $NoTask) { Register-PanelTask }

    Write-Host ""
    Write-Host "Hecho. El panel corre como '$Account' (sin privilegios) y ya no como SYSTEM." -ForegroundColor Green
    Write-Host "Comprueba el acceso por el dominio:  curl.exe -sS -o NUL -w `"%{http_code}`" https://<tu-dominio>/login"
}

if ($MyInvocation.InvocationName -ne ".") { Invoke-Main }
