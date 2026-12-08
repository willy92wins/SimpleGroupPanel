# SimpleGroup Panel

Panel web HTTPS (certificado autofirmado) de solo lectura para un servidor DayZ con el mod SimpleGroup: estado de grupos y jugadores, kick por RCon BattlEye y reset de personaje de jugadores desconectados. Corre en la misma máquina que el servidor DayZ.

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
- `[reset]`: `mode` = `delete` (por defecto, verificado: `DELETE FROM Players WHERE UID=?`, exige jugador fuera de RCon y última línea ADM de desconexión, con backup previo), `alive0` (`UPDATE Players SET Alive=0`), `pending` (botón deshabilitado, la API devuelve 409) o `queued`.

### 3. Arranque

```powershell
.venv\Scripts\python -m sgpanel --config panel.toml
```

Abre `https://<IP-del-servidor>:<port>/login` desde cualquier admin.

## Huella del certificado

En el primer arranque se genera el certificado autofirmado y se imprime su huella SHA-256 por consola. También queda en `<data_dir>/cert-fingerprint.txt` y se muestra en la página de login: los admins deben compararla con la que les pase el dueño antes de escribir la contraseña. Equivalente con la librería del proyecto:

```powershell
.venv\Scripts\python -c "from sgpanel import tls; print(tls.cert_fingerprint('data/cert.pem'))"
```

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```
