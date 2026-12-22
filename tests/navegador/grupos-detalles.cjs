"use strict";
// Contrato: CONTRATOS.md, parte 10 (G9 a G11). Cada parte va a 1440 px y, con « · 360», en un móvil de 360 px.
const { bench, copy, deferred, ANA, BERTO, CARLA } = require("./banco.cjs");
const example = require("./grupos-ejemplo.json");
const base = "GET /api/servers/nexo-1/", other = "GET /api/servers/nexo-2/", route = base + "group-history";
const TEMP = "#TEMP#0001_1234567_421", GONE = "#TEMP#0002_7654321_137", NAMELESS = "Grupo sin nombre";
const feed = "#groups-history", card = "#group-history", clear = "#groups-clear", query = "#group-query", tier = "#groups-tier", kind = feed + " .group-kind";
const wolves = example.groups[0];
const person = (steam64, name) => ({ steam64, name, online: true, join_uptime_ms: 100000 });
// Un grupo recién creado: lo lleva Ana, con Carla dentro, y todavía no tiene nombre.
const fresh = { ...copy(example.groups[2]), id: "grp_91322_91001_50001_000201", name: TEMP, leader_uid: ANA, leader_name: "Ana", members: [person(ANA, "Ana"), person(CARLA, "Carla")], member_count: 2, members_online: 2, tier: 1 };
const lost = "grp_91322_91001_99999_000999"; // Berto dice estar en él, pero no figura en la lista de grupos.
const groups = [wolves, example.groups[1], fresh];
const SCREENS = [["", { width: 1440, height: 1000 }], [" · 360", { width: 360, height: 780, touch: true }]];
const clean = (text) => String(text ?? "").replace(/[\u00a0\u202f\s]+/g, " ").trim();
const read = async (page, selector) => clean(await page.locator(selector).first().innerText());
const value = (page, selector) => page.locator(selector).evaluate((node) => node.value);
const focused = (page, selector) => page.evaluate((s) => document.activeElement.matches(s), selector);
const start = Date.parse("2026-12-22T09:00:00Z");
const at = (minutes) => new Date(start + minutes * 60000).toISOString().replace(".000Z", "Z");
const row = (id, type, who, data = {}, group = wolves) => ({ id, at: at(id), not_before: null, kind: type, group_id: group.id, group_name: group.name, steam64: who?.steam64 || "", name: who?.name || "", data });
const ana = { steam64: ANA, name: "Ana" }, berto = { steam64: BERTO, name: "Berto" };

function snapshot(s, list = groups) {
  s.groups = copy(list);
  s.counts.groups = list.length;
  s.health.rcon.ok = true;
  Object.assign(s.players[0], { uid: "uid-ana", name: "Ana", dayz_name: "Ana", group_id: fresh.id, group_name: TEMP, role: "leader", online: true });
  Object.assign(s.players[1], { uid: "uid-berto", group_id: lost, group_name: TEMP, role: "member" });
  return s;
}
function world(map) {
  const [flag] = map.flags, [player] = map.players;
  map.flags = [{ ...flag, group_id: fresh.id, name: TEMP, tier: 1, x: 6000, z: 6000 }, { ...flag, group_id: lost, name: TEMP, tier: 2, x: 9000, z: 9000 }, { ...flag, group_id: wolves.id, name: wolves.name, tier: 2, x: 3000, z: 9000 }];
  map.players = [{ ...player, uid: "uid-ana", steam64: ANA, name: "Ana", x: 6500, z: 6500, online: true, group_id: fresh.id }, { ...player, uid: "uid-berto", steam64: BERTO, name: "Berto", x: 9500, z: 9500, online: true, group_id: lost },
    { ...player, uid: "uid-eloy", steam64: "76561190000000005", name: "Eloy", x: 3500, z: 9500, online: true, group_id: wolves.id }];
  return map;
}
// Como el central: lo más nuevo primero, de `size` en `size`.
function pageOf(items, url, size = 50) {
  const id = url.searchParams.get("group_id"), before = url.searchParams.get("before");
  const rows = items.filter((x) => (!id || x.group_id === id) && (!before || x.id < Number(before))).sort((a, b) => b.id - a.id);
  return { server_id: "nexo-1", started_at: at(-9999), items: copy(rows.slice(0, size)), next_before: rows.length > size ? rows[size - 1].id : null };
}
const incident = { ...copy(example.incident), title: "5 conectados (máximo 4)", entity: { kind: "group", id: fresh.id } };
Object.assign(incident.evidence, { group_id: fresh.id, group_name: TEMP });
const orphan = { ...copy(incident), id: 42, entity: { kind: "group", id: lost } };
Object.assign(orphan.evidence, { group_id: lost, group_name: TEMP });
const central = (items = [], overrides = {}) => ({
  [base + "state"]: ({ recorded }) => snapshot(recorded),
  [base + "map"]: ({ recorded }) => world(recorded),
  [base + "incidents"]: ({ recorded }) => ({ ...recorded, incidents: copy([incident, orphan]) }),
  [route]: ({ url }) => pageOf(items, url),
  ...overrides,
});
async function openGroups(open, options) {
  const p = await open(options);
  await p.page.waitForSelector("#players-body tr[data-player]", { state: "attached" });
  await p.tab("groups");
  await p.page.waitForSelector("#groups-body tr[data-group]", { state: "attached" });
  return p;
}
async function escape(p, selector = "#detail") {
  await p.page.locator(selector).waitFor(); // Si no se ha abierto, la prueba se para aquí en vez de dar por bueno el cierre.
  await p.page.keyboard.press("Escape");
  await p.page.locator(selector).waitFor({ state: "hidden" });
  await p.frame();
}
// Dónde se lee, o se oye, el nombre provisional. «Ver datos» enseña la incidencia tal cual.
const leaks = (page) => page.evaluate(() => {
  const found = [], heard = ["aria-label", "aria-description", "aria-valuetext", "aria-placeholder", "title", "placeholder", "alt", "label"];
  if (document.title.includes("#TEMP#")) found.push("el título de la página");
  for (const el of document.querySelectorAll("body *")) {
    if (el.closest("#incident-raw, script, style")) continue;
    const where = el.tagName.toLowerCase() + (el.id ? "#" + el.id : el.className && typeof el.className === "string" ? "." + el.className.split(" ").join(".") : "");
    if ([...el.childNodes].some((n) => n.nodeType === 3 && n.data.includes("#TEMP#"))) found.push("el texto de " + where);
    for (const name of heard) if (el.getAttribute(name)?.includes("#TEMP#")) found.push(name + " de " + where);
    if (el.matches("input, textarea, select") && el.value.includes("#TEMP#")) found.push("lo escrito en " + where);
  }
  return [...new Set(found)];
});
// Una captura con lo que se está probando a la vista.
async function shoot(p, label, selector) {
  if (!process.env.UI_SHOTS) return;
  await p.page.locator(selector).first().evaluate((node) => node.scrollIntoView({ block: "center" }));
  await p.shot(label);
}
async function hidden(page, check, where) {
  const found = await leaks(page);
  check(!found.length, `${where}: se lee el nombre provisional en ${found.slice(0, 4).join(", ")}`);
}

bench("DETALLES", async ({ open, part, recorded }) => {
  const parts = []; // Cada parte abre su navegador: van a la vez.
  const both = (label, run) => { for (const [suffix, screen] of SCREENS) parts.push(part(label + suffix, (check) => run(check, screen, suffix))); };

  // ---- G9: el nombre provisional -----------------------------------------------------------------
  both("G9", async (check, screen, suffix) => {
    const history = [row(1, "created", ana, { tier: 1, leader: ana, members: [ana] }, fresh), row(2, "dissolved", null, { tier: 1, leader: berto, members: [berto] }, { id: "grp_91322_91001_77123_000901", name: GONE })];
    let list = groups;
    const p = await openGroups(open, { ...screen, clock: true, answers: central(history, { [base + "state"]: ({ recorded: s }) => snapshot(s, list) }) }), { page } = p;
    const line = `#groups-body tr[data-group="${fresh.id}"]`, title = "#detail-title";

    // La tabla y su búsqueda.
    check(await read(page, line + " [data-group-card]") === NAMELESS, "la tabla llama al grupo «" + await read(page, line + " [data-group-card]") + "»");
    check(await read(page, `#groups-body tr[data-group="${wolves.id}"] [data-group-card]`) === wolves.name, "la tabla ya no enseña el nombre de un grupo que lo tiene");
    await hidden(page, check, "Grupos");
    await shoot(p, "G9-tabla" + suffix, line);
    const listed = () => page.locator("#groups-body tr[data-group]").evaluateAll((rows) => rows.map((r) => r.dataset.group).join());
    await page.fill(query, "sin nombre");
    check(await listed() === fresh.id, "en Grupos, «sin nombre» encuentra «" + await listed() + "»");
    await page.fill(query, "temp");
    check(await listed() === "", "en Grupos, «temp» encuentra un grupo por un nombre que no se lee: " + await listed());
    await page.fill(query, "50001_000201");
    check(await listed() === fresh.id, "en Grupos ya no se encuentra un grupo por su ID");
    await page.fill(query, "");

    // La ficha, el botón de volver y el grupo que se disuelve con la ficha abierta.
    await page.click(line + " [data-group-card]");
    await page.waitForSelector("#detail[open]");
    check(await read(page, title) === NAMELESS, "la ficha se titula «" + await read(page, title) + "»");
    await hidden(page, check, "ficha del grupo");
    await p.shot("G9-ficha" + suffix);
    await page.click(`#detail-overview .member-list [data-card="${CARLA}"]`);
    await page.waitForSelector("#detail-back:visible");
    check((await read(page, "#detail-back")).includes(NAMELESS), "el botón de volver dice «" + await read(page, "#detail-back") + "»");
    await hidden(page, check, "ficha de un miembro");
    await page.click("#detail-back");
    list = [wolves, example.groups[1]];
    await p.advance(16000);
    await page.locator("#detail-overview").getByText("Grupo disuelto").waitFor();
    check(await read(page, title) === NAMELESS, "al disolverse con la ficha abierta, se titula «" + await read(page, title) + "»");
    await hidden(page, check, "grupo disuelto con la ficha abierta");
    await p.shot("G9-disuelto" + suffix);
    await escape(p);
    await page.click(`${feed} [data-event-id="2"] [data-group-card]`);
    await page.locator("#detail-overview").getByText("Grupo disuelto").waitFor();
    check(await read(page, title) === NAMELESS, "la ficha de un grupo disuelto se titula «" + await read(page, title) + "»");
    await escape(p);
    list = groups;
    await p.advance(16000);
    await page.locator(line).waitFor();

    // Jugadores: con enlace si el grupo está en la lista y como texto si no.
    await p.tab("players");
    const cell = (uid) => read(page, `#players-body tr[data-player="${uid}"] td[data-label="Grupo"]`);
    check((await cell("uid-ana")).startsWith(NAMELESS), "en Jugadores, el grupo de Ana sale como «" + await cell("uid-ana") + "»");
    check((await cell("uid-berto")).startsWith(NAMELESS), "en Jugadores, el grupo de Berto sale como «" + await cell("uid-berto") + "»");
    const people = () => page.locator("#players-body tr[data-player]").evaluateAll((rows) => rows.map((r) => r.dataset.player).sort().join());
    await page.fill("#search", "sin nombre");
    check(await people() === "uid-ana,uid-berto", "en Jugadores, «sin nombre» encuentra «" + await people() + "»");
    await page.fill("#search", "temp");
    check(await people() === "", "en Jugadores, «temp» encuentra a " + await people());
    await page.fill("#search", "");
    for (const steam of [ANA, BERTO]) {
      await page.click(`#players-body [data-card="${steam}"]`);
      await page.waitForSelector("#detail[open]");
      check((await read(page, "#detail-body")).includes("de " + NAMELESS), "la ficha de un jugador no dice «… de " + NAMELESS + "»");
      await hidden(page, check, "ficha de un jugador");
      if (steam === ANA) await p.shot("G9-jugador" + suffix);
      await escape(p);
    }
    await hidden(page, check, "Jugadores");

    // El buscador general.
    const find = async (text) => {
      if (await page.locator("#search-toggle").isVisible() && !await page.locator("#search-dialog").evaluate((d) => d.open)) await page.click("#search-toggle");
      await page.fill("#global-search", text);
      await p.advance(1000, 250);
      return page.locator('#search-results [role="option"]').evaluateAll((all) => all.map((x) => x.textContent.replace(/\s+/g, " ").trim()));
    };
    let results = await find("sin nombre");
    check(results.some((x) => x.includes(NAMELESS) && x.includes(fresh.id)), "el buscador general no encuentra el grupo por «sin nombre»: " + results.join(" | "));
    check(results.some((x) => x.startsWith("Ana")), "el buscador general no encuentra a su gente por «sin nombre»: " + results.join(" | "));
    await hidden(page, check, "buscador general");
    await p.shot("G9-buscador" + suffix);
    results = await find("temp");
    check(!results.some((x) => x.includes(fresh.id) || x.startsWith("Ana") || x.startsWith("Berto")), "el buscador general encuentra por «temp»: " + results.join(" | "));
    results = await find("50001_000201");
    check(results.length === 1 && results[0].includes(NAMELESS), "por el ID, el buscador general enseña «" + results.join(" | ") + "»");
    await page.locator('#search-results [role="option"]').first().click();
    await page.waitForSelector("#detail[open]");
    check(await read(page, title) === NAMELESS, "desde el buscador general, la ficha se titula «" + await read(page, title) + "»");
    await escape(p);
    await p.close();
  });

  both("G9 · mapa", async (check, screen, suffix) => {
    const steps = { server_id: "nexo-1", steam64: ANA, name: "Ana", retention_days: 30, since: start / 1000 - 7200, until: start / 1000, track_since: start / 1000 - 7200, truncated: false,
      sessions: [{ start: start / 1000 - 7200, end: start / 1000, start_known: true, end_known: true, kills: 0, deaths: 0 }], track: [[start / 1000 - 7200, 6000, 6000], [start / 1000 - 7170, 6050, 6000]],
      events: [{ t: start / 1000 - 7100, kind: "leader", category: "group", role: "self", important: true, text: "es ahora el líder del grupo", pos: [6000, 6000], group: { id: fresh.id, name: TEMP } }] };
    const p = await openGroups(open, { ...screen, answers: central([], { [base + "players/" + ANA + "/history"]: steps }) }), { page } = p;
    const title = "#detail-title", mark = (id) => `#markers [data-marker="flag:${id}"]`;
    await p.tab("map");
    await page.waitForSelector(mark(fresh.id));
    await p.frame();
    for (const id of [fresh.id, lost]) {
      const label = clean(await page.locator(mark(id)).getAttribute("aria-label"));
      check(label.startsWith(NAMELESS + " · Nivel"), "la bandera se anuncia como «" + label + "»");
    }
    check(clean(await page.locator(mark(wolves.id)).getAttribute("aria-label")).startsWith(wolves.name), "la bandera de un grupo con nombre ya no lo dice");
    if (!screen.touch) {
      await page.locator(mark(fresh.id)).hover();
      await page.waitForSelector("#map-tip:visible");
      check((await read(page, "#map-tip")).startsWith(NAMELESS), "al pasar por la bandera se lee «" + await read(page, "#map-tip") + "»");
    }
    await hidden(page, check, "mapa");
    await p.shot("G9-mapa" + suffix);
    // La bandera de un grupo que ya no está en la lista.
    await page.locator(mark(lost)).focus();
    await page.keyboard.press("Enter");
    await page.waitForSelector("#detail[open]");
    check(await read(page, title) === NAMELESS, "la ficha que abre una bandera sin grupo se titula «" + await read(page, title) + "»");
    await hidden(page, check, "ficha desde una bandera");
    await escape(p);
    // La lista de jugadores del mapa.
    await page.click("#map-side-tab-players");
    const shown = () => page.locator("#map-player-list .map-player-name").allInnerTexts().then((all) => all.map(clean).sort().join());
    await page.fill("#map-player-query", "sin nombre");
    check(await shown() === "Ana,Berto", "en el mapa, «sin nombre» encuentra a «" + await shown() + "»");
    await page.fill("#map-player-query", "temp");
    check(await shown() === "", "en el mapa, «temp» encuentra a " + await shown());
    // «Ver en el mapa», desde la ficha.
    await p.tab("groups");
    await page.click(`#groups-body tr[data-group="${fresh.id}"] [data-group-card]`);
    await page.click("#detail [data-map-group]");
    await page.locator("#detail").waitFor({ state: "hidden" });
    check(await value(page, "#map-player-query") === NAMELESS, "«Ver en el mapa» escribe «" + await value(page, "#map-player-query") + "» en el buscador");
    check(await p.until(async () => await shown() === "Ana"), "«Ver en el mapa» deja en la lista a «" + await shown() + "»");
    await hidden(page, check, "Ver en el mapa");
    await p.shot("G9-ver-en-el-mapa" + suffix);
    // La historia de un jugador.
    await p.tab("players");
    await page.click(`#players-body [data-card="${ANA}"]`);
    await page.locator('#detail [data-player-action="history"]').first().click();
    await page.locator("#history-events .history-links [data-group-card]").first().waitFor({ state: "attached" });
    check(clean(await page.locator("#history-events .history-links [data-group-card]").first().textContent()) === NAMELESS, "la historia de un jugador enlaza al grupo como «" + clean(await page.locator("#history-events .history-links [data-group-card]").first().textContent()) + "»");
    await hidden(page, check, "historia de un jugador");
    await p.close();
  });

  both("G9 · incidencias", async (check, screen, suffix) => {
    const p = await openGroups(open, { ...screen, answers: central() }), { page } = p;
    await p.tab("incidents");
    await page.waitForSelector("#incidents-body [data-focus^='incident:']");
    check((await read(page, "#incidents-body")).includes(NAMELESS), "la bandeja no dice «" + NAMELESS + "»");
    await hidden(page, check, "bandeja de incidencias");
    const open1 = (item) => page.click(`#incidents-body [data-focus="incident:central:${item.id}"]`);
    for (const [index, item] of [incident, orphan].entries()) {
      await open1(item);
      await page.waitForSelector("#incident-detail[open]");
      check((await read(page, "#incident-facts")).includes(NAMELESS), `la incidencia ${item.id} dice «${await read(page, "#incident-facts")}»`);
      await hidden(page, check, "incidencia " + item.id);
      if (!index) await p.shot("G9-incidencia" + suffix);
      await page.click("#incident-profile");
      await page.waitForSelector("#detail[open]");
      check(await read(page, "#detail-title") === NAMELESS, `la ficha que abre la incidencia ${item.id} se titula «${await read(page, "#detail-title")}»`);
      await escape(p); // Debajo sigue la incidencia.
      await escape(p, "#incident-detail");
    }
    await open1(orphan);
    await page.click("#incident-detail [data-map-group]");
    await page.locator("#incident-detail").waitFor({ state: "hidden" });
    check(await value(page, "#map-player-query") === NAMELESS, "«Ver en el mapa» de una incidencia escribe «" + await value(page, "#map-player-query") + "»");
    await p.close();
  });

  // El panel local: la ficha de un personaje, disolver y sacar a un miembro.
  both("G9 · panel local", async (check, screen, suffix) => {
    const state = snapshot(copy(recorded[base + "state"].body));
    state.admin_channel = { ...state.admin_channel, enabled: true, alive: true };
    const own = { ...state.players[0], self: true, actions: [], group: { id: fresh.id, name: TEMP, role: "leader", tier: 1 } };
    const order = { order_id: "orden-1" }, sent = (p, path) => p.calls.filter((c) => c.method === "POST" && c.path === path);
    const p = await openGroups(open, { ...screen, answers: { "GET /api/servers": { status: 404, body: {} }, "GET /api/state": state, "GET /api/map": world(copy(recorded[base + "map"].body)), "GET /api/server-events": { events: [] },
      "GET /api/me": ({ recorded: me }) => ({ ...me, steam64: ANA }), "GET /api/me/card": own, ["GET /api/players/" + ANA + "/card"]: { ...own, self: false }, ["POST /api/groups/" + fresh.id + "/dissolve"]: order, ["POST /api/groups/" + wolves.id + "/dissolve"]: order,
      ["POST /api/groups/" + fresh.id + "/members/" + CARLA + "/remove"]: order, "GET /api/orders/orden-1": { status: "ok", detail: "", actor: "" } } }), { page } = p;
    const dissolve = async (id) => {
      await page.click(`#groups-body tr[data-group="${id}"] [data-group-card]`);
      await page.click('#detail [data-action="dissolve"]');
      await page.waitForSelector("#action-dialog[open]");
    };
    const field = '#action-form [name="groupName"]', send = "#action-submit";
    // Cierra lo que esté abierto. Con una orden en marcha el panel no abre otro diálogo, así que antes espera a que diga cómo ha ido.
    const leave = async () => {
      await p.until(() => page.locator(send).evaluate((button) => button.hidden || !button.disabled));
      for (const dialog of ["#action-dialog", "#detail"]) if (await page.locator(dialog).evaluate((d) => d.open)) await escape(p, dialog);
    };
    await dissolve(fresh.id);
    const asked = await read(page, "#action-dialog");
    check(asked.includes("Se disolverá «" + NAMELESS + "», de Ana (2 miembros)."), "el diálogo de disolver dice «" + asked + "», y no se sabe cuál de los grupos sin nombre es");
    check(await read(page, "#action-form small") === NAMELESS, "pide escribir «" + await read(page, "#action-form small") + "»");
    await hidden(page, check, "diálogo de disolver");
    await p.shot("G9-disolver" + suffix);
    const orders = () => sent(p, "/api/groups/" + fresh.id + "/dissolve");
    for (const wrong of ["grupo sin nombre", "Grupo sin nombre.", TEMP]) {
      await page.fill(field, wrong);
      await page.click(send);
      await p.frame();
      if (!check(!orders().length && await page.locator(field).evaluate((el) => !el.validity.valid && el.validationMessage), "disolver acepta «" + wrong + "»")) break;
    }
    if (!orders().length) {
      await page.fill(field, NAMELESS);
      await page.click(send);
      await p.until(() => orders().length);
      check(orders()[0]?.body?.confirm_name === TEMP, "al escribir lo que se enseña, se manda " + JSON.stringify(orders()[0]?.body ?? null));
    }
    await hidden(page, check, "orden de disolver enviada");
    await leave();
    // Un grupo con nombre, como siempre.
    await dissolve(wolves.id);
    check(await read(page, "#action-form small") === wolves.name, "un grupo con nombre pide escribir «" + await read(page, "#action-form small") + "»");
    check((await read(page, "#action-dialog")).includes("Se disolverá «" + wolves.name + "» (5 miembros)."), "el diálogo de un grupo con nombre dice «" + await read(page, "#action-dialog") + "»");
    await page.fill(field, NAMELESS);
    await page.click(send);
    check(!sent(p, "/api/groups/" + wolves.id + "/dissolve").length, "«Grupo sin nombre» disuelve un grupo que tiene nombre");
    await page.fill(field, wolves.name);
    await page.click(send);
    await p.until(() => sent(p, "/api/groups/" + wolves.id + "/dissolve").length);
    check(sent(p, "/api/groups/" + wolves.id + "/dissolve")[0]?.body?.confirm_name === wolves.name, "un grupo con nombre ya no manda el suyo");
    await leave();
    // Una bandera cuyo grupo no está en la lista: la ficha sale de lo que trae el mapa.
    await p.tab("map");
    await page.waitForSelector(`#markers [data-marker="flag:${lost}"]`);
    await p.frame();
    await page.locator(`#markers [data-marker="flag:${lost}"]`).focus();
    await page.keyboard.press("Enter");
    await page.waitForSelector("#detail[open]");
    check(await read(page, "#detail-title") === NAMELESS, "la ficha de una bandera sin grupo se titula «" + await read(page, "#detail-title") + "»");
    await hidden(page, check, "ficha de una bandera, en el panel local");
    await page.click("#detail [data-map-group]");
    await page.locator("#detail").waitFor({ state: "hidden" });
    check(await value(page, "#map-player-query") === NAMELESS, "en el panel local, «Ver en el mapa» escribe «" + await value(page, "#map-player-query") + "»");
    await p.tab("groups");
    // Sacar a un miembro.
    await page.click(`#groups-body tr[data-group="${fresh.id}"] [data-group-card]`);
    await page.click(`#detail [data-action="remove"][data-id="${CARLA}"]`);
    await page.waitForSelector("#action-dialog[open]");
    check((await read(page, "#action-dialog")).includes("de «" + NAMELESS + "»"), "el diálogo de sacar a un miembro dice «" + await read(page, "#action-dialog") + "»");
    await hidden(page, check, "diálogo de sacar a un miembro");
    await leave();
    // La ficha local de un personaje y la propia.
    await p.tab("players");
    await page.click(`#players-body [data-card="${ANA}"]`);
    await page.locator("#player-summary").getByText("Nivel").first().waitFor();
    check((await read(page, "#player-summary")).includes("Nombre " + NAMELESS), "la ficha local no llama al grupo «" + NAMELESS + "»");
    await hidden(page, check, "ficha local de un personaje");
    await escape(p);
    await p.tab("self");
    await page.locator("#player-summary").getByText("Nivel").first().waitFor();
    check((await read(page, "#player-summary")).includes("Nombre " + NAMELESS), "«Mi personaje» no llama al grupo «" + NAMELESS + "»");
    await hidden(page, check, "Mi personaje");
    await p.close();
  });

  // ---- G10: limpiar filtros ------------------------------------------------------------------------
  const mixed = [row(1, "joined", berto), row(2, "tier", null, { from: 1, to: 2 }), row(3, "left", berto), row(4, "renamed", null, { from: "Lobos", to: "Los Lobos" }), row(5, "leader", ana, { from: berto })];
  const shown = (page, root = feed) => page.locator(root + " [data-event-id]").evaluateAll((all) => all.map((x) => x.dataset.eventId).join());
  const off = (page) => page.locator(clear).isDisabled();
  const none = async (page) => await value(page, query) === "" && await value(page, tier) === "" && await value(page, kind) === "";
  const press = (page, touch, selector) => touch ? page.tap(selector) : page.click(selector);

  both("G10", async (check, screen, suffix) => {
    const servers = copy(recorded["GET /api/servers"].body);
    for (const s of servers.servers) s.status = "online";
    let events = mixed;
    const p = await openGroups(open, { ...screen, clock: true, answers: central([], { "GET /api/servers": servers, [base + "state"]: ({ recorded: s }) => ({ ...snapshot(s), group_history_rev: events.length }), [route]: ({ url }) => pageOf(events, url), [other + "state"]: ({ recorded: s }) => snapshot(s ?? copy(recorded[base + "state"].body)),
      [other + "group-history"]: ({ url }) => ({ ...pageOf(events, url), server_id: "nexo-2" }), [other + "map"]: world(copy(recorded[base + "map"].body)), [other + "incidents"]: { incidents: [] } }) }), { page } = p;
    await page.locator(feed + " [data-event-id]").first().waitFor();
    const everything = "6,5,4,3,2,1", rows = () => page.locator("#groups-body tr[data-group]").count();
    check(await off(page), "sin ningún filtro, «Limpiar filtros» está encendido");
    await page.selectOption(kind, "members");
    check(await shown(page) === "5,3,1", "el tipo «Miembros» deja " + await shown(page));
    check(!await off(page), "con solo el tipo puesto, «Limpiar filtros» sigue apagado");
    await shoot(p, "G10-solo-el-tipo" + suffix, screen.touch ? clear : feed);
    // Llega un cambio más: con los mismos datos el panel no repinta nada, y no se probaría que el filtro aguanta.
    events = [...mixed, row(6, "joined", ana)];
    await p.advance(31000);
    await page.locator(feed + ' [data-event-id="6"]').waitFor();
    check(await value(page, kind) === "members" && await shown(page) === "6,5,3,1" && !await off(page), `al llegar un cambio nuevo, «Limpiar filtros» se apaga o el tipo se pierde: «${await value(page, kind)}» con ${await shown(page)}`);
    if (!await off(page)) {
      await press(page, screen.touch, clear);
      check(await value(page, kind) === "" && await shown(page) === everything, `«Limpiar filtros» no quita el tipo: sigue en «${await value(page, kind)}» con ${await shown(page)}`);
      check(await off(page), "«Limpiar filtros» sigue encendido después de limpiar");
      check(await focused(page, query), "al limpiar, el foco no va al buscador");
    }
    await page.selectOption(kind, "flag");
    await page.selectOption(kind, "");
    check(await off(page) && await shown(page) === everything, "al volver a «Todos» a mano, «Limpiar filtros» no se apaga");
    // Los tres a la vez.
    await page.fill(query, "lobos");
    await page.selectOption(tier, "2");
    await page.selectOption(kind, "flag");
    check(await rows() === 1 && await shown(page) === "2", `con los tres filtros quedan ${await rows()} grupos y ${await shown(page)}`);
    await press(page, screen.touch, clear);
    check(await none(page) && await off(page) && await rows() === groups.length && await shown(page) === everything, "«Limpiar filtros» no quita los tres");
    // Quitar uno a mano no lo apaga si queda otro.
    await page.fill(query, "lobos");
    await page.selectOption(kind, "flag");
    await page.fill(query, "");
    check(!await off(page), "al borrar la búsqueda con el tipo puesto, «Limpiar filtros» se apaga");
    await page.fill(query, "lobos");
    await page.locator(query).press("Escape");
    check(await value(page, query) === "" && !await off(page), "al borrar la búsqueda con Escape y el tipo puesto, «Limpiar filtros» se apaga");
    await page.selectOption(tier, "2");
    await page.selectOption(tier, "");
    check(!await off(page), "al quitar el nivel con el tipo puesto, «Limpiar filtros» se apaga");
    if (!screen.touch && !await off(page)) {
      await page.focus(clear);
      await page.keyboard.press("Enter");
      check(await none(page) && await off(page) && await focused(page, query), "con el teclado, «Limpiar filtros» no quita el tipo o no lleva el foco al buscador");
    }
    // El filtro de la ficha va por su cuenta.
    if (!await none(page)) await page.selectOption(kind, "");
    await page.click(`#groups-body tr[data-group="${wolves.id}"] [data-group-card]`);
    await page.locator(card + " [data-event-id]").first().waitFor({ state: "attached" });
    await page.selectOption(card + " .group-kind", "flag");
    check(await shown(page, card) === "2" && await shown(page) === everything, "el filtro de la ficha cambia el historial general");
    check(await off(page), "el filtro de la ficha enciende «Limpiar filtros»");
    await escape(p);
    check(await off(page) && await value(page, kind) === "", "tras cerrar la ficha, «Limpiar filtros» no está apagado");
    // Otro servidor empieza sin filtros.
    await page.selectOption(kind, "flag");
    await page.locator("#server-select").evaluate((n) => { n.value = "nexo-2"; n.dispatchEvent(new Event("change", { bubbles: true })); });
    await p.advance(2000);
    await page.locator(feed + " [data-event-id]").first().waitFor({ state: "attached" });
    check(await none(page) && await off(page) && await shown(page) === everything, `al cambiar de servidor queda el tipo «${await value(page, kind)}», «Limpiar filtros» ${await off(page) ? "apagado" : "encendido"} y ${await shown(page)}`);
    await p.close();
  });

  both("G10 · avisos", async (check, screen, suffix) => {
    const members = [row(1, "joined", berto), row(2, "left", berto), row(3, "joined", ana)];
    const p = await openGroups(open, { ...screen, answers: central(members, { [route]: ({ url }) => pageOf(members, url, 2) }) }), { page } = p;
    await page.locator(feed + " [data-event-id]").first().waitFor();
    const note = (root) => page.locator(root + " .group-events").innerText().then(clean);
    const says = async (root, what, where) => {
      const text = await note(root);
      check(text.startsWith("Ningún cambio coincide con " + what + "."), `${where}: dice «${text}», y tenía que ser «… con ${what}.»`);
      check(/cargado/.test(text) && /Ver más cambios/.test(text), where + ": no avisa de que solo ha buscado en lo cargado");
    };
    await page.selectOption(kind, "flag");
    await says(feed, "los filtros", "con solo el tipo");
    await shoot(p, "G10-sin-coincidencias" + suffix, feed);
    await page.fill(query, "zzz");
    await says(feed, "los filtros", "con el tipo y una búsqueda");
    await page.selectOption(kind, "");
    await says(feed, "la búsqueda", "con solo una búsqueda");
    await page.fill(query, "");
    await page.click(`#groups-body tr[data-group="${wolves.id}"] [data-group-card]`);
    await page.locator(card + " [data-event-id]").first().waitFor({ state: "attached" });
    await page.selectOption(card + " .group-kind", "flag");
    await says(card, "los filtros", "en la ficha");
    await p.close();
  });

  both("G10 · panel local", async (check, screen) => {
    const state = snapshot(copy(recorded[base + "state"].body));
    const p = await openGroups(open, { ...screen, answers: { "GET /api/servers": { status: 404, body: {} }, "GET /api/state": state, "GET /api/map": world(copy(recorded[base + "map"].body)), "GET /api/server-events": { events: [] } } }), { page } = p;
    check(!await page.locator(feed).isVisible() && await off(page), "en el panel local, «Limpiar filtros» no empieza apagado");
    await page.fill(query, "lobos");
    await page.selectOption(tier, "2");
    check(!await off(page) && await page.locator("#groups-body tr[data-group]").count() === 1, "en el panel local, la búsqueda y el nivel no filtran o no encienden «Limpiar filtros»");
    await press(page, screen.touch, clear);
    check(await none(page) && await off(page) && await page.locator("#groups-body tr[data-group]").count() === groups.length, "en el panel local, «Limpiar filtros» no limpia");
    await p.close();
  });

  // ---- G11: los avisos, en la zona viva; los botones, fuera ----------------------------------------
  const LIVE = '[role="status"], [role="alert"], [role="log"], [aria-live="polite"], [aria-live="assertive"], output';
  // Apunta lo que oiría un lector de pantalla: el texto de cada zona viva de los dos historiales, cada vez que cambia.
  const listen = (page) => page.evaluate((live) => {
    window.__heard = {};
    window.__zones = {};
    for (const id of ["groups-history", "group-history"]) {
      const zones = [...document.getElementById(id).querySelectorAll(live)], heard = window.__heard[id] = [];
      window.__zones[id] = zones;
      for (const zone of zones) new MutationObserver(() => {
        const text = zone.textContent.replace(/\s+/g, " ").trim();
        if (text && heard.at(-1) !== text) heard.push(text);
      }).observe(zone, { childList: true, subtree: true, characterData: true });
    }
  }, LIVE);
  const zone = (page, root) => page.evaluate(([id, live]) => {
    const node = document.getElementById(id), zones = [...node.querySelectorAll(live)];
    return {
      // Vacía, tiene que seguir ahí: con display: none, un lector de pantalla no oye lo siguiente que se escriba.
      count: zones.length, there: zones.every((z) => z.checkVisibility({ checkVisibilityCSS: true }) && !z.closest("[aria-hidden=true]")), same: zones.length > 0 && zones.every((z, i) => z === window.__zones[id][i]),
      text: zones.map((z) => z.textContent).join(" ").replace(/\s+/g, " ").trim(), heard: window.__heard[id],
      inside: zones.flatMap((z) => [...z.querySelectorAll("a, button, input, select, textarea, summary, [role=button], [tabindex]")].map((x) => x.textContent.trim())),
      buttons: [...node.querySelectorAll("button")].filter((b) => /-(more|retry)$/.test(b.id)).map((b) => b.id),
    };
  }, [root.slice(1), LIVE]);
  const BUTTONS = /Ver más cambios|Reintentar/;
  async function audit(page, check, root, where, text, button) {
    const z = await zone(page, root);
    check(z.count === 1 && z.same, `${where}: hay ${z.count} zonas vivas, o no es la que estaba al abrir la página`);
    check(z.there, `${where}: la zona viva está oculta, y lo siguiente que se escriba en ella no se oirá`);
    check(!z.inside.length, `${where}: dentro de la zona viva hay ${z.inside.map((x) => "«" + x + "»").join(", ")}`);
    check(text instanceof RegExp ? text.test(z.text) : z.text === text, `${where}: la zona viva dice «${z.text}», y tenía que ser «${text}»`);
    check(String(z.buttons) === String(button ? [root.slice(1) + "-" + button] : []), `${where}: los botones son ${z.buttons.join(", ") || "ninguno"}`);
    check(!z.heard.some((x) => BUTTONS.test(x)), `${where}: un lector de pantalla oye «${z.heard.find((x) => BUTTONS.test(x))}»`);
  }
  // El alto que ocupa lo que va debajo de los cambios.
  const below = (page, root) => page.locator(root).evaluate((node) => {
    const list = node.querySelector(".group-events").getBoundingClientRect(), box = node.getBoundingClientRect(), style = getComputedStyle(node);
    return box.bottom - parseFloat(style.borderBottomWidth) - parseFloat(style.paddingBottom) - list.bottom;
  });
  // Cuánto se aparta del centro «Ver más cambios», que está solo.
  const askew = (page, root) => page.locator(root + "-more").evaluate((button, id) => {
    const a = button.getBoundingClientRect(), b = document.getElementById(id).getBoundingClientRect();
    return Math.abs((a.left + a.right) / 2 - (b.left + b.right) / 2);
  }, root.slice(1));
  // El aviso y su botón, en la misma línea si caben.
  const inLine = (page, root, words) => page.locator(root).evaluate((node, text) => {
    const button = [...node.querySelectorAll("button")].find((b) => /-(more|retry)$/.test(b.id)), walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    let said;
    while (walk.nextNode()) if (walk.currentNode.data.includes(text)) said = walk.currentNode;
    if (!button || !said) return null;
    const range = document.createRange();
    range.selectNodeContents(said);
    const a = range.getBoundingClientRect(), b = button.getBoundingClientRect();
    // Lo que ya ocupaba: los márgenes de los lados y los del botón.
    return { fits: a.width + b.width + 64 < node.clientWidth, words: a.width, button: b.width, room: node.clientWidth, apart: Math.abs((a.top + a.bottom) / 2 - (b.top + b.bottom) / 2), height: b.height, right: b.right, width: document.documentElement.clientWidth };
  }, words);
  const FAILED = "No se pudo cargar el historial.", LOADING = "Cargando historial…", MISSING = "Este servidor no ofrece historial de grupos.", NONE = /^No hay cambios registrados desde .+\.$/;

  both("G11", async (check, screen, suffix) => {
    const many = Array.from({ length: 5 }, (_, i) => row(i + 1, i % 2 ? "left" : "joined", berto));
    let late = deferred(), answer = () => late.promise;
    const p = await open({ ...screen, clock: true, answers: central(many, { [route]: (r) => answer(r) }) }), { page } = p;
    await listen(page); // Antes de que haya nada que contar.
    await p.tab("groups");
    await page.waitForSelector("#groups-body tr[data-group]", { state: "attached" });
    await p.until(async () => (await read(page, feed)).includes(LOADING));
    await audit(page, check, feed, "mientras carga", LOADING);
    await shoot(p, "G11-cargando" + suffix, feed);
    late.resolve({ status: 500, body: { error: "fallo de prueba" } });
    await page.locator(feed + "-retry").waitFor();
    await audit(page, check, feed, "si falla", FAILED, "retry");
    let place = await inLine(page, feed, FAILED);
    check(place && (!place.fits || place.apart <= 3), "si falla: el aviso y «Reintentar» no están en la misma línea: " + JSON.stringify(place));
    check(place && place.right <= place.width && place.height >= (screen.touch ? 40 : 28), "si falla: «Reintentar» se sale de la pantalla o es pequeño: " + JSON.stringify(place));
    await shoot(p, "G11-fallo" + suffix, feed);
    // Reintentar con el teclado, primero en vano y luego bien.
    const idle = (root) => page.waitForFunction((id) => !document.querySelector(id).hasAttribute("aria-busy"), root);
    const heard = async (root, text) => (await zone(page, root)).heard.filter((x) => x === text).length;
    late = deferred();
    await page.focus(feed + "-retry");
    await page.keyboard.press("Enter");
    await p.until(() => p.count(route) === 2);
    check(p.count(route) === 2, "«Reintentar» no vuelve a pedir el historial");
    await p.frame();
    await audit(page, check, feed, "mientras reintenta", LOADING, "retry");
    check(await focused(page, feed + "-retry"), "mientras reintenta, el foco se va de «Reintentar»");
    await shoot(p, "G11-reintentando" + suffix, feed);
    late.resolve({ status: 500, body: { error: "fallo de prueba" } });
    await idle(feed);
    await audit(page, check, feed, "si vuelve a fallar", FAILED, "retry");
    check(await heard(feed, FAILED) === 2, "si vuelve a fallar, un lector de pantalla no lo oye: ha oído " + JSON.stringify((await zone(page, feed)).heard));
    check(await focused(page, feed + "-retry"), "si vuelve a fallar, el foco no se queda en «Reintentar»");
    answer = ({ url }) => pageOf(many, url, 2);
    await page.keyboard.press("Enter");
    await page.locator(feed + "-more").waitFor();
    await audit(page, check, feed, "con más páginas", "", "more");
    check(await askew(page, feed) <= 1, "«Ver más cambios» ya no está en el centro: se aparta " + await askew(page, feed) + " px");
    await shoot(p, "G11-mas" + suffix, feed + "-more");
    await press(page, screen.touch, feed + "-more");
    await p.until(async () => (await shown(page)).length === 7);
    check(await shown(page) === "5,4,3,2", "«Ver más cambios» deja " + await shown(page));
    // «Ver más cambios» falla, y se reintenta con los cambios de antes a la vista.
    answer = () => ({ status: 500, body: { error: "fallo de prueba" } });
    await page.focus(feed + "-more");
    await page.keyboard.press("Enter");
    await page.locator(feed + "-retry").waitFor();
    await audit(page, check, feed, "si falla «Ver más cambios»", FAILED, "retry");
    late = deferred();
    answer = () => late.promise;
    const asked = p.count(route);
    await page.keyboard.press("Enter");
    await p.until(() => p.count(route) === asked + 1);
    await p.frame();
    await audit(page, check, feed, "mientras reintenta «Ver más cambios»", LOADING, "retry");
    check(await shown(page) === "5,4,3,2" && await focused(page, feed + "-retry"), "mientras reintenta «Ver más cambios», quedan " + await shown(page) + " o el foco se va del botón");
    late.resolve({ ...pageOf(many, new URL("http://x/?before=2"), 2) });
    await p.until(async () => await shown(page) === "5,4,3,2,1");
    check(await focused(page, feed + ' [data-event-id="1"]'), "al llegar más cambios, el foco no va al primero de los nuevos");
    await audit(page, check, feed, "con todo cargado", "");
    check(Math.abs(await below(page, feed)) <= 1, "sin avisos ni botones queda un hueco de " + await below(page, feed) + " px debajo de los cambios");

    // La ficha del grupo.
    late = deferred();
    answer = () => late.promise;
    await page.click(`#groups-body tr[data-group="${wolves.id}"] [data-group-card]`);
    await p.until(async () => (await read(page, card)).includes(LOADING));
    await audit(page, check, card, "ficha, mientras carga", LOADING);
    late.resolve({ status: 500, body: { error: "fallo de prueba" } });
    await page.locator(card + "-retry").waitFor();
    await audit(page, check, card, "ficha, si falla", FAILED, "retry");
    place = await inLine(page, card, FAILED);
    check(place && (!place.fits || place.apart <= 3), "ficha, si falla: el aviso y «Reintentar» no están en la misma línea: " + JSON.stringify(place));
    await shoot(p, "G11-ficha-fallo" + suffix, card + "-retry");
    answer = ({ url }) => pageOf(many, url, 3);
    await press(page, screen.touch, card + "-retry");
    await page.locator(card + "-more").waitFor();
    await audit(page, check, card, "ficha, con más páginas", "", "more");
    check(await askew(page, card) <= 1, "en la ficha, «Ver más cambios» ya no está en el centro: se aparta " + await askew(page, card) + " px");
    await press(page, screen.touch, card + "-more");
    await p.until(async () => await shown(page, card) === "5,4,3,2,1");
    await audit(page, check, card, "ficha, con todo cargado", "");
    check(Math.abs(await below(page, card)) <= 1, "en la ficha queda un hueco de " + await below(page, card) + " px debajo de los cambios");
    await escape(p);
    // Un grupo sin cambios.
    await page.click(`#groups-body tr[data-group="${fresh.id}"] [data-group-card]`);
    await p.until(async () => /No hay cambios/.test(await read(page, card)));
    await audit(page, check, card, "ficha de un grupo sin cambios", NONE);
    await escape(p);
    // Un central anterior.
    answer = () => ({ status: 404, body: {} });
    await page.click(`#groups-body tr[data-group="${example.groups[1].id}"] [data-group-card]`);
    await p.until(async () => (await read(page, card)).includes(MISSING));
    await audit(page, check, card, "ficha, sin historial en el servidor", MISSING);
    await shoot(p, "G11-ficha-sin-historial" + suffix, card);
    await escape(p);
    await p.close();
  });

  await Promise.all(parts);
});
