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
- **R2. Al volver, refresca.** Cuando la pestaña vuelve a verse (`visibilitychange`) o vuelve la red (`online`), pide `/state` en menos de 1 s, y `/map` si el mapa está
  abierto.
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
  que lo que hay, no se repinta nada.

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

Datos: `GET /api/servers/{id}/players/{steam64}/history?since=&until=` (permiso `map.view`; horas en epoch, segundos):

```
{"server_id", "steam64", "name", "retention_days", "since", "until", "track_since", "truncated",
 "sessions": [{"start", "end" (null = sigue dentro), "start_known", "end_known", "kills", "deaths"}],   la más nueva primero, siempre todas
 "track": [[t, x, z]],                                                                            en orden de tiempo, solo la ventana pedida
 "events": [{"t", "kind", "category", "role": "self"|"killer", "important", "text", "pos": [x, z]|null, "other"?: {"steam64", "name"}, "group"?: {"id", "name"}, "incident_id"?}]}
```

Sin `since` ni `until` devuelve la última sesión.

- **H1. Al pulsar un jugador en el mapa** sale `#player-menu` junto a él, con su nombre y dos botones: `[data-player-action="card"]` «Ver ficha» y `[data-player-action="history"]` «Ver historia». Se cierra con
  Escape (el foco vuelve al marcador), al pulsar fuera y al elegir. Sin Steam64 no hay menú: sale la etiqueta, como hoy. Si la cuenta no puede abrir fichas, solo «Ver
  historia». Las banderas siguen abriendo su grupo directamente.
- **H2. También desde la ficha** del jugador, con un botón `[data-player-action="history"]` que lleva al mapa, solo con `map.view`.
- **H3. Modo historia.** `#map-history` sustituye al lateral de eventos y jugadores. Lleva el nombre del jugador, `#history-exit` para salir (también con Escape) y la lista `#history-sessions`: un botón por
  sesión con su fecha, horas, duración, bajas y muertes, y «En curso» si `end` es `null`. Con `start_known` o `end_known` en `false`, la hora va marcada como aproximada. La primera sale
  elegida (`aria-current="true"`). Arriba, `[data-session="all"]` «Todas» enseña los días guardados de golpe.
- **H4. Elegir una sesión** pide su ventana (`since=start&until=end`, sin `until` si sigue abierta) y enseña su recorrido y sus eventos. «Todas» pide desde el principio de la sesión más vieja. Si se eligen
  dos seguidas, manda la última, conteste cuando conteste.
- **H5. Recorrido.** Se dibuja en `<canvas id="history-route">`, encima del terreno y debajo de los marcadores, y sigue al mapa al mover y acercar. Entre dos puntos con más de 10 minutos de hueco no hay línea. Se
  distinguen el principio y el final. Al elegir una sesión, el mapa encuadra su recorrido.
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

La parte 3 sigue valiendo, salvo la casilla de H6, que cambia en P26.

- **P19. El recorrido no inventa caminos.** Además de en los huecos de H5, la línea se corta entre el último punto antes de una muerte del jugador (`category: "death"`, `role: "self"`) y el primero de después, y entre dos puntos seguidos que pidan
  ir a más de 100 m/s (reaparece, o un administrador lo mueve). Mientras tanto el cursor se queda en la última posición conocida, como en un hueco.
- **P20. La ficha siempre se ve.** Con `#player-menu` abierto, abrir cualquier ficha (una bandera con el teclado, un resultado de la búsqueda) cierra el menú y enseña la ficha entera.
- **P21. Sesiones al día.** Cada respuesta de la ruta repinta `#history-sessions`, y sigue elegida la misma sesión (la de igual `start`) aunque haya cambiado de sitio. En modo historia, «Actualizar» (`#refresh`) vuelve a pedir lo que se está viendo: mientras
  llega se sigue viendo lo anterior, y al llegar no se mueven la cámara, el cursor de tiempo ni el evento elegido. Si falla, queda lo anterior y se avisa en `#history-status`.
- **P22. La historia no depende de `/map`.** Si `/map` falla, antes o durante, se ven el recorrido, las marcas y el cursor, y se puede mover y acercar: el tamaño del mundo también viene en `world_size` de `GET /api/servers`. El terreno que ya se veía no se borra
  mientras se sigue en el modo historia.
- **P23. Encuadre.** Al abrir una sesión caben en el mapa el recorrido y todos sus eventos importantes con posición. Al elegir un evento, el mapa lo centra y no se acerca más de 4 aumentos (`400 %`); si ya estaba más cerca, se queda como estaba.
- **P24. Se lee en claro y en oscuro.** En «Todas», los tramos de fondo tienen al menos 2:1 de contraste con el mapa y el tramo elegido 3:1, en los dos temas. Al elegir un evento o mover el tiempo, lo ya andado se ve más fuerte que lo que queda por andar;
  recién abierta la sesión, todo igual.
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

## 8. Comparar dos jugadores en el mapa (C1 a C25, `comparar.cjs`)

Se monta encima del modo historia: las partes 3 y 6 siguen valiendo con un solo jugador. Va igual de suave que con uno (`historia_peso.cjs`).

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
- **C12. Actualizar.** `#refresh` vuelve a pedir a los dos sin mover la cámara, el tiempo ni el evento elegido.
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
- **Panel local.** Sin central no hay nada de esto: ni los botones «Comparar» ni el de la historia.

Las cuentas las prueba aparte `tests/test_compare_static.py`:

- `mergeHistoryEvents(a, b)` recibe `{ steam, events }` de cada uno y devuelve la lista de C6 y C7: copias de los eventos con `who`, un array de Steam64 (uno, o los dos en el orden víctima, autor). Ordenada por `t`; con la
  misma hora, primero los de `a`, y cada uno en el orden en que venía. La muerte compartida conserva los datos de la víctima y, en `killerPos`, la posición del autor (`null` si no venía). No cambia lo que recibe.
- `comparisonSession(a, b)` recibe las dos listas de sesiones (la más nueva primero) y devuelve la de C3, o `null` si no hay ninguna. `end: null` cuenta como abierta. Tocarse solo en un extremo no es coincidir.

## 9. Coordenadas del mapa y zonas de botín (Z1 a Z5, `zonas.cjs`)

- **Z1. Coordenadas.** `#map-coords` dice «X 1234 · Z 5678» del punto que está bajo el puntero, también al arrastrar; al salir del mapa queda el último, y antes de señalar nada, «X — · Z —». `#map-copy-coordinates`, y Ctrl+C con el foco en el mapa,
  copian «1234, 5678». `#map-coordinate-input` y `#map-coordinate-go` llevan a un punto y lo marcan. Valen «1234, 5678», «1234 5678», «X 1234 · Z 5678» y lo que escribe el ADM, «pos=<1234, 5678, 13.2>»: el tercer número es la altura. Si no se entiende o cae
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
