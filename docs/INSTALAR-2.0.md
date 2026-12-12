# Instalar el Panel 2.0 (fase 1): un central y un agente por servidor

> Estado: **alpha**. Fase 1 = solo lectura de todos los servidores desde un sitio, más kick, ban y unban por
> RCon. Las órdenes del mod (disolver grupo, quitar miembro), el reset y el inventario **siguen en el panel
> local** de cada servidor, que no se desinstala.

## Cómo encaja

```
navegador ──HTTPS──▶ Caddy ──▶ CENTRAL (VPS o máquina propia)
                                   ▲  ▲
               HTTPS saliente ─────┘  └───── HTTPS saliente
                     │                            │
            AGENTE (máquina del         AGENTE (máquina del
            servidor DayZ «nexo-1»)     servidor DayZ «nexo-2»)
```

- El **central** no lee ficheros de DayZ: guarda lo que le mandan los agentes y sirve la web.
- Cada **agente** corre en la máquina de su servidor DayZ. Lee lo mismo que el panel local (perfil, `.ADM`,
  `players.db`, RCon) y lo **empuja** al central cada 5 s. También recoge del central las órdenes kick/ban/unban
  y las ejecuta por RCon.
- El agente **solo hace conexiones salientes** al central. No abre ningún puerto hacia fuera: en la máquina del
  servidor DayZ no hay que tocar el router ni el firewall.
- Cada agente se identifica con su propio **token**. El central guarda solo su sha256 y cada token solo vale
  para su servidor.

Detalle técnico del protocolo: [`AGENT-PROTOCOL.md`](AGENT-PROTOCOL.md).

## 1. El central

Necesitas una máquina siempre encendida con un dominio público (un VPS pequeño basta) y el mismo montaje que
el panel 1.x en modo Steam: Caddy delante, el panel en loopback. Sigue
[`deploy/DEPLOY.md`](../deploy/DEPLOY.md) §1–§3 (dominio, puertos 80/443 y Caddy) y §5–§6 (cuenta de servicio
y arranque como servicio). Lo único distinto es el `panel.toml`:

```toml
[role]
mode = "central"

[server]
bind = "127.0.0.1"
port = 8443
data_dir = "./data"
public_url = "https://panel.example.duckdns.org"
tls = "proxy"
trusted_proxies = ["127.0.0.1/32", "::1/128"]

[auth]
mode = "steam"
owner_steam64 = ["7656119XXXXXXXXXX"]   # tu Steam64

[central]
agent_stale_seconds = 30     # sin foto en 30 s → «Agente sin conexión»
command_wait_seconds = 15
command_ttl_seconds = 60     # una orden que ningún agente recoge en 60 s caduca
events_retention_days = 14

# Un bloque por servidor DayZ…
[[servers]]
id = "nexo-1"
name = "Nexo Chernarus"
map = "chernarusplus"

# …y uno por agente (se rellenan en el paso 2).
[[agents]]
id = "maquina-nexo-1"
token_sha256 = "<sha256 del token del agente>"
servers = ["nexo-1"]
```

### Fondo del mapa

El central no tiene DayZ, así que la imagen del terreno sale de uno de estos dos sitios:

- **Cliente portable** (`SGPanel-Client`): si abres el central con él y tienes DayZ instalado, genera la imagen
  de Chernarus desde tu juego, como en la 1.x. Solo vale para servidores con `map = "chernarusplus"`.
- **Imagen en el central**, para quien entre con un navegador normal o para otros mapas. Copia la imagen que ya
  usa el panel local (su `[map] image`) a la máquina del central y asóciala al nombre de mapa de `[[servers]]`:

```toml
[central.maps]
chernarusplus = "C:/SGPanel-Central/maps/chernarus.png"   # png, jpg o webp
```

Si no tienes esa imagen, la genera `map-from-game` en un equipo con el juego DayZ instalado (el servidor
dedicado no trae las teselas):

```powershell
sgpanel-server.exe map-from-game --out chernarus.png --max-size 4096
```

### Perfil de CFTools (opcional)

La ficha de un jugador puede llevar un atajo a su perfil de CFTools. Hace falta una aplicación
registrada en <https://developer.cftools.cloud>:

1. Crea la aplicación y copia su **application id** y su **secret**.
2. Déjalos en variables de entorno de la **máquina del central** (nunca en `panel.toml`):

```powershell
[Environment]::SetEnvironmentVariable("SGPANEL_CFTOOLS_APPLICATIONID", "<application id>", "Machine")
[Environment]::SetEnvironmentVariable("SGPANEL_CFTOOLS_SECRET", "<secret>", "Machine")
```

3. Actívalo en el `panel.toml` del central y reinícialo:

```toml
[central.cftools]
enabled = true
```

Si son otras variables las que tienen los valores, se cambian con `application_id_env` y
`secret_env`. La sección admite además `banlist_id`, el UUID opcional de la banlist con la que el
central puede banear por CFTools (vacío = sin baneos por CFTools); `check-config` rechaza cualquier
otra clave. Con la función lista, `GET /api/me` del central devuelve `"cftools": true` y la ficha
enseña el botón; si falta cualquiera de las dos variables, queda apagada (la ruta responde 503 y el
botón no aparece). Las credenciales no se escriben nunca en el TOML, en el log ni en una respuesta;
las consultas se cachean (24 h si CFTools conoce la cuenta, 1 h si no) y el token se renueva solo
cuando CFTools lo da por vencido.

Para atar cada servidor del panel con su servidor de CFTools, cada `[[servers]]` admite
`cftools_server_api_id` (UUID opcional):

```toml
[[servers]]
id = "nexo-1"
name = "Nexo Chernarus"
cftools_server_api_id = "00000000-0000-4000-8000-000000000002"
```

Sin esa clave, las rutas de CFTools de ese servidor responden `configured: false` (estadísticas,
ranking, información, whitelist y cola de prioridad). Los baneos necesitan además `banlist_id`: con
él, `POST …/players/{steam64}/ban` va primero a CFTools y, si CFTools falla por red o 5xx, cae al
agente con `fallback_reason`.

En modo central no hace falta `[dayz]` ni `[rcon]`. Comprueba la configuración antes de arrancar:

```powershell
sgpanel-server.exe check-config --config panel.toml
```

## 2. Un agente por servidor DayZ

Repite esto en la máquina de **cada** servidor. Requisitos: el panel local ya instalado o no (da igual, el
agente va aparte), StorageLogger cargado con `-servermod` (sin su latido el central verá el servidor como
«caído») y la URL del central.

### 2.1 Instalación en un comando

1. Descarga el zip `SGPanel-Server-<versión>.zip` de la release y descomprímelo (por ejemplo en
   `C:\SGPanel-Install\`).
2. En una PowerShell **de administrador**, desde la carpeta `SGPanel-Server` descomprimida:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-agent.ps1 `
  -DayZDir "C:\DayZServer" -ProfileDir "C:\DayZServer\profiles" `
  -Mission "dayzOffline.chernarusplus" `
  -CentralUrl "https://panel.example.duckdns.org" `
  -ServerId "nexo-1" -ServerName "Nexo Chernarus"
```

El script:
- copia el exe a `C:\SGPanel-Agent-<ServerId>\` (aparte del panel local, que no se toca, y de
  cualquier otro agente de la máquina);
- lee el RCon de la config de BattlEye del servidor;
- genera el token del agente en `C:\SGPanel-Agent-<ServerId>\agent.token` (solo Administradores y
  SYSTEM) y **no lo imprime nunca**;
- escribe y valida el `panel.toml` del agente (un puerto libre a partir del 8444, en loopback) con
  `[map] world_size` (ver `-WorldSize`);
- registra y arranca la tarea programada `SimpleGroupPanel-Agent-<ServerId>` (con Windows, como SYSTEM,
  se reinicia si cae) y comprueba `/healthz`;
- al terminar **imprime los bloques `[[servers]]` y `[[agents]]`** para el central.

No abre ningún puerto de entrada. Reejecutarlo actualiza el exe y la config y conserva el token
(`-RotateToken` para cambiarlo). `-Uninstall` quita la tarea (pasa el mismo `-ServerId`).

| Parámetro | Para qué | Por defecto |
|---|---|---|
| `-DayZDir`, `-ProfileDir` | Carpeta del servidor y su `-profiles=` | obligatorios |
| `-CentralUrl` | URL del central (https) | obligatorio |
| `-ServerId` | Id corto y único del servidor (minúsculas, cifras, `-`, `_`) | obligatorio |
| `-ServerName` | Nombre que se ve en el central | `-ServerId` |
| `-Mission` | Misión, para encontrar `players.db` y el mapa | `dayzOffline.chernarusplus` |
| `-Map` | Nombre del mapa (el `map =` del central) | el sufijo de `-Mission` |
| `-WorldSize` | Tamaño del mundo en metros, para las posiciones del mapa | tabla de mapas conocidos |
| `-AgentId` | Id del agente (`[[agents]].id` del central) | `agent-<equipo>-<ServerId>` |
| `-Port` | Puerto de `/healthz` en loopback | el primero libre desde `8444` |
| `-TaskName` | Nombre de la tarea programada | `SimpleGroupPanel-Agent-<ServerId>` |
| `-InstallDir` | Carpeta del agente | `C:\SGPanel-Agent-<ServerId>` |
| `-BattlEyeCfg` | Ruta del `BEServer_x64*.cfg` si no la encuentra | búsqueda automática |

Todo lo que no pases se deriva de `-ServerId`, así que **dos agentes en la misma máquina** solo
necesitan otro `-ServerId` (ver «Dos agentes en la misma máquina», más abajo). Si `-InstallDir`
apunta a la carpeta de un agente de **otro** servidor, el script se niega y dice qué cambiar
(`-InstallDir`, `-TaskName`, `-Port` y `-AgentId`): no toca nada de la instalación que ya está.

Un agente instalado con los valores de la 2.0 (`C:\SGPanel-Agent`, tarea `SimpleGroupPanel-Agent`,
puerto 8444) se reconoce por el `server_id` de su `panel.toml` y se actualiza donde está: no hay que
migrarlo a mano.

### `-WorldSize`: tamaño del mundo

El central coloca las posiciones de cada servidor con el tamaño del mundo de su mapa. El agente lo
escribe en `[map] world_size` y sin él los mapas que no son Chernarus salen descolocados. Si no pasas
`-WorldSize`, se usa la tabla:

| Mapa | `world_size` |
|---|---|
| `chernarusplus` | 15360 |
| `enoch` (Livonia) | 12800 |
| `namalsk` | 12800 |

Con cualquier otro mapa el script **exige** `-WorldSize` (en metros) y no instala nada:

```powershell
-Mission "dayzOffline.deerisle" -WorldSize 16384
```

### Dos agentes en la misma máquina

Una máquina Windows puede correr varios servidores DayZ, cada uno con su agente (su propio
`-DayZDir` y `-ProfileDir`). **Basta con otro `-ServerId`**: de él salen la carpeta, la tarea, el
puerto y el id, así que no chocan ni con el panel local (8443) ni entre ellos.

| | Agente de `nexo-1` | Agente de `nexo-2` |
|---|---|---|
| Carpeta | `C:\SGPanel-Agent-nexo-1` | `C:\SGPanel-Agent-nexo-2` |
| Tarea programada | `SimpleGroupPanel-Agent-nexo-1` | `SimpleGroupPanel-Agent-nexo-2` |
| `/healthz` (loopback) | el primero libre desde 8444 (8444) | el siguiente libre (8445) |
| `[[agents]].id` del central | `agent-<equipo>-nexo-1` | `agent-<equipo>-nexo-2` |

```powershell
# 1) el servidor de Chernarus
powershell -ExecutionPolicy Bypass -File .\install-agent.ps1 `
  -DayZDir "C:\DayZServer" -ProfileDir "C:\DayZServer\profiles" `
  -CentralUrl "https://panel.example.duckdns.org" -ServerId "nexo-1" -ServerName "Nexo Chernarus"

# 2) un segundo servidor en la misma máquina: otro -ServerId y su propia carpeta de DayZ
powershell -ExecutionPolicy Bypass -File .\install-agent.ps1 `
  -DayZDir "C:\DayZServer2" -ProfileDir "C:\DayZServer2\profiles" `
  -Mission "dayzOffline.namalsk" `
  -CentralUrl "https://panel.example.duckdns.org" -ServerId "nexo-2" -ServerName "Nexo Namalsk"
```

Cada ejecución imprime sus bloques `[[servers]]` y `[[agents]]`: los dos van al `panel.toml` del
central, con ids distintos y su propio `token_sha256`. **El id del agente tiene que ser único**: el
central no arranca si dos agentes repiten id (ni si un servidor tiene dos agentes), y por eso el id
por defecto lleva el `-ServerId`.

Si necesitas otros valores, se pueden forzar (`-InstallDir`, `-TaskName`, `-Port`, `-AgentId`). Si lo
que pasas apunta a la instalación de otro servidor, el script se para sin tocar nada y te dice cuáles
cambiar. Dos agentes con el **mismo** `-ServerId` en la misma máquina no tienen sentido: un servidor
tiene un agente.

Comprobar los dos:

```powershell
Invoke-RestMethod http://127.0.0.1:8444/healthz
Invoke-RestMethod http://127.0.0.1:8445/healthz
Get-ScheduledTask -TaskName "SimpleGroupPanel-Agent-*" | Select-Object TaskName, State
```

La parada del agente para actualizarlo compara la ruta **exacta** del ejecutable, así que reinstalar
`nexo-1` no tumba el agente de `nexo-2` (ni al revés).

### 2.2 Si lo hace una sesión de Claude en el servidor

Pásale esto (con tus valores):

> Instala el agente del Panel 2.0 de SimpleGroup en esta máquina siguiendo
> `docs/INSTALAR-2.0.md` §2.1 del repo `willy92wins/SimpleGroupPanel`: descarga el zip `SGPanel-Server` de la
> última release, descomprímelo y ejecuta `install-agent.ps1` como administrador con `-DayZDir`, `-ProfileDir`
> y `-Mission` de este servidor, `-CentralUrl <URL del central>`, `-ServerId <id>` y `-ServerName <nombre>`.
> No imprimas ni copies `agent.token`. Al terminar, dame la salida de `/healthz` y los bloques `[[servers]]` y
> `[[agents]]` que imprime el script.

Comprobaciones que debe hacer la sesión antes de ejecutar el script: que la ruta de `-ProfileDir` es la del
`-profiles=` con el que arranca el servidor (ahí están los `.ADM` y `SimpleGroup\`), y que existe
`<ProfileDir>\StorageLogger\status.json`.

### 2.3 Instalación manual (sin el script)

Solo si no puedes usar `install-agent.ps1`.

#### Token

En cualquier máquina con el panel:

```powershell
sgpanel-server.exe agent-token
```

Imprime dos líneas:
- `token:` va **solo** a la máquina del agente;
- `sha256:` va al `token_sha256` de su bloque `[[agents]]` en el central.

El token no se pega en ningún `panel.toml`.

#### Carpeta del agente

Usa una carpeta **aparte** del panel local, por ejemplo `C:\SGPanel-Agent\`, con su propio `data\`:

```
C:\SGPanel-Agent\
  sgpanel-server.exe     (el mismo exe del zip SGPanel-Server)
  panel.toml
  agent.token            (una línea: el token del apartado «Token»)
  data\
```

Deja `agent.token` legible solo por la cuenta que ejecuta el agente:

```powershell
icacls C:\SGPanel-Agent\agent.token /inheritance:r /grant:r "*S-1-5-18:R" "*S-1-5-32-544:R"
```

> **Alternativa al fichero:** la variable de entorno `SGPANEL_AGENT_TOKEN`, que tiene preferencia sobre el
> fichero.

#### `panel.toml` del agente

```toml
[role]
mode = "agent"

[server]
bind = "127.0.0.1"   # obligatorio: el agente solo responde /healthz en loopback
port = 8444          # distinto del panel local (8443)
data_dir = "./data"

[dayz]               # las mismas rutas que el panel local de esta máquina
profile_dir = "C:/DayZServer/profiles"
players_db = "C:/DayZServer/mpmissions/dayzOffline.chernarusplus/storage_1/players.db"
adm_glob = "*.ADM"

[map]                # tamaño del mundo para las posiciones del central
world_size = 15360   # chernarusplus 15360, enoch 12800, namalsk 12800; otro mapa, el suyo

[rcon]               # el mismo RCon que el panel local
host = "127.0.0.1"
port = 2306
password = ""        # o la variable SGPANEL_RCON_PASSWORD

[agent]
id = "maquina-nexo-1"                              # = [[agents]].id del central
server_id = "nexo-1"                               # = [[servers]].id del central
central_url = "https://panel.example.duckdns.org"  # https obligatorio salvo loopback
token_file = "agent.token"
publish_seconds = 5
```

El agente no tiene usuarios: no necesita `[auth]` ni contraseña.

```powershell
cd C:\SGPanel-Agent
.\sgpanel-server.exe check-config --config panel.toml
```

#### Arrancarlo con Windows

Usa una tarea programada como la del panel local, con otro nombre. En una PowerShell de administrador:

```powershell
$dir = "C:\SGPanel-Agent"
$cmdArgs = '/c ""' + "$dir\sgpanel-server.exe" + '" --config "' + "$dir\panel.toml" + '" >> "' + "$dir\data\agent.log" + '" 2>&1"'
$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $cmdArgs -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "S-1-5-18" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "SimpleGroupPanel-Agent" -Action $action -Trigger $trigger -Principal $principal -Settings $settings
Start-ScheduledTask -TaskName "SimpleGroupPanel-Agent"
```

No hace falta ninguna regla de firewall de entrada.

### 2.4 Darlo de alta en el central

1. Añade sus bloques `[[servers]]` y `[[agents]]` (los imprime `install-agent.ps1` al terminar) al `panel.toml` del central.
2. Reinicia el central.

El central no arranca si:
- dos servidores tienen el mismo id;
- un servidor no tiene agente o tiene dos;
- un hash no tiene 64 caracteres hexadecimales.

## 3. Comprobar que funciona

1. **En la máquina del agente:**

   ```powershell
   Invoke-RestMethod http://127.0.0.1:8444/healthz
   ```

   Debe dar `ok: True`, `last_publish` reciente y `last_error` vacío.
2. **En la web del central:** el lateral de servidores muestra cada uno con su estado.

| Estado en el lateral | Qué significa | Qué mirar |
|---|---|---|
| En línea | El agente publica y el servidor DayZ late | — |
| Servidor caído | El agente publica, pero el servidor DayZ está parado o sin latido | El servidor DayZ y `StorageLogger` |
| Agente sin conexión | El central no recibe fotos desde hace más de `agent_stale_seconds` | La tarea programada del agente, `data\agent.log` y la salida a Internet |
| Sin datos | Ese servidor no ha mandado nunca una foto | El `server_id`, el token y el `[[agents]]` del central |

**Errores típicos en `agent.log`:**
- **401:** el token no coincide con ningún `token_sha256` del central.
- **403:** el token es válido, pero ese agente no es dueño de ese `server_id`.

En los dos casos el agente reintenta cada 60 s.

## 4. Cambiar o retirar un agente

- **Rotar el token:**
  1. genera uno nuevo con `agent-token`;
  2. cambia el `token_sha256` en el central y reinicia el central;
  3. sustituye `agent.token` en la máquina del agente y reinicia su tarea.
- **Retirarlo:**
  1. quita sus bloques del central y reinícialo;
  2. en la máquina del agente: `Unregister-ScheduledTask -TaskName "SimpleGroupPanel-Agent-<id>"` (o
     `install-agent.ps1 -ServerId <id> -Uninstall`), y borra la carpeta del agente
     (`C:\SGPanel-Agent-<id>`, o `C:\SGPanel-Agent` si es de la 2.0).

  El panel local no se toca.
