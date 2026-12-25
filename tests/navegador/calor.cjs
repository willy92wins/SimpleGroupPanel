// Prueba de navegador de la parte 12 de CONTRATOS.md: el mapa de calor, primera mitad (K1 a K9 y K18).
"use strict";
const zlib = require("node:zlib");
const { bench, deferred, HANG, DOWN, ANA, BERTO, copy } = require("./banco.cjs");
const { W, HOUR, FINE, NOW, VIEWS, MAP, HEAT, WOLVES, NAMELESS, SITES, decode, encode, answer, respond, openHeat, settled, spot, ink } = require("./calor-datos.cjs");

const HEAT_KEY = "GET " + HEAT;
const flat = (text) => String(text ?? "").replace(/\s+/g, " ").trim();
const low = (text) => flat(text).toLowerCase();
const text = (p, sel) => p.page.locator(sel).first().innerText().then(flat);
const count = (p, sel) => p.page.locator(sel).count();
const shown = (p, sel) => p.page.locator(sel).first().isVisible().catch(() => false);
const press = (p, sel) => p.page.locator(sel).first().click();
const enter = async (p, sel) => { await press(p, sel); await settled(p); };
const escape = (value) => String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// Un entero con separador de miles o sin él.
const numAlt = (n) => [...new Set([String(Math.abs(Math.round(n))), Math.abs(Math.round(n)).toLocaleString("es-ES", { useGrouping: "always" })])].map(escape).join("|");
const numbers = (value) => [...String(value).matchAll(/(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d+))?/g)]
  .map((m) => Number(m[1].replace(/\./g, "") + (m[2] ? "." + m[2] : "")));
const containsNumber = (value, expected, margin = 0) => numbers(value).some((n) => Math.abs(n - expected) <= margin);
const has = (value, needle) => low(value).includes(low(needle));
const localTime = new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Madrid" });
const clipboard = () => Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { (window.__copied ??= []).push(t); } } });
const copied = (page) => page.evaluate(() => window.__copied || []);

// Horas jugadas tal como se esperan del contrato K8: menos de una hora en minutos, el resto en horas; un entero de margen.
function checkDuration(check, where, value, seconds, label) {
  const minutes = seconds / 60, hours = seconds / 3600;
  if (seconds < 3600) {
    const min = [...String(value).matchAll(/(\d+(?:,\d+)?)\s*min(?!\w)/gi)].map((m) => Number(m[1].replace(",", ".")));
    check(min.length && min.some((n) => Math.abs(n - minutes) <= 1), `${where}: se esperaba un tiempo de ${minutes.toFixed(0)} min y dice «${flat(value)}»${label ? " (" + label + ")" : ""}`);
  } else {
    const h = [...String(value).matchAll(/(\d+(?:,\d+)?)\s*h(?![a-záéíóúñ])/gi)].map((m) => Number(m[1].replace(",", ".")));
    check(h.length && h.some((n) => Math.abs(n - hours) <= 1), `${where}: se esperaba un tiempo de ${hours.toFixed(1)} h y dice «${flat(value)}»${label ? " (" + label + ")" : ""}`);
  }
}
function checkPlayers(check, where, value, players, { distinct = false } = {}) {
  if (players == null) {
    check(!/jugador/i.test(value), `${where}: con players: null no debería decir cuántos jugadores hay; dice «${flat(value)}»`);
    return;
  }
  const one = players === 1;
  const re = new RegExp(`(${numAlt(players)})\\s+${one ? "jugador(?!es)" : "jugadores"}`, "i");
  check(re.test(value), `${where}: se esperaba «${one ? "1 jugador" : players + " jugadores"}» y dice «${flat(value)}»`);
  if (distinct && !one) check(/jugadores distintos/i.test(value), `${where}: se esperaba «jugadores distintos» y dice «${flat(value)}»`);
  if (one) check(!/1\s+jugadores/i.test(value), `${where}: «1 jugador» no puede ir en plural: «${flat(value)}»`);
}

// Lo que dice una fila de la lista: el número, dónde está y los dos datos.
function whereExpected(place) {
  if (!place.base) return [place.x, place.z];
  return place.base.name.startsWith("#TEMP#") ? /grupo sin nombre/i : new RegExp(escape(place.base.name), "i");
}
function checkWhere(check, where, row, place) {
  const expected = whereExpected(place);
  if (Array.isArray(expected)) {
    check(containsNumber(row, expected[0], 1) && containsNumber(row, expected[1], 1), `${where}: se esperaban las coordenadas ${expected.join(" · ")} y dice «${flat(row)}»`);
  } else check(expected.test(row), `${where}: se esperaba «${place.base.name.startsWith("#TEMP#") ? "Grupo sin nombre" : "Base de " + place.base.name}» y dice «${flat(row)}»`);
}

// ---------------------------------------------------------------- K6: capturas y muestras
function decodePng(buffer) {
  let at = 8, width = 0, height = 0, type = 0;
  const data = [];
  while (at < buffer.length) {
    const length = buffer.readUInt32BE(at), name = buffer.toString("latin1", at + 4, at + 8), chunk = buffer.subarray(at + 8, at + 8 + length);
    if (name === "IHDR") { width = chunk.readUInt32BE(0); height = chunk.readUInt32BE(4); type = chunk[9]; if (chunk[8] !== 8 || chunk[12]) throw new Error("PNG no soportado"); }
    else if (name === "IDAT") data.push(chunk);
    at += 12 + length;
  }
  const channels = type === 6 ? 4 : type === 2 ? 3 : 0;
  if (!channels) throw new Error("PNG con tipo " + type);
  const raw = zlib.inflateSync(Buffer.concat(data)), stride = width * channels, out = Buffer.alloc(width * height * 4);
  let prev = Buffer.alloc(stride);
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)], line = Buffer.from(raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1)));
    for (let i = 0; i < stride; i++) {
      const a = i >= channels ? line[i - channels] : 0, b = prev[i], c = i >= channels ? prev[i - channels] : 0;
      if (filter === 1) line[i] = (line[i] + a) & 255;
      else if (filter === 2) line[i] = (line[i] + b) & 255;
      else if (filter === 3) line[i] = (line[i] + ((a + b) >> 1)) & 255;
      else if (filter === 4) {
        const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
        line[i] = (line[i] + (pa <= pb && pa <= pc ? a : pb <= pc ? b : c)) & 255;
      }
    }
    for (let x = 0; x < width; x++) {
      out[(y * width + x) * 4] = line[x * channels];
      out[(y * width + x) * 4 + 1] = line[x * channels + 1];
      out[(y * width + x) * 4 + 2] = line[x * channels + 2];
      out[(y * width + x) * 4 + 3] = channels === 4 ? line[x * channels + 3] : 255;
    }
    prev = line;
  }
  return { width, height, data: out };
}
function pngStats(png) {
  let lum = 0, sat = 0, n = 0;
  for (let i = 0; i < png.data.length; i += 4) {
    const r = png.data[i], g = png.data[i + 1], b = png.data[i + 2];
    lum += 0.2126 * r + 0.7152 * g + 0.0722 * b;
    sat += Math.max(r, g, b) - Math.min(r, g, b);
    n++;
  }
  return { lum: lum / n, sat: sat / n, width: png.width, height: png.height };
}
// Estadística del color de #heat-layer en una ventana (en píxeles de CSS) alrededor de un punto del mundo.
const patch = (p, x, z, radius = 2) => p.page.evaluate(([a, b, r]) => {
  const canvas = document.querySelector("#heat-layer"), box = canvas.getBoundingClientRect(), stage = document.querySelector("#map-stage").getBoundingClientRect(), view = mapView();
  if (!canvas.width || !box.width) return null;
  const at = project(view, a, b), k = canvas.width / box.width, cx = Math.floor((stage.left + at.x - box.left) * k), cy = Math.floor((stage.top + at.y - box.top) * k);
  const ctx = canvas.getContext("2d"), d = ctx.getImageData(Math.max(0, cx - r), Math.max(0, cy - r), 2 * r + 1, 2 * r + 1).data;
  let alpha = 0, rSum = 0, gSum = 0, bSum = 0, n = 0;
  for (let i = 0; i < d.length; i += 4) { alpha = Math.max(alpha, d[i + 3]); rSum += d[i]; gSum += d[i + 1]; bSum += d[i + 2]; n++; }
  const rr = rSum / n, gg = gSum / n, bb = bSum / n;
  return { alpha, r: rr, g: gg, b: bb, lum: 0.2126 * rr + 0.7152 * gg + 0.0722 * bb };
}, [x, z, radius]);
const heatCalls = (p, base = "/api/servers/nexo-1/heat") => p.calls.filter((c) => c.path === base);
const askedOf = (call) => new URLSearchParams(call.search);

function sampleLine(p, points) {
  return p.page.evaluate((list) => {
    const canvas = document.querySelector("#heat-layer"), box = canvas.getBoundingClientRect(), stage = document.querySelector("#map-stage").getBoundingClientRect(), view = mapView(), k = canvas.width / box.width;
    const ctx = canvas.getContext("2d");
    return list.map(([x, z]) => {
      const at = project(view, x, z), cx = Math.floor((stage.left + at.x - box.left) * k), cy = Math.floor((stage.top + at.y - box.top) * k);
      if (cx < 0 || cy < 0 || cx >= canvas.width || cy >= canvas.height) return null;
      const d = ctx.getImageData(Math.max(0, cx - 1), Math.max(0, cy - 1), 3, 3).data;
      let alpha = 0, r = 0, g = 0, b = 0, n = 0;
      for (let i = 0; i < d.length; i += 4) { alpha = Math.max(alpha, d[i + 3]); r += d[i]; g += d[i + 1]; b += d[i + 2]; n++; }
      const lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / n;
      return alpha / 255 * lum;
    });
  }, points);
}

// Lo clara que se ve en la ventana una zona del mundo sin calor encima.
async function tone(p, x0, z0, x1, z1) {
  await p.page.mouse.move(5, 5);
  await p.frame(); await p.painted();
  const [left, bottom] = await spot(p, x0, z0), [right, top] = await spot(p, x1, z1);
  return pngStats(decodePng(await p.page.screenshot({ clip: { x: Math.ceil(left), y: Math.ceil(top), width: Math.floor(right - left), height: Math.floor(bottom - top) } })));
}
const light = ([r, g, b, a]) => (.2126 * r + .7152 * g + .0722 * b) * a / 255;
// Lo apagada que se ve la lista.
const faded = (p) => p.page.evaluate(() => { let o = 1; for (let n = document.querySelector("#heat-list"); n; n = n.parentElement) o *= Number(getComputedStyle(n).opacity); return o; });

// Sube lo que vale un sitio: las celdas de su rejilla y su dato.
function boostSite(body, index, factor) {
  const place = body.picture.places[index], grid = body.picture.grid, cols = grid.cols, values = new Map(), decoded = decode(grid);
  for (const [i, v] of decoded) values.set(i, v);
  const cx = Math.floor(place.x / grid.size), cz = Math.floor(place.z / grid.size);
  for (const [i, v] of values) {
    const ix = i % cols, iz = Math.floor(i / cols);
    if (Math.abs(ix - cx) <= 3 && Math.abs(iz - cz) <= 3) values.set(i, v * factor);
  }
  grid.cells = encode(values);
  if (body.view === "zones" || body.view === "spawns") place.seconds *= factor;
  else if (body.view === "loot") { place.visits *= factor; place.objects *= factor; }
  else if (body.view === "fights") { place.kills *= factor; place.hits *= factor; }
  return body;
}

bench("EL MAPA DE CALOR (K1 a K9 y K18)", async ({ open: rawOpen, check, part: rawPart, recorded }) => {
  // Cierra siempre los paneles abiertos en cada parte, también si la parte se para (por ejemplo, si el panel no tiene la pestaña).
  const panels = [];
  const open = async (options) => { const panel = await rawOpen(options); panels.push(panel); return panel; };
  const part = (label, run) => rawPart(label, async (check) => {
    try { await run(check); }
    finally { for (const panel of panels.splice(0)) await panel.close().catch(() => {}); }
  });

  // ---------------------------------------------------------------- K1
  await part("K1", async (check) => {
    const p = await openHeat(open, { terrain: true }), { page } = p;
    check(await page.locator("#map-tabs").getAttribute("role") === "tablist", "la cabecera del mapa no tiene #map-tabs con role=tablist");
    check(await shown(p, "#map-tabs"), "no se ve #map-tabs en la tarjeta del mapa");
    const terrain = await text(p, "#map-tab-terrain"), heat = await text(p, "#map-tab-heat");
    check(has(terrain, "Terreno del servidor") && has(heat, "Mapa de calor"), `las pestañas deberían decir «Terreno del servidor» y «Mapa de calor»; dicen «${terrain}» y «${heat}»`);
    check(await page.locator("#map-tab-terrain").getAttribute("aria-selected") === "true" && await page.locator("#map-tab-heat").getAttribute("aria-selected") === "false", "de entrada debería estar elegido el terreno");
    check(await shown(p, "#markers .marker"), "de entrada no se ven los marcadores del terreno");
    await p.frame(); await p.painted();
    check(heatCalls(p).length === 0, `de entrada no se debería pedir /heat hasta pulsar la pestaña; se ha pedido ${heatCalls(p).length} vez/veces`);
    await page.locator("#map-tab-terrain").focus();
    await page.keyboard.press("ArrowRight");
    check(await p.until(() => heatCalls(p).length > 0), "con la flecha derecha debería pasar a «Mapa de calor» y pedir /heat");
    check(await page.evaluate(() => document.activeElement?.id) === "map-tab-heat", "la flecha derecha debería llevar el foco a #map-tab-heat");
    check(await page.locator("#map-tab-heat").getAttribute("aria-selected") === "true" && await page.locator("#map-tab-terrain").getAttribute("aria-selected") === "false", "tras la flecha derecha debería quedar elegido «Mapa de calor»");
    await page.keyboard.press("ArrowLeft");
    check(await p.until(async () => (await page.locator("#map-tab-terrain").getAttribute("aria-selected")) === "true"), "con la flecha izquierda debería volver a «Terreno del servidor»");
    check(await page.evaluate(() => document.activeElement?.id) === "map-tab-terrain", "la flecha izquierda debería dejar el foco en #map-tab-terrain");
    await p.close();

    // En el panel local no hay pestañas: queda el título de siempre.
    const base = "GET /api/servers/nexo-1/";
    const local = await open({ answers: { "GET /api/servers": { status: 404, body: {} }, "GET /api/state": recorded[base + "state"].body, "GET /api/server-events": { events: [] }, "GET /api/map": recorded[base + "map"].body } });
    await local.tab("map");
    await local.page.waitForSelector("#markers button", { state: "attached" });
    check(await local.page.locator("#map-tabs:visible").count() === 0, "en el panel local no debería haber pestañas (#map-tabs a la vista)");
    check(!(await local.page.locator("#map-tab-heat:visible").count()), "en el panel local no debería verse la pestaña «Mapa de calor»");
    const title = await local.page.evaluate(() => [...document.querySelectorAll("#tab-map .map-card .card-bar h2, #tab-map .map-card .card-bar #map-tabs")].filter((n) => n.getClientRects().length).map((n) => n.innerText).join(" "));
    check(has(title, "Terreno del servidor"), `en el panel local debería quedar el título «Terreno del servidor»; se lee «${flat(title)}»`);
    await local.close();
  });

  // ---------------------------------------------------------------- K2
  await part("K2 · medir distancias", async (check) => {
    const p = await openHeat(open, { terrain: true }), { page } = p;
    await p.press("#map-measure");
    for (const point of ["100, 100", "400, 500"]) {
      await page.fill("#map-coordinate-input", point);
      await p.press("#map-coordinate-go");
    }
    check(await text(p, "#map-distance") === "500 m", "el terreno debería mostrar 500 m");
    await p.press("#map-tab-heat");
    await settled(p);
    check(!await shown(p, "#map-measure") && !await shown(p, "#map-distance"), "el mapa de calor no debe mostrar la medición del terreno");
    check(await text(p, "#map-coordinate-go") === "Ir a coordenadas", "el buscador debería volver a localizar puntos");
    await p.press("#map-tab-terrain");
    check(await shown(p, "#map-measure") && await page.getAttribute("#map-measure", "aria-pressed") === "false", "al volver al terreno, medir debe estar disponible y desactivado");
  });

  await part("K2 · pasar", async (check) => {
    const p = await openHeat(open, { terrain: true, init: clipboard }), { page } = p;
    // Un filtro de eventos, la pestaña «Jugadores», un marcador elegido y una capa apagada antes de pasar al calor.
    await page.locator('#event-filters label[data-category="item"]').click();
    await page.locator("#map-side-tab-players").click();
    await page.waitForSelector("#map-player-list li");
    await page.locator("#map-player-list .map-player").first().click();
    await page.waitForSelector("#event-pin:not([hidden]) .pin-label");
    const chosen = await page.evaluate(() => document.querySelector("#map-player-list .map-player[aria-current=true]")?.closest("li")?.querySelector(".map-player-name")?.textContent);
    check(!!chosen, "no se pudo dejar un marcador elegido en el terreno");
    await page.locator('#map-layers input[data-layer="unknown"]').uncheck();
    await page.locator("#zoom-in").click();
    await p.frame();
    // La caja del mapa cambia de tamaño al salir los mandos: lo que no se mueve es el punto del mundo que está en su centro, ni el acercamiento.
    const camera = async () => {
      const [x0, y0] = await spot(p, 0, 0), [x1, y1] = await spot(p, W, W), box = await page.locator("#map-stage").boundingBox();
      return { x: (box.x + box.width / 2 - x0) / (x1 - x0) * W, z: (y0 - box.y - box.height / 2) / (y0 - y1) * W, zoom: await text(p, "#zoom-level") };
    };
    const same = (a, b) => Math.hypot(a.x - b.x, a.z - b.z) < 30 && a.zoom === b.zoom;
    const before = await camera();
    check(Math.hypot(before.x - W / 2, before.z - W / 2) > 500, `antes de pasar, el mapa no está en el centro de siempre: ${JSON.stringify(before)}`);
    await enter(p, "#map-tab-heat");
    const heat = await camera();
    check(same(before, heat), `al pasar al calor, la cámara se ha movido: ${JSON.stringify(before)} → ${JSON.stringify(heat)}`);
    check(await shown(p, "aside#heat-side"), "con el calor no se ve aside#heat-side");
    const shownMarkers = await page.evaluate(() => [...document.querySelectorAll("#markers .marker")].filter((n) => n.checkVisibility && n.checkVisibility() && n.getClientRects().length).length);
    check(shownMarkers === 0, `con el calor no se deberían ver los marcadores; se ven ${shownMarkers}`);
    for (const sel of [".server-events", ".layers"]) check(!(await shown(p, sel)), `con el calor no se debería ver «${sel === ".layers" ? "Capas y leyenda" : "el lateral de eventos y jugadores"}»`);
    check(await shown(p, "#heat-layer"), "con el calor no se ve canvas#heat-layer");
    await enter(p, "#map-tab-terrain");
    check(await page.locator('#map-layers input[data-layer="unknown"]').isChecked() === false, "al volver al terreno, la capa apagada no sigue apagada");
    check(await page.locator('#event-filters input[value="item"]').isChecked() === false, "al volver al terreno, el filtro de eventos no sigue igual");
    check(await page.locator("#map-side-tab-players").getAttribute("aria-selected") === "true" && await shown(p, "#map-side-players"), "al volver al terreno no sigue elegida la pestaña «Jugadores» del lateral");
    check(await page.evaluate((name) => { const row = document.querySelector("#map-player-list .map-player[aria-current=true]")?.closest("li"); return !!row && row.querySelector(".map-player-name")?.textContent === name; }, chosen) && await shown(p, "#event-pin .pin-label"), "al volver al terreno no sigue elegido el mismo marcador");
    const back = await camera();
    check(same(before, back), `al volver al terreno, la cámara no es la misma: ${JSON.stringify(before)} → ${JSON.stringify(back)}`);
    check(await shown(p, ".layers") && await shown(p, ".server-events") && !(await shown(p, "#heat-side")), "al volver al terreno no vuelven «Capas y leyenda» y el lateral");
    // Con todo el mapa a la vista y nadie elegido.
    await page.locator("#fit-map").click(); await page.keyboard.press("Escape"); await p.frame();
    const markers = () => page.evaluate(() => [...document.querySelectorAll("#markers .marker")].filter((n) => n.checkVisibility() && n.getClientRects().length).length), those = await markers();
    await enter(p, "#map-tab-heat");
    check(those > 0 && await markers() === 0, `con el calor no se ven los marcadores: ${those} en el terreno y ${await markers()} en el calor`);
    await p.close();
  });

  await part("K2 · desde otras secciones", async (check) => {
    const base = "GET /api/servers/nexo-1/";
    const history = { server_id: "nexo-1", steam64: ANA, name: "Ana", retention_days: 30, since: 1797930000, until: 1797931200, track_since: 1797930000, truncated: false,
      sessions: [], track: [], events: [], cuts: [], guesses: [], days: [], runs: [], steps: [] };
    const p = await openHeat(open, { answers: { [base + "players/" + ANA + "/history"]: history } }), { page } = p;
    // «Ver en el mapa» desde la ficha de un grupo.
    await p.tab("groups");
    await page.waitForSelector('#groups-body [data-group-card]');
    await page.locator("#groups-body [data-group-card]").first().click();
    await page.waitForSelector("#detail[open]");
    const mapButton = page.locator("#detail [data-map-group]").first();
    check(await mapButton.count() > 0, "la ficha del grupo no tiene «Ver en el mapa»");
    await mapButton.click();
    check(await p.until(async () => await page.locator("#tab-map").isVisible() && await page.evaluate(() => [...document.querySelectorAll("#markers .marker")].some((m) => m.getClientRects().length && m.checkVisibility()))), "«Ver en el mapa» debería llevar al terreno");
    check(await page.locator("#map-tab-terrain").getAttribute("aria-selected") === "true" && !(await shown(p, "#heat-side")), "«Ver en el mapa» debería abrir el terreno y no el calor");
    // «Ver historia» desde la ficha de un jugador.
    await enter(p, "#map-tab-heat");
    await p.tab("players");
    await page.waitForSelector("#players-body .row-link");
    await page.locator("#players-body .row-link").first().click();
    await page.waitForSelector("#detail[open] #detail-overview");
    const historyButton = page.locator('#detail-overview [data-player-action="history"]').first();
    check(await historyButton.count() > 0, "la ficha del jugador no tiene «Ver historia»");
    await historyButton.click();
    check(await p.until(() => shown(p, "#map-history") && shown(p, "#tab-map")), "«Ver historia» debería llevar al terreno con la historia");
    check(await page.locator("#map-tab-terrain").getAttribute("aria-selected") === "true" && !(await shown(p, "#heat-side")), "«Ver historia» debería abrir el terreno y no el calor");
    // Un evento desde Eventos.
    await page.locator("#history-exit").click();
    await enter(p, "#map-tab-heat");
    await p.tab("events");
    await page.waitForSelector("#events-body .event-point");
    await page.locator("#events-body .event-point").first().click();
    check(await p.until(async () => await page.locator("#tab-map").isVisible() && await shown(p, "#event-pin .pin-label")), "localizar un evento desde Eventos debería llevar al terreno");
    check(await page.locator("#map-tab-terrain").getAttribute("aria-selected") === "true" && !(await shown(p, "#heat-side")), "un evento desde otra sección debería abrir el terreno y no el calor");
    await p.close();
  });

  await part("K2 · historia", async (check) => {
    const history = { server_id: "nexo-1", steam64: ANA, name: "Ana", retention_days: 30, since: NOW - 7200, until: NOW, track_since: NOW - 7200, truncated: false, sessions: [], track: [], events: [], cuts: [], guesses: [], days: [], runs: [], steps: [] };
    const path = (steam) => "GET /api/servers/nexo-1/players/" + steam + "/history";
    for (const [width, two, tabs] of [[390, false, false], [390, true, false], [1440, false, false], [1440, true, true]]) {
      const p = await openHeat(open, { width, height: 844, touch: width < 800, answers: { [path(ANA)]: history, [path(BERTO)]: { ...history, steam64: BERTO, name: "Berto" } } });
      await p.page.evaluate(([a, b]) => enterHistory(a, "Ana", null, b && { steam: b, name: "Berto" }), [ANA, two ? BERTO : null]);
      await p.until(() => shown(p, "#map-history")); await p.frame();
      const where = `${width} px, ${two ? "comparando dos" : "un jugador"}`;
      check(!(await shown(p, "#heat-side")), `${where}: en la historia no se ve el calor`);
      check(await shown(p, "#map-tabs") === tabs, `${where}: las pestañas ${tabs ? "tienen que verse" : "no salen en la historia"}`);
      if (tabs) {
        await press(p, "#map-tab-heat");
        check(await p.until(async () => await shown(p, "#heat-side") && !await shown(p, "#map-history")), `${where}: «Mapa de calor» sale de la historia`);
        await enter(p, "#map-tab-terrain");
      } else await press(p, "#history-exit");
      await p.frame();
      check(!(await shown(p, "#map-history")) && !(await shown(p, "#heat-side")) && await shown(p, "#map-tabs") && await shown(p, "#markers .marker"), `${where}: al salir queda el terreno, con sus pestañas y sus marcadores`);
      check(has(await p.page.locator("#fit-map").innerText(), "Encuadrar todo"), `${where}: al salir, «Encuadrar todo» dice lo de siempre`);
      await p.close();
    }
  });

  await part("K2 · mandos", async (check) => {
    const p = await openHeat(open, { init: clipboard }), { page } = p;
    // Arrastrar.
    const stage = await page.locator("#map-stage").boundingBox(), mid = [stage.x + stage.width / 2, stage.y + stage.height / 2];
    const a0 = await spot(p, SITES[3].x, SITES[3].z);
    await page.mouse.move(mid[0], mid[1]);
    await page.mouse.down();
    await page.mouse.move(mid[0] + 60, mid[1] + 40, { steps: 6 });
    await page.mouse.up();
    await p.frame();
    const a1 = await spot(p, SITES[3].x, SITES[3].z);
    check(Math.hypot(a1[0] - a0[0] - 60, a1[1] - a0[1] - 40) <= 3, `arrastrar con el calor debería mover el mapa 60, 40 px; se ha movido ${(a1[0] - a0[0]).toFixed(1)}, ${(a1[1] - a0[1]).toFixed(1)}`);
    // Rueda.
    const zoom0 = await page.locator("#zoom-level").innerText();
    await page.mouse.move(mid[0], mid[1]);
    await page.mouse.wheel(0, -100);
    check(await p.until(async () => (await page.locator("#zoom-level").innerText()) !== zoom0), "la rueda no acerca con el calor");
    // #zoom-in y #fit-map.
    const zoom1 = await page.locator("#zoom-level").innerText();
    await page.locator("#zoom-in").click();
    check(await p.until(async () => (await page.locator("#zoom-level").innerText()) !== zoom1), "#zoom-in no acerca con el calor");
    await page.locator("#fit-map").click();
    await p.frame();
    const centre = await spot(p, W / 2, W / 2), zoomFit = await page.locator("#zoom-level").innerText();
    check(has(zoomFit, "100") && Math.hypot(centre[0] - mid[0], centre[1] - mid[1]) < 3, `#fit-map debería encuadrar todo (centro en ${mid.map((n) => n.toFixed(0))} y zoom 100 %); centro ${centre.map((n) => n.toFixed(0))}, zoom «${zoomFit}»`);
    // Ir a coordenadas y copiar.
    await page.locator("#map-coordinate-input").fill("4000, 12000");
    await page.locator("#map-coordinate-go").click();
    await p.frame();
    const at = await spot(p, 4000, 12000);
    check(Math.hypot(at[0] - mid[0], at[1] - mid[1]) < 4, `«Ir a coordenadas» no lleva a X 4000 · Z 12000 con el calor: cae en ${at.map((n) => n.toFixed(0))}`);
    await page.locator("#map-copy-coordinates").click();
    check((await copied(page)).at(-1) === "4000, 12000", "el botón de copiar coordenadas no copia con el calor: " + JSON.stringify(await copied(page)));
    await p.close();
  });

  // ---------------------------------------------------------------- K3
  await part("K3", async (check) => {
    const p = await openHeat(open), { page } = p;
    const names = { zones: "Zonas", paths: "Rutas", fights: "Combates", loot: "Saqueo", spawns: "Al aparecer" };
    const modesOf = { zones: ["Más pisadas", "Sin pisar"], paths: ["Caminos", "Viajes"], fights: ["Dónde se pelea", "Quién mata a quién"] };
    check(await page.locator("#heat-views").getAttribute("role") === "group", "#heat-views debería tener role=group");
    check(await count(p, "#heat-views button[data-heat-view]") === 5, `#heat-views debería tener los cinco botones de vista; tiene ${await count(p, "#heat-views button[data-heat-view]")}`);
    for (const [view, name] of Object.entries(names)) {
      const button = page.locator(`#heat-views [data-heat-view="${view}"]`);
      check(await button.count() === 1 && has(await button.innerText(), name), `falta el botón «${name}» (data-heat-view="${view}")`);
    }
    check(await page.locator('#heat-views [data-heat-view="zones"]').getAttribute("aria-pressed") === "true" && await page.locator('#heat-views [data-heat-view="paths"]').getAttribute("aria-pressed") === "false", "de entrada debería estar pulsado «Zonas»");
    const inkAtFirst = {};
    for (const view of VIEWS) {
      await enter(p, `#heat-views [data-heat-view="${view}"]`);
      const asked = p.lastAsked();
      check(asked?.view === view, `al pulsar «${names[view]}» se esperaba view=${view} en la petición; se ha pedido «${asked?.view}»`);
      for (const other of VIEWS) {
        const pressed = await page.locator(`#heat-views [data-heat-view="${other}"]`).getAttribute("aria-pressed");
        check(pressed === String(other === view), `con la vista ${view}, «${names[other]}» tiene aria-pressed=${pressed}`);
      }
      const body = answer({ view, days: 7 });
      const first = view === "paths" ? body.picture.stops[0] : body.picture.places[0];
      const sample = await ink(p, [[first.x, first.z]]);
      check(sample && sample[0] && sample[0][3] > 0, `en la vista ${view} no hay color en el mapa en el primer sitio (${first.x}, ${first.z})`);
      inkAtFirst[view] = sample?.[0];
    }
    for (const a of VIEWS) for (const b of VIEWS) if (a < b) {
      const [p1, p2] = [inkAtFirst[a], inkAtFirst[b]];
      const apart = Math.hypot(p1[0] - p2[0], p1[1] - p2[1], p1[2] - p2[2]);
      const hue = (c) => { const m = (c[0] + c[1] + c[2]) / 3; return [c[0] - m, c[1] - m, c[2] - m]; };
      const [u, v] = [hue(p1), hue(p2)], [nu, nv] = [Math.hypot(...u), Math.hypot(...v)];
      const cosine = nu > 6 && nv > 6 ? (u[0] * v[0] + u[1] * v[1] + u[2] * v[2]) / (nu * nv) : 1;
      check(apart > 24 || cosine < .97, `el color del mapa en ${a} y en ${b} debería ser distinto; son ${JSON.stringify(p1)} y ${JSON.stringify(p2)}`);
    }
    for (const [view, expected] of Object.entries(modesOf)) {
      await enter(p, `#heat-views [data-heat-view="${view}"]`);
      check(await shown(p, "#heat-modes"), `en ${view} debería verse #heat-modes`);
      for (const i of [0, 1]) {
        const button = page.locator(`#heat-modes [data-heat-mode="${i}"]`);
        check(await button.count() === 1 && has(await button.innerText(), expected[i]), `en ${view}, la manera ${i} debería decir «${expected[i]}»; dice «${await button.innerText().catch(() => "")}»`);
      }
      const calls = p.heatCalls().length;
      for (const i of [1, 0]) {
        await page.locator(`#heat-modes [data-heat-mode="${i}"]`).click();
        await p.frame(); await p.painted();
        check(await page.locator(`#heat-modes [data-heat-mode="${i}"]`).getAttribute("aria-pressed") === "true" && await page.locator(`#heat-modes [data-heat-mode="${1 - i}"]`).getAttribute("aria-pressed") === "false", `en ${view}, cambiar a la manera ${i} no actualiza aria-pressed`);
        check(p.heatCalls().length === calls, `cambiar de manera en ${view} no debería pedir nada al central; ha pedido ${p.heatCalls().length - calls}`);
      }
    }
    for (const view of ["loot", "spawns"]) {
      await enter(p, `#heat-views [data-heat-view="${view}"]`);
      check(!(await shown(p, "#heat-modes")), `en ${view} no debería verse #heat-modes`);
    }
    await p.close();
  });

  await part("K3 · la primera manera", async (check) => {
    const p = await openHeat(open), site = answer({ view: "loot", days: 7 }).picture.places[0], look = async () => light((await ink(p, [[site.x, site.z]]))[0]);
    await enter(p, '[data-heat-view="loot"]'); const usual = await look();
    await enter(p, '[data-heat-view="zones"]'); await press(p, '[data-heat-mode="1"]'); await p.frame(); await enter(p, '[data-heat-view="loot"]');
    check(Math.abs(await look() - usual) < 1, `Saqueo se ve igual viniendo de «Sin pisar»: ${usual.toFixed()} y ${(await look()).toFixed()}`);
    for (const view of ["zones", "paths", "fights"]) {
      await enter(p, `[data-heat-view="${view}"]`);
      check(await p.page.locator('[data-heat-mode="0"]').getAttribute("aria-pressed") === "true", `al cambiar de vista, ${view} empieza por la primera manera`);
      await press(p, '[data-heat-mode="1"]'); await p.frame();
    }
    await p.close();
  });

  // ---------------------------------------------------------------- K4
  await part("K4", async (check) => {
    const other = "GET /api/servers/nexo-2/";
    const answers = { "GET /api/servers": ({ recorded: r }) => { const s = copy(r); if (!s.servers.some((x) => x.id === "nexo-2")) s.servers.push({ ...copy(s.servers[0]), id: "nexo-2", name: "Nexo Livonia" }); return s; },
      [other + "map"]: panelMapAnswer(recorded), [other + "state"]: recorded["GET /api/servers/nexo-1/state"].body, [other + "server-events"]: { events: [] },
      [other + "heat"]: respond() };
    const p = await openHeat(open, { answers }), { page } = p;
    check(p.lastAsked()?.days === 7, `de entrada se deberían pedir 7 días; se ha pedido days=${p.lastAsked()?.days}`);
    for (const [d, label] of [["1", "24 h"], ["7", "7 días"], ["30", "30 días"]]) {
      const button = page.locator(`#heat-days [data-heat-days="${d}"]`);
      check(await button.count() === 1 && has(await button.innerText(), label), `falta el botón «${label}» en #heat-days`);
    }
    check(await page.locator('#heat-days [data-heat-days="7"]').getAttribute("aria-pressed") === "true", "de entrada debería estar pulsado «7 días»");
    await enter(p, '#heat-days [data-heat-days="30"]');
    check(p.lastAsked()?.days === 30 && await page.locator('#heat-days [data-heat-days="30"]').getAttribute("aria-pressed") === "true", `«30 días» debería pedir days=30; ha pedido ${p.lastAsked()?.days}`);
    await enter(p, '#heat-days [data-heat-days="1"]');
    check(p.lastAsked()?.days === 1, `«24 h» debería pedir days=1; ha pedido ${p.lastAsked()?.days}`);
    await enter(p, '#heat-days [data-heat-days="30"]');
    // La casilla de bases: etiqueta, sin marcar, y solo en tres vistas.
    const bases = page.locator("#heat-bases");
    check(await shown(p, "#heat-bases"), "en Zonas debería verse la casilla #heat-bases");
    check(await bases.evaluate((n) => n.matches('input[type="checkbox"]')) && await page.locator("#heat-bases").evaluate((n) => /contar las bases/i.test(n.closest("label")?.innerText || "")), "«Contar las bases» debería ser una casilla con esa etiqueta");
    check(!(await bases.isChecked()), "la casilla de bases debería estar sin marcar de entrada");
    for (const [view, seen] of [["paths", false], ["fights", false], ["loot", true], ["spawns", true], ["zones", true]]) {
      await enter(p, `#heat-views [data-heat-view="${view}"]`);
      check(Boolean(await shown(p, "#heat-bases")) === seen, `en ${view} la casilla de bases ${seen ? "debería verse" : "no debería verse"}`);
      check(p.lastAsked()?.days === 30, `el periodo (30 días) no se conserva al pasar a ${view}: days=${p.lastAsked()?.days}`);
    }
    // Bases conservadas al cambiar de vista y pedidas.
    await enter(p, '#heat-views [data-heat-view="loot"]');
    await page.locator("#heat-bases").check();
    await settled(p);
    check(p.lastAsked()?.bases === true, `marcar «Contar las bases» debería pedir bases=1; bases=${p.lastAsked()?.bases}`);
    await enter(p, `#heat-views [data-heat-view="spawns"]`);
    check(p.lastAsked()?.bases === true && await bases.isChecked(), `las bases deberían conservarse al cambiar de vista; bases=${p.lastAsked()?.bases}`);
    // Horas: elegir una y comprobar que aguanta.
    await page.locator('#heat-hours [data-heat-hour="20"]').click();
    await settled(p);
    check(p.lastAsked()?.start === 20 && p.lastAsked()?.end === 21, `elegir la hora 20 debería pedir start=20&end=21; ha pedido ${p.lastAsked()?.start}..${p.lastAsked()?.end}`);
    await enter(p, '#heat-views [data-heat-view="zones"]');
    check(p.lastAsked()?.start === 20 && p.lastAsked()?.end === 21 && p.lastAsked()?.days === 30 && p.lastAsked()?.bases === true, "al cambiar de vista no se conservan las horas, el periodo y las bases: " + JSON.stringify(p.lastAsked()));
    // Ir al terreno y volver.
    await enter(p, "#map-tab-terrain");
    await enter(p, "#map-tab-heat");
    const asked = p.lastAsked();
    check(asked?.view === "zones" && asked?.days === 30 && asked?.start === 20 && asked?.end === 21 && asked?.bases === true, `al ir al terreno y volver no se conserva todo lo elegido: ${JSON.stringify(asked)}`);
    check(await page.locator('#heat-views [data-heat-view="zones"]').getAttribute("aria-pressed") === "true" && await page.locator('#heat-days [data-heat-days="30"]').getAttribute("aria-pressed") === "true" && await page.locator("#heat-bases").isChecked(), "al volver del terreno los botones no marcan lo elegido");
    // Otro servidor y vuelta.
    const otherHeat = "/api/servers/nexo-2/heat";
    const mine = heatCalls(p, "/api/servers/nexo-1/heat").length;
    await page.locator("#server-select").selectOption("nexo-2");
    check(await p.until(() => heatCalls(p, otherHeat).length > 0), "al ir a otro servidor con el calor abierto no se pide su /heat");
    check(askedOf(heatCalls(p, otherHeat).at(-1)).get("tz") === "Europe/Madrid", "al ir a otro servidor, la petición de calor no lleva la zona del navegador");
    await page.locator("#server-select").selectOption("nexo-1");
    check(await p.until(() => heatCalls(p, "/api/servers/nexo-1/heat").length > mine), "al volver del otro servidor no se pide otra vez el calor con lo elegido");
    const backAsked = askedOf(heatCalls(p, "/api/servers/nexo-1/heat").at(-1));
    check(backAsked.get("view") === "zones" && backAsked.get("days") === "30" && backAsked.get("start") === "20" && backAsked.get("end") === "21" && backAsked.get("bases") === "1", "al volver del otro servidor no se conserva lo elegido: " + heatCalls(p, "/api/servers/nexo-1/heat").at(-1).search);
    check(await page.locator('#heat-views [data-heat-view="zones"]').getAttribute("aria-pressed") === "true" && await page.locator('#heat-days [data-heat-days="30"]').getAttribute("aria-pressed") === "true" && await page.locator("#heat-bases").isChecked(), "al volver del otro servidor los botones no marcan lo elegido");
    await p.close();
  });

  await part("K4 · las bases en Rutas", async (check) => {
    const p = await openHeat(open);
    await p.page.locator("#heat-bases").check(); await settled(p);
    for (const view of ["paths", "fights"]) {
      await enter(p, `[data-heat-view="${view}"]`);
      check(p.lastAsked().bases === false && await faded(p) > .95, `con las bases marcadas, ${view} no las pide y se ve sin apagar: ${JSON.stringify(p.lastAsked())}, opacidad ${await faded(p)}`);
    }
    await p.close();
  });

  // ---------------------------------------------------------------- K5
  await part("K5 · una petición", async (check) => {
    const p = await openHeat(open, { terrain: true, clock: true }), { page } = p;
    check(heatCalls(p).length === 0, "la prueba debería empezar sin peticiones de calor");
    await enter(p, "#map-tab-heat");
    check(heatCalls(p).length === 1, `pulsar la pestaña debería pedir una vez; ha pedido ${heatCalls(p).length}`);
    for (const call of heatCalls(p)) check(askedOf(call).get("tz") === "Europe/Madrid", `toda petición debe llevar tz=Europe/Madrid; lleva «${askedOf(call).get("tz")}»`);
    // Cada mando pide una vez (en Zonas: bases, hora, comparar y periodo; Rutas al final).
    for (const [sel, expected, label] of [
      ['#heat-bases', "bases=1", "bases"],
      ['#heat-hours [data-heat-hour="18"]', "start=18", "la hora 18"],
      ['#heat-compare', "compare=1", "comparar"],
      ['#heat-days [data-heat-days="1"]', "days=1", "24 h"],
      ['#heat-views [data-heat-view="paths"]', "view=paths", "Rutas"],
    ]) {
      const before = heatCalls(p).length;
      if (sel === "#heat-bases") await page.locator(sel).check(); else await page.locator(sel).click();
      await p.advance(250);
      check(await p.until(() => heatCalls(p).length > before), `«${label}» debería pedir /heat`);
      await p.advance(400);
      const calls = heatCalls(p);
      check(calls.length === before + 1, `«${label}» debería pedir una sola vez; ha pedido ${calls.length - before}`);
      const params = askedOf(calls.at(-1));
      check(calls.at(-1).search.includes(expected.split("=")[0] + "="), `«${label}» debería pedir ${expected}; ha pedido ${calls.at(-1).search}`);
      check(params.get("tz") === "Europe/Madrid", `«${label}» no ha mandado tz=Europe/Madrid: ${calls.at(-1).search}`);
    }
    await p.close();
    // Dos vistas seguidas con la primera retenida (deferred): manda la segunda aunque la primera llegue después.
    const late = deferred();
    let hold = false;
    const q = await openHeat(open, { clock: true, change: (body, req, n) => { if (req.view === "loot" && !hold) { hold = true; late.body = body; return late.promise; } } });
    await enter(q, '#heat-views [data-heat-view="loot"]');
    check(heatCalls(q).length === 2, "la prueba debería tener una respuesta retenida");
    await press(q, '#heat-views [data-heat-view="fights"]');
    await q.advance(400);
    check(await q.until(() => heatCalls(q).length === 3 && heatCalls(q).at(-1).done), "la segunda vista debería pedirse y llegar aunque la primera esté retenida");
    const fights = answer({ view: "fights", days: 7 });
    check(await q.until(async () => has(await text(q, "#heat-list"), "muertes")), "la segunda vista debería enseñarse mientras la primera sigue retenida");
    late.resolve(late.body);
    await q.advance(500);
    await q.page.waitForTimeout(150);
    await q.advance(100);
    const list = await text(q, "#heat-list");
    check(await q.page.locator('#heat-views [data-heat-view="fights"]').getAttribute("aria-pressed") === "true", "al llegar tarde la primera respuesta, debería seguir mandando la segunda vista");
    check(has(list, "muertes") && !(has(list, "veces") || has(list, "objetos")), `al llegar tarde la respuesta de Saqueo no debería pisar la de Combates; la lista dice «${flat(list).slice(0, 120)}»`);
    await q.close();
  });

  await part("K5 · contando", async (check) => {
    let hold = false;
    const late = deferred();
    const p = await openHeat(open, { clock: true, change: (body, q) => { if (q.view === "paths" && !hold) { hold = true; late.body = body; return late.promise; } } });
    const zones = answer({ view: "zones", days: 7 }), site = zones.picture.places[0];
    await press(p, '#heat-views [data-heat-view="paths"]');
    const status0 = low(await text(p, "#heat-status"));
    check(!status0.includes("contando"), `antes de 300 ms no debería decir «Contando…»; dice «${await text(p, "#heat-status")}»`);
    const still0 = await patch(p, site.x, site.z, 1);
    check(still0 && still0.alpha > 0, "mientras llega la nueva imagen debería seguir viéndose la anterior (Zonas)");
    await p.advance(150);
    const status1 = low(await text(p, "#heat-status"));
    check(!status1.includes("contando"), `a los 150 ms todavía no debería decir «Contando…»; dice «${await text(p, "#heat-status")}»`);
    await p.advance(200);
    check(await p.until(async () => low(await text(p, "#heat-status")).includes("contando")), `pasados 300 ms debería decir «Contando…»; dice «${await text(p, "#heat-status")}»`);
    check(await faded(p) < .7, `mientras llega, lo anterior va apagado: opacidad ${await faded(p)}`);
    const still1 = await patch(p, site.x, site.z, 1);
    check(still1 && still1.alpha > 0, "mientras dice «Contando…» debería seguir viéndose la imagen anterior");
    check(heatCalls(p).at(-1).done === false, "la petición retenida no debería haber contestado");
    late.resolve(late.body);
    await p.advance(300);
    check(await p.until(async () => !low(await text(p, "#heat-status")).includes("contando")), "cuando llega la respuesta debería quitarse «Contando…»");
    await p.close();
  });

  await part("K5 · la anterior se cancela", async (check) => {
    const p = await openHeat(open, { change: (body, q) => q.view === "loot" ? HANG : body }), dropped = [];
    p.page.on("requestfailed", (r) => { if (r.url().includes("/heat?")) dropped.push(new URL(r.url()).searchParams.get("view")); });
    await press(p, '[data-heat-view="loot"]'); await p.until(() => p.lastAsked().view === "loot");
    await press(p, '[data-heat-view="fights"]');
    check(await p.until(() => dropped.length > 0, 3000) && dropped.join() === "loot", `al pedir Combates se cancela la de Saqueo, que no ha contestado: ${dropped}`);
    await p.close();
  });

  await part("K5 · fallo", async (check) => {
    let fail = true;
    const p = await openHeat(open, { clock: true, heat: respond((body, q, n) => fail && n === 1 ? { status: 500, body: { ok: false, error: "fallo" } } : undefined) });
    const status = await text(p, "#heat-status");
    check(/no se pudo|error|fall|no se ha podido/i.test(status), `si /heat contesta 500, #heat-status debería decirlo; dice «${status}»`);
    check(!low(status).includes("contando"), "tras fallar no debería quedarse «Contando…»");
    const retry = p.page.locator("#heat-retry");
    check(await retry.isVisible() && has(await retry.innerText(), "Reintentar"), "tras fallar debería verse «Reintentar» (#heat-retry)");
    check(await retry.evaluate((n) => !n.closest('[role="status"]')), "«Reintentar» no puede estar dentro de la zona viva (role=status)");
    fail = false;
    const calls = heatCalls(p).length;
    await retry.click();
    await p.advance(300);
    check(await p.until(() => heatCalls(p).length > calls && heatCalls(p).at(-1).done), "«Reintentar» debería pedir /heat otra vez");
    await p.advance(300);
    check(await p.until(async () => !(await retry.isVisible())), "cuando la petición funciona, «Reintentar» debería desaparecer");
    check((await count(p, "#heat-list button[data-heat-item]")) > 0, "tras reintentar con éxito debería verse la lista");
    await p.close();

    const q = await openHeat(open, { clock: true, heat: respond((body, req, n) => n === 1 ? DOWN : undefined) });
    const down = await text(q, "#heat-status");
    check(/no se pudo|error|fall|no se ha podido/i.test(down), `sin red, #heat-status debería decirlo; dice «${down}»`);
    check(await shown(q, "#heat-retry"), "sin red debería quedar «Reintentar»");
    const qc = heatCalls(q).length;
    await q.page.locator("#heat-retry").click();
    await q.advance(300);
    check(await q.until(() => heatCalls(q).length > qc && heatCalls(q).at(-1).done), "«Reintentar» tras un fallo de red debería pedir otra vez");
    await q.close();
  });

  await part("K5 · un cambio que falla", async (check) => {
    let broken = false;
    const p = await openHeat(open, { change: (body) => broken ? { status: 500, body: { ok: false } } : body });
    check(await faded(p) > .95, "con todo bien, la lista no va apagada");
    broken = true;
    await press(p, '[data-heat-days="30"]');
    await p.until(() => shown(p, "#heat-retry")); await p.frame();
    check(await faded(p) < .7, `con «30 días» pulsado y fallando, lo de 7 días no puede verse como si fuera lo nuevo: opacidad ${await faded(p)}`);
    await press(p, '[data-heat-mode="1"]'); await p.frame();
    check(await shown(p, "#heat-retry") && (await text(p, "#heat-status")).length > 5, "el aviso del fallo no se va al cambiar de manera de verlo");
    broken = false;
    await enter(p, "#heat-retry");
    check(!await shown(p, "#heat-retry") && await faded(p) > .95 && p.lastAsked().days === 30, "«Reintentar» lo arregla y vuelve a verse normal");
    await p.close();
  });

  await part("K5 · sin /map", async (check) => {
    const p = await open({ answers: { ["GET " + MAP]: DOWN, [HEAT_KEY]: respond() } }), { places } = answer({ view: "zones", days: 7 }).picture;
    p.heatCalls = () => heatCalls(p);
    await p.tab("map"); await enter(p, "#map-tab-heat");
    check(!await p.page.locator("#zoom-in").isDisabled() && !await p.page.locator("#map-coordinate-go").isDisabled(), "si /map falla, en el calor la cámara tiene que funcionar");
    const marks = await p.page.locator("#heat-marks [data-heat-item]").evaluateAll((all) => all.filter((n) => n.checkVisibility()).map((n) => { const r = n.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }));
    const at = await Promise.all(places.map((s) => spot(p, s.x, s.z).catch(() => [NaN, NaN]))), whole = (list) => JSON.stringify(list.map((m) => m.map(Math.round)));
    check(marks.length === places.length && marks.every(([x, y], i) => Math.hypot(x - at[i][0], y - at[i][1]) < 4), `si /map falla, los números van en su sitio: ${whole(marks)} y tocaban ${whole(at)}`);
    const drawn = (await ink(p, places.map((s) => [s.x, s.z])).catch(() => [])).filter((c) => c?.[3] > 0).length;
    check(drawn === places.length, `si /map falla, el calor se dibuja igual: ${drawn} de ${places.length} sitios`);
    await p.close();
  });

  await part("K5 · sola", async (check) => {
    const five = await openHeat(open, { clock: true }), { page } = five;
    let calls = heatCalls(five).length;
    await five.advance(4 * 60 * 1000);
    check(heatCalls(five).length === calls, `antes de 5 minutos no debería pedirse sola; se ha pedido ${heatCalls(five).length - calls} vez/veces en 4 min`);
    await five.advance(70 * 1000);
    check(await five.until(() => heatCalls(five).length > calls), "pasados 5 minutos debería pedirse sola");
    await five.close();

    const half = await openHeat(open, { clock: true, change: (body) => ({ ...body, progress: { done: Math.max(0, body.progress.of - 100), of: body.progress.of } }) });
    calls = heatCalls(half).length;
    await half.advance(10000);
    check(heatCalls(half).length === calls, `con progress a medias, a los 10 s todavía no debería pedirse; se ha pedido ${heatCalls(half).length - calls}`);
    await half.advance(10000);
    check(await half.until(() => heatCalls(half).length > calls), "con progress.done menor que progress.of debería pedirse a los 15 s");
    await half.close();
  });

  await part("K5 · cuándo no", async (check) => {
    const p = await openHeat(open, { clock: true }), { page } = p;
    const calls = () => heatCalls(p).length;
    let mark = calls();
    await enter(p, "#map-tab-terrain");
    const afterTerrain = calls();
    await p.advance(16 * 1000);
    check(calls() === afterTerrain, "con la pestaña del terreno no debería pedirse el calor");
    await p.advance(5 * 60 * 1000);
    check(calls() === afterTerrain, "con la pestaña del terreno tampoco debería pedirse sola a los 5 minutos");
    await press(p, "#map-tab-heat");
    await p.advance(500);
    check(await p.until(() => calls() > afterTerrain), "al volver al calor sí debería pedirse");
    // Otra vista del panel.
    await p.tab("players");
    mark = calls();
    await p.advance(16 * 1000);
    check(calls() === mark, "en otra vista del panel no debería pedirse el calor");
    await p.advance(5 * 60 * 1000);
    check(calls() === mark, "en otra vista del panel tampoco debería pedirse sola a los 5 minutos");
    await p.tab("map");
    await p.advance(500);
    check(await p.until(() => calls() > mark), "al volver a la vista del mapa con el calor, sí debería pedirse");
    // Página oculta.
    const setVisible = (v) => page.evaluate((value) => {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => value ? "visible" : "hidden" });
      Object.defineProperty(document, "hidden", { configurable: true, get: () => !value });
      document.dispatchEvent(new Event("visibilitychange"));
    }, v);
    await setVisible(false);
    mark = calls();
    await p.advance(16 * 1000);
    check(calls() === mark, "con la página oculta no debería pedirse el calor");
    await p.advance(5 * 60 * 1000);
    check(calls() === mark, "con la página oculta tampoco debería pedirse sola a los 5 minutos");
    await setVisible(true);
    await p.advance(500);
    check(await p.until(() => calls() > mark), "al volver a la página visible, sí debería pedirse");
    await p.close();
  });

  await part("K5 · actualizar", async (check) => {
    const p = await openHeat(open), { page } = p;
    await page.mouse.move(700, 500);
    await page.locator("#zoom-in").click();
    await p.frame();
    await page.locator("#heat-list button[data-heat-item]").first().click();
    await p.frame();
    const view = await page.evaluate(() => mapView()), item = await page.locator('#heat-list [data-heat-item="0"]').getAttribute("aria-pressed");
    check(item === "true", "no se pudo elegir un sitio antes de actualizar");
    const calls = p.heatCalls().length;
    await page.locator("#refresh").click();
    check(await p.until(() => p.heatCalls().length > calls), "«Actualizar» debería volver a pedir el calor");
    await settled(p);
    const after = await page.evaluate(() => mapView());
    check(Math.abs(after.left - view.left) < 1 && Math.abs(after.top - view.top) < 1 && Math.abs(after.scale - view.scale) < 1e-6, "«Actualizar» no debería mover la cámara");
    check(await page.locator('#heat-list [data-heat-item="0"]').getAttribute("aria-pressed") === "true" && await page.locator('.heat-mark[data-heat-item="0"]').getAttribute("aria-pressed") === "true", "«Actualizar» no debería cambiar el sitio elegido");
    await p.close();
  });

  // ---------------------------------------------------------------- K6
  await part("K6 · manchas", async (check) => {
    const p = await openHeat(open), { page } = p;
    const body = answer({ view: "zones", days: 7 }), places = body.picture.places;
    const empty = [[14000, 14000], [1300, 14000], [14500, 1500]];
    for (const [x, z] of empty) {
      const sample = await patch(p, x, z, 2);
      check(sample && sample.alpha === 0, `lejos de todo (${x}, ${z}) el calor debería ser transparente; alpha=${sample?.alpha}`);
    }
    for (const place of places) {
      const sample = await patch(p, place.x, place.z, 2);
      check(sample && sample.alpha > 0, `en el sitio (${place.x}, ${place.z}) debería haber calor; alpha=${sample?.alpha}`);
    }
    const sorted = [...places].sort((a, b) => b.seconds - a.seconds);
    const [middle, aside, away] = (await ink(p, [0, 96, 224].map((d) => [sorted[0].x + d, sorted[0].z]))).map(light);
    check(aside > .75 * middle && away > .35 * middle && away < aside, `cada sitio es una mancha, no un punto: luz ${[middle, aside, away].map((n) => n.toFixed(0))} en el centro, a 96 m y a 224 m`);
    const high = await patch(p, sorted[0].x, sorted[0].z, 3), less = await patch(p, sorted.at(-1).x, sorted.at(-1).z, 3);
    check(high && less && high.lum > less.lum + 6, `donde hay más debería verse más fuerte: ${sorted[0].seconds} s → luz ${high?.lum.toFixed(0)}; ${sorted.at(-1).seconds} s → luz ${less?.lum.toFixed(0)}`);
    await p.close();

    const q = await openHeat(open, { change: (data) => boostSite(copy(data), 0, 100) }), { page: pg } = q;
    const boosted = answer({ view: "zones", days: 7 }), first = boosted.picture.places[0];
    const strong = await patch(q, first.x, first.z, 3), weakest = [...boosted.picture.places].slice(1).sort((a, b) => a.seconds - b.seconds)[0], weak = await patch(q, weakest.x, weakest.z, 3);
    check(strong && strong.alpha > 0 && weak && weak.alpha > 25, `un sitio con 100 veces más no debería apagar los demás: el fuerte tiene alpha ${strong?.alpha} y otro de los demás ${weak?.alpha}`);
    check(weak && weak.alpha >= Math.min(240, strong.alpha) * .25, `con un sitio 100 veces mayor, los demás deberían seguir viéndose: ${weak?.alpha} frente a ${strong?.alpha}`);
    await q.close();
  });

  await part("K6 · escalones", async (check) => {
    const p = await openHeat(open), { page } = p;
    const body = answer({ view: "zones", days: 7 }), place = body.picture.places[0];
    await page.locator("#map-coordinate-input").fill(`${place.x}, ${place.z}`);
    await page.locator("#map-coordinate-go").click();
    await zoomIn(p, 3);
    await p.frame();
    const points = [];
    for (let d = -360; d <= 360; d += 8) points.push([place.x + d, place.z]);
    const line = await sampleLine(p, points);
    const values = line.filter((v) => v != null);
    check(values.length === points.length, `la línea de muestras debería caber en el mapa (${values.length} de ${points.length})`);
    const max = Math.max(...values), min = Math.min(...values);
    const levels = new Set(values.filter((v) => v > min + (max - min) * .08 && v < max - (max - min) * .08)).size;
    check(values.length > 10 && max - min > 30, `la mancha debería verse al acercarse: ${values.map((n) => n.toFixed(0)).join(",")}`);
    check(levels >= 4, `la mancha no debería ir a escalones: solo ${levels} niveles intermedios entre ${min.toFixed(0)} y ${max.toFixed(0)} (${values.map((n) => n.toFixed(0)).join(",")})`);
    let jump = 0;
    for (let i = 1; i < values.length; i++) jump = Math.max(jump, Math.abs(values[i] - values[i - 1]));
    check(jump <= (max - min) * .6, `de una muestra a la siguiente (cada 8 m) no debería haber saltos bruscos: salto ${jump.toFixed(0)} en un rango de ${(max - min).toFixed(0)} (${values.map((n) => n.toFixed(0)).join(",")})`);
    // El centro de la mancha sigue en su sitio al acercar y arrastrar.
    const centroid = () => page.evaluate(([x, z]) => {
      const canvas = document.querySelector("#heat-layer"), box = canvas.getBoundingClientRect(), stage = document.querySelector("#map-stage").getBoundingClientRect(), view = mapView(), k = canvas.width / box.width;
      const at = project(view, x, z), cx = (stage.left + at.x - box.left) * k, cy = (stage.top + at.y - box.top) * k, r = Math.round(70 * k), ctx = canvas.getContext("2d");
      const x0 = Math.max(0, Math.round(cx - r)), y0 = Math.max(0, Math.round(cy - r)), x1 = Math.min(canvas.width, Math.round(cx + r)), y1 = Math.min(canvas.height, Math.round(cy + r));
      if (x1 <= x0 || y1 <= y0) return null;
      const d = ctx.getImageData(x0, y0, x1 - x0, y1 - y0).data;
      let sx = 0, sy = 0, sw = 0, peak = 0;
      for (let y = 0; y < y1 - y0; y++) for (let x = 0; x < x1 - x0; x++) {
        const a = d[(y * (x1 - x0) + x) * 4 + 3];
        peak = Math.max(peak, a);
        if (a > 10) { sx += (x0 + x) * a; sy += (y0 + y) * a; sw += a; }
      }
      if (!sw) return null;
      return { dx: (sx / sw - cx) / k, dy: (sy / sw - cy) / k, peak, at: [at.x, at.y], w: view.w, h: view.h };
    }, [place.x, place.z]);
    const before = await centroid();
    check(before && before.peak > 20 && Math.hypot(before.dx, before.dy) < 5, `el centro de la mancha debería caer en el sitio: se va ${before ? Math.hypot(before.dx, before.dy).toFixed(1) : "?"} px`);
    const st = await page.locator("#map-stage").boundingBox();
    await page.mouse.move(st.x + st.width / 2, st.y + st.height / 2);
    await page.mouse.down();
    await page.mouse.move(st.x + st.width / 2 - 70, st.y + st.height / 2 + 45, { steps: 6 });
    await page.mouse.up();
    await page.locator("#zoom-in").click();
    await p.frame();
    const after = await centroid();
    check(after && after.peak > 20 && Math.hypot(after.dx, after.dy) < 5, `al arrastrar y acercar, el centro de la mancha debería seguir en su sitio: se va ${after ? Math.hypot(after.dx, after.dy).toFixed(1) : "?"} px`);
    await p.close();
  });

  await part("K6 · terreno", async (check) => {
    const p = await openHeat(open, { terrain: true }), { page } = p;
    await page.mouse.move(10, 10);
    const stage = await page.locator("#map-stage").boundingBox();
    const clip = { x: Math.round(stage.x + stage.width * .2), y: Math.round(stage.y + stage.height * .2), width: Math.round(stage.width * .6), height: Math.round(stage.height * .6) };
    await p.frame(); await p.painted();
    const plain = pngStats(decodePng(await page.screenshot({ clip })));
    await enter(p, "#map-tab-heat");
    await page.mouse.move(10, 10);
    await p.frame(); await p.painted();
    const cooked = pngStats(decodePng(await page.screenshot({ clip })));
    check(cooked.lum < plain.lum * .85, `con el calor el terreno debería verse más oscuro: luminancia ${plain.lum.toFixed(1)} → ${cooked.lum.toFixed(1)}`);
    check(cooked.sat < plain.sat * .85, `con el calor el terreno debería verse más gris: saturación ${plain.sat.toFixed(1)} → ${cooked.sat.toFixed(1)}`);
    await p.close();
  });

  await part("K6 · con cualquier imagen", async (check) => {
    const seen = {};
    for (const picture of [true, "satellite"]) {
      const p = await openHeat(open, { image: picture }), name = picture === true ? "mapa dibujado" : "foto de satélite";
      seen[picture] = await tone(p, 13200, 11400, 15000, 13200);
      check(seen[picture].lum >= 38 && seen[picture].lum <= 80, `bajo el calor, el terreno tiene que reconocerse sin deslumbrar (${name}): luminancia ${seen[picture].lum.toFixed(1)}`);
      check(seen[picture].sat <= 16, `bajo el calor, el terreno va casi gris (${name}): saturación ${seen[picture].sat.toFixed(1)}`);
      await p.close();
    }
    const [a, b] = [seen.true.lum, seen.satellite.lum];
    check(Math.max(a, b) / Math.min(a, b) < 1.4, `el terreno se ve igual de claro con las dos imágenes: ${a.toFixed(1)} y ${b.toFixed(1)}`);
  });

  await part("K6 · el color dice lo mismo que la lista", async (check) => {
    const p = await openHeat(open), value = { zones: "seconds", loot: "visits" };
    for (const view of Object.keys(value)) {
      if (view !== "zones") await enter(p, `[data-heat-view="${view}"]`);
      const { places } = answer({ view, days: 7 }).picture, seen = (await ink(p, places.map((s) => [s.x, s.z]))).map(light);
      const say = places.map((s, i) => `${s[value[view]]} → ${seen[i].toFixed(0)}`).join(", ");
      check(seen[0] >= .97 * Math.max(...seen), `${view}: lo más claro es el primero de la lista (${say})`);
      for (let i = 0; i < places.length; i++) for (let j = i + 1; j < places.length; j++) if (places[j][value[view]] <= .55 * places[i][value[view]])
        check(seen[j] < .88 * seen[i], `${view}: el ${j + 1}.º tiene la mitad que el ${i + 1}.º y se ve casi igual de claro (${say})`);
      check(seen.at(-1) > .2 * seen[0], `${view}: el último de la lista se sigue viendo (${say})`);
    }
    await p.close();
  });

  // ---------------------------------------------------------------- K7
  await part("K7", async (check) => {
    const p = await openHeat(open), { page } = p;
    const body = answer({ view: "zones", days: 7 }), places = body.picture.places;
    check(await shown(p, "aside#heat-side"), "no se ve aside#heat-side");
    check((await text(p, "#heat-title")).length > 2, `#heat-title debería decir qué se ve; dice «${await text(p, "#heat-title")}»`);
    const note = await text(p, "#heat-note");
    check(note.length > 10, `#heat-note debería ser una frase que diga qué se está viendo; dice «${note}»`);
    const rows = page.locator("#heat-list button[data-heat-item]");
    check(await rows.count() === places.length, `#heat-list debería tener ${places.length} botones [data-heat-item]; tiene ${await rows.count()}`);
    const marks = page.locator("button.heat-mark[data-heat-item]");
    check(await marks.count() === places.length, `en el mapa debería haber ${places.length} button.heat-mark[data-heat-item]; hay ${await marks.count()}`);
    check(await page.locator(".heat-mark").count() === places.length, `no debería haber más marcas de calor que sitios; hay ${await page.locator(".heat-mark").count()}`);
    for (let i = 0; i < places.length; i++) {
      const place = places[i], row = flat(await rows.nth(i).innerText()), idx = await rows.nth(i).getAttribute("data-heat-item");
      check(idx === String(i), `la fila ${i} tiene data-heat-item="${idx}"`);
      check(new RegExp(`^\\s*${i + 1}\\b`).test(row) || containsFirstNumber(row, i + 1), `la fila ${i} debería llevar su número ${i + 1}; dice «${row}»`);
      checkWhere(check, `fila ${i}`, row, place);
      const mark = page.locator(`button.heat-mark[data-heat-item="${i}"]`);
      check(flat(await mark.innerText()) === String(i + 1), `la marca del sitio ${i} debería llevar el número ${i + 1}; dice «${await mark.innerText()}»`);
      const box = await mark.boundingBox(), at = await spot(p, place.x, place.z);
      check(box && Math.hypot(box.x + box.width / 2 - at[0], box.y + box.height / 2 - at[1]) < 3, `la marca del sitio ${i} no está a menos de 3 px de (${place.x}, ${place.z}): ${box ? Math.hypot(box.x + box.width / 2 - at[0], box.y + box.height / 2 - at[1]).toFixed(1) : "sin caja"} px`);
    }
    // La barra del primero es la más larga.
    const shares = [];
    for (let i = 0; i < places.length; i++) shares.push(await barShare(rows.nth(i)));
    check(shares[0] >= Math.max(...shares.slice(1)) - .5 && shares[0] > 0, `la barra del primero debería ser la más larga; proporciones: ${shares.map((n) => (n * 100).toFixed(0) + "%").join(", ")}`);
    places.forEach((place, i) => check(Math.abs(shares[i] - place.seconds / places[0].seconds) < .02, `la barra del sitio ${i + 1} compara con el primero: mide un ${(100 * shares[i]).toFixed(0)} % y tocaba un ${(100 * place.seconds / places[0].seconds).toFixed(0)} %`));
    // Elegir en la lista y en el mapa: lo mismo en los dos sitios, y otra vez lo suelta.
    const listItem = (i) => page.locator(`#heat-list button[data-heat-item="${i}"]`);
    const mapItem = (i) => page.locator(`button.heat-mark[data-heat-item="${i}"]`);
    await listItem(0).click();
    await p.frame();
    check(await listItem(0).getAttribute("aria-pressed") === "true" && await mapItem(0).getAttribute("aria-pressed") === "true", "elegir un sitio en la lista debería dejarlo pulsado también en el mapa");
    for (let i = 1; i < places.length; i++) check(await listItem(i).getAttribute("aria-pressed") === "false" && await mapItem(i).getAttribute("aria-pressed") === "false", `al elegir el 0, el sitio ${i} no debería quedar pulsado`);
    await listItem(0).click();
    await p.frame();
    check(await listItem(0).getAttribute("aria-pressed") === "false" && await mapItem(0).getAttribute("aria-pressed") === "false", "volver a pulsar el sitio elegido debería soltarlo en los dos sitios");
    await page.locator("#fit-map").click();
    await p.frame();
    await mapItem(1).click();
    await p.frame();
    check(await listItem(1).getAttribute("aria-pressed") === "true" && await mapItem(1).getAttribute("aria-pressed") === "true", "elegir un sitio en el mapa debería dejarlo pulsado también en la lista");
    await mapItem(1).click();
    await p.frame();
    check(await listItem(1).getAttribute("aria-pressed") === "false" && await mapItem(1).getAttribute("aria-pressed") === "false", "volver a pulsar la marca elegida debería soltarla en los dos sitios");    // Con el mapa muy acercado en otra parte, elegir uno lleva allí.
    await page.locator("#map-coordinate-input").fill("1000, 1000");
    await page.locator("#map-coordinate-go").click();
    await zoomIn(p, 6);
    await p.frame();
    const target = places.reduce((far, site) => Math.hypot(site.x - 1000, site.z - 1000) > Math.hypot(far.x - 1000, far.z - 1000) ? site : far, places[0]);
    const farIndex = places.indexOf(target);
    await listItem(farIndex).click();
    await p.frame();
    const at = await spot(p, target.x, target.z), stageBox = await page.locator("#map-stage").boundingBox();
    const centre = [stageBox.x + stageBox.width / 2, stageBox.y + stageBox.height / 2];
    check(at[0] >= stageBox.x && at[0] <= stageBox.x + stageBox.width && at[1] >= stageBox.y && at[1] <= stageBox.y + stageBox.height, `elegir un sitio con el mapa muy acercado en otra parte debería llevar allí: cae en ${at.map((n) => n.toFixed(0))} fuera del mapa (${stageBox.x}, ${stageBox.y}, ${stageBox.width}x${stageBox.height})`);
    check(Math.abs(at[0] - centre[0]) < stageBox.width * .3 && Math.abs(at[1] - centre[1]) < stageBox.height * .3, `elegir un sitio lejano debería centrarlo en el mapa: cae en ${at.map((n) => n.toFixed(0))} y el centro es ${centre.map((n) => n.toFixed(0))}`);
    await p.close();

    // Un nombre con HTML no se ejecuta.
    const evil = '<img src=x onerror="window.__xss=1">';
    const q = await openHeat(open, { change: (data) => { const d = copy(data); d.picture.places[0].base = { id: "grp_x", name: evil }; return d; } }), { page: pg } = q;
    const rendered = await text(q, "#heat-list");
    check(has(rendered, evil), `el nombre con HTML debería leerse como texto en la lista; dice «${flat(rendered).slice(0, 140)}»`);
    check(!(await pg.evaluate(() => window.__xss)) && await count(q, "#heat-list img") === 0, "un nombre con <img onerror> no debería ejecutarse en la lista");
    check(!(await pg.evaluate(() => window.__xss)), "un nombre con <img onerror> no debería ejecutarse en el mapa");
    await q.close();

    // Sin sitios, lo dice.
    const empty = await openHeat(open, { change: (data) => { const d = copy(data); d.picture.places = []; d.picture.grid = { ...d.picture.grid, cells: [] }; return d; } }), { page: pg2 } = empty;
    const emptyText = await text(empty, "#heat-list");
    check(await count(empty, "#heat-list button[data-heat-item]") === 0 && await count(empty, ".heat-mark") === 0, "sin sitios no debería haber botones ni marcas");
    check(emptyText.length > 4, `sin sitios, la lista debería decirlo; dice «${emptyText}»`);
    await empty.close();
  });

  await part("K7 · dónde está", async (check) => {
    const p = await openHeat(open, { change: (body) => { const d = copy(body); [WOLVES, NAMELESS].forEach((base, i) => { if (d.picture.places[i]) d.picture.places[i].base = base; }); return d; } });
    const names = async () => (await p.page.locator("#heat-list button").evaluateAll((all) => all.slice(0, 2).map((n) => n.innerText))).map(flat), bases = p.page.locator("#heat-bases");
    const say = async (where, wanted) => { const list = await names(); check(list.every((row, i) => row.includes(wanted[i])) && (wanted[0].startsWith("Junto") || !/junto a/i.test(list.join())), `${where}: «${list.join("» y «")}», y tocaba «${wanted.join("» y «")}»`); };
    const beside = ["Junto a la base de Los Lobos", "Junto a la base de Grupo sin nombre"], inside = ["Base de Los Lobos", "Base de Grupo sin nombre"];
    await say("Zonas, sin contar las bases", beside);
    await bases.check(); await settled(p); await say("Zonas, contando las bases", inside); await bases.uncheck(); await settled(p);
    await enter(p, '[data-heat-view="loot"]'); await say("Saqueo, sin contar las bases", beside);
    await enter(p, '[data-heat-view="fights"]'); await say("Combates, que siempre las cuenta", inside);
    await p.close();
  });

  await part("K7 · el mapa va allí", async (check) => {
    const p = await openHeat(open), { page } = p, site = answer({ view: "zones", days: 7 }).picture.places[2], row = page.locator('#heat-list button[data-heat-item="2"]'), box = await page.locator("#map-stage").boundingBox();
    const look = async () => { const [x, y] = await spot(p, site.x, site.z); return { x: Math.round(x - box.x - box.width / 2), y: Math.round(y - box.y - box.height / 2), zoom: parseInt(await text(p, "#zoom-level"), 10) }; };
    const far = await look(); await row.click(); await p.frame(); const near = await look();
    check(far.zoom === 100 && near.zoom >= 300 && Math.hypot(near.x, near.y) < 3, `con todo el mapa a la vista, elegir un sitio lo acerca y lo centra: ${JSON.stringify([far, near])}`);
    await row.click(); // Lo suelta.
    await page.mouse.move(box.x + 300, box.y + 200); await page.mouse.down(); await page.mouse.move(box.x + 390, box.y + 260, { steps: 6 }); await page.mouse.up(); await p.frame();
    const before = await look(); await row.click(); await p.frame(); const after = await look();
    check(before.x === near.x + 90 && JSON.stringify(before) === JSON.stringify(after), `si ya se ve de cerca, el mapa no se mueve: ${JSON.stringify([before, after])}`);
    await p.close();
  });

  // ---------------------------------------------------------------- K8
  await part("K8", async (check) => {
    const p = await openHeat(open), { page } = p;
    const rowTexts = async () => {
      const rows = page.locator("#heat-list button[data-heat-item]");
      const out = [];
      for (let i = 0; i < await rows.count(); i++) out.push(flat(await rows.nth(i).innerText()));
      return out;
    };
    // Zonas en 7 y 30 días.
    for (const days of [7, 30]) {
      if (days === 30) await enter(p, '#heat-days [data-heat-days="30"]');
      const expected = answer({ view: "zones", days }), rows = await rowTexts();
      check(rows.length === expected.picture.places.length, `en Zonas a ${days} días deberían salir ${expected.picture.places.length} sitios; salen ${rows.length}`);
      expected.picture.places.forEach((place, i) => {
        checkDuration(check, `Zonas ${days} días, sitio ${i + 1}`, rows[i], place.seconds);
        checkPlayers(check, `Zonas ${days} días, sitio ${i + 1}`, rows[i], place.players, { distinct: true });
      });
    }
    // Saqueo en 7 y 30 días.
    for (const days of [7, 30]) {
      await enter(p, '#heat-days [data-heat-days="' + days + '"]');
      await enter(p, '#heat-views [data-heat-view="loot"]');
      const expected = answer({ view: "loot", days }), rows = await rowTexts();
      check(rows.length === expected.picture.places.length, `en Saqueo a ${days} días deberían salir ${expected.picture.places.length} sitios; salen ${rows.length}`);
      expected.picture.places.forEach((place, i) => {
        const label = `Saqueo ${days} días, sitio ${i + 1}`;
        check(new RegExp(`(${numAlt(place.visits)})\\s+${place.visits === 1 ? "vez(?!es)" : "veces"}`, "i").test(rows[i]), `${label}: se esperaba «${place.visits} ${place.visits === 1 ? "vez" : "veces"}»; dice «${rows[i]}»`);
        const obj = new RegExp(`(${numAlt(place.objects)})\\s+${place.objects === 1 ? "objeto(?!s)" : "objetos"}`, "i");
        check(obj.test(rows[i]), `${label}: se esperaba «${place.objects} ${place.objects === 1 ? "objeto" : "objetos"}»; dice «${rows[i]}»`);
        checkPlayers(check, label, rows[i], place.players);
      });
    }
    // Al aparecer en 7 y 30 días.
    for (const days of [7, 30]) {
      await enter(p, '#heat-days [data-heat-days="' + days + '"]');
      await enter(p, '#heat-views [data-heat-view="spawns"]');
      const expected = answer({ view: "spawns", days }), rows = await rowTexts(), note = await text(p, "#heat-note");
      check(rows.length === expected.picture.places.length, `en Al aparecer a ${days} días deberían salir ${expected.picture.places.length} sitios; salen ${rows.length}`);
      check(new RegExp(`(${numAlt(expected.picture.births)})\\s+(?:\\w+\\s+)?(?:aparece(?!n)|aparecen)`, "i").test(note), `Al aparecer ${days} días: #heat-note debería decir cuántos aparecen (${expected.picture.births}); dice «${note}»`);
      check(new RegExp(`(${numAlt(expected.picture.died)})\\s+(?:\\w+\\s+)?(?:muere(?!n)|mueren)`, "i").test(note), `Al aparecer ${days} días: #heat-note debería decir cuántos mueren (${expected.picture.died}); dice «${note}»`);
      if (expected.picture.births === 1) check(!/1\s+aparecen/i.test(note), `con 1 aparición debería decir «1 aparece»: «${note}»`);
      if (expected.picture.died === 1) check(!/1\s+mueren/i.test(note), `con 1 muerte debería decir «1 muere»: «${note}»`);
      expected.picture.places.forEach((place, i) => {
        const label = `Al aparecer ${days} días, sitio ${i + 1}`;
        checkDuration(check, label, rows[i], place.seconds);
        checkPlayers(check, label, rows[i], place.players);
      });
    }
    // Combates en 7 y 30 días.
    for (const days of [7, 30]) {
      await enter(p, '#heat-days [data-heat-days="' + days + '"]');
      await enter(p, '#heat-views [data-heat-view="fights"]');
      const expected = answer({ view: "fights", days }), rows = await rowTexts();
      check(rows.length === expected.picture.places.length, `en Combates a ${days} días deberían salir ${expected.picture.places.length} sitios; salen ${rows.length}`);
      expected.picture.places.forEach((place, i) => {
        const label = `Combates ${days} días, sitio ${i + 1}`, row = rows[i];
        check(new RegExp(`(${numAlt(place.kills)})\\s+${place.kills === 1 ? "muerte(?!s)" : "muertes"}`, "i").test(row), `${label}: se esperaba «${place.kills} ${place.kills === 1 ? "muerte" : "muertes"}»; dice «${row}»`);
        check(new RegExp(`(${numAlt(place.hits)})\\s+${place.hits === 1 ? "golpe(?!s)" : "golpes"}`, "i").test(row), `${label}: se esperaba «${place.hits} ${place.hits === 1 ? "golpe" : "golpes"}»; dice «${row}»`);
        if (place.seconds >= 3600) {
          const rate = place.kills * 360000 / place.seconds;
          const found = /(\d+(?:,\d+)?)\s+muertes?\s+por cada 100 h/i.exec(row);
          check(found && Math.abs(Number(found[1].replace(",", ".")) - rate) <= 1, `${label}: se esperaba la tasa de ${rate.toFixed(1)} muertes por cada 100 h jugadas ahí; dice «${row}»`);
        } else check(!/por cada 100/i.test(row), `${label}: con menos de una hora jugada no debería decir las muertes por cada 100 h; dice «${row}»`);
      });
    }
    await p.close();

    // Singular, plural, 40 minutos, players: null y menos de una hora.
    const craft = (view, tweak) => openHeat(open, { answers: { [HEAT_KEY]: respond((body) => { const d = copy(body); if (d.view === view) tweak(d); return d; }) } });
    const one = await craft("zones", (d) => { d.picture.places[0].players = 1; d.picture.places[0].seconds = 2400; });
    const oneRow = flat(await one.page.locator("#heat-list button[data-heat-item]").first().innerText());
    checkPlayers(check, "Zonas con 1 jugador", oneRow, 1, { distinct: true });
    checkDuration(check, "Zonas con 40 minutos", oneRow, 2400);
    check(!/1\s+jugadores/i.test(oneRow), `con un jugador no puede decir «1 jugadores»: «${oneRow}»`);
    await one.close();

    const singular = await craft("fights", (d) => { Object.assign(d.picture.places[0], { kills: 1, hits: 1, seconds: 7200 }); });
    await enter(singular, '#heat-views [data-heat-view="fights"]');
    const fightRow = flat(await singular.page.locator("#heat-list button[data-heat-item]").first().innerText());
    check(/1\s+muerte(?!s)/i.test(fightRow) && /1\s+golpe(?!s)/i.test(fightRow), `Combates con 1 muerte y 1 golpe debería decirlo en singular: «${fightRow}»`);
    const rate = /(\d+(?:,\d+)?)\s+muertes?\s+por cada 100 h/i.exec(fightRow);
    check(rate && Math.abs(Number(rate[1].replace(",", ".")) - 50) <= 1, `Combates con 1 muerte en 2 h jugadas: la tasa debería ser 50 por cada 100 h; dice «${fightRow}»`);
    await singular.close();

    const brief = await craft("fights", (d) => { Object.assign(d.picture.places[0], { kills: 1, hits: 2, seconds: 1800 }); });
    await enter(brief, '#heat-views [data-heat-view="fights"]');
    const briefRow = flat(await brief.page.locator("#heat-list button[data-heat-item]").first().innerText());
    check(!/por cada 100/i.test(briefRow), `Combates con menos de una hora jugada no debería decir las muertes por cada 100 h: «${briefRow}»`);
    await brief.close();

    const lootOne = await craft("loot", (d) => { Object.assign(d.picture.places[0], { visits: 1, objects: 1, players: 1 }); });
    await enter(lootOne, '#heat-views [data-heat-view="loot"]');
    const lootRow = flat(await lootOne.page.locator("#heat-list button[data-heat-item]").first().innerText());
    check(/1\s+vez(?!es)/i.test(lootRow) && /1\s+objeto(?!s)/i.test(lootRow) && /1\s+jugador(?!es)/i.test(lootRow), `Saqueo con 1 vez, 1 objeto y 1 jugador debería decirlo en singular: «${lootRow}»`);
    await lootOne.close();

    const none = await craft("zones", (d) => { for (const place of d.picture.places) place.players = null; });
    check(!/jugador/i.test(await none.page.locator("#heat-list").innerText()), "sin players (nullen Zonas) no debería decir cuántos jugadores hay: " + flat(await none.page.locator("#heat-list").innerText()).slice(0, 120));
    await none.close();

    const lootNone = await craft("loot", (d) => { for (const place of d.picture.places) place.players = null; });
    await enter(lootNone, '#heat-views [data-heat-view="loot"]');
    check(!/jugador/i.test(await lootNone.page.locator("#heat-list").innerText()), "sin players (null en Saqueo) no debería decir cuántos jugadores hay");
    await lootNone.close();
  });

  await part("K8 · tiempos", async (check) => {
    const times = [[163000, "45 h"], [35400, "9,8 h"], [8640, "2,4 h"], [2400, "40 min"], [30, "menos de 1 min"]];
    const p = await openHeat(open, { change: (body) => { const d = copy(body); d.picture.places = times.map(([seconds], i) => ({ ...SITES[i], base: null, players: 2, seconds, visits: 1 })); return d; } });
    const rows = (await p.page.locator("#heat-list strong").allInnerTexts()).map(flat);
    check(JSON.stringify(rows) === JSON.stringify(times.map(([, said]) => said)), `horas enteras, con un decimal si son menos de diez, y minutos si es menos de una: ${JSON.stringify(rows)}`);
    await p.close();
  });

  // ---------------------------------------------------------------- K9
  await part("K9", async (check) => {
    const p = await openHeat(open), { page } = p;
    await enter(p, '#heat-views [data-heat-view="paths"]');
    const expected = answer({ view: "paths", days: 7 }), { links, stops } = expected.picture;
    const rows = async () => {
      const list = page.locator("#heat-list button[data-heat-item]"), out = [];
      for (let i = 0; i < await list.count(); i++) out.push(flat(await list.nth(i).innerText()));
      return out;
    };
    const checkStops = async (where) => {
      const marks = page.locator(".heat-mark[data-heat-stop]");
      check(await marks.count() === stops.length, `${where}: debería haber ${stops.length} marcas .heat-mark[data-heat-stop]; hay ${await marks.count()}`);
      for (const stop of stops) {
        const mark = page.locator(`.heat-mark[data-heat-stop="${stop.n}"]`);
        check(await mark.count() === 1 && flat(await mark.innerText()) === String(stop.n), `${where}: la parada ${stop.n} debería llevar su número`);
        const box = await mark.first().boundingBox(), at = await spot(p, stop.x, stop.z);
        check(box && Math.hypot(box.x + box.width / 2 - at[0], box.y + box.height / 2 - at[1]) < 3, `${where}: la marca de la parada ${stop.n} no está a menos de 3 px de (${stop.x}, ${stop.z})`);
      }
    };
    const checkRows = async (where) => {
      const list = await rows();
      check(list.length === links.length, `${where}: la lista debería tener ${links.length} viajes; tiene ${list.length}`);
      links.forEach((link, i) => {
        const row = list[i] || "", label = `${where}, viaje ${i + 1}`;
        check(new RegExp(`(^|\\s)${link.a}\\s*(→|->)\\s*${link.b}(\\s|$)`).test(row), `${label}: se esperaba «${link.a} → ${link.b}»; dice «${row}»`);
        const km = /(\d+(?:,\d+)?)\s*km\b/i.exec(row);
        check(km && Math.abs(Number(km[1].replace(",", ".")) - link.meters / 1000) <= 0.15, `${label}: se esperaba la distancia ${(link.meters / 1000).toFixed(1).replace(".", ",")} km; dice «${row}»`);
        check(new RegExp(`(${numAlt(link.times)})\\s+${link.times === 1 ? "viaje(?!s)" : "viajes"}`, "i").test(row), `${label}: se esperaban «${link.times} viajes»; dice «${row}»`);
        checkPlayers(check, label, row, link.players);
        const minutes = link.seconds / 60;
        const found = /(\d+(?:,\d+)?)\s*min\s+de media/i.exec(row);
        check(found && Math.abs(Number(found[1].replace(",", ".")) - minutes) <= 1, `${label}: se esperaban «${minutes.toFixed(0)} min de media»; dice «${row}»`);
      });
    };
    // Caminos y Viajes: la lista y las paradas en las dos maneras.
    check(await page.locator('#heat-modes [data-heat-mode="0"]').getAttribute("aria-pressed") === "true", "en Rutas debería empezar por «Caminos»");
    await checkRows("Caminos");
    await checkStops("Caminos");
    // En «Viajes» hay flecha curva entre las dos paradas del primero; en «Caminos» no hay curva (compara el lienzo).
    const stopA = stops.find((s) => s.n === links[0].a), stopB = stops.find((s) => s.n === links[0].b);
    const capture = () => page.evaluate(() => { const c = document.querySelector("#heat-layer"); window.__heatBefore = c.getContext("2d").getImageData(0, 0, c.width, c.height); });
    const compare = () => page.evaluate(([a, b]) => {
      const canvas = document.querySelector("#heat-layer"), box = canvas.getBoundingClientRect(), stage = document.querySelector("#map-stage").getBoundingClientRect(), view = mapView(), k = canvas.width / box.width;
      const before = window.__heatBefore, now = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
      const pa = project(view, a.x, a.z), pb = project(view, b.x, b.z);
      const ax = (stage.left + pa.x - box.left) * k, ay = (stage.top + pa.y - box.top) * k, bx = (stage.left + pb.x - box.left) * k, by = (stage.top + pb.y - box.top) * k;
      const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy || 1, length = Math.sqrt(len2);
      let offNew = 0, nearB = 0;
      for (let y = 0; y < canvas.height; y++) for (let x = 0; x < canvas.width; x++) {
        const i = (y * canvas.width + x) * 4;
        if (now.data[i + 3] < 25) continue;
        const t = ((x - ax) * dx + (y - ay) * dy) / len2;
        const dist = Math.abs((x - ax) * dy - (y - ay) * dx) / length;
        if (before.data[i + 3] < 8) {
          if (t > .08 && t < .95 && dist > 5 * k && dist < length * .3) offNew++;
          if (Math.hypot(x - bx, y - by) < 30 * k) nearB++;
        }
      }
      let lineInk = 0;
      for (const t of [.2, .5, .8]) {
        const x = Math.round(ax + dx * t), y = Math.round(ay + dy * t);
        for (let yy = y - 1; yy <= y + 1; yy++) for (let xx = x - 1; xx <= x + 1; xx++) {
          if (xx >= 0 && yy >= 0 && xx < canvas.width && yy < canvas.height) lineInk = Math.max(lineInk, before.data[(yy * canvas.width + xx) * 4 + 3]);
        }
      }
      return { offNew, nearB, lineInk };
    }, [stopA, stopB]);
    await capture();
    await press(p, '#heat-modes [data-heat-mode="1"]');
    await p.frame(); await p.painted();
    await checkRows("Viajes");
    await checkStops("Viajes");
    // Los números de las paradas no son botones que hagan algo.
    const before = await p.heatCalls().length;
    await page.evaluate(() => document.querySelector(".heat-mark[data-heat-stop]").click());
    await p.frame();
    const stopSelected = await page.evaluate(() => {
      const stop = document.querySelector(".heat-mark[data-heat-stop]");
      const item = document.querySelector('.heat-mark[data-heat-item][aria-pressed="true"], #heat-list [data-heat-item][aria-pressed="true"]');
      return { pressed: stop.getAttribute("aria-pressed"), selected: !!item, tag: stop.tagName, disabled: !!stop.disabled };
    });
    check(!stopSelected.selected && stopSelected.pressed !== "true", `pulsar una parada (data-heat-stop) no debería elegir un viaje: ${JSON.stringify(stopSelected)}`);
    check(p.heatCalls().length === before, "pulsar una parada no debería pedir nada");
    const viajes = await compare();
    check(viajes.offNew > 30, `en «Viajes» debería haber una flecha curva entre las dos paradas del primer viaje; hay ${viajes.offNew} px nuevos fuera de la recta`);
    check(viajes.nearB > 8, `en «Viajes» la flecha del primer viaje debería llegar a su segunda parada; hay ${viajes.nearB} px nuevos junto a ella`);
    await press(p, '#heat-modes [data-heat-mode="0"]');
    await p.frame(); await p.painted();
    // Volver a Caminos y capturarlo: el camino existe entre ambas paradas y no aparece ninguna curva nueva.
    const caminos = await compare();
    check(caminos.offNew < Math.max(12, viajes.offNew * .2), `en «Caminos» no debería haber curva: ${caminos.offNew} px nuevos fuera de la recta frente a ${viajes.offNew} en «Viajes»`);
    await capture();
    await press(p, '#heat-modes [data-heat-mode="1"]');
    await p.frame(); await p.painted();
    const back = await compare();
    check(back.lineInk > 25, `en «Caminos» debería verse el camino entre las dos paradas (${stopA.n} → ${stopB.n}); alpha ${back.lineInk}`);
    // Elegir un viaje deja los dos sitios a la vista con el mapa muy acercado.
    await page.locator("#map-coordinate-input").fill("500, 500");
    await page.locator("#map-coordinate-go").click();
    await zoomIn(p, 6);
    await p.frame();
    await page.locator('#heat-list button[data-heat-item="0"]').click();
    await p.frame();
    const stage = await page.locator("#map-stage").boundingBox();
    for (const n of [links[0].a, links[0].b]) {
      const stop = stops.find((s) => s.n === n), at = await spot(p, stop.x, stop.z);
      check(at[0] >= stage.x - 4 && at[0] <= stage.x + stage.width + 4 && at[1] >= stage.y - 4 && at[1] <= stage.y + stage.height + 4, `elegir el primer viaje debería dejar a la vista su parada ${n} (${stop.x}, ${stop.z}); cae en ${at.map((v) => v.toFixed(0))}`);
    }
    check(await page.locator('#heat-list button[data-heat-item="0"]').getAttribute("aria-pressed") === "true", "el viaje elegido debería quedar pulsado en la lista");
    await p.close();
  });

  await part("K9 · flechas", async (check) => {
    // Tres viajes de oeste a este, separados, sin caminos debajo.
    const links = [40, 14, 2].map((times, i) => ({ a: 2 * i + 1, b: 2 * i + 2, times, players: 1, seconds: 600, meters: 9024 }));
    const stops = links.flatMap(({ a, b }, i) => [{ n: a, x: 3024, z: 4000 + 3000 * i, base: i ? null : WOLVES }, { n: b, x: 12048, z: 4000 + 3000 * i, base: null }]);
    const p = await openHeat(open, { change: (body, q) => q.view === "paths" ? { ...body, picture: { ...body.picture, grid: { size: FINE, cols: W / FINE, unit: 1, cells: [] }, links, stops } } : body });
    // Lo pintado de sur a norte a la altura `t` de un viaje: dónde cae su centro respecto a la recta, lo ancho que es y su color.
    const cut = async (i, t) => {
      const at = [...Array(251).keys()].map((k) => (k - 125) * 12), seen = await ink(p, at.map((d) => [3024 + 9024 * t, 4000 + 3000 * i + d])), on = at.filter((_, k) => seen[k]?.[3] > 40), core = seen[at.indexOf(on[on.length >> 1])];
      return { wide: Math.round(seen.reduce((sum, c) => sum + (c?.[3] || 0), 0) / 255 * 12), off: on.length ? Math.abs(on[0] + on.at(-1)) / 2 : 0, core };
    };
    await enter(p, '[data-heat-view="paths"]');
    check((await cut(0, .5)).wide === 0 && (await cut(1, .5)).wide === 0, "en «Caminos» no hay flechas");
    await press(p, '[data-heat-mode="1"]'); await p.frame(); await p.painted();
    const [first, second, third, start, end] = [await cut(0, .5), await cut(1, .5), await cut(2, .5), await cut(0, .12), await cut(0, .93)];
    check(first.wide > second.wide && second.wide > third.wide && third.wide > 0, `más gruesa cuantos más viajes: ${[first, second, third].map((c) => c.wide)} m para 40, 14 y 2`);
    check(first.off > 300 && first.off > 1.5 * start.off, `la flecha va curva: se separa ${first.off} m en medio y ${start.off} m al salir`);
    check(end.wide > 1.5 * first.wide, `la punta, en el destino: ${end.wide} m de ancho, y ${first.wide} m en medio`);
    check(/Los Lobos/.test(await text(p, "#heat-list li")), `si una parada es una base, la fila lo dice: «${await text(p, "#heat-list li")}»`);
    await press(p, '#heat-list button[data-heat-item="1"]'); await p.frame(); await p.painted();
    const [other, chosen] = [await cut(0, .5), await cut(1, .5)];
    check(chosen.core[3] > 240 && light(chosen.core) > 1.15 * light(second.core), `el viaje elegido resalta: ${chosen.core}, y antes ${second.core}`);
    check(other.core[3] < 110 && other.core[3] > 0, `y los demás van apagados: ${other.core}`);
    await p.close();
    // Sin flechas, en «Viajes» quedan los caminos, apagados.
    const q = await openHeat(open, { change: (body) => ({ ...body, picture: { ...body.picture, links: [], stops: [] } }) }), { links: [link], stops: at } = answer({ view: "paths", days: 7 }).picture, [a, b] = [link.a, link.b].map((n) => at.find((s) => s.n === n));
    const half = [[(a.x + b.x) / 2, (a.z + b.z) / 2]];
    await enter(q, '[data-heat-view="paths"]'); const [road] = await ink(q, half);
    await press(q, '[data-heat-mode="1"]'); await q.frame(); await q.painted(); const [under] = await ink(q, half);
    check(under[3] > 0 && light(under) < .6 * light(road), `debajo de los viajes, los caminos van apagados: ${light(road).toFixed()} y ${light(under).toFixed()}`);
    await q.close();
  });

  // ---------------------------------------------------------------- K18
  await part("K18", async (check) => {
    const p = await openHeat(open), { page } = p;
    check(await shown(p, "#heat-legend"), "debería verse #heat-legend con datos");
    const legend = await text(p, "#heat-legend");
    check(has(legend, "Menos") && has(legend, "Más"), `la leyenda debería explicar «Menos … Más»; dice «${legend}»`);
    await press(p, "#heat-compare");
    await settled(p);
    const compared = await text(p, "#heat-legend");
    check(has(compared, "Menos que antes") && has(compared, "Más que antes"), `al comparar, la leyenda debería decir «Menos que antes … Más que antes»; dice «${compared}»`);
    await press(p, "#heat-compare");
    await settled(p);
    // La fuente con la hora de counted_at en un <time>.
    const body = answer({ view: "zones", days: 7 }), counted = body.counted_at;
    const source = await page.evaluate(() => { const node = document.querySelector("#map-source"), time = node.querySelector("time"); return { text: node.innerText, dt: time?.getAttribute("datetime"), title: time?.getAttribute("title"), parsed: time ? Date.parse(time.getAttribute("datetime")) : null }; });
    check(source.dt && Math.abs(source.parsed / 1000 - counted) <= 1, `#map-source debería llevar counted_at (${counted}) en un <time datetime>; tiene ${JSON.stringify(source)}`);
    check(has(source.text, localTime.format(new Date(counted * 1000))), `#map-source debería enseñar la hora local de counted_at (${localTime.format(new Date(counted * 1000))}); dice «${source.text}»`);
    check(source.title && /09:00|9:00/.test(source.title), `el title del <time> debería llevar la hora UTC (09:00); dice «${source.title}»`);
    await p.close();

    // progress a medias: #heat-progress dice cuánto falta y se ve lo ya contado.
    const half = await openHeat(open, { change: (data) => ({ ...data, progress: { done: 120, of: 720 } }) }), { page: ph } = half;
    const progress = await text(half, "#heat-progress");
    check(/contando los d[ií]as anteriores/i.test(progress) && containsNumber(progress, 120) && containsNumber(progress, 720) && /horas?/i.test(progress), `con progress 120 de 720, #heat-progress debería decir «Contando los días anteriores: 120 de 720 horas»; dice «${progress}»`);
    check(await shown(half, "#heat-progress"), "con progress a medias debería verse #heat-progress");
    check(await count(half, "#heat-list button[data-heat-item]") > 0, "con progress a medias se debería ver lo que ya está contado");
    await half.close();
    const done = await openHeat(open), { page: pd } = done;
    const settledProgress = await pd.evaluate(() => { const n = document.querySelector("#heat-progress"); return n.checkVisibility?.() ? n.innerText : ""; });
    check(!flat(settledProgress), `con progress al día no debería verse #heat-progress; dice «${flat(settledProgress)}»`);
    await done.close();

    // first: null.
    const none = await openHeat(open, { change: (data) => ({ ...data, first: null }) }), { page: pn } = none;
    const mapText = await pn.locator("#tab-map").innerText();
    check(has(mapText, "Aún no hay nada que contar en este servidor."), `con first: null debería decir «Aún no hay nada que contar en este servidor.»; se lee «${flat(mapText).slice(0, 300)}»`);
    await none.close();

    // world_size: null, sin summary ni picture.
    const noMap = await openHeat(open, { change: (data) => { const d = copy(data); d.world_size = null; delete d.summary; delete d.picture; return d; } }), { page: pw } = noMap;
    const worldText = await pw.locator("#tab-map").innerText();
    check(has(worldText, "Este servidor aún no ha mandado su mapa."), `sin world_size debería decir «Este servidor aún no ha mandado su mapa.»; se lee «${flat(worldText).slice(0, 300)}»`);
    check(await count(noMap, "#heat-list button[data-heat-item]") === 0 && await count(noMap, ".heat-mark") === 0, "sin world_size no debería haber sitios ni marcas");
    await noMap.close();
  });

  await part("K18 · pocos días", async (check) => {
    const p = await openHeat(open, { change: (body) => ({ ...body, first: NOW - 3 * 24 * HOUR, comparable: false }) }), said = await text(p, "#map-source");
    check(/desde/i.test(said), `con 3 días de datos y 7 elegidos, dice desde cuándo: «${said}»`);
    await p.close();
  });
});

// Un marcador de mapa para el servidor de ejemplo del otro servidor.
function panelMapAnswer(recorded) {
  const base = "GET /api/servers/nexo-1/map";
  return ({ recorded: r }) => ({ ...(r || recorded[base].body), world_size: W, has_image: true, players: [{ ...(r || recorded[base].body).players[0], steam64: ANA, name: "Ana", x: 5200, z: 6400 }] });
}
function containsFirstNumber(text, n) {
  const first = String(text).trim().match(/^\D*(\d+)/);
  return Boolean(first && Number(first[1]) === n);
}
async function zoomIn(p, times) {
  await p.page.evaluate((n) => { const button = document.querySelector("#zoom-in"); for (let i = 0; i < n; i++) button.click(); }, times);
  await p.frame();
}
// La barra de una fila es un degradado que cambia de color donde acaba.
const barShare = (button) => button.locator("i").evaluate((n) => Number(/([\d.]+)%/.exec(getComputedStyle(n).backgroundImage)[1]) / 100);
