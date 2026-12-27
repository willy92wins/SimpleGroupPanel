# Despliegue en el servidor: Caddy, dominio dinámico y cuenta de servicio

**¿Vas a montar el central 2.0?** Empieza por el apartado 1 de `INSTALAR-2.0.md`,
que en el zip está en la carpeta de arriba. Desde ahí solo hacen falta los apartados
1, 2 y 3 de esta guía; los demás los nombra cuando los necesita.

El resto es la receta para el servidor Windows que ya tiene DayZ y el panel V2 instalado
(`C:\SGPanel`, ver `LEEME.txt`). Al terminar, el panel se abre en
`https://<tu-dominio>` con certificado de Let's Encrypt, solo se entra con Steam
y el proceso corre con una cuenta local sin privilegios, no como SYSTEM.

Lo que hay en esta carpeta, que en el zip se llama `v3-deploy` y al instalar queda
en `C:\SGPanel\v3-deploy`:

| Fichero | Para qué |
|---|---|
| `Caddyfile` | Vhost de Caddy: 80/443, certificado automático, `X-Forwarded-For` y cabeceras. |
| `New-PanelServiceAccount.ps1` | Crea la cuenta de servicio, sus permisos y la tarea que arranca el panel. |
| `DEPLOY.md` | Este documento. |

Nada de esto se ejecuta solo: los pasos los lanzas tú. Los nombres
(`panel.example.duckdns.org`, `C:\SGPanel`, `C:\DayZServer`, `76561190000000001`)
son de ejemplo; cámbialos por los tuyos.

Cómo queda:

```
internet --80/443--> Caddy --HTTP 127.0.0.1:8443--> panel --RCon 127.0.0.1:2306--> DayZ
```

El panel deja de escuchar fuera de loopback (`[server] bind = "127.0.0.1"`) y
deja de emitir su certificado propio (`[server] tls = "proxy"`): el TLS lo pone
Caddy y el panel sirve HTTP solo para Caddy. El cliente portable ya no hace
falta para entrar (sigue sirviendo para generar la imagen del mapa).

## 0. Antes de empezar

Esto es para pasar a Caddy un panel V2 que ya funciona. Para un central nuevo no hace falta: ve al apartado 1.

- PowerShell **como administrador** en el servidor.
- El panel V2 está instalado en `C:\SGPanel` (binario `sgpanel-server.exe`,
  `panel.toml`, `data\`) y el servidor DayZ en `C:\DayZServer` con los perfiles en
  `C:\DayZServer\profiles` y la misión en
  `C:\DayZServer\mpmissions\dayzOffline.chernarusplus`.
- Copia de seguridad de `panel.db` **antes** de tocar nada (§8). La conversión a
  modo Steam añade tablas (`users`, `grants`, `user_sessions`, `openid_nonces`);
  no borra nada, pero se vuelve atrás copiando.
- El panel necesita **salida HTTPS** a `steamcommunity.com` (login OpenID). Si el
  firewall del proveedor filtra la salida, hay que permitirla: el login no
  funciona sin eso.
- Tiempo del sistema sincronizado (Windows lo hace solo): el nonce de OpenID
  caduca en 5 minutos y Let's Encrypt valida por hora.

## 1. Dominio dinámico (DuckDNS) y su actualizador

1. Crea la cuenta en DuckDNS y añade un subdominio, p. ej. `panel.example`
   (el nombre completo será `panel.example.duckdns.org`). Anota el **token**.
2. La IP pública del servidor debe ser alcanzable. Si el operador te cambia la IP,
   el actualizador la vuelve a publicar; eso no arregla los puertos, solo el DNS.
3. Crea `C:\Caddy` y ciérrala **antes** de poner nada dentro. Windows deja a cualquier
   usuario cambiar lo que cuelga de `C:\`, y lo de esta carpeta lo ejecuta SYSTEM. Con
   estas órdenes solo entran los administradores y SYSTEM, que es quien arranca Caddy y
   escribe en `logs`. Desde aquí, todo lo de esta carpeta se hace en una PowerShell de
   administrador:

```powershell
New-Item -ItemType Directory C:\Caddy | Out-Null
icacls "C:\Caddy" /inheritance:d
icacls "C:\Caddy" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" "*S-1-3-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
Get-ChildItem C:\Caddy -Force    # no tiene que salir nada
New-Item -ItemType Directory C:\Caddy\logs | Out-Null
```

Si la primera dice que la carpeta ya existe, no la aproveches: quien la creó podría
seguir cambiando lo que haya dentro. Si es la de un Caddy que ya funciona, haz lo que
dice «Si ya tenías Caddy instalado», al final del apartado 3. Si no, cámbiale el nombre
con `Rename-Item C:\Caddy Caddy-antes` y empieza otra vez, igual que si `Get-ChildItem`
enseña algo. Las dos `icacls` van por separado: juntas, `icacls` dice que ha ido bien y
no quita nada.

4. Programa el actualizador cada 5 minutos (sin IP fija en la URL: DuckDNS toma la
   IP de origen):

```powershell
schtasks.exe /Create /F /TN DuckDNS /SC MINUTE /MO 5 /RU SYSTEM /TR 'curl.exe -fsS "https://www.duckdns.org/update?domains=panel.example&token=TU_TOKEN&ip=" -o C:\Caddy\duckdns-last.txt'
Start-ScheduledTask -TaskName DuckDNS
Start-Sleep 5
Get-Content C:\Caddy\duckdns-last.txt    # debe decir OK
```

5. Comprueba desde fuera que el nombre resuelve a la IP del servidor:

```powershell
Resolve-DnsName panel.example.duckdns.org
```

Si no hay IP pública o el operador la bloquea, este despliegue no sirve: Let's Encrypt
tiene que poder validar el dominio desde internet.

## 2. Puertos 80 y 443

Primero comprueba que no los usa ya otro programa de esta máquina:

```powershell
Get-NetTCPConnection -State Listen -LocalPort 80, 443 -ErrorAction SilentlyContinue |
    ForEach-Object { "{0}: {1}" -f $_.LocalPort, (Get-Process -Id $_.OwningProcess).ProcessName }
```

No tiene que salir nada. Si sale `System`, suele ser IIS, el servidor web de Windows. Si no
lo usas para nada, apágalo y repite la comprobación:

```powershell
Stop-Service W3SVC
Set-Service W3SVC -StartupType Disabled
```

Si dice que `W3SVC` no existe, no es IIS, sino otro programa que usa el servidor web de
Windows: `netsh http show servicestate`, en esta misma consola, enseña su número de proceso.

Si es otro programa, o si IIS sirve otra web, Caddy no puede arrancar mientras tenga esos
puertos: cámbiaselos o usa otra máquina.

Después, ábrelos en tres sitios: firewall de Windows, router/NAT y, si aplica, el
firewall del proveedor del servidor.

```powershell
New-NetFirewallRule -DisplayName "Caddy HTTP"  -Direction Inbound -Protocol TCP -LocalPort 80  -Action Allow
New-NetFirewallRule -DisplayName "Caddy HTTPS" -Direction Inbound -Protocol TCP -LocalPort 443 -Action Allow
# La regla de la V2 abría 8443 al exterior; ya no hace falta.
Get-NetFirewallRule -DisplayName "SimpleGroup Panel (SimpleGroupPanel)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
```

El 80 solo se usa para redirigir a 443 y para la validación de Let's Encrypt; no lo
cierres. El 8443 no debe llegar desde fuera: si el router lo tenía redirigido,
quita esa regla. Cuando Caddy esté instalado (paso 3), comprueba desde un equipo
de fuera que da `308`, la redirección a HTTPS:

```powershell
curl.exe -sS -o NUL -w "%{http_code}`n" http://panel.example.duckdns.org/
```

## 3. Instalar Caddy como servicio

Caddy se descarga de su web oficial; no hace falta .NET ni nada más. Para
Windows la descarga es un **`.exe` ya compilado**, no un zip: no hay que
descomprimir nada (un `Expand-Archive` sobre el `.exe` falla con «no es un
archivo comprimido»).

La carpeta `C:\Caddy` es la del apartado 1, ya cerrada. Si te saltaste ese paso, créala y
ciérrala antes de descargar nada.

```powershell
# Devuelve directamente el binario: -o C:\Caddy\caddy.exe
curl.exe -L -o C:\Caddy\caddy.exe "https://caddyserver.com/api/download?os=windows&arch=amd64"
C:\Caddy\caddy.exe version
Copy-Item .\v3-deploy\Caddyfile C:\Caddy\Caddyfile -Force    # desde la carpeta descomprimida del zip
notepad C:\Caddy\Caddyfile                                   # dominio y correo
```

Si en vez de la API descargas el zip de la página de releases de Caddy
(`caddy_<versión>_windows_amd64.zip`), entonces sí: `Expand-Archive` y quédate
con el `caddy.exe` que hay dentro. Comprueba que el fichero es un ejecutable
(`C:\Caddy\caddy.exe version` imprime la versión); si imprime texto raro, has
guardado el zip o una página de error con extensión `.exe`.

El `Caddyfile` trae cinco cosas que no debes quitar:

- el vhost con el nombre del dominio: Caddy pide el certificado a Let's Encrypt
  por su cuenta en cuanto ese nombre es público y los puertos 80/443 llegan;
- `reverse_proxy 127.0.0.1:8443`, que tiene que llevar **el mismo puerto** que
  `[server] port` de `panel.toml`;
- `header_up X-Forwarded-For {http.request.remote.host}`: sin esta cabecera el
  panel cree que todo el mundo es `127.0.0.1` y el límite de peticiones por IP y
  la auditoría por persona dejan de tener sentido;
- el `log_skip` de `/auth/steam/return` y `/auth/emergency`: esas dos rutas llevan
  en la query el `state` de OpenID y el token de emergencia, que siguen valiendo
  si la petición se rechaza antes de llegar al panel; no deben quedar en el log
  de acceso;
- el **log de errores** de Caddy (`log default` con `format filter`): un error
  HTTP del proxy (un **502** con el panel reiniciando) se registra aparte, con
  la URI completa, y ese filtro borra la query para que tampoco ahí queden el
  `state` ni el token. Escribe en `C:\Caddy\logs\error.log`.

Todo esto pide **Caddy ≥ 2.8** (`log_skip` y `format filter` no existen antes);
con esa versión el fichero valida tal cual. No vuelvas a añadir `read_body_idle`:
esa opción no existe en Caddy y 2.8.4 rechaza el fichero entero por ella. El log
de acceso de Uvicorn va apagado por el mismo motivo que `log_skip`.

No añadas `tls internal` ni una `Content-Security-Policy`: lo primero vuelve al
certificado propio; lo segundo sustituye la CSP que pone el panel
(`sgpanel/app.py:423`) y deja la interfaz sin scripts.

Valida el fichero (falla con mensaje claro si hay una errata) y regístralo como
servicio:

```powershell
C:\Caddy\caddy.exe validate --config C:\Caddy\Caddyfile --adapter caddyfile
sc.exe create caddy start= auto DisplayName= "Caddy" binPath= "C:\Caddy\caddy.exe run --config C:\Caddy\Caddyfile --adapter caddyfile"
sc.exe failure caddy reset= 86400 actions= restart/5000/restart/5000/restart/5000
net start caddy
```

`validate` tiene que acabar en `Valid configuration`, aunque antes dé algún aviso. Si
`net start` dice que el proceso terminó de forma inesperada (error 1067), el motivo está
al final de `C:\Caddy\logs\error.log`. `listen tcp :80: bind` es que otro programa usa
ese puerto: vuelve al principio del apartado 2.

Los certificados quedan en la carpeta de datos de Caddy. Al correr como SYSTEM
esa carpeta es `C:\Windows\System32\config\systemprofile\AppData\Roaming\Caddy`;
cópiala en tus copias de seguridad para no volver a pedir certificados (Let's
Encrypt limita cuántos se emiten por dominio y semana). Tras editar el Caddyfile:

```powershell
C:\Caddy\caddy.exe reload --config C:\Caddy\Caddyfile --adapter caddyfile
```

El log de acceso está en `C:\Caddy\logs\access.log` (lo crea Caddy; la carpeta
tiene que existir, la crea el apartado 1). Las peticiones a
`/auth/steam/return` y `/auth/emergency` **no** aparecen: es intencionado (ver
arriba).

### Si ya tenías Caddy instalado

Hasta ahora cualquier usuario del equipo podía cambiar lo que hay en `C:\Caddy`, y
cerrarla no deshace lo que alguien haya hecho antes. Prepara otra carpeta al lado, sin
parar el servicio:

```powershell
New-Item -ItemType Directory C:\Caddy-nueva | Out-Null
icacls "C:\Caddy-nueva" /inheritance:d
icacls "C:\Caddy-nueva" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" "*S-1-3-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
Get-ChildItem C:\Caddy-nueva -Force    # no tiene que salir nada
New-Item -ItemType Directory C:\Caddy-nueva\logs | Out-Null
curl.exe -fL -o C:\Caddy-nueva\caddy.exe "https://caddyserver.com/api/download?os=windows&arch=amd64"
Copy-Item C:\Caddy\Caddyfile C:\Caddy-nueva\Caddyfile
notepad C:\Caddy-nueva\Caddyfile       # comprueba que es el tuyo
C:\Caddy-nueva\caddy.exe validate --config C:\Caddy-nueva\Caddyfile --adapter caddyfile
```

Si la primera dice que la carpeta ya existe, o la cuarta enseña algo, borra
`C:\Caddy-nueva` y empieza otra vez. Si la última dice `Valid configuration`, cambia una
por otra. Mientras tanto, el panel no se ve desde fuera:

```powershell
net stop caddy
Rename-Item C:\Caddy Caddy-antes
Rename-Item C:\Caddy-nueva Caddy
```

Si alguna da error, algo tiene abierta la carpeta: ciérralo y repítela. Arranca Caddy
solo cuando las dos carpetas hayan cambiado de nombre:

```powershell
net start caddy
```

Si en la de antes tenías algo más tuyo, míralo y cópialo también. Cuando el panel se vea
bien, borra `C:\Caddy-antes`.

### Plazos y peticiones simultáneas (revisión de Sol, hallazgos 14 y R2 P0/P2)

El panel acota el **tamaño** del cuerpo (64 KB), pero no cuánto puede tardar en
llegar: un cliente que mande 1 KB por minuto mantendría la petición abierta. Son
tres los límites que lo cierran, y ninguno es un cupo global de peticiones:

- **Caddy**, en el bloque global del Caddyfile (opción `servers` > `timeouts`):
  `read_header 10s`, `read_body 30s` (plazo total de la subida) e `idle 60s`
  (conexiones ociosas). No se fija `write`: los sondeos de RCon/ADM pueden tardar
  y cortarlos rompería la interfaz. Del mismo modo no hay `read_body_idle`: esa
  opción no existe en Caddy y 2.8.4 rechaza el fichero.
- **El panel**, plazo propio de `30 s` para leer el cuerpo (`NetGate`): al vencer
  responde `408` sin llegar al router.
- **El panel**, subidas simultáneas **por IP** (`netguard.MAX_PENDING_BODIES_PER_IP`,
  4): la quinta subida con el cuerpo pendiente desde la misma IP recibe `429` al
  momento y se libera al terminar cada lectura. No hay tope global de peticiones:
  una IP sin cuenta no puede dejar al resto del panel respondiendo `503` (el
  `limit_concurrency` de Uvicorn de la ronda 1 se retiró por eso).

`C:\Caddy\caddy.exe validate --config C:\Caddy\Caddyfile --adapter caddyfile`
comprueba la sintaxis de los dos bloques; si sale `Valid configuration` y el
servicio arranca, los plazos están activos (no hay nada que comprobar a mano).

## 4. `panel.toml` en modo Steam

**Si vas a crear `C:\SGPanel` a mano**, ciérrala **antes** de poner nada dentro. Windows
deja a cualquier usuario del equipo abrir y cambiar lo que cuelga de `C:\`, y ahí van a
estar `panel.toml`, que lleva la clave de RCon, y `data\panel.db`. Con estas órdenes solo
entran los administradores y SYSTEM; la cuenta del panel entra con el script del
apartado 5. En una PowerShell de administrador:

```powershell
New-Item -ItemType Directory C:\SGPanel | Out-Null
icacls "C:\SGPanel" /inheritance:d
icacls "C:\SGPanel" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" "*S-1-3-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"
Get-ChildItem C:\SGPanel -Force    # no tiene que salir nada
New-Item -ItemType Directory C:\SGPanel\data | Out-Null
```

Si la primera dice que la carpeta ya existe y es la de tu panel, ciérrala con las órdenes
del final del apartado 5. Si no es la tuya, o si `Get-ChildItem` enseña algo, cámbiale el
nombre y empieza otra vez: quien la creó podría seguir cambiando lo que haya dentro.

Copia `C:\SGPanel\v3-deploy\panel.example.toml` a `C:\SGPanel\panel.toml` y deja así lo
que manda V3 (SPEC-V3 §2). Es para el panel de un servidor; el de un central es otro, y
está entero en `INSTALAR-2.0.md`:

```toml
[server]
bind = "127.0.0.1"                                  # loopback: solo Caddy le habla
port = 8443                                         # el mismo del reverse_proxy
data_dir = "C:/SGPanel/data"                        # barras normales: en TOML la \ hay que doblarla
public_url = "https://panel.example.duckdns.org"    # sin barra final; base del return_to de OpenID
trusted_proxies = ["127.0.0.1/32", "::1/128"]       # solo de estos peers se cree X-Forwarded-For
tls = "proxy"                                       # Caddy termina TLS; el panel sirve HTTP en loopback

[auth]
mode = "steam"
owner_steam64 = ["76561190000000001"]               # dueños irrevocables (pon los tuyos)
idle_minutes = 43200                                # 30 días sin actividad
absolute_hours = 720                                # 30 días como máximo
emergency_link = false                              # §12; ver paso 7
password_hash = ""                                  # no se usa con mode = "steam"

[ratelimit]
per_ip_per_minute = 120
login_per_ip_per_minute = 10

[conflict]
scope = "privileged"
include_owner = true
grace_seconds = 60
recent_logout_minutes = 0

[audit]
retention_days = 180
```

`idle_minutes` y `absolute_hours` cierran la sesión web: la primera tras ese
tiempo sin actividad y la segunda aunque se esté usando. Sin esas dos líneas el
panel usa 30 días para las dos. Un `panel.toml` copiado antes de la 2.0.0a18
trae `idle_minutes = 30` y `absolute_hours = 12`, que cierran la sesión a la
media hora sin tocar nada: cámbialas o bórralas y reinicia el panel. Las
sesiones se guardan en `panel.db`, así que un reinicio no echa a nadie.

La sección nueva `[storage.categories]` (BRIEF H7) agrupa por categoría los
classnames que escribe `SimpleGroup/admin/storage_counts.json`; el panel no toca
ese fichero, solo lo lee. Patrones con `*` (distingue mayúsculas); la **primera**
categoría que casa gana, así que el orden importa, y lo que no casa va a «Otros»:

```toml
[storage.categories]
"Bidones" = ["Barrel_*"]
"Cajas" = ["WoodenCrate", "*Crate*"]
"Cofres" = ["SeaChest", "*Chest*"]
```

Sin la sección se usa esa misma tabla por defecto. Si está mal formada (no es
una tabla, una categoría sin patrones o `"Otros"` declarado), `check-config` y el
arranque fallan con el mensaje de la sección; no se agrupa a medias.

Las demás secciones (`[dayz]`, `[rcon]`, `[reset]`, `[map]`, `[incidents]`) se
quedan como en la V2. `[dayz] adm_timezone` (nueva) dice en qué zona está la
hora del `.ADM`: `"local"` por defecto (la de la máquina del servidor, que es
la que DayZ usa al escribir el fichero) o un nombre IANA (`"Europe/Madrid"`) si
el panel corre en otra zona —en Windows los nombres IANA salen del paquete
`tzdata`, que el ejecutable ya incluye—; un nombre desconocido impide arrancar. Arranque
fail-closed (`sgpanel/config.py:277` y
`sgpanel/config.py:292`): con `mode = "steam"` el panel **no arranca** sin
`public_url` https ni sin al menos un `owner_steam64` válido, y con
`tls = "proxy"` exige que el bind efectivo sea loopback. Comprueba sin arrancar:

```powershell
C:\SGPanel\sgpanel-server.exe check-config --config C:\SGPanel\panel.toml
```

`public_url` tiene que ser exactamente la URL con la que se abre el panel
(esquema, dominio y sin barra final): es la base de `openid.return_to` y de
`openid.realm`, y el retorno de Steam se valida contra ella. Si entras por otro
nombre, el login falla con 403.

## 5. Cuenta de servicio sin privilegios

En la V2 la tarea programada arrancaba el panel como SYSTEM
(`install-windows.ps1`), con acceso total al servidor. En V3 el panel
corre con una cuenta local normal, sin inicio de sesión interactivo y solo con
permisos sobre lo que lee y escribe.

El script hace tres cosas y nada más: crea la cuenta (por defecto
`svc-sgpanel`, un usuario local normal), le da las ACL y registra la tarea. Usa
SID (no nombres) para las ACL, así que funciona igual en Windows en cualquier
idioma, y se puede repetir: reemplaza la tarea y los permisos. Al acabar para el
panel y lo arranca con la cuenta nueva: son unos segundos.

```powershell
# 1) Plan, sin tocar nada (no hace falta ser administrador):
powershell -ExecutionPolicy Bypass -File C:\SGPanel\v3-deploy\New-PanelServiceAccount.ps1 -DryRun

# 2) De verdad, en una PowerShell de administrador:
powershell -ExecutionPolicy Bypass -File C:\SGPanel\v3-deploy\New-PanelServiceAccount.ps1 `
    -InstallDir C:\SGPanel `
    -ProfileDir C:\DayZServer\profiles `
    -PlayersDb  C:\DayZServer\mpmissions\dayzOffline.chernarusplus\storage_1\players.db
```

En un central, quita `-ProfileDir` y `-PlayersDb`: no lee ficheros de DayZ. El script avisa
de que faltan y sigue.

Qué puede tocar la cuenta (y nada más):

| Ruta | Permiso | Para qué |
|---|---|---|
| `C:\SGPanel` | Lectura y ejecución | el `.exe`, los estáticos y `panel.toml` |
| `C:\SGPanel\panel.toml` | Lectura (explícita) | el instalador lo deja solo para Administradores y SYSTEM, así que el permiso de la carpeta no le llega: el script lo concede aparte |
| `C:\SGPanel\data` | Modificar | `panel.db`, `backups\`, `panel.log` |
| `C:\DayZServer\profiles` | Lectura | `SimpleGroup/config.json`, `SimpleGroup/events/`, `.ADM` |
| `SimpleGroup/` junto a `players.db` | Lectura | `groups.json`, copias de recuperación y `vehicles.json` del guardado activo |
| `C:\DayZServer\profiles\SimpleGroup\admin` | Modificar | `inbox/` de órdenes, `outbox/`, `status.json` |
| carpeta de `players.db` y el propio `players.db` | Modificar | leer el personaje y el reset (`DELETE FROM Players`); SQLite crea ahí `-journal`/`-wal` |

Lo que **no** tiene: no es administrador, no es SYSTEM y no puede iniciar sesión
en el escritorio ni por escritorio remoto. Si el servidor DayZ corre con otra
cuenta, dale también acceso a `SimpleGroup\admin` para que mod y panel compartan
el canal de órdenes (normalmente ya lo tiene).

**Su contraseña no la ve nadie.** Es aleatoria: el script la genera y se la da al
Programador de tareas, que la guarda en el Administrador de credenciales de Windows.
No sale en la consola ni queda en ningún fichero del panel. Cada vez que repites el
script pone otra. Si la cuenta la usa otra tarea, por ejemplo la de otro panel, esa
dejaría de arrancar, así que el script se para sin tocar nada: usa otra cuenta con
`-Account`, o repítelo con `-Password` y escribe la que ya tiene, que no se cambia.

**Si la cuenta ya existía y no la creó este script**, su contraseña no se cambia. El
script se para sin tocar nada y hay que repetirlo con `-Password`, que la pide sin
enseñarla:

```powershell
powershell -ExecutionPolicy Bypass -File C:\SGPanel\v3-deploy\New-PanelServiceAccount.ps1 -Password `
    -ProfileDir C:\DayZServer\profiles `
    -PlayersDb  C:\DayZServer\mpmissions\dayzOffline.chernarusplus\storage_1\players.db
```

**Si la tarea no se puede registrar**, la que había se queda como estaba y el panel
sigue en marcha. El script dice el motivo y sale con un código distinto de 0.

Si el mod todavía no ha creado `SimpleGroup\admin`, el script avisa: repítelo
cuando exista (o créala tú y vuelve a ejecutarlo).

**Nadie más debe poder escribir en `C:\SGPanel`, ni abrir `panel.toml` y `data`.**
Windows deja a cualquier usuario cambiar lo que cuelga de `C:\`: quien cambie
`sgpanel-server.exe` actúa con la cuenta del panel, y `panel.toml` lleva la clave de
RCon. Una instalación nueva con `install.cmd`, o en una carpeta creada como dice el
apartado 4, ya queda cerrada. Si es de antes o la creaste sin cerrarla, ciérrala
después de ejecutar el script, en una PowerShell de administrador y en este orden:

```powershell
icacls "C:\SGPanel\data" /grant "svc-sgpanel:(OI)(CI)M"
takeown /F "C:\SGPanel" /A
icacls "C:\SGPanel" /reset
icacls "C:\SGPanel" /inheritance:d
icacls "C:\SGPanel" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" "*S-1-3-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-32-545:(OI)(CI)RX"
icacls "C:\SGPanel\panel.toml*" /inheritance:d
icacls "C:\SGPanel\panel.toml*" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" /grant "*S-1-5-18:F" "*S-1-5-32-544:F" "svc-sgpanel:R"
icacls "C:\SGPanel\data" /inheritance:d
icacls "C:\SGPanel\data" /remove:g "*S-1-5-32-545" "*S-1-5-11" "*S-1-1-0" /grant "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "svc-sgpanel:(OI)(CI)M"
```

La primera hace falta si `data` se creó después de ejecutar el script: sin ella,
el panel dejaría de poder escribir ahí. Si aún no existe, créala antes. Las dos
siguientes le quitan el control a quien creó la carpeta, y la cuarta deja de heredar
los permisos de `C:\`. La quinta se los quita a los demás usuarios, que solo podrán leer.
Las cuatro últimas hacen que tampoco lean `panel.toml`, sus copias y `data`; la cuenta
del panel sigue pudiendo. Si ya habías cerrado la carpeta con una guía anterior, bastan
esas cuatro. Si la tarea usa otra cuenta, cambia `svc-sgpanel` por la suya.

No hace falta parar el panel. No juntes en una las de `/inheritance:d` y `/remove:g`:
`icacls` diría que ha ido bien y no quitaría nada. Cuando actualices, el instalador avisa
si algo sigue abierto o si dentro queda algo de otra cuenta.

**Si el panel está dentro de otra carpeta**, por ejemplo en `C:\Datos\SGPanel`, cerrar la
suya no basta. Con el panel parado, cualquier usuario puede cambiarle el nombre a
`C:\Datos` y poner otra en su sitio, y la tarea arrancaría el programa que hubiera en
ella. Lo más sencillo es que la del panel cuelgue directamente del disco, como
`C:\SGPanel` o `D:\SGPanel`. Si no puede ser, ejecuta esto en una PowerShell de
administrador, con cada carpeta que tenga por encima:

```powershell
takeown /F "C:\Datos" /A
icacls "C:\Datos" /deny "*S-1-1-0:(DE,DC,WDAC,WO)"
```

Eso no la cierra: solo impide moverla, borrarla y cambiar sus permisos. Lo que tiene
dentro sigue como estaba. Se deshace con `icacls "C:\Datos" /remove:d "*S-1-1-0"`. El
instalador avisa si hace falta, al instalar y al actualizar, y da las órdenes con tus
rutas.

## 6. Arrancar el panel como servicio

El paso 5 ya registró la tarea `SimpleGroupPanel` con esa cuenta: al iniciar
Windows, otra vez a los 5 segundos si el panel se cae, ejecución sin límite de
tiempo, y la salida a `C:\SGPanel\data\panel.log`. Si prefieres registrarla a
mano (o usar `-NoTask`), lo que hace es:

- acción: `cmd.exe /c "for /l %i in (0,0,1) do @("C:\SGPanel\sgpanel-server.exe" --config "C:\SGPanel\panel.toml" >> "C:\SGPanel\data\panel.log" 2>&1 & C:\Windows\System32\ping.exe -n 6 127.0.0.1 >nul)"`,
  carpeta de trabajo `C:\SGPanel`. El `for` es lo que arranca otra vez el panel cuando
  se cierra, y el `ping`, la espera;
- desencadenador: al iniciar el sistema;
- cuenta: la de servicio, con su contraseña y **sin** «ejecutar con los privilegios
  más altos» (RunLevel Limited). Ponle antes una que sepas, con
  `Set-LocalUser svc-sgpanel -Password (Read-Host -AsSecureString)`. No marques la
  opción de no almacenar la contraseña (S4U): al parar la tarea, el panel seguiría
  en marcha;
- configuración: `StartWhenAvailable`, instancia única y 999 reinicios cada minuto, que
  solo cuentan si Windows no consigue arrancar la tarea.

Para pararlo, para la tarea: si cierras solo el programa, vuelve a los 5 segundos. Para
reiniciarlo, párala y arráncala, y vuelve en unos segundos:

```powershell
Stop-ScheduledTask -TaskName SimpleGroupPanel; Start-ScheduledTask -TaskName SimpleGroupPanel
```

Cada arranque deja en `panel.log` una línea con la fecha y la versión: si hay más de
los que has hecho tú, el panel se está cayendo, y el motivo suele estar justo encima.

Comprobaciones:

```powershell
Get-ScheduledTask -TaskName SimpleGroupPanel | Select-Object TaskName, State
curl.exe -sS -o NUL -w "%{http_code}`n" http://127.0.0.1:8443/login   # 200: el panel vivo
curl.exe -sS -o NUL -w "%{http_code}`n" https://panel.example.duckdns.org/login  # 200: Caddy + panel
```

El primero dice si el panel está en pie; el segundo, si el dominio, el
certificado y el proxy funcionan. Si el segundo da 502 y el primero 200, el
puerto del `reverse_proxy` y el de `panel.toml` no coinciden. Si el primero falla,
mira `C:\SGPanel\data\panel.log`.

El servicio de Caddy también se puede comprobar con `Get-Service caddy`.

## 7. Primer acceso y acceso de emergencia

1. Abre `https://panel.example.duckdns.org/`. El botón «Entrar con Steam»
   (`GET /auth/steam`) te lleva a Steam; al volver, el panel te crea el usuario.
2. El Steam64 que esté en `owner_steam64` entra como dueño, con todos los
   permisos y sin que nadie se los pueda quitar. El resto de cuentas solo ve su
   propia ficha hasta que un dueño les conceda permisos (`/api/users`).
3. En modo Steam **no hay formulario de contraseña**: detrás de Caddy todo llega
   desde loopback y un formulario no protegería nada (SPEC-V3 §12). Si te quedas
   fuera (Steam caído, dueño con la cuenta bloqueada), el acceso de emergencia se
   pide desde la propia consola del servidor:

```powershell
# Con [auth] emergency_link = true y reiniciado el panel:
& C:\SGPanel\sgpanel-server.exe emergency-link --config C:\SGPanel\panel.toml
# imprime: https://panel.example.duckdns.org/auth/emergency?t=<token>
```

El enlace es de un solo uso y caduca a los 10 minutos. Al abrirlo se crea una
sesión de dueño sin Steam64, auditada con `actor.label = "emergency"`; cada uso
queda en la auditoría y el comando también. Si no lo quieres disponible, deja
`emergency_link = false` (o vuelve a ponerlo en `false` y reinicia la tarea):
entonces el comando no emite enlaces.

## 8. Copia de seguridad de `panel.db`

`panel.db` contiene usuarios, permisos, sesiones y auditoría; `panel.toml` los
dueños. Una copia con el panel parado es consistente sin herramientas extra:

```powershell
Stop-ScheduledTask -TaskName SimpleGroupPanel
$copia = "C:\SGPanel\data\backups\panel-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".db"
Copy-Item C:\SGPanel\data\panel.db $copia
Copy-Item C:\SGPanel\data\panel.db-wal "${copia}-wal" -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName SimpleGroupPanel
```

Hazla antes del primer arranque en modo Steam y después con la periodicidad que
quieras, con otra tarea programada que corra como SYSTEM. Si usa un `.ps1`, guárdalo
en una carpeta que solo puedan cambiar los administradores. Los backups de los reset
de personaje ya los guarda el panel en `data\backups\`.

## 9. Volver atrás

**a) Volver al formulario de contraseña sin tocar Caddy** (lo más rápido si el
login de Steam falla y quieres el panel operativo ya). Caddy sigue delante:

```powershell
C:\SGPanel\sgpanel-server.exe set-password          # imprime el hash argon2
# panel.toml:
#   [auth] mode = "password"  y  password_hash = "<hash>"
#   [server] tls = "proxy", bind = "127.0.0.1", port = 8443  (se quedan como están)
Stop-ScheduledTask -TaskName SimpleGroupPanel; Start-ScheduledTask -TaskName SimpleGroupPanel
```

La tabla `user_sessions` queda sin usar; la de la V2 (`sessions`) es la que se
usa en modo password. `owner_steam64` no estorba.

**b) Volver a la V2 entera** (sin Caddy, con el certificado propio y el cliente
portable):

```powershell
sc.exe stop caddy
sc.exe config caddy start= demand
# panel.toml: [auth] mode = "password" (con password_hash),
#             [server] bind = "0.0.0.0", tls = "self", port = 8443
New-NetFirewallRule -DisplayName "SimpleGroup Panel (SimpleGroupPanel)" -Direction Inbound -Protocol TCP -LocalPort 8443 -Action Allow
Stop-ScheduledTask -TaskName SimpleGroupPanel; Start-ScheduledTask -TaskName SimpleGroupPanel
```

Y en el router/proveedor, cierra 80/443 hacia el panel y abre 8443 si quieres
volver a entrar por IP. La huella del certificado vuelve a estar en
`data\cert-fingerprint.txt`.

## 10. Problemas típicos

| Síntoma | Causa y arreglo |
|---|---|
| Caddy no arranca: `listen tcp :80: bind: ...` | Otro proceso usa 80/443 (IIS, otro proxy). `netstat -ano \| findstr ":80 "`. |
| Caddy no consigue el certificado | 80/443 no llegan (router, proveedor), DNS sin propagar o un CAA que prohíbe Let's Encrypt. Mira el log de Caddy. |
| 502 en el dominio, 200 en `127.0.0.1:8443` | Puerto del `reverse_proxy` ≠ `[server] port`. |
| El login vuelve con 403 | `public_url` no es exactamente la URL usada (https, dominio, sin barra final) o el reloj está mal. |
| La página sale sin estilos ni scripts | Alguien añadió una `Content-Security-Policy` en Caddy: quítala, la pone el panel. |
| Todas las IP de la auditoría son 127.0.0.1 | Falta `header_up X-Forwarded-For` o `trusted_proxies` no incluye `127.0.0.1/32`. |
| 429 sin venir a cuento | `[ratelimit] per_ip_per_minute` bajo, o mucho tráfico desde una sola IP (NAT). Súbelo y reinicia. |
| La tarea no arranca con `0x41303` o similar | Alguien le ha cambiado la contraseña a la cuenta: repite el script del paso 5. O la cuenta no tiene «Iniciar sesión como tarea por lotes»: `secpol.msc` → Asignación de derechos de usuario. |
| El script del paso 5 no registra la tarea y da `0x80070520` | Este Windows no deja guardar contraseñas. En `secpol.msc` → Directivas locales → Opciones de seguridad, deshabilita «Acceso a redes: no permitir el almacenamiento de contraseñas y credenciales para la autenticación de la red» y repite el script. |
| El panel arranca pero no ve `groups.json`/`players.db` | Comprueba que `players_db` apunta al `storage_N` de la misión y que la cuenta puede leer su subcarpeta `SimpleGroup`. Usa `-InstanceId N` en los instaladores para otra instancia. Verifica los permisos del paso 5. |

## 11. Qué cambia respecto a la V2

- 8443 deja de estar expuesto; el panel escucha en loopback y Caddy ocupa 80/443.
- El proceso deja de ser SYSTEM: cuenta local con permisos mínimos (paso 5).
- En `C:\SGPanel` solo escriben los administradores, y `panel.toml` y `data` solo
  los abren ellos y la cuenta del panel. Actualizar no cambia los permisos: si algo
  sigue abierto, el instalador avisa y da las órdenes para cerrarlo (paso 5).
- El login es con Steam; la contraseña queda solo para el rollback (§9a).
- La tarea programada de la V2 se reemplaza por la que crea el script. Para
  actualizar, `install.cmd` la respeta: arranca la misma tarea con la misma cuenta
  y deja `panel.toml` como está. Los instaladores hasta la 2.0.0a22 no lo hacen
  (vuelven a SYSTEM y a 8443): no los ejecutes después.
