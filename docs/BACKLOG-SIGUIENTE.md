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
  - `panel.toml`;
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
