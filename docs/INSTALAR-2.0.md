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

Detalle técnico del protocolo, solo en el repositorio: [`AGENT-PROTOCOL.md`](AGENT-PROTOCOL.md).

## 1. El central

Necesitas:

- una máquina Windows siempre encendida (un VPS pequeño basta), a la que lleguen desde internet los puertos 80 y 443 y que
  pueda salir a `steamcommunity.com`, donde el panel comprueba quién entra. Puede ser la de un servidor DayZ;
- un dominio público que apunte a ella; vale uno gratuito de DuckDNS;
- tu **Steam64**, un número de 17 cifras que empieza por 7656119. En Steam, pulsa tu nombre arriba a la derecha y entra en
  «Detalles de la cuenta»: sale debajo del título.

Sigue los pasos en orden, en una PowerShell **de administrador**. Las rutas, el dominio y los nombres son de ejemplo: pon los
tuyos.

### 1.1 El zip

Descarga `SGPanel-Server-<versión>.zip` de [la página de versiones](https://github.com/willy92wins/SimpleGroupPanel/releases)
y descomprímelo, por ejemplo en `C:\SGPanel-Install`. Las órdenes de los pasos siguientes se ejecutan desde la carpeta que
sale de ahí:

```powershell
cd C:\SGPanel-Install\SGPanel-Server
```

### 1.2 Dominio, puertos y Caddy

El panel solo escucha dentro de la máquina. Quien recibe las visitas por HTTPS y se las pasa es Caddy. Haz los apartados 1, 2
y 3 de [`DEPLOY.md`](../deploy/DEPLOY.md), que en el zip está en la carpeta `v3-deploy`.

### 1.3 La carpeta y el programa

Crea `C:\SGPanel` y ciérrala **antes** de poner nada dentro. Windows deja a cualquier usuario cambiar lo que cuelga de `C:\`.
Con estas órdenes solo entran los administradores y SYSTEM; la cuenta del panel entra en el paso 1.6:

```powershell
New-Item -ItemType Directory C:\SGPanel | Out-Null
icacls "C:\SGPanel" /inheritance:d
icacls "C:\SGPanel" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" "*S-1-3-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
Get-ChildItem C:\SGPanel -Force    # no tiene que salir nada
New-Item -ItemType Directory C:\SGPanel\data | Out-Null
```

Si la primera dice que la carpeta ya existe, o si `Get-ChildItem` enseña algo, no la aproveches: quien la creó podría seguir
cambiando lo que haya dentro. Cámbiale el nombre con `Rename-Item C:\SGPanel SGPanel-antes` y empieza otra vez.

Copia dentro el programa y lo que lo acompaña:

```powershell
Copy-Item .\sgpanel-server.exe, .\v3-deploy, .\maps C:\SGPanel -Recurse
```

### 1.4 El agente de cada servidor

Instálalo ahora, como dice el apartado 2.1, aunque el central todavía no esté en marcha. Al acabar imprime los dos bloques que
le faltan al `panel.toml` del central, y sin ellos el central no arranca. Hasta que funcione, es normal que el agente diga que
no puede conectar.

### 1.5 `panel.toml`

Crea `C:\SGPanel\panel.toml` con esto. Es el fichero entero: lo que no pongas toma su valor por defecto, y un central no
necesita `[dayz]` ni `[rcon]`.

```toml
[role]
mode = "central"

[server]
bind = "127.0.0.1"
port = 8443
data_dir = "./data"          # la carpeta `data` que está junto a este fichero
public_url = "https://panel.example.duckdns.org"   # la dirección con la que se abre, sin barra al final
tls = "proxy"
trusted_proxies = ["127.0.0.1/32", "::1/128"]

[auth]
mode = "steam"
owner_steam64 = ["7656119XXXXXXXXXX"]   # tu Steam64: entras con todos los permisos
emergency_link = false       # con true puedes pedir un enlace para entrar si Steam falla (DEPLOY.md, apartado 7)

[central]
agent_stale_seconds = 30     # sin foto en 30 s → «Agente sin conexión»
command_wait_seconds = 15
command_ttl_seconds = 60     # una orden que ningún agente recoge en 60 s caduca
events_retention_days = 30

[incidents]
group_online_max = 4     # alerta si más de estos miembros del mismo grupo están conectados (0 apaga la regla)
group_online_minutes = 5 # durante estos minutos seguidos

# Por cada servidor DayZ, los dos bloques que imprime install-agent.ps1 (paso 1.4), enteros y tal como salen.
[[servers]]
id = "nexo-1"                # el -ServerId del agente; "_panel" está reservado
name = "Nexo Chernarus"
map = "chernarusplus"

[[agents]]
id = "agent-<equipo>-nexo-1"
token_sha256 = "<los 64 caracteres que imprime>"
servers = ["nexo-1"]
```

Comprueba que vale:

```powershell
C:\SGPanel\sgpanel-server.exe check-config --config C:\SGPanel\panel.toml
```

Responde `config válida` y la ruta del fichero. Si falta algo o está mal, dice qué es.

`events_retention_days` es también lo que se guarda la historia de cada jugador para verla en el mapa. Un millón de puntos ocupa unos 34 MB: con 60
jugadores siempre en movimiento, unos 180 MB en 30 días. Si tu `panel.toml` ya trae otro número, manda el tuyo.

El mapa de calor guarda aparte una cuenta por hora: cuánto se ha estado, pasado, peleado o cogido en cada trozo del mapa, y los viajes y las muertes con su sitio.
Son unos pocos MB por servidor. Se guarda 61 días, para poder comparar un mes con el anterior, pero sin saber de quién es cada cosa una vez pasados los
`events_retention_days`.

### 1.6 La cuenta y el arranque

```powershell
powershell -ExecutionPolicy Bypass -File C:\SGPanel\v3-deploy\New-PanelServiceAccount.ps1
```

Crea `svc-sgpanel`, una cuenta sin privilegios que solo puede leer el programa y escribir en `data`, y la tarea programada
`SimpleGroupPanel`, que arranca el panel con Windows y otra vez si se cae. Acaba con «Hecho». Los dos avisos de que faltan
`-ProfileDir` y `-PlayersDb` son normales: el central no lee ficheros de DayZ. Si el central no está en `C:\SGPanel`, añade
`-InstallDir` con su carpeta. El detalle está en `DEPLOY.md`, apartados 5 y 6.

Comprueba que responde. Las dos tienen que dar `200`; recién arrancado tarda unos segundos, así que si sale `000` repítelo:

```powershell
curl.exe -sS -o NUL -w "%{http_code}`n" http://127.0.0.1:8443/login
curl.exe -sS -o NUL -w "%{http_code}`n" https://panel.example.duckdns.org/login
```

Si falla la primera, el motivo está al final de `C:\SGPanel\data\panel.log`. Si solo falla la segunda, es Caddy, el dominio o
los puertos: mira `C:\Caddy\logs\error.log`.

### 1.7 Entrar

Abre `https://panel.example.duckdns.org` y pulsa «Entrar con Steam». Entras con todos los permisos porque tu Steam64 está en
`owner_steam64`; los demás solo ven su propia ficha hasta que les des permisos en «Accesos». Cada servidor sale en el lateral
con su estado: qué significa cada uno está en el apartado 3. El primero puede tardar un minuto en salir: su agente llevaba un
rato sin encontrar el central y lo intenta cada vez más despacio.

### Actualizar el central

1. Detenlo y guarda una copia de su carpeta de datos entera (`[server] data_dir`).
2. Descomprime el zip nuevo. Si el central está en `C:\SGPanel`, haz doble clic en el `install.cmd` de esa carpeta
   descomprimida: lo actualiza sin preguntar nada. Si te pregunta por la carpeta del servidor DayZ, ciérralo: el central no
   está en `C:\SGPanel`. Si está en otra carpeta, en una PowerShell **de administrador**, desde la carpeta descomprimida:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -InstallDir "C:\SGPanel-Central"
   ```

El instalador cambia el programa y arranca la misma tarea programada con la misma cuenta. **`panel.toml` se queda como
está**, con una copia al lado (`panel.toml.<fecha>.bak`). Si no vale para la versión nueva, dice por qué y se para antes de
tocar nada. Si no puede cambiar el programa, vuelve a arrancar el de antes. Si al central no lo arranca una tarea
programada, añade `-NoTask -NoFirewall` y arráncalo tú.

**Hasta la 2.0.0a30, si el central se caía, su tarea no lo arrancaba otra vez.** Tampoco volvía al parar la tarea y arrancarla
enseguida: había que arrancarla dos veces. Al actualizar, el instalador la cambia para que vuelva siempre, y no toca nada más
de ella. Si avisa de que no ha podido, sigue lo que dice. Con la cuenta sin privilegios de
`DEPLOY.md` §5 es una orden para una consola de administrador: le pone otra contraseña a la cuenta y registra la
tarea otra vez. El central se para unos segundos.

**Si avisa de que cualquier usuario puede cambiar el programa o abrir `panel.toml` y `data`**, ejecuta las órdenes que
da, en ese orden y en una consola de administrador: desde entonces solo podrán los administradores y, lo que necesita, la
cuenta del central. No hace falta pararlo. Son las de `DEPLOY.md` §5. El instalador no lo hace solo porque la cuenta
del central puede depender de esos permisos.

**Si avisa de que otra cuenta puede apartar la carpeta del central**, es que está dentro de otra, como `C:\Datos`, a la que
cualquiera puede cambiar el nombre. Ejecuta también las órdenes que da: no la cierran, solo impiden moverla. Lo explica
`DEPLOY.md` §5.

**Para volver a una versión anterior, cambia solo `sgpanel-server.exe`.** Los instaladores hasta la 2.0.0a22 escriben
`panel.toml` desde cero y borrarían tus servidores y agentes.

### Fondo del mapa

El central no tiene DayZ, así que la imagen del terreno sale de uno de estos dos sitios:

- **Cliente portable** (`SGPanel-Client`): si abres el central con él y tienes DayZ instalado, genera la imagen
  de Chernarus desde tu juego, como en la 1.x. Solo vale para servidores con `map = "chernarusplus"`.
- **Imagen en el central**, para quien entre con un navegador normal o para otros mapas. Copia la imagen que ya
  usa el panel local (su `[map] image`) a la máquina del central y asóciala al nombre de mapa de `[[servers]]`:

```toml
[central.maps]
chernarusplus = "C:/SGPanel/maps/chernarus.png"   # png, jpg o webp
```

Si no tienes esa imagen, la genera `map-from-game` en un equipo con el juego DayZ instalado (el servidor
dedicado no trae las teselas):

```powershell
sgpanel-server.exe map-from-game --out chernarus.png --max-size 4096
```

### Zonas de botín en el mapa (opcional)

El mapa puede pintar encima los niveles de botín de la misión. Las de Chernarus van en el zip, en
`maps\chernarus-loot`. El instalador deja la carpeta `maps` junto al `panel.toml` cuando actualiza el central; si lo
has puesto a mano, cópiala tú. Asóciala al nombre de mapa de `[[servers]]`; si no coincide, las zonas no salen:

```toml
[central.loot_tiers]
chernarusplus = "maps/chernarus-loot/loot-tiers.json"   # la ruta es relativa a panel.toml
```

Salen de los ficheros de economía que publica Bohemia y conservan su licencia, ADPL-SA, que no permite el uso
comercial. El detalle está en el `NOTICE.md` de esa carpeta.

Para otro mapa, o si tu misión reparte el botín de otra forma, saca las zonas de la misión de tu servidor. Si el
central está en otra máquina, copia allí dos ficheros de esa carpeta: `areaflags.map` y `cfglimitsdefinition.xml`.

```powershell
sgpanel-server.exe map-loot-tiers --mission C:\DayZServer\mpmissions\regular.namalsk --out maps\namalsk-loot
```

Después, asócialas igual: `namalsk = "maps/namalsk-loot/loot-tiers.json"`.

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
`secret_env`. La sección admite además `banlist_id`, la banlist opcional con la que el central
puede banear y leer baneos por CFTools (vacío = sin baneos por CFTools). Admite dos formas: el
UUID del grant que enseña CFTools (`00000000-0000-4000-8000-0000000000b1`; el central lo traduce
una sola vez a su `object_id` con `GET /v1/@app/grants`) o directamente el `object_id` de 24
hexadecimales en minúsculas (`0000000000000000000000b1`), que es el único con el que
`GET /v1/banlist/{id}/bans` responde. Si se pone el UUID y la aplicación no tiene grant sobre esa
banlist, la lectura falla con un aviso claro. `check-config` rechaza cualquier otra clave. Con la
función lista, `GET /api/me` del central devuelve `"cftools": true` y la ficha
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
ranking, información, whitelist y cola de prioridad). Los baneos necesitan además `banlist_id`
(el UUID del grant o su `object_id` de 24 hex en minúsculas; ver arriba): con él,
`POST …/players/{steam64}/ban` va primero a CFTools y, si CFTools falla por red o 5xx, cae al
agente con `fallback_reason`. La ruta `GET /api/servers/{server_id}/cftools/bans-online` cruza los
jugadores de la última foto con la banlist usando ese mismo `banlist_id`. Requiere
`players.view` y `players.ban`. Si la lista supera las 5.000 entradas, el panel muestra
las coincidencias leídas y deja sin comprobar a los identificados sin coincidencia.

### Iconos de objetos

El inventario del panel dibuja siluetas SVG; si subes un PNG por clase de objeto (por ejemplo
`AKM.png`), el central lo sirve en su lugar. Los PNG se guardan en disco en `data_dir/icons/`
(nunca en el repo) y se puede subir o borrar con un token propio de subida:

```toml
[central.icons]
upload_token_sha256 = "<sha256 del token de subida, hex minúsculas>"
```

Sin la tabla (o con `upload_token_sha256` vacío) la subida está desactivada y todo funciona igual:
`GET /api/icons` y `GET /api/icons/{clase}.png` piden sesión; `PUT` y `DELETE /api/icons/{clase}`
responden 404. `check-config` rechaza cualquier otra clave.

Genera un token y su sha256 en la máquina del central (el token en claro **no** se escribe en
`panel.toml`: va solo en la cabecera `Authorization` al subir):

```powershell
$token = python -c "import secrets; print(secrets.token_hex(32))"
$token
python -c "import hashlib, sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())" $token
```

El segundo valor es el que va en `upload_token_sha256`; reinicia el central. Sube un PNG crudo
(≤ 1 MiB, entre 1 y 1024 px de ancho y alto) así:

```powershell
Invoke-WebRequest -Method Put -Uri "https://panel.example.duckdns.org/api/icons/AKM" `
  -Headers @{ Authorization = "Bearer $token" } -InFile "AKM.png"
```

Responde `{"class": "akm", "bytes": n}`; `DELETE /api/icons/AKM` con la misma cabecera lo borra
(204, o 404 si no existe).

## 2. Un agente por servidor DayZ

Repite esto en la máquina de **cada** servidor. Da igual que tenga ya el panel local o no: el agente va aparte. Hacen
falta la URL del central y el mod de servidor StorageLogger, que no viene en este zip, cargado con
`-servermod=@StorageLogger`. Con el servidor en marcha, en `<ProfileDir>\StorageLogger` tiene que haber dos ficheros que
cambian cada 10 segundos:

- `status.json`, el latido. Sin él, el central no sabe si el servidor está encendido y lo da siempre por «En línea».
- `players.json`, quién está conectado y dónde. Las versiones viejas del mod no lo escriben: entonces el panel solo reconoce
  a los conectados que están en un grupo de SimpleGroup, y el mapa enseña su última posición conocida.

El servidor tiene que arrancar además con `-adminlog`: los eventos y la historia de cada jugador salen de su registro `.ADM`,
que sin eso no existe. Con `adminLogPlayerList = 1` en `serverDZ.cfg`, apunta también dónde está cada uno cada 5 minutos.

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
- antes de copiar nada cierra la carpeta (solo la abren los administradores y SYSTEM), y se para si no puede o si
  dentro hay algo de otra cuenta o un enlace;
- copia el exe a `C:\SGPanel-Agent-<ServerId>\` (aparte del panel local, que no se toca, y de
  cualquier otro agente de la máquina);
- lee el RCon de la config de BattlEye del servidor;
- genera el token del agente en `C:\SGPanel-Agent-<ServerId>\agent.token` (solo Administradores y
  SYSTEM) y **no lo imprime nunca**;
- escribe y valida el `panel.toml` del agente (un puerto libre a partir del 8444, en loopback) con
  `[map] world_size` (ver `-WorldSize`);
- registra y arranca la tarea programada `SimpleGroupPanel-Agent-<ServerId>` (con Windows, como SYSTEM,
  y otra vez a los 5 segundos si se cae) y comprueba `/healthz`;
- al terminar **imprime los bloques `[[servers]]` y `[[agents]]`** para el central.

No abre ningún puerto de entrada. `-Uninstall` quita la tarea (pasa el mismo `-ServerId`).

**Para actualizar el agente**, repítelo desde el zip nuevo. Basta con su `-ServerId`, o con `-InstallDir` si lo pusiste en
otra carpeta:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-agent.ps1 -ServerId "nexo-1"
```

Cambia el exe y arranca la misma tarea con la misma cuenta. Si la tarea es de la 2.0.0a30 o anterior, la cambia para que
arranque otra vez el agente si se cae. No cambia permisos: si la carpeta está abierta, avisa y da las órdenes para cerrarla.
El token no cambia, y **`panel.toml` se queda como está**, con una copia al lado (`panel.toml.<fecha>.bak`). Si no vale para
la versión nueva, dice por qué y se para antes de tocar nada.

Si la carpeta del agente está dentro de otra que puede mover cualquiera, como `C:\Datos\SGPanel-Agent`, el script avisa al
instalar y al actualizar, y da las órdenes para impedirlo. Son las de `DEPLOY.md` §5.

Al actualizar manda `panel.toml`: si pasas otros valores, el script avisa de que no los usa. Para cambiar algo, edita el
fichero y reinicia la tarea. Eso incluye la clave de RCon, que solo se lee de BattlEye en la instalación nueva. Con
`-RewriteConfig` se escribe de nuevo con los parámetros que pases, y solo se conservan el puerto, el id y el token.

| Parámetro | Para qué | Por defecto |
|---|---|---|
| `-DayZDir`, `-ProfileDir` | Carpeta del servidor y su `-profiles=` | obligatorios al instalar |
| `-CentralUrl` | URL del central (https) | obligatorio al instalar |
| `-ServerId` | Id corto y único del servidor (minúsculas, cifras, `-`, `_`) | obligatorio al instalar |
| `-ServerName` | Nombre que se ve en el central | `-ServerId` |
| `-Mission` | Misión, para encontrar `players.db` y el mapa | `dayzOffline.chernarusplus` |
| `-Map` | Nombre del mapa (el `map =` del central) | el sufijo de `-Mission` |
| `-WorldSize` | Tamaño del mundo en metros, para las posiciones del mapa | tabla de mapas conocidos |
| `-AgentId` | Id del agente (`[[agents]].id` del central) | `agent-<equipo>-<ServerId>` |
| `-Port` | Puerto de `/healthz` en loopback | el primero libre desde `8444` |
| `-TaskName` | Nombre de la tarea programada | `SimpleGroupPanel-Agent-<ServerId>` |
| `-InstallDir` | Carpeta del agente. Mejor si cuelga directamente del disco | `C:\SGPanel-Agent-<ServerId>` |
| `-BattlEyeCfg` | Ruta del `BEServer_x64*.cfg` si no la encuentra | lo busca en `<ProfileDir>\BattlEye`, `<DayZDir>\battleye` y `<ProfileDir>` |
| `-RewriteConfig` | Escribir `panel.toml` de nuevo en un agente ya instalado | se deja como está |
| `-RotateToken` | Cambiar el token de un agente ya instalado (§4) | se conserva |

Todo lo que no pases se deriva de `-ServerId`, así que **dos agentes en la misma máquina** solo
necesitan otro `-ServerId` (ver «Dos agentes en la misma máquina», más abajo). Si `-InstallDir`
apunta a la carpeta de un agente de **otro** servidor, el script se niega y dice qué cambiar
(`-InstallDir`, `-TaskName`, `-Port` y `-AgentId`): no toca nada de la instalación que ya está.

Un agente instalado con los valores de la 2.0 (`C:\SGPanel-Agent`, tarea `SimpleGroupPanel-Agent`,
puerto 8444) se reconoce por el `server_id` de su `panel.toml` y se actualiza donde está: no hay que
migrarlo a mano. Si a su fichero le faltan `[map] world_size` y `[dayz] server_dir`, añádelos, o repite con
`-RewriteConfig` y todos los parámetros.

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

Usa una carpeta **aparte** del panel local, por ejemplo `C:\SGPanel-Agent\`, con su propio `data\`. Créala y ciérrala
**antes** de poner nada dentro: Windows deja a cualquier usuario cambiar lo que cuelga de `C:\`, y lo de esta carpeta lo
ejecuta SYSTEM. Con estas órdenes solo entran los administradores y SYSTEM, así que lo que sigue también se hace en una
PowerShell de administrador:

```powershell
New-Item -ItemType Directory C:\SGPanel-Agent | Out-Null
icacls "C:\SGPanel-Agent" /inheritance:d
icacls "C:\SGPanel-Agent" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" "*S-1-3-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
Get-ChildItem C:\SGPanel-Agent -Force    # no tiene que salir nada
New-Item -ItemType Directory C:\SGPanel-Agent\data | Out-Null
```

Si la primera dice que la carpeta ya existe y no es la de tu agente, no la aproveches: quien la creó podría seguir
cambiando lo que haya dentro. Cámbiale el nombre y empieza otra vez, igual que si `Get-ChildItem` enseña algo.

Todo lo que se ponga dentro lo hereda, también `agent.token` y `panel.toml`:

```
C:\SGPanel-Agent\
  sgpanel-server.exe     (el mismo exe del zip SGPanel-Server)
  panel.toml
  agent.token            (una línea: el token del apartado «Token»)
  data\
```

**Si el agente ya estaba montado a mano**, actualízalo con `install-agent.ps1` (§2.1): pone un exe nuevo, avisa si la
carpeta o algo de dentro es de otra cuenta y da las órdenes para cerrarla. Con la tarea de esta guía, que corre como
SYSTEM, suelen ser estas. No hace falta parar el agente:

```powershell
takeown /F "C:\SGPanel-Agent" /A
icacls "C:\SGPanel-Agent" /reset
icacls "C:\SGPanel-Agent" /inheritance:d
icacls "C:\SGPanel-Agent" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" "*S-1-3-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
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
server_dir = "C:/DayZServer"   # con players_db, activa el inventario leído de players.db
# mods = ["@CF", "@MiMod"]     # solo si el agente no puede leer la línea de comandos del servidor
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
$command = '"' + "$dir\sgpanel-server.exe" + '" --config "' + "$dir\panel.toml" + '" >> "' + "$dir\data\agent.log" + '" 2>&1'
# Si el agente se cae, el `for` lo arranca otra vez a los 5 segundos.
$cmdArgs = '/c "for /l %i in (0,0,1) do @(' + $command + ' & ' + [Environment]::SystemDirectory + '\ping.exe -n 6 127.0.0.1 >nul)"'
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
2. Si el central ya estaba en marcha, reinícialo. Se para unos segundos:

   ```powershell
   Stop-ScheduledTask -TaskName SimpleGroupPanel; Start-ScheduledTask -TaskName SimpleGroupPanel
   ```

El central no arranca si:
- dos servidores tienen el mismo id;
- un servidor no tiene agente o tiene dos;
- un hash no tiene 64 caracteres hexadecimales.

## 3. Comprobar que funciona

1. **En la máquina del agente:**

   ```powershell
   Invoke-RestMethod http://127.0.0.1:8444/healthz
   ```

   Debe dar `ok: True`, `last_publish` reciente y `last_error` vacío. Si el central acaba de arrancar, dale un minuto: hasta
   que el agente lo vuelve a intentar, sigue enseñando el último fallo.
2. **En la web del central:** el lateral de servidores muestra cada uno con su estado.

| Estado en el lateral | Qué significa | Qué mirar |
|---|---|---|
| En línea | El agente publica y el servidor DayZ late, o nunca ha tenido latido | Si está parado y sale así, falta `StorageLogger` |
| Servidor caído | El agente publica, pero el servidor DayZ se ha parado o ha dejado de latir | El servidor DayZ y `StorageLogger` |
| Agente sin conexión | El central no recibe fotos desde hace más de `agent_stale_seconds` | La tarea programada del agente, `data\agent.log` y la salida a Internet |
| Sin datos | Ese servidor no ha mandado nunca una foto | El `server_id`, el token y el `[[agents]]` del central |

**Errores típicos en `agent.log`:**
- **401:** el token no coincide con ningún `token_sha256` del central.
- **403:** el token es válido, pero ese agente no es dueño de ese `server_id`.

En los dos casos el agente reintenta cada 60 s.

## 4. Cambiar o retirar un agente

- **Rotar el token:**
  1. en la máquina del agente, `install-agent.ps1 -ServerId <id> -RotateToken`: cambia `agent.token`, reinicia el
     agente e imprime el `token_sha256` nuevo;
  2. ponlo en el `[[agents]]` del central y reinicia el central. Hasta entonces el agente recibe un 401.
- **Retirarlo:**
  1. quita sus bloques del central y reinícialo;
  2. en la máquina del agente: `Unregister-ScheduledTask -TaskName "SimpleGroupPanel-Agent-<id>"` (o
     `install-agent.ps1 -ServerId <id> -Uninstall`), y borra la carpeta del agente
     (`C:\SGPanel-Agent-<id>`, o `C:\SGPanel-Agent` si es de la 2.0).

  El panel local no se toca.
