# Prueba de despliegue real de la V3

Qué cubre: lo que los tests no pueden probar (cuerpo de la PR #4, «Not verified»). La instalación en sí está en
`deploy/DEPLOY.md`; este guion dice en qué orden hacerla, qué comprobar en cada paso y qué devolver.

Duración estimada: 1-2 horas la primera vez. Se puede parar en cualquier paso y volver atrás (§9 de `DEPLOY.md`).

## Antes de empezar: decisiones y material

| Qué | Por qué |
|---|---|
| **Máquina**: el servidor Windows del DayZ, con el panel V2 instalado | La alerta y la ficha leen el ADM y el RCon de ese servidor. |
| **Dominio** DuckDNS y su token | `public_url` y el certificado de Let's Encrypt dependen de él. |
| **Puertos 80 y 443** abiertos hacia el servidor (firewall de Windows, router, proveedor) | Let's Encrypt valida por el 80; el panel se sirve por el 443. |
| **Salida HTTPS** del servidor a `steamcommunity.com` | Sin ella el login con Steam falla siempre. |
| `SGPanel-Server-<versión>.zip` de la rama `feat/v3-panel` | Trae `sgpanel-server.exe` y la carpeta `v3-deploy\` (Caddyfile, DEPLOY.md, cuenta de servicio, `panel.example.toml`). |
| Una **segunda cuenta de Steam** (de un amigo o tuya) | Para comprobar que una cuenta sin permisos solo ve su ficha. |
| Un equipo **fuera** de la red del servidor con Python 3 | Para `deploy/check_deploy.py` (Willy sirve si el servidor está en otra red). |

El ejecutable ya pasó en local una prueba de humo en modo Steam tras proxy (15/15): login, redirección a Steam con el
dominio público, 401 sin sesión, 413, retorno falsificado 403, enlace de emergencia de un solo uso, interfaz V3.

## Pasos

### 1. Copia de seguridad (obligatoria)
`DEPLOY.md` §8 con el panel V2 parado. Guarda también `panel.toml`. Anota cuántas entradas tiene la auditoría y la
bandeja de incidencias en la V2 (pantalla de Auditoría e Incidencias): sirven para el paso 9.

### 2. Dominio y puertos
`DEPLOY.md` §1 y §2. Hecho cuando `Resolve-DnsName <dominio>` da la IP pública del servidor.

### 3. Caddy
`DEPLOY.md` §3 con `v3-deploy\Caddyfile` (cambia el dominio). Caddy ≥ 2.8. Hecho cuando
`caddy validate --config C:\Caddy\Caddyfile` sale sin error.

### 4. Panel en modo Steam
`DEPLOY.md` §4-§6: `panel.toml` con `mode = "steam"`, tu Steam64 en `owner_steam64`, `tls = "proxy"`,
`bind = "127.0.0.1"`, `public_url = "https://<dominio>"`, y la cuenta de servicio. Antes de arrancar:
`sgpanel-server.exe check-config --config C:\SGPanel\panel.toml` sale 0.

### 5. Comprobación desde fuera
Desde el equipo de fuera:

```powershell
python deploy\check_deploy.py https://<dominio>
```

Esperado: todas en OK. Comprueba DNS, certificado de confianza, HSTS, que no se publica la cabecera `Server`,
HTTP→HTTPS, que el 8443 NO llega desde fuera, la redirección a Steam con `return_to` y `realm` del dominio, 401 sin
sesión, 404 al POST de contraseña, 403 a un retorno falsificado, 413 a un cuerpo grande, y un enlace de emergencia
inventado rechazado.

### 6. Login real con Steam (lo que más importa)
1. Abre `https://<dominio>` → «Entrar con Steam» → inicia sesión en Steam → vuelves al panel como **dueño**.
   - Si vuelves a una página de «No se pudo completar el acceso», mira en el servidor la auditoría o el log: el
     motivo `ns` significaría que Steam no manda el namespace de OpenID 2.0 (avísame; es un cambio de una línea).
2. En Auditoría: tu `login` con **tu IP real** (no 127.0.0.1) y el `login_failed` que provocó el paso 5 con tu IP,
   no `198.51.100.77`.
3. Con la segunda cuenta, en otro navegador o en privado: entra; solo ve «Mi personaje», «Mis sesiones» y «Salir».
4. Como dueño, en Accesos: dale la plantilla «Moderador» a la segunda cuenta. Ella recarga y ve las pestañas nuevas.
   Quítale un permiso: desaparece al siguiente refresco.
5. Mis sesiones: «Salir» en la segunda cuenta → la sesión aparece cerrada con motivo «salió».

### 7. Ficha y alerta con el DayZ real
1. Con la segunda cuenta entra al juego y sal. Su ficha («Mi personaje») muestra la última desconexión con su
   marcador, el equipo (foto guardada) y el grupo. Sin `map.view`, la ficha ajena no muestra posición.
2. Como dueño, con el panel abierto, **entra al juego**. Tras unos 60 s aparece en Incidencias «Conectado al panel y
   jugando» (crítica). Sal del juego o cierra la sesión del panel: se cierra sola.

### 8. Acceso de emergencia y log de errores de Caddy
1. `emergency_link = true`, reinicia la tarea, `sgpanel-server.exe emergency-link --config ...` → abre el enlace:
   entras como dueño sin Steam. Ábrelo otra vez: rechazado.
2. Con la tarea del panel **parada** (Caddy sigue), abre `https://<dominio>/auth/emergency?t=prueba-502`: Caddy da
   502. En `C:\Caddy\logs\error.log` y en el log de acceso **no** debe aparecer `prueba-502`.
3. Vuelve a `emergency_link = false` y reinicia: la sesión de emergencia de 1. queda cerrada (Mis sesiones / Sesiones:
   motivo «revocada»).

### 9. Datos de la V2 tras la migración
Auditoría e Incidencias conservan las entradas anotadas en el paso 1 (pueden faltar las de más de `retention_days`).
Inventario: una foto anterior sigue visible; una orden de inventario nueva se aplica y deja foto.

### 10. Volver atrás (solo si algo falla)
`DEPLOY.md` §9, con la copia del paso 1.

## Qué devolverme

- La salida completa de `check_deploy.py` (paso 5).
- Una línea por paso 6-9: OK o qué pasó, con captura si algo no cuadra.
- Si el login falla: la línea `login_failed` de la auditoría (motivo) y la hora.
- `Select-String prueba-502 C:\Caddy\logs\*.log` (paso 8.2): debe no devolver nada.

Con eso cierro el residuo de la PR #4 o abro el arreglo que toque.
