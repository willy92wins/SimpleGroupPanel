// Volver atrás: B1 a B12 de CONTRATOS.md (parte 20). Solo se mira lo que ve quien usa el panel: qué sección hay a la vista, qué servidor
// está elegido, qué ventana está abierta, a qué altura está la página y dónde el foco. «Atrás» es history.back() de verdad.
"use strict";
const { bench, copy, ANA, BERTO } = require("./banco.cjs");

const S1 = "nexo-1", S2 = "nexo-2", MARCA = "atras-sigue-en-la-web", GRP = "grp_167104_167104_96732_000001";

// ---- datos de mentira -------------------------------------------------------------------------
// Buscadores y tablas listas para pulsar (lo mismo que espera movil.cjs).
const LISTO = { players: "#players-body .row-link", groups: "#groups-body .row-link", map: ".marker.player", events: "#events-body tr",
  incidents: "#incidents-body [data-focus^='incident:']", tasks: "#task-open-7", social: "#social-list .social-post" };
const TAREA = { id: 7, column: "pendiente", title: "Revisar el reinicio", body: "Confirmar la hora con el equipo.", position: 1, label: "config",
  created_at: 1797890200, created_by: { name: "Ana" }, can_delete: true, can_edit: true, comment_count: 0, attachment_count: 0, attachments: [], assignee: null };
const POST = { id: 1, created_at: 1797890200, author: { display_name: "Ana", handle: "ana", steam64: ANA }, body: "¿Alguien cerca de la costa?",
  like_count: 0, media: [], can_moderate: false, can_delete: true };

// Historia de dos jugadores para el mapa: Ana sigue dentro y Berto no (lo justo para comparar).
const N = 1797930000, NOW = N + 3480;
const tramo = (start, end) => ({ start, end, start_known: true, end_known: end != null, kills: 0, deaths: 0 });
const suceso = (t, texto, pos) => ({ t, kind: "connected", category: "connection", role: "self", important: true, text: texto, pos });
const andando = (from, to, x, z, dx, dz) => { const out = []; for (let t = from, i = 0; t <= to; t += 30, i++) out.push([t, x + dx * i, z + dz * i]); return out; };
const SESIONES = { [ANA]: [tramo(N, null), tramo(N - 20000, N - 14000)], [BERTO]: [tramo(N - 18000, N - 12000)] };
const CAMINOS = { [ANA]: [...andando(N - 20000, N - 14000, 5000, 5000, 10, 0), ...andando(N, NOW, 9000, 9000, 5, 5)], [BERTO]: andando(N - 18000, N - 12000, 6300, 7000, 0, -30) };
const SUCESOS = { [ANA]: [suceso(N - 20000, "se conectó", [5000, 5000]), suceso(N, "se conectó", [9000, 9000])], [BERTO]: [suceso(N - 18000, "se conectó", [6300, 7000])] };
function historia(steam, nombre) {
  return ({ url }) => {
    const q = url.searchParams, sesiones = SESIONES[steam], ultima = sesiones[0];
    const since = q.has("since") ? Number(q.get("since")) : ultima?.start ?? null;
    const until = q.has("until") ? Number(q.get("until")) : ultima ? ultima.end ?? NOW : null;
    const dentro = (t) => since != null && t >= since && t <= until;
    const track = CAMINOS[steam].filter((x) => dentro(x[0])), events = SUCESOS[steam].filter((x) => dentro(x.t));
    const counts = events.reduce((all, e) => { all[e.category] = (all[e.category] || 0) + 1; return all; }, {});
    const open = Boolean(ultima && ultima.end == null);
    const fila = { since, until, open, start: since, end: open ? null : until, played: Math.max(0, until - since), meters: 0, kills: 0, deaths: 0, events: events.length };
    const hay = since != null && until != null && since <= until;
    const pasos = hay ? [{ kind: "place", n: 1, since, until, tags: [], pos: track[0] ? [track[0][1], track[0][2]] : null, place: track.length ? 1 : null,
      base: null, kills: 0, events: events.length, counts }] : [];
    return { server_id: S1, steam64: steam, name: nombre, retention_days: 30, since, until, track_since: CAMINOS[steam][0]?.[0] ?? null, truncated: false,
      sessions: sesiones, track, events, cuts: track.length ? [0] : [], guesses: [], days: hay ? [{ day: "2026-12-22", ...fila }] : [],
      runs: hay ? [{ ...fila, born: true, sessions: 1, death: null }] : [], steps: pasos };
  };
}

// Todo lo que contestan los servidores en estas pruebas: lo grabado en api.json más lo que hace falta para B2, B4, B7, B8 y B12.
function comunes(recorded) {
  const lista = copy(recorded["GET /api/servers"].body);
  lista.servers.find((s) => s.id === S2).name = "NEXO 2";
  const respuestas = { "GET /api/servers": lista };
  // NEXO 2 contesta lo mismo que el primero, cambiando solo su identidad. También sin la parte de «?…», como busca el banco.
  for (const [clave, valor] of Object.entries(recorded)) {
    if (!clave.startsWith("GET /api/servers/" + S1 + "/")) continue;
    const ruta = clave.slice(("GET /api/servers/" + S1).length);
    const cuerpo = ruta.startsWith("/state") ? { ...copy(valor.body), server_id: S2, server_name: "NEXO 2" } : copy(valor.body);
    respuestas["GET /api/servers/" + S2 + ruta] = cuerpo;
    const sinQuery = "GET /api/servers/" + S2 + ruta.split("?")[0];
    if (!(sinQuery in respuestas)) respuestas[sinQuery] = cuerpo;
  }
  for (const ruta of ["identity", "cftools", "inventory"]) {
    const deAna = recorded["GET /api/servers/" + S1 + "/players/" + ANA + "/" + ruta];
    if (deAna) respuestas["GET /api/servers/" + S1 + "/players/" + BERTO + "/" + ruta] = copy(deAna.body);
  }
  return { ...respuestas,
    // En el mapa, Ana y Berto con Steam64, para los marcadores, la lista y la comparación.
    ["GET /api/servers/" + S1 + "/map"]: ({ recorded: mapa }) => ({ ...mapa, players: [
      { uid: "uid-ana", steam64: ANA, name: "Dev", x: 5200, z: 6400, event: "connected", age_seconds: 5, online: true, live: true, group_id: GRP },
      { uid: "uid-berto", steam64: BERTO, name: "Berto", x: 8000, z: 9000, event: "connected", age_seconds: 5, online: true, live: true, group_id: null },
    ] }),
    ["GET /api/servers/" + S1 + "/tasks"]: { ...recorded["GET /api/servers/" + S1 + "/tasks"].body, tasks: [TAREA] },
    ["GET /api/servers/" + S1 + "/tasks/7"]: { task: TAREA, comments: [] },
    "GET /api/social/me": { ...recorded["GET /api/social/me"].body, steam64: ANA, handle: "ana", display_name: "Ana", can_act_as_official: false, can_participate: true, participate_reason: "" },
    "GET /api/social/feed": { posts: [POST], next_cursor: null },
    "GET /api/social/posts/1": POST,
    "GET /api/social/posts/1/comments": { comments: [], next_cursor: null },
    ["GET /api/servers/" + S1 + "/players/" + ANA + "/history"]: historia(ANA, "Dev"),
    ["GET /api/servers/" + S1 + "/players/" + BERTO + "/history"]: historia(BERTO, "Berto"),
    ["GET /api/servers/" + S1 + "/group-history"]: { items: [], next_before: null },
  };
}

// ---- lo que se mira ---------------------------------------------------------------------------
// Una foto de lo que ve quien usa el panel. Ni cómo está hecho por dentro ni history.state.
const mirar = (page) => page.evaluate((marca) => {
  const vista = [...document.querySelectorAll("section.view")].find((n) => !n.hidden);
  const abiertas = [...document.querySelectorAll("dialog[open]")];
  const historia = document.querySelector("#map-history");
  return { vivo: window.__marca === marca, url: location.href, vista: vista ? vista.id.replace(/^tab-/, "") : "",
    servidor: document.querySelector("#server-select")?.value || "", ventanas: abiertas.map((d) => d.id).join(","),
    historia: !historia || historia.hidden ? "" : historia.hasAttribute("data-comparing") ? "comparando" : "sola",
    alto: Math.round(scrollY), foco: document.activeElement?.id || document.activeElement?.tagName || "" };
}, MARCA).catch(() => null);
// Pulsa «atrás» en la página. Si el panel se va de la web a mitad, el evaluate puede quedarse sin contestar: da igual.
const darAtras = (page, veces = 1) => page.evaluate((n) => { for (let i = 0; i < n; i++) history.back(); }, veces).catch(() => {});
const marcar = (page) => page.evaluate((marca) => { window.__marca = marca; }, MARCA);
const listo = (page, id) => page.locator(LISTO[id]).first().waitFor({ state: "attached" });
// El panel cargado del todo, también después de recargar o de volver a él desde otra página.
const enMarcha = (page) => page.waitForFunction(() => document.body.dataset.ready !== "0" && document.querySelector("[role=tab][id^=nav-]"));
async function abrir(open, opciones = {}) {
  const p = await open(opciones);
  p.reloj = Boolean(opciones.clock); // Con el reloj del banco parado hay que dejarlo correr mientras se espera.
  await marcar(p.page);
  return p;
}
function visto(a) {
  if (!a) return "la página no contesta";
  const partes = [a.vista ? "sección " + a.vista : "ninguna sección", "servidor " + (a.servidor || "—")];
  if (a.ventanas) partes.push("ventanas abiertas: " + a.ventanas);
  if (a.historia) partes.push("la historia en el mapa " + (a.historia === "comparando" ? "comparando" : "a la vista"));
  partes.push("altura " + a.alto, "foco en " + (a.foco || "nada"));
  return partes.join(", ");
}
function cumple(a, esperado) {
  return Object.entries(esperado).every(([k, v]) => typeof v === "function" ? v(a[k]) : v === true ? Boolean(a[k]) : v === false ? !a[k] : a[k] === v);
}
const sinFoco = (a) => JSON.stringify({ ...a, foco: "" });
// Tras un atrás que se ha ido de la web, la página ya no es el panel: lo que quede de la parte no se puede comprobar.
const viva = (a) => Boolean(a && a.vivo);

// Da a atrás (las veces que haga falta, seguidas) y espera a que cambie lo que se ve y se cumpla lo esperado. Nunca espera a ojo.
async function volver(p, check, texto, esperado, veces = 1) {
  const antes = await mirar(p.page);
  await darAtras(p.page, veces);
  let a = null;
  await p.until(async () => {
    if (p.reloj) await p.page.clock.runFor(50);
    a = await mirar(p.page);
    return Boolean(a) && (!a.vivo || (sinFoco(a) !== sinFoco(antes) && cumple(a, esperado)));
  }, 5000);
  a = (await mirar(p.page)) || a;
  const quieto = Boolean(a && antes && sinFoco(a) === sinFoco(antes));
  const mal = a && !a.vivo ? "atrás ha salido de la web" : quieto ? "atrás no ha cambiado nada; se ve " + visto(a) : "se ve " + visto(a);
  check(Boolean(a) && a.vivo && cumple(a, esperado), texto + ": " + mal);
  return a;
}
// Espera a que algo de la foto sea cierto (para el foco o el orden de dos cosas que pasan a la vez).
async function esperar(p, prueba, ms = 3000) {
  let ok = false;
  await p.until(async () => { if (p.reloj) await p.page.clock.runFor(50); ok = await prueba(await mirar(p.page)); return ok; }, ms);
  return ok;
}
// Abre la ficha de un jugador desde su marcador en el mapa: marcador → menú → «Ver ficha».
async function fichaDelMapa(page, nombre = "Dev") {
  const marcador = page.locator('.marker.player[aria-label^="' + nombre + ' "]').first();
  await marcador.waitFor({ state: "visible" });
  const caja = await marcador.boundingBox();
  await page.mouse.click(caja.x + caja.width / 2, caja.y + caja.height / 2);
  await page.locator("#player-menu [data-player-action=card]").click();
  await page.waitForSelector("#detail[open]");
}
const nombreDe = (page, selector) => page.locator(selector).evaluate((n) => (n.getAttribute("aria-label") || n.textContent || "").replace(/\s+/g, " ").trim());

bench("ATRÁS", async ({ open, check, part, recorded }) => {
  // B1. Secciones: cada una es un paso, venga de donde venga; dos atrás seguidos deshacen dos pasos.
  await part("B1 · escritorio", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("map"); await listo(page, "map");
      await p.tab("events"); await listo(page, "events");
      if (!viva(await volver(p, check, "B1: de Eventos, un atrás vuelve a Mapa", { vista: "map", ventanas: "", servidor: S1 }))) return;
      if (!viva(await volver(p, check, "B1: de Mapa, otro atrás vuelve a Jugadores", { vista: "players", ventanas: "", servidor: S1 }))) return;
      // Dos history.back() seguidos, sin esperar entre uno y otro.
      await p.tab("map"); await listo(page, "map");
      await p.tab("events"); await listo(page, "events");
      if (!viva(await volver(p, check, "B1: dos atrás seguidos desde Eventos deshacen Mapa y Eventos y dejan Jugadores", { vista: "players", ventanas: "" }, 2))) return;
      // Con el teclado.
      await page.focus("#nav-map"); await page.keyboard.press("Enter"); await listo(page, "map");
      await page.focus("#nav-events"); await page.keyboard.press("Enter"); await listo(page, "events");
      if (!viva(await volver(p, check, "B1: por teclado, de Eventos atrás vuelve a Mapa", { vista: "map" }))) return;
      if (!viva(await volver(p, check, "B1: por teclado, de Mapa atrás vuelve a Jugadores", { vista: "players" }))) return;
      // Desde un botón de dentro del panel: el de incidencias de la cabecera.
      await page.click("#open-incidents"); await listo(page, "incidents");
      await volver(p, check, "B1: abriendo Incidencias desde la cabecera, atrás vuelve a Jugadores", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  await part("B1 · móvil", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      // Por la barra de abajo, a Mapa.
      await page.tap("#mobile-nav [data-view=map]"); await listo(page, "map");
      // Por «Más», a Eventos: la hoja se cierra al elegir.
      await page.tap("#mobile-more"); await page.waitForSelector("#mobile-sections[open]");
      await page.tap("#mobile-sections [data-view=events]"); await listo(page, "events");
      check(!(await page.locator("#mobile-sections").evaluate((d) => d.open)), "B1 móvil: al elegir Eventos en «Más», la hoja sigue abierta");
      if (!viva(await volver(p, check, "B1 móvil: de Eventos, atrás vuelve a Mapa sin reabrir «Más»", { vista: "map", ventanas: "" }))) return;
      await volver(p, check, "B1 móvil: de Mapa, atrás vuelve a Jugadores", { vista: "players", servidor: S1 });
    } finally { await p.close(); }
  });

  // B2. Servidores: cambiar de servidor es un paso; atrás vuelve al de antes, en la sección en la que se estaba.
  await part("B2", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.selectOption("#server-select", S2);
      await page.waitForFunction((id) => document.querySelector("#server-select").value === id, S2);
      if (!viva(await volver(p, check, "B2: cambiar a NEXO 2 en Jugadores, atrás vuelve a Nexo Chernarus en Jugadores", { vista: "players", servidor: S1, ventanas: "" }))) return;
      await p.tab("events"); await listo(page, "events");
      await page.selectOption("#server-select", S2);
      await page.waitForFunction((id) => document.querySelector("#server-select").value === id, S2);
      await volver(p, check, "B2: cambiar a NEXO 2 en Eventos, atrás vuelve a Nexo Chernarus en Eventos", { vista: "events", servidor: S1, ventanas: "" });
    } finally { await p.close(); }
  });

  // El panel local, sin central: no hay lista de servidores, y atrás deshace igual las secciones y las fichas, también con la flecha.
  await part("B1, B4 y B11 · panel local", async (check) => {
    // Contesta lo mismo que el primer servidor, en sus rutas: /api/state en vez de /api/servers/nexo-1/state.
    const local = { "GET /api/servers": { status: 404, body: {} }, ["GET /api/players/" + ANA + "/card"]: { steam64: ANA, name: "Ana", actions: [], online: true } };
    for (const [clave, valor] of Object.entries(recorded)) {
      if (clave.startsWith("GET /api/servers/" + S1 + "/")) local[clave.replace("/servers/" + S1, "")] = () => copy(valor.body);
    }
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: local });
    const { page } = p;
    try {
      await listo(page, "players");
      check(await page.isDisabled("#go-back"), "B11, panel local: recién abierto, #go-back está encendida");
      await page.tap("#mobile-nav [data-view=map]"); await listo(page, "map");
      await page.tap("#mobile-nav [data-view=players]"); await listo(page, "players");
      await page.locator("#players-body [data-card='" + ANA + "']").first().tap();
      await page.waitForSelector("#detail[open]");
      if (!viva(await volver(p, check, "B4, panel local: atrás cierra la ficha y deja Jugadores", { vista: "players", ventanas: "" }))) return;
      if (!viva(await volver(p, check, "B1, panel local: otro atrás va a Mapa", { vista: "map", ventanas: "" }))) return;
      await page.tap("#go-back");
      const a = await hasta(p, { vista: "players", ventanas: "" });
      check(a.vivo && a.vista === "players", "B11, panel local: la flecha no vuelve a Jugadores; se ve " + visto(a));
      check(await page.isDisabled("#go-back"), "B11, panel local: deshecho todo, #go-back sigue encendida");
    } finally { await p.close(); }
  });

  // B1 y B2. Pasar otra vez por donde ya se ha estado es otro paso: no se junta con el de antes. Si se juntara, atrás se saldría de la web.
  await part("B1 y B2 · volver a pasar por el mismo sitio", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p;
    const ir = async (id) => { await page.tap("#mobile-nav [data-view=" + id + "]"); await listo(page, id); };
    const servidor = async (id) => {
      await page.tap("#server-toggle"); await page.waitForSelector("#server-panel [data-server]");
      await page.tap("#server-panel [data-server='" + id + "']");
      await page.waitForFunction((s) => document.querySelector("#server-select").value === s, id);
    };
    try {
      await listo(page, "players");
      await ir("map"); await ir("players");
      if (!viva(await volver(p, check, "B1: de Jugadores a Mapa y otra vez a Jugadores, atrás va a Mapa", { vista: "map" }))) return;
      if (!viva(await volver(p, check, "B1: y otro atrás, a los Jugadores del principio", { vista: "players" }))) return;
      check(await page.isDisabled("#go-back"), "B1: deshechos los dos pasos, #go-back sigue encendida");
      await ir("map"); await ir("incidents"); await ir("map");
      if (!viva(await volver(p, check, "B1: de Mapa a Incidencias y otra vez a Mapa, atrás va a Incidencias", { vista: "incidents" }))) return;
      if (!viva(await volver(p, check, "B1: y otro atrás, a Mapa", { vista: "map" }))) return;
      if (!viva(await volver(p, check, "B1: y otro más, a Jugadores", { vista: "players" }))) return;
      await servidor(S2); await servidor(S1);
      if (!viva(await volver(p, check, "B2: yendo a NEXO 2 y volviendo con la lista, atrás va a NEXO 2", { vista: "players", servidor: S2 }))) return;
      await volver(p, check, "B2: y otro atrás, al primer servidor", { vista: "players", servidor: S1 });
    } finally { await p.close(); }
  });

  // B3. Donde estaba: al volver a una sección, la página queda a la altura a la que se dejó, con sus filtros, y el foco vuelve a lo que se pulsó.
  await part("B3 · escritorio", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.selectOption("#player-filter", "online");
      await page.fill("#search", "Berto");
      const antes = await page.locator("#players-count").innerText();
      await page.click("#nav-events"); await listo(page, "events");
      const a = await volver(p, check, "B3: de Eventos, atrás vuelve a Jugadores", { vista: "players", ventanas: "" });
      if (!viva(a)) return;
      const filtro = await page.evaluate(() => [document.getElementById("player-filter").value, document.getElementById("search").value, document.getElementById("players-count").textContent]);
      check(filtro[0] === "online" && filtro[1] === "Berto" && filtro[2] === antes,
        "B3: al volver a Jugadores, el filtro no sigue puesto: «" + filtro.join("» / «") + "» (antes: online / Berto / " + antes + ")");
      const foco = await esperar(p, (x) => x.foco === "nav-events");
      check(foco, "B3: al volver a Jugadores, el foco no vuelve a lo que se pulsó (#nav-events): está en " + (a.foco || "nada"));
    } finally { await p.close(); }
  });

  await part("B3 · móvil", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.locator("#player-filter").selectOption("online");
      const alto = await page.evaluate(() => document.documentElement.scrollHeight);
      check(alto - 844 >= 620, "B3 móvil: la página de Jugadores no da para bajar 600 px (alto " + alto + " en una pantalla de 844)");
      await page.evaluate(() => scrollTo(0, 600));
      const bajada = await page.evaluate(() => new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(() => ok(Math.round(scrollY))))));
      check(Math.abs(bajada - 600) <= 20, "B3 móvil: la página de Jugadores no se queda a 600 px (se queda en " + bajada + ")");
      await page.tap("#mobile-nav [data-view=map]"); await listo(page, "map");
      const a = await volver(p, check, "B3 móvil: bajada 600 px en Jugadores e ida a Mapa, al volver la página está a la misma altura (±20)", { vista: "players", alto: (n) => Math.abs(n - 600) <= 20, ventanas: "" });
      if (!viva(a)) return;
      check((await page.inputValue("#player-filter")) === "online", "B3 móvil: al volver a Jugadores, el filtro no sigue puesto");
    } finally { await p.close(); }
  });

  // B4. Fichas: abrir una es un paso y atrás la cierra.
  await part("B4 · #detail abrir y cerrar", async (check) => {
    const escritorio = await abrir(open, { width: 1440, answers: comunes(recorded) });
    try {
      await listo(escritorio.page, "players");
      await escritorio.page.locator("#players-body .row-link").first().click();
      await escritorio.page.waitForSelector("#detail[open]");
      const a = await volver(escritorio, check, "B4: abrir la ficha de un jugador y dar atrás la cierra y deja Jugadores", { vista: "players", ventanas: "", servidor: S1 });
      if (!viva(a)) return;
    } finally { await escritorio.close(); }
    const movil = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    try {
      await listo(movil.page, "players");
      await movil.page.locator("#players-body .row-link").first().tap();
      await movil.page.waitForSelector("#detail[open]");
      await volver(movil, check, "B4 móvil: abrir la ficha de un jugador con el dedo y dar atrás la cierra", { vista: "players", ventanas: "" });
    } finally { await movil.close(); }
  });

  await part("B4 · #detail de una a otra", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    const enGrupo = () => page.waitForFunction(() => document.getElementById("detail-kind").textContent.includes("grupo"));
    try {
      await listo(page, "players");
      await page.locator("#players-body .row-link").first().click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-group-card]").first().click(); await enGrupo();
      if (!viva(await volver(p, check, "B4: de la ficha del grupo, atrás vuelve a la ficha del jugador, en Jugadores", { vista: "players", ventanas: "detail" }))) return;
      const titulo = await page.locator("#detail-title").innerText();
      check(titulo === "Dev", "B4: tras volver de la ficha del grupo, la ficha abierta no es la del jugador («" + titulo + "»)");
      check(!(await page.locator("#detail-back").isVisible()), "B4: en la primera ficha de la cadena se ve #detail-back");
      if (!viva(await volver(p, check, "B4: de la ficha del jugador, atrás la cierra y deja Jugadores", { vista: "players", ventanas: "" }))) return;
      // Y de una a otra con #detail-back, como siempre: vuelve a la anterior sin cerrar el diálogo ni salir de Jugadores.
      await page.locator("#players-body .row-link").first().click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-group-card]").first().click(); await enGrupo();
      await page.waitForSelector("#detail-back", { state: "visible" });
      await page.locator("#detail-back").click();
      check((await page.locator("#detail-title").innerText()) === "Dev" && (await page.evaluate(() => document.getElementById("detail").open)), "B4: #detail-back no vuelve a la ficha anterior");
    } finally { await p.close(); }
  });

  await part("B4 · incidencia y tarea", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await p.tab("incidents"); await listo(page, "incidents");
      await page.locator("#incidents-body [data-focus^='incident:']").first().click();
      await page.waitForSelector("#incident-detail[open]");
      if (!viva(await volver(p, check, "B4: abrir una incidencia y dar atrás cierra su ficha y deja Incidencias", { vista: "incidents", ventanas: "" }))) return;
      await p.tab("tasks"); await listo(page, "tasks");
      await page.click("#task-open-7");
      await page.waitForSelector("#task-detail[open]");
      await volver(p, check, "B4: abrir una tarea y dar atrás cierra su ficha y deja Tareas", { vista: "tasks", ventanas: "" });
    } finally { await p.close(); }
  });

  await part("B4 · de la ficha al mapa", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await p.tab("groups"); await listo(page, "groups");
      await page.locator("#groups-body .row-link").first().click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-map-group]").first().click();
      await page.waitForSelector("#tab-map:not([hidden])");
      check((await page.inputValue("#map-player-query")) === "Nexo", "B4: «Ver en el mapa» no deja el nombre del grupo en el buscador del mapa");
      const a = await mirar(page);
      check(!a.ventanas && a.vista === "map", "B4: «Ver en el mapa» debería cerrar la ficha y dejar Mapa; se ve " + visto(a));
      if (!viva(await volver(p, check, "B4: de «Ver en el mapa», atrás vuelve a la ficha del grupo abierta, en Grupos", { vista: "groups", ventanas: "detail" }))) return;
      const titulo = await page.locator("#detail-title").innerText(), tipo = await page.locator("#detail-kind").innerText();
      check(titulo === "Nexo" && tipo.includes("grupo"), "B4: al volver del mapa, la ficha abierta no es la del grupo «Nexo» («" + tipo + "»: «" + titulo + "»)");
    } finally { await p.close(); }
  });

  // B5. Ventanas: atrás cierra la de encima y hace lo mismo que Esc; si desde ella se fue a otro sitio, no se reabre.
  await part("B5 · ventanas del móvil", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.tap("#mobile-more"); await page.waitForSelector("#mobile-sections[open]");
      if (!viva(await volver(p, check, "B5: «Más» abierto, atrás lo cierra y deja Jugadores a la vista", { vista: "players", ventanas: "" }))) return;
      await page.tap("#search-toggle"); await page.waitForSelector("#search-dialog[open]");
      if (!viva(await volver(p, check, "B5: la búsqueda del móvil abierta, atrás la cierra, como Escape", { vista: "players", ventanas: "" }))) return;
      await page.tap("#mobile-more"); await page.waitForSelector("#mobile-sections[open]");
      await page.tap("#mobile-sections [data-view=map]"); await listo(page, "map");
      await volver(p, check, "B5: elegir Mapa en «Más» y volver deja en Jugadores, sin «Más»", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  await part("B5 · ventanas de escritorio", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.click("#open-health"); await page.waitForSelector("#health-dialog[open]");
      if (!viva(await volver(p, check, "B5: Salud abierta, atrás la cierra y deja Jugadores", { vista: "players", ventanas: "" }))) return;
      await page.click("#shortcuts"); await page.waitForSelector("#shortcut-dialog[open]");
      await volver(p, check, "B5: los atajos abiertos, atrás los cierra y deja Jugadores", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  await part("B5 · una ventana encima de otra", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.locator("#players-body .row-link").first().click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-action=ban]").first().click();
      await page.waitForSelector("#action-dialog[open]");
      check(await page.evaluate(() => document.getElementById("detail").open), "B5: la ventana de confirmar no se abre encima de la ficha (la ficha se ha cerrado)");
      if (!viva(await volver(p, check, "B5: con la de confirmar encima de la ficha, atrás cierra solo la de encima", { vista: "players", ventanas: "detail" }))) return;
      await volver(p, check, "B5: y el siguiente atrás cierra la ficha y deja Jugadores", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  // B6. Cerrar una ventana con la X, con Esc o porque deja de existir deshace también su paso: nunca queda un atrás que no haga nada.
  await part("B6 · cerrar con Escape deshace el paso", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("map"); await listo(page, "map");
      await fichaDelMapa(page);
      // Escape lo cierra por dentro del navegador, como hace Chrome en Android al dar a atrás con una ventana abierta.
      await page.keyboard.press("Escape");
      await page.waitForSelector("#detail", { state: "hidden" });
      await volver(p, check, "B6: cerrada la ficha con Escape, el siguiente atrás va a Jugadores", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  await part("B6 · cerrar con la X deshace la cadena", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("events"); await listo(page, "events");
      // Una ficha → otra → otra: un jugador (desde un evento) → su grupo → un miembro del grupo.
      await page.locator("#events-body [data-card]").first().click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-group-card]").first().click();
      await page.waitForFunction(() => document.getElementById("detail-kind").textContent.includes("grupo"));
      await page.locator("#detail .member-list [data-card]").first().click();
      await page.waitForFunction(() => document.getElementById("detail-kind").textContent.includes("jugador"));
      check(await page.locator("#detail-back").isVisible(), "B6: la tercera ficha encadenada no ofrece «Volver a…»");
      await page.locator("#detail-close").click();
      await page.waitForSelector("#detail", { state: "hidden" });
      await volver(p, check, "B6: tras cerrar con la X la tercera ficha, el siguiente atrás va a la sección anterior (Jugadores)", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  // B7. La historia en el mapa: entrar es un paso, comparar es otro, y atrás vuelve a donde se abrió.
  await part("B7 · la historia y comparar", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.locator("#players-body [data-card='" + ANA + "']").click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-player-action=history]").click();
      await page.waitForSelector("#map-history:not([hidden])");
      check(await page.evaluate(() => !document.getElementById("detail").open), "B7: al entrar en la historia desde la ficha, la ficha sigue abierta");
      await page.locator("#history-compare").click();
      await page.waitForSelector("#map-player-list .map-compare");
      await page.locator("#map-player-list li", { hasText: "Berto" }).locator(".map-compare").click();
      await page.waitForSelector("#map-history[data-comparing]");
      if (!viva(await volver(p, check, "B7: desde la comparación, un atrás vuelve a la historia de Dev sin comparar", { vista: "map", historia: "sola", ventanas: "" }))) return;
      if (!viva(await volver(p, check, "B7: y otro atrás vuelve a la ficha de Dev abierta, en Jugadores", { vista: "players", ventanas: "detail" }))) return;
      const titulo = await page.locator("#detail-title").innerText();
      check(titulo === "Dev", "B7: al volver de la historia, la ficha abierta no es la de Dev («" + titulo + "»)");
    } finally { await p.close(); }
  });

  await part("B7 · history-exit", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.locator("#players-body .row-link").first().click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-player-action=history]").click();
      await page.waitForSelector("#map-history:not([hidden])");
      await page.locator("#history-exit").click();
      await page.waitForSelector("#map-history", { state: "hidden" });
      const a = await mirar(page);
      check(a.vista === "map" && !a.ventanas, "B7: #history-exit no deja el mapa a la vista: se ve " + visto(a));
      if (!viva(await volver(p, check, "B7: tras #history-exit, el siguiente atrás va a lo que había antes de la historia (la ficha de Dev)", { vista: "players", ventanas: "detail" }))) return;
      const titulo = await page.locator("#detail-title").innerText();
      check(titulo === "Dev", "B7: tras #history-exit y atrás, la ficha abierta no es la de Dev («" + titulo + "»)");
    } finally { await p.close(); }
  });

  // B8. Nexo: por dentro sigue como estaba, con #social-back; desde su primera página, atrás va a la sección anterior.
  await part("B8 · por dentro de Nexo", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await p.tab("social"); await listo(page, "social");
      await page.locator("#social-list .social-post [data-detail]").first().click();
      await page.waitForFunction(() => !document.getElementById("social-back").hidden);
      check(await page.evaluate(() => document.getElementById("social-feed").hidden), "B8: abrir una publicación no enseña la publicación en lugar de la lista");
      await page.locator("#social-back").click();
      check(await p.until(() => page.evaluate(() => document.getElementById("social-back").hidden && !document.getElementById("social-feed").hidden), 4000), "B8: #social-back no vuelve a la lista de Nexo");
      // Y atrás, por dentro de Nexo, hace lo mismo que #social-back.
      await page.locator("#social-list .social-post [data-detail]").first().click();
      await page.waitForFunction(() => !document.getElementById("social-back").hidden);
      await darAtras(page);
      const volvio = await p.until(() => page.evaluate(() => document.getElementById("social-back").hidden && !document.getElementById("social-feed").hidden), 4000);
      const a = await mirar(page);
      check(volvio && a.vista === "social", "B8: abierta una publicación de Nexo, atrás no vuelve a la lista de Nexo: " + (!a.vivo ? "atrás ha salido de la web" : visto(a)));
    } finally { await p.close(); }
  });

  await part("B8 · desde Jugadores", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("social"); await listo(page, "social");
      await page.locator("#social-list .social-post [data-detail]").first().click();
      await page.waitForFunction(() => !document.getElementById("social-back").hidden);
      await darAtras(page);
      const enLista = await p.until(() => page.evaluate(() => document.getElementById("social-back").hidden && !document.getElementById("social-feed").hidden), 4000);
      const a = await mirar(page);
      check(enLista && a.vista === "social", "B8: de una publicación de Nexo, atrás no vuelve a la lista de Nexo: " + (!a.vivo ? "atrás ha salido de la web" : visto(a)));
      if (!viva(a)) return;
      await volver(p, check, "B8: desde la primera página de Nexo, atrás vuelve a Jugadores", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  // B9. El principio: recién abierto no se añaden entradas; con la página recargada a medias, atrás sigue funcionando.
  await part("B9 · el principio", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      // Otra página del banco y, detrás, el panel recién abierto.
      await page.goto("http://panel.test/antes.html");
      await page.goto("http://panel.test/");
      await enMarcha(page); await marcar(page); await listo(page, "players");
      await darAtras(page);
      const salio = await p.until(async () => { const a = await mirar(page); return Boolean(a) && !a.vivo; }, 4000);
      const a = await mirar(page);
      check(salio && a && a.url.endsWith("/antes.html"), "B9: recién abierto el panel, atrás no sale de la web: " + (salio ? "se queda en " + a.url : visto(a)));
    } finally { await p.close(); }
  });

  await part("B9 · recargar", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      // Dos pasos adelante: Eventos y NEXO 2.
      await p.tab("events"); await listo(page, "events");
      await page.selectOption("#server-select", S2);
      await page.waitForFunction((id) => document.querySelector("#server-select").value === id, S2);
      await page.reload();
      await enMarcha(page); await marcar(page);
      await listo(page, "events");
      const a = await mirar(page);
      check(a.vista === "events" && a.servidor === S2, "B9: recargada la página dos pasos adelante, no se sigue en Eventos con NEXO 2: " + visto(a));
      await volver(p, check, "B9: recargada dos pasos adelante, atrás va a Eventos con el servidor anterior (Nexo Chernarus)", { vista: "events", servidor: S1, ventanas: "" });
    } finally { await p.close(); }
  });

  // B9. Chrome guarda 50 entradas. Con más pasos que esos, la flecha se apaga al llegar a la más antigua que queda, y lo de después cuenta.
  await part("B9 · más pasos de los que guarda el navegador", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p, vuelta = ["map", "incidents", "players"];
    const ir = async (id) => {
      await page.tap("#mobile-nav [data-view=" + id + "]");
      await page.waitForFunction((t) => !document.getElementById("tab-" + t).hidden, id);
      await page.evaluate(() => new Promise((sigue) => setTimeout(sigue, 0)));
    };
    try {
      await listo(page, "players");
      for (let i = 0; i < 60; i++) await ir(vuelta[i % 3]);
      let veces = 0, sigue = true;
      while (sigue && veces < 70 && await page.isEnabled("#go-back")) {
        const { vista } = await mirar(page);
        await page.tap("#go-back");
        sigue = await esperar(p, (a) => Boolean(a) && a.vivo && a.vista !== vista, 1500);
        if (sigue) veces++;
      }
      const fin = await mirar(page);
      check(Boolean(fin) && fin.vivo, "B9: deshaciendo más pasos de los que guarda el navegador, #go-back ha salido de la web");
      if (!viva(fin)) return;
      check(sigue, "B9: tras " + veces + " vueltas, #go-back sigue encendida y no hace nada");
      check(veces >= 40, "B9: de 60 pasos solo se han podido deshacer " + veces);
      await ir(fin.vista === "map" ? "incidents" : "map");
      check(await page.isEnabled("#go-back"), "B9: después de llegar a la entrada más antigua, los pasos nuevos ya no cuentan");
      await volver(p, check, "B9: y atrás deshace el paso nuevo", { vista: fin.vista });
    } finally { await p.close(); }
  });

  // B10. Lo que ya no está se salta; el refresco no añade ni quita pasos.
  await part("B10 · lo que ya no está", async (check) => {
    let sinDev = false;
    const respuestas = comunes(recorded);
    respuestas["GET /api/servers/" + S1 + "/state"] = ({ recorded: st }) => {
      if (sinDev) {
        st.players = st.players.filter((p) => p.steam64 !== ANA);
        for (const g of st.groups) g.members = g.members.filter((m) => m.steam64 !== ANA);
      }
      return st;
    };
    const p = await abrir(open, { width: 1440, answers: respuestas });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.locator("#players-body [data-card='" + ANA + "']").click();
      await page.waitForSelector("#detail[open]");
      await page.locator("#detail [data-group-card]").first().click();
      await page.waitForFunction(() => document.getElementById("detail-kind").textContent.includes("grupo"));
      // Dev desaparece del directorio mientras está abierta la ficha de su grupo: su ficha ya no se puede abrir.
      sinDev = true;
      const antes = p.count("GET /api/servers/" + S1 + "/state");
      await page.evaluate(() => document.getElementById("refresh").click());
      check(await p.until(() => p.count("GET /api/servers/" + S1 + "/state") > antes, 5000), "B10: «Actualizar» no vuelve a pedir el estado");
      await page.waitForFunction((steam) => !document.querySelector("#players-body [data-card='" + steam + "']"), ANA).catch(() => {});
      await volver(p, check, "B10: si la ficha anterior ya no existe, atrás se la salta y deja Jugadores", { vista: "players", ventanas: "" });
    } finally { await p.close(); }
  });

  await part("B10 · pasos que no cambian", async (check) => {
    const p = await abrir(open, { width: 1440, clock: true, answers: comunes(recorded) });
    const { page } = p;
    const largo = () => page.evaluate(() => history.length);
    try {
      await listo(page, "players");
      const inicial = await largo();
      // Pulsar la sección en la que ya se está no es un paso.
      await page.click("#nav-players");
      check(await largo() === inicial, "B10: pulsar Jugadores estando en Jugadores cambia el historial (" + inicial + " → " + await largo() + ")");
      // Filtrar y buscar tampoco.
      await page.selectOption("#player-filter", "online");
      await page.fill("#search", "Berto");
      await page.clock.runFor(300);
      check(await largo() === inicial, "B10: filtrar o buscar en Jugadores cambia el historial (" + inicial + " → " + await largo() + ")");
      await page.fill("#search", "");
      await page.clock.runFor(300);
      // Tres refrescos, con el reloj del banco: no son pasos.
      for (let i = 0; i < 3; i++) {
        const antes = p.count("GET /api/servers/" + S1 + "/state");
        await page.evaluate(() => document.getElementById("refresh").click());
        await p.until(() => p.count("GET /api/servers/" + S1 + "/state") > antes, 5000);
        await page.clock.runFor(100);
      }
      check(await largo() === inicial, "B10: tres refrescos cambian el historial (" + inicial + " → " + await largo() + ")");
      // Ordenar los grupos tampoco; y los refrescos no quitan el paso que había.
      await p.tab("groups"); await listo(page, "groups");
      const enGrupos = await largo();
      await page.locator("[data-group-sort=member_count]").first().click();
      check(await largo() === enGrupos, "B10: ordenar los grupos cambia el historial (" + enGrupos + " → " + await largo() + ")");
      for (let i = 0; i < 3; i++) {
        const antes = p.count("GET /api/servers/" + S1 + "/state");
        await page.evaluate(() => document.getElementById("refresh").click());
        await p.until(() => p.count("GET /api/servers/" + S1 + "/state") > antes, 5000);
        await page.clock.runFor(100);
      }
      await volver(p, check, "B10: tras tres refrescos, el atrás sigue deshaciendo el último paso y deja Jugadores", { vista: "players" });
    } finally { await p.close(); }
  });

  // B10. «Saltar al contenido» mueve el foco, no lo que se está mirando.
  await part("B10 · saltar al contenido", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p, largo = () => page.evaluate(() => history.length);
    try {
      await listo(page, "players");
      await p.tab("map"); await listo(page, "map");
      const antes = await largo();
      await page.focus("a.skip"); await page.keyboard.press("Enter");
      check(await esperar(p, (a) => a.foco === "workspace"), "B10: «Saltar al contenido» ya no lleva el foco al contenido: " + visto(await mirar(page)));
      check(await largo() === antes, "B10: «Saltar al contenido» añade un paso (" + antes + " → " + await largo() + ")");
      await volver(p, check, "B10: tras saltar al contenido, atrás vuelve a Jugadores", { vista: "players" });
    } finally { await p.close(); }
  });

  // B11. La flecha #go-back: solo en el móvil, siempre a la vista, 44 px, desactivada sin pasos y con el nombre de a dónde lleva.
  await part("B11 · escritorio", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    try {
      await listo(p.page, "players");
      check(!(await p.page.isVisible("#go-back")), "B11: en el escritorio sale #go-back (ahí está la flecha del navegador)");
    } finally { await p.close(); }
  });

  await part("B11 · móvil", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p;
    const caja = (selector) => page.locator(selector).evaluate((n) => {
      const r = n.getBoundingClientRect();
      return { x: Math.round(r.x), y: Math.round(r.y), ancho: Math.round(r.width), alto: Math.round(r.height), arriba: Math.round(r.top), abajo: Math.round(r.bottom), derecha: Math.round(r.right) };
    });
    // El nombre de #go-back puede cambiar un poco después de pintar: se espera a que diga lo que toca.
    const nombreDice = async (texto) => { let dicho = ""; await p.until(async () => { dicho = await nombreDe(page, "#go-back"); return dicho === texto; }, 2500); return dicho; };
    const cambia = async (id) => {
      await page.tap("#server-toggle"); await page.waitForSelector("#server-panel [data-server]");
      await page.tap("#server-panel [data-server='" + id + "']");
      await page.waitForFunction((v) => document.querySelector("#server-select").value === v, id);
    };
    try {
      await listo(page, "players");
      if (!(await page.locator("#go-back").count())) return check(false, "B11: no existe #go-back en el móvil");
      check(await page.isVisible("#go-back"), "B11: #go-back no se ve al abrir el panel");
      check(await page.isDisabled("#go-back"), "B11: #go-back no está desactivada al principio, sin pasos que deshacer");
      const inicio = await caja("#go-back"), barra0 = await caja("#mobile-nav");
      check(inicio.ancho >= 44 && inicio.alto >= 44, "B11: #go-back mide " + inicio.ancho + "×" + inicio.alto + " px (tiene que medir 44 o más)");
      // A Mapa por la barra: se activa, dice a dónde lleva y la barra de abajo no se mueve.
      await page.tap("#mobile-nav [data-view=map]"); await listo(page, "map");
      check(await page.isEnabled("#go-back"), "B11: con un paso hecho (Mapa), #go-back sigue desactivada");
      const enMapa = await nombreDice("Volver a Jugadores"), barra1 = await caja("#mobile-nav");
      check(enMapa === "Volver a Jugadores", "B11: #go-back dice «" + enMapa + "» y debería decir «Volver a Jugadores»");
      const sitio = await caja("#go-back");
      check(sitio.x === inicio.x && sitio.y === inicio.y, "B11: #go-back no está siempre en el mismo sitio (de " + inicio.x + "," + inicio.y + " a " + sitio.x + "," + sitio.y + ")");
      check(barra1.x === barra0.x && barra1.y === barra0.y && barra1.ancho === barra0.ancho && barra1.alto === barra0.alto,
        "B11: la barra de abajo se mueve al activarse #go-back (" + JSON.stringify(barra0) + " → " + JSON.stringify(barra1) + ")");
      // A la vista con la página bajada del todo, sin tapar la barra ni salirse.
      await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
      const bajada = await caja("#go-back");
      check(bajada.arriba >= 0 && bajada.abajo <= 844 && bajada.x >= 0 && bajada.derecha <= 390, "B11: #go-back no está a la vista con la página bajada del todo: " + JSON.stringify(bajada));
      check(bajada.x === inicio.x && bajada.y === inicio.y, "B11: #go-back se mueve con la página al bajarla");
      // Va dentro de la barra: no puede pisar a los otros botones.
      const pisados = await page.evaluate(() => {
        const f = document.getElementById("go-back").getBoundingClientRect();
        return [...document.querySelectorAll("#mobile-nav button, #mobile-nav a")].filter((n) => n.id !== "go-back" && n.offsetParent).filter((n) => {
          const r = n.getBoundingClientRect();
          return r.left < f.right - 0.5 && r.right > f.left + 0.5 && r.top < f.bottom - 0.5 && r.bottom > f.top + 0.5;
        }).map((n) => n.textContent.trim());
      });
      check(!pisados.length, "B11: #go-back pisa " + pisados.join(", "));
      await page.evaluate(() => scrollTo(0, 0));
      // Pulsándola, va atrás: deshace lo hecho y vuelve a quedar desactivada.
      await page.tap("#go-back");
      const a = await hasta(p, { vista: "players", ventanas: "" });
      check(a.vivo && a.vista === "players", "B11: pulsar #go-back debería volver a Jugadores: " + (!a.vivo ? "atrás ha salido de la web" : visto(a)));
      if (!viva(a)) return;
      check(await p.until(() => page.isDisabled("#go-back"), 2000), "B11: después de deshacerlo todo, #go-back no está desactivada");
      // Cambiar de servidor y volver: el nombre dice a dónde lleva, que es el servidor de antes.
      await cambia(S2);
      await cambia(S1);
      const conServidor = await nombreDice("Volver a NEXO 2");
      check(conServidor === "Volver a NEXO 2", "B11: tras pasar por NEXO 2 y volver a Nexo Chernarus, #go-back dice «" + conServidor + "» y debería decir «Volver a NEXO 2»");
      await page.tap("#go-back");
      const b = await hasta(p, { vista: "players", servidor: S2 });
      check(b.vivo && b.vista === "players" && b.servidor === S2, "B11: pulsar #go-back debería volver a NEXO 2: " + (!b.vivo ? "atrás ha salido de la web" : visto(b)));
      if (!viva(b)) return;
      const vuelta = await nombreDice("Volver a Nexo Chernarus");
      check(vuelta === "Volver a Nexo Chernarus", "B11: de vuelta en NEXO 2, #go-back dice «" + vuelta + "» y debería decir «Volver a Nexo Chernarus»");
      await page.tap("#go-back");
      const c = await hasta(p, { vista: "players", servidor: S1 });
      check(c.vivo && c.vista === "players" && c.servidor === S1, "B11: pulsar #go-back otra vez debería volver a Nexo Chernarus: " + (!c.vivo ? "atrás ha salido de la web" : visto(c)));
      if (!viva(c)) return;
      check(await p.until(() => page.isDisabled("#go-back"), 2000), "B11: tras volver del servidor, #go-back no está desactivada");
    } finally { await p.close(); }
  });

  // B12. Enlaces: se abren como siempre; con el de un jugador, atrás cierra la ficha; en el historial solo hay identificadores.
  await part("B12 · enlaces", async (check) => {
    const jugador = await abrir(open, { hash: "#tab=players&steam64=" + ANA + "&server=" + S1, answers: comunes(recorded) });
    try {
      await listo(jugador.page, "players");
      await jugador.page.waitForSelector("#detail[open]");
      const titulo = await jugador.page.locator("#detail-title").innerText();
      check(titulo === "Dev" && await jugador.page.evaluate(() => !document.getElementById("tab-players").hidden), "B12: el enlace a un jugador no abre su ficha en Jugadores («" + titulo + "»)");
    } finally { await jugador.close(); }
    const eventos = await abrir(open, { hash: "#tab=events&server=" + S1, answers: comunes(recorded) });
    try {
      await eventos.page.waitForSelector("#events-body tr", { state: "attached" });
      const a = await mirar(eventos.page), hash = await eventos.page.evaluate(() => location.hash);
      const params = new URLSearchParams(hash.slice(1));
      check(a.vista === "events" && params.get("tab") === "events" && params.get("server") === S1, "B12: el enlace a Eventos no abre Eventos con el mismo formato: " + visto(a) + ", " + hash);
    } finally { await eventos.close(); }
    const nexo = await abrir(open, { hash: "#tab=social", answers: comunes(recorded) });
    try {
      await listo(nexo.page, "social");
      const a = await mirar(nexo.page);
      check(a.vista === "social", "B12: el enlace a Nexo no abre Nexo: " + visto(a));
    } finally { await nexo.close(); }
  });

  await part("B12 · atrás con el enlace de un jugador", async (check) => {
    const p = await abrir(open, { hash: "#tab=players&steam64=" + ANA + "&server=" + S1, answers: comunes(recorded) });
    try {
      await listo(p.page, "players");
      await p.page.waitForSelector("#detail[open]");
      await volver(p, check, "B12: con el enlace de un jugador, atrás cierra la ficha y deja Jugadores", { vista: "players", ventanas: "", servidor: S1 });
    } finally { await p.close(); }
  });

  await part("B12 · lo que se guarda en el historial", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    // Ni nombres ni lo que escribe quien usa el panel: solo identificadores.
    const limpio = async (paso) => {
      const estado = await page.evaluate(() => JSON.stringify(history.state) ?? "null");
      check(!/Dev|Berto|TestPlayer|Secreto|Chernarus|NEXO 2/i.test(estado), "B12: tras " + paso + ", el historial guarda nombres o texto escrito: " + estado.slice(0, 160));
    };
    try {
      await listo(page, "players");
      await page.fill("#search", "Secreto");
      await limpio("escribir en el buscador");
      await page.fill("#search", "");
      await page.locator("#players-body [data-card='" + ANA + "']").click();
      await page.waitForSelector("#detail[open]");
      await limpio("abrir una ficha");
      await page.locator("#detail [data-group-card]").first().click();
      await page.waitForFunction(() => document.getElementById("detail-kind").textContent.includes("grupo"));
      await limpio("abrir la ficha del grupo");
      await page.locator("#detail-close").click();
      await page.waitForSelector("#detail", { state: "hidden" });
      await limpio("cerrarla");
      await p.tab("events"); await listo(page, "events");
      await limpio("cambiar de sección");
      await page.selectOption("#server-select", S2);
      await page.waitForFunction((id) => document.querySelector("#server-select").value === id, S2);
      await limpio("cambiar de servidor");
    } finally { await p.close(); }
  });

  // B10. Una dirección escrita a mano no cambia lo que se ve: no es un paso y no puede costar un atrás.
  await part("B10 · una dirección escrita a mano", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("map"); await listo(page, "map");
      await page.evaluate(() => { location.hash = "foo"; });
      await page.evaluate(() => { location.hash = "bar"; });
      await p.tab("incidents"); await listo(page, "incidents");
      const a = await volver(p, check, "B10: de Incidencias, atrás vuelve a Mapa aunque antes se escribieran a mano #foo y #bar",
        { vista: "map", ventanas: "", servidor: S1 });
      if (!viva(a) || a.vista !== "map") return;
      await volver(p, check, "B10: y el siguiente atrás, a Jugadores", { vista: "players", ventanas: "", servidor: S1 });
    } finally { await p.close(); }
  });

  // B9. Safari limita las escrituras en el historial durante 30 s: el panel tiene que seguir cambiando de sección y no perder los pasos al volver a poder escribir.
  await part("B9 · Safari pone un tope", async (check) => {
    const p = await abrir(open, { width: 1440, answers: comunes(recorded), init: () => {
      window.__topeSafari = false;
      for (const fn of ["pushState", "replaceState"]) {
        const orig = history[fn].bind(history);
        history[fn] = function (...args) {
          if (window.__topeSafari) throw new DOMException("Attempt to use history." + fn + "() more than 100 times per 30 seconds", "SecurityError");
          return orig(...args);
        };
      }
    } });
    const { page } = p, errores = [];
    page.on("pageerror", (error) => errores.push(error.message));
    try {
      await listo(page, "players");
      await p.tab("map"); await listo(page, "map");
      await page.evaluate(() => { window.__topeSafari = true; });
      for (const id of ["events", "players", "groups"]) { await p.tab(id); await listo(page, id); }
      const conTope = await mirar(page);
      check(errores.length === 0, "B9: con pushState y replaceState lanzando SecurityError, cambiar de sección deja " + errores.length +
        " error(es) en la página («" + errores[0] + "»); debería seguir cambiando sin errores");
      check(conTope && conTope.vista === "groups", "B9: con pushState y replaceState lanzando SecurityError no se puede seguir cambiando de sección: se ve " +
        visto(conTope) + " y debería verse Grupos");
      await page.evaluate(() => { window.__topeSafari = false; });
      await p.tab("incidents"); await listo(page, "incidents");
      await volver(p, check, "B9: cuando dejan de lanzar SecurityError, el paso nuevo a Incidencias cuenta y atrás vuelve a Grupos",
        { vista: "groups", ventanas: "" });
    } finally { await p.close(); }
  });

  // B2. Atrás tiene que mirar los grupos del servidor al que vuelve, no los del servidor que está a la vista.
  await part("B2 · el otro servidor no tiene grupos", async (check) => {
    const n1 = recorded["GET /api/servers/nexo-1/state"].body;
    const sinGrupos = copy(n1);
    sinGrupos.health.groups = { status: "absent" };
    sinGrupos.groups = [];
    const respuestas = comunes(recorded);
    respuestas["GET /api/servers/nexo-2/state"] = sinGrupos;
    const p = await abrir(open, { width: 1440, answers: respuestas });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("groups"); await listo(page, "groups");
      await page.selectOption("#server-select", S2);
      await page.waitForFunction((id) => document.querySelector("#server-select").value === id, S2);
      await page.waitForFunction(() => document.getElementById("nav-groups").hidden && !document.getElementById("tab-players").hidden);
      await volver(p, check, "B2: en Grupos de Nexo Chernarus, cambiar a NEXO 2 (sin grupos) y dar atrás vuelve a Grupos de Nexo Chernarus",
        { vista: "groups", servidor: S1, ventanas: "" });
    } finally { await p.close(); }
  });

  // B4. Volver desde el mapa a una incidencia abierta desde Chatty: no estaba en la bandeja y aun así tiene que volver.
  await part("B4 · una incidencia abierta desde Chatty", async (check) => {
    const n1 = recorded["GET /api/servers/nexo-1/state"].body;
    const abiertas = recorded["GET /api/servers/nexo-1/incidents?state=open&limit=200"].body;
    const grupo = n1.groups[0];
    const incidencia = { id: 777, source: "central", server_id: S1, rule: "group_online_limit", severity: "warn", state: "open",
      title: "Límite de grupo", first_iso: "2026-12-21T20:00:00Z", last_iso: "2026-12-21T21:00:00Z",
      entity: { kind: "group", id: grupo.id, name: grupo.name },
      evidence: { group_id: grupo.id, group_name: grupo.name, limit: 2, minutes: 5, online: 3, peak: 3, since: 1766347200,
        checked_at: 1766350800, members: [] } };
    const respuestas = { ...comunes(recorded),
      "GET /api/chatty/channels": { enabled: true, channels: [{ id: 1, login: "streamer", enabled: true }] },
      "GET /api/chatty/accounts": { accounts: [] },
      "GET /api/chatty/present": { present: [] },
      "GET /api/chatty/events": { events: [] },
      "GET /api/chatty/matches": { matches: [{ id: 1, server_id: S1, incident_id: 777, kind: "stream", twitch_login: "streamer",
        player_name: "Ana", steam64: ANA, matched_at: "2026-12-21T21:00:00Z", detail: "test" }] },
      ["GET /api/servers/" + S1 + "/incidents"]: () => { const datos = copy(abiertas); datos.incidents.unshift(incidencia); return datos; },
    };
    const p = await abrir(open, { width: 1440, answers: respuestas });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("chatty");
      await page.waitForSelector("#chatty-matches-body [data-match-incident='777']");
      await page.click("#chatty-matches-body [data-match-incident='777']");
      await page.waitForSelector("#incident-detail[open]");
      await page.click("#incident-detail [data-map-group]");
      await page.waitForFunction(() => !document.getElementById("tab-map").hidden && !document.getElementById("incident-detail").open);
      await listo(page, "map");
      const a = await mirar(page);
      check(a && a.vista === "map" && !a.ventanas, "B4: «Ver en el mapa» desde la incidencia abierta en Chatty debería dejar Mapa sin ventanas; se ve " + visto(a));
      const b = await volver(p, check, "B4: desde «Ver en el mapa», atrás vuelve a Chatty con la incidencia abierta",
        { vista: "chatty", ventanas: "incident-detail", servidor: S1 });
      if (!viva(b) || b.ventanas !== "incident-detail") return;
      const titulo = await page.locator("#incident-title").innerText();
      check(titulo === "Máximo de jugadores por grupo", "B4: al volver a Chatty, la incidencia abierta no es la de la alerta («" + titulo +
        "» en vez de «Máximo de jugadores por grupo»)");
    } finally { await p.close(); }
  });

  // B8. Un aviso de Nexo abierto desde Jugadores deja la lista de avisos como paso previo: #social-back vuelve a ella, no a la sección.
  await part("B8 · un aviso abierto desde otra sección", async (check) => {
    const respuestas = { ...comunes(recorded),
      "GET /api/social/alerts/count": { unread: 1 },
      "POST /api/social/alerts/read": { unread: 0 },
      "GET /api/social/alerts": { unread: 1, items: [{ id: 55, kind: "mention", read: false, created_at: 1766350000, post_id: 99,
        comment_id: 0, actor: { steam64: BERTO, handle: "berto", display_name: "Berto" }, excerpt: "hey" }] },
      "GET /api/social/posts/99": { id: 99, body: "hola", created_at: 1766350000,
        author: { steam64: BERTO, handle: "berto", display_name: "Berto" }, media: [], like_count: 0, repost_count: 0, comment_count: 0, comments: [] },
      "GET /api/social/posts/99/comments": { comments: [], next_cursor: null },
    };
    const p = await abrir(open, { width: 1440, answers: respuestas });
    const { page } = p;
    const enAvisos = () => page.evaluate(() => ({
      social: !document.getElementById("tab-social").hidden,
      titulo: document.querySelector("#social-heading h2")?.textContent || "",
      pulsado: document.getElementById("social-alerts").getAttribute("aria-pressed"),
      aviso: Boolean(document.querySelector("#social-list [data-alert='55']")),
    }));
    try {
      await listo(page, "players");
      await page.waitForSelector("#open-mentions:not([hidden])");
      await page.click("#open-mentions");
      await page.waitForSelector("#social-mentions-list [data-alert='55']");
      await page.click("#social-mentions-list [data-alert='55']");
      await page.waitForSelector("#social-thread:not([hidden])");
      check(await page.locator("#social-back").isVisible(), "B8: en la publicación abierta desde el aviso no se ve #social-back");
      await page.click("#social-back");
      let avisos = null, enLaLista = false;
      await p.until(async () => {
        avisos = await enAvisos();
        enLaLista = avisos.social && avisos.titulo === "Avisos" && avisos.pulsado === "true" && avisos.aviso;
        return enLaLista;
      }, 4000);
      check(enLaLista, "B8: tras #social-back en la publicación no se ve la lista de avisos de Nexo: " + visto(await mirar(page)) +
        ", Nexo dice «" + avisos.titulo + "» (pulsado: " + avisos.pulsado + ", aviso a la vista: " + (avisos.aviso ? "sí" : "no") +
        "); debería verse la sección social, el título «Avisos» y el aviso en la lista");
      if (!enLaLista) return;
      await volver(p, check, "B8: desde la lista de avisos de Nexo, atrás vuelve a Jugadores", { vista: "players", ventanas: "", servidor: S1 });
    } finally { await p.close(); }
  });

  // B3. Al volver a Jugadores con la lista corta, el observador de tamaño no puede quedarse vivo y saltar cuando la lista crezca minutos después.
  await part("B3 · la página ya no es tan alta", async (check) => {
    const n1 = copy(recorded["GET /api/servers/nexo-1/state"].body);
    const larga = copy(n1);
    larga.players = Array.from({ length: 60 }, (_, i) => ({ ...n1.players[0], uid: "u" + i,
      steam64: String(76561190000000001n + BigInt(i)), name: "Jugador " + i }));
    let corta = false;
    const respuestas = comunes(recorded);
    respuestas["GET /api/servers/" + S1 + "/state"] = () => { const s = copy(larga); if (corta) s.players = s.players.slice(0, 2); return s; };
    const p = await abrir(open, { width: 390, height: 640, touch: true, clock: true, answers: respuestas });
    const { page } = p;
    const marcha = (prueba, ms = 5000) => p.until(async () => { await page.clock.runFor(50); return Boolean(await prueba()); }, ms);
    const refrescar = async () => {
      const antes = p.count("GET /api/servers/" + S1 + "/state");
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await p.until(() => p.count("GET /api/servers/" + S1 + "/state") > antes && p.calls.every((c) => c.done), 5000);
      await page.clock.runFor(100);
      await p.painted();
    };
    try {
      await listo(page, "players");
      // Un paso antes en otra sección deja la vuelta a Jugadores con algo que deshacer y un foco anterior que recuperar.
      for (const id of ["map", "incidents", "players"]) {
        await page.evaluate((v) => document.querySelector("#mobile-nav [data-view=" + v + "]").click(), id);
        await marcha(() => page.evaluate((v) => !document.getElementById("tab-" + v).hidden, id));
      }
      await p.painted();
      const tope = await page.evaluate(() => Math.min(3500, document.documentElement.scrollHeight - innerHeight - 20));
      await page.evaluate((y) => scrollTo(0, y), tope);
      await page.clock.runFor(100);
      await p.painted();
      const bajada = await page.evaluate(() => Math.round(scrollY));
      check(Math.abs(bajada - tope) <= 20, "B3: la lista de Jugadores no se deja bajar a " + tope + " px (se queda en " + bajada + ")");
      if (Math.abs(bajada - tope) > 20) return;
      await page.evaluate(() => document.querySelector("#mobile-nav [data-view=map]").click());
      const enMapa = await hasta(p, { vista: "map", ventanas: "" });
      if (!viva(enMapa) || enMapa.vista !== "map") return check(false, "B3: no se ha podido cambiar al mapa: " + visto(enMapa));
      corta = true;
      await refrescar();
      await page.evaluate(() => document.getElementById("go-back").click());
      const vuelta = await hasta(p, { vista: "players", ventanas: "" });
      if (!viva(vuelta) || vuelta.vista !== "players") return check(false, "B3: no se ha podido volver a Jugadores: " + visto(vuelta));
      await page.clock.runFor(100);
      await p.painted();
      const filas = await page.evaluate(() => document.querySelectorAll("#players-body tr").length);
      check(filas <= 2, "B3: al volver a Jugadores la lista no es la corta (" + filas + " filas en vez de 2): no se puede comprobar el salto");
      if (filas > 2) return;
      await page.evaluate(() => document.getElementById("search").focus());
      await page.clock.runFor(50);
      check((await page.evaluate(() => document.activeElement?.id)) === "search", "B3: no se puede dejar el foco en el buscador de Jugadores para probar la espera");
      await p.advance(120000, 1000);
      await p.painted();
      corta = false;
      await refrescar();
      const crecio = await marcha(() => page.evaluate(() => document.querySelectorAll("#players-body tr").length > 20), 5000);
      await p.painted(); await p.painted();
      const a = await mirar(page);
      check(crecio && a && a.vista === "players", "B3: la lista de Jugadores no vuelve a crecer al refrescar: " + visto(a));
      if (!crecio) return;
      check(Math.abs(a.alto) <= 5, "B3: cuando la lista de Jugadores vuelve a crecer, la página salta sola a " + a.alto +
        " px; debería quedarse arriba (altura 0) donde estaba el usuario");
      check(a.foco === "search", "B3: cuando la lista de Jugadores vuelve a crecer, el foco se pierde de #search y se va a " +
        (a.foco || "nada") + "; debería seguir en el buscador donde escribía el usuario");
    } finally { await p.close(); }
  });

  // B5. Si mientras se espera la incidencia se abre otra ventana, la respuesta que llega tarde no puede abrir la incidencia encima.
  await part("B5 · una ventana que llega tarde", async (check) => {
    let soltar;
    const lento = { promise: new Promise((done) => { soltar = done; }) };
    const respuestas = { ...comunes(recorded),
      "GET /api/chatty/channels": { enabled: true, channels: [{ id: 1, login: "streamer", enabled: true }] },
      "GET /api/chatty/accounts": { accounts: [] },
      "GET /api/chatty/present": { present: [] },
      "GET /api/chatty/events": { events: [] },
      "GET /api/chatty/matches": { matches: [{ id: 1, server_id: S1, incident_id: 777, kind: "stream", twitch_login: "streamer",
        player_name: "Ana", steam64: ANA, matched_at: "2026-12-21T21:00:00Z", detail: "test" }] },
      ["GET /api/servers/" + S1 + "/incidents"]: () => lento.promise,
    };
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: respuestas });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("chatty");
      await page.waitForSelector("#chatty-matches-body [data-match-incident='777']");
      await page.click("#chatty-matches-body [data-match-incident='777']");
      const pidio = await p.until(() => p.calls.some((c) => c.path === "/api/servers/" + S1 + "/incidents" && !c.done), 3000);
      check(pidio, "B5: al pulsar la incidencia de Chatty no se llega a pedir su detalle (no hay respuesta que retener)");
      if (!pidio) return;
      await page.tap("#mobile-more");
      await page.waitForSelector("#mobile-sections[open]");
      soltar({ incidents: [{ id: 777, source: "central", server_id: S1, rule: "read_only", severity: "critical", state: "open",
        title: "Test", first_iso: "2026-12-21T20:00:00Z", last_iso: "2026-12-21T21:00:00Z", entity: { kind: "mod", id: "m", name: "Mod" } }] });
      await page.waitForFunction(() => {
        const b = document.querySelector("#chatty-matches-body [data-match-incident='777']");
        return b && !b.disabled && b.getAttribute("aria-busy") === "false";
      });
      const a = await mirar(page);
      check(a && a.vivo && a.ventanas === "mobile-sections", "B5: al llegar la respuesta de la incidencia con «Más» abierto, se abre algo encima: se ve " +
        visto(a) + "; debería seguir solo «Más» abierto (ventanas abiertas: mobile-sections)");
    } finally { await p.close(); }
  });

  // B3. «Ver en el mapa» desde una bandera abierta en el propio mapa no puede dejar su buscador con el nombre de la bandera al volver dos atrás.
  await part("B3 · el filtro del mapa", async (check) => {
    const p = await abrir(open, { width: 1440, height: 900, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await p.tab("map"); await listo(page, "map");
      await page.waitForSelector("#markers .marker.flag", { state: "visible" });
      await page.click("#map-side-tab-players");
      await page.fill("#map-player-query", "mi-busqueda");
      await page.click("#markers .marker.flag");
      await page.waitForSelector("#detail[open]");
      const titulo = await page.locator("#detail-title").innerText();
      check(titulo === "Nexo", "B3: al pulsar la bandera del mapa se abre la ficha del grupo «Nexo», no «" + titulo + "»");
      await page.click("#detail [data-map-group]");
      await page.waitForFunction(() => !document.getElementById("detail").open);
      const enMapa = await mirar(page);
      check(enMapa && enMapa.vista === "map" && !enMapa.ventanas, "B3: «Ver en el mapa» debería dejar Mapa sin ventanas; se ve " + visto(enMapa));
      if (!viva(await volver(p, check, "B3: de «Ver en el mapa», un atrás vuelve a la ficha de la bandera en el mapa", { vista: "map", ventanas: "detail" }))) return;
      const a = await volver(p, check, "B3: y el siguiente atrás vuelve a Mapa con el filtro que había al principio", { vista: "map", ventanas: "" });
      if (!viva(a)) return;
      const filtro = await page.inputValue("#map-player-query");
      check(filtro === "mi-busqueda", "B3: tras dos atrás, #map-player-query tiene «" + filtro + "» y debería tener «mi-busqueda», el filtro del principio");
    } finally { await p.close(); }
  });

  // B11. El nombre de #go-back tiene que decir la ficha a la que lleva, también cuando es una incidencia o una tarea.
  await part("B11 · el nombre con una incidencia o una tarea", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p;
    const nombreDice = async (texto) => { let dicho = ""; await p.until(async () => { dicho = await nombreDe(page, "#go-back"); return dicho === texto; }, 3000); return dicho; };
    try {
      await listo(page, "players");
      await p.tab("incidents"); await listo(page, "incidents");
      await page.locator("#incidents-body [data-focus^='incident:']").first().click();
      await page.waitForSelector("#incident-detail[open]");
      await page.click("#incident-profile");
      await page.waitForSelector("#detail[open]");
      const conIncidencia = await nombreDice("Volver a la incidencia");
      check(conIncidencia === "Volver a la incidencia", "B11: con la ficha de un jugador abierta desde una incidencia, #go-back se llama «" + conIncidencia +
        "» y debería llamarse «Volver a la incidencia»");
      await page.click("#detail-close");
      await page.waitForSelector("#detail", { state: "hidden" });
      await page.click("#incident-dismiss");
      await page.waitForFunction(() => !document.getElementById("incident-detail").open);
      await p.tab("tasks"); await listo(page, "tasks");
      await page.click("#task-open-7");
      await page.waitForSelector("#task-detail[open]");
      await page.click("#task-edit");
      await page.waitForSelector("#task-editor[open]");
      const conTarea = await nombreDice("Volver a la tarea");
      check(conTarea === "Volver a la tarea", "B11: con el editor abierto encima de una tarea, #go-back se llama «" + conTarea +
        "» y debería llamarse «Volver a la tarea»");
    } finally { await p.close(); }
  });

  // B10. Tras recargar con dos fichas detrás que ya no se pueden abrir, dos pulsaciones muy seguidas de #go-back no pueden sacar de la web.
  await part("B10 · dos atrás seguidos sobre pasos que ya no están", async (check) => {
    const p = await abrir(open, { width: 390, height: 844, touch: true, answers: comunes(recorded) });
    const { page } = p;
    try {
      await listo(page, "players");
      await page.locator("#players-body [data-card='" + ANA + "']").click();
      await page.waitForSelector("#detail[open]");
      await page.waitForFunction(() => document.getElementById("detail-kind").textContent.includes("jugador"));
      await page.locator("#detail [data-group-card]").first().click();
      await page.waitForFunction(() => document.getElementById("detail-kind").textContent.includes("grupo"));
      await page.locator("#detail [data-map-group]").first().click();
      await page.waitForFunction(() => !document.getElementById("tab-map").hidden && !document.getElementById("detail").open);
      await listo(page, "map");
      await page.reload();
      await enMarcha(page); await marcar(page);
      await listo(page, "map");
      let nombre = "";
      await p.until(async () => { nombre = await nombreDe(page, "#go-back"); return nombre === "Volver a Jugadores"; }, 2500);
      check(nombre === "Volver a Jugadores", "B10: tras recargar en Mapa con dos fichas detrás que ya no se pueden abrir, #go-back se llama «" + nombre +
        "» y debería llamarse «Volver a Jugadores»");
      if (nombre !== "Volver a Jugadores") return;
      // La segunda pulsación llega mientras el navegador aún salta las dos fichas perdidas: se dispara con el primer popstate, como un dedo rápido.
      await page.evaluate(() => {
        const boton = document.getElementById("go-back");
        let veces = 0;
        window.addEventListener("popstate", () => { if (veces++ === 0) boton.click(); });
        boton.click();
      });
      const salio = await p.until(async () => { const a = await mirar(page); return Boolean(a) && !a.vivo; }, 2000);
      const a = await mirar(page);
      check(!salio && viva(a), "B10: tras recargar con dos fichas detrás, dos pulsaciones seguidas de #go-back han sacado de la web; debería seguir en el panel, en Jugadores: se ve " +
        visto(a));
      if (salio || !viva(a)) return;
      check(a.vista === "players" && !a.ventanas, "B10: tras las dos pulsaciones seguidas de #go-back debería verse Jugadores sin ventanas; se ve " + visto(a));
    } finally { await p.close(); }
  });
});

// Espera a que una foto de `mirar` cumpla lo esperado (sin dar a atrás); para lo que llega por el botón #go-back o en dos tiempos.
async function hasta(p, esperado, ms = 5000) {
  let a = null;
  await p.until(async () => { if (p.reloj) await p.page.clock.runFor(50); a = await mirar(p.page); return Boolean(a) && (!a.vivo || cumple(a, esperado)); }, ms);
  return (await mirar(p.page)) || a || { vivo: false, vista: "", servidor: "", ventanas: "", historia: "", alto: 0, foco: "" };
}
