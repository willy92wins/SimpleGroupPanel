# Contratos de la interfaz

Lo que tiene que hacer el panel (`sgpanel/static/`), visto desde un navegador. Cada parte tiene su prueba en esta carpeta, y cada punto (R1, G3, P12…) da
nombre a la parte de la prueba que lo comprueba. Donde se da un `id` o un atributo, es obligatorio: la prueba lo busca. El aspecto es libre. Todo va en modo
central (hay servidores: `/api/servers/{id}/…`). Un cambio de interfaz que cambie un punto a propósito lo cambia aquí y en su prueba, en la misma PR.

Las medidas de «hoy» y «antes» son de cuando se escribió cada parte, en diciembre de 2026: dicen de dónde se partía.

Reglas comunes:
- Las horas van en la hora local del navegador dentro de `<time datetime title>`, con la hora UTC en el `title` (`localTime()`).
- Todo texto que venga del servidor o de un jugador se escapa. Los nombres los eligen los jugadores: pueden traer `<img onerror>`.
- Todo se maneja también con teclado, el foco se ve y vuelve a donde estaba al cerrar algo.
- Nada nuevo se pide si la cuenta no tiene el permiso.
- **Suelo de navegador: Safari 16.4** (iPhone con iOS 16). Nada de `light-dark()`, `URLSearchParams.size`, `AbortSignal.any` sin alternativa ni
  `text-decoration` con varios valores. La puerta se pasa dos veces, una imitando a ese Safari.

## 1. Refresco (`refresco.cjs`)

Hoy un cambio tarda en verse hasta 15 s más de lo necesario, y una petición que se queda colgada deja el panel sin refrescar hasta recargar.

- **R1. Una petición colgada no para el panel.** Si `/api/me`, `/api/servers`, `/state` o `/map` no contestan nunca, a los 45 s como mucho el panel ha vuelto a
  pedir lo mismo y enseña lo nuevo. Las órdenes (`POST`, `PUT`, `DELETE`) no se cortan: pueden tardar.
- **R2. Escondida no pide, y al volver refresca.** Con la pestaña del navegador escondida no sale ni una petición, en ninguna sección; la primera carga sí se hace. Cuando vuelve a
  verse (`visibilitychange`) pide en menos de 1 s `/state`, los servidores, el chat y las menciones, y `/map` si el mapa está abierto. Si lo que vuelve es la red (`online`), `/state` y
  `/map`. La línea de FPS solo enseña los dos últimos minutos: al volver empieza de nuevo. Siguen con la pestaña escondida solo las esperas que ha empezado alguien: la foto de un
  inventario, dos minutos como mucho, y la autorización de Twitch (T3).
- **R3. Sigue a la foto.** El panel ya pide `/api/servers` cada 5 s. Cuando ahí cambia `last_snapshot_at` del servidor elegido, pide `/state` en menos de 1 s, y `/map` si el
  mapa está abierto. Si no cambia, sigue el ritmo de siempre (cada 15 s): sin fotos nuevas no hay peticiones de más. Nunca hay dos `/state` a la vez.
- **R4. Un fallo suelto no vacía la pantalla.** Si falla un `/state` (red, tiempo o 5xx), la lista de jugadores sigue ahí y `#state-error` avisa de que los datos no se han
  podido actualizar y de cuánto hace de los que se ven. Lo mismo con un `/map`: los marcadores siguen y `#map-status` avisa. Si pasan más de 60 s sin una respuesta
  buena, se vacía como hoy («No se pudo cargar el directorio.»). Con 401, 403 o 404, o al cambiar de servidor, también como hoy y al momento.
- **R5. Posición en vivo.** `/state` trae `live_position: [x, z, altura] | null` en cada jugador. En Jugadores, la columna «Posición» usa esa, y si es `null`, la del último evento. En la
  ficha, el apartado de la posición dice «En vivo» cuando lo es y, si no, que es la del último evento.
- **R6. Mapa.** `/map` trae `live: true|false` en cada jugador. En vivo: la etiqueta del marcador y la lista lateral dicen «En vivo», sin «Último registro hace…». Si no: «hace X»
  con `age_seconds`. La nota de las capas ya no puede decir que todos van con la última posición ADM.
- **R7. Ligero.** Un refresco no repinta lo que no está a la vista: con otra sección abierta, las tablas de Jugadores y de Grupos no se tocan, y al abrirlas salen ya con lo último. Si lo que llega es igual
  que lo que hay, no se repinta nada. La lista de Jugadores sale por tandas (parte 21, R2), y un refresco o una tecla del buscador solo hacen las filas que se ven. En el mapa y en su lista lateral
  solo se tocan los jugadores que han cambiado. Un texto que cambia (la hora, la antigüedad de la foto, dónde está alguien) cambia de letras, pero no de nodo: quitarlo y poner otro obliga a repasar los
  estilos de toda la página. Por lo mismo, el tema va en `data-theme` de `<html>` y no en una regla que mire dentro de la página. Con el chat abierto, lo que hay sin leer en el otro
  canal se pide como mucho cada diez segundos, y no con cada petición de mensajes.

## 2. Grupos (`grupos.cjs`)

Datos: `/state` trae `groups[]` (`id, name, leader_uid, leader_name, members[{steam64, name, online}], member_count, members_online, tier, flag_expires_at, …`) y cada jugador
`group_id` y `group_name`. `GET /api/servers/{id}/group-history?group_id=&steam64=&before=&limit=` contesta `{server_id, started_at, items, next_before}`, del más nuevo al más
viejo; cada elemento: `id, at (ISO), not_before (ISO o null), kind, group_id, group_name, steam64, name, data`.

| `kind` | `data` | qué cuenta |
|---|---|---|
| `first_seen` | `tier, leader: {steam64, name}, members: [{steam64, name}], flag_expires_at` (ISO o null) | el grupo ya existía cuando el panel empezó a mirar |
| `created` | igual | alguien (`name`) puso la bandera y creó el grupo |
| `dissolved` | `tier, leader, members` (con la misma forma) | el grupo ha desaparecido |
| `joined`, `left` | `{}` | `name` entró o salió |
| `leader` | `from: {steam64, name}` | `name` es el líder nuevo |
| `renamed` | `from, to` | cambio de nombre |
| `tier` | `from, to` | la bandera sube o baja de nivel |
| `flag_raised`, `flag_lowered` | `from, to` (ISO) | subieron o bajaron la bandera; `to` es cuándo caduca ahora |

- **G1. Del jugador a su grupo.** En Jugadores y en la ficha de un jugador, el nombre del grupo es un botón `[data-group-card="<id>"]` que abre la ficha del grupo (`#detail` con «Ficha de
  grupo»). Si ese grupo no está en `groups[]`, es texto normal.
- **G2. Buscar.** `#group-query` (`type=search`, con etiqueta «Buscar grupo o jugador») filtra `#groups-body` mientras se escribe, sin distinguir mayúsculas ni acentos, por nombre o id del grupo y por
  nombre o Steam64 de cualquier miembro. Si el grupo sale por un miembro y no por su nombre, la fila dice qué miembro coincide. `#groups-count` dice cuántos se ven de
  cuántos hay. Escape vacía la búsqueda. Sin resultados: «Ningún grupo coincide con la búsqueda.». El filtro sigue puesto cuando llegan datos nuevos.
- **G3. Historial en la ficha del grupo.** `#group-history` con sus cambios (`group_id`), cada uno con su hora, un texto claro en español y los jugadores como enlaces a su ficha. `#group-history-more` pide
  la página siguiente con `before=<next_before>` y añade sin repetir; sin más páginas, no está. Un refresco del panel no lo vacía ni cierra lo ya cargado.
- **G4. Historial del servidor.** En la vista Grupos, tarjeta `#groups-history` con los cambios de todos los grupos y `#groups-history-more`. El nombre del grupo abre su ficha también si ya no existe: entonces la
  ficha enseña su nombre, «Grupo disuelto» y su historial. La búsqueda de G2 también filtra esta lista entre lo cargado. Los `first_seen` del mismo
  momento van juntos en una sola entrada que dice cuántos grupos había y los enseña al desplegarla (`<details>`). Cada cambio, aquí y en la ficha,
  es un elemento con `data-event-id` y `data-kind`.
- **G5. Hora aproximada.** Con `not_before`, el cambio pudo ser en cualquier momento entre las dos horas: se enseñan las dos («entre … y …»).
- **G6. Vacío y error.** Sin elementos: que no hay cambios y desde cuándo se miran (`started_at`, si lo hay). Si falla: aviso y un botón para reintentar.
- **G7. Alerta nueva.** La regla `group_online_limit` se llama «Máximo de jugadores por grupo» en la bandeja y en el detalle. Su `evidence` trae `group_id, group_name, limit, minutes, online, peak, since (epoch),
  checked_at, members[{steam64, name}]`: el detalle enseña conectados y máximo permitido, desde cuándo, el pico y los miembros con enlace a su ficha. El grupo de la
  incidencia abre su ficha.
- **G8. Filtrar por nivel.** `#groups-tier` ofrece los niveles que hay, en orden, y se suma a la búsqueda. Sin resultados: «Ningún grupo coincide con los filtros.». El nivel elegido aguanta aunque la siguiente
  foto no traiga ningún grupo con él. `#groups-clear` «Limpiar filtros» los quita, junto con el tipo de cambio (G10), deja el foco en el buscador y está apagado cuando no hay nada que limpiar. La búsqueda encuentra también al líder que no figura entre los
  miembros. En la tableta, los tres controles miden 44 px de alto.

### Quién hizo cada cambio (A1 a A7, `autor.cjs`)

Con los eventos encendidos en el mod, el central completa las filas del historial con quién hizo cada cambio y por qué. Sin ellos, las filas son las que el panel deduce comparando fotos de los grupos.
Todo lo de G1 a G8 sigue valiendo. Lo que se añade a los datos:

- `data.by`: quién lo hizo. Es `{steam64, name}` (el nombre puede ser `""`), `"admin"` (una orden del panel), `"system"` (el propio mod) o no está (no se sabe).
- `data.reason` y `data.how`: el motivo. Pueden no estar.
- `flag_raised` y `flag_lowered`: `data.percent_from` y `data.percent_to` (de 0 a 100; pueden no estar). `data.from` y `data.to` pueden ser `null`.
- `renamed`: `data.from` puede ser `""`, el primer nombre del grupo. Un grupo que aún no tiene nombre trae uno provisional que empieza por `#TEMP#`.
- `/state` trae `group_history_rev` (número), que cambia cuando el mod completa o añade algo en el historial, aunque la foto de los grupos sea igual. Un central anterior no lo trae.
- Las filas vienen de la más nueva a la más vieja por `at`, que puede llevar milésimas, y a igual hora por `id`. Los `id` no van en el orden de las fechas: un evento que llega tarde trae un `id` alto y una hora
  anterior. `next_before` es una marca opaca (un texto) que se devuelve tal cual en `before`.

**A1. Frases.** Ana y Berto son enlaces a su ficha.

| `kind` | datos | frase |
|---|---|---|
| `created` | `how: "claimed"` | Ana reclamó una bandera abandonada y creó el grupo. |
| `created` | lo demás | Ana puso la bandera y creó el grupo. |
| `renamed` | `by` una persona, `from` vacío o provisional | Ana le puso nombre al grupo: «Los Lobos». |
| `renamed` | sin `by`, `from` vacío o provisional | El grupo ya tiene nombre: «Los Lobos». |
| `renamed` | lo demás | El nombre cambió de «Lobos» a «Los Lobos». |
| `joined` | — | Berto entró en el grupo. |
| `left` | `reason: "kicked"`, `by` una persona | Ana expulsó a Berto del grupo. |
| `left` | `reason: "kicked"`, sin `by` | Expulsaron a Berto del grupo. |
| `left` | `by: "admin"` | Un administrador sacó a Berto del grupo. |
| `left` | lo demás | Berto salió del grupo. |
| `leader` | `reason: "transferred"` | Ana cedió el liderazgo a Berto. (Ana es `from`.) |
| `leader` | lo demás | Berto es ahora líder del grupo en lugar de Ana. |
| `tier` | `by` una persona | Ana mejoró la bandera del nivel 1 al 2. |
| `tier` | lo demás | La bandera subió del nivel 1 al 2. |
| `flag_raised`, `flag_lowered` | `by` una persona | Ana subió la bandera del 40 % al 100 %. Caduca el … · Ana bajó la bandera del 100 % al 60 %. Caduca el … |
| `flag_raised`, `flag_lowered` | `by: "system"` | La bandera subió del 0 % al 100 %. Caduca el … · La bandera bajó del 100 % al 5 %. Caduca el … |
| `flag_raised`, `flag_lowered` | lo demás | Subieron la bandera. Caduca el … · Bajaron la bandera. Caduca el … |
| `dissolved` | `reason: "leader_destroy"` o `"flag_deleted"`, `by` una persona | Ana destruyó la bandera y disolvió el grupo. |
| `dissolved` | `reason: "admin"` | Un administrador disolvió el grupo. |
| `dissolved` | `reason: "flag_deleted"`, `by` no es una persona | Se disolvió el grupo: su bandera caducó o la destruyeron. |
| `dissolved` | `reason: "orphan"` o `"stale"` | Se disolvió el grupo: ya no tenía bandera. |
| `dissolved` | `reason: "last_member"` | Se disolvió el grupo al quedarse sin miembros. |
| `dissolved` | lo demás | Se disolvió el grupo. |

«Un administrador» va en `<strong>`: es quien lo hizo y pesa lo mismo que el nombre de un jugador, pero no es un enlace. Sin porcentajes, la frase de la bandera va sin ellos («Ana subió la bandera. Caduca el …»); sin `to`,
no dice cuándo caduca. Una persona sin nombre sale con su Steam64.

- **A2. Sin datos del mod.** Una fila sin `by`, sin `reason` y sin `how` se lee con la frase de «lo demás». Un `by`, `reason` o `how` que no esté en la tabla no se enseña ni rompe nada.
- **A3. Nombre provisional.** En el historial, un grupo que empieza por `#TEMP#` se llama «Grupo sin nombre». El texto `#TEMP#` no se ve nunca.
- **A4. Se completa solo.** Si cambia `group_history_rev`, los historiales a la vista vuelven a pedir su primera página, aunque la foto sea igual, y enseñan la fila completa. Si no cambia nada, no se pide nada.
- **A5. Por fecha y sin huecos.** El orden es siempre el del servidor. Un evento que llega tarde se coloca en su sitio, no arriba. «Ver más cambios» añade sin repetir y deja el foco en la primera fila añadida.
  Cuando la lista se pone al día, la primera página nueva manda en su tramo: lo cargado que caía ahí y ya no viene (el mod le puso su hora buena, de antes) se quita, y sale con su página. Lo que hay detrás se conserva solo si
  la página nueva enlaza con ello. Si han llegado tantos cambios que no enlaza, se quita también y «Ver más cambios» sigue desde la página nueva: ni huecos en medio de la lista ni clics que no traen nada. Un clic en «Ver más
  cambios» mientras la lista se pone al día no se pierde: la página siguiente llega en cuanto acaba.
- **A6. Buscar.** La búsqueda de Grupos (G2) encuentra también por quien lo hizo, por nombre o por Steam64. No encuentra filas por un texto que no enseñan: «sin nombre» no saca un grupo que ya lo tiene.
- **A7. Seguro y a mano.** Los nombres se escapan. Quien lo hizo se abre con ratón, con el dedo y con teclado. A 360 px no se sale nada.

## 3. Historia de un jugador en el mapa (`historia.cjs`)

Datos: `GET /api/servers/{id}/players/{steam64}/history?last=&since=&until=&tz=&fresh=` (permiso `map.view`; horas en epoch, segundos):

```
{"server_id", "steam64", "name", "retention_days", "since", "until", "track_since", "truncated", "tz", "stop_seconds",
 "sessions": [{"start", "end" (null = sigue dentro), "start_known", "end_known", "kills", "deaths"}],   la más nueva primero, siempre todas
 "track": [[t, x, z]],                                                                            en orden de tiempo, solo la ventana pedida
 "cuts": [i], "guesses": [i],                 índices de track: hasta ese punto no anduvo (empieza otro tramo), o no hay datos de cómo llegó (se supone)
 "days": [{"day", "since", "until", "open", "start", "end", "played", "meters", "kills", "deaths", "events"}],                el más nuevo primero, siempre todos
 "runs": [{"since", "until", "open", "born", "start", "end", "played", "meters", "kills", "deaths", "sessions", "events", "death": {"t", "text", "other"?}|null}],
 "steps": [sitio | camino | fuera],                                                              en orden y sin huecos: la ventana pedida, contada
 "events": [{"t", "kind", "category", "role": "self"|"killer", "important", "text", "pos": [x, z]|null, "other"?: {"steam64", "name"}, "group"?: {"id", "name"}, "incident_id"?}]}
```

```
sitio   {"kind": "place", "n", "since", "until", "tags", "pos": [x, z]|null, "place", "base": {"id", "name", "own"}|null, "kills", "events", "counts": {categoría: cuántos}}
camino  {"kind": "move", "since", "until", "meters", "guessed", "jumps", "events", "counts"}
fuera   {"kind": "away", "since", "until", "why": "offline"|"dead", "events", "counts"}
```

Sin `since` ni `until` devuelve la última sesión; con `last=day` o `last=run`, el último día o la última run. Un evento es del último paso que empieza antes o a la vez que él. `events` y `counts` de un
paso los cuentan todos, aunque no quepan en la respuesta. `tags` dice cómo empieza y cómo acaba la estancia: las de entrada van en el primer sitio de cada rato que
jugó (`connected` y `spawn` pueden ir juntas) y las de salida, en el último. Una muerte es siempre un sitio aparte, aunque muera donde estaba parado. Lo que significa cada campo lo fija `tests/test_player_route.py`.

Contar los 30 días de quien juega mucho son segundos de CPU. El central los cuenta de uno en uno y los guarda un rato (20 s lo que aún está pasando y 10 min un tramo ya acabado), para que cambiar de día, o las dos lecturas de una comparación,
no los cuenten otra vez. `fresh=1` los cuenta de nuevo: lo manda «Actualizar» (`#refresh`), y solo en su primera petición. Un central anterior no hace caso de `fresh`.

Con un solo jugador manda la parte 11. H3, H4, H6 y H7 describen la lista de sesiones, la de eventos y la barra tal como siguen al comparar (parte 8).

- **H1. Al pulsar un jugador en el mapa** sale `#player-menu` junto a él, con su nombre y dos botones: `[data-player-action="card"]` «Ver ficha» y `[data-player-action="history"]` «Ver historia». Se cierra con
  Escape (el foco vuelve al marcador), al pulsar fuera y al elegir. Sin Steam64 no hay menú: sale la etiqueta, como hoy. Si la cuenta no puede abrir fichas, solo «Ver
  historia». Las banderas siguen abriendo su grupo directamente.
- **H2. También desde la ficha** del jugador, con un botón `[data-player-action="history"]` que lleva al mapa, solo con `map.view`.
- **H3. Modo historia.** `#map-history` sustituye al lateral de eventos y jugadores. Lleva el nombre del jugador, `#history-exit` para salir (también con Escape) y la lista `#history-sessions`: un botón por
  sesión con su fecha, horas, duración, bajas y muertes, y «En curso» si `end` es `null`. Con `start_known` o `end_known` en `false`, la hora va marcada como aproximada. La primera sale
  elegida (`aria-current="true"`). Arriba, `[data-session="all"]` «Todas» enseña los días guardados de golpe.
- **H4. Elegir una sesión** pide su ventana (`since=start&until=end`, sin `until` si sigue abierta) y enseña su recorrido y sus eventos. «Todas» pide desde el principio de la sesión más vieja. Si se eligen
  dos seguidas, manda la última, conteste cuando conteste.
- **H5. Recorrido.** Se dibuja en `<canvas id="history-route">`, encima del terreno y debajo de los marcadores, y sigue al mapa al mover y acercar. Se distinguen el principio y el final. Al comparar,
  entre dos puntos con más de 10 minutos de hueco no hay línea; con un solo jugador, los cortes son los de V7.
- **H6. Eventos marcados.** Los importantes con posición son botones `.history-mark` sobre el mapa, con su texto como etiqueta. `#history-events` los lista con hora, texto e icono; al pulsar uno, el mapa va a su
  posición y el cursor de tiempo a su hora. `#history-important` (casilla, puesta de entrada) deja solo los importantes en la lista. Con «Todas» y muchos eventos la lista no
  puede bloquear la página.
- **H7. Cursor de tiempo.** `#history-time` (`type=range`) recorre la ventana. Al moverlo, `#history-cursor` marca en el mapa dónde estaba, y `#history-moment` dice la hora local. Entre dos puntos seguidos la
  posición es la intermedia; en un hueco, la última conocida.
- **H8. Lo demás no estorba.** En modo historia no se ven los demás jugadores ni las banderas, y el refresco del panel no cambia ni la cámara ni lo elegido. Al salir vuelve todo: capas, cámara y lateral.
- **H9. Sin datos.** Sin sesiones: que no hay actividad en los últimos `retention_days` días. Con sesión pero sin recorrido: que el recorrido se guarda desde `track_since` o desde la actualización del
  panel. Con `truncated`: que faltan eventos y cuáles se ven. Si falla: aviso y reintentar.

## 4. Móvil (`movil.cjs`; M5 y M6, en `mapa.cjs`; M8, en `mapa_peso.cjs`), a 360, 390 y 430 px de ancho y pantalla táctil

Hoy la cabecera ocupa 228 px de 844, y las 15 secciones van en una tira que hay que arrastrar.

- **M1. Cabecera corta.** Lo fijo de arriba mide como mucho 64 px, y el título de la sección empieza antes de los 90. A la vista: servidor elegido con su estado, buscar e incidencias abiertas (con su número).
- **M2. Secciones a mano.** Barra fija abajo `#mobile-nav` con las cuatro más usadas que la cuenta puede ver (Jugadores, Mapa, Incidencias y Chat; si falta alguna, la siguiente) y `#mobile-more` «Más», que abre
  `#mobile-sections` con **todas** las secciones permitidas y, aparte, cuenta, tema, salud del servidor, actualizar y salir. Cada botón de sección, en los dos sitios, lleva
  `data-view="<nombre>"` (el del `id` de su pestaña: `nav-players` → `players`). Cualquier sección a dos toques, sin arrastrar. Al elegir una, la hoja se cierra; también con Escape (el foco vuelve a «Más») y al tocar fuera. La
  actual va marcada (`aria-current="page"`) en la barra, o en «Más» si no está en ella. Los avisos y contadores de cada sección se ven también ahí. Nada queda tapado por la barra: el final de cada vista se puede leer.
- **M3. Dedos.** Todo lo que se pulsa mide al menos 40 × 40 px, o 24 × 24 si es un enlace dentro de un texto o una celda. Ningún texto por debajo de 12 px. Los campos de texto, a 16 px (si no, el iPhone hace zoom).
- **M4. Sin desbordar.** Ninguna sección se sale a lo ancho, ni con nombres largos.
- **M5. Mapa con el dedo.** Arrastrar mueve el mapa también si el dedo empieza encima de un marcador; un toque corto sobre él lo abre. Dos dedos acercan y alejan alrededor del punto medio, y si se levanta uno se sigue
  moviendo sin saltos. Tras un gesto interrumpido (`pointercancel`), el siguiente funciona. Botones de acercar y alejar de 44 px.
- **M6. Mapa grande.** Ocupa al menos el 60 % del alto de la pantalla y deja un margen por el que se puede desplazar la página.
- **M8. El mapa va suave.** Hoy, con un procesador cinco veces más lento (un móvil corriente), cada imagen al arrastrar tarda 67 ms con 145 marcadores y 201 ms con 680, porque en cada una se recolocan todos los
  marcadores uno a uno. Con 300 marcadores y esa lentitud, la mediana tiene que bajar de 35 ms. Un refresco de datos con el mapa abierto no puede bloquear la página más de 100 ms seguidos (hoy, hasta 341 ms), y no
  repinta lo que no está a la vista.
- **M7. En escritorio nada se mueve sin querer:** a 1440 px ni la barra de abajo ni la hoja existen a la vista, y cada pieza está y mide lo que dice
  `escritorio.json`. Si el cambio es a propósito, se vuelve a grabar: `node tests/navegador/movil.cjs M7 --actualiza`.

## 5. Ronda de mejoras (P1 a P18, `ronda.cjs`)

Lo de las partes 1 a 4 sigue valiendo.

- **P1. Un servidor colgado no frena a otro.** Si una lectura no contesta y se cambia de servidor o se pulsa «Actualizar», se cancela y la nueva sale al momento (menos de 2 s; hoy, hasta 20). Lo que llegue tarde de la anterior no pisa nada.
- **P2. El mapa colgado no frena el resto.** Con `/map` sin contestar, `/state` se sigue pidiendo en cada ciclo, con el mapa abierto o en otra sección, y «Actualizar» no se queda ocupado. Nunca dos `/map` a la vez: pasados 10 s sin contestar, el nuevo cancela al anterior (antes se le deja acabar: con mala cobertura tarda más que la foto siguiente), y salir del mapa también lo cancela. Si lleva más de 20 s sin contestar, el mapa avisa de que las posiciones no se actualizan, aunque se siga pidiendo. Todo esto, también en navegadores sin `AbortSignal.any` (`viejos.cjs`).
- **P3. Sin etiquetas pegadas.** Al cerrar con el dedo una ficha abierta desde el mapa, `#map-tip` no se ve. Con el teclado sobre un marcador, sí.
- **P4. Un solo número de conectados.** La ficha del grupo usa el mismo criterio que la tabla y que las insignias de sus miembros (`onlineListKnown()`), también con la fuente `slplayers` y RCon caído.
- **P5. Grupos que dejan de existir para el servidor.** Con `health.groups.status` en `absent`, la ficha de grupo abierta se cierra. Nunca dice «Grupo disuelto» por eso.
- **P6. Del grupo al mapa.** Con `map.view`, la ficha del grupo y la alerta `group_online_limit` tienen un botón «Ver en el mapa» con `data-map-group="<id>"`. Cierra los diálogos y abre Mapa con el lateral en Jugadores, `#map-player-query` con el nombre del
  grupo y el mapa encuadrado en sus miembros (si ninguno tiene posición, en la bandera). Ese buscador encuentra también por nombre de grupo y lo dice en su texto de ayuda. Sin `map.view` no hay botón.
- **P7. Ficha del grupo al grano.** Los miembros conectados van primero y el líder encabeza su bloque. No salen datos vacíos («—») ni «Alta: 0 s desde el arranque»; el identificador interno, al final. Si una ficha se abre desde otra, `#detail-back` dice «Volver a <nombre>»
  y vuelve a la anterior, sin salir del diálogo ni perder el foco; en la primera no se ve.
- **P8. Mapa y pulgar.** Un toque abre el marcador cuyo centro esté más cerca del dedo, hasta 22 px, y no el que quede encima. Más lejos, el que haya debajo del dedo; en terreno vacío, nada. A 640 × 360 los botones de zoom se ven enteros sobre la barra, sin bajar.
- **P9. Grupos en el móvil e historial.** El nombre del líder lleva «Líder». Cada historial (el general y el de la ficha) tiene un `<select class="group-kind">` con `""` Todos, `members` Miembros (`joined`, `left`, `leader`) y `flag` Bandera (`created`, `dissolved`, `tier`,
  `flag_raised`, `flag_lowered`). Si no hay coincidencias y quedan páginas, dice que solo ha buscado en lo cargado y que «Ver más cambios» busca más atrás.
- **P10.** «Al iniciar el registro había al menos N grupos» mientras queden páginas por cargar; «había N», con todo cargado.
- **P11. Cambio de líder.** Sin líder previo no dice «en lugar de». Si el grupo se queda sin líder, lo dice y nombra al anterior.
- **P12.** El contador de Grupos dice «5» sin buscar y «1 de 5» buscando.
- **P13.** Sin posición en vivo, la ficha del jugador dice siempre «Posición del último evento».
- **P14.** Ningún texto fijo dice cada cuánto se actualiza la página si no es verdad.
- **P15.** A 360 px, el Steam64 cabe en una línea y el botón de estado del servidor parece un botón (borde y flecha).
- **P16. Tableta (701 a 850 px) y móvil tumbado.** Las tarjetas de una misma fila empiezan a la misma altura. El desplegable de servidor no ocupa más de lo que necesita su texto, con un tope razonable.
- **P17.** Ningún texto por debajo de 12 px en el móvil, tampoco la N de la brújula.
- **P18.** Los títulos no saltan de nivel. Las coordenadas van siempre en el orden X, Z, altura. Al cambiar de sección con el ratón o el dedo no queda un recuadro alrededor del título.

## 6. El modo historia, segunda vuelta (P19 a P31, `ronda-historia.cjs`)

P19, P21, P23 a P26, P28 y P29 describen el modo historia al comparar (parte 8). Con un solo jugador siguen P20, P22, P27, P30 y P31 (menos la leyenda y el aviso de
`truncated`, que son los de V18 y V15), y lo demás está en la parte 11.

- **P19. El recorrido no inventa caminos.** Además de en los huecos de H5, la línea se corta entre el último punto antes de una muerte del jugador (`category: "death"`, `role: "self"`) y el primero de después, y entre dos puntos seguidos que pidan
  ir a más de 100 m/s (reaparece, o un administrador lo mueve). Mientras tanto el cursor se queda en la última posición conocida, como en un hueco.
- **P20. La ficha siempre se ve.** Con `#player-menu` abierto, abrir cualquier ficha (una bandera con el teclado, un resultado de la búsqueda) cierra el menú y enseña la ficha entera.
- **P21. Sesiones al día.** Cada respuesta de la ruta repinta `#history-sessions`, y sigue elegida la misma sesión (la de igual `start`) aunque haya cambiado de sitio. En modo historia, «Actualizar» (`#refresh`) vuelve a pedir lo que se está viendo: mientras
  llega se sigue viendo lo anterior, y al llegar no se mueven la cámara, el cursor de tiempo ni el evento elegido. Si falla, queda lo anterior y se avisa en `#history-status`.
- **P22. La historia no depende de `/map`.** Si `/map` falla, antes o durante, se ven el recorrido, las marcas y el cursor, y se puede mover y acercar: el tamaño del mundo también viene en `world_size` de `GET /api/servers`. El terreno que ya se veía no se borra
  mientras se sigue en el modo historia.
- **P23. Encuadre.** Al abrir una sesión caben en el mapa el recorrido y todos sus eventos importantes con posición. Al elegir un evento, el mapa lo centra y no se acerca más de 4 aumentos (`400 %`); si ya estaba más cerca, se queda como estaba.
- **P24. Lo andado.** Al elegir un evento o mover el tiempo, lo ya andado se ve más fuerte que lo que queda por andar (`#history-active`); recién abierta la sesión, todo igual.
- **P25. Moverse por el tiempo.** Junto a `#history-moment`, `#history-prev` («Evento anterior») y `#history-next` («Evento siguiente») eligen el evento de antes o de después en la lista, con el filtro puesto y desde donde esté el cursor, sin saltarse los que
  coinciden en hora. Recién abierta la sesión, «siguiente» elige el primero. Si no hay más en ese sentido, `disabled`. En `#history-time`, una flecha del teclado son 30 s con una sesión y 5 min con «Todas». En un hueco, `#history-position` dice «Última conocida
  hace <cuánto>» y sus coordenadas, y `#history-cursor` lleva la clase `is-gap` y se ve distinto.
- **P26. Filtro.** `<select id="history-filter">` sustituye a la casilla `#history-important`: `important` «Importantes» (de entrada), `combat` «Combate» (muertes, bajas, golpes e inconsciencias) y `all` «Todos». Vale para la lista y para las marcas del mapa, que
  siguen siendo solo de eventos importantes. La lista va de 100 en 100 y, si hay más de una página, dice «1 a 100 de 412».
- **P27. Marcas en el mismo sitio.** Es lo normal al morir: inconsciente, muerte y desconexión en el mismo punto. Se puede elegir cada una desde el mapa: o se separan, o se juntan en una con su número (`data-cluster`) y cada pulsación elige la siguiente. El número
  no se despega de su icono al elegirla. Una marca con una muerte dentro enseña la muerte, y la primera pulsación la elige.
- **P28. Teclado y lector de pantalla.** La etiqueta de cada marca lleva la hora y el texto. El `aria-valuetext` de `#history-time` dice la hora y dónde estaba (o que es la última posición conocida). `Inicio` (`Home`) sobre `#map-stage` encuadra el recorrido, como
  `#fit-map`. El nombre accesible de `#map-history` es «Historia de <nombre>», el de «Todas» incluye cuántas son, y «≈» se lee como hora aproximada.
- **P29. Pantallas bajas.** A 640 × 360 y a 720 × 450 (un portátil con el zoom al 200 %), al abrir la historia se ven a la vez y enteros el mapa y `#history-clock`, por encima de la barra. En el móvil, los botones del mapa no tapan los números del borde.
- **P30. Atajos.** Al localizar en el mapa a un jugador, o un evento suyo con Steam64, `#event-context` lleva un botón `[data-player-action="history"]` «Ver historia», también para quien no puede abrir fichas. `#history-selection` lleva `#history-copy` «Copiar»: una
  línea con fecha y hora local, jugador, texto y coordenadas («22/12/2026 09:41:00 · Ana · mató al jugador "Eva" · X 4460 · Z 8190»), sin coordenadas si el evento no las trae.
- **P31. Textos.** `#detail-kind` con el menú abierto: «Jugador en el mapa». Las horas de `#history-sessions`, sin segundos. `#history-key` explica «≈ hora aproximada». En modo historia `#fit-map` dice «Encuadrar recorrido»; al salir, lo de siempre. Con `truncated`:
  «Hay demasiados eventos: faltan los más antiguos, empezando por los que no son importantes.»; y solo en «Todas», además: «Elige una sesión para verla entera.»
- **P25b. Al abrir una sesión sale dónde apareció.** La primera muestra llega unos segundos después de conectarse: si llega en los 30 s siguientes, vale como
  posición de partida. Nada de «Sin posición» al abrir una sesión con recorrido, ni la última posición de la sesión anterior.

## 7. Logo (`logo.cjs`)

- **L1:** en escritorio y en un móvil ancho apaisado, el logo no parece un enlace: sin subrayar y con el color de la barra lateral.
- **L2:** se encuentra por su nombre, es la segunda parada del tabulador, enseña su recuadro y al pulsarlo abre el inicio.
- **L3:** hasta 850 px no se ve.

## 8. Comparar dos jugadores en el mapa (C1 a C37, `comparar.cjs`)

Se monta encima del modo historia: valen las partes 3 y 6, no la 11. Va igual de suave que con uno (`historia_peso.cjs`).

- **C1. Marcar dos.** En la lista Jugadores del mapa (`#map-player-list`) cada fila lleva, además del botón de siempre, `button.map-compare` con `aria-pressed` y un nombre accesible
  que incluye «Comparar» y el del jugador. Marcar al primero no pide nada: sale `#compare-bar`, con su nombre, qué hacer ahora y `#compare-cancel`. Marcar al segundo entra en la
  comparación. Pulsar otra vez al marcado lo desmarca. Quien no tiene Steam64 conocido lleva el botón `disabled` con el motivo en `title`. El refresco del panel no pierde la marca ni el foco.
  Localizar a un jugador (`button.map-player`) sigue igual.
- **C2. Desde el mapa y desde la historia.** Con uno marcado, el menú de otro marcador (`#player-menu`) añade `[data-player-action="compare"]` «Comparar con <nombre>»; sin nadie marcado, el menú no cambia.
  En el modo historia, `#history-compare` «Comparar» deja marcado a ese jugador y vuelve al mapa con el lateral en Jugadores, para elegir al otro. Escape con uno marcado y sin nada más abierto lo desmarca.
- **C3. Mismo tramo para los dos.** Primero se pide la historia de cada uno sin tramo, para saber sus sesiones. Después, la de los dos con los mismos `since` y `until`, siempre los dos puestos.
  De entrada, la sesión más reciente del primero que coincide en el tiempo con alguna del segundo; si no hay, la última del primero que tenga; si no tiene ninguna, la última del segundo.
  Si la sesión sigue abierta, `until` es el mayor de los que dieron las dos respuestas.
- **C4. Quién es quién.** `#map-history` lleva `data-comparing` y su nombre accesible nombra a los dos. `#history-players` tiene un elemento por jugador, `[data-compare-player="<steam64>"]`, con la letra A o B,
  su nombre y su color; dentro, `[data-compare-remove="<steam64>"]`. El primero marcado es A. Colores: A `#6ae7ff`, B `#ffcb6b`. Nada se distingue solo por el color: la letra va también en eventos, marcas y cursores.
- **C5. Dos recorridos.** Se dibujan los dos en `#history-route`, cada uno entero en su color (las sesiones ya no lo cambian). Se cortan igual que con un jugador (H5 y P19), cada uno con sus sesiones y sus
  muertes: nunca hay línea de un jugador al otro. El encuadre mete los dos.
- **C6. Una lista de eventos.** `#history-events` trae los de los dos por orden de hora. Cada `.history-event` lleva `data-player="<steam64>"`, la letra y el nombre. Filtro, anterior y siguiente, páginas, copiar y
  marcas del mapa trabajan sobre esa lista. «Copiar» dice de quién es el evento.
- **C7. Si uno mata al otro sale una vez.** Llega en las dos respuestas (`role: "self"` en la víctima, `"killer"` en el autor). Es un solo evento, con `data-player="both"`, los dos nombres y las dos letras, y una sola marca, donde cayó la víctima.
  Dos muertes distintas entre ellos, aunque sean seguidas, siguen siendo dos.
- **C8. El tiempo mueve a los dos.** `#history-cursor` es A y `#history-cursor-b` es B, cada uno con su letra. `#history-position` y el `aria-valuetext` de `#history-time` dicen dónde estaba cada uno. En un hueco, solo el cursor
  del que no tiene datos lleva `is-gap`. Quien aún no tiene posición no enseña cursor.
- **C9. Sesiones.** `#history-sessions` lista las de los dos, de la más nueva a la más vieja, cada una con `data-player` y su letra. Al elegir una, ese tramo vale para los dos. «Todas» empieza en la más vieja de
  los dos. Si se eligen dos seguidas, manda la última. Una sesión elegida sigue elegida al actualizar aunque cambie de sitio.
- **C10. Quitar a uno.** Al quitar a uno queda el modo historia normal del otro, sin rastro de la comparación (ni letras, ni segundo cursor, ni `data-comparing`). `#history-exit` y Escape salen del todo y devuelven la cámara,
  las capas y el lateral que había antes de comparar. Al cambiar de servidor o de cuenta se olvida también a quien estuviera marcado.
- **C11. Si falla uno.** Se ve el otro, y `#history-status` dice de quién falta la historia, con «Reintentar» (`#history-retry`). Si fallan los dos, aviso y reintentar. Quien no tiene actividad se dice por su nombre.
  Los avisos de recorrido vacío y de eventos de más (`truncated`) dicen también de quién son.
- **C12. Actualizar.** `#refresh` vuelve a pedir a los dos, con `fresh=1`, sin mover la cámara, el tiempo ni el evento elegido.
- **C13. Permisos.** Sin `map.view` no hay nada de esto. Quien no puede abrir fichas puede comparar, sin enlaces a ellas.
- **C14. Móvil.** A 360 y 390 px: nada se sale a lo ancho, lo que se pulsa mide 40 × 40 px, ningún texto por debajo de 12 px, y el mapa y `#history-clock` se ven a la vez.
- **C15. La hora del servidor, al día.** Elegir una sesión abierta o «Todas» pregunta antes, sin tramo, hasta cuándo llegan los datos; nunca se pide un `until` anterior a `since` ni uno viejo. Si entretanto la sesión se
  cerró, vale su final. Una sesión abierta no sale con duración «0 s» por tener una hora vieja.
- **C16. Uno que no contesta no tumba al otro.** Si en la primera petición uno agota los 45 s, el tramo del otro se pide con su propio plazo y se ve. Si la primera falla para los dos, no se lanza la segunda.
- **C17. El tiempo no quita el zoom.** Al mover el tiempo, la cámara no se mueve si se ve al menos uno de los dos. Si no se ve ninguno, se desplaza hasta el más cercano, sin cambiar el zoom.
- **C18. Dónde estaba cada uno al morir.** Al elegir un evento con los dos en el mapa, el encuadre mete la posición del evento y a los dos jugadores, sin pasar de 4 aumentos. En una muerte entre ellos, el cursor y las coordenadas del autor
  usan la posición que trae su copia del evento.
- **C19. Recorridos con letra.** Cada tramo dibujado lleva la letra de su dueño junto al inicio, si cabe sin pisar otra. La línea sigue continua: los cortes significan «sin datos».
- **C20. Nombres.** En escritorio cada nombre tiene al menos 110 px a 1440 y a 1024. Con dos nombres iguales, el final del Steam64 se ve siempre entero.
- **C21. Marcas juntas.** Una marca con eventos de los dos lleva las dos letras, también si el que se ve es de uno.
- **C22. Línea de tiempo.** `#history-ticks` va en dos bandas: arriba A y abajo B, cada una en su color; una muerte entre los dos ocupa las dos.
- **C23. Lector y foco.** Al marcar, desmarcar y cancelar se anuncia en una región `role="status"` que está siempre en la página (`#compare-status`, fuera de `#compare-bar`). Cancelar con el lateral en Eventos no deja el foco en ninguna parte.
- **C24. No jugó en ese tramo.** Quien tiene sesiones, pero ninguna coincide con el tramo, sale como «Sin actividad en este tramo.», sin hablar de desde cuándo se guarda el recorrido.
- **C25. El aviso de fallo de los dos** se lee entero, también a 390 px.
- **C26. A qué distancia están.** `#history-distance`, junto a las coordenadas, dice los metros entre los dos a la hora elegida: «45 m» o, desde 1.000 m, «1,2 km». Cambia al mover el tiempo y va también en el `aria-valuetext`
  de `#history-time`. Si a esa hora falta la posición de alguno o solo hay la última conocida, dice «Distancia desconocida», sin número. En un evento elegido usa las posiciones de C18. A 100 m o menos lleva `data-near`,
  y se nota también sin ver el color.
- **C27. Cuándo estuvieron cerca.** `details#history-near`, en el lateral, lista los ratos del tramo a 100 m o menos. Su `summary` dice cuántos son y los 100 m. Cada uno es un `button[data-near="<n>"]`, por orden de hora, con
  de cuándo a cuándo, cuánto duró y la distancia mínima. Entre dos posiciones guardadas la distancia es estimada, y ahí mismo se dice. Más de 100 ratos no frenan la página: van por páginas, como los eventos.
- **C28. Ir a un rato.** Al pulsarlo, el tiempo va al momento en que estuvieron más cerca, los dos caben en el mapa sin pasar de 4 aumentos y deja de haber evento elegido. Lleva `aria-current` el rato en el que cae la hora elegida, también al mover el tiempo a mano.
- **C29. En la línea de tiempo.** Los ratos se ven en `#history-ticks` como una franja `#86f5b2` detrás de las marcas de los eventos, de principio a fin de cada rato.
- **C30. Sin inventar.** Si no hay ningún rato, `#history-near` lo dice. Si no hay ningún momento con posición de los dos, dice «No hay posiciones de los dos a la vez.», que no es lo mismo que no haberse acercado. Un hueco, una muerte
  o un salto cortan el rato: no se une lo de antes con lo de después. Si no se ha podido cargar la historia de uno, `#history-near` no sale.
- **C31. Con el resto.** Con un solo jugador no hay ni distancia ni ratos, tampoco tras quitar a uno. Al actualizar no se cierra ni se abre `#history-near` solo, ni se pierde el foco. A 360 y 390 px, C14 vale también para esto.
- **C32. Un refresco que falla.** Si al actualizar falla la historia de uno o la de los dos y se mantienen sus datos, `#history-near`, la franja y el foco siguen donde estaban, con los datos que se ven.
- **C33. Dos refrescos seguidos.** Los ratos y la franja corresponden siempre a los recorridos que se ven, aunque un refresco corte a otro cuando ya habían llegado los datos.
- **C34. Antes de la primera posición.** El cursor se adelanta hasta 30 s para no empezar vacío, pero esa posición es de después: hasta que llega la hora de la primera, «Distancia desconocida».
- **C35. Pantallas bajas y estrechas.** A 640 × 360 el mapa y `#history-clock`, con la distancia, se ven enteros a la vez, con el mapa a 110 px o más. A 851 × 900, con uno en un hueco, `.map-toolbar` queda entera por encima de `.statusline`.
- **C36. Textos que cuadran.** Sin posiciones de los dos a la vez, el `summary` dice «Sin datos» y no un número de ratos, y al abrirlo se lee por qué. La nota habla de «posiciones guardadas», no de 30 s, y avisa de que los segundos
  anteriores a una muerte pueden faltar. Con más de 100 ratos se lee cuáles se ven, como «1 a 100 de 150». En el nombre accesible de cada rato, horas, duración y distancia van separadas. 999,6 m es «1,0 km»; 100,3 m no puede leerse
  «100 m» sin `data-near`. La duración cuadra con las dos horas de su fila.
- **C37. La franja se distingue.** `#history-ticks` tiene en los dos temas un fondo (`background-color`) con contraste 3:1 o más frente a la franja y a los colores de A y B. Una marca que cae sobre la franja lleva a los lados un borde oscuro (`#071421`).
- **Panel local.** Sin central no hay nada de esto: ni los botones «Comparar» ni el de la historia.

Las cuentas las prueba aparte `tests/test_compare_static.py`:

- `mergeHistoryEvents(a, b)` recibe `{ steam, events }` de cada uno y devuelve la lista de C6 y C7: copias de los eventos con `who`, un array de Steam64 (uno, o los dos en el orden víctima, autor). Ordenada por `t`; con la
  misma hora, primero los de `a`, y cada uno en el orden en que venía. La muerte compartida conserva los datos de la víctima y, en `killerPos`, la posición del autor (`null` si no venía). No cambia lo que recibe.
- `comparisonSession(a, b)` recibe las dos listas de sesiones (la más nueva primero) y devuelve la de C3, o `null` si no hay ninguna. `end: null` cuenta como abierta. Tocarse solo en un extremo no es coincidir.
- `closeEncounters(a, b, radius)` recibe `{ track, breaks }` de cada uno: los puntos `[t, x, z]` y, por punto, si ahí se corta el recorrido (`prepareHistoryRoute`). Entre dos puntos sin corte la posición va en línea recta. Devuelve
  `{ seconds, encounters }`: cuántos segundos hay posición de los dos a la vez y los ratos a `radius` metros o menos, `{ start, end, at, distance }`, donde `at` es el momento más cercano (el primero, si hay varios) y `distance` la
  distancia entonces. Entrada, salida y mínimo son exactos, no los del punto guardado más próximo. Dos ratos separados 60 s o menos son uno, si en medio se sabe siempre dónde estaban los dos. No cambia lo que recibe.

## 9. Coordenadas del mapa y zonas de botín (Z1 a Z5, `zonas.cjs`)

- **Z1. Coordenadas.** `#map-coords` dice «X 1234 · Z 5678» del punto que está bajo el puntero, también al arrastrar; al salir del mapa queda el último, y antes de señalar nada, «X — · Z —». `#map-copy-coordinates`, y Ctrl+C con el foco en el mapa,
  copian «1234, 5678». `#map-coordinate-input` y `#map-coordinate-go` llevan a un punto y lo marcan. Valen «1234, 5678», «1234 5678», «1234 / 5678», «X 1234 · Z 5678» y lo que escribe el ADM, «pos=<1234, 5678, 13.2>»: el tercer número es la altura. Si no se entiende o cae
  fuera del mapa, lo dice y no mueve nada. `#event-dismiss` quita la marca.
- **Z2. En el móvil y la tableta.** Tocar el mapa da las coordenadas de ese punto. Nada se sale a lo ancho, lo que se pulsa mide 40 px de alto (44 el buscador, en la tableta) y el campo lleva letra de 16 px.
- **Z3. Zonas de botín.** Si `/map` trae `loot_tiers`, `#loot-tier-controls` tiene una casilla por zona, `[data-loot-tier="<id>"]`, y `#loot-tier-select-all` «Todas», que queda a medias cuando solo hay algunas. Si no, no sale. Cada imagen se pide al marcarla, nunca
  antes; un refresco no las apaga ni las vuelve a pedir, y al desmarcarla se suelta de la memoria. Se pintan sobre el terreno, cada una en su sitio y su color. Con una zona a la vista no sale «Sin marcadores en las capas visibles.».
- **Z4. Si una zona falla.** Se desmarca, un aviso la nombra y se puede volver a pedir. Desmarcar una que aún no ha llegado corta la petición, sin avisos. Con un catálogo de un mapa de otro tamaño no se ofrecen zonas y se dice por qué.
- **Z5. En la historia y al cambiar de servidor.** En el modo historia no se pintan las zonas, ni salen las capas ni el buscador de coordenadas; las del puntero, sí. Al salir, las zonas vuelven. Al cambiar de servidor se olvidan las zonas, el punto y lo escrito.
- **Panel local.** Sin central no hay Eventos ni varios servidores, pero el mapa hace lo mismo: ir a unas coordenadas, localizar a un jugador, quitar la marca y las zonas de botín.

## 10. Grupos sin nombre, «Limpiar filtros» y avisos del historial (G9 a G11, `grupos-detalles.cjs`)

Amplía la parte 2. Todo se comprueba a 1440 y a 360 px de ancho.

- **G9. Grupo sin nombre.** Mientras el líder no le pone nombre, el mod guarda uno provisional que empieza por `#TEMP#`. El panel lo llama «Grupo sin nombre» en todas partes, como en el historial: la tabla de Grupos, la
  ficha del grupo (también con «Grupo disuelto») y su «Volver a …», Jugadores y la ficha de un jugador, el mapa (la etiqueta de la bandera, lo que pone «Ver en el mapa» en el buscador y la historia de un jugador), el buscador
  general, las incidencias y las órdenes de disolver y de sacar a un miembro. El nombre provisional no se lee en ningún sitio, ni en pantalla ni en las etiquetas que oye un lector de pantalla. Solo sale en «Ver datos» de una
  incidencia, que enseña los datos tal cual. Los textos que ya vienen escritos del servidor (el título de una incidencia, la frase de un evento) no los cambia la interfaz.
  - **Buscar encuentra por lo que se lee.** En Grupos, Jugadores, el mapa y el buscador general, «sin nombre» encuentra esos grupos y a su gente; «temp», no.
  - **Disolver** pide escribir justo lo que enseña, «Grupo sin nombre», y manda al servidor el nombre guardado, que es con el que compara. Con cualquier otro texto no manda nada. Un grupo con nombre va como siempre.
  - **Todos los grupos sin nombre se leen igual**, y disolver no tiene vuelta atrás: el diálogo dice además de quién es. «Se disolverá «Grupo sin nombre», de Ana (2 miembros).» Si el líder no tiene nombre, su Steam64; si no hay líder,
    sin esa parte. Con un solo miembro, ahí y en la etiqueta de la bandera, se dice «1 miembro».
- **G10. «Limpiar filtros» los limpia todos.** `#groups-clear` quita la búsqueda, el nivel y el tipo de cambio (`#groups-history .group-kind`), y deja el foco en el buscador. Se enciende en cuanto hay uno de los tres puesto, también si
  el tipo es el único, y se apaga cuando no queda ninguno, también si se quita a mano. Al cambiar de servidor no queda ninguno puesto; cuando solo llegan
  datos nuevos, siguen como estaban.
  - El filtro de la ficha de un grupo (`#group-history .group-kind`) va por su cuenta: ni enciende ese botón ni se limpia con él.
  - Sin coincidencias, el historial dice «Ningún cambio coincide con la búsqueda.» si solo se ha buscado, y «Ningún cambio coincide con los filtros.» si hay un tipo elegido, con búsqueda o sin ella; en la ficha, igual. Si quedan
    páginas, sigue avisando de que solo ha mirado en lo cargado (P9).
- **G11. Los avisos van en la zona viva y los botones, fuera.** Cada historial (`#groups-history` y `#group-history`) tiene una zona `role="status"`, siempre la misma, que está en la página desde el principio. Ahí van «Cargando historial…»,
  «No se pudo cargar el historial.», «No hay cambios registrados desde …» y «Este servidor no ofrece historial de grupos.». «Ver más cambios» y «Reintentar» van fuera de cualquier zona viva: un lector de pantalla oye el aviso, no los
  botones. La zona viva no se esconde cuando está vacía: con `display: none` o `hidden` sale del árbol de accesibilidad y el siguiente aviso no se oye. A la vista no cambia nada: el aviso y su botón siguen en la misma línea si
  caben, «Ver más cambios» sigue en el centro, y sin avisos ni botones no queda un hueco. El foco se comporta como hasta ahora.
  - **Reintentar se nota.** Al pulsarlo, el aviso pasa a «Cargando historial…» hasta que llega la respuesta, y el botón y el foco siguen donde estaban. Si vuelve a fallar, sale otra vez «No se pudo cargar el historial.» y un lector de
    pantalla lo oye. Igual si lo que falló fue «Ver más cambios», con los cambios que ya había a la vista.

## 11. La historia de un jugador, de un vistazo (V1 a V20, `vista.cjs`)

Antes había que elegir una sesión y arrastrar una barra para saber por dónde había ido, y lo que salía en la lista no era lo que se veía en el mapa. Ahora se ve de entrada la ruta entera, con flechas y paradas
numeradas, y al lado los mismos pasos en orden. Vale con un solo jugador: al comparar no sale nada de esta parte.

- **V1. Días y runs.** `#history-tabs` (`role="tablist"`) tiene `#history-tab-days` «Días» y `#history-tab-runs` «Runs» (`role="tab"`, con las flechas del teclado). Al abrir la historia sale «Días» con el último día en que
  jugó (`last=day`); al pasar a «Runs», la última run, de que nace a que muere (`last=run`). Toda petición lleva `tz` con la zona del navegador. Cada pestaña recuerda lo que se veía en ella hasta que se sale de la historia.
- **V2. Hacia atrás.** `#history-older` y `#history-newer` llevan al día o a la run de antes y de después («Día anterior», «Run siguiente»…); en los extremos, y si no hay ninguno a la vista porque no ha cargado, `disabled`.
  `details#history-spans` guarda la lista entera, lo más nuevo primero: su `summary` dice cuántos hay y cada uno es un `button[data-span="<índice>"]` con fecha, horas, tiempo jugado, distancia, bajas y muertes. El que se ve
  lleva `aria-current="true"`. Al elegir uno se cierra la lista y se pide su tramo: el `since` y el `until` de su fila, o solo `since` si está abierta (`open`). Si se eligen dos seguidos, manda el último, conteste cuando
  conteste. Escape con la lista abierta solo cierra la lista, y el foco vuelve a su `summary`.
- **V3. Qué se está viendo.** `#history-current` dice qué día es, con «Hoy» o «Ayer» si toca, o cuándo nació la run; de qué hora a qué hora; y el resumen de su fila: tiempo jugado, distancia, bajas y muertes. Una run dice
  además cómo acabó: el texto de `death`, «En curso» si está abierta, o que no consta cómo murió si ha acabado sin muerte. La abierta empieza por «Desde» («Desde 21 dic · 21:12»). Con `born: false`, que empezó antes de lo que
  hay guardado.
- **V4. Los pasos.** `ol#history-steps` cuenta el tramo en orden, con un `li[data-step="<índice en steps>"]` por paso y, dentro, un `button.history-step` que lo resume:
  - un sitio: su número (`n`), de qué hora a qué hora, cuánto estuvo, dónde («En la base de Los Lobos», «En su base, Los Lobos») y qué hizo: «1 baja · 3 golpes · 84 objetos», solo lo que hubo, sin contar las conexiones ni
    repetir su muerte. Las etiquetas van en palabras: `connected` «Entra», `spawn` «Personaje nuevo», `inside` «Ya estaba dentro», `seen` «Primera señal», `death` «Muere», `disconnected` «Sale», `now` «Sigue dentro»,
    `continues` «Sigue después», `lost` «Se pierde la señal». Si `place` ya había salido, dice a qué número vuelve: «Vuelve a la 1». Donde mató una sola vez o murió, dice también cómo, con el texto de su evento (en una muerte,
    el que da la causa);
  - un camino: distancia y tiempo («3,4 km · 14 min»); «estimado» si `guessed` es la mitad de `meters` o más, «en parte estimado» si es menos, y nada si es 0; con `jumps`, «1 salto de posición» o «2 saltos de posición»;
  - un rato fuera: «Fuera 8 h 12 min» o «Muerto 3 min».

  Un camino o un rato fuera con eventos dice además qué pasó, como un sitio («3,4 km · 14 min · 2 golpes»). Un paso sin eventos no lleva la punta de desplegar; se elige igual, y se resalta en el mapa.

  Los tiempos van al minuto más cercano; si no llega a un minuto, un sitio lleva solo su hora y lo demás dice «menos de 1 min». Las distancias, en metros hasta 1 km y después en kilómetros con un decimal como mucho («850 m»,
  «3 km», «8,9 km»). Si el tramo pasa de un día a otro, un `li.history-date` con la fecha separa los pasos de cada día.
- **V5. Uno abierto.** Pulsar un paso lo abre (`aria-expanded="true"`) y cierra el que hubiera; pulsarlo otra vez lo cierra. Dentro va `#history-events` con sus eventos en orden, cada uno un `button.history-event[data-event]`
  con hora, texto e icono, y sus enlaces. La fecha no se repite en cada uno; solo sale si el paso pasa de un día a otro. Van de 100 en 100 («1 a 100 de 412»). Si no tiene ninguno, lo dice.
- **V6. La lista y el mapa dicen lo mismo.** Elegir un paso en la lista o pulsar su número en el mapa hace lo mismo: queda abierto, a la vista en la lista, con `aria-current="true"` en los dos sitios y con su tramo resaltado
  en `#history-active` (en un sitio, al menos el punto donde estuvo). En el mapa hay una `.history-mark` por cada evento con posición de `#history-events`, también los de otras páginas, y ninguna más; juntas si se pisan (P27).
  Si el icono va separado del punto para no taparlo, una raya lo une con su sitio exacto. Sin ningún paso abierto no hay marcas: solo la ruta y los números. Elegir un evento, en la lista o en el mapa, lo marca en los dos
  sitios, y en la lista queda siempre a la vista, se elija como se elija; sale además en `#history-selection`, con su hora, sus coordenadas en una sola línea y `#history-copy`. En el móvil se ven a la vez la fila elegida y
  `#history-selection`.
- **V7. La ruta entera.** En `#history-route` está toda la ruta del tramo: línea continua donde hay datos, discontinua donde se supone (`guesses`) y nada en los cortes (`cuts`). Lleva puntas de flecha hacia donde iba: encima
  de la propia línea, también en las curvas; una cada 160 px de recorrido a la vista como mucho, aunque el camino vaya en tramos cortos; al menos una entre dos paradas con 60 px o más de ruta entre sus bordes; y ninguna debajo
  de una parada. Son más largas que anchas, para que se note hacia dónde apuntan. Vale con cualquier zoom y por larga que sea la ruta. Se lee sobre el terreno en los dos temas (3:1).
- **V8. Las paradas.** `#history-stops` tiene los sitios con posición: `button.history-stop[data-step]`, centrado en su `pos` y con su número. Cuanto más tiempo estuvo, más grande: de 26 px a 44. Los que se pisarían salen
  juntos en uno, con `data-cluster="<cuántos>"` y sus números, los seguidos como intervalo («1–4», «6–7 · 9»); a partir de tres trozos, los dos primeros y cuántas paradas faltan («10 · 12 · +2»). Si la elegida es una de ellas,
  se lee su número y cuántas más hay («2 · +3»). Cada pulsación elige la siguiente. El grupo va en el centro de sus paradas o, si la elegida es una de ellas, encima de esa. Cada sitio con posición está en uno y solo uno. Donde
  murió o mató lleva además un icono: no se distingue solo por el color. Si en un grupo hay una baja y una muerte, los dos. También se distinguen el primero y el último, y su nombre lo dice («primera parada», «última parada»).
- **V9. Encuadre.** Al abrir un día o una run, y con `#fit-map`, caben la ruta entera y todas las paradas. Al elegir un paso caben su sitio, sus eventos y su tramo, sin pasar de 8 aumentos. Al elegir un evento, el mapa lo
  centra, a 4 aumentos o más si ya estaba más cerca. Si se ha movido el mapa a mano, se queda donde está hasta que se elija otra cosa.
- **V10. Filtro.** `#history-filters`, encima de los pasos, tiene la palabra «Eventos», `#history-filter` y cuántos pasos hay. De entrada está en «Todos». Vale para la lista de eventos y para las marcas. Con otro filtro dice
  cuántos pasos tienen algo («4 de 13 pasos»). Los pasos siguen saliendo todos, porque son la ruta; los que no tienen ningún evento de ese tipo se ven apagados (`data-empty`), y dentro dicen que no hay con ese filtro. En un tramo recortado
  (`truncated`), un paso solo se apaga si tampoco consta en su resumen (`kills`, `counts`).
- **V11. Minuto a minuto.** La barra no sale de entrada. `#history-minute` (botón, `aria-expanded`) enseña `#history-clock` debajo del mapa. `#history-time` recorre solo el tiempo jugado: va de 0 a la suma de lo que duran los
  pasos que no son `away`, y a la mitad está la mitad de ese tiempo. Sin nada elegido está al principio. `#history-play` («Reproducir», «Pausar») lo recorre entero en un minuto, dure lo que dure; se para al final, al mover la
  barra o al elegir otra cosa, y al final vuelve a empezar. `#history-prev` y `#history-next` pasan al evento de antes o de después con el filtro puesto, aunque sea de otro paso; si no hay más en ese sentido, `disabled`. Una
  flecha del teclado en la barra son 30 s. `#history-ticks` lleva una marca donde pasó cada evento importante.
- **V12. La lista sigue al tiempo.** Al mover la barra o reproducir, el paso en el que cae la hora es el elegido: `aria-current`, a la vista en la lista, y si había otro abierto se cierra con sus marcas. Al soltar la barra o
  pausar se abre ese paso con su último evento hasta esa hora marcado y a la vista. Al revés igual: elegir un paso o un evento lleva la barra a su hora.
- **V13. Dónde estaba.** Con `#history-clock` a la vista, `#history-cursor` marca dónde estaba a esa hora y `#history-position` da las coordenadas. Entre dos puntos seguidos, la posición intermedia; si ahí se supone, lo dice
  («estimado») y el cursor lleva `is-guess`. En un corte, y mientras estaba fuera o muerto aunque volviera al mismo sitio, se queda en la última conocida, con `is-gap` y «Última conocida hace <cuánto>». Encima de una parada
  deja ver su número. El `aria-valuetext` de `#history-time` dice la hora y dónde estaba. Sin `#history-clock` a la vista no hay cursor.
- **V14. Actualizar.** `#refresh` vuelve a pedir lo que se ve, con `fresh=1`. Mientras llega se sigue viendo lo anterior; al llegar no cambian la cámara, el paso abierto, el evento elegido, la hora ni el foco, aunque haya pasos nuevos o el
  último dure más. Vale también para un paso recortado: el evento elegido y la página siguen ahí cuando llegan los suyos. Si falla, queda lo anterior, con aviso y «Reintentar»; mientras se reintenta, `#history-status` lo dice
  («Actualizando historia…»). Si ese día o esa run se ha cerrado entretanto, se sigue viendo solo eso, con su final: se pide con su `until`. Si ya no está guardada, lo dice y se puede elegir otra.
- **V15. Lo que falta, se dice.** Sin días: que no hay actividad en los últimos `retention_days` días. Con pasos pero sin ninguna posición: que no hay posiciones para dibujar la ruta; los pasos salen igual. Un paso con más
  eventos de los que han llegado (`truncated`) pide los suyos al abrirlo (`since` y `until` del paso), sin que cambie lo demás; si tampoco caben, dice cuántos se ven de cuántos («Se ven 50 de 120») y, con un filtro puesto, que
  no hay «entre los que se ven». Si falla la carga, aviso y «Reintentar».
- **V16. Móvil.** A 360 × 640 y a 390 × 844 se ven a la vez, nada más abrir, el mapa, las pestañas y `#history-current`. Al bajar por los pasos el mapa sigue a la vista, con 160 px de alto o más, y no tapa el paso elegido.
  También siguen a la vista de quién es la historia, de qué día o run, y `#history-exit`; la leyenda, no. Con «Minuto a minuto» abierto se ven a la vez el mapa y `#history-clock`. Nada se sale a lo ancho, lo que se pulsa mide
  40 × 40 px y ningún texto baja de 12 px. A 640 × 360 y a 720 × 450 se ven a la vez el mapa, con 110 px de alto o más, y `#history-current`.
- **V17. Teclado y lector de pantalla.** El panel se llama «Historia de <nombre>». El nombre de un paso se entiende solo: «Parada 3, de 19:13 a 19:41, 28 min, en la base de Los Lobos, 84 objetos». El de un número del mapa empieza igual y, si son varios, dice cuántos y
  que se pulse para ver el siguiente. Al rehacer la lista o el mapa no se pierde el foco. `Inicio` sobre `#map-stage` encuadra la ruta. Escape sale de la historia.
- **V18. Textos.** `#history-key` explica la línea continua, la discontinua, los números y su tamaño, la primera y la última parada, y los iconos de baja y de muerte. Los nombres de base se escapan, y un grupo que empieza por
  `#TEMP#` es «un grupo sin nombre».
- **V19. Peso.** En un día normal, pellizcar el mapa y mover la barra cuestan menos de 35 ms de un móvil por imagen. Una run con 4000 puntos, 250 pasos y 2000 eventos en uno solo se arrastra y se reproduce con ese mismo tope; abrirla, abrir ese paso, refrescar,
  acercar con el botón y mover la barra responden en menos de 150 ms. Lo mide `historia_peso.cjs`.
- **V20. Con el resto.** Al pasar a comparar (`#history-compare`) no queda nada de esto, y al quitar a uno de los dos vuelve, en «Días». `#history-copy` sigue copiando el evento elegido, con `#history-clock` a la vista o no.

## 12. Mapa de calor (K1 a K9 y K18, `calor.cjs`; K10 a K17 y K20, `calor-mas.cjs`; K19, `calor_peso.cjs`)

En la tarjeta grande del mapa, una segunda pestaña enseña qué hace la gente en el mapa a lo largo de los días: por dónde anda, por dónde pasa, dónde se pelea, dónde coge cosas y adónde va al aparecer.

### Lo que contesta el central

`GET /api/servers/{id}/heat?view=&days=&start=&end=&tz=&compare=&bases=&frames=` (permiso `map.view`)

- `view`: `zones`, `paths`, `fights`, `loot` o `spawns`. `days`: 1, 7 o 30. `start` y `end`: horas del reloj en la zona `tz`, de 0 a 24; `start=18&end=23` son las 18, 19, 20, 21 y 22, y `start=22&end=4` pasa por medianoche.
- `compare=1` añade los `days` días de antes (en `paths` no hace nada). Si no están enteros y ya contados, contesta como sin él, con `compare` a `false`. `bases=1` cuenta también las bases en `zones`, `loot` y `spawns`: sin él, lo que está a menos de 100 m de una bandera no sale.
- `frames=1` contesta `{"frames": [24 respuestas]}`, cada una igual que sin `frames`: la primera de 0 a 2, la segunda de 1 a 3… y la última de 23 a 1.
- 400 con `{ok: false, error}` si algún valor no vale (si no es ni un número, el 422 de FastAPI); 404 si no existe el servidor.

```
{ server_id, view, days, from, to, compare, bases,
  since, until,          // el periodo, en epoch
  counted_at,            // hasta cuándo está contado; null si aún no se ha contado nada
  first,                 // epoch de la primera hora con datos; null si no hay
  comparable,            // si los días de antes están enteros y ya contados
  progress: {done, of},  // horas ya contadas de las que hay que contar para esta respuesta
  world_size,            // lado del mapa en metros; null si el agente aún no lo ha mandado, y entonces no hay ni summary ni picture
  hours: [24 números],   // gente distinta de media en cada hora del reloj; no depende de start ni de end
  summary: { players, seconds, deaths, killed, meters, walked },
  picture: { grid, before, ... } }
```

- `summary`: jugadores distintos (`null` si de algún día ya no consta quién fue), segundos jugados, muertes, cuántas a manos de otro jugador y la mediana de metros de esas (`null` si no hay). `walked` son las celdas por las que ha
  pasado alguien: `{size, cols, cells}`, donde `cells` alterna cuántas celdas se saltan y cuántas seguidas están.
- `grid` es `{size, cols, unit, cells}`: celdas de `size` metros, `cols` por lado. `cells` alterna cuántas celdas vacías se saltan y cuánto vale la siguiente. En las dos, las celdas van por filas desde la esquina suroeste: la
  número `i` empieza en `x = (i % cols) * size`, `z = floor(i / cols) * size`. Lo que vale una celda por `unit` da segundos en `zones` y `spawns`; en `paths` son veces que pasó alguien (una por jugador y hora, celdas de 32 m); en
  `fights`, golpes y muertes entre jugadores; en `loot`, veces que alguien cogió algo del suelo (una por jugador y hora). `before` es otra rejilla igual, la de los días de antes, o `null`.
- Con `compare`, `changes`: hasta 8 sitios `{x, z, now, before, base}`, los que más cambian primero, en la unidad de la lista (segundos en las de tiempo; en `loot`, veces, como `visits`).
- `places`, en todas menos `paths`: hasta 8 sitios, el primero el que más. `{x, z, base, players}` y además `seconds` y `visits` en `zones` y `spawns`, `visits` y `objects` en `loot`, `kills`, `hits` y `seconds` en `fights` (ahí
  `seconds` es lo que se ha jugado en el sitio, y `players`, cuántos han muerto). Un sitio son 450 m a la redonda. `base` es `{id, name}` si hay una bandera justo ahí, o `null`; `players`, `null` si ya no consta.
- `paths` y `spawns` traen `links` y `stops`. `stops`: `{n, x, z, base}`. `links`: `{a, b, times, players, seconds, meters}`, el más repetido primero, de la parada `a` a la `b`; `seconds` es lo que se tarda de media. En `paths` son los
  viajes entre sitios donde la gente está un rato (3 minutos o más sin salir de 200 m a la redonda; hasta 10), y `trips`, cuántos hay en total. En `spawns`, de dónde aparece la gente a dónde está a los 30 minutos (hasta 9), con `births`, cuántos aparecen, y `died`, cuántos mueren antes.
- `fights` trae `kills`: `{t, x, z, from, meters}` por cada muerte a manos de otro jugador. `from` es `[x, z]` de quien mató; los dos pueden ser `null`.

El central cuenta en segundo plano, de lo más nuevo a lo más viejo. Recién actualizado, los primeros minutos `progress` va por detrás; después, la última hora se pone al día cada 5 minutos.

### La pantalla

- **K1. Dos pestañas.** En la cabecera de la tarjeta del mapa, `#map-tabs` (`role="tablist"`, con las flechas del teclado) tiene `#map-tab-terrain` «Terreno del servidor» y `#map-tab-heat` «Mapa de calor». De entrada, el terreno, igual
  que hasta ahora. En el panel local no hay pestañas: queda el título de siempre.
- **K2. Pasar de una a otra.** Con el calor no se ven los marcadores, ni los laterales de eventos y jugadores, ni «Capas y leyenda»; en su sitio va `aside#heat-side`. La cámara no se mueve: mismo centro y mismo
  acercamiento, aunque la caja del mapa cambie de tamaño por los mandos. Al volver al terreno está todo como estaba: capas, filtros, pestaña del lateral y selección. «Ver en el mapa», «Ver historia» o un evento desde otra parte del panel llevan al terreno. La historia de un jugador se ve como hasta ahora, sin las pestañas, y en el móvil
  tampoco salen al comparar dos; en el escritorio, comparando dos, pulsar «Mapa de calor» sale de ahí como «Salir». Mover, acercar, «Encuadrar todo», «Ir a coordenadas» y copiar coordenadas funcionan igual en las dos.
- **K3. Cinco vistas.** `#heat-views` (`role="group"`) tiene un `button[data-heat-view]` por vista, con `aria-pressed`: «Zonas» (`zones`, de entrada), «Rutas» (`paths`), «Combates» (`fights`), «Saqueo» (`loot`) y «Al aparecer» (`spawns`).
  Cada una tiene su color, en el botón, en el mapa y en la lista. Tres tienen además dos maneras de verse, en `#heat-modes` con `button[data-heat-mode="0"]` y `"1"`: Zonas, «Más pisadas» y «Sin pisar»; Rutas, «Caminos» y «Viajes»;
  Combates, «Dónde se pelea» y «Quién mata a quién». En las otras dos no se ve. Cambiar de manera no pide nada al central, y al cambiar de vista se empieza por la primera.
- **K4. Periodo y bases.** `#heat-days` tiene `button[data-heat-days="1"]` «24 h», `"7"` «7 días» (de entrada) y `"30"` «30 días». `#heat-bases` (casilla, «Contar las bases», sin marcar) solo sale en Zonas, Saqueo y Al aparecer. Periodo, horas y
  bases se conservan al cambiar de vista, y todo lo elegido, al ir al terreno o a otro servidor y volver.
- **K5. Una petición por imagen.** Cada cambio de vista, periodo, horas, comparar o bases pide una respuesta, siempre con `tz`, la zona del navegador, y manda la última pedida, conteste cuando conteste; la anterior se cancela. Mientras
  llega se sigue viendo la imagen anterior, apagada, y `#heat-status` (`role="status"`) dice «Contando…» si tarda más de 300 ms. Si falla, lo dice y queda «Reintentar» (`#heat-retry`) fuera de la zona viva; lo anterior sigue apagado si no es lo que dicen los mandos,
  y el aviso no se va hasta que se arregla. No depende de `/map`: con el agente sin conexión, o si `/map` falla, el calor se ve igual y la cámara funciona, porque trae su `world_size`. Se vuelve a pedir sola cada 5 minutos, y
  cada 15 segundos mientras `progress.done` sea menor que `progress.of`; nunca con la pestaña del terreno, en otra vista del panel o con la página oculta. «Actualizar» (`#refresh`) la pide de nuevo. Refrescar no mueve la cámara ni cambia lo elegido.
- **K6. El dibujo.** `canvas#heat-layer` (2D), encima del terreno, que se ve apagado y casi gris, pero se reconoce: queda igual de claro con una foto de satélite, que ya es oscura, que con un mapa dibujado. Donde no hay nada, el dibujo es
  transparente; lo demás va de oscuro a claro en el color de la vista, suavizado para que se vean manchas y no cuadros (los caminos, como líneas). Lo más claro es para los primeros de la lista, y un sitio que tenga la mitad que otro se ve
  más apagado que él. Un solo sitio con muchísimo no apaga los demás: el octavo de la lista se sigue viendo bien. Se mueve y se acerca con el mapa.
- **K7. La lista y el mapa dicen lo mismo.** `aside#heat-side` lleva `#heat-title`, `#heat-note` (una frase que dice qué se está viendo) y `ol#heat-list`, con un `button[data-heat-item="<índice>"]` por sitio: su número, dónde está, el dato y otro
  de apoyo, y una barra que compara con el primero. En el mapa hay un `button.heat-mark[data-heat-item]` con el mismo número en el mismo sitio, y ninguno más. Pulsar uno u otro hace lo mismo: queda elegido en los dos
  (`aria-pressed="true"`), y el mapa va allí si no se veía o estaba lejos; pulsarlo otra vez lo suelta. Dónde está: si hay `base`, «Base de Los Lobos», o «Junto a la base de Los Lobos» en las vistas que quitan las bases, mientras no se
  cuenten; y si no, las coordenadas («4.512 · 10.344»). Sin nada que listar, lo dice.
- **K8. Lo que dice cada sitio.** Zonas: horas jugadas («212 h») y «38 jugadores distintos». Saqueo: «96 veces» y «412 objetos · 38 jugadores». Al aparecer: horas y jugadores; y en `#heat-note`, cuántos aparecen y cuántos mueren en su primera media
  hora. Combates: «12 muertes» y «34 golpes · 5,1 muertes por cada 100 h jugadas ahí» (sin esa parte si se ha jugado menos de una hora). Sin `players`, no se dice cuántos. Singular y plural bien: «1 jugador», «1 muerte». Un tiempo de menos de
  una hora, en minutos; de menos de diez, con un decimal («2,4 h»).
- **K9. Rutas.** «Caminos» enseña por dónde pasa la gente; «Viajes», una flecha curva de parada a parada, más gruesa cuantos más viajes, con los caminos apagados debajo. En las dos, la lista son los `links`: «1 → 2», la distancia («3,4 km»),
  «48 viajes» y «21 jugadores · 14 min de media», y en el mapa los números son los de `stops` (`.heat-mark[data-heat-stop="<n>"]`, que no se pulsan). Si una parada es una base, la fila dice cuál. Elegir un viaje enseña su flecha, apaga las demás y encuadra los dos sitios.
- **K10. Quién mata a quién.** Una línea por cada muerte de `kills` con `from`, de quien dispara a quien muere, con el final marcado; de otro color y a trazos si `meters` pasa de 300, y que se distinga sin ver bien el rojo ni el verde. Las que no tienen `from`, solo el punto. Debajo, el calor apagado.
- **K11. Al aparecer.** Encima del calor, las flechas de `links`, de donde aparece la gente a donde está a la media hora.
- **K12. Sin pisar.** En azul, la tierra por la que no ha pasado nadie en el periodo y las horas elegidas; más fuerte cuanto más lejos queda de la huella más cercana. La lista son los 8 huecos más grandes: «1.240 m» «sin nadie a la redonda», con su
  círculo en el mapa. El mar no cuenta: es lo que en la imagen del mapa es liso, llega hasta el borde y ocupa al menos un 1 % del mapa. Un bosque oscuro, aunque sea del color del agua, no es mar, porque no es liso; tampoco lo es un trozo en
  el que caigan más de una de cada diez huellas, ni una celda pisada. Sin imagen de mapa, todo es tierra.
- **K13. Comparar.** `#heat-compare` (`aria-pressed`) dice «Comparar con ayer» o «Comparar con los 7 días de antes». Con él puesto, el mapa va en naranja donde hay más que antes y en azul donde hay menos, y la lista son los `changes`: «+38 %», «−60 %», «×4» si es
  más del triple y «nuevo» si antes no había nada, y de apoyo «31 h antes · 212 h ahora», siempre con su unidad («12 veces antes · 34 ahora»). `#heat-note` dice cuánto ha cambiado el total,
  para no confundir que haya menos gente con que se haya dejado un sitio: «En total, 1.240 h ahora y 1.610 h antes (−23 %)». No sale en Rutas ni en «Sin pisar» ni en «Quién mata a quién». Si `comparable` es `false`, está `disabled` y dice desde qué día se podrá (`first` más dos periodos) o, si ese día ya ha pasado, que aún se están
  contando los días de antes. Si se deja puesto y se va a donde no sale, al volver el botón y el dibujo dicen lo mismo.
- **K14. Horas del día.** `#heat-hours` (`role="group"`) tiene 24 `button[data-heat-hour="0"…"23"]`, con la altura de `hours` y `aria-pressed` en las elegidas. Pulsar una la elige sola; arrastrar elige un tramo; con el teclado,
  flechas para moverse, Intro para elegir y Mayús+flechas para estirar el tramo. `#heat-hours-text` dice «Todo el día» o «18:00 a 23:00», y `#heat-all-day` vuelve al día entero: se lee lo que hace y está
  `disabled` si ya se ve entero. Al cambiar de servidor no quedan las barras del anterior. Al arrastrar se pide una sola vez, al soltar.
- **K15. Reproducir el día.** `#heat-play` pide `frames=1` y enseña las 24 imágenes seguidas, 650 ms cada una, con sus dos horas marcadas en `#heat-hours`, y con la lista y los números de cada una. Mientras llega se puede cancelar. Vale también
  para pausar y seguir. Al acabar, al tocar cualquier mando o al salir, se para y vuelve lo que se estaba viendo. La escala de color es la misma en las 24, para que se vea a qué hora hay más.
- **K16. De un vistazo.** `#heat-glance` da cuatro datos del periodo y las horas elegidas: qué parte del mapa no ha pisado nadie (la tierra de K12; sin imagen de mapa no sale), la hora con más gente de las elegidas, los jugadores distintos y las muertes, con
  cuántas fueron entre jugadores y a qué distancia, dicho sin palabras raras: «62 entre jugadores, la mitad a menos de 115 m».
- **K17. Qué hay aquí.** Al pasar el ratón por el mapa, o al tocarlo en el móvil, `#heat-tip` dice las coordenadas y lo que hay en 250 m a la redonda según la vista: «18 h jugadas», «Han pasado 34 veces por un mismo punto»,
  «Han cogido algo 9 veces en un mismo punto» (en Rutas y en Saqueo, la celda con más de ahí y no la suma, que contaría varias veces al mismo), «12 golpes y muertes»; en singular si es una. Si no hay nada, lo dice sin mentir: «Nadie ha pasado por aquí» solo donde no hay huellas (`walked`); si las hay, que ahí no se ha peleado, no se ha
  cogido nada o solo se está de paso o en una base. Menos de un minuto es «menos de 1 min». En comparar, lo de antes y lo de ahora.
- **K18. Leyenda, avance y vacío.** `#heat-legend` explica los colores de lo que se ve («Menos … Más»; al comparar, «Menos que antes … Más que antes»). Mientras `progress` va por detrás, `#heat-progress` dice cuánto falta («Contando los días anteriores: 120 de 720 horas») y se
  ve lo que ya está contado. `#map-source` dice hasta cuándo está contado y, si hay menos días que los elegidos
  (`first` posterior a `since`), desde cuándo: «Con datos desde el 19 dic». Sin datos (`first: null`), «Aún no hay nada que contar en este servidor.»; sin `world_size`, «Este servidor aún no ha mandado su mapa.».
- **K19. Peso.** En un móvil (390 × 844), con una respuesta de 30 días de 20.000 celdas en Zonas o 60.000 en Rutas: pintarla, menos de 150 ms seguidos; arrastrar y acercar el mapa, menos de 35 ms de procesador por imagen; pasar de una imagen a la
  siguiente al reproducir, menos de 100 ms. Lo que no se ve no se dibuja ni se mide.
- **K20. Móvil.** A 360, 390 y 430 px no hay desplazamiento a lo ancho, los mandos se tocan bien (44 px, salvo las horas, que pueden ser más estrechas pero igual de altas), el mapa se ve entero con sus mandos sin bajar más de una pantalla y la lista va debajo.

## 13. Filtros, orden y atajos en Grupos, Jugadores, Mapa y Bans (F1 a F9, `filtros.cjs`)

Lo que trajeron juntas las once PR de la 91 a la 101. Los filtros y el orden se comprueban en escritorio y a 360 px, y medir, también con el dedo.

- **F1. Ordenar los grupos.** Las seis columnas de números de la tabla de Grupos tienen un `button[data-group-sort]` (`member_count`, `members_online`, `tier`, `deployed_count`, `garden_plot_count` y `vehicles`). El primer toque pone delante los que más tienen; el
  segundo, los que menos; el tercero vuelve al orden de siempre. A igualdad se respeta el orden de siempre, y un grupo sin ese dato va al final en los dos sentidos. La columna elegida lleva `aria-sort` en su `th`, y ninguna otra. En el móvil, donde la tabla son
  fichas, los seis botones siguen a la vista, y la página no se sale a lo ancho.
- **F2. Filtrar el directorio.** `#player-filter` («Todos», «En línea», «Desconectados» y «Sin confirmar») y `#players-ungrouped` («Sin grupo») se suman entre sí y con la búsqueda. `#players-count` dice «4 de 84» si hay algo puesto y el total si no. `#players-clear` quita los
  tres y deja el foco en el buscador; está `disabled` cuando no hay nada que quitar.
  - **Los contadores de arriba llevan a su lista.** `#show-online`, a los jugadores en línea; `#show-players`, a todos; `#show-groups`, a Grupos. Un lector de pantalla oye qué hace el botón y su número: «Ver jugadores en línea: 23».
  - Los contadores que son zonas vivas solo se reescriben cuando cambian: un refresco sin cambios no se anuncia.
- **F3. Grupos con miembros en línea.** `#groups-online` deja solo los que tienen a alguien conectado. Cuenta como un filtro más de los de G10: enciende «Limpiar filtros», y ese botón lo quita.
- **F4. Sin saber quién está en línea, no se inventa nada.** Si RCon deja de contestar, los filtros y el orden que dependen de ello se quedan en pausa: se ve la lista entera, un aviso lo dice, y no se pueden pulsar. Al volver, siguen puestos como estaban.
- **F5. Cada servidor, lo suyo.** Al cambiar de servidor no queda puesto ningún filtro, ni el orden, ni la búsqueda de bans, ni una medida a medias. Las capas del mapa y los niveles que se apagan se recuerdan por servidor en ese navegador (`sgp-map-layers:server:<id>`): no salen en otro,
  y siguen así al volver y al recargar. Si el almacenamiento está lleno o no se puede usar, las capas funcionan igual hasta que se recarga.
- **F6. La ficha de un grupo.**
  - **Desplegables.** Desde el 80 % del límite, en ámbar, «Cerca del límite»; al llegar, en rojo, «Límite alcanzado»; por encima, «Límite superado». En la tabla se ve el icono, y el motivo va en el `title` y para un lector de pantalla. Sin límite, o por debajo del 80 %, no hay aviso.
  - **Cuándo caduca la bandera.** Debajo de la fecha, `[data-flag-expiry]` dice lo que queda: «Caduca en 24 min», «Caduca en menos de 1 min» y «Plazo vencido». Va bajando sola, sin esperar a que lleguen datos.
  - **Copiar.** Un botón copia el ID del grupo y otro las coordenadas de la bandera, en el orden del mapa (X, Z, altura): lo copiado vale tal cual en «Ir a coordenadas». El foco no se pierde cuando la ficha se repinta.
- **F7. Medir en el mapa.** `#map-measure` pone el mapa en modo medir (`aria-pressed`), y `#map-distance` dice «Marca el origen.», «Marca el destino.» y la distancia: en metros hasta 1 km y en kilómetros después. Un punto más empieza otra medida. Los puntos se marcan con el ratón, con el dedo
  o escribiendo coordenadas; las de fuera del mapa no cuentan. Mientras se mide, tocar encima de un marcador marca ese sitio y no abre nada, y ni arrastrar ni pellizcar marcan un punto. Escape, o el mismo botón, lo quita todo; pasar al mapa de calor, también (`calor.cjs`, K2).
- **F8. Enlace a un jugador.** La ficha tiene un botón, `[data-share-player]`, que copia `#tab=players&steam64=…&server=…`. Abrirlo lleva a ese servidor y a esa ficha, también en una pestaña que ya estaba abierta. El enlace se quita de la barra de direcciones: cerrar la ficha es cerrarla,
  y un refresco no la vuelve a abrir. Si antes hay que entrar, `login.js` lo guarda en `sgp-link` (`sessionStorage`) y se abre a la vuelta. Si el servidor no existe o el enlace está mal, lo dice y no abre nada.
- **F9. Buscar en los bans de BattlEye.** `#be-search` busca en las dos listas a la vez por nombre, Steam64, GUID, IP o motivo, sin distinguir mayúsculas ni tildes. Los contadores dicen «1 de 12», y sin coincidencias cada lista lo dice.

En el panel local todo va igual: el enlace a un jugador no lleva servidor, y las capas se guardan aparte (`sgp-map-layers:local`).
La barra de abajo enseña además la versión del panel; eso lo comprueba `tests/test_authcore.py`.

## 14. La red social (N1 y N2, `nexo.cjs`)

- **N1. Una cuenta silenciada no edita lo que ya había publicado.** «Editar» sale apagado y dice hasta cuándo dura el silencio, como los
  demás botones que no puede usar; «Borrar» sigue valiendo. Editar cambia el texto entero y avisa a quien se mencione de nuevo: sería
  otra forma de publicar. El central también lo rechaza.
- **N2. Al salir de Nexo se para el vídeo.** Uno de YouTube o de Twitch en marcha seguiría sonando en la sección escondida. Al volver, la publicación sale otra
  vez con su miniatura.

## 15. Twitch (T1 a T4, `chatty.cjs`)

- **T1. Un fallo no es «no hay cuentas».** Si no se puede leer la lista de cuentas, se queda la última que se leyó y `#chatty-status` lo dice. Si no se ha leído nunca,
  la tabla dice que no se pudieron leer. «Ninguna cuenta conectada» sale solo cuando el central contesta que no hay ninguna.
- **T2. Una vuelta cada 15 segundos.** Canales, cuentas, presentes y coincidencias se piden con el refresco del panel, y no hay otro temporizador.
- **T3. La autorización de Twitch se da fuera.** Quien la pide se va a la pestaña de Twitch, así que se sigue comprobando con el panel escondido o en otra sección. Al acabar avisa
  y lee una vez lo de Chatty, pero no se queda pidiéndolo.
- **T4. Una primera página de eventos que falla se pide otra vez** en la vuelta siguiente, sin tocar ningún filtro.

## 16. El inventario leído de `players.db` (I1, `inventario.cjs`)

- **I1. Una lectura que falla se repite al medio minuto,** y no a los tres, que es lo que se espera tras una buena.

## 17. Buscar en el chat (Q1 a Q12, `buscar.cjs`)

### Lo que contesta el central

`GET /api/chat/search?q=&channel=&before_id=&limit=` (permiso `chat.use`) contesta `{results: [{id, at, author: {id, name, bot}, channel, excerpt, marks}], has_more}`.

- Salen los mensajes que tienen todas las palabras de `q` en el texto o en el nombre de quien escribió, sin mirar mayúsculas ni tildes, del más nuevo al más viejo. `limit` es 20 si no se dice, y 100 como mucho. La página siguiente se pide con `before_id`, el `id` del último. Sin `channel`, los dos canales; con NexoBot apagado, solo `admins`.
- `at` es un número, en segundos. `excerpt` es el texto en un renglón, entero o un trozo de unas 240 letras con `…` donde se corta. `marks` son tramos `[desde, hasta)` de `excerpt`, contando letras de Unicode: `[...excerpt].slice(desde, hasta)`. Puede venir vacío, si lo que casa es el nombre.
- 400 con `{detail}` si `q` está vacía o pasa de 2000 letras.

El mensaje y lo que tiene alrededor se piden con lo de siempre: `/api/chat/messages?channel=&before_id=<id + 1>&limit=50` da los que acaban en él, y `after_id=<id>`, los siguientes. Los dos llegan de más viejo a más nuevo, y su `has_more` dice si quedan más por ese lado.

### La pantalla

- **Q1. El buscador.** `#chat-search` (`type="search"`, «Buscar en el chat» para el lector de pantalla) está en la vista Chat, siempre a la vista en el escritorio. En el móvil puede estar detrás de `#chat-search-open`, un botón con el mismo nombre que lo abre y le da el foco.
- **Q2. Buscar.** Un cuarto de segundo después de la última tecla, o al momento con Intro, pide `/api/chat/search?q=…&limit=20`, sin `channel`: busca en las dos pestañas a la vez. Vale lo último que se ha escrito: una respuesta que llega tarde no pisa a otra más nueva. Vacío o solo con espacios no pide nada.
- **Q3. Los resultados.** Mientras hay algo escrito, `#chat-results` está en el sitio del historial. Cada uno es `button[data-chat-result="<id>"]`, en el orden en que llegan, con quién lo escribió, la fecha y la hora en un `<time>`, el trozo con cada tramo de `marks` en un `<mark>` y, si NexoBot está activado, en qué
  pestaña está. Un emoji delante no desplaza las marcas. Mientras se ven, ninguna pestaña está elegida (`aria-selected="false"`): los resultados son de las dos.
- **Q4. Cuántos hay.** `#chat-search-status` (`role="status"`) dice «Buscando…», «1 mensaje», «7 mensajes», «Más de 20 mensajes» si `has_more`, o «Ningún mensaje con «lo buscado».». Si falla, el error y `#chat-search-retry`, «Reintentar», donde se estaba mirando: arriba o, si lo que falla es «Ver más antiguos», al final de la lista, que se queda como estaba. `#chat-results-more`, «Ver más antiguos», sale solo si quedan: los añade debajo sin mover lo que se está viendo.
- **Q5. Abrir uno.** Pulsarlo lleva a su sitio en la conversación: la pestaña de su canal, los 50 mensajes que acaban en él y los 50 siguientes, con ese a la vista, señalado y con el foco. Cada fila del chat lleva `data-message="<id>"`; la que se ha abierto, también `data-found`. Las filas solo enseñan la hora, así que
  entre dos mensajes de días distintos, y antes del primero, hay un `[data-chat-day="2026-12-20"]` con el día («Hoy», «Ayer» o la fecha), también en el chat de siempre. Es uno por día, aunque lleguen más mensajes por arriba o por abajo.
- **Q6. Mirando un mensaje antiguo.** Si por debajo quedan más, lo que se ve no es lo último: los mensajes que llegan no se mezclan, nada se marca como leído y los contadores de sin leer siguen al día. «Cargar mensajes anteriores» funciona como siempre, y abajo `#chat-newer`, «Ver los siguientes», trae los 50 que siguen. `#chat-latest`, «Ir a lo
  último», vuelve al chat de siempre, sin pedir otra vez lo que ya está si no falta nada por debajo; enviar un mensaje, también. Cuando ya no queda ninguno por debajo, los nuevos van llegando, pero no se marcan como leídos hasta que se llega abajo del todo: antes no se han visto.
- **Q7. Volver.** Con un mensaje abierto, `#chat-results-back`, «Volver a los resultados», enseña la lista donde estaba, con el foco en el que se abrió, sin pedirla otra vez.
- **Q8. Cerrar.** Esc en el buscador, su botón de borrar (`#chat-search-clear`) o dejarlo vacío cierran la búsqueda. Desde los resultados vuelve el chat donde estaba; con un mensaje abierto, se sigue viendo ese. Pulsar una pestaña del chat también la cierra y enseña ese canal, por lo último. Lo que hubiera a medio escribir sigue ahí.
- **Q9. Desde la cabecera.** La búsqueda de arriba tiene un grupo «Chat», el último. Con dos letras o más pide `/api/chat/search?q=…&limit=20` un cuarto de segundo después de la última tecla; mientras, `#search-note` dice «Buscando en el chat…». Salen los cinco primeros: el trozo y, al lado, quién, cuándo y, si NexoBot está activado, en qué pestaña. Elegir uno lo abre como en Q5,
  y «Volver a los resultados» enseña los veinte. Si hay más de cinco, «Ver más» lleva al chat con ellos ya puestos, sin pedirlos otra vez y sin abrir el teclado del móvil. Los demás grupos no esperan al chat. Si falla, salen igual, y la nota dice «No se ha podido buscar en el chat.».
- **Q10. A quién.** Sin permiso de chat, o en el panel local, no hay buscador ni grupo «Chat», y no sale ninguna petición.
- **Q11. Textos ajenos.** Un mensaje o un nombre con `<img onerror>` sale como texto en los dos sitios.
- **Q12. Móvil.** A 360 × 640 caben el buscador, los resultados y el mensaje abierto sin barra horizontal; lo que se toca mide 44 px o más, y la letra del buscador, 16 px o más: con menos, el iPhone amplía la página. Escribiendo
  con un mensaje antiguo abierto y el teclado del móvil fuera (390 × 400), `#chat-scroll` mide 100 px o más.

## 18. Nombres que ha usado un jugador (U1 a U7, `nombres.cjs`)

### Lo que contesta el central

`GET /api/servers/{id}/players/{steam64}/names` (permiso `players.view`, o el propio Steam64) contesta `{steam64, names: [{name, seen: [{source, now, since, last}]}], steam_read_at}`.

- Un nombre, una entrada: primero los de ahora y después hacia atrás. `seen` lleva una fila por sitio, en este orden: `dayz`, `steam` y `cftools`. `now` dice si es su nombre actual ahí; `since`, desde cuándo lo tiene; `last`, hasta cuándo se le vio con él. Si lo ha usado varias veces, las dos son de la última. Son horas ISO o `null` si no se sabe.
- Steam da los diez últimos cambios, con su hora. De los demás solo se sabe cuándo los vio el panel por última vez, así que no traen `since`.
- `steam_read_at` es de cuándo es lo de Steam: `null` si no ha contestado. Puede tardar unos segundos, lo que tarde Steam.

### La pantalla

- **U1. Dónde y cómo.** En la ficha de un jugador, también si no está en la última foto, `#player-names` lleva el título «Nombres» y una fila `[data-used-name]` por nombre, en el orden en que llegan: el nombre y, por cada sitio, «DayZ», «Steam» o «CFTools» y cuándo. Si es el de ahora, «ahora», o «ahora, desde el 19 may 2024» si hay `since`. Si no, «del 5 jun 2015
  al 8 may 2019»; con solo `last`, «última vez el 20 dic 2026», que es cuando se le vio; con solo `since`, «desde el 5 jun 2015»; sin fechas, solo el sitio.
- **U2. Una petición por ficha.** Se pide al abrirla, y el refresco no la repite. Lo demás de la ficha no la espera. Mientras llega, «Buscando nombres…»; si falla, «No se han podido cargar los nombres.» y `#player-names-retry`, «Reintentar».
- **U3. Los de CFTools.** Cuando llegan sus estadísticas, los `names` que no estuvieran se añaden al final con «CFTools» y sin fecha, y los que ya estaban llevan también «CFTools». «Alias» deja de salir en las estadísticas.
- **U4. Muchos.** A la vista, los seis primeros. `#player-names-more`, «Ver los 14 nombres», enseña todos y pasa a «Ver menos». El refresco no lo cierra.
- **U5. Lo que falta.** Si se le conoce un nombre o ninguno, debajo dice «No se le conocen otros nombres.». Con `steam_read_at` a `null`, «Steam no ha contestado: pueden faltar nombres.».
- **U6. El panel local** no pide nada: su ficha sigue con «Nombres registrados».
- **U7. Nombres ajenos.** Uno con `<img onerror>` sale como texto, y uno de 64 letras seguidas cabe a 360 px sin barra horizontal.

## 19. Buscar en Eventos (E1 a E6, `eventos.cjs`)

El central busca lo escrito en el nombre, el Steam64 y la descripción, sin mirar mayúsculas de ningún alfabeto. A los jugadores los encuentra también si su nombre lleva tildes y se ha escrito sin ellas: `capitan`, a «CAPITÁN».

- **E1. Lo encontrado.** `#events-search` pide `server-events?q=…` con lo escrito tal cual. En cada fila, el jugador y la descripción llevan en un `<mark>` lo que coincide, aunque allí tenga otras mayúsculas o tildes.
- **E2. Signos y textos ajenos.** `(2)`, `.*` o `[\` se marcan tal cual, y un nombre con `<img onerror>` sale como texto.

El central filtra también por zona: `x`, `z` y `radius`, los tres juntos y en metros, dejan los eventos de ese círculo del mapa. Los que no llevan posición no salen.

- **E3. Cerca de un punto.** En «Filtros» hay dos campos: `#events-near` (coordenadas, texto) y `#events-radius` (metros; 200 de entrada). El primero entiende
  lo mismo que «Ir a coordenadas» del mapa: `1234, 5678`, `1234 / 5678`, `X 1234 · Z 5678` o `<1234.5, 5678.1, 300.2>`. Se filtra al escribir o pegar, como en
  el buscador, sin tener que confirmar, y borrar las coordenadas quita la zona. La petición lleva `x`, `z` y `radius` con los demás filtros, también al contar,
  al cargar más y en el sondeo, y `#events-total` dice dónde: «12 eventos a menos de 200 m de 1234, 5678»; mientras cuenta, «Contando eventos a menos de 200 m
  de 1234, 5678…». Si no hay ninguno, la tabla recuerda que los que no llevan posición no salen.
- **E4. Desde una fila.** Junto a cada posición, un botón `.event-near`, «Solo cerca de aquí», pone ahí las coordenadas de ese evento, con el radio que haya, y
  filtra. Un radio que no vale vuelve a 200: en el móvil los filtros están plegados y el error no se vería. Sale también con una zona ya puesta: pasa a la
  nueva. No es un paso de «Volver».
- **E5. Lo que no vale.** Con unas coordenadas que no se entienden, o con coordenadas y un radio vacío, cero o negativo, no se pide nada: `#events-total` dice
  «Revisa los filtros» y la tabla, qué hay que escribir. Eso, al confirmar (Intro o salir del campo): a medio escribir, la lista sigue como estaba. Buscar texto
  con una fecha a medias también lo dice. El radio solo, sin coordenadas, no filtra, sea el que sea.
- **E6. Es un filtro más.** Cuenta como uno en «Filtros · 1 activo». «Limpiar filtros» vacía las coordenadas y vuelve a 200 m; sin nada puesto, y con los 200 de
  entrada, sigue desactivado. «Copiar enlace» lleva los tres datos y abrirlo pone los dos campos. Si en el enlace falta uno o no vale, no se pone la zona, y el
  resto sí. Las coordenadas van a 10 cm.

## 20. Volver atrás (B1 a B12, `atras.cjs`)

Un **paso** es cada cosa que cambia lo que se está mirando: otra sección, otro servidor, una ficha, la historia de un jugador en el mapa o una ventana.
«Atrás» deshace el último, venga del botón o el gesto del móvil, del navegador (`history.back()`) o de `#go-back`. Un paso es una entrada del historial
del navegador, ni más ni menos, aunque una sola pulsación cambie el servidor y la sección.

No son pasos: los filtros, el orden, las páginas, las pestañas de dentro de una sección o de una ficha, la búsqueda del chat, cambiar entre terreno y mapa de
calor, la lista de servidores del móvil, el menú de un jugador en el mapa y los avisos. Pulsar la sección en la que ya se está, tampoco.

- **B1. Secciones.** De Jugadores a Mapa y a Eventos, atrás dos veces pasa por Mapa y acaba en Jugadores. Da igual cómo se llegara: pestañas, barra del
  móvil, «Más», teclado, búsqueda de arriba o un enlace de dentro del panel. Pasar otra vez por la misma también cuenta: de Jugadores a Mapa y de nuevo a
  Jugadores, atrás va a Mapa. Solo deshacen, en vez de añadir, los botones que ya dicen «Volver» (`#detail-back`, `#event-return`, `#social-back`).
- **B2. Servidores.** Cambiar de servidor es un paso: atrás vuelve al de antes, en la sección en la que se estaba. Ir a otro y volver con la lista son dos.
- **B3. Donde estaba.** Al volver a una sección, la página queda a la altura a la que se dejó, con sus filtros y su orden, y el foco vuelve a lo que se
  pulsó si sigue ahí.
- **B4. Fichas.** Las de jugador y grupo (`#detail`), incidencia (`#incident-detail`) y tarea (`#task-detail`). Abrir una es un paso y atrás la cierra. De una
  a otra dentro de `#detail`, atrás vuelve a la anterior, igual que `#detail-back`. Si desde una ficha se va a otro sitio (el mapa, sus eventos, su
  historia), atrás vuelve a la sección en la que se estaba, con esa ficha abierta.
- **B5. Ventanas.** Las demás: «Más», la búsqueda del móvil, Salud, las de confirmar o editar, las sesiones, los avisos, los atajos, el visor de fotos y las de
  Nexo. Atrás cierra la de encima y hace lo mismo que Esc. Si desde una se va a otro sitio, atrás no la vuelve a abrir: elegir Mapa en «Más» estando en
  Jugadores y volver deja en Jugadores, sin «Más». La que espera una respuesta no se abre si entretanto se ha abierto otra o se ha cambiado de servidor.
- **B6. Nunca un atrás que no haga nada.** Cerrar con la X, con Esc, pulsando fuera, al guardar o porque la ficha ya no existe deshace también su paso. Cerrar
  con la X una ficha a la que se llegó pasando por otras dos deshace las tres.
- **B7. La historia en el mapa.** Entrar es un paso, y comparar con otro jugador, otro. Atrás desde la historia vuelve a donde se abrió: a la ficha, si fue desde
  ella. `#history-exit` sigue dejando el mapa a la vista, y el siguiente atrás va a lo que había antes de la historia.
- **B8. Nexo.** Por dentro sigue como estaba, con `#social-back`. Desde su primera página, atrás va a la sección anterior.
- **B9. El principio.** Recién abierto, el panel no añade entradas: atrás sale de la web, como en cualquier otra. Con la página recargada a medias, atrás sigue
  yendo a la sección y al servidor anteriores; las fichas no hace falta que se abran. El navegador guarda un número limitado de entradas (50 en Chrome): al
  llegar a la más antigua que queda, `#go-back` se apaga y lo que se haga después sigue contando.
- **B10. Lo que ya no está.** Si lo anterior ya no se puede abrir (una ficha o un servidor que no existe, un permiso que se ha quitado), se salta y se va al
  paso de antes. El refresco no añade ni quita pasos, y «Saltar al contenido» tampoco.
- **B11. La flecha.** `#go-back` está en el móvil (850 px o menos), siempre en el mismo sitio y a la vista aunque la página esté bajada, sin tapar nada; mide 44 px
  o más. Sin pasos que deshacer está desactivada (`disabled`). Su nombre dice a dónde lleva: «Volver a Jugadores», «Volver a NEXO 2» si cambia el
  servidor. En el escritorio no sale: ahí está la del navegador.
- **B12. Enlaces.** Los enlaces a un jugador, a Eventos y a Nexo se abren como siempre y no cambian de forma. Con el de un jugador, atrás cierra la ficha y
  deja Jugadores. Lo que se guarda en el historial del navegador son identificadores: ni nombres ni nada escrito por el usuario.

## 21. Buscar y filtrar sin esperar (R1 a R8, `rapido.cjs`; R9 a R11, `mapa-eventos.cjs`)

- **R1.** Con todas las secciones ya vistas y las listas llenas (1.857 jugadores, 1.214 baneos), un cambio pequeño no vuelve a dar estilo a la página: mover el foco a un
  buscador, esconder un aviso o escribir una letra en `#global-search` recalculan 300 elementos como mucho, en móvil y en escritorio. Se cuenta en la traza de Chromium
  (`UpdateLayoutTree`, `elementCount`): no depende de lo rápido que vaya el equipo.
- **R2.** Jugadores, los baneos de CFTools, los bans de BattlEye (por GUID y por IP) y la lista de jugadores del mapa se pintan por tandas: 60 filas de entrada y, al
  acercarse al final, 200 más cada vez, hasta la última. Los recuentos dicen el total, no lo pintado. Las filas de las tandas siguientes hacen lo mismo que las primeras.
- **R3.** Un refresco con la misma búsqueda conserva las filas ya pintadas, la altura y el foco. Cambiar la búsqueda o un filtro vuelve a la primera tanda.
- **R4.** El jugador señalado en el mapa está en la lista, y marcado, aunque le toque más abajo de la primera tanda.
- **R5.** En Eventos, los resultados se ven sin esperar al total. La página se pide con `count=0`; si la respuesta trae `matched: null`, `#events-total` dice «Contando
  eventos…», `#events-loaded`, «Mostrando 100», y el total se pide aparte: los mismos filtros, `limit=0` y `until` con la hora del primer resultado. Al llegar, «N eventos» y
  «Mostrando 100 de N». Si `matched` ya viene, no hay segunda petición.
- **R6.** «Cargar más» no vuelve a pedir el total. Si el total falla, `#events-total` dice «Más de 100 eventos», los resultados siguen ahí y no sale ningún error. Al llegar
  al final sin saberlo, el total es lo cargado. Los eventos nuevos que trae el sondeo suman al total cuando se sabe.
- **R7.** Al buscar otra cosa se cortan la página y el recuento de la búsqueda anterior, y lo que lleguen a contestar no se ve.
- **R8.** Los baneos de CFTools se buscan sin mirar mayúsculas ni tildes, por nombre, Steam64, identificador de CFTools y motivo.
- **R9.** El mapa recibe hasta 5.000 eventos y pinta en `#event-list` los que tocan: los 60 más nuevos de los tipos marcados en `#event-filters` y, al acercarse al final de la
  lista, 200 más cada vez, hasta el último. Quitar un tipo saca los suyos y completa la lista con los siguientes; volver a ponerlo los devuelve a su sitio, del más nuevo al más
  viejo. Las dos cosas llevan la lista arriba. Los números de los botones son los del servidor, no los pintados. Quitar o poner un tipo recalcula el estilo de 1.000 elementos
  como mucho, y un refresco con un evento nuevo, de 300 (se cuentan como en R1).
- **R10.** Un refresco pone arriba los eventos nuevos y no repite ninguno. A quien está leyendo más abajo no se le mueve la fila, aunque entren más de 60. El foco de un botón de
  la lista sigue donde estaba.
- **R11.** El evento señalado en el mapa sigue en la lista, marcado (`located` y `aria-current`), después de un refresco con más de 60 nuevos y después de quitar su tipo y volver a
  ponerlo. Solo hay uno marcado. Cambiar de servidor vacía la lista y no deja ninguno del anterior.
