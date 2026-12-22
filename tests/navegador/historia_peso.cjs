// El modo historia va suave en un móvil corriente con «Todas», con un jugador y comparando dos: 30 días, 20.010 puntos y 2.010 eventos cada uno.
// Mide como mapa_peso.cjs.
//   node tests/navegador/historia_peso.cjs                   todo
//   node tests/navegador/historia_peso.cjs dos               solo la comparación
//   node tests/navegador/historia_peso.cjs "uno · tiempo"    solo esa parte
"use strict";
const { bench } = require("./banco.cjs");
const { medidor, suma: total, mejorDe } = require("./medida.cjs");
const DIAS = 30, PUNTOS = 667, HOY = Date.parse("2026-12-22T08:00:00Z") / 1000;
const steam = (n) => "7656119" + String(n).padStart(10, "0");

// Un jugador que entra todos los días cinco horas y media y no para de andar. La sesión más nueva va primero, como en la ruta.
function historia(index) {
  let seed = 7 + index;
  const azar = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const track = [], events = [], sessions = [];
  for (let d = DIAS - 1; d >= 0; d--) {
    const start = HOY - index * 11 - d * 86400 - PUNTOS * 30, end = start + (PUNTOS - 1) * 30;
    let x = 2000 + azar() * 11000, z = 2000 + azar() * 11000, rumbo = azar() * 6.28;
    for (let i = 0; i < PUNTOS; i++) {
      rumbo += (azar() - .5) * .6;
      if (x < 300 || x > 15000 || z < 300 || z > 15000) rumbo += 3.14;
      x += Math.cos(rumbo) * 75; z += Math.sin(rumbo) * 75;
      track.push([start + i * 30, Math.round(x), Math.round(z)]);
    }
    const at = (i) => track[track.length - PUNTOS + i];
    const add = (i, kind, category, important, text, more = {}) => events.push({ t: at(i)[0] + 3, kind, category, role: "self", important, text, pos: [at(i)[1], at(i)[2]], ...more });
    add(0, "connected", "connection", true, "se conectó");
    for (let k = 1; k <= 65; k++) {
      const i = k * 10;
      if (k % 6 === 0) add(i, "killed", "death", true, `mató al jugador "Jugador ${k}" con AKM a ${20 + k} m`, { role: "killer", other: { steam64: steam(100 + k), name: "Jugador " + k } });
      else add(i, "hit", "hit", false, `golpeado por Infected en Torso por ${k} de daño`);
    }
    add(PUNTOS - 1, "disconnected", "disconnection", true, "se desconectó");
    sessions.unshift({ start, end, start_known: true, end_known: true, kills: 10, deaths: 0 });
  }
  return ({ url }) => {
    const get = (name) => url.searchParams.has(name) ? Number(url.searchParams.get(name)) : null;
    const since = get("since") ?? sessions[0].start, until = get("until") ?? HOY, inside = (t) => t >= since - 1 && t <= until + 1;
    return { server_id: "nexo-1", steam64: url.pathname.split("/")[5], name: "Jugador " + index, retention_days: DIAS, since, until, track_since: sessions.at(-1).start, truncated: false,
      sessions, track: track.filter(([t]) => inside(t)), events: events.filter((e) => inside(e.t)) };
  };
}
const historias = [historia(0), historia(1)];

const estado = ({ recorded, n }) => ({ ...recorded, players: Array.from({ length: 220 }, (_, i) => ({ ...recorded.players[0], uid: "u" + i, steam64: steam(i), name: "Jugador " + i, dayz_name: "Jugador " + i, steam_name: "Steam " + i,
  online: i < 60, dead: false, group_id: null, group_name: "", live_position: i < 60 ? [(i * 137 + n * 3) % 15000, (i * 911) % 15000, 100] : null })) });
const mapa = ({ recorded, n }) => ({ ...recorded, players: Array.from({ length: 220 }, (_, i) => ({ uid: "u" + i, steam64: steam(i), name: "Jugador " + i, x: (i * 137 + (i < 60 ? n * 3 : 0)) % 15000, z: (i * 911) % 15000,
  event: "connected", age_seconds: 30, online: i < 60, live: i < 60, group_id: null })) });

const max = (list) => Math.round(Math.max(...list));
let tareas;

async function abrir(open, dos) {
  const rutas = (dos ? [0, 1] : [0]).map((i) => `GET /api/servers/nexo-1/players/${steam(i)}/history`);
  const p = await open({ width: 390, height: 844, touch: true, answers: { "GET /api/servers/nexo-1/state": estado, "GET /api/servers/nexo-1/map": mapa, ...Object.fromEntries(rutas.map((ruta, i) => [ruta, historias[i]])) } });
  p.rutas = rutas;
  if (dos) {
    await p.tab("map");
    await p.page.locator("#map-side-tab-players").tap();
    for (const i of [0, 1]) await p.page.locator(`li:has(.map-player-name:text-is("Jugador ${i}")) .map-compare`).tap();
    await p.page.waitForSelector("#map-history[data-comparing] [aria-current=true]");
  } else {
    // Desde la ficha: no depende de cómo se pinten los marcadores.
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    await p.page.evaluate((id) => [...document.querySelectorAll("#players-body .row-link")].find((b) => b.closest("tr").textContent.includes(id)).click(), steam(0));
    await p.page.waitForSelector('[data-player-action="history"]', { state: "visible" });
    await p.page.evaluate(() => [...document.querySelectorAll('[data-player-action="history"]')].find((b) => b.checkVisibility()).click());
    await p.page.waitForSelector("#history-sessions button", { state: "attached" });
  }
  await p.page.waitForTimeout(500);
  tareas ??= await medidor(p.context);
  return p;
}
// Las respuestas grandes tardan en leerse: se espera a que la página pare de trabajar.
const quieta = async (p) => { await p.page.waitForTimeout(500); await p.page.evaluate(() => new Promise((done) => requestIdleCallback(done, { timeout: 4000 }))); await p.page.waitForTimeout(300); };
async function elegir(p, selector) {
  const n = p.rutas.map((ruta) => p.count(ruta));
  await p.page.evaluate((s) => document.querySelector(s).click(), selector);
  if (!await p.until(() => p.rutas.every((ruta, i) => p.count(ruta) > n[i]))) throw new Error("al elegir otra sesión no se vuelve a pedir la historia");
  await p.page.waitForSelector("#history-clock:not([hidden])");
  await quieta(p);
}
const TODAS = '[data-session="all"]', imagen = (p) => p.page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));

bench("PESO DE LA HISTORIA", async ({ open, part }) => {
  for (const dos of [false, true]) {
    const quien = dos ? "dos" : "uno", comparando = dos ? " comparando" : "";
    let p; // La abre la primera parte que toque; con «Todas» puesto, vale para las demás.
    const nueva = async () => { await p?.close(); p = await abrir(open, dos); };
    const conTodas = async (repite) => { if (repite || !p) await nueva(); if (!await p.page.locator(TODAS + "[aria-current=true]").count()) await elegir(p, TODAS); };

    await part(quien + " · elegir", async (check) => {
      const [una, todas] = await mejorDe([100, 100], async () => {
        await nueva();
        const una = max(await tareas(p.page, () => elegir(p, "#history-sessions button:not([data-session=all]):nth-last-child(2)"))), todas = max(await tareas(p.page, () => elegir(p, TODAS)));
        console.log(`elegir${comparando}: una sesión, ${una} ms seguidos; todas, ${todas} (máximo 100)`);
        return [una, todas];
      });
      check(una < 100, `elegir una sesión bloquea la página ${una} ms seguidos en un móvil; máximo 100`);
      check(todas < 100, `elegir «Todas» bloquea la página ${todas} ms seguidos en un móvil; máximo 100`);
      const eventos = await p.page.locator("#history-count").innerText(), sesiones = await p.page.locator("#history-sessions [data-session]").count() - 1;
      check(eventos === `1 a 100 de ${360 * p.rutas.length}` && sesiones === 30 * p.rutas.length && !await p.page.locator("#history-retry").count(), `faltan datos en la historia: eventos «${eventos}», ${sesiones} sesiones`);
      if (dos) for (const i of [0, 1]) check(await p.page.locator(`#history-events [data-player="${steam(i)}"]`).count() > 0, "faltan los eventos del jugador " + i);
      await p.shot("peso-" + quien);
    });

    await part(quien + " · arrastre", async (check) => {
      const [ms] = await mejorDe([35], async (repite) => {
        await conTodas(repite);
        await p.page.evaluate(() => document.querySelector("#map-stage").scrollIntoView({ block: "center" }));
        const start = await p.page.evaluate(() => {
          const box = document.querySelector("#map-stage").getBoundingClientRect(), around = [-16, -8, 0, 8, 16];
          for (let y = box.top + box.height * .8; y > box.top + 30; y -= 4) for (let x = box.right - 24; x > box.left + box.width * .4; x -= 4)
            if (around.every((dx) => around.every((dy) => { const node = document.elementFromPoint(x + dx, y + dy); return node?.closest("#map-stage") && !node.closest("button, input"); }))) return [x, y];
          return null;
        });
        if (!start) throw new Error("no hay un hueco sin marcas donde apoyar el dedo");
        // Lo que se mueve se mide con una marca, si la hay a la vista: el lienzo no se puede leer desde fuera.
        const spot = () => p.page.evaluate(() => Object.fromEntries([...document.querySelectorAll(".history-mark")].slice(0, 400).map((b, i) => [i, b.getBoundingClientRect().left])));
        const before = await spot(), MOVES = 36;
        await p.fingers("touchStart", [start]);
        const list = await tareas(p.page, async () => { for (let i = 1; i <= MOVES; i++) { await p.fingers("touchMove", [[start[0] - i * 4, start[1] - i * 2]]); await imagen(p); } });
        await p.fingers("touchEnd", []);
        await p.page.waitForTimeout(300);
        const after = await spot(), moved = Object.keys(before).filter((k) => k in after).map((k) => before[k] - after[k]).sort((a, b) => a - b), movido = Math.round(moved[Math.floor(moved.length / 2)] ?? 0);
        const ms = Math.round(total(list) / MOVES);
        console.log(`arrastrar${comparando}: ${ms} ms por imagen (máximo 35), ${movido} px`);
        check(movido > 100, `el dedo tenía que mover las marcas unos 144 px y las ha movido ${movido}`);
        return [ms];
      });
      check(ms < 35, `al arrastrar con «Todas», cada imagen cuesta ${ms} ms de procesador en un móvil; máximo 35`);
    });

    await part(quien + " · tiempo", async (check) => {
      const [ms] = await mejorDe([35], async (repite) => {
        await conTodas(repite);
        const PASOS = 36, antes = await p.page.locator("#history-moment").textContent();
        const list = await tareas(p.page, async () => {
          for (let i = 1; i <= PASOS; i++) {
            await p.page.evaluate((k) => { const r = document.querySelector("#history-time"), lo = Number(r.min || 0), hi = Number(r.max || 100); r.value = String(lo + (hi - lo) * k); r.dispatchEvent(new Event("input", { bubbles: true })); }, i / (PASOS + 1));
            await imagen(p);
          }
        });
        const ms = Math.round(total(list) / PASOS);
        console.log(`mover el tiempo${comparando}: ${ms} ms por imagen (máximo 35)`);
        check(await p.page.locator("#history-moment").textContent() !== antes, "al mover la línea de tiempo no cambia la hora");
        if (dos) check(await p.page.locator("#history-cursor").isVisible() && await p.page.locator("#history-cursor-b").isVisible(), "falta el cursor de uno de los dos");
        return [ms];
      });
      check(ms < 35, `al mover la línea de tiempo con «Todas», cada imagen cuesta ${ms} ms de procesador en un móvil; máximo 35`);
    });

    if (!dos) await part(quien + " · refresco", async (check) => {
      const [ms] = await mejorDe([100], async (repite) => {
        await conTodas(repite);
        const list = await tareas(p.page, async () => {
          for (let i = 0; i < 3; i++) {
            const n = p.count("GET /api/servers/nexo-1/state");
            await p.page.evaluate(() => document.querySelector("#refresh").click());
            await p.until(() => p.count("GET /api/servers/nexo-1/state") > n);
            await p.page.waitForTimeout(700);
          }
        });
        console.log(`refrescar con la historia abierta: ${max(list)} ms seguidos (máximo 100), ${Math.round(total(list) / 3)} en total`);
        return [max(list)];
      });
      check(ms < 100, `un refresco con la historia abierta bloquea la página ${ms} ms seguidos en un móvil; máximo 100`);
    });
    // La traza mide todas las páginas del navegador: la de uno no puede quedarse trabajando mientras se mide la de dos.
    await p?.close();
  }
});
