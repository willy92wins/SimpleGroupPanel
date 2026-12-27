// Prueba de navegador de la parte 21 de CONTRATOS.md: los eventos del mapa (R9 a R11). El central falso guarda
// los eventos inventados y contesta since, limit y categories como el de verdad.
"use strict";
const { bench, copy } = require("./banco.cjs");

const R1 = "GET /api/servers/nexo-1/server-events", R2 = "GET /api/servers/nexo-2/server-events";
const T0 = 1797940000, ROWS = 500;
const CATS = ["connection", "disconnection", "death", "hit", "build", "item", "interaction", "other"];
const LABEL = { Conexión: "connection", Desconexión: "disconnection", Muerte: "death", Golpe: "hit", Construcción: "build",
  Objeto: "item", Interacción: "interaction", Otro: "other" };
const TOTALS = { connection: 12000, disconnection: 15000, death: 20000, hit: 25000, build: 13000, item: 18000, interaction: 11000, other: 9000 };
const fmt = new Intl.NumberFormat("es-ES");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

bench("EVENTOS DEL MAPA", async ({ open, part, recorded }) => {
  const TEMPLATE = recorded[R1 + "?limit=5000"].body.events[0];

  // Eventos inventados, del más nuevo al más viejo, con (t, raw) distinto en cada uno y pos para señalarlos.
  function events(n, base, { cats = (i) => CATS[i % 8], who = "Jugador", tag = "n1" } = {}) {
    return Array.from({ length: n }, (_, i) => {
      const t = base - i;
      return { ...copy(TEMPLATE), t, raw: `${tag} ${who} ${t} ${i}`, name: `${who}${i}`, category: cats(i),
        steam64: "7656119" + (1000000000 + i), pos: [1000 + i, 2000 + i] };
    });
  }
  // since incluye su segundo, nunca más de limit, del más nuevo al más viejo; los totales del servidor no encogen.
  const central = (list, totals = TOTALS) => ({ url }) => {
    const since = url.searchParams.get("since"), limit = Number(url.searchParams.get("limit") ?? 5000);
    const found = list.filter((e) => since === null || e.t >= Number(since)).sort((a, b) => b.t - a.t).slice(0, limit);
    return { events: copy(found), categories: { ...totals }, matched: found.length, next_before: null };
  };
  const rows = (p) => p.page.evaluate(() => [...document.querySelectorAll("#event-list > li")].filter((li) => !li.hidden)
    .map((li) => ({ t: Math.round(Date.parse(li.querySelector("time").getAttribute("datetime")) / 1000), cat: li.querySelector(".badge")?.textContent.trim() })));
  const times = (list) => list.map((r) => r.t);
  const same = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
  const head = (a, n = 4) => a.slice(0, n).join(", ") + (a.length > n ? "…" : "");
  const cat = (r) => LABEL[r.cat] || r.cat;
  const toggle = (p, type) => p.page.locator(`#event-filters input[value="${type}"]`).evaluate((node) => node.click());
  const scrollTop = (p) => p.page.locator("#event-list").evaluate((list) => list.scrollTop);
  const bottom = (p) => p.page.locator("#event-list").evaluate((list) => { list.scrollTop = list.scrollHeight; });
  const has = (p, t) => p.page.evaluate((time) => [...document.querySelectorAll("#event-list > li")].some((li) =>
    !li.hidden && Math.round(Date.parse(li.querySelector("time").getAttribute("datetime")) / 1000) === time), t);
  async function panel(openFn, answers) {
    const p = await openFn({ answers });
    await p.tab("map");
    await p.page.waitForSelector("#event-list > li", { state: "attached" });
    await p.page.waitForSelector("#event-list .event-locate:enabled");
    return p;
  }
  const reload = (p) => p.page.evaluate(() => refresh());
  // Suma los elementos que recalculan estilo durante el cambio y los 300 ms siguientes (como se cuenta en R1).
  async function recalc(page, run) {
    const browser = page.context().browser();
    await browser.startTracing(page, { categories: ["disabled-by-default-devtools.timeline", "devtools.timeline"] });
    await run();
    await sleep(300);
    const { traceEvents } = JSON.parse((await browser.stopTracing()).toString("utf8"));
    return traceEvents.filter((e) => e.name === "UpdateLayoutTree" && e.ph === "X")
      .reduce((sum, e) => sum + (e.args?.elementCount ?? e.args?.beginData?.elementCount ?? 0), 0);
  }

  await part("R9 · por tandas", async (check) => {
    const all = events(ROWS, T0), expected = all.map((e) => e.t);
    const p = await panel(open, { [R1]: central(all) });
    const start = await rows(p);
    check(start.length === 60, `R9: la primera tanda pinta ${start.length} filas y debería pintar 60 (las 60 más nuevas de los tipos marcados)`);
    check(same(times(start), expected.slice(0, start.length)), `R9: la primera tanda muestra ${head(times(start))} y deberían ser las 60 más nuevas: ${head(expected)}`);
    for (const target of [260, 460, 500]) {
      await bottom(p);
      await p.until(async () => (await rows(p)).length >= target, 4000);
      const now = await rows(p);
      check(now.length === target, `R9: al acercarse al final se ven ${now.length} filas y deberían verse ${target} (200 más cada vez hasta el último)`);
      check(same(times(now), expected.slice(0, now.length)), `R9: tras la tanda se ve ${head(times(now))} y deberían ser las más nuevas en orden: ${head(expected)}`);
    }
    const counts = await p.page.evaluate(() => Object.fromEntries([...document.querySelectorAll("#event-filters input")]
      .map((input) => [input.value, document.getElementById("event-count-" + input.value)?.textContent.trim()])));
    check(CATS.every((c) => counts[c] === fmt.format(TOTALS[c])), `R9: los números de los filtros son ${JSON.stringify(counts)} y deberían ser los totales del servidor, no los pintados`);
    await p.close();
  });

  await part("R9 · quitar y poner un tipo", async (check) => {
    const all = events(ROWS, T0), without = all.filter((e) => e.category !== "death").map((e) => e.t);
    const p = await panel(open, { [R1]: central(all) });
    await p.page.locator("#event-list").evaluate((list) => { list.scrollTop = 300; });
    await toggle(p, "death");
    await p.until(async () => (await rows(p)).every((r) => cat(r) !== "death"), 4000);
    let now = await rows(p), top = await scrollTop(p);
    check(now.every((r) => cat(r) !== "death"), `R9: tras quitar «Muerte» siguen viéndose ${now.filter((r) => cat(r) === "death").length} filas de ese tipo y no debería quedar ninguna`);
    check(now.length >= 60 && same(times(now), without.slice(0, now.length)), `R9: tras quitar «Muerte» la lista muestra ${head(times(now))} y debería completarse con los siguientes: ${head(without)}`);
    check(top === 0, `R9: al quitar un tipo la lista se queda a ${top} px del principio y debería subir arriba (0)`);
    await p.page.locator("#event-list").evaluate((list) => { list.scrollTop = 300; });
    await toggle(p, "death");
    await p.until(async () => (await rows(p)).some((r) => cat(r) === "death") && (await rows(p)).length >= 60, 4000);
    now = await rows(p); top = await scrollTop(p);
    check(same(times(now), all.slice(0, now.length).map((e) => e.t)), `R9: al volver a poner «Muerte» la lista muestra ${head(times(now))} y debería volver a su sitio: ${head(all.map((e) => e.t))}`);
    check(top === 0, `R9: al volver a poner un tipo la lista se queda a ${top} px del principio y debería subir arriba (0)`);
    await p.close();
  });

  await part("R9 · lo que recalcula", async (check) => {
    // Los que caben en el mapa: con unos cientos, tampoco se notaba antes.
    const all = events(5000, T0, { cats: (i) => (i % 2 === 0 ? "death" : CATS[i % 8]) });
    const p = await panel(open, { [R1]: central(all) });
    let max = T0 + 1;
    all.unshift(...events(1, max, { who: "Nuevo" }));
    const one = await recalc(p.page, async () => {
      await reload(p);
      await p.until(() => has(p, max), 9000);
    });
    check(await has(p, max), "R9: el refresco con un evento nuevo no llega a verse en la lista");
    check(one <= 300, `R9: un refresco con un evento nuevo recalcula ${one} elementos y el máximo es 300`);
    const off = await recalc(p.page, async () => {
      await toggle(p, "death");
      await p.until(async () => (await rows(p)).every((r) => cat(r) !== "death"), 4000);
    });
    check(off <= 1000, `R9: quitar un tipo recalcula ${off} elementos y el máximo es 1000`);
    await p.close();
  });

  await part("R10 · un refresco mientras se lee", async (check) => {
    const all = events(ROWS, T0);
    const p = await panel(open, { [R1]: central(all) });
    let max = T0 + 3;
    all.unshift(...events(3, max, { who: "Nuevo" }));
    await reload(p);
    await p.until(() => has(p, max), 9000);
    const first = await rows(p);
    check(first.length >= 60 && same(times(first), all.map((e) => e.t).slice(0, first.length)) && times(first).slice(0, 3).join() === [max, max - 1, max - 2].join(),
      `R10: tras un refresco con 3 eventos nuevos se ve ${head(times(first))} y deberían salir ${max}, ${max - 1}, ${max - 2} arriba, seguidos de los anteriores`);
    check(new Set(times(first)).size === first.length, `R10: tras el refresco con 3 eventos nuevos hay ${first.length - new Set(times(first)).size} filas repetidas y no debería repetirse ninguna`);
    await p.page.locator("#event-list").evaluate((list) => { list.scrollTop = 300; });
    await p.frame();
    const picked = await p.page.evaluate(() => {
      const list = document.getElementById("event-list"), box = list.getBoundingClientRect();
      const row = [...list.children].find((li) => { const r = li.getBoundingClientRect(); return !li.hidden && r.top >= box.top && r.bottom <= box.bottom; });
      const button = row?.querySelector(".event-locate");
      if (!button) return null;
      button.focus({ preventScroll: true });
      window.__focus = button; window.__row = row;
      return { t: Math.round(Date.parse(row.querySelector("time").getAttribute("datetime")) / 1000), top: row.getBoundingClientRect().top };
    });
    if (check(Boolean(picked), "R10: la prueba no encuentra ninguna fila visible en la lista para leer")) {
      max = T0 + 103;
      all.unshift(...events(100, max, { who: "Lote" }));
      await reload(p);
      await p.until(() => has(p, max), 9000);
      const after = await p.page.evaluate(() => ({
        focus: document.activeElement === window.__focus && window.__focus.isConnected,
        top: window.__row.isConnected ? window.__row.getBoundingClientRect().top : null,
        times: [...document.querySelectorAll("#event-list > li")].filter((li) => !li.hidden).map((li) => Math.round(Date.parse(li.querySelector("time").getAttribute("datetime")) / 1000)),
      }));
      check(after.focus, "R10: tras entrar 100 eventos nuevos el foco se ha ido del botón de la lista y debería seguir donde estaba");
      check(after.top != null && Math.abs(after.top - picked.top) <= 1,
        `R10: tras entrar 100 eventos nuevos la fila que se lee se movió ${after.top == null ? "y desapareció" : (after.top - picked.top).toFixed(1) + " px"} y no debería moverse (margen 1 px)`);
      check(new Set(after.times).size === after.times.length && after.times[0] === max && after.times.includes(max - 99),
        `R10: tras 100 eventos nuevos la lista empieza por ${head(after.times)} y debería empezar por ${max}…${max - 99} sin repetir ninguno`);
    }
    await p.close();
  });

  await part("R11 · el evento señalado", async (check) => {
    const all = events(ROWS, T0), target = T0 - 5, iso = new Date(target * 1000).toISOString(); // fila 6: tipo item
    const marked = (p) => p.page.evaluate(() => {
      const rows = [...document.querySelectorAll("#event-list > li")].filter((li) => !li.hidden);
      const located = rows.filter((li) => li.classList.contains("located")), row = located[0];
      const current = rows.reduce((n, li) => n + li.querySelectorAll("[aria-current]").length, 0);
      return { count: located.length, t: row ? Math.round(Date.parse(row.querySelector("time").getAttribute("datetime")) / 1000) : null,
        current, onLocate: Boolean(row?.querySelector(".event-locate[aria-current=true]")) };
    });
    const ok = (m) => m.count === 1 && m.t === target && m.current === 1 && m.onLocate;
    const say = (m) => `marcados=${m.count} (${m.t}), aria-current=${m.current}, en .event-locate=${m.onLocate}`;
    const p = await panel(open, { [R1]: central(all) });
    await p.page.locator(`#event-list > li:has(time[datetime="${iso}"]) .event-locate`).click();
    let m = await marked(p);
    check(ok(m), `R11: al señalar el evento ${iso} la lista queda ${say(m)} y debería quedar solo ese, con located y aria-current en su .event-locate`);
    const max = T0 + 70;
    all.unshift(...events(70, max, { who: "Nuevo" }));
    await reload(p);
    await p.until(async () => (await has(p, max)) && (await marked(p)).t === target, 9000);
    m = await marked(p);
    check(ok(m), `R11: tras un refresco con 70 eventos nuevos el evento señalado queda ${say(m)} y debería seguir en la lista, único y marcado`);
    await toggle(p, "item");
    await p.until(async () => (await marked(p)).count === 0, 4000);
    m = await marked(p);
    check(m.count === 0, `R11: al quitar «Objetos» el evento señalado sigue marcado (${say(m)}) y no debería quedar ninguno de ese tipo`);
    await toggle(p, "item");
    await p.until(async () => (await marked(p)).t === target, 4000);
    m = await marked(p);
    check(ok(m), `R11: al volver a poner «Objetos» el evento señalado queda ${say(m)} y debería volver a su sitio, único y marcado`);
    await p.close();
  });

  await part("R11 · cambiar de servidor", async (check) => {
    const one = events(ROWS, T0, { who: "Nexo", tag: "n1" }), two = events(30, T0 - 5000, { who: "Livonia", tag: "n2" });
    const world = copy(recorded["GET /api/servers/nexo-1/map"].body), state = copy(recorded["GET /api/servers/nexo-1/state"].body);
    const p = await panel(open, { [R1]: central(one), [R2]: central(two),
      "GET /api/servers/nexo-2/map": () => copy(world), "GET /api/servers/nexo-2/state": () => copy(state) });
    const before = await rows(p);
    check(before.some((r) => r.t === T0), `R11: antes de cambiar de servidor no se ve ningún evento de nexo-1: ${head(times(before))}`);
    await p.page.locator("#server-select").selectOption("nexo-2");
    const expected = two.map((e) => e.t);
    await p.until(async () => { const now = await rows(p); return now.length > 0 && now.every((r) => expected.includes(r.t)); }, 9000);
    const now = await rows(p);
    const old = now.filter((r) => one.some((e) => e.t === r.t)).length;
    check(now.length === 30 && same(times(now), expected),
      `R11: tras cambiar de servidor la lista muestra ${now.length} eventos (${head(times(now))}) y deberían ser solo los 30 del nuevo: ${head(expected)}`);
    check(!old, `R11: tras cambiar de servidor quedan ${old} eventos del servidor anterior y no debería quedar ninguno`);
    await p.close();
  });
});
