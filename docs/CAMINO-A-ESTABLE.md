# Camino a la 2.0.0 estable

Lista viva de lo que falta para publicar la 2.0 como versión estable y no como alpha. El plan es desplegar la
última alpha en un servidor real una o dos semanas e ir tachando esta lista. Si en ese tiempo no aparece nada
grave, se publica la 2.0.0.

Un punto solo se tacha con evidencia: qué se comprobó, cómo y en qué versión. Lo que solo cubren los tests no
cuenta como probado en real.

## 1. Probado contra los servicios reales

- [x] **CFTools, lista maestra de baneos.** La tarjeta de Bans muestra baneos reales. (Alpha.33, 27-12: sale la
      lista entera, sin avisos. El 500 que daba antes no era un fallo de CFTools: el panel usaba mal el
      identificador, y se arregló en la alpha.16.)
- [x] **CFTools, nombres en whitelist y prioridad.** Tras unas horas con jugadores conectados, las entradas de
      jugadores que han jugado muestran su nombre en vez del identificador. (Alpha.33, 27-12: todas las de
      jugadores que el panel ha visto en sus servidores.)
- [x] **Steam, nombre y foto.** El central pide perfiles reales: la ficha, Accesos y Sesiones enseñan nombre y
      avatar. (Alpha.33, 27-12: todos los conectados que el panel reconoce, y todas las filas de Accesos y
      Sesiones. Los 429 de Steam no quedan en el log: se miró que no hubiera jugadores sin perfil.)
- [x] **Inventario, lista de mods desde la línea de comandos.** Con un `DayZServer_x64` normal arrancado con
      `-mod`, el agente informa `mods_source: process` y los objetos de esos mods salen con tamaño. (Alpha.33,
      27-12: en tres servidores, con un jugador conectado en cada uno.)
- [ ] **Inventario, vuelta a la foto del mod.** Con `players.db` ilegible o sin `server_dir`, el panel enseña la
      foto que manda el mod. Hoy solo lo cubren los tests.
- [x] **Inventario desde `players.db` con un jugador real.** Alpha.6: 14 objetos con su ranura, contenido y
      tamaño; `saved_at` cambió con dos guardados reales del servidor.
- [ ] **Chatty contra Twitch.** Seguir un canal real: llegan chat y eventos, la lista de presentes se llena, la
      descarga de logs funciona y la alerta salta con una coincidencia de nick preparada a propósito. (Alpha.33,
      27-12: chat, eventos y presentes, bien, y las alertas saltaron con coincidencias reales. Falta la descarga.)

## 2. Despliegue y actualización

- [x] **Actualizar desde la 1.1.1.** Un panel 1.1.1 con sus datos (cuentas, permisos, historial) pasa a la 2.0
      sin perder nada y sin pasos a mano que no estén en `docs/INSTALAR-2.0.md`. (Alpha.31, 26-12: desde la 1.0.0 y la
      1.1.1 se conserva todo, y se puede volver atrás. La 1.1.1, desde su código y no desde su zip.)
- [ ] **Central con varios agentes durante días.** Al menos dos agentes en máquinas distintas, una semana sin
      reinicios a mano: reconexiones, cortes de red y reinicios del servidor DayZ. (En marcha con la alpha.33
      desde el 26-12.)
- [x] **`world_size` en cada agente.** Las posiciones del mapa cuadran en todos los servidores. (Alpha.33, 27-12:
      Chernarus y La Luna miden lo que dice su terreno, y en Namalsk los jugadores caen en tierra.)
- [x] **Instaladores.** `install-windows.ps1` e `install-agent.ps1` en una máquina limpia, siguiendo solo la
      guía. (27-12, con el zip de la alpha.33: dos lectores que no conocían el panel siguieron la guía cada uno en
      un Windows Server 2025 recién creado, y los dos acabaron con el central y su agente en marcha. Lo que el CI
      repite en cada cambio: los dos instaladores desde cero, con el ejecutable del zip, y las órdenes de la guía.)

## 3. Calidad del código

- [x] **CI.** `.github/workflows/tests.yml` pasa la suite completa y comprueba la sintaxis del front en cada push
      y PR.
- [x] **Test intermitente.** `tests/test_central_inventory.py`, el caso que falló una vez con `KeyError:
      'pending'`: no era un fallo del panel. La prueba dependía de los tiempos con la CPU cargada; arreglada
      en `688b22e`.
- [x] **Avisos menores del inventario.** Los 4 que dejó la revisión en el catálogo y el vigía de `saved_at`
      (carreras entre hilos y un literal duplicado), listados en la PR #8. Arreglados en la PR #103.
- [ ] **Revisión de lo que llegue después de la alpha.7.** Cada cambio nuevo pasa por su revisión antes de la
      estable; nada entra en la 2.0.0 sin haber estado en una alpha.

## Cuando todo esté tachado

1. Subir la versión a `2.0.0` en `pyproject.toml`.
2. Notas de la release con lo que cambia frente a la 1.1.1 y cómo actualizar.
3. Publicarla como estable (Latest), con el OK del dueño.
