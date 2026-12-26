// Prueba de navegador de la parte 18 de CONTRATOS.md: nombres que ha usado un jugador (U1 a U7).
// Mira lo que ve quien usa el panel: ids, atributos y textos del contrato, sin suponer clases ni estructura.
"use strict";
const { bench, copy, deferred, HANG, ANA, BERTO, CARLA } = require("./banco.cjs");
const recorded = require("./api.json");

const BASE = "GET /api/servers/nexo-1/";
const TZ = "Europe/Madrid";
const XSS = '<img src=x onerror="window.__xss=1">';
const LARGO = "N".repeat(64);
const FANTASMA = "76561190000000077"; // No está en la última foto del servidor.
const DIC19 = "2026-12-19T23:30:00Z"; // En Madrid ya es el 20 dic; en UTC, el 19.
const clean = (text) => String(text ?? "").replace(/[\u00a0\u202f\s]+/g, " ").trim();
const two = (n) => String(n).padStart(2, "0");
const dayFmt = new Intl.DateTimeFormat("es-ES", { timeZone: TZ, day: "numeric", month: "short", year: "numeric" });
const localDay = (iso) => clean(dayFmt.format(new Date(iso)));
const utcStamp = (iso) => {
  const d = new Date(iso);
  return `${two(d.getUTCDate())}/${two(d.getUTCMonth() + 1)}/${d.getUTCFullYear()} ${two(d.getUTCHours())}:${two(d.getUTCMinutes())}:${two(d.getUTCSeconds())} UTC`;
};
const route = (steam, verb) => `GET /api/servers/nexo-1/players/${steam}/${verb}`;
const namesRoute = (steam = ANA) => route(steam, "names");
const site = (source, more = {}) => ({ source, now: false, since: null, last: null, ...more });
const named = (name, ...seen) => ({ name, seen });
const namesBody = (steam, names, steam_read_at = "2026-12-22T09:59:55Z") => ({ steam64: steam, names, steam_read_at });
const cftoolsOff = { configured: false, cftools_id: null, stats: null, status: null, detail: null };
const cftoolsBase = copy(recorded[BASE + `players/${ANA}/cftools`].body);
const cftoolsWith = (names) => ({ ...copy(cftoolsBase), stats: { ...copy(cftoolsBase.stats), names } });

function snapshot(change = () => {}) {
  const s = copy(recorded[BASE + "state"].body), base = s.players[0];
  s.players.push({ ...copy(base), uid: "uid-carla", steam64: CARLA, name: "Carla", dayz_name: "Carla", steam_name: "Carla", online: false, online_since: null });
  change(s);
  return s;
}
// Identidad, ficha de CFTools e inventario de un Steam64 que no es Ana, para no dejar rutas sin grabar.
function cardRoutes(steam, name) {
  return {
    [route(steam, "identity")]: { ...copy(recorded[BASE + `players/${ANA}/identity`].body), steam64: steam, name, dayz_name: name, steam_name: name },
    [route(steam, "cftools")]: cftoolsOff,
    [route(steam, "inventory")]: copy(recorded[BASE + `players/${ANA}/inventory`].body),
  };
}

bench("NOMBRES (U1 a U7)", async ({ open: rawOpen, part }) => {
  async function panel({ answers = {}, ...rest } = {}) {
    const p = await rawOpen({ clock: true, tz: TZ, answers: {
      "GET /api/cftools/bans": { configured: false, bans: [], unknown: false },
      [route(ANA, "cftools")]: cftoolsOff,
      ...answers,
    }, ...rest });
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    return p;
  }
  const openCard = async (p, steam) => {
    await p.page.locator(`#players-body [data-card="${steam}"]`).click();
    await p.page.waitForSelector("#detail[open]");
  };
  // Lo que se ve dentro de #player-names: sus filas [data-used-name], sus <time> y si está a la vista.
  const rowsInfo = (page) => page.evaluate(() => {
    const norm = (t) => String(t ?? "").replace(/[\u00a0\u202f\s]+/g, " ").trim();
    const box = document.getElementById("player-names");
    if (!box) return { missing: true, visible: false, text: "", rows: [] };
    return {
      missing: false,
      visible: box.getClientRects().length > 0 && !box.closest("[hidden]"),
      text: norm(box.innerText),
      rows: [...box.querySelectorAll("[data-used-name]")].map((row) => ({
        visible: row.getClientRects().length > 0,
        text: norm(row.innerText),
        times: [...row.querySelectorAll("time")].map((t) => ({ iso: t.getAttribute("datetime") || "", text: norm(t.textContent), title: t.getAttribute("title") || "" })),
      })),
    };
  });
  const hasTitle = (page) => page.evaluate(() => {
    const box = document.getElementById("player-names");
    if (!box) return false;
    const heads = [...box.querySelectorAll("h1, h2, h3, h4, h5, h6, [role=heading]")];
    return heads.some((h) => h.getClientRects().length > 0 && /^Nombres\b/.test(h.innerText.replace(/\s+/g, " ").trim()));
  });
  // El nombre y, por cada sitio, lo que dice de él. No supone separadores ni etiquetas: corta por los nombres de sitio.
  function splitSites(text) {
    const hits = [...text.matchAll(/\b(DayZ|Steam|CFTools)\b/g)], out = { name: clean(hits.length ? text.slice(0, hits[0].index) : text) };
    hits.forEach((hit, i) => { out[hit[1]] = clean(text.slice(hit.index + hit[1].length, i + 1 < hits.length ? hits[i + 1].index : text.length)); });
    return out;
  }
  const visibleRows = (info) => info.rows.filter((row) => row.visible);
  const rowName = (row) => splitSites(row.text).name;
  // Los nombres de cada parte no son unos trozos de otros, así que basta con que cada fila lo lleve delante, en su orden.
  const inOrder = (rows, expected) => rows.length === expected.length && expected.every((name, i) => rowName(rows[i]).includes(name));
  const isShown = async (page, selector) => page.locator(selector).first().isVisible().catch(() => false);
  const detailText = async (page) => clean(await page.locator("#detail").innerText());

  function checkRow(check, tag, row, spec) {
    const parts = splitSites(row.text), got = ["DayZ", "Steam", "CFTools"].filter((key) => key in parts), want = Object.keys(spec.sites);
    check(parts.name.includes(spec.name), `${tag}: la fila no lleva delante el nombre «${spec.name}»: «${row.text}»`);
    check(got.join() === want.join(), `${tag}: «${spec.name}» enseña los sitios ${got.join(", ") || "ninguno"}; se esperaban ${want.join(", ") || "ninguno"}`);
    for (const [key, phrases] of Object.entries(spec.sites)) {
      const slice = parts[key] ?? "";
      for (const phrase of phrases) check(slice.includes(phrase), `${tag}: «${spec.name}» en ${key} dice «${slice}» y falta «${phrase}»`);
      if (!phrases.length) check(!/\d{4}|\bahora\b|\bdesde\b|\bhasta\b|\bdel\b|última/.test(slice), `${tag}: «${spec.name}» en ${key} no debería llevar fecha: «${slice}»`);
    }
    if (spec.times != null) check(row.times.length === spec.times, `${tag}: «${spec.name}» lleva ${row.times.length} fechas en <time>; se esperaban ${spec.times}`);
    for (const t of row.times) {
      const valid = t.iso && Number.isFinite(Date.parse(t.iso));
      check(valid, `${tag}: «${spec.name}»: una fecha sin datetime (${t.iso})`);
      if (!valid) continue;
      const local = localDay(t.iso), utc = utcStamp(t.iso);
      check(t.text === local, `${tag}: «${spec.name}»: la fecha «${t.text}» no es la local «${local}» de ${t.iso}`);
      check(t.title.includes(utc), `${tag}: «${spec.name}»: el title de «${t.text}» es «${t.title}» y falta «${utc}»`);
    }
  }

  function rowAt(check, tag, rows, i, spec) {
    if (check(Boolean(rows[i]), `${tag}: falta la fila ${i + 1} para «${spec.name}»`)) checkRow(check, tag, rows[i], spec);
  }

  // ---- U1. Dónde y cómo -----------------------------------------------------------------------------
  await part("U1 · fechas", async (check) => {
    // Cada forma de U1, con un cambio que en Madrid cae en otro día que en UTC (22:30 o 23:30 UTC).
    const FORMAS = [
      { row: named("ANA", site("dayz", { now: true, since: "2024-05-18T22:30:00Z" }), site("steam", { now: true })),
        sites: { DayZ: ["ahora, desde el 19 may 2024"], Steam: ["ahora"] }, times: 1 },
      { row: named("VIEJO", site("dayz", { since: "2015-06-04T22:30:00Z", last: "2019-05-07T22:30:00Z" }), site("steam", { last: DIC19 })),
        sites: { DayZ: ["del 5 jun 2015 al 8 may 2019"], Steam: ["última vez el 20 dic 2026"] }, times: 3 },
      { row: named("NUEVO", site("cftools", { since: "2015-06-04T22:30:00Z" })), sites: { CFTools: ["desde el 5 jun 2015"] }, times: 1 },
      { row: named("MUDO", site("dayz"), site("steam")), sites: { DayZ: [], Steam: [] }, times: 0 },
      { row: named("TRES", site("dayz", { last: DIC19 }), site("steam"), site("cftools")), sites: { DayZ: ["última vez el 20 dic 2026"], Steam: [], CFTools: [] }, times: 1 },
    ];
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, FORMAS.map((f) => f.row)) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === FORMAS.length), "no salen las " + FORMAS.length + " filas de nombres");
    const info = await rowsInfo(page);
    check(info.visible && await hasTitle(page), "la ficha no enseña #player-names con el título «Nombres»");
    FORMAS.forEach((f, i) => rowAt(check, "fechas", info.rows, i, { name: f.row.name, sites: f.sites, times: f.times }));
    await p.close();
  });

  await part("U1 · en la foto y fuera", async (check) => {
    const enFoto = [named("ANA", site("dayz", { now: true, since: "2024-05-18T22:30:00Z" }), site("steam", { now: true })), named("BERTO", site("steam", { last: "2019-05-07T22:30:00Z" }))];
    let p = await panel({ answers: { [namesRoute()]: namesBody(ANA, enFoto) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 2), "el jugador que está en la foto no enseña sus nombres");
    let info = await rowsInfo(page);
    check(info.visible && await hasTitle(page), "el jugador que está en la foto no enseña #player-names con el título «Nombres»");
    rowAt(check, "en la foto", info.rows, 0, { name: "ANA", sites: { DayZ: ["ahora, desde el 19 may 2024"], Steam: ["ahora"] }, times: 1 });
    rowAt(check, "en la foto", info.rows, 1, { name: "BERTO", sites: { Steam: ["última vez el 8 may 2019"] }, times: 1 });
    await p.close();
    // Un Steam64 que no está en la última foto: la ficha se abre por el enlace, como en filtros.cjs (F8).
    p = await panel({ hash: "#tab=players&steam64=" + FANTASMA + "&server=nexo-1", answers: {
      ...cardRoutes(FANTASMA, "Fantasma"),
      [namesRoute(FANTASMA)]: namesBody(FANTASMA, [named("RECUERDO", site("dayz", { now: true }), site("steam", { now: true }))]),
    } });
    ({ page } = p);
    check(await p.until(() => page.evaluate(() => document.getElementById("detail").open)), "el enlace no abre la ficha del jugador que no está en la foto");
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 1), "el jugador que no está en la foto no enseña sus nombres");
    info = await rowsInfo(page);
    check(info.visible && await hasTitle(page), "sin foto no hay #player-names con el título «Nombres»");
    rowAt(check, "fuera de la foto", info.rows, 0, { name: "RECUERDO", sites: { DayZ: ["ahora"], Steam: ["ahora"] }, times: 0 });
    await p.close();
  });

  // ---- U2. Una petición por ficha --------------------------------------------------------------------
  await part("U2 · espera y ficha entera", async (check) => {
    const hold = deferred();
    const p = await panel({ answers: { [namesRoute()]: () => hold.promise, [route(ANA, "cftools")]: cftoolsWith([]) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(() => p.count(namesRoute()) === 1), "al abrir la ficha no se pide /names");
    // Lo demás de la ficha no espera a los nombres.
    check(await page.locator("#detail-overview").isVisible() && clean(await page.locator("#detail-overview").innerText()).includes("Dev"), "la ficha no se ve mientras los nombres no contestan");
    check(await p.until(async () => (await detailText(page)).includes("Tiempo jugado")), "las estadísticas de CFTools no salen mientras los nombres no contestan");
    const info = await rowsInfo(page);
    check(info.visible, "#player-names no está a la vista mientras se piden los nombres");
    check(info.text.includes("Buscando nombres…"), "mientras llega no dice «Buscando nombres…»: «" + info.text + "»");
    check(info.rows.length === 0, "mientras llega ya hay filas de nombres");
    hold.resolve(namesBody(ANA, [named("ANA", site("dayz", { now: true }))]));
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 1), "al contestar no salen los nombres");
    const after = await rowsInfo(page);
    check(!after.text.includes("Buscando nombres…"), "el aviso de espera se queda después de llegar los nombres");
    rowAt(check, "espera", after.rows, 0, { name: "ANA", sites: { DayZ: ["ahora"] }, times: 0 });
    const text = await detailText(page);
    check(clean(await page.locator("#detail-overview").innerText()).includes("Dev") && text.includes("Tiempo jugado"), "la ficha se pierde cuando llegan los nombres");
    check(p.count(namesRoute()) === 1, "se pide /names más de una vez al abrir la ficha: " + p.count(namesRoute()));
    await p.close();
  });

  await part("U2 · error 500 y Reintentar", async (check) => {
    const p = await panel({ answers: {
      [namesRoute()]: ({ n }) => n < 3 ? { status: 500, body: { error: "Fallo interno" } } : namesBody(ANA, [named("ANA", site("dayz", { now: true })), named("BERTO", site("steam", { last: DIC19 }))]),
      [route(ANA, "cftools")]: cftoolsWith([]),
    } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).text.includes("No se han podido cargar los nombres.")), "un 500 no dice «No se han podido cargar los nombres.»");
    check(await isShown(page, "#player-names-retry") && clean(await page.locator("#player-names-retry").innerText()) === "Reintentar", "tras el 500 no hay #player-names-retry «Reintentar»");
    check(await p.until(async () => clean(await page.locator("#detail-overview").innerText()).includes("Dev") && (await detailText(page)).includes("Tiempo jugado")), "el resto de la ficha no se ve tras el 500");
    check(!await page.locator("#player-names [role=status] #player-names-retry").count(), "«Reintentar» va dentro del aviso: el lector de pantalla lo anuncia con él");
    await page.locator("#player-names-retry").click();
    check(await p.until(async () => p.count(namesRoute()) === 2 && (await rowsInfo(page)).text.includes("No se han podido cargar los nombres.")), "si vuelve a fallar no lo dice");
    check(await p.until(() => page.evaluate(() => document.activeElement.id === "player-names-retry")), "si vuelve a fallar, el foco no sigue en «Reintentar»");
    await page.locator("#player-names-retry").click();
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 2), "«Reintentar» no vuelve a pedir los nombres");
    check(p.count(namesRoute()) === 3, "la ficha se ha pedido " + p.count(namesRoute()) + " veces; se esperaban 3");
    const after = await rowsInfo(page);
    check(!after.text.includes("No se han podido cargar"), "el aviso de error se queda tras reintentar");
    check(!await isShown(page, "#player-names-retry"), "«Reintentar» sigue a la vista cuando ya ha ido bien");
    rowAt(check, "reintento", after.rows, 0, { name: "ANA", sites: { DayZ: ["ahora"] }, times: 0 });
    rowAt(check, "reintento", after.rows, 1, { name: "BERTO", sites: { Steam: ["última vez el 20 dic 2026"] }, times: 1 });
    await p.close();
  });

  await part("U2 · refresco sin repetir ni parpadear", async (check) => {
    const CATORCE = ["ANA", "BERTO", "CARLA", "DIEGO", "ELENA", "FABIO", "GEMA", "HUGO", "IRENE", "JAVI", "KIRA", "LOLO", "MARTA", "NIEVES"];
    const names = CATORCE.map((name, i) => named(name, site("steam", i === 0 ? { now: true } : { last: DIC19 })));
    let cambio = false;
    const p = await panel({ answers: {
      [BASE + "state"]: () => snapshot((s) => { if (cambio) s.players[0].online = true; }),
      [namesRoute()]: namesBody(ANA, names),
    } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => visibleRows(await rowsInfo(page)).length === 6 && (await detailText(page)).includes("Desconectado")), "no salen los seis primeros nombres con la ficha de Ana");
    const more = page.locator("#player-names-more");
    check(await more.isVisible() && clean(await more.innerText()) === "Ver los 14 nombres", "el botón no dice «Ver los 14 nombres»: «" + clean(await more.innerText()) + "»");
    await more.click();
    let info = await rowsInfo(page);
    check(visibleRows(info).length === 14 && info.rows.length === 14, "«Ver los 14 nombres» no enseña los 14: " + visibleRows(info).length);
    check(clean(await more.innerText()) === "Ver menos", "tras abrir todos el botón no dice «Ver menos»");
    await more.focus();
    check(await page.evaluate(() => document.activeElement.id === "player-names-more"), "la prueba necesita el foco en «Ver menos»");
    await page.evaluate(() => {
      window.__nombres = { primera: document.querySelector("#player-names [data-used-name]"), mutaciones: 0 };
      new MutationObserver((list) => { window.__nombres.mutaciones += list.length; })
        .observe(document.getElementById("player-names"), { childList: true, subtree: true, characterData: true });
    });
    cambio = true;
    await p.advance(16000);
    check(await p.until(() => p.count(BASE + "state") >= 2 && p.calls.every((c) => c.done)), "el refresco no llega a pedir y recibir /state con datos nuevos");
    await p.frame();
    info = await rowsInfo(page);
    check((await detailText(page)).includes("En línea"), "los datos nuevos del refresco no se aplican a la ficha");
    check(p.count(namesRoute()) === 1, "el refresco repite la petición de nombres: " + p.count(namesRoute()));
    const after = await page.evaluate(() => ({
      misma: window.__nombres.primera === document.querySelector("#player-names [data-used-name]"), mutaciones: window.__nombres.mutaciones, foco: document.activeElement.id,
    }));
    check(after.misma && after.mutaciones === 0, "el refresco repinta #player-names (mutaciones: " + after.mutaciones + ")");
    check(after.foco === "player-names-more", "el refresco pierde el foco de «Ver menos»: está en «" + after.foco + "»");
    check(visibleRows(info).length === 14 && clean(await page.locator("#player-names-more").innerText()) === "Ver menos", "el refresco cierra «Ver menos»");
    check(inOrder(visibleRows(info), CATORCE), "los nombres cambian de orden o de texto tras el refresco: " + visibleRows(info).map(rowName).join());
    await p.close();
  });

  await part("U2 · cerrar y abrir otra antes de que conteste", async (check) => {
    const hold = deferred();
    const p = await panel({ answers: {
      ...cardRoutes(BERTO, "Berto"),
      [namesRoute(ANA)]: () => hold.promise,
      [namesRoute(BERTO)]: namesBody(BERTO, [named("BERTO", site("dayz", { now: true })), named("BERTO ANTES", site("steam", { last: DIC19 }))]),
    } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(() => p.count(namesRoute(ANA)) === 1), "al abrir la ficha de Ana no se pide /names");
    check(await p.until(async () => (await rowsInfo(page)).text.includes("Buscando nombres…")), "la ficha de Ana no dice «Buscando nombres…»");
    await page.keyboard.press("Escape");
    await page.waitForSelector("#detail", { state: "hidden" });
    await openCard(p, BERTO);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 2), "los nombres de Berto no salen al abrir su ficha");
    // Ahora contesta la de Ana, tarde.
    hold.resolve(namesBody(ANA, [named("ANA AJENA", site("dayz", { now: true }))]));
    const anaCall = p.calls.find((c) => c.method === "GET" && c.path === `/api/servers/nexo-1/players/${ANA}/names`);
    check(await p.until(() => anaCall?.done), "no se ha podido soltar la respuesta tardía de Ana");
    await p.frame();
    await p.advance(1000);
    const info = await rowsInfo(page);
    check(!info.text.includes("ANA AJENA"), "los nombres de Ana salen en la ficha de Berto: «" + info.text + "»");
    check(info.rows.length === 2 && inOrder(info.rows, ["BERTO", "BERTO ANTES"]), "la ficha de Berto no conserva sus dos nombres: " + info.rows.map(rowName).join());
    check(clean(await page.locator("#detail-title").innerText()).includes("Berto"), "la ficha abierta no es la de Berto");
    await p.close();
  });

  await part("U2 · petición colgada (HANG)", async (check) => {
    const p = await panel({ answers: { ...cardRoutes(BERTO, "Berto"), [namesRoute(ANA)]: HANG,
      [namesRoute(BERTO)]: namesBody(BERTO, [named("BERTO", site("dayz", { now: true })), named("BERTO ANTES", site("steam", { last: DIC19 }))]) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(() => p.count(namesRoute(ANA)) === 1), "al abrir la ficha de Ana no se pide /names");
    check(await p.until(async () => (await rowsInfo(page)).text.includes("Buscando nombres…")), "con la petición colgada no dice «Buscando nombres…»");
    check(clean(await page.locator("#detail-overview").innerText()).includes("Dev"), "con la petición de nombres colgada no se ve la ficha");
    await page.keyboard.press("Escape");
    await page.waitForSelector("#detail", { state: "hidden" });
    await openCard(p, BERTO);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 2), "después de una petición colgada no salen los nombres de Berto");
    const info = await rowsInfo(page);
    check(inOrder(info.rows, ["BERTO", "BERTO ANTES"]) && !info.text.includes("Buscando"), "la ficha de Berto se queda esperando o con nombres ajenos: «" + info.text + "»");
    await p.close();
  });

  // ---- U3. Los de CFTools ------------------------------------------------------------------------------
  await part("U3 · CFTools llega después", async (check) => {
    const hold = deferred();
    const p = await panel({ answers: {
      [namesRoute()]: namesBody(ANA, [named("ANA", site("dayz", { now: true })), named("VIEJO", site("steam", { last: "2019-05-07T22:30:00Z" }))]),
      [route(ANA, "cftools")]: () => hold.promise,
    } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 2), "antes de llegar CFTools no salen los dos nombres de /names");
    const before = await rowsInfo(page);
    check(!before.rows.some((row) => "CFTools" in splitSites(row.text)), "sin estadísticas ya se anuncia «CFTools»");
    hold.resolve(cftoolsWith(["ANA", "ana", "ElLobo"]));
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 4), "al llegar CFTools no se añaden sus nombres: " + (await rowsInfo(page)).rows.length);
    const info = await rowsInfo(page);
    // «ana» solo cambia una mayúscula de «ANA»: es otro nombre y va aparte, al final y sin fecha.
    check(inOrder(info.rows, ["ANA", "VIEJO", "ana", "ElLobo"]), "orden tras CFTools: " + info.rows.map(rowName).join());
    rowAt(check, "CFTools después", info.rows, 0, { name: "ANA", sites: { DayZ: ["ahora"], CFTools: [] }, times: 0 });
    rowAt(check, "CFTools después", info.rows, 1, { name: "VIEJO", sites: { Steam: ["última vez el 8 may 2019"] }, times: 1 });
    rowAt(check, "CFTools después", info.rows, 2, { name: "ana", sites: { CFTools: [] }, times: 0 });
    rowAt(check, "CFTools después", info.rows, 3, { name: "ElLobo", sites: { CFTools: [] }, times: 0 });
    const text = await detailText(page);
    check(text.includes("Tiempo jugado"), "las estadísticas de CFTools no se ven");
    check(!text.includes("Alias"), "«Alias» sigue saliendo en las estadísticas");
    await p.close();
  });

  await part("U3 · CFTools llega antes", async (check) => {
    const hold = deferred();
    const p = await panel({ answers: { [namesRoute()]: () => hold.promise, [route(ANA, "cftools")]: cftoolsWith(["Zeta", "ANA"]) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await detailText(page)).includes("Tiempo jugado")), "las estadísticas de CFTools no llegan antes que los nombres");
    check((await rowsInfo(page)).text.includes("Buscando nombres…"), "mientras los nombres no contestan no dice «Buscando nombres…»");
    hold.resolve(namesBody(ANA, [named("ANA", site("dayz", { now: true })), named("VIEJO", site("steam", { last: DIC19 }))]));
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 3), "al llegar /names no salen los tres nombres: " + (await rowsInfo(page)).rows.length);
    const info = await rowsInfo(page);
    check(inOrder(info.rows, ["ANA", "VIEJO", "Zeta"]), "orden con CFTools llegado antes: " + info.rows.map(rowName).join());
    rowAt(check, "CFTools antes", info.rows, 0, { name: "ANA", sites: { DayZ: ["ahora"], CFTools: [] }, times: 0 });
    rowAt(check, "CFTools antes", info.rows, 1, { name: "VIEJO", sites: { Steam: ["última vez el 20 dic 2026"] }, times: 1 });
    rowAt(check, "CFTools antes", info.rows, 2, { name: "Zeta", sites: { CFTools: [] }, times: 0 });
    check(!(await detailText(page)).includes("Alias"), "«Alias» sigue saliendo en las estadísticas");
    await p.close();
  });

  await part("U3 · CFTools sin configurar", async (check) => {
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, [named("ANA", site("dayz", { now: true })), named("VIEJO", site("steam", { last: DIC19 }))]) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 2), "con CFTools sin configurar no salen los nombres de /names");
    const info = await rowsInfo(page);
    check(!info.rows.some((row) => "CFTools" in splitSites(row.text)), "con CFTools sin configurar sale «CFTools» en los nombres");
    check(await p.until(async () => (await detailText(page)).includes("CFTools no está configurado")), "con CFTools sin configurar no se dice en las estadísticas");
    check(p.count(route(ANA, "cftools")) === 1, "no se pide CFTools una vez: " + p.count(route(ANA, "cftools")));
    await p.close();
  });

  // ---- U4. Muchos ------------------------------------------------------------------------------------------
  await part("U4 · seis nombres justos", async (check) => {
    const SEIS = ["ANA", "BERTO", "CARLA", "DIEGO", "ELENA", "FABIO"];
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, SEIS.map((name) => named(name, site("dayz", { now: true })))) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 6), "con seis nombres no salen los seis");
    const info = await rowsInfo(page);
    check(inOrder(visibleRows(info), SEIS), "con seis nombres salen otros: " + visibleRows(info).map(rowName).join());
    check(visibleRows(info).length === 6, "con seis nombres se esconde alguno: " + visibleRows(info).length);
    check(!await isShown(page, "#player-names-more"), "con seis nombres justos sale «Ver los … nombres»");
    await p.close();
  });

  await part("U4 · siete nombres", async (check) => {
    const SIETE = ["ANA", "BERTO", "CARLA", "DIEGO", "ELENA", "FABIO", "GEMA"];
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, SIETE.map((name) => named(name, site("dayz", { now: true })))) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length >= 6), "con siete nombres no salen filas");
    let info = await rowsInfo(page);
    check(inOrder(visibleRows(info), SIETE.slice(0, 6)), "a la vista no están los seis primeros: " + visibleRows(info).map(rowName).join());
    const more = page.locator("#player-names-more");
    check(await more.isVisible() && clean(await more.innerText()) === "Ver los 7 nombres", "el botón no dice «Ver los 7 nombres»: «" + clean(await more.innerText()) + "»");
    await more.click();
    info = await rowsInfo(page);
    check(inOrder(visibleRows(info), SIETE), "«Ver los 7 nombres» no enseña los siete en orden: " + visibleRows(info).map(rowName).join());
    check(visibleRows(info).length === 7, "tras abrir no se ven siete: " + visibleRows(info).length);
    check(clean(await more.innerText()) === "Ver menos", "tras abrir el botón no dice «Ver menos»");
    await more.click();
    info = await rowsInfo(page);
    check(inOrder(visibleRows(info), SIETE.slice(0, 6)), "«Ver menos» no vuelve a dejar seis: " + visibleRows(info).map(rowName).join());
    check(clean(await page.locator("#player-names-more").innerText()) === "Ver los 7 nombres", "tras cerrar no vuelve a decir «Ver los 7 nombres»");
    await p.close();
  });

  // ---- U5. Lo que falta ------------------------------------------------------------------------------------
  await part("U5 · un solo nombre", async (check) => {
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, [named("ANA", site("dayz", { now: true }))]) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 1), "con un solo nombre no sale su fila");
    const info = await rowsInfo(page);
    check(info.text.includes("No se le conocen otros nombres."), "con un solo nombre no dice «No se le conocen otros nombres.»");
    check(!info.text.includes("Steam no ha contestado"), "con Steam contestado dice que no ha contestado");
    check(!await isShown(page, "#player-names-more"), "con un solo nombre sale «Ver los … nombres»");
    await p.close();
  });

  await part("U5 · ningún nombre", async (check) => {
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, []) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).text.includes("No se le conocen otros nombres.")), "sin nombres no dice «No se le conocen otros nombres.»");
    check(!(await rowsInfo(page)).rows.length && !await isShown(page, "#player-names-more"), "sin nombres salen filas o «Ver los … nombres»");
    await p.close();
  });

  await part("U5 · steam_read_at a null", async (check) => {
    const tres = [named("ANA", site("dayz", { now: true })), named("VIEJO", site("steam", { last: DIC19 })), named("NUEVO", site("steam"))];
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, tres, null) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 3), "con steam_read_at a null no salen los tres nombres");
    const info = await rowsInfo(page);
    check(info.text.includes("Steam no ha contestado: pueden faltar nombres."), "con steam_read_at a null no dice «Steam no ha contestado: pueden faltar nombres.»");
    check(!info.text.includes("No se le conocen otros nombres."), "con tres nombres dice «No se le conocen otros nombres.»");
    await p.close();
  });

  await part("U5 · ninguno", async (check) => {
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, []) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => {
      const info = await rowsInfo(page);
      return !info.missing && !/Buscando nombres|No se han podido cargar/.test(info.text);
    }), "con la lista vacía se queda cargando o da error: «" + (await rowsInfo(page)).text + "»");
    const info = await rowsInfo(page);
    check(info.rows.length === 0, "con la lista vacía salen filas: " + info.rows.length);
    check(!await isShown(page, "#player-names-more") && !await isShown(page, "#player-names-retry"), "con la lista vacía sale el botón de ver más o el de reintentar");
    check(await p.until(() => p.calls.every((c) => c.done)), "quedan peticiones sin contestar");
    check(await page.locator("#detail-overview").isVisible() && clean(await page.locator("#detail-overview").innerText()).includes("Dev"), "con la lista vacía se pierde la ficha");
    await p.close();
  });

  // ---- U6. El panel local -------------------------------------------------------------------------------------
  await part("U6 · panel local", async (check) => {
    const s = snapshot();
    const card = { ...copy(s.players[0]), actions: [], group: { id: "grp-1", name: "Nexo", role: "leader", tier: 3 },
      stats: { connections_30d: 4, played_seconds_30d: 3600, played_seconds_total: 7200, first_seen: "2026-01-02T08:00:00Z", last_seen: "2026-12-20T23:30:47Z", coverage_since: null, names: ["Ana", "Ana Vieja"] } };
    const p = await panel({ answers: {
      "GET /api/servers": { status: 404, body: {} }, "GET /api/state": s, "GET /api/map": copy(recorded[BASE + "map"].body),
      "GET /api/bans": { ok: false, error: "RCon no disponible" }, "GET /api/server-events": { events: [] },
      ["GET /api/players/" + ANA + "/card"]: card,
    } }), { page } = p;
    await page.locator("#players-body .row-link").first().click();
    await page.waitForSelector("#detail[open]");
    check(await p.until(async () => (await detailText(page)).includes("Nombres registrados")), "la ficha del panel local no sigue con «Nombres registrados»");
    check((await detailText(page)).includes("Ana Vieja"), "la ficha del panel local no enseña los nombres registrados");
    check(!p.calls.some((c) => /\/names$/.test(c.path)), "el panel local pide /names: " + p.calls.filter((c) => /\/names$/.test(c.path)).map((c) => c.path).join(", "));
    check(!await isShown(page, "#player-names"), "en el panel local se ve #player-names");
    await p.close();
  });

  await part("U6 · sin players.view", async (check) => {
    let restricted = false;
    const p = await panel({ answers: {
      "GET /api/me": ({ recorded: me }) => restricted ? { ...me, owner: false, perms: ["incidents.view"] } : me,
      [BASE + "state"]: ({ recorded: body }) => restricted ? { me: {}, health: body.health } : snapshot(),
    } }), { page } = p;
    restricted = true;
    await page.reload();
    await page.waitForSelector("#nav-incidents", { state: "attached" });
    await p.advance(3000);
    check(p.calls.every((c) => !/\/names$/.test(c.path)), "sin players.view se piden nombres");
    check(!await page.locator("#nav-players").count(), "sin players.view aparece el botón de Jugadores");
    await p.close();
  });

  // ---- U7. Nombres ajenos --------------------------------------------------------------------------------------
  await part("U7 · nombre con HTML", async (check) => {
    const payload = [named(XSS, site("dayz", { now: true }), site("steam", { now: true })), named("ANA", site("dayz", { now: true }))];
    const p = await panel({ answers: { [namesRoute()]: namesBody(ANA, payload) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length === 2), "no salen los dos nombres, uno con HTML");
    const info = await rowsInfo(page);
    check(info.rows[0].text.includes(XSS), "el nombre con HTML no sale como texto: «" + info.rows[0].text + "»");
    check(!await page.locator("#player-names img").count(), "el nombre con HTML se ha pintado como etiqueta <img>");
    check(await page.evaluate(() => !("__xss" in window)), "el nombre con HTML se ha ejecutado");
    check((await page.locator("#player-names").innerHTML()).includes("&lt;img"), "el nombre con HTML no está escapado en el HTML");
    await p.close();
  });

  await part("U7 · 360 × 640 táctil con 64 letras", async (check) => {
    const SIETE = ["ANA", "BERTO", "CARLA", "DIEGO", "ELENA", "FABIO"];
    const payload = [named(LARGO, site("dayz", { now: true }), site("steam", { last: DIC19 })), ...SIETE.map((name) => named(name, site("steam", { now: true })))];
    const p = await panel({ width: 360, height: 640, touch: true, answers: { [namesRoute()]: namesBody(ANA, payload) } }), { page } = p;
    await openCard(p, ANA);
    check(await p.until(async () => (await rowsInfo(page)).rows.length >= 6), "a 360 px no salen los nombres");
    const fits = () => page.evaluate(() => {
      const html = document.documentElement, width = html.clientWidth, dialog = document.getElementById("detail"), box = document.getElementById("player-names"), bad = [];
      if (html.scrollWidth > width + 1) bad.push("documento " + html.scrollWidth + " > " + width);
      if (dialog.scrollWidth > dialog.clientWidth + 1) bad.push("ficha " + dialog.scrollWidth + " > " + dialog.clientWidth);
      if (box.scrollWidth > box.clientWidth + 1) bad.push("nombres " + box.scrollWidth + " > " + box.clientWidth);
      for (const row of box.querySelectorAll("[data-used-name]")) { const r = row.getBoundingClientRect(); if (r.width && r.right > width + 1) bad.push("fila hasta " + Math.round(r.right)); }
      return bad;
    });
    let bad = await fits();
    check(!bad.length, "a 360 px con un nombre de 64 letras se sale a lo ancho: " + bad.join(", "));
    let info = await rowsInfo(page);
    check(info.rows[0].text.includes(LARGO), "el nombre de 64 letras no sale entero: «" + info.rows[0].text.slice(0, 100) + "»");
    check(clean(await page.locator("#player-names-more").innerText()) === "Ver los 7 nombres", "a 360 px el botón no dice «Ver los 7 nombres»");
    await page.locator("#player-names-more").tap();
    await p.frame();
    info = await rowsInfo(page);
    check(visibleRows(info).length === 7, "al tocar «Ver los 7 nombres» no se ven los siete: " + visibleRows(info).length);
    bad = await fits();
    check(!bad.length, "a 360 px con los siete nombres se sale a lo ancho: " + bad.join(", "));
    await p.close();
  });
});
