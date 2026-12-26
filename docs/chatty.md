# Chatty: chat y presencia de Twitch en el central

Chatty captura el **chat** y la **lista de cuentas con el chat conectado** de los
canales de Twitch que se le indiquen, la guarda 30 días en la base del central y
la cruza con los jugadores de los servidores para avisar de un posible *stream
sniping*. También da a NexoBot seis herramientas de solo lectura para consultar
y cruzar esos datos.

Antes de activarlo:

- **No es «quién ve el directo».** Lo máximo que da Twitch es la lista de
  cuentas **logueadas con el chat conectado**. Quien mira sin iniciar sesión, con
  el chat cerrado o con otra cuenta no aparece. Por eso la interfaz, la API y
  NexoBot dicen siempre «presentes en el chat (aprox.)» y devuelven
  `approximate: true`.
- **Una coincidencia de nick es un indicio, no una prueba.** La incidencia es de
  severidad `warning` y no ejecuta nada: la revisa un administrador. Solo se abre
  si el jugador sospechoso está conectado en el **mismo servidor** que el
  streamer; por eso el canal necesita el «Steam64 del streamer» y que el
  streamer esté jugando. Sin él, o con el streamer desconectado, no hay aviso.
- **Términos de Twitch.** Conservar los registros del chat y cruzar identidades
  encaja en la cláusula del Developer Agreement sobre no recopilar información
  de usuarios de Twitch. Antes de activarlo en producción, lee el texto vigente
  (legal.twitch.com) y decide con tu abogado. La mitigación que trae el panel es
  operativa: solo canales de streamers que lo piden, retención de 30 días, nada
  público, permisos propios y auditoría de las descargas.

## 1. Client ID de Twitch

Chatty trae un **Client ID por defecto** de la app pública del proyecto: para
pulsar **Conectar cuenta de Twitch** no hace falta registrar ninguna app ni
configurar variables de entorno.

Solo si quieres usar **tu propia** app pública de Twitch (por ejemplo para
separar cuotas o porque gestionas tu propia aplicación):

1. Entra en <https://dev.twitch.tv/console/apps> con tu cuenta y crea una
   aplicación. Tipo: **pública** (cliente público, **sin** client secret).
2. Nombre y categoría libres; como *Redirect URL* vale cualquiera, por ejemplo
   `http://localhost:3000`, aunque Chatty no use redirecciones (usa el
   **Device Code Grant Flow**). Hay guías que indican que el registro la exige
   igualmente; no se ha comprobado con una app real.
3. Copia el **Client ID** (el Client Secret no hace falta y no se usa) y ponlo en
   la variable de entorno `SGPANEL_TWITCH_CLIENT_ID` (o en la que nombre
   `[central.chatty] client_id_env`). Si esa variable tiene valor, manda ella;
   si no, se usa el Client ID por defecto del proyecto.
4. Los permisos (scopes) que pide Chatty son fijos:
   `moderator:read:chatters user:read:moderated_channels chat:read`.

Si la variable y el Client ID por defecto están vacíos, las cuentas están
desactivadas (`capabilities.accounts = false`) y Chatty funciona en **IRC
anónimo**; la interfaz dice qué variable falta, nunca su valor.

## 2. Clave de cifrado y variables de entorno

Los tokens de las cuentas se guardan cifrados con **Fernet**. No hace falta
configurar ninguna clave:

- Al arrancar con Chatty activado y un Client ID disponible, si la variable
  `SGPANEL_CHATTY_KEY` (o la que nombre `[central.chatty] key_env`) está vacía,
  Chatty genera `chatty.key` en la carpeta de datos del central, junto a
  `panel.db` (por ejemplo `data/chatty.key`), y deja un aviso en el log. En
  Linux se crea con permisos `0600`; en Windows hereda los permisos de la
  carpeta de datos. Nunca pisa un `chatty.key` existente, aunque dos procesos
  arranquen a la vez.
- Si `chatty.key` ya existe, se lee y se reutiliza: los tokens cifrados con la
  clave anterior siguen funcionando.
- Una variable con valor inválido es un error y **no** se cae al fichero. Un
  `chatty.key` con contenido inválido también es un error y nunca se sobrescribe
  (se perderían los tokens): habrá que restaurar la clave buena de una copia.

**Copia de seguridad:** incluye `chatty.key` en las copias de seguridad del
central, junto a la base de datos. Si se pierde, los tokens guardados dejan de
poder descifrarse, las cuentas pasarán a `invalid` y habrá que volver a
conectarlas.

**Quien puede leer la carpeta de datos puede descifrar los tokens** (tiene la
base y `chatty.key`). Si quieres separar la clave de la base, define
`SGPANEL_CHATTY_KEY` (variable de entorno de la máquina del central, fuera de la
carpeta de datos) con una clave **Fernet** propia; cuando tiene valor, manda
ella y no se usa `chatty.key`. Para generar una:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Guárdala como un secreto más (gestor de secretos, unidad cifrada). La clave y el
Client ID nunca aparecen en logs, excepciones, respuestas HTTP ni auditoría.

Ningún token, refresh token ni `device_code` sale en una respuesta HTTP, en la
auditoría, en los logs ni en una herramienta de NexoBot. En la base van cifrados.

## 3. Activar Chatty y conectar una cuenta

1. Añade a `panel.toml` (ya está comentada en `panel.example.toml`):

   ```toml
   [central.chatty]
   enabled = true
   retention_days = 30
   ```

2. Reinicia el central. Al arrancar deja un aviso en el log recordando revisar el
   Developer Agreement y la retención.
3. En **Cuentas de Twitch** (necesita `chatty.manage`), pulsa **Conectar cuenta
   de Twitch**: aparece un código y un enlace (`https://www.twitch.tv/activate`)
   que se abre en otra pestaña. Introduce el código con la cuenta de Twitch que
   hará de moderadora y acepta. La vista consulta el estado cada pocos segundos;
   al terminar, la cuenta aparece en la lista.
4. Los tokens se validan al arrancar y **cada hora** (requisito de Twitch). El
   refresh token se renueva en cada refresco y se guarda, cifrado, en la misma
   transacción. Si Twitch lo rechaza, la cuenta pasa a `invalid` y sus canales
   vuelven a IRC sin perder datos. Al conectarla otra vez, la lista completa
   llega en el siguiente sondeo.

## 4. Pedir al streamer que haga moderadora a la cuenta

La lista **completa** de logueados en el chat (Get Chatters) solo la puede pedir
el *broadcaster* o un moderador del canal. Para un canal seguido:

1. Añade el canal (**Seguir canal**) y elige la cuenta en el selector. Chatty
   comprueba con Twitch si esa cuenta es el broadcaster o una moderadora.
2. Si no lo es, el alta falla con:
   `La cuenta <cuenta> no es moderadora de <canal>; pide al streamer que la haga
   moderadora o sigue el canal sin cuenta`.
3. Pide al streamer que haga moderadora a esa cuenta en su canal
   (`/mod <cuenta>` en su chat). Vuelve a intentarlo o cámbialo con **Cambiar
   cuenta** en la tarjeta del canal.
4. Cada 30 minutos se vuelve a comprobar: si deja de ser moderadora (o Get
   Chatters responde 403), el canal baja a modo IRC, se registra el evento
   `capture_degraded` con `reason=not_moderator` y la tarjeta lo indica.
5. Un fallo pasajero de Twitch no baja el canal: la lista se vuelve a pedir en
   el siguiente sondeo. Con tres seguidos sin respuesta pasa a modo IRC
   (`reason=helix_error`), se pide cada vez menos (como mínimo, cada 15 minutos)
   y vuelve solo en cuanto Twitch contesta.

## 5. Qué muestra cada modo

| Modo | Cuándo | Qué da | Qué no da |
|---|---|---|---|
| `helix` | hay una cuenta válida que es broadcaster o moderadora | la lista completa de cuentas logueadas con el chat conectado, paginada, con un retraso que Twitch no documenta | anónimos y quien tenga el chat cerrado |
| `irc` | sin cuenta válida para ese canal (sala ≤ 1000) | JOIN/PART en lotes y la lista 353 al entrar | igual que arriba, y con más retraso |
| `chat_only` | sala > 1000 (no llegan JOIN/PART ni 353) | solo quien escribe (y quien sale en un USERNOTICE) | los que solo miran |
| `down` | sin conexión al IRC | nada; se registra `capture_down` | — |

- La tarjeta del canal lleva la insignia del modo, si está en directo
  (sí/no/«?»), espectadores y presentes; la **cobertura** (presentes entre
  espectadores) solo existe en modo `helix`.
- La presencia en `irc` se abre con JOIN o con la lista 353 y se cierra con PART;
  tras una reconexión, las presencias que no se confirman se cierran a los
  10 minutos. En `helix` manda la lista del sondeo: quien falta en **dos**
  sondeos seguidos se da por ido.
- Un mensaje de cualquiera de los dos modos refresca su presencia; en
  `chat_only` la presencia caduca tras 30 minutos sin escribir.

## 6. Retención

- Eventos, presencias y coincidencias: **30 días** (`retention_days`). La purga
  corre una vez al día, por lotes de 10 000 filas, y no bloquea las lecturas.
- Histórico de nicks de los jugadores (`player_name_history`): **365 días** desde
  la última vez que se ve a alguien con ese nombre. Es dato del jugador del propio
  servidor, no de Twitch, y sale en su ficha, en «Nombres». Se llena desde el día
  del despliegue con lo que confirma Steam, lo que aprende CFTools y, también con
  Chatty apagado, lo que trae la foto de DayZ. De DayZ no se puede recuperar lo
  anterior. Los diez últimos cambios de Steam se leen al abrir la ficha y no se
  guardan aquí.
- Dejar de seguir un canal **no borra** sus datos: deja de capturarse y lo que
  había se queda hasta que le toque la retención.
- Las descargas CSV/JSONL se auditan (`chatty_download`) con los filtros y el
  número de filas, **sin el contenido**, y tienen tope (`download_max_rows`).

## 7. Lo que no se ha probado contra Twitch real

- Que la app pública no exija Redirect URL para el device flow.
- Que Get Streams acepte un token de usuario sin scopes (si no, `live` queda en
  `null` y no hay cobertura).
- Que los lurkers logueados salgan en Get Chatters/IRC y las cifras del retraso.
- Los detalles de los tags de USERNOTICE/CLEARCHAT y el límite real de joins.
- El texto vigente del Developer Agreement.
