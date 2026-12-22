# Spec — instalador del servidor y cliente portable (2026-12-08)

Objetivo: un instalador para el servidor y una versión portable del cliente. Servidor DayZ de referencia: **Windows, Chernarus** (`dayzOffline.chernarusplus`).

## A. Servidor: `SGPanel-Server-<ver>.zip` sin Python

Contenido del zip:
```
SGPanel-Server/
  sgpanel-server.exe        # PyInstaller --onedir o --onefile del paquete sgpanel (servidor)
  install.cmd               # doble clic: se auto-eleva y llama a install-windows.ps1
  install-windows.ps1       # adaptado de deploy/install-windows.ps1
  uninstall.cmd
  LEEME.txt                 # 10-15 líneas: qué pide, qué abre, dónde queda la huella
```
- **Sin Python en el servidor.** `install-windows.ps1` deja de crear venv y usa `sgpanel-server.exe`.
- Añadir a `sgpanel/__main__.py` dos subcomandos no interactivos (con tests):
  - `hash-stdin`: lee una línea de stdin, imprime el hash argon2. (Lo usa el instalador; la contraseña nunca va en argumentos.)
  - `check-config --config X`: carga + `validate()`; exit 0/2 con el mismo mensaje que el arranque. Con `--json` imprime lo que los instaladores necesitan saber de un `panel.toml` que ya existe, sin claves.
- El instalador copia el contenido a `C:\SGPanel\` por defecto (`-InstallDir`), escribe `panel.toml` y `data\` allí, ACL solo Administradores+SYSTEM (SIDs), tarea programada como SYSTEM al arranque con reinicio, regla de firewall, espera a `/login` 200 con `curl.exe -sk` e imprime la huella. Reejecutarlo = actualizar: conserva `panel.toml` (con una copia `panel.toml.<fecha>.bak`), `data\` y la tarea con su cuenta; `-RewriteConfig` lo escribe de nuevo. Conserva toda la lógica de `deploy/install-windows.ps1` (lectura de `BEServer_x64*.cfg`, avisos, `-Uninstall`, `-NoTask`, `-NoFirewall`), compatible con **Windows PowerShell 5.1**.
- `install.cmd` pide `-DayZDir` y `-ProfileDir` si no se pasan (Read-Host) ni hay ya un panel en `C:\SGPanel`, y `Mission` por defecto `dayzOffline.chernarusplus`.

## B. Cliente portable: `SGPanel-Client-<ver>.zip` → `sgpanel-client.exe`

Problema que resuelve: el certificado es autofirmado y el navegador avisa siempre; además hay que proteger contra un servidor falso.

Diseño [DESIGN]:
- Un solo `.exe` (PyInstaller `--onefile`, **solo librería estándar**: `ssl`, `http.server`, `http.client`, `tkinter`, `json`, `webbrowser`, `subprocess`). Portable: su config `sgpanel-client.json` va **junto al exe** (si la carpeta no es escribible, en `%APPDATA%\SGPanelClient\`).
- Primer arranque (ventana tkinter): pide `host`, `puerto` y muestra la **huella SHA-256** que presenta el servidor (TOFU). El admin la compara con la que le pasó el dueño y pulsa «Confiar». Se guarda `{host, port, fingerprint}`.
- Luego arranca un **proxy local** en `127.0.0.1:<puerto libre>` (ThreadingHTTPServer) que reenvía cada petición al servidor por HTTPS, **verificando en cada conexión** que la huella SHA-256 del certificado (`getpeercert(binary_form=True)`) coincide con la guardada. Si no coincide: corta, no reenvía nada y muestra un aviso rojo (posible suplantación o certificado regenerado; botón para re-confiar solo tras confirmación explícita).
- Reenvío fiel: método, ruta, query, cuerpo, cabeceras (sin hop-by-hop; `Host` reescrito al servidor), respuesta con status/cabeceras/cuerpo; `Set-Cookie` pasa tal cual. Quitar `Strict-Transport-Security` de las respuestas (el proxy local es http). Las cookies `Secure` funcionan en `http://127.0.0.1` en Chromium/Edge (contexto seguro) — **verificarlo** en el gate; si no, el proxy reescribe quitando solo el atributo `Secure` de `Set-Cookie` hacia el navegador local (el tramo a Internet sigue siendo TLS).
- El proxy solo escucha en 127.0.0.1. Abre la UI con Edge en modo app (`msedge --app=http://127.0.0.1:<p>/ --user-data-dir=<carpeta del cliente>\edge-profile`) y si no hay Edge, con `webbrowser.open`. Ventana tkinter pequeña con estado (conectado/huella/servidor) y botón «Abrir panel» / «Salir».
- Timeouts razonables, sin bloquear la UI (hilos). Logs mínimos a `sgpanel-client.log` junto al exe.

## Gates (VERDE mecánico)

1. `pytest -q` verde, incluidos tests nuevos de `hash-stdin`, `check-config` y del proxy del cliente:
   - huella correcta → reenvía y devuelve 200 de `/login` de un `sgpanel` real arrancado en el test (o un HTTPS stub con cert generado por `sgpanel.tls`);
   - huella incorrecta → ninguna petición llega al servidor (contador del stub = 0) y el proxy responde 502 con el aviso;
   - login completo a través del proxy (cookie de sesión + CSRF) y `/api/state` → 200.
2. Build reproducible: `build\build.ps1` crea venv de build, instala `pyinstaller`, genera los dos zips en `dist\`. Exit 0.
3. Humo del servidor empaquetado: `sgpanel-server.exe check-config --config <toml de prueba>` → 0; arrancarlo con config de prueba en puerto libre → `curl.exe -sk https://127.0.0.1:<p>/login` 200; cerrarlo.
4. Humo del cliente empaquetado: `sgpanel-client.exe --selftest --host 127.0.0.1 --port <p> --fingerprint <huella>` (modo sin GUI que arranca el proxy, hace GET `/login` por él y sale 0/≠0) contra el servidor del punto 3; y con huella falsa → ≠0.
5. `install-windows.ps1` pasa `-NoTask -NoFirewall` contra carpetas de prueba (DayZDir/ProfileDir falsos con `SimpleGroup\groups.json` y un `BEServer_x64.cfg` con `RConPassword x` y `RConPort 2399`), con contraseña por stdin o parámetro de prueba `-PasswordFromStdin` (solo para tests), y el `panel.toml` resultante valida con `check-config` y contiene `port = 2399` en `[rcon]`.

Fuera de alcance: firma de código, instalador MSI, auto-actualización, HTTPS hacia el navegador local.
