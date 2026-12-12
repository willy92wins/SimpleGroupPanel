# Pendiente para la siguiente release (tras 2.0.0-alpha.2)

Lista viva: el dueño va añadiendo puntos. Las decisiones de diseño se cerraron en una ronda de preguntas el
2026-12-11; la planificación va después.

## Descartado

- **Menú de cuenta arriba a la derecha:** el dueño no había visto que ya existía «Mi perfil», con el editor
  de cuentas alternativas (`openAltEditor`, `sgpanel/static/app.js:3118`; API `/api/me/alts`,
  `sgpanel/routes/me.py:182-219`).

## Chat de administración con NexoBot

### Chat

- **Dónde:** solo en el central, un único chat para todos los servidores. En la barra lateral va en
  Administración, debajo de Bans.
- **Acceso:** permiso nuevo `chat.use`, que se da por cuenta en Usuarios. El dueño lo tiene siempre.
- **Formato:** cada mensaje se ve como `Nombre: texto`.
- **Menciones:** al escribir `@` se sugieren los nombres de los participantes, NexoBot incluido.
- **Mensajes:** se guardan siempre en la base de datos del central, con historial que se carga al hacer scroll.
- **Actualización:** sondeo cada 3 segundos, como el resto del panel.
- **Aviso de menciones:**
  - un contador junto a «Chat» en la barra lateral con las menciones sin leer;
  - la mención resaltada dentro del chat;
  - un aviso emergente si se tiene el panel abierto en otra vista.

### NexoBot (IA, en esta release)

- **Modelo:** DeepSeek en el GB10. El central llega a él por Tailscale al proxy `:8001` con Bearer.
  - La URL va en el `panel.toml` del central y el token en una variable de entorno.
  - Nada de IPs, hosts ni tokens en el repo, que es público.
- **Nombre:** NexoBot; se menciona con `@NexoBot`.
- **Cuándo contesta:** solo cuando lo mencionan.
- **Acciones:** ninguna. Solo responde y, como mucho, sugiere una acción para que un admin la haga a mano.
- **Instrucciones:** un fichero de agente editable en el central que le dice que es el agente de Nexo y que
  debe ayudar a los admins. Se afinará después.
- **Qué puede leer:**
  - toda la carpeta del servidor DayZ de cada servidor, en modo de solo lectura;
  - herramientas: listar, buscar y leer ficheros.
- **Cómo lee:** a través del agente de cada servidor, sin carpetas compartidas.
  - El central encola la petición y el agente la hace en su disco y devuelve el resultado por el canal que ya
    existe.
  - Así no hacen falta credenciales nuevas. Además, SYSTEM no puede autenticarse en un share de otra máquina
    si están en un grupo de trabajo.
- **Secretos bloqueados siempre, en el agente:**
  - config de BattlEye (`BEServer_x64*.cfg`);
  - `agent.token`;
  - cualquier `*.toml` (`panel.toml` y sus copias);
  - bases del panel (`panel.db` y similares).
- **Datos de jugadores:** sin censura. IPs, GUIDs y Steam64 se ven tal cual, porque `chat.use` implica
  confianza.

### Para la planificación

- **Límites técnicos de lectura** (no de producto): tamaño máximo por fichero leído, número de resultados de
  una búsqueda y tiempo de espera de una petición al agente.
- **Contexto de NexoBot:** cuántos mensajes del chat le llegan y qué hacer si dos admins lo mencionan a la vez
  (cola).
- **Revisión de seguridad:** las herramientas de lectura en el agente son superficie nueva (rutas fuera de la
  carpeta, enlaces simbólicos y los secretos bloqueados). Llevan revisión de otra familia.
- **Prueba real contra el GB10:** antes de darlo por hecho, comprobando ocupación con `gx10_occupancy.py`.

## Arreglos del panel (despliegue real, 2026-12-12)

### Datos de los servidores

- **Jugadores en línea a 0 con 30-40 conectados.**
  - `RconClient.command` (`sgpanel/rcon.py:253-294`) devuelve `""` sin error si se agota el tiempo, y el
    agente lo publica como «RCon correcto, 0 jugadores».
  - Al trocear BattlEye la respuesta, se pegan los trozos sin quitar su cabecera de 3 bytes (`00`, total,
    índice) y sin ordenarlos.
  - Arreglo:
    - el tiempo agotado es un error;
    - los trozos se reensamblan por índice;
    - el número de conectados sale del latido de StorageLogger (`identities`) cuando RCon no da datos.
- **Posiciones mal en el mapa en mapas que no son Chernarus:** el agente manda `world_size` 15360 por defecto
  porque `install-agent.ps1` no escribe `[map] world_size`. Tamaños: Namalsk 12800 y The Moon 10240.
- **La línea de FPS de la barra lateral desaparece:**
  - solo se mide el servidor seleccionado;
  - la línea se borra si la última lectura tiene más de 30 s;
  - el sondeo va cada 15 s.

  Arreglo: los FPS del último latido de cada servidor en `/api/servers` y refresco más frecuente de la barra.
- **Nombres de Steam como «Sin nombre» o «Cuenta de Steam»:** hay que investigar el refresco de perfiles en el
  central.

### Interfaz

- **Eventos del mapa:** un clic en el jugador abre su ficha y un clic en el evento centra el mapa en su
  posición.
- **«+2 objetos» y textos parecidos:** al pasar el ratón se ve el detalle.
- **Lista de Jugadores:** un clic en el jugador abre su ficha.

### Instaladores

- **`install-windows.ps1`:**
  - `Set-PrivateAcl` aplica herencia `(OI)(CI)` a un fichero, deja `panel.toml` sin ACL y falla
    `check-config`;
  - la comprobación final con `curl.exe` (Schannel) da 43/`000` contra TLS propio aunque el panel responde.
- **`DEPLOY.md` §3:** Caddy para Windows se descarga como `.exe`, no como zip.
- **`New-PanelServiceAccount.ps1`:**
  - la descripción pasa de los 48 caracteres de `New-LocalUser`;
  - con S4U da «Acceso denegado», pero el script dice «Hecho», sale con 0 y ya ha borrado la tarea anterior;
  - no da lectura sobre un `panel.toml` sin herencia.
- **`install-agent.ps1`:**
  - dos agentes en una máquina chocan en carpeta, tarea, puerto e id;
  - la parada del proceso busca por prefijo de ruta;
  - no escribe `[map] world_size`.

## Mod de servidor (StorageLogger): datos de jugadores sin SimpleGroup

Los servidores sin SimpleGroup no tienen Steam64, nombre persistente ni posiciones fiables, porque `players.db`
solo guarda el UID y el ADM solo cubre desde el último reinicio. Propuesta:

1. Ampliar el contrato de StorageLogger (nuevo `schema`) con:
   - la lista de conectados: Steam64, UID, nombre, posición, vivo y hora de conexión;
   - un fichero persistente UID ↔ Steam64 ↔ nombre.
2. Que el agente use esos datos primero, y RCon y el ADM solo como respaldo.
3. Más adelante:
   - eventos en JSONL estructurado;
   - fotos de inventario y la cola de órdenes en el mod de servidor, con el mismo contrato.

   Los grupos se quedan en SimpleGroup.
4. Escritura atómica (el latido de hoy no lo es) y tamaño acotado.
