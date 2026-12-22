// Prueba de navegador de la parte 2 del contrato (Grupos): quién hizo cada cambio, A1 a A7.
"use strict";
const { bench, copy, ANA, BERTO, CARLA } = require("./banco.cjs");
const example = require("./grupos-ejemplo.json");
const base = "GET /api/servers/nexo-1/", route = base + "group-history";
const group = example.groups[0], feed = "#groups-history", card = "#group-history";
const ana = { steam64: ANA, name: "Ana" }, berto = { steam64: BERTO, name: "Berto" }, carla = { steam64: CARLA, name: "Carla" };
const nameless = { steam64: "76561190000000099", name: "" }, none = { steam64: "", name: "" };
const when = "2027-01-05T09:00:00Z", start = Date.parse("2026-12-22T09:00:00Z");
const at = (minutes) => new Date(start + minutes * 60000).toISOString().replace(".000Z", "Z");
const clean = (text) => text.replace(/[\u00a0\u202f\s]+/g, " ").trim();
const row = (id, kind, who, data, minutes = id, extra = {}) =>
  ({ id, at: at(minutes), not_before: null, kind, group_id: group.id, group_name: group.name, ...(who || none), data, ...extra });

// Como el central: por fecha, a igual hora por id, y `before` es una marca opaca con el sitio donde acabó la página.
const newer = (a, b) => Date.parse(b.at) - Date.parse(a.at) || b.id - a.id;
function pageOf(items, url, size = 50) {
  const id = url.searchParams.get("group_id"), mark = url.searchParams.get("before");
  let rows = items.filter((x) => !id || x.group_id === id).sort(newer);
  if (mark) {
    const [at, last] = mark.split("+");
    rows = rows.filter((x) => newer({ at, id: Number(last) }, x) < 0);
  }
  const end = rows[size - 1];
  return { server_id: "nexo-1", started_at: at(-9999), items: copy(rows.slice(0, size)), next_before: rows.length > size ? end.at + "+" + end.id : null };
}
function snapshot(s, rev) {
  s.groups = copy(example.groups);
  s.counts.groups = s.groups.length;
  if (rev !== undefined) s.group_history_rev = rev;
  return s;
}
const server = (world) => ({
  [base + "state"]: ({ recorded }) => snapshot(recorded, world.rev),
  [route]: async ({ url }) => {
    if (world.hold && !url.searchParams.get("before")) await world.hold;
    return pageOf(world.items, url, world.size);
  },
  [base + "incidents"]: ({ recorded }) => ({ ...recorded, incidents: [] }),
});
async function openFeed(open, world, options = {}) {
  const p = await open({ answers: server(world), ...options });
  await p.page.waitForSelector("#players-body tr[data-player]", { state: "attached" });
  await p.tab("groups");
  await p.page.locator(feed + " [data-event-id]").first().waitFor({ state: "attached" });
  return p;
}
// La frase, sin la segunda línea (nivel, líder y miembros).
const sentence = async (page, id, root = feed) => clean(await page.locator(`${root} [data-event-id="${id}"] p`).evaluate((p) => {
  const main = p.cloneNode(true);
  for (const extra of main.querySelectorAll(".secondary")) extra.remove();
  return main.textContent;
}));
const order = (page, root = feed) => page.locator(root + " [data-event-id]").evaluateAll((rows) => rows.map((x) => Number(x.dataset.eventId)));
const more = (page, root = feed) => page.locator(root + "-more").click();

const last = { tier: 2, leader: ana, members: [ana, berto] };
const SENTENCES = [
  ["created", ana, { by: ana, how: "placed", tier: 1, leader: ana, members: [ana], flag_expires_at: null }, "Ana puso la bandera y creó el grupo."],
  ["created", ana, { by: ana, how: "claimed", tier: 1, leader: ana, members: [ana], flag_expires_at: null }, "Ana reclamó una bandera abandonada y creó el grupo."],
  ["renamed", null, { by: ana, from: "", to: "Los Lobos" }, "Ana le puso nombre al grupo: «Los Lobos»."],
  ["renamed", null, { from: "#TEMP#0001_1234_42", to: "Los Lobos" }, "El grupo ya tiene nombre: «Los Lobos»."],
  ["joined", berto, { by: berto }, "Berto entró en el grupo."],
  ["left", berto, { by: berto, reason: "left" }, "Berto salió del grupo."],
  ["left", berto, { by: berto, reason: "last_member" }, "Berto salió del grupo."],
  ["left", berto, { by: ana, reason: "kicked" }, "Ana expulsó a Berto del grupo."],
  ["left", berto, { reason: "kicked" }, "Expulsaron a Berto del grupo."],
  ["left", berto, { by: "admin", reason: "admin" }, "Un administrador sacó a Berto del grupo."],
  ["leader", berto, { by: ana, from: ana, reason: "transferred" }, "Ana cedió el liderazgo a Berto."],
  ["leader", berto, { by: ana, from: ana, reason: "leader_left" }, "Berto es ahora líder del grupo en lugar de Ana."],
  ["tier", null, { by: ana, from: 1, to: 2 }, "Ana mejoró la bandera del nivel 1 al 2."],
  ["flag_raised", null, { by: ana, percent_from: 40, percent_to: 100, from: null, to: when }, "Ana subió la bandera del 40 % al 100 %. Caduca el", true],
  ["flag_lowered", null, { by: carla, percent_from: 100, percent_to: 60, from: null, to: when }, "Carla bajó la bandera del 100 % al 60 %. Caduca el", true],
  ["flag_lowered", null, { by: nameless, percent_from: 60, percent_to: 0, from: null, to: null }, "76561190000000099 bajó la bandera del 60 % al 0 %."],
  ["flag_raised", null, { by: "system", percent_from: 0, percent_to: 100, from: null, to: when }, "La bandera subió del 0 % al 100 %. Caduca el", true],
  ["flag_lowered", null, { by: "system", percent_from: 100, percent_to: 5, from: null, to: when }, "La bandera bajó del 100 % al 5 %. Caduca el", true],
  ["flag_raised", null, { by: ana, from: null, to: when }, "Ana subió la bandera. Caduca el", true],
  ["dissolved", null, { by: ana, reason: "leader_destroy", ...last }, "Ana destruyó la bandera y disolvió el grupo."],
  ["dissolved", null, { by: "admin", reason: "admin", ...last }, "Un administrador disolvió el grupo."],
  ["dissolved", null, { by: berto, reason: "flag_deleted", ...last }, "Berto destruyó la bandera y disolvió el grupo."],
  ["dissolved", null, { by: "system", reason: "flag_deleted", ...last }, "Se disolvió el grupo: su bandera caducó o la destruyeron."],
  ["dissolved", null, { by: "system", reason: "orphan", ...last }, "Se disolvió el grupo: ya no tenía bandera."],
  ["dissolved", null, { by: "system", reason: "stale", ...last }, "Se disolvió el grupo: ya no tenía bandera."],
  ["dissolved", null, { by: berto, reason: "last_member", ...last }, "Se disolvió el grupo al quedarse sin miembros."],
];
// Lo que dedujo la foto, sin nada del mod, y lo que no se conoce: como antes.
const AS_ALWAYS = [
  ["created", ana, { tier: 1, leader: ana, members: [ana, berto], flag_expires_at: null }, "Ana puso la bandera y creó el grupo."],
  ["renamed", null, { from: "Lobos", to: "Los Lobos" }, "El nombre cambió de «Lobos» a «Los Lobos»."],
  ["joined", berto, {}, "Berto entró en el grupo."],
  ["left", berto, {}, "Berto salió del grupo."],
  ["leader", berto, { from: ana }, "Berto es ahora líder del grupo en lugar de Ana."],
  ["tier", null, { from: 1, to: 2 }, "La bandera subió del nivel 1 al 2."],
  ["flag_raised", null, { from: when, to: when }, "Subieron la bandera. Caduca el", true],
  ["flag_lowered", null, { from: when, to: when }, "Bajaron la bandera. Caduca el", true],
  ["dissolved", null, { ...last }, "Se disolvió el grupo."],
  ["left", berto, { by: "robot", reason: "otro" }, "Berto salió del grupo."],
  ["left", berto, { by: null, reason: 7 }, "Berto salió del grupo."],
  ["flag_raised", null, { by: ["Ana"], from: null, to: when, percent_to: "x" }, "Subieron la bandera. Caduca el", true],
  ["dissolved", null, { by: "robot", reason: "otro", ...last }, "Se disolvió el grupo."],
  ["created", ana, { how: "otro", tier: 1, leader: ana, members: [ana], flag_expires_at: null }, "Ana puso la bandera y creó el grupo."],
];
async function sentences(open, check, table) {
  const world = { rev: 1, items: table.map(([kind, who, data], i) => row(i + 1, kind, who, data)) };
  const p = await openFeed(open, world), { page } = p;
  for (const [i, [kind, , data, expected, prefix]] of table.entries()) {
    const seen = await sentence(page, i + 1);
    check(prefix ? seen.startsWith(expected) : seen === expected, `${kind} ${JSON.stringify(data)}: «${seen}», y tenía que ser «${expected}»`);
    const dated = await page.locator(`${feed} [data-event-id="${i + 1}"] p time[datetime="${when}"]`).count();
    check(dated === (prefix ? 1 : 0), `${kind} ${JSON.stringify(data)}: la caducidad sale ${dated} veces`);
  }
  await p.shot("frases");
  return p;
}

bench("AUTOR", async ({ open, part }) => {
  const parts = []; // Cada parte abre su navegador: van a la vez.
  parts.push(part("A1", async (check) => {
    const p = await sentences(open, check, SENTENCES), { page } = p;
    const kicked = SENTENCES.findIndex(([kind, , d]) => kind === "left" && d.by === ana) + 1;
    const links = await page.locator(`${feed} [data-event-id="${kicked}"] p [data-card]`).evaluateAll((all) => all.map((x) => x.dataset.card));
    check(String(links) === String([ANA, BERTO]), "los dos de una expulsión son enlaces a su ficha: " + links);
    const raised = SENTENCES.findIndex(([kind, , d]) => kind === "flag_raised" && d.percent_from === 40) + 1;
    for (const [i, [, , d]] of SENTENCES.entries()) {
      if (d.by !== "admin") continue;
      const bold = await page.locator(`${feed} [data-event-id="${i + 1}"] p strong`).allTextContents();
      check(String(bold) === "Un administrador", `«Un administrador» va en negrita, como cualquier autor: ${bold}`);
    }
    const focus = await page.locator(`${feed} [data-event-id="${kicked}"] [data-focus]`).evaluateAll((all) => all.map((x) => x.dataset.focus));
    check(new Set(focus).size === focus.length, "cada enlace de la fila tiene su propio data-focus: " + focus);
    await page.locator(`${feed} [data-event-id="${raised}"] p [data-card="${ANA}"]`).focus();
    await page.keyboard.press("Enter");
    check(await p.until(async () => clean(await page.locator("#detail-kind").innerText()).startsWith("Ficha de")), "quien subió la bandera se abre con el teclado");
    await p.close();
    // La misma frase en la ficha del grupo.
    const q = await openFeed(open, { rev: 1, items: [row(1, "left", berto, { by: ana, reason: "kicked" })] });
    await q.page.locator(`#groups-body [data-group="${group.id}"]`).first().click();
    await q.page.locator(card + " [data-event-id]").first().waitFor({ state: "attached" });
    check(await sentence(q.page, 1, card) === "Ana expulsó a Berto del grupo.", "la ficha del grupo dice lo mismo");
    await q.close();
  }));

  parts.push(part("A2", async (check) => { await (await sentences(open, check, AS_ALWAYS)).close(); }));

  parts.push(part("A3", async (check) => {
    const temp = { group_name: "#TEMP#0001_1234_42" };
    const items = [row(1, "created", ana, { by: ana, how: "placed", tier: 1, leader: ana, members: [ana], flag_expires_at: null }, 1, temp), row(2, "flag_raised", null, { by: ana, to: when }, 2, temp),
      row(3, "first_seen", null, { tier: 1, leader: ana, members: [ana], flag_expires_at: null }, 0, { ...temp, group_id: "grp_otro" })];
    const p = await openFeed(open, { rev: 1, items }), { page } = p;
    await page.locator(feed + " details summary").click();
    const text = clean(await page.locator(feed).innerText());
    check(!text.includes("#TEMP"), "el nombre provisional no se ve: " + text.slice(0, 200));
    check(text.split("Grupo sin nombre").length === 4, "los tres dicen «Grupo sin nombre»: " + text.slice(0, 300));
    await page.locator(`${feed} [data-event-id="2"] [data-group-card]`).click();
    await page.locator(card + " [data-event-id]").first().waitFor({ state: "attached" });
    check(!clean(await page.locator(card).innerText()).includes("#TEMP"), "tampoco en el historial de la ficha");
    await p.close();
  }));

  parts.push(part("A4", async (check) => {
    const world = { rev: 3, items: [row(1, "joined", berto, {}), row(2, "flag_raised", null, { from: when, to: when })] };
    const p = await openFeed(open, world, { clock: true }), { page } = p;
    await page.locator(`#groups-body [data-group="${group.id}"]`).first().click();
    await page.locator(card + " [data-event-id]").first().waitFor({ state: "attached" });
    const asked = p.count(route);
    await p.advance(32000);
    check(p.count(route) === asked, "sin cambios no se pide el historial otra vez");
    check((await sentence(page, 2, card)).startsWith("Subieron la bandera."), "antes del evento no hay autor");
    world.items[1] = row(2, "flag_raised", null, { by: ana, percent_from: 40, percent_to: 100, from: when, to: when }, 1.9);
    world.rev = 4;
    await p.advance(16000);
    check(await p.until(async () => (await sentence(page, 2, card)).startsWith("Ana subió la bandera del 40 % al 100 %."), 6000), "la ficha enseña quién fue: " + await sentence(page, 2, card));
    await page.keyboard.press("Escape");
    check(await p.until(async () => (await sentence(page, 2)).startsWith("Ana subió la bandera")), "y el historial general también");
    const after = p.count(route);
    check(after - asked <= 2, `una petición por historial, no ${after - asked}`);
    await p.advance(32000);
    check(p.count(route) === after, "y después ya no pide más");
    await p.close();
    // Un central anterior no trae group_history_rev.
    const old = { items: [row(1, "joined", berto, {})] };
    const q = await openFeed(open, old, { clock: true });
    const before = q.count(route);
    await q.advance(32000);
    check(q.count(route) === before && await sentence(q.page, 1) === "Berto entró en el grupo.", "sin group_history_rev, como hoy");
    await q.close();
  }));

  parts.push(part("A5", async (check) => {
    // Los id van al revés que las fechas a propósito.
    const world = { rev: 1, size: 5, items: Array.from({ length: 12 }, (_, i) => row(100 - i, "joined", berto, {}, i)) };
    const byDate = () => [...world.items].sort(newer).map((x) => x.id);
    const p = await openFeed(open, world, { clock: true }), { page } = p;
    check(String(await order(page)) === String(byDate().slice(0, 5)), "la primera página va por fecha: " + await order(page));
    await page.locator(feed + "-more").focus();
    await page.keyboard.press("Enter");
    check(await p.until(async () => (await order(page)).length === 10), "«Ver más cambios» añade cinco: " + await order(page));
    check(String(await order(page)) === String(byDate().slice(0, 10)), "sin repetir y por fecha: " + await order(page));
    const focused = await page.evaluate(() => Number(document.activeElement.closest("[data-event-id]")?.dataset.eventId));
    check(focused === byDate()[5], `el foco queda en la primera fila añadida (${byDate()[5]}), no en ${focused}`);
    // Un evento que llega tarde: id nuevo y hora de hace un rato.
    world.items.push(row(500, "left", berto, { by: ana, reason: "kicked" }, 8.5));
    world.rev = 2;
    await p.advance(16000);
    check(await p.until(async () => String(await order(page)) === String(byDate().slice(0, 11)), 6000), "lo que llega tarde se coloca en su sitio: " + await order(page));
    await more(page);
    check(await p.until(async () => (await order(page)).length === 13), "se llega al final: " + await order(page));
    check(String(await order(page)) === String(byDate()), "están todos, una vez y por fecha: " + await order(page));
    check(!await page.locator(feed + "-more").count(), "y ya no hay más páginas");
    await p.close();
    // Muchos cambios de golpe: la primera página nueva no enlaza con lo cargado.
    const busy = { rev: 1, size: 5, items: Array.from({ length: 6 }, (_, i) => row(100 - i, "joined", berto, {}, i)) };
    const q = await openFeed(open, busy, { clock: true });
    busy.items.push(...Array.from({ length: 12 }, (_, i) => row(50 - i, "left", berto, {}, 20 + i)));
    busy.rev = 2;
    await q.advance(16000);
    const all = [...busy.items].sort(newer).map((x) => x.id);
    check(await q.until(async () => String(await order(q.page)) === String(all.slice(0, 5)), 6000), "no queda un hueco entre lo nuevo y lo viejo: " + await order(q.page));
    for (let seen = 10; seen < 20; seen += 5) {
      await more(q.page);
      check(await q.until(async () => String(await order(q.page)) === String(all.slice(0, seen))), `cada clic trae la página siguiente (${seen}): ${await order(q.page)}`);
    }
    await more(q.page);
    check(await q.until(async () => String(await order(q.page)) === String(all)), "no se salta ninguno: " + await order(q.page));
    await q.close();
    // El mod completa la última fila de la página y su hora buena es de bastante antes: cambia de página.
    const moved = { rev: 1, size: 5, items: Array.from({ length: 12 }, (_, i) => row(i + 1, "joined", berto, {}, i)) };
    const sorted = () => [...moved.items].sort(newer).map((x) => x.id);
    const m = await openFeed(open, moved, { clock: true });
    moved.items[7] = row(8, "joined", berto, { by: berto }, 2.5);
    moved.rev = 2;
    await m.advance(16000);
    check(await m.until(async () => String(await order(m.page)) === String(sorted().slice(0, 5)), 6000), "la fila que se fue a otra página no se queda en su sitio de antes: " + await order(m.page));
    await more(m.page);
    check(await m.until(async () => String(await order(m.page)) === String(sorted().slice(0, 10))), "y sale con la suya: " + await order(m.page));
    await m.close();
    // Un clic mientras la lista se está poniendo al día.
    let release;
    const slow = { rev: 1, size: 5, items: Array.from({ length: 12 }, (_, i) => row(i + 1, "joined", berto, {}, i)) };
    const s = await openFeed(open, slow, { clock: true }), asked = s.count(route);
    slow.hold = new Promise((done) => { release = done; });
    slow.rev = 2;
    await s.advance(16000);
    check(await s.until(() => s.count(route) > asked), "la lista se está poniendo al día");
    await more(s.page);
    release();
    check(await s.until(async () => (await order(s.page)).length === 10), "el clic en «Ver más cambios» no se pierde: " + await order(s.page));
    await s.close();
    // Dos cambios del mismo segundo: manda la milésima, no el id.
    const tie = [{ ...row(9, "left", ana, { by: ana, reason: "last_member" }), at: "2026-12-22T09:00:00Z" },
      { ...row(4, "dissolved", null, { by: ana, reason: "last_member", tier: 1, leader: ana, members: [ana] }), at: "2026-12-22T09:00:00.001Z" }];
    const r = await openFeed(open, { rev: 1, items: tie });
    check(String(await order(r.page)) === "4,9", "en el mismo segundo, el orden del registro: " + await order(r.page));
    await r.close();
  }));

  parts.push(part("A6", async (check) => {
    const items = [row(1, "left", berto, { by: ana, reason: "kicked" }), row(2, "flag_raised", null, { by: carla, percent_from: 0, percent_to: 50, to: when }), row(3, "joined", berto, { by: berto }),
      row(4, "dissolved", null, { by: "admin", reason: "admin", tier: 1 }), row(5, "renamed", null, { by: carla, from: "#TEMP#0001_1234_42", to: "Costeros" })].map((x) => ({ ...x, group_id: "grp_x", group_name: "Costeros" }));
    const p = await openFeed(open, { rev: 1, items }), { page } = p;
    for (const [needle, ids] of [["ana", [1]], [ANA, [1]], ["CARLA", [5, 2]], [CARLA, [5, 2]], ["berto", [3, 1]], ["sin nombre", []], ["costeros", [5, 4, 3, 2, 1]]]) {
      await page.locator("#group-query").fill(needle);
      check(await p.until(async () => String(await order(page)) === String(ids)), `«${needle}» encuentra ${ids}: ${await order(page)}`);
    }
    await page.locator("#group-query").fill("");
    await page.locator(feed + " .group-kind").selectOption("flag");
    check(String(await order(page)) === "4,2", "el filtro de bandera sigue igual: " + await order(page));
    await p.close();
  }));

  parts.push(part("A7", async (check) => {
    const evil = { steam64: ANA, name: '<img src=x onerror="window.pwned=1">' }, long = { steam64: BERTO, name: "Bertooooooooooooooooooooooooooooooooooooooooooooo" };
    const items = [row(1, "left", long, { by: evil, reason: "kicked" }), row(2, "flag_raised", null, { by: evil, percent_from: 40, percent_to: 100, to: when }), row(3, "renamed", null, { by: evil, from: "", to: "<b>Lobos</b>" }),
      row(4, "leader", long, { by: evil, from: evil, reason: "transferred" }), row(5, "dissolved", null, { by: evil, reason: "leader_destroy", tier: 1, leader: evil, members: [evil, long] }), row(6, "tier", null, { by: long, from: 1, to: 2 })];
    const p = await openFeed(open, { rev: 1, items }, { width: 360, height: 780, touch: true }), { page } = p;
    check(!await page.locator(feed + " img, " + feed + " b").count() && !await page.evaluate(() => window.pwned), "los nombres se escapan");
    check((await sentence(page, 1)).startsWith('<img src=x onerror="window.pwned=1"> expulsó a Bert'), "y se leen tal cual: " + await sentence(page, 1));
    // En un móvil, innerWidth crece con lo que se sale: el ancho de la pantalla lo da clientWidth.
    const wide = await page.locator(feed).evaluate((root) => {
      const html = document.documentElement, width = html.clientWidth;
      const out = [...root.querySelectorAll("*")].filter((x) => x.getBoundingClientRect().right > width + 1).map((x) => x.outerHTML.slice(0, 90));
      return html.scrollWidth > width ? ["la página mide " + html.scrollWidth, ...out] : out;
    });
    check(!wide.length, "a 360 px no se sale nada: " + wide.slice(0, 3));
    const small = await page.locator(feed + " p [data-card]").evaluateAll((all) => all.map((x) => x.getBoundingClientRect().height).filter((h) => h < 24));
    check(!small.length, "los enlaces se pueden tocar (24 px): " + small);
    await p.shot("autor-360");
    await page.locator(`${feed} [data-event-id="2"] p [data-card]`).tap();
    check(await p.until(async () => clean(await page.locator("#detail-kind").innerText()).startsWith("Ficha de")), "quien lo hizo se abre con el dedo");
    await p.close();
  }));

  await Promise.all(parts);
});
