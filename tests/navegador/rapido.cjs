// Prueba de navegador de la parte 21 de CONTRATOS.md: buscar y filtrar sin esperar (R1 a R8).
"use strict";
const { bench, copy, deferred } = require("./banco.cjs");
const NOW = Date.parse("2026-12-22T10:00:00Z"), EVENTS = "GET /api/servers/nexo-1/server-events", MAP = "GET /api/servers/nexo-1/map";
const steam = (n) => "7656119" + String(1000000000 + n);

// ---- datos de mentira, clonados de lo grabado ------------------------------------------------
function directorio(recorded, n, par = false) {
  const s = copy(recorded["GET /api/servers/nexo-1/state"].body), base = s.players[0];
  s.players = Array.from({ length: n }, (_, i) => ({ ...copy(base), steam64: steam(i), uid: "uid-" + i, name: `Jugador ${String(i).padStart(4, "0")}`,
    dayz_name: `Jugador ${String(i).padStart(4, "0")}`, steam_name: `Steam ${i}`, adm_name: `Adm ${i}`, online: par ? i % 2 === 0 : i % 10 === 0, online_since: null }));
  s.counts = { players: n, online: s.players.filter((p) => p.online).length, groups: 0 }; s.now = NOW / 1000;
  return s;
}
function mapa(recorded, n, extra = null) {
  const m = copy(recorded[MAP].body), base = m.players[0];
  m.players = Array.from({ length: n }, (_, i) => ({ ...copy(base), uid: "uid-" + i, steam64: steam(i), name: `Jugador ${String(i).padStart(4, "0")}`,
    x: 1000 + i * 10, z: 2000 + i * 10, online: i % 10 === 0 }));
  if (extra) m.players.push({ ...copy(base), ...extra });
  return m;
}
function banlist(recorded, n) {
  const b = copy(recorded["GET /api/cftools/banlist"].body), base = b.bans[0], nombre = (i) => `Jugador ${String(i).padStart(4, "0")}`;
  b.bans = Array.from({ length: n }, (_, i) => ({ ...copy(base), id: "ban-" + i, ban_id: "ban-" + i, active: true, status: "active", name: nombre(i),
    player_name: nombre(i), steam64: steam(i), cftools_id: "", reason: `Motivo ${i}`, expires_at: null }));
  b.configured = true; b.truncated = false;
  return b;
}
function battleye(ng, ni) {
  const guid = (i) => ({ n: i + 1, guid: (i + 1).toString(16).padStart(32, "0"), name: `Bloqueado ${i}`, steam64: steam(i), minutes_left: i % 2 ? 30 : null, reason: `Motivo ${i}` });
  const ip = (i) => ({ n: i + 1, ip: `10.0.${Math.floor(i / 200)}.${i % 200 + 1}`, minutes_left: 10, reason: `IP ${i}` });
  return { ok: true, guid_bans: Array.from({ length: ng }, (_, i) => guid(i)), ip_bans: Array.from({ length: ni }, (_, i) => ip(i)) };
}
function eventos(recorded, n, tag) {
  const base = recorded["GET /api/servers/nexo-1/server-events?limit=100"].body, e = base.events[0];
  const list = Array.from({ length: n }, (_, i) => ({ ...copy(e), t: 1797930000 - i * 60, raw: `${tag}-${i}`, cursor: `c-${tag}-${i}`, text: `${tag} ${i}` }));
  return { categories: base.categories, list };
}

// ---- ayudas ----------------------------------------------------------------------------------
const filas = (p, sel) => p.page.locator(sel).count();
const texto = (p, sel) => p.page.locator(sel).innerText();
const filasEventos = (p) => filas(p, "#events-body tr:not(.event-day)");
// Con los datos ya puestos: antes hay una sola fila, la de «Cargando…».
const llena = (p, ...listas) => p.until(async () => (await Promise.all(listas.map((sel) => filas(p, sel)))).every((n) => n > 1), 8000);
const quieto = async (p) => { await p.until(async () => p.calls.every((c) => c.done), 8000); await p.frame(); };
const esperaTexto = (p, sel, esperado, ms = 5000) => p.until(async () => (await texto(p, sel)).trim() === esperado, ms);
async function dice(p, check, sel, esperado, que) { const v = (await texto(p, sel)).trim(); return check(v === esperado, `${que} dice «${v}» y debería decir «${esperado}»`); }
const par = async (p, a, b) => { const [x, y] = await Promise.all([texto(p, a), texto(p, b)]); return [x.trim(), y.trim()]; };
// Baja hasta la última fila pintada y espera a que el panel añada la siguiente tanda.
async function mas(p, sel, want) {
  if (await filas(p, sel) < want) { await p.page.locator(sel).last().scrollIntoViewIfNeeded(); await p.until(async () => await filas(p, sel) >= want, 5000); }
  return filas(p, sel);
}
// Una lista por tandas: 60 de entrada, 200 más al acercarse al final y entera al llegar al final.
async function tandas(p, check, sel, total, nombre) {
  let n = await filas(p, sel);
  check(n === 60, `al abrir ${nombre} hay ${n} filas pintadas y deberían ser 60`);
  if (total > 260) { n = await mas(p, sel, 260); check(n === 260, `al acercarse al final de ${nombre} hay ${n} filas y deberían ser 260 (200 más)`); }
  n = await mas(p, sel, total);
  check(n === total, `al llegar al final de ${nombre} hay ${n} filas y deberían ser ${total}`);
}
// Deja que se apliquen las tandas que el navegador tenga pendientes: el observador de intersección va por fotogramas.
async function estable(p, sel) { let antes = -1, ahora = await filas(p, sel); while (antes !== ahora) { antes = ahora; await p.frame(); ahora = await filas(p, sel); } return ahora; }
// Suma los elementos que Chromium vuelve a estilar con `cambio`: no depende de lo rápido que vaya el equipo.
async function traza(browser, page, cambio) {
  await browser.startTracing(page, { categories: ["disabled-by-default-devtools.timeline", "devtools.timeline"] });
  await cambio();
  await page.waitForTimeout(300);
  const { traceEvents } = JSON.parse((await browser.stopTracing()).toString());
  return (traceEvents || []).filter((e) => e.name === "UpdateLayoutTree" && e.ph === "X").reduce((sum, e) => sum + (e.args?.elementCount || 0), 0);
}

bench("RÁPIDO", async ({ open, check, part, recorded }) => {
  await part("R1 · un cambio pequeño", async (check) => {
    for (const [width, height, touch] of [[1440, 1000, false], [390, 844, true]]) {
      const p = await open({ width, height, touch, answers: { "GET /api/servers/nexo-1/state": directorio(recorded, 1857), "GET /api/cftools/banlist": banlist(recorded, 1214) } });
      const { page } = p, browser = page.context().browser();
      for (const name of ["groups", "map", "events", "bans", "incidents", "ranking", "chat", "social", "tasks", "chatty", "players"]) await p.tab(name);
      await llena(p, "#players-body tr");
      await quieto(p);
      const cambio = async (que, accion) => {
        const n = await traza(browser, page, accion);
        check(n <= 300, `a ${width} px, ${que} recalcula ${n} elementos y deberían ser 300 como mucho`);
      };
      await cambio("mover el foco a un buscador", () => page.focus("#search"));
      await page.evaluate(() => document.activeElement?.blur());
      await p.tab("bans"); await p.until(async () => await page.locator("#bans-status").isVisible(), 8000); await quieto(p);
      await cambio("esconder un aviso", () => page.evaluate(() => { document.getElementById("bans-status").hidden = true; }));
      await page.evaluate(() => document.getElementById("search-toggle").click());
      await p.until(async () => await page.locator("#global-search").isVisible(), 4000);
      await page.focus("#global-search"); await quieto(p);
      await cambio("escribir una letra en #global-search", () => page.keyboard.type("a"));
      await p.close();
    }
  });
  await part("R2 · por tandas", async (check) => {
    const p = await open({ answers: { "GET /api/servers/nexo-1/state": directorio(recorded, 300), "GET /api/cftools/banlist": banlist(recorded, 300),
      "GET /api/servers/nexo-1/bans": battleye(300, 290) } });
    const { page } = p;
    await llena(p, "#players-body tr");
    await dice(p, check, "#players-count", "300", "el recuento de Jugadores");
    await tandas(p, check, "#players-body tr", 300, "Jugadores");
    const fila = page.locator("#players-body tr").nth(70), abrir = fila.locator(".row-link[data-card]"), nombre = (await abrir.innerText()).trim();
    await abrir.click();
    const abierta = await p.until(async () => await page.evaluate(() => document.getElementById("detail").open), 3000), titulo = abierta ? (await texto(p, "#detail-title")).trim() : "nada";
    check(abierta && titulo === nombre, `la fila 71 de Jugadores (segunda tanda) ${abierta ? `abre «${titulo}»` : "no abre ficha"} y debería abrir la de «${nombre}»`);
    await page.keyboard.press("Escape"); await p.tab("bans");
    await llena(p, "#cf-ban-body tr", "#guid-body tr", "#ip-body tr");
    check((await texto(p, "#cf-ban-count")).trim() === "300 activos" && (await texto(p, "#cf-ban-results")).trim() === "300 de 300",
      `los recuentos de CFTools dicen «${await texto(p, "#cf-ban-count")}» y «${await texto(p, "#cf-ban-results")}» y deberían decir el total, 300`);
    await tandas(p, check, "#cf-ban-body tr", 300, "bans de CFTools");
    await dice(p, check, "#guid-count", "300", "el recuento de bans por GUID");
    await tandas(p, check, "#guid-body tr", 300, "bans por GUID");
    await page.locator("#guid-body [data-unban]").nth(70).click();
    const dialogo = await p.until(async () => await page.evaluate(() => document.getElementById("action-dialog").open), 3000), accion = dialogo ? (await texto(p, "#action-title")).trim() : "nada";
    check(dialogo && accion === "Quitar ban", `el botón de la fila 71 de bans por GUID ${dialogo ? `abre «${accion}»` : "no abre confirmación"} y debería abrir «Quitar ban»`);
    if (dialogo) await page.click("#action-cancel");
    await dice(p, check, "#ip-count", "290", "el recuento de bans por IP");
    await tandas(p, check, "#ip-body tr", 290, "bans por IP");
    await p.close();

    const q = await open({ width: 390, height: 844, touch: true, answers: { "GET /api/cftools/banlist": banlist(recorded, 130), "GET /api/servers/nexo-1/bans": battleye(120, 110) } });
    await q.tab("bans");
    await llena(q, "#cf-ban-body tr", "#guid-body tr");
    const etiquetas = (sel, i) => q.page.locator(sel).nth(i).evaluate((row) => [...row.cells].map((c) => c.dataset.label || "").join(" | "));
    const cf0 = await etiquetas("#cf-ban-body tr", 0), g0 = await etiquetas("#guid-body tr", 0);
    await mas(q, "#cf-ban-body tr", 130); await mas(q, "#guid-body tr", 120);
    const cf70 = await etiquetas("#cf-ban-body tr", 70), g70 = await etiquetas("#guid-body tr", 70);
    check(cf70 === cf0, `en móvil, una fila de la segunda tanda de CFTools lleva «${cf70}» y las primeras «${cf0}»`);
    check(g70 === g0, `en móvil, una fila de la segunda tanda de bans por GUID lleva «${g70}» y las primeras «${g0}»`);
    await q.close();
  });
  await part("R2 · la lista del mapa", async (check) => {
    const p = await open({ answers: { [MAP]: mapa(recorded, 300) } });
    const { page } = p;
    await p.tab("map"); await p.until(async () => await page.locator("#map-side-tab-players").count() > 0, 5000);
    await page.click("#map-side-tab-players"); await p.until(async () => await filas(p, "#map-player-list li") > 0, 8000);
    await dice(p, check, "#map-players-count", "30/300", "el recuento de la lista del mapa");
    await tandas(p, check, "#map-player-list li", 300, "la lista de jugadores del mapa");
    await p.close();
  });
  await part("R3 · un refresco", async (check) => {
    let cambio = false; // Con los mismos datos, un refresco no repinta nada y la prueba no diría nada.
    const p = await open({ clock: true, answers: { "GET /api/servers/nexo-1/state": () => {
      const s = directorio(recorded, 300, true);
      if (cambio) s.players[2].name = s.players[2].dayz_name = "Jugador 0002 bis";
      return s;
    } } });
    const { page } = p, prim = () => page.locator("#players-body tr td").first().innerText(), est = () => p.calls.filter((c) => c.path === "/api/servers/nexo-1/state" && c.done).length;
    const foto = () => page.evaluate(() => [document.querySelectorAll("#players-body tr").length, Math.round(scrollY), document.documentElement.scrollHeight,
      document.activeElement?.dataset?.focus || ""].join(" | "));
    await llena(p, "#players-body tr"); await quieto(p);
    await page.fill("#search", "Jugador");
    await p.until(async () => await filas(p, "#players-body tr") === 60, 4000);
    check(await filas(p, "#players-body tr") === 60, `tras buscar «Jugador» hay ${await filas(p, "#players-body tr")} filas pintadas y debería volver a la primera tanda de 60`);
    await mas(p, "#players-body tr", 260);
    // Una de la segunda tanda y lejos de su final: desde la 250 empieza la tercera, y a veces llegaba a mitad de la prueba.
    await page.locator("#players-body tr .row-link[data-card]").nth(100).focus();
    const pintadas = await estable(p, "#players-body tr");
    check(pintadas >= 260, `la prueba necesita más de una tanda pintada para el refresco y hay ${pintadas} filas`);
    const antes = await foto(), pedidas = est();
    cambio = true;
    await p.advance(16000, 1000);
    await p.until(async () => est() > pedidas && !(await page.locator("#refresh").getAttribute("aria-busy")), 8000);
    await p.frame();
    check((await texto(p, "#players-body")).includes("Jugador 0002 bis"), "el refresco no trae el nombre nuevo de un jugador");
    const despues = await foto();
    check(despues === antes, `tras un refresco con la misma búsqueda se ve «${despues}» y debería seguir «${antes}» (filas | desplazamiento | alto | foco)`);
    await page.evaluate(() => scrollTo(0, 0)); await page.fill("#search", "Jugador 01");
    await p.until(async () => (await prim()).includes("Jugador 0100"), 4000);
    check(await filas(p, "#players-body tr") === 60, `al cambiar la búsqueda hay ${await filas(p, "#players-body tr")} filas pintadas y debería volver a la primera tanda de 60`);
    await page.evaluate(() => scrollTo(0, 0)); await page.fill("#search", "");
    await p.until(async () => (await prim()).includes("Jugador 0000"), 4000);
    check(await filas(p, "#players-body tr") === 60, `al quitar la búsqueda hay ${await filas(p, "#players-body tr")} filas pintadas y debería volver a la primera tanda de 60`);
    await mas(p, "#players-body tr", 260);
    await page.evaluate(() => scrollTo(0, 0)); await page.selectOption("#player-filter", "online");
    await esperaTexto(p, "#players-count", "150 de 300", 4000);
    check(await filas(p, "#players-body tr") === 60, `al cambiar el filtro hay ${await filas(p, "#players-body tr")} filas pintadas y debería volver a la primera tanda de 60`);
    await p.close();
  });
  await part("R4 · el señalado en el mapa", async (check) => {
    let version = 1;
    const p = await open({ clock: true, answers: { [MAP]: () => mapa(recorded, 300, { uid: "uid-zulu", steam64: steam(9000), name: "Zulu", x: 5000, z: 5000, online: version === 1 }) } });
    const { page } = p, zulu = () => page.locator("#map-player-list li").filter({ hasText: "Zulu" }), mapaPedido = () => p.calls.filter((c) => c.path === "/api/servers/nexo-1/map").length;
    const estado = () => page.evaluate(() => {
      const todos = [...document.querySelectorAll("#map-player-list li")], li = todos.find((l) => l.textContent.includes("Zulu"));
      return li ? [li.className, li.querySelector(".map-player")?.getAttribute("aria-current") || "", todos.indexOf(li)].join(" | ") : "";
    });
    await p.tab("map"); await p.until(async () => { await page.clock.runFor(50); return await page.locator("#map-side-tab-players").count() > 0; }, 5000);
    await page.click("#map-side-tab-players"); await p.until(async () => { await page.clock.runFor(50); return await filas(p, "#map-player-list li") > 0; }, 8000);
    check(await zulu().count() === 1, "la prueba necesita al jugador Zulu en la primera tanda de la lista del mapa");
    await zulu().locator(".map-player").click();
    check((await estado()).startsWith("located | true"), `al señalar a Zulu en el mapa su fila queda «${await estado()}» y debería quedar marcada (located y aria-current="true")`);
    version = 2; const pedidos = mapaPedido();
    await p.advance(16000, 1000);
    await p.until(async () => mapaPedido() > pedidos, 5000);
    await p.until(async () => { await page.clock.runFor(50); return await filas(p, "#map-player-list li") !== 60; }, 4000);
    const tras = await estado(), posicion = tras ? Number(tras.split(" | ")[2]) : -1;
    check(tras.startsWith("located | true") && posicion > 60, `tras el refresco Zulu queda en la posición ${posicion} («${tras}») y debería seguir en la lista, marcado`);
    await p.close();
  });
  await part("R5 · los resultados antes que el total", async (check) => {
    const { list: evs, categories: cat } = eventos(recorded, 250, "ev"), total = deferred();
    let pedido = null, cuenta = null;
    const p = await open({ answers: { [EVENTS]: ({ url }) => {
      const q = url.searchParams.get("q");
      if (q === "ev" && url.searchParams.get("limit") === "0") { cuenta = url.search; return total.promise; }
      if (q === "ev") { pedido = url.search; return { events: evs.slice(0, 100), categories: cat, matched: null, next_before: "c1" }; }
      return { events: [], categories: cat, matched: 0, next_before: null };
    } } });
    const { page } = p;
    await p.tab("events"); await esperaTexto(p, "#events-total", "0 eventos", 4000);
    await page.fill("#events-search", "ev"); await p.until(async () => pedido !== null, 4000);
    check(Boolean(pedido) && pedido.includes("count=0"), `la página de resultados se pide con count=0 y se ha pedido «${pedido}»`);
    const cien = await p.until(async () => await filasEventos(p) === 100, 5000);
    check(cien, `al buscar «ev» se ven ${await filasEventos(p)} filas y deberían verse los 100 resultados («${(await texto(p, "#events-body")).replace(/\s+/g, " ").slice(0, 50)}»)`);
    const enCurso = [await texto(p, "#events-total"), await texto(p, "#events-loaded")].map((t) => t.trim());
    check(enCurso[0] === "Contando eventos…" && enCurso[1] === "Mostrando 100", `sin total se lee «${enCurso.join("» y «")}» y debería decir «Contando eventos…» y «Mostrando 100»`);
    await p.until(async () => cuenta !== null, 4000);
    const plano = (x) => [...x].map(([k, v]) => k + "=" + v).sort().join("&"), esperado = new URLSearchParams({ q: "ev", until: String(evs[0].t), limit: "0" });
    check(cuenta && plano(new URLSearchParams(cuenta)) === plano(esperado), `el total se pide con «${cuenta || "nada"}» y debería pedirse con los mismos filtros, limit=0 y until=${evs[0].t}`);
    total.resolve({ events: [], categories: cat, matched: 250, next_before: null });
    const llegado = await esperaTexto(p, "#events-total", "250 eventos", 5000), [tl, ll] = await par(p, "#events-total", "#events-loaded");
    check(llegado && ll === "Mostrando 100 de 250", `al llegar el total se lee «${tl}» y «${ll}» y debería decir «250 eventos» y «Mostrando 100 de 250»`);
    await p.close();
    const q = await open({ answers: { [EVENTS]: () => ({ events: evs.slice(0, 100), categories: cat, matched: 137, next_before: "c1" }) } });
    await q.tab("events");
    const ya = await esperaTexto(q, "#events-total", "137 eventos", 5000), [tq, lq] = await par(q, "#events-total", "#events-loaded");
    check(ya && lq === "Mostrando 100 de 137", `con matched en la respuesta se lee «${tq}» y «${lq}» y debería decir «137 eventos» y «Mostrando 100 de 137»`);
    await q.page.waitForTimeout(400);
    const segundas = q.calls.filter((x) => x.path.endsWith("/server-events") && x.search.includes("limit=0"));
    check(segundas.length === 0, `si la primera respuesta ya trae matched no debería pedirse el total y se ha pedido «${segundas.map((x) => x.search).join(", ")}»`);
    await q.close();
  });
  await part("R6 · cargar más y el total que falla", async (check) => {
    const { list: evs, categories: cat } = eventos(recorded, 250, "ev");
    const p = await open({ answers: { [EVENTS]: ({ url }) => {
      const s = url.searchParams;
      if (s.has("since")) return { events: [evs[0]], categories: cat, matched: 1, next_before: null };
      if (s.get("limit") === "0") return { status: 500, body: {} };
      if (s.has("before")) return { events: evs.slice(100, 200), categories: cat, matched: null, next_before: null };
      return { events: evs.slice(0, 100), categories: cat, matched: null, next_before: "c1" };
    } } });
    const { page } = p;
    await p.tab("events"); await p.until(async () => await filasEventos(p) === 100, 5000);
    const caido = await esperaTexto(p, "#events-total", "Más de 100 eventos", 5000);
    check(caido, `si falla el total, #events-total dice «${await texto(p, "#events-total")}» y debería decir «Más de 100 eventos»`);
    check(await filasEventos(p) === 100, `si falla el total quedan ${await filasEventos(p)} resultados y deberían seguir ahí los 100`);
    check(!(await page.locator("#events-error").isVisible()), `si falla el total sale un error que no debería salir: «${await texto(p, "#events-error")}»`);
    if (await page.locator("#events-more").isVisible()) {
      await page.click("#events-more");
      const fin = await esperaTexto(p, "#events-total", "200 eventos", 5000), [tn, tl] = await par(p, "#events-total", "#events-loaded");
      check(fin && tl === "Mostrando 200 de 200 · Fin del historial", `se lee «${tn}» y «${tl}» y debería decir «200 eventos» y «Mostrando 200 de 200 · Fin del historial»`);
      const totales = p.calls.filter((x) => x.path.endsWith("/server-events") && x.search.includes("limit=0"));
      check(totales.length === 1, `«Cargar más» ha vuelto a pedir el total: ${totales.map((x) => x.search).join(", ")}`);
    } else check(false, "con el total caído no está a la vista «Cargar más» para seguir cargando eventos");
    await p.close();

    const u = eventos(recorded, 250, "ev"), nuevo = (t, n) => ({ ...u.list[0], t: u.list[0].t + t, raw: "nuevo-" + n, cursor: "cn-" + n, text: "nuevo " + n });
    const q = await open({ answers: { [EVENTS]: ({ url }) => {
      const s = url.searchParams;
      if (s.has("since")) return { events: [nuevo(300, 1), nuevo(240, 2), u.list[0]], categories: u.categories, matched: 2, next_before: null };
      if (s.get("limit") === "0") return { events: [], categories: u.categories, matched: 250, next_before: null };
      return { events: u.list.slice(0, 100), categories: u.categories, matched: null, next_before: "c1" };
    } } });
    await q.tab("events"); await esperaTexto(q, "#events-total", "250 eventos", 6000);
    await q.tab("players"); await q.tab("events");
    const suma = await esperaTexto(q, "#events-total", "252 eventos", 5000);
    check(suma, `los eventos nuevos del sondeo no suman al total: dice «${await texto(q, "#events-total")}» y debería decir «252 eventos»`);
    check((await texto(q, "#events-new")).includes("2 eventos nuevos"), `no avisa de los dos eventos nuevos del sondeo: «${(await texto(q, "#events-new")).trim()}»`);
    await q.close();
  });
  await part("R7 · otra búsqueda", async (check) => {
    const alfa = eventos(recorded, 100, "alfa").list, delta = eventos(recorded, 100, "delta").list, zeta = eventos(recorded, 1, "zeta").list, cats = eventos(recorded, 1, "x").categories;
    const cuentaAlfa = deferred(), paginaBeta = deferred(), paginaGamma = deferred(), paginaZeta = deferred();
    let cuenta = null;
    const p = await open({ answers: { [EVENTS]: ({ url }) => {
      const s = url.searchParams, q = s.get("q"), porTanda = s.get("limit") === "100";
      if (q === "alfa" && s.get("limit") === "0") { cuenta = url.search; return cuentaAlfa.promise; }
      if (q === "zeta") { if (s.get("limit") === "0") return { events: [], categories: cats, matched: 4, next_before: null }; return paginaZeta.promise; }
      if (porTanda && q === "alfa") return { events: alfa, categories: cats, matched: null, next_before: "ca" };
      if (porTanda && q === "beta") return paginaBeta.promise;
      if (porTanda && q === "gamma") return paginaGamma.promise;
      return { events: [], categories: cats, matched: 0, next_before: null };
    } } });
    const { page } = p, cortes = [], pedidas = () => p.calls.filter((c) => c.path.endsWith("/server-events"));
    page.on("requestfailed", (r) => { if (r.url().includes("server-events")) cortes.push(r.url()); });
    const pedida = (tag) => p.until(async () => pedidas().some((c) => c.search.includes(`q=${tag}&limit=100`)), 4000);
    await p.tab("events"); await esperaTexto(p, "#events-total", "0 eventos", 4000);
    await page.fill("#events-search", "beta"); await pedida("beta");
    await page.fill("#events-search", "gamma"); await pedida("gamma");
    const cortaPagina = await p.until(async () => cortes.some((u) => u.includes("q=beta&") && u.includes("limit=100")), 2500);
    check(cortaPagina, `al buscar «gamma» no se corta la página de «beta»: se han cortado ${cortes.length} peticiones y ninguna es la suya`);
    paginaBeta.resolve({ events: delta, categories: cats, matched: 77, next_before: null });
    await page.waitForTimeout(300);
    const cuela = (await texto(p, "#events-body")).includes("delta") || (await texto(p, "#events-total")).trim() === "77 eventos";
    check(!cuela, `lo que contesta tarde la página de «beta» sí se ve: «${await texto(p, "#events-total")}»`);
    paginaGamma.resolve({ events: [{ ...zeta[0], text: "gamma 0" }], categories: cats, matched: 3, next_before: null });
    const gamma = await esperaTexto(p, "#events-total", "3 eventos", 4000);
    check(gamma && (await texto(p, "#events-body")).includes("gamma 0"), `tras contestar «gamma» se lee «${await texto(p, "#events-total")}» y debería verse «3 eventos» con su resultado`);
    await page.fill("#events-search", "alfa");
    if (!await p.until(async () => cuenta !== null, 4000)) check(false, `al buscar «alfa» no se pide su recuento aparte (limit=0): pedidas «${pedidas().map((c) => c.search).join(" ")}»`);
    else {
      await page.fill("#events-search", "zeta"); await pedida("zeta");
      const cortaCuenta = await p.until(async () => cortes.some((u) => u.includes("q=alfa") && u.includes("limit=0")), 2500);
      check(cortaCuenta, `al buscar otra cosa no se corta el recuento de «alfa»: pedido «${cuenta}» y no está entre las ${cortes.length} peticiones cortadas`);
      cuentaAlfa.resolve({ events: [], categories: cats, matched: 999, next_before: null });
      await page.waitForTimeout(300);
      check((await texto(p, "#events-total")).trim() !== "999 eventos", `el recuento de «alfa» que contesta tarde sí se ve: «${await texto(p, "#events-total")}»`);
      paginaZeta.resolve({ events: zeta, categories: cats, matched: 4, next_before: null });
      const fin = await esperaTexto(p, "#events-total", "4 eventos", 4000);
      check(fin && (await texto(p, "#events-body")).includes("zeta 0"), `al contestar «zeta» se lee «${await texto(p, "#events-total")}» y debería verse «4 eventos» con su resultado`);
    }
    await p.close();
  });
  await part("R8 · buscar baneos", async (check) => {
    const lista = banlist(recorded, 5), b = lista.bans;
    Object.assign(b[0], { name: "José Cañón", player_name: "José Cañón", steam64: steam(700), reason: "Trampas" });
    Object.assign(b[1], { name: "Marta", player_name: "Marta", steam64: steam(701), cftools_id: "6053f2ab12cd34ef56789012", reason: "Evasión de baneo" });
    Object.assign(b[2], { name: "Berto", player_name: "Berto", steam64: "", cftools_id: "6053deadbeef000011112222", reason: "Prohibición temporal" });
    const p = await open({ answers: { "GET /api/cftools/banlist": lista } });
    const { page } = p;
    await p.tab("bans"); await esperaTexto(p, "#cf-ban-results", "5 de 5", 8000);
    for (const [dicho, esperado, quien] of [["JOSE CANON", "1 de 5", "José Cañón"], ["cañon", "1 de 5", "José Cañón"], ["0000701", "1 de 5", "Marta"],
      ["6053F2AB", "1 de 5", "Marta"], ["EVASION", "1 de 5", "Marta"], ["prohibicion", "1 de 5", "Berto"]]) {
      await page.fill("#cf-ban-search", dicho);
      const sale = (await texto(p, "#cf-ban-results")).trim(), cuerpo = await texto(p, "#cf-ban-body");
      check(sale === esperado && cuerpo.includes(quien), `buscando «${dicho}» en los baneos de CFTools se lee «${sale}» y debería decir «${esperado}» con ${quien}`);
    }
    await page.fill("#cf-ban-search", "zzz");
    const vacio = (await texto(p, "#cf-ban-results")).trim();
    check(vacio === "0 de 5" && (await texto(p, "#cf-ban-body")).includes("Sin coincidencias"), `buscando «zzz» se lee «${vacio}» y debería decir «0 de 5» con «Sin coincidencias»`);
    await p.close();
  });
});
