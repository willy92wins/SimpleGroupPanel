// Prueba de navegador de la parte 13 del contrato: filtros, orden y atajos en grupos, jugadores, mapa y bans (F1 a F9).
"use strict";
const { bench, copy } = require("./banco.cjs");
const recorded = require("./api.json");

const NOW = Date.parse("2026-12-22T10:00:00Z"), HOUR = 3600000;
const steam = (n) => "7656119" + String(1000000000 + n);
// Nombre, nivel, desplegables, límite, miembros, en línea y horas hasta que caduca la bandera (0: no consta).
const GROUPS = [
  ["Los Águilas", 3, 16, 16, 3, 2, 1.5], ["Los del Norte", 2, 13, 16, 7, 3, .4], ["Sur Extremo", 2, 19, 16, 4, 0, 30], ["Fuego Lento", 1, 3, 8, 5, 1, 0],
  ["Lobos", 1, null, null, 2, 0, 5], ["Minas", 3, 29, 30, 8, 5, 9], ["Radio", 2, 12, 16, 3, 1, -3],
];
const groups = GROUPS.map(([name, tier, deployed_count, deploy_limit, size, members_online, hours], i) => {
  const members = Array.from({ length: size }, (_, k) => ({ steam64: steam(i * 20 + k), name: `${name} ${k + 1}`, join_uptime_ms: 100000, online: k < members_online }));
  return {
    id: `grp-${i + 1}`, name, leader_uid: members[0].steam64, leader_name: members[0].name, members, member_count: size, members_online, tier, deployed_count, deploy_limit,
    garden_plot_count: i % 3, vehicles: i % 4, storage: null, flag_position: [1500 + i * 1500, 120.4, 2500 + i * 1500], flag_expires_at: hours ? (NOW + hours * HOUR) / 1000 : 0,
  };
});
const ONLINE = groups.reduce((sum, g) => sum + g.members_online, 0) + 2, TOTAL = groups.reduce((sum, g) => sum + g.member_count, 0) + 5;
function state(rcon = true, change = () => {}) {
  const s = copy(recorded["GET /api/servers/nexo-1/state"].body), base = s.players[0];
  const player = (steam64, name, g, online) => ({ ...copy(base), steam64, uid: "u" + steam64, name, dayz_name: name, steam_name: name, adm_name: name, group_id: g?.id || "", group_name: g?.name || "", role: g ? "member" : "", online });
  s.groups = copy(groups);
  s.players = [...groups.flatMap((g) => g.members.map((m) => player(m.steam64, m.name, g, m.online))), ...[0, 1, 2, 3, 4].map((i) => player(steam(900 + i), `Suelto ${i + 1}`, null, i < 2))];
  s.counts = { players: TOTAL, online: ONLINE, groups: groups.length };
  s.health.rcon = { ok: rcon, error: rcon ? "" : "RCon no responde", players: ONLINE };
  s.health.online_source = rcon ? "slplayers" : "heartbeat";
  s.health.slplayers = { status: rcon ? "ok" : "missing", players: ONLINE, identities: ONLINE };
  s.now = NOW / 1000;
  change(s);
  return s;
}
const map = () => ({
  ...copy(recorded["GET /api/servers/nexo-1/map"].body),
  flags: groups.map((g) => ({ group_id: g.id, name: g.name, tier: g.tier, x: g.flag_position[0], z: g.flag_position[2], members: g.member_count, online_members: g.members_online })),
  players: groups.map((g, i) => ({ uid: "u" + g.leader_uid, steam64: g.leader_uid, name: g.leader_name, x: 3000 + i * 1500, z: 9000, event: "position", age_seconds: 20, online: i % 2 === 0, group_id: g.id })),
});
const ban = (n, name, steam64, minutes_left, reason) => ({ n, guid: String(n).repeat(32), name, steam64, minutes_left, reason });
const BANS = {
  guid_bans: [ban(1, "José Cañón", steam(700), null, "Trampas"), ban(2, "", "", 90, "Visto por " + steam(3)), ban(3, "Marta", steam(702), 5, "")],
  ip_bans: [{ n: 1, ip: "203.0.113.7", minutes_left: null, reason: "Evasión" }, { n: 2, ip: "198.51.100.23", minutes_left: 90, reason: "" }],
};
const both = (path, answer) => ({ ["GET /api/servers/nexo-1/" + path]: answer, ["GET /api/servers/nexo-2/" + path]: answer });
const PHONE = { width: 360, height: 800, touch: true };
const clipboard = () => { window.copied = []; Object.defineProperty(navigator, "clipboard", { value: { writeText: async (text) => { window.copied.push(text); } } }); };

bench("FILTROS (F1 a F9)", async ({ open: rawOpen, part }) => {
  async function open({ answers = {}, ...rest } = {}) {
    const p = await rawOpen({ clock: true, answers: { ...both("state", () => state()), ...both("map", map), ...both("bans", () => BANS), ...answers }, ...rest });
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    return p;
  }
  const text = (p, selector) => p.page.locator(selector).first().innerText();
  const names = (p) => p.page.locator("#groups-body [data-group-card]").allInnerTexts();
  const by = (key, sign = -1) => groups.map((g, i) => [g, i]).sort(([a, i], [b, j]) => (a[key] == null) - (b[key] == null) || sign * (a[key] - b[key]) || i - j).map(([g]) => g.name);
  const press = async (p, selector) => { await p.page.click(selector); await p.frame(); };
  const point = async (p, value) => { await p.page.fill("#map-coordinate-input", value); await press(p, "#map-coordinate-go"); };
  async function openMap(options) {
    const p = await open(options);
    await p.tab("map");
    await p.page.waitForSelector("#markers button", { state: "attached" });
    await p.frame();
    return p;
  }
  async function server(p, id) {
    await p.page.evaluate((next) => selectServer(next), id);
    await p.until(async () => { await p.advance(1000); return p.page.evaluate((next) => server?.id === next && Boolean(state.data && state.map), id); });
    await p.frame();
  }

  for (const [where, size] of [["", {}], [" · móvil", PHONE]]) {
    await part("F1" + where, async (check) => {
      const p = await open(size), { page } = p, original = GROUPS.map(([name]) => name);
      await p.tab("groups");
      for (const key of ["member_count", "members_online", "tier", "deployed_count", "garden_plot_count", "vehicles"]) {
        const button = `[data-group-sort="${key}"]`, sort = () => page.locator(`th:has(${button})`).getAttribute("aria-sort");
        check(await page.locator(button).isVisible(), `el botón de ordenar por ${key} no se ve`);
        for (const [turn, order, aria] of [["primer", by(key), "descending"], ["segundo", by(key, 1), "ascending"], ["tercer", original, null]]) {
          await page.click(button);
          check(String(await names(p)) === String(order), `${key}, ${turn} toque: ${await names(p)}`);
          check(await sort() === aria, `${key}, ${turn} toque: aria-sort es ${await sort()}`);
        }
      }
      check(by("deployed_count").at(-1) === "Lobos" && by("deployed_count", 1).at(-1) === "Lobos", "la prueba necesita un grupo sin ese dato");
      check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "la página se sale a lo ancho");
      await p.close();
    });

    await part("F2 y F3" + where, async (check) => {
      const p = await open(size), { page } = p, clear = (id) => page.locator(id).isDisabled();
      const count = async (expected, what) => { const now = await text(p, "#players-count"); check(now === expected, `${what}: ${now}, y son ${expected}`); };
      await count(String(TOTAL), "sin filtros");
      check(await clear("#players-clear"), "«Limpiar filtros» encendido sin filtros");
      await page.selectOption("#player-filter", "online");
      await count(`${ONLINE} de ${TOTAL}`, "en línea");
      await page.check("#players-ungrouped");
      await count(`2 de ${TOTAL}`, "en línea y sin grupo");
      await page.fill("#search", "suelto 2");
      await count(`1 de ${TOTAL}`, "y con búsqueda");
      await page.click("#players-clear");
      await count(String(TOTAL), "al limpiar");
      check(await clear("#players-clear") && await page.evaluate(() => document.activeElement.id === "search"), "al limpiar, el foco va al buscador y el botón se apaga");
      for (const [id, name, number] of [["online", "Ver jugadores en línea", ONLINE], ["players", "Ver todos los jugadores", TOTAL], ["groups", "Ver grupos", GROUPS.length]]) {
        check(await page.getByRole("button", { name: `${name}: ${number}`, exact: true }).count() === 1, `el contador «${name}» no dice su número a un lector de pantalla`);
        await page.click("#show-" + id);
        if (id !== "groups") await count(id === "online" ? `${ONLINE} de ${TOTAL}` : String(TOTAL), "al pulsar el contador " + id);
      }
      check(await page.locator("#tab-groups").isVisible(), "el contador de grupos no abre Grupos");
      await page.check("#groups-online");
      check(await text(p, "#groups-count") === "5 de 7" && !(await names(p)).includes("Lobos"), `con miembros en línea: ${await names(p)}`);
      check(!await clear("#groups-clear"), "«Limpiar filtros» no se enciende con ese filtro");
      await page.click("#groups-clear");
      check(await text(p, "#groups-count") === "7" && !await page.isChecked("#groups-online"), "«Limpiar filtros» no lo quita");
      await p.close();
    });
  }

  await part("F4", async (check) => {
    let rcon = true;
    const p = await open({ answers: both("state", () => state(rcon)) }), { page } = p;
    await page.selectOption("#player-filter", "online");
    await p.tab("groups");
    await page.click('[data-group-sort="members_online"]');
    await page.check("#groups-online");
    rcon = false;
    await p.advance(20000);
    check(await text(p, "#groups-count") === "7" && String(await names(p)) === String(GROUPS.map(([name]) => name)), `sin RCon sigue filtrando u ordenando: ${await names(p)}`);
    check((await text(p, "#groups-online-note")).startsWith("Filtro en línea en pausa."), "no avisa de la pausa en Grupos");
    check(await page.isDisabled("#groups-online") && await page.isDisabled('[data-group-sort="members_online"]'), "se puede pulsar algo que no tiene datos");
    await p.tab("players");
    check(await text(p, "#players-count") === String(TOTAL) && await page.isVisible("#player-filter-note"), "Jugadores no se pone en pausa o no lo dice");
    rcon = true;
    await p.advance(20000);
    check(await text(p, "#players-count") === `${ONLINE} de ${TOTAL}` && !await page.isVisible("#player-filter-note"), "al volver RCon no sigue el filtro");
    await p.close();
  });

  await part("F5", async (check) => {
    const p = await openMap(), { page } = p, layer = (name) => page.isChecked(`#map-layers input[data-layer="${name}"]`), tier = () => page.isChecked('#tier-layers input[data-tier="2"]');
    await page.uncheck('#tier-layers input[data-tier="2"]');
    await page.uncheck('#map-layers input[data-layer="flags"]');
    await press(p, "#map-measure");
    await point(p, "100 100");
    await p.tab("bans");
    await page.fill("#be-search", "marta");
    await p.tab("groups");
    await page.click('[data-group-sort="tier"]');
    await page.check("#groups-online");
    await p.tab("players");
    await page.selectOption("#player-filter", "online");
    await page.check("#players-ungrouped");
    await p.tab("map");
    await server(p, "nexo-2");
    const left = await page.evaluate(() => [$("#player-filter").value, $("#players-ungrouped").checked, $("#groups-online").checked, $$("[aria-sort]").length, $("#be-search").value, $("#map-distance").textContent]);
    check(String(left) === ",false,false,0,,", `al cambiar de servidor queda algo puesto: ${left}`);
    check(await layer("flags") && await tier(), "las capas de un servidor salen en el otro");
    await server(p, "nexo-1");
    check(!await layer("flags") && !await tier() && await layer("online"), "al volver no se acuerda de sus capas");
    await page.reload();
    await page.waitForSelector("#players-body .row-link", { state: "attached" });
    await p.tab("map");
    await p.until(() => page.locator('#tier-layers input[data-tier="2"]').count());
    await p.frame();
    check(!await layer("flags") && !await tier(), "al recargar no se acuerda de sus capas");
    await p.close();
    const full = await openMap({ init: () => { Storage.prototype.setItem = () => { throw new DOMException("lleno", "QuotaExceededError"); }; } });
    const flags = () => full.page.locator("#markers .marker.flag:visible").count();
    check(await flags() > 0, "la prueba necesita banderas a la vista");
    await full.page.uncheck('#map-layers input[data-layer="flags"]');
    await full.frame();
    check(!await flags(), "con el almacenamiento lleno, la capa no se apaga");
    await full.close();
  });

  await part("F6", async (check) => {
    let n = 0;
    const p = await open({ init: clipboard, answers: both("state", () => state(true, (s) => { s.groups[1].vehicles = n++; })) }), { page } = p;
    await p.tab("groups");
    const usage = (row) => page.locator("#groups-body tr").nth(row).locator(".deploy-usage");
    for (const [row, tone] of [[0, "bad"], [1, "warn"], [2, "bad"], [5, "warn"]]) check(await usage(row).evaluate((node, want) => node.classList.contains(want) && node.textContent.includes("ímite"), tone), `${GROUPS[row][0]}: el aviso debería ser ${tone} y decir por qué`);
    check(await usage(3).count() + await usage(4).count() + await usage(6).count() === 0, "avisa a quien va sobrado o no tiene límite");
    await page.click('#groups-body [data-group-card="grp-2"]');
    const left = () => text(p, "#detail [data-flag-expiry]");
    check(await left() === "Caduca en 24 min", `cuenta atrás: ${await left()}`);
    for (const button of ["Copiar ID del grupo", "Copiar coordenadas de la bandera"]) {
      await page.getByRole("button", { name: button }).click();
      await page.getByRole("button", { name: button }).focus();
      const before = n;
      await p.until(async () => { await p.advance(1000); return n > before; });
      await p.advance(1000);
      check(await page.evaluate(() => document.activeElement.getAttribute("aria-label")) === button, `«${button}» pierde el foco al refrescar`);
    }
    const [id, place] = await page.evaluate(() => window.copied);
    check(id === "grp-2" && place === "3000, 4000, 120", `copia ${id} y ${place}`);
    await p.advance(23 * 60000, 30000);
    check(/^Caduca en (1|menos de 1) min$/.test(await left()), `cerca del final: ${await left()}`);
    await p.advance(2 * 60000, 30000);
    check(await left() === "Plazo vencido", `al acabar: ${await left()}`);
    await page.click("#detail-close");
    await p.tab("map");
    await page.waitForSelector("#markers button", { state: "attached" });
    await p.frame();
    await point(p, place);
    check(await page.evaluate(() => $("#map-coordinate-input").validity.valid), "lo copiado no vale en el buscador del mapa");
    await p.close();
  });

  for (const [where, size] of [["", {}], [" · móvil", PHONE]]) await part("F7" + where, async (check) => {
    const p = await openMap(size), { page } = p, distance = () => text(p, "#map-distance"), tap = async (x, y) => { await (size.touch ? page.touchscreen.tap(x, y) : page.mouse.click(x, y)); await p.frame(); };
    await press(p, "#map-measure");
    check(await distance() === "Marca el origen." && await page.getAttribute("#map-measure", "aria-pressed") === "true", "no dice qué hacer");
    await point(p, "1000, 1000");
    check(await distance() === "Marca el destino.", "no pide el destino");
    await point(p, "1300, 1400");
    check(await distance() === "500 m", `de 1000, 1000 a 1300, 1400: ${await distance()}`);
    await point(p, "0, 0");
    await point(p, "3000, 4000");
    check(await distance() === "5 km", `el tercer punto no empieza otra: ${await distance()}`);
    await point(p, "0, 0");
    await point(p, "99999, 5");
    check(await distance() === "Marca el destino.", "cuenta un punto de fuera del mapa");
    await press(p, "#map-measure");
    await press(p, "#map-measure");
    const marks = await page.locator("#markers button .icon").evaluateAll((icons) => icons.map((icon) => { const r = icon.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }));
    await tap(...marks[0]);
    await tap(...marks.at(-1));
    check(/ (m|km)$/.test(await distance()), `no se mide sobre un marcador: ${await distance()}`);
    check(!await page.evaluate(() => $("#detail").open || $("#player-menu")?.open), "medir sobre un marcador lo abre");
    if (size.touch) {
      const box = await page.locator("#map-stage").boundingBox(), x = box.x + box.width / 2, y = box.y + box.height / 2, before = await distance();
      await p.fingers("touchStart", [[x - 30, y], [x + 30, y]]);
      await p.fingers("touchMove", [[x - 60, y], [x + 60, y]]);
      await p.fingers("touchEnd", []);
      await p.drag([x, y], [x + 60, y + 40]);
      await p.frame();
      check(await distance() === before, "un pellizco o un arrastre cuentan como un punto");
    }
    await page.focus("#map-stage");
    await page.keyboard.press("Escape");
    await p.frame();
    check(!await page.isVisible("#map-distance") && await text(p, "#map-coordinate-go") === "Ir a coordenadas", "Escape no la quita");
    await p.close();
  });

  await part("F8", async (check) => {
    const link = (n, id) => `#tab=players&steam64=${steam(n)}&server=${id}`, card = (p) => p.page.evaluate(() => $("#detail").open ? $("#detail-title").textContent : "");
    let p = await open({ hash: link(20, "nexo-2"), init: clipboard });
    await p.until(() => card(p));
    check(await card(p) === "Los del Norte 1" && await p.page.evaluate(() => server.id) === "nexo-2", `el enlace abre ${await card(p)}`);
    check(await p.page.evaluate(() => location.hash) === "", "el enlace se queda en la dirección");
    await p.page.click("[data-share-player]");
    check((await p.page.evaluate(() => window.copied[0])).endsWith("/#tab=players&steam64=" + steam(20) + "&server=nexo-2"), "el enlace que copia no lleva a esa ficha");
    await p.page.keyboard.press("Escape");
    await p.advance(20000);
    check(await card(p) === "", "un refresco vuelve a abrir la ficha cerrada");
    await p.page.evaluate((hash) => { location.hash = hash; }, link(21, "nexo-2"));
    check(await p.until(async () => await card(p) === "Los del Norte 2"), "otro enlace en la misma pestaña no hace nada");
    await p.close();
    // Quien no ha entrado pasa antes por la entrada, y lo que va detrás de # no vuelve de Steam con él.
    p = await open();
    await p.page.goto("http://panel.test/static/login.html" + link(20, "nexo-2"));
    await p.page.goto("http://panel.test/");
    check(await p.until(async () => await card(p) === "Los del Norte 1") && await p.page.evaluate(() => server.id) === "nexo-2", "al entrar se pierde el enlace");
    await p.page.reload();
    await p.page.waitForSelector("#nav-players");
    await p.advance(20000);
    check(await card(p) === "", "el enlace se abre otra vez al recargar");
    await p.close();
    for (const [hash, options, words] of [[link(20, "nexo-9"), {}, "no está disponible"], ["#tab=players&steam64=1&server=nexo-1", {}, "no es válido"]]) {
      p = await open({ hash, ...options });
      check(await p.until(async () => (await p.page.locator("#toast").innerText()).includes(words)), `${hash}: no dice que ${words}`);
      check(await card(p) === "", hash + " abre una ficha");
      await p.close();
    }
  });

  await part("F9", async (check) => {
    const p = await open(), { page } = p, find = async (value) => { await page.fill("#be-search", value); return [await text(p, "#guid-count"), await text(p, "#ip-count")].join(" y "); };
    await p.tab("bans");
    await page.waitForSelector("#guid-body [data-unban]");
    for (const [value, found] of [["jose canon", "1 de 3 y 0 de 2"], [steam(702), "1 de 3 y 0 de 2"], ["2".repeat(32), "1 de 3 y 0 de 2"], ["203.0.113", "0 de 3 y 1 de 2"], ["EVASION", "0 de 3 y 1 de 2"], [" ", "3 y 2"]]) check(await find(value) === found, `«${value}»: ${await find(value)}`);
    await find("nadie");
    check(await text(p, "#guid-body") === "Sin coincidencias por GUID." && await text(p, "#ip-body") === "Sin coincidencias por IP.", "no dice que no hay coincidencias");
    await p.close();
  });

  // Sin central no hay servidores entre los que elegir: el enlace no lleva ninguno y las capas se guardan aparte.
  await part("Panel local", async (check) => {
    const answers = {
      "GET /api/servers": { status: 404, body: {} }, "GET /api/state": () => state(), "GET /api/map": map, "GET /api/bans": () => BANS, "GET /api/server-events": { events: [] },
      ["GET /api/players/" + steam(0) + "/card"]: { ...state().players[0], actions: [], group: { id: "grp-1", name: "Los Águilas", role: "member", tier: 3 } },
    };
    const p = await open({ answers, init: clipboard }), { page } = p;
    await page.click("#show-online");
    await page.check("#players-ungrouped");
    check(await text(p, "#players-count") === `2 de ${TOTAL}`, "Jugadores no filtra");
    await page.click("#players-clear");
    await page.locator("#players-body .row-link").first().click();
    await page.click("[data-share-player]");
    const link = await page.evaluate(() => window.copied[0]), title = await text(p, "#detail-title");
    check(/\/#tab=players&steam64=\d{17}$/.test(link), "el enlace a un jugador es " + link);
    await page.keyboard.press("Escape");
    await p.tab("groups");
    await page.click('[data-group-sort="deployed_count"]');
    check(String(await names(p)) === String(by("deployed_count")), "Grupos no ordena: " + await names(p));
    await p.tab("bans");
    await page.waitForSelector("#guid-body [data-unban]");
    await page.fill("#be-search", "canon");
    check(await text(p, "#guid-count") === "1 de 3", "Bans no busca");
    await p.tab("map");
    await page.waitForSelector("#markers button", { state: "attached" });
    await p.frame();
    await press(p, "#map-measure");
    await point(p, "0, 0");
    await point(p, "300, 400");
    check(await text(p, "#map-distance") === "500 m", "el mapa no mide");
    await page.uncheck('#map-layers input[data-layer="flags"]');
    await page.goto("about:blank"); // Como quien lo abre en otra pestaña: si no, solo cambia lo que va detrás de #.
    await page.goto(link);
    check(await p.until(async () => await page.evaluate(() => $("#detail").open && $("#detail-title").textContent) === title), "el enlace no abre la ficha de " + title);
    await page.keyboard.press("Escape");
    await p.tab("map");
    await p.until(() => page.locator("#markers button").count());
    check(!await page.isChecked('#map-layers input[data-layer="flags"]'), "al recargar no se acuerda de sus capas");
    await p.close();
  });
});
