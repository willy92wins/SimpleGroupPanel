// Prueba de navegador de la parte 9 del contrato: coordenadas del mapa y zonas de botín, también en el panel local.
"use strict";
const fs = require("node:fs"), path = require("node:path");
const { bench, copy, ANA, BERTO, CARLA } = require("./banco.cjs");
const { tell, place } = require("./vista-datos.cjs");
const base = "GET /api/servers/nexo-1/", N = 1797930000;
// Las zonas de verdad del repositorio: se comprueba el color que dejan en el mapa.
const LAYERS = path.join(__dirname, "../../maps/chernarus-loot");
const CATALOG = JSON.parse(fs.readFileSync(path.join(LAYERS, "loot-tiers.json"), "utf8"));
const layer = (id) => ({ body: fs.readFileSync(path.join(LAYERS, id + ".png")), contentType: "image/png" });
const person = (steam64, name, x, z, i) => ({ uid: "uid-" + i, steam64, name, x, z, event: "connected", age_seconds: 5, online: true, live: true, group_id: null });
const people = [person(ANA, "Ana", 5200, 6400, 1), person(BERTO, "Berto", 8000, 9000, 2)];
// Carla solo sale desde la segunda respuesta: así se sabe que un refresco ya se ha pintado.
const mapAnswer = (extra = {}) => ({ recorded, n }) => ({ ...recorded, players: n > 1 ? [...people, person(CARLA, "Carla", 3000, 3000, 3)] : people, ...extra });
const clipboard = () => Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { (window.__copied ??= []).push(t); } } });
const copied = (page) => page.evaluate(() => window.__copied || []);
const tick = (page) => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
const text = (page, s) => page.locator(s).innerText();
const pointer = async (page) => (await text(page, "#map-coords")).match(/X (\d+) · Z (\d+)/)?.slice(1).map(Number);
// Dónde se ve en la pantalla un punto del mundo, y qué color tiene ahí el mapa.
const spot = (page, x, z) => page.evaluate(([a, b]) => { const s = document.querySelector("#map-stage").getBoundingClientRect(), p = project(mapView(), a, b); return [s.left + p.x, s.top + p.y]; }, [x, z]);
const ink = (page, x, z) => page.evaluate(([a, b]) => {
  const c = document.querySelector("#map-stage canvas"), p = project(mapView(), a, b), k = c.width / c.clientWidth;
  return [...c.getContext("2d").getImageData(Math.round(p.x * k), Math.round(p.y * k), 1, 1).data].slice(0, 3);
}, [x, z]);
const apart = (a, b) => Math.hypot(...a.map((v, i) => v - b[i]));
const view = (page) => page.evaluate(() => [Math.round(camera.x), Math.round(camera.z), camera.zoom]);
const wide = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const sizes = (page, s) => page.$$eval(s, (all) => all.filter((n) => n.checkVisibility()).map((n) => ({ id: n.id || n.textContent.trim().slice(0, 20), alto: Math.round(n.getBoundingClientRect().height), letra: parseFloat(getComputedStyle(n).fontSize) })));
const go = async (page, value) => { await page.locator("#map-coordinate-input").fill(value); await page.locator("#map-coordinate-go").click(); await tick(page); };
const box = (page, id) => page.locator(`#loot-tier-layers input[data-loot-tier="${id}"]`);
const loaded = (page, id) => page.waitForFunction((i) => i ? lootTierLayers.get(i).bitmap : [...lootTierLayers.values()].every((l) => l.bitmap), id).then(() => tick(page));

// `serve(id, route)` puede contestar por su cuenta a la imagen de una zona; si no devuelve true, va la de verdad. p.asked apunta las que se piden.
async function openMap(open, { map, answers, serve, ...options } = {}) {
  const p = await open({ init: clipboard, ...options, answers: { [base + "map"]: mapAnswer(map), [base + "group-history"]: { items: [], next_before: null }, ...answers } });
  p.asked = [];
  await p.page.route("http://panel.test/api/**/map/loot-tiers/*", async (route) => {
    const { pathname } = new URL(route.request().url()), id = pathname.split("/").pop();
    p.asked.push(pathname);
    if (!await serve?.(id, route)) await route.fulfill(layer(id)).catch(() => { /* La página ya canceló la petición. */ });
  });
  await p.tab("map");
  await p.page.waitForFunction(() => state.map && document.querySelector("#map-stage canvas").width > 0);
  await tick(p.page);
  return p;
}

bench("ZONAS", async ({ open, part, recorded }) => {
  await part("Z1", async (check) => {
    const p = await openMap(open), { page } = p;
    check(await text(page, "#map-coords") === "X — · Z —" && await page.locator("#map-copy-coordinates").isDisabled(), "hay coordenadas antes de señalar nada: " + await text(page, "#map-coords"));
    const [x, y] = await spot(page, 5000, 10000);
    await page.mouse.move(x, y);
    const read = await pointer(page);
    check(read && Math.hypot(read[0] - 5000, read[1] - 10000) < 40, "el puntero está en X 5000 · Z 10000 y pone " + await text(page, "#map-coords"));
    await page.locator("#map-stage").focus();
    await page.keyboard.press("Control+c");
    check((await copied(page)).at(-1) === read?.join(", "), `Ctrl+C no copia lo que marca el puntero (${read}): ` + JSON.stringify(await copied(page)));
    await page.mouse.down();
    await page.mouse.move(x + 90, y + 60, { steps: 5 });
    await tick(page);
    const dragged = await pointer(page);
    check(dragged && Math.hypot(dragged[0] - read[0], dragged[1] - read[1]) < 60, `al arrastrar, el punto agarrado se escapa del puntero: ${read} → ${dragged}`);
    await page.mouse.up();
    await page.mouse.move(5, 5);
    check(await pointer(page) && await page.locator("#map-copy-coordinates").isEnabled(), "al salir del mapa se pierde el último punto: " + await text(page, "#map-coords"));
    await page.locator("#map-copy-coordinates").click();
    check((await copied(page)).length === 2 && /^\d+, \d+$/.test((await copied(page)).at(-1)), "el botón no copia: " + JSON.stringify(await copied(page)));
    // Con tres números, el tercero es la altura, como en el ADM.
    for (const [value, x0, z0] of [["1234, 5678", 1234, 5678], ["pos=<9100.4, 2200.6, 13.2>", 9100, 2201], ["X 4000 · Z 12000", 4000, 12000], ["15360 0", 15360, 0]]) {
      await go(page, value);
      const [cx, cz] = await view(page), pin = await page.locator("#event-pin").evaluate((n) => !n.hidden && n.querySelector(".pin-label").textContent);
      check(Math.abs(cx - x0) <= 1 && Math.abs(cz - z0) <= 1 && pin === "Coordenadas", `«${value}» no lleva a su sitio o no lo marca: ${cx}, ${cz}, marca «${pin}»`);
      check((await text(page, "#event-context")).includes(`X ${x0}, Z ${z0}`), `«${value}» no dice adónde ha ido: ` + await text(page, "#event-context"));
    }
    await page.locator("#map-copy-coordinates").click();
    check((await copied(page)).at(-1) === "15360, 0", "tras ir a un punto, el botón copia otro: " + (await copied(page)).at(-1));
    const before = String(await view(page)), warning = () => page.locator("#map-coordinate-input").evaluate((n) => n.validationMessage);
    for (const [value, expected] of [["hola", /Introduce X y Z/], ["15361, 10", /entre 0 y 15360 m/], ["-1, 10", /entre 0 y 15360 m/], ["1e3, 10", /Introduce X y Z/], ["Infinity, 1", /Introduce X y Z/]]) {
      await go(page, value);
      check(expected.test(await warning()), `«${value}» no avisa como debe: «${await warning()}»`);
      check(String(await view(page)) === before, `«${value}» mueve el mapa`);
    }
    await page.locator("#map-coordinate-input").fill("10, 10");
    check(await warning() === "", "al corregir sigue el aviso");
    await page.locator("#event-dismiss").click();
    check(await page.locator("#event-pin").isHidden() && await page.locator("#event-context").isHidden(), "no se puede quitar la marca");
    await page.mouse.move(700, 500);
    await p.shot("mapa-escritorio");
    check(await wide(page) <= 1, `la página se desborda ${await wide(page)} px`);
    await p.close();
  });

  for (const [width, height] of [[390, 844], [768, 1024]]) await part("Z2 · " + width, async (check) => {
    const p = await openMap(open, { width, height, touch: true, map: { loot_tiers: CATALOG } }), { page } = p;
    await page.locator("#map-stage").scrollIntoViewIfNeeded();
    await page.touchscreen.tap(...await spot(page, 11000, 4000));
    await tick(page);
    const read = await pointer(page);
    check(read && Math.hypot(read[0] - 11000, read[1] - 4000) < 120, "se toca X 11000 · Z 4000 y pone " + await text(page, "#map-coords"));
    await page.locator("#map-copy-coordinates").tap();
    check((await copied(page)).at(-1) === read?.join(", "), `no copia lo tocado (${read}): ` + JSON.stringify(await copied(page)));
    await page.locator("#map-coordinate-input").fill("7500, 7500");
    await page.locator("#map-coordinate-go").tap();
    await tick(page);
    check(String((await view(page)).slice(0, 2)) === "7500,7500", "«7500, 7500» lleva a " + await view(page));
    const small = (await sizes(page, "#map-coordinate-form :is(input, button), #map-copy-coordinates, #fit-map, .layers label")).filter((m) => m.alto < (width === 768 && /^map-coordinate/.test(m.id) ? 44 : 40) || (m.id === "map-coordinate-input" && m.letra < 16));
    check(!small.length, "controles pequeños: " + JSON.stringify(small));
    check(await wide(page) <= 1, `la página se desborda ${await wide(page)} px`);
    await p.shot("mapa-" + width);
    await page.locator("#loot-tier-select-all").tap();
    await loaded(page);
    check(p.asked.length === CATALOG.tiers.length, "tocar «Todas» no pide todas las zonas: " + p.asked);
    await page.locator("#map-stage").scrollIntoViewIfNeeded();
    await tick(page);
    await p.shot("zonas-" + width);
    await page.locator(".layers").scrollIntoViewIfNeeded();
    await p.shot("capas-" + width);
    await p.close();
  });

  await part("Z3", async (check) => {
    const none = await openMap(open);
    check(await none.page.locator("#loot-tier-controls").isHidden(), "sale el bloque de zonas en un mapa que no las tiene");
    await none.close();
    const p = await openMap(open, { map: { loot_tiers: CATALOG } }), { page } = p, all = page.locator("#loot-tier-select-all");
    check(await page.locator("#loot-tier-controls").isVisible() && !p.asked.length, "falta el bloque de zonas o se descargan sin pedirlas: " + p.asked);
    const coast = [13165, 8777], middle = [9874, 8777], bare = await ink(page, ...coast);
    await box(page, "tier1").check();
    await loaded(page, "tier1");
    const green = await ink(page, ...coast);
    check(p.asked.join() === "/api/servers/nexo-1/map/loot-tiers/tier1", "no pide solo la zona marcada: " + p.asked);
    check(green[1] > bare[1] + 25 && green[1] > green[0] && green[1] > green[2], `la costa este no se tiñe de verde: ${bare} → ${green}`);
    check(apart(await ink(page, ...middle), bare) < 12, "el Tier 1 también tiñe el centro: " + await ink(page, ...middle));
    check(await all.evaluate((n) => n.indeterminate && !n.checked), "con una zona de varias, «Todas» no queda a medias");
    await all.click();
    await loaded(page);
    check(p.asked.length === CATALOG.tiers.length && await all.evaluate((n) => n.checked && !n.indeterminate), "«Todas» no enciende solo las que faltan: " + p.asked);
    await p.shot("zonas-escritorio");
    await page.evaluate(() => document.querySelector("#refresh").click());
    await page.waitForSelector('#markers .player[aria-label^="Carla"]', { state: "attached" });
    check(p.asked.length === CATALOG.tiers.length && await box(page, "tier3").isChecked(), "un refresco apaga las zonas o las vuelve a pedir: " + p.asked.length);
    // Con varias a la vez, cada una sigue en su sitio, y apagar una no toca las demás.
    const inland = await ink(page, ...middle);
    check(apart(await ink(page, ...coast), green) < 12 && apart(inland, bare) >= 12, `con todas a la vez falta alguna: ${await ink(page, ...coast)} y ${inland}`);
    await box(page, "tier1").uncheck();
    await tick(page);
    check(apart(await ink(page, ...coast), bare) < 12 && apart(await ink(page, ...middle), inland) < 12, "apagar una zona no la quita, o quita otra: " + await ink(page, ...coast) + " y " + await ink(page, ...middle));
    await box(page, "tier1").check();
    await loaded(page, "tier1");
    check(apart(await ink(page, ...coast), green) < 12, "al volver a encender una zona no sale: " + await ink(page, ...coast));
    await all.click();
    await tick(page);
    check(apart(await ink(page, ...coast), bare) < 12 && !await box(page, "tier1").isChecked(), "apagar «Todas» no limpia el mapa: " + await ink(page, ...coast));
    check(await page.evaluate(() => [...lootTierLayers.values()].every((l) => !l.bitmap) && !lootSheet), "al apagarlas, las imágenes siguen en memoria");
    for (const name of ["flags", "online", "offline", "unknown"]) await page.locator(`#map-layers input[data-layer="${name}"]`).uncheck();
    check(/Sin marcadores/.test(await text(page, "#map-status")), "con todo apagado no dice que no hay marcadores: " + await text(page, "#map-status"));
    await box(page, "tier2").check();
    await loaded(page, "tier2");
    check(await page.locator("#map-status").isHidden(), "con una zona a la vista sigue el aviso de mapa vacío");
    await p.close();
  });

  await part("Z4", async (check) => {
    let failing = true;
    const catalog = copy(CATALOG);
    catalog.tiers[1].label = '<img src=x onerror="window.__xss=1">';
    const p = await openMap(open, { map: { loot_tiers: catalog }, serve: async (id, route) => {
      if (id === "tier3") return true; // No contesta nunca.
      if (failing && id === "tier1") { await route.fulfill({ status: 404, json: { detail: "no hay una capa de botín con ese id" } }); return true; }
      if (failing && id === "tier4") { await route.fulfill({ body: "esto no es un PNG", contentType: "image/png" }); return true; }
    } }), { page } = p, warned = async () => /No se pudo cargar la capa de botín/.test(await text(page, "body"));
    check((await text(page, "#loot-tier-layers")).includes("<img src=x") && !await page.evaluate(() => window.__xss), "el nombre de la zona no se enseña como texto: " + await text(page, "#loot-tier-layers"));
    await box(page, "tier3").check();
    check(await p.until(() => p.asked.length === 1), "no pide la zona que se marca");
    await box(page, "tier3").uncheck();
    check(await p.until(() => page.evaluate(() => !lootTierLayers.get("tier3").controller && !lootTierLayers.get("tier3").bitmap)), "apagar una zona que no llega no corta la petición");
    check(!await warned(), "apagar una zona que no llega avisa de un fallo");
    for (const id of ["tier1", "tier4"]) {
      await box(page, id).click();
      await page.waitForFunction((i) => !document.querySelector(`[data-loot-tier="${i}"]`).checked, id);
      check(await warned() && (await text(page, "body")).includes(catalog.tiers.find((t) => t.id === id).label + "."), id + " no se puede cargar y no lo dice con su nombre");
    }
    failing = false;
    await box(page, "tier1").click();
    await loaded(page, "tier1");
    check(await box(page, "tier1").isChecked(), "tras fallar, no se puede volver a pedir");
    await p.close();
    const other = await openMap(open, { map: { loot_tiers: { ...CATALOG, world_size: 12800 } } });
    check(/tamaño distinto/.test(await text(other.page, "#loot-tier-note")) && !await other.page.locator("#loot-tier-layers input").count() && await other.page.locator("#loot-tier-select-all").isHidden(), "ofrece las zonas de un mapa de otro tamaño: " + await text(other.page, "#loot-tier-controls"));
    await other.close();
  });

  await part("Z5", async (check) => {
    const track = Array.from({ length: 41 }, (_, i) => [N + i * 30, 12000 + i * 7.5, 8000]);
    const events = [{ t: N, kind: "connected", category: "connection", role: "self", important: true, text: "se conectó", pos: [12000, 8000] }];
    const span = { since: N, until: N + 1200, open: false, start: N, end: N + 1200, played: 1200, meters: 300, kills: 0, deaths: 0, events: 1 };
    const history = { server_id: "nexo-1", steam64: ANA, name: "Ana", retention_days: 30, since: N, until: N + 1200, track_since: N, truncated: false,
      sessions: [{ start: N, end: N + 1200, start_known: true, end_known: true, kills: 0, deaths: 0 }], track, events, cuts: [0], guesses: [],
      days: [{ day: "2026-12-22", ...span }], runs: [{ ...span, born: false, sessions: 1, death: null }], steps: tell([place(N, N + 1200, ["connected", "disconnected"], [12000, 8000])], events) };
    const p = await openMap(open, { map: { loot_tiers: CATALOG }, answers: { [base + "players/" + ANA + "/history"]: history } }), { page } = p;
    await box(page, "tier1").check();
    await loaded(page, "tier1");
    const green = await ink(page, 13900, 10500);
    await page.locator('#markers .player[aria-label^="Ana"]').click();
    await page.locator('#player-menu [data-player-action="history"]').click();
    await page.waitForSelector("#map-history:not([hidden]) li[data-step]");
    await tick(page);
    const painted = await page.evaluate(() => {
      const c = document.querySelector("#map-stage canvas"), d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
      let n = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i + 1] > d[i] + 25 && d[i + 1] > d[i + 2] + 10) n++;
      return n;
    });
    check(!painted, `en la historia se siguen pintando las zonas: ${painted} px verdes`);
    check(await page.locator("#map-coordinate-form").isHidden() && await page.locator(".layers").isHidden(), "en la historia salen el buscador de coordenadas o las capas");
    const stage = await page.locator("#map-stage").boundingBox();
    await page.mouse.move(stage.x + stage.width / 2, stage.y + stage.height / 2);
    check(await pointer(page) && await page.locator("#map-coords").isVisible(), "en la historia no se ven las coordenadas del puntero: " + await text(page, "#map-coords"));
    await p.shot("historia-escritorio");
    await page.locator("#history-exit").click();
    await tick(page);
    check(apart(await ink(page, 13900, 10500), green) < 40, `al salir de la historia no vuelven las zonas: ${green} → ${await ink(page, 13900, 10500)}`);
    await go(page, "99999, 1");
    // Hasta que llega el mapa del otro no se puede copiar ni avisar de nada: hay que mirarlo después.
    await page.evaluate(() => selectServer("nexo-2"));
    await page.waitForFunction(() => server.id === "nexo-2" && mapReady());
    await tick(page);
    const left = await page.evaluate(() => {
      const input = document.querySelector("#map-coordinate-input");
      return { escrito: input.value, aviso: input.validationMessage, "se puede copiar": !document.querySelector("#map-copy-coordinates").disabled, zonas: [...lootTierLayers.values()].filter((l) => l.bitmap).length };
    });
    check(!left.escrito && !/entre 0/.test(left.aviso) && !left["se puede copiar"] && !left.zonas, "al cambiar de servidor quedan restos del otro: " + JSON.stringify(left));
    await p.close();
  });

  // El panel local no tiene Eventos ni varios servidores, pero sí mapa.
  await part("Panel local", async (check) => {
    const p = await openMap(open, { answers: {
      "GET /api/servers": { status: 404, body: {} }, "GET /api/state": recorded[base + "state"].body, "GET /api/server-events": { events: [] },
      "GET /api/map": { ...recorded[base + "map"].body, loot_tiers: CATALOG },
    } }), { page } = p;
    await page.waitForSelector("#markers button", { state: "attached" });
    check(!await page.locator("#nav-events").count(), "el panel local tiene Eventos");
    const dismiss = async (what) => {
      await page.locator("#event-dismiss").click();
      await tick(page);
      check(await page.locator("#event-pin").isHidden() && await page.locator("#event-context").isHidden(), "«Quitar marcador» no quita la marca de " + what);
    };
    for (const [value, x, z] of [["1234, 5678", 1234, 5678], ["4000 12000", 4000, 12000]]) {
      await go(page, value);
      check(await page.locator("#event-pin").evaluate((n) => !n.hidden) && (await text(page, "#event-context")).includes(`X ${x}, Z ${z}`), `«${value}» no marca su sitio: ` + await text(page, "#event-context"));
      await dismiss(`«${value}»`);
    }
    await page.locator("#map-side-tab-players").click();
    await page.locator("#map-player-list button").first().click();
    check(await p.until(() => page.locator("#event-context").isVisible()), "localizar a un jugador desde el lateral no lo marca");
    await dismiss("un jugador");
    check(await page.locator("#loot-tier-layers input").count() === CATALOG.tiers.length, "faltan zonas de botín: " + await page.locator("#loot-tier-layers input").count());
    await page.locator("#fit-map").click();
    await tick(page);
    const bare = await ink(page, 13900, 10500);
    await box(page, "tier1").check();
    await loaded(page, "tier1");
    check(p.asked.join() === "/api/map/loot-tiers/tier1" && apart(await ink(page, 13900, 10500), bare) > 40, `la zona marcada no se pinta: ${p.asked} · ${bare} → ${await ink(page, 13900, 10500)}`);
    await p.close();
  });
});
