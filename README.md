# SimpleGroup Panel

Panel web HTTPS (certificado autofirmado) de solo lectura para un servidor DayZ con el mod SimpleGroup: estado de grupos y jugadores, kick por RCon BattlEye, reset de personaje de jugadores desconectados y, desde V1.5, sacar miembros de un grupo y disolverlo a través del canal de órdenes del mod. Corre en la misma máquina que el servidor DayZ.

## Puesta en marcha

Requiere Python 3.11+.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install fastapi "uvicorn[standard]" cryptography argon2-cffi pytest httpx
copy panel.example.toml panel.toml
```

### 1. Contraseña

```powershell
.venv\Scripts\python -m sgpanel set-password
```

Pega el hash argon2 que imprime en `panel.toml`, sección `[auth]`, clave `password_hash`. Sin hash el servicio **no arranca** (fail-closed).

### 2. Rutas en `panel.toml`

- `[server]`: `bind`, `port`, `data_dir` (ahí viven `panel.db`, el certificado y `backups/`).
- `[dayz]`: `profile_dir` = carpeta `-profiles=` del servidor (dentro está `SimpleGroup/` y los `.ADM`); `players_db` = ruta a `storage_1/players.db` de la misión; `adm_glob`.
- `[rcon]`: `host`, `port`, `password` (o la variable de entorno `SGPANEL_RCON_PASSWORD`, que gana al fichero).
- `[reset]`: `mode` = `delete` (por defecto, verificado: `DELETE FROM Players WHERE UID=?`, exige jugador fuera de RCon y última línea ADM de desconexión, con backup previo), `alive0` (`UPDATE Players SET Alive=0`, también verificado), `pending` (botón deshabilitado, la API devuelve 409) o `queued`.

### 3. Arranque

```powershell
.venv\Scripts\python -m sgpanel --config panel.toml
```

Abre `https://<IP-del-servidor>:<port>/login` desde cualquier admin.

## V1.5 — órdenes de admin sobre grupos

El mod SimpleGroup no permite que un admin saque a alguien de un grupo ni lo disuelva (sus RPC exigen ser líder o miembro). V1.5 añade un **canal por ficheros** entre el panel y el mod: el panel deja la orden en la carpeta de perfil del servidor, el mod la ejecuta en el juego y deja el resultado. El contrato completo (rutas, JSON, códigos y plazos) está en [`docs/ADMIN-QUEUE.md`](docs/ADMIN-QUEUE.md); panel y mod se implementan contra ese documento.

Qué añade el panel:

- **Detalle de grupo** (pestaña Grupos, click en una fila): botón «Disolver grupo» (pide escribir el nombre exacto del grupo) y «Sacar del grupo» por miembro. Ambos se deshabilitan con un tooltip si el canal no está vivo.
- **Sondeo del resultado**: tras lanzar una orden se consulta `GET /api/orders/{id}` cada 2 s hasta que el mod responde; el resultado (aplicada / falló / cancelada / sin confirmar) sale en el aviso y el estado se refresca.
- **Chip de salud** con el estado del canal de admin.
- Toda orden queda en `admin_orders` de `panel.db` y en la auditoría, con el `m_Result` y el `m_Detail` que devuelva el mod. Si el mod no contesta, la orden queda `cancelled` (no se aplicó) o `unknown` (el mod la cogió pero no respondió: compruébalo en la lista de grupos).

Cómo se activa en el mod (`config.json` del mod, migración de config):

```json
{ "m_AdminQueueEnabled": true, "m_AdminQueuePollSeconds": 5 }
```

- `m_AdminQueueEnabled` (bool, **false** por defecto): con `false` el mod no crea `<profile>/SimpleGroup/admin/`, no lee `inbox/` y no escribe `status.json`; el panel lo detecta, muestra «Canal admin inactivo» y devuelve 503 al intentar encolar.
- `m_AdminQueuePollSeconds` (int, 5 por defecto, acotado a [2, 60]): cada cuánto mira el mod el `inbox/`. El panel da el canal por vivo si `status.json` tiene menos de `3 * m_PollSeconds + 5` segundos de antigüedad.

Sin el mod actualizado a la versión con canal (o con el canal desactivado) el panel sigue funcionando igual: el resto de funciones no cambian.

## V2a — ficha de inventario (solo lectura)

Requiere un mod con **canal de órdenes v2** (`m_Version: 2` en `status.json` y `inventory_snapshot` dentro de `m_Actions`). Con el mod v1 el panel sigue funcionando, pero el inventario responde `409` con «el mod no soporta inventario (actualízalo)»; no es un fallo del panel.

- `POST /api/players/{steam64}/inventory/snapshot` (con sesión y CSRF, como el resto de rutas que escriben): encola `inventory_snapshot`, espera el resultado con los plazos del canal (`3 * m_PollSeconds + 10` s, más 30 s de cortesía si el mod ya cogió la orden) y devuelve `{status, result, data, source, taken_at}`.
- `source` es `live` para una foto en vivo y `disconnect` cuando el mod devuelve la foto guardada al desconectarse (`docs/SPEC-V2.md` §1.5); `taken_at` es la fecha que dé el mod o, si no la manda, el momento en que el panel recibió la foto.
- `not_online` y `not_alive` llegan con HTTP 200 y ese `result`: significan que el mod no pudo leer el inventario, no un error del panel. Canal no vivo: `503`. `m_Data` malformado o fuera de límites (profundidad > 6, más de 400 objetos): `502` controlado, sin traza.
- Cada consulta queda en `inventory_ops` de `panel.db` (quién, cuándo, Steam64, acción, resultado y número de objetos) y en la auditoría. La foto no se guarda en la base de datos.
- Un `outbox/<id>.json` de más de 256 KB se trata como `failed` («snapshot too large»), según el contrato v2.

## Mapa

El repositorio **no** incluye ninguna imagen del juego (las texturas son de Bohemia Interactive). El mapa puede llegar por dos vías:

1. **Generada en el equipo del admin desde su DayZ.** El cliente portable sirve `GET /__client/map.png` en su proxy local: la primera vez monta el mapa desde `<DayZ>/addons/worlds_chernarusplus_data.pbo` (las 1024 teselas satélite `layers/S_<i>_<j>_lco.paa`, rejilla 32×32 de 512 px) en segundo plano y lo cachea en la carpeta de datos del cliente. Mientras se genera responde `503` con `Retry-After`; si no hay DayZ, o solo está el PBO del servidor dedicado (teselas stub de 8×8), responde `404`. La imagen nunca se pide ni se envía al servidor.
2. **Imagen propia servida por el servidor.** El backend del panel permite configurar una imagen propia del mundo en la sección `[map]` de `panel.toml`.

La generación también está disponible por línea de comandos, en cualquier equipo con DayZ instalado (autodetecta Steam por el registro y `libraryfolders.vdf`; `--pbo` para una ruta concreta):

```powershell
.venv\Scripts\python -m sgpanel map-from-game --out chernarus.png --max-size 4096
```

Decodifica el PBO y los PAA (DXT1/DXT3/DXT5, LZO1X y LZSS propios) con la biblioteca estándar y monta **solo las teselas** `S_<i>_<j>_lco` con el norte arriba, midiendo el solape en las costuras. Lee únicamente las cabeceras y el mipmap necesario de cada tesela (no carga los 281 MB del PBO en memoria). El PBO del servidor dedicado se detecta por sus teselas de 8×8 y se rechaza con un mensaje explícito. Los tests usan PBO/PAA sintéticos; las texturas reales no entran en el repo.

## Huella del certificado

En el primer arranque se genera el certificado autofirmado y se imprime su huella SHA-256 por consola. También queda en `<data_dir>/cert-fingerprint.txt` y se muestra en la página de login: los admins deben compararla con la que les pase el dueño antes de escribir la contraseña. Equivalente con la librería del proyecto:

```powershell
.venv\Scripts\python -c "from sgpanel import tls; print(tls.cert_fingerprint('data/cert.pem'))"
```

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```
