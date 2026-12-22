// Ronda de mejoras (contrato, parte 5: P1 a P18; P19 en adelante, en ronda-historia.cjs). Las que son solo de aspecto se miran en capturas.
"use strict";
const { bench, copy, HANG, deferred, ANA, BERTO, CARLA } = require("./banco.cjs");
const grupos = require("./grupos-ejemplo.json");
const API = "GET /api/servers/nexo-1/", OTHER = "GET /api/servers/nexo-2/", HISTORY = API + "group-history";
const WOLVES = grupos.groups[0], PACK = "Los Lobos del Norte con un nombre larguísimo";
const flat = (text) => String(text ?? "").replace(/\s+/g, " ").trim();

bench("RONDA", async ({ open, part, recorded }) => {
  const world = copy(recorded[API + "map"].body), sample = world.players[0], flagSample = world.flags[0];
  // Los cinco de Los Lobos en un rincón del mapa, y dos vecinos en el otro.
  world.players = [...WOLVES.members.map((m, i) => ({ ...sample, uid: "uid-" + i, steam64: m.steam64, name: m.name, online: m.online, event: "position", age_seconds: 5, x: 11000 + i * 700, z: 11000, group_id: WOLVES.id })),
    { ...sample, uid: "uid-v1", steam64: grupos.groups[2].leader_uid, name: "Vecino 1", online: true, x: 2000, z: 2500, group_id: grupos.groups[2].id }];
  world.flags = [{ ...flagSample, group_id: WOLVES.id, name: WOLVES.name, x: 12000, z: 12500 }, { ...flagSample, group_id: grupos.groups[2].id, name: "La Granja", x: 2500, z: 3500 }];
  const withGroups = ({ recorded: r }) => { r.groups = copy(grupos.groups); return r; };
  const incidents = ({ recorded: r }) => ({ ...r, incidents: [grupos.incident, ...(r.incidents || [])] });
  const base = { [API + "state"]: withGroups, [API + "map"]: () => copy(world), [HISTORY]: ({ url }) => copy(grupos[HISTORY + url.search] || (url.searchParams.get("group_id") ? grupos[HISTORY + "?group_id=" + WOLVES.id] : grupos[HISTORY])),
    [API + "incidents"]: incidents, "GET /api/incidents": incidents };
  const phone = { width: 390, height: 844, touch: true };
  const shown = (p, sel) => p.page.evaluate((s) => { const el = document.querySelector(s); return !!el && el.getClientRects().length > 0; }, sel);
  const card = async (p, id = WOLVES.id) => { await p.tab("groups"); await p.page.waitForSelector(`#groups-body [data-group-card="${id}"]`); await p.page.locator(`#groups-body [data-group-card="${id}"]`).first().click(); await p.page.waitForSelector("#detail[open]"); };
  const fact = (p, name) => p.page.evaluate((n) => { const dt = [...document.querySelectorAll("#detail-overview dt")].find((el) => el.textContent.trim() === n); return dt ? dt.nextElementSibling?.textContent.trim() : null; }, name);
  const box = (p, sel) => p.page.evaluate((s) => { const el = document.querySelector(s); if (!el || !el.getClientRects().length) return null; const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, left: r.left, right: r.right, top: r.top, bottom: r.bottom }; }, sel);

  await part("P1", async (check) => {
    const late = deferred(), servers = copy(recorded["GET /api/servers"].body);
    if (!servers.servers.some((s) => s.id === "nexo-2")) servers.servers.push({ ...copy(servers.servers[0]), id: "nexo-2", name: "Nexo Livonia" });
    for (const s of servers.servers) s.status = "online";
    const second = copy(recorded[API + "state"].body);
    second.players = [{ ...second.players[0], name: "JugadorLivonia", steam64: BERTO, uid: "uid-liv" }];
    let hang = false;
    const p = await open({ clock: true, answers: { ...base, "GET /api/servers": () => copy(servers), [OTHER + "state"]: () => copy(second),
      [API + "state"]: (r) => hang ? late.promise : withGroups(r) } });
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    hang = true;
    const before = p.count(API + "state");
    await p.advance(16000);
    check(p.count(API + "state") > before, "la prueba no consiguió dejar una lectura colgada");
    const stuck = p.count(API + "state");
    await p.page.evaluate(() => document.querySelector("#refresh").click());
    await p.advance(2000);
    check(p.count(API + "state") > stuck, "con una lectura colgada, «Actualizar» debería pedir otra en menos de 2 s");
    await p.page.locator("#server-select").selectOption("nexo-2");
    await p.advance(2000);
    check(p.count(OTHER + "state") > 0, "al cambiar de servidor con una lectura colgada, el nuevo no se pide en 2 s");
    check(await p.until(async () => (await p.page.locator("#players-body").innerText()).includes("JugadorLivonia")), "el servidor nuevo debería verse en 2 s");
    late.resolve(withGroups({ recorded: copy(recorded[API + "state"].body) }));
    await p.advance(2000);
    check((await p.page.locator("#players-body").innerText()).includes("JugadorLivonia"), "la respuesta tardía del servidor anterior no debería pisar al nuevo");
    await p.close();
  });

  await part("P2", async (check) => {
    let hang = false;
    const p = await open({ clock: true, answers: { ...base, [API + "map"]: () => hang ? HANG : copy(world) } });
    await p.tab("map");
    await p.page.waitForSelector("#markers [data-marker]", { state: "attached" });
    hang = true;
    const maps = p.count(API + "map");
    await p.advance(16000);
    check(p.count(API + "map") > maps, "la prueba no consiguió dejar /map colgado");
    let states = p.count(API + "state");
    await p.advance(16000);
    check(p.count(API + "state") > states, "con /map colgado y el mapa abierto, /state debería seguir pidiéndose");
    // La primera lectura colgada sale con el refresco de los 15 s: aquí ya lleva más de 20 sin contestar.
    await p.advance(8000);
    const status = await p.page.locator("#map-status").innerText();
    check(/No se pudieron actualizar las posiciones/.test(status), "con /map más de 20 s sin contestar, el mapa debería avisar aunque se siga pidiendo; dice «" + status + "»");
    await p.tab("players");
    states = p.count(API + "state");
    await p.page.evaluate(() => document.querySelector("#refresh").click());
    await p.advance(2000);
    check(p.count(API + "state") > states, "con /map colgado, «Actualizar» en Jugadores debería pedir /state en 2 s");
    check(await p.until(() => p.page.evaluate(() => document.querySelector("#refresh").getAttribute("aria-busy") !== "true")), "«Actualizar» no debería quedarse ocupado por un mapa que no contesta");
    await p.close();
  });

  await part("P3", async (check) => {
    let p = await open({ ...phone, answers: base });
    await p.tab("map");
    await p.page.waitForSelector(`#markers [data-marker="flag:${WOLVES.id}"]`);
    const flag = await box(p, `#markers [data-marker="flag:${WOLVES.id}"]`);
    await p.page.touchscreen.tap(flag.x, flag.y);
    await p.page.waitForSelector("#detail[open]");
    await p.page.locator("#detail-close").tap();
    await p.page.waitForFunction(() => !document.querySelector("#detail").open);
    await p.page.waitForTimeout(150);
    check(!(await shown(p, "#map-tip")), "al cerrar con el dedo la ficha abierta desde el mapa se queda puesta la etiqueta #map-tip");
    await p.close();
    p = await open({ answers: base });
    await p.tab("map");
    await p.page.waitForSelector("#markers [data-marker]");
    await p.page.locator("#map-stage").focus();
    let reached = false;
    for (let i = 0; i < 12 && !reached; i++) { await p.page.keyboard.press("Tab"); reached = await p.page.evaluate(() => !!document.activeElement.closest("#markers [data-marker]")); }
    check(reached, "con el tabulador se debería llegar a un marcador");
    check(await p.until(() => shown(p, "#map-tip")), "con el teclado sobre un marcador la etiqueta sí debería verse");
    await p.close();
  });

  await part("P4", async (check) => {
    const p = await open({ answers: { ...base, [API + "state"]: (r) => { const s = withGroups(r); s.health.rcon.ok = false; s.health.online_source = "slplayers"; return s; } } });
    await card(p);
    const says = await fact(p, "En línea");
    check(says === "3", `la ficha del grupo debería decir «En línea 3», como la tabla y sus miembros; dice «${says}»`);
    await p.close();
  });

  await part("P5", async (check) => {
    let gone = false;
    const p = await open({ clock: true, answers: { ...base, [API + "state"]: (r) => { const s = withGroups(r); if (gone) { s.health.groups = { status: "absent" }; s.groups = []; } return s; } } });
    await card(p);
    gone = true;
    await p.advance(17000);
    const state = await p.page.evaluate(() => ({ open: document.querySelector("#detail").open, text: document.querySelector("#detail-overview").textContent }));
    check(!state.open, "si el servidor deja de tener grupos, la ficha del grupo debería cerrarse");
    check(!state.open || !/disuelto/i.test(state.text), "si el servidor deja de tener grupos, la ficha no puede decir «Grupo disuelto»");
    await p.close();
  });

  await part("P6", async (check) => {
    const pack = WOLVES.members.map((m) => m.name);
    const onMap = async (p, from) => {
      check(await p.until(() => shown(p, "#tab-map")), `${from}: «Ver en el mapa» debería abrir el mapa`);
      check(!(await p.page.evaluate(() => !!document.querySelector("dialog[open]"))), `${from}: al ir al mapa no debería quedar ningún diálogo abierto`);
      check(await p.page.locator("#map-side-tab-players").getAttribute("aria-selected") === "true", `${from}: el lateral del mapa debería abrirse en Jugadores`);
      const names = () => p.page.evaluate(() => [...document.querySelectorAll("#map-player-list li")].filter((li) => li.getClientRects().length).map((li) => li.querySelector(".map-player-name").textContent.trim()));
      await p.until(async () => (await names()).length === pack.length);
      const listed = await names();
      check(listed.length === pack.length && pack.every((n) => listed.includes(n)), `${from}: la lista del mapa debería enseñar solo a los del grupo; enseña: ${listed.join(", ") || "nadie"}`);
      const framed = () => p.page.evaluate(() => { const s = document.querySelector("#map-stage").getBoundingClientRect(); const all = [...document.querySelectorAll('#markers [data-marker^="player:uid-"]')].filter((m) => /uid-\d/.test(m.dataset.marker)).map((m) => { const r = m.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, in: r.width > 0 && r.left + r.width / 2 > s.left && r.left + r.width / 2 < s.right && r.top + r.height / 2 > s.top && r.top + r.height / 2 < s.bottom }; }); return { n: all.length, in: all.filter((m) => m.in).length, spread: all.length ? Math.max(...all.map((m) => m.x)) - Math.min(...all.map((m) => m.x)) : 0, width: s.width }; });
      await p.until(async () => { const f = await framed(); return f.in === 5 && f.spread > f.width * 0.25; });
      const f = await framed();
      check(f.in === 5, `${from}: deberían verse en el mapa los 5 del grupo; se ven ${f.in}`);
      check(f.spread > f.width * 0.25, `${from}: el mapa debería encuadrar al grupo; ocupa ${Math.round(f.spread)} de ${Math.round(f.width)} px`);
    };
    let p = await open({ answers: base });
    await card(p);
    if (check(await shown(p, "#detail [data-map-group]"), "la ficha del grupo debería tener el botón «Ver en el mapa» ([data-map-group])")) {
      await p.page.locator("#detail [data-map-group]").first().click();
      await onMap(p, "ficha del grupo");
    }
    await p.close();
    p = await open({ ...phone, answers: base });
    await p.tab("incidents");
    await p.page.waitForSelector("#incidents-body .row-link", { state: "attached" });
    await p.page.locator("#incidents-body .row-link").first().click();
    await p.page.waitForSelector("#incident-detail[open]");
    if (check(await shown(p, "#incident-detail [data-map-group]"), "la alerta de máximo por grupo debería tener el botón «Ver en el mapa» ([data-map-group])")) {
      await p.page.locator("#incident-detail [data-map-group]").first().tap();
      await onMap(p, "alerta, en el móvil");
    }
    await p.close();
    p = await open({ answers: base });
    await p.tab("map");
    await p.page.waitForSelector("#markers [data-marker]");
    await p.page.evaluate(() => document.querySelector("#map-side-tab-players").click());
    await p.page.locator("#map-player-query").fill("lobos");
    await p.page.waitForTimeout(150);
    const found = await p.page.evaluate(() => [...document.querySelectorAll("#map-player-list li")].filter((li) => li.getClientRects().length).length);
    check(found === 5, `buscar «lobos» en el lateral del mapa debería enseñar a los 5 del grupo; enseña ${found}`);
    check(/grupo/i.test(await p.page.locator("#map-player-query").getAttribute("placeholder")), "el buscador del mapa debería decir que también busca por grupo");
    await p.close();
    p = await open({ answers: base, perms: recorded["GET /api/me"].body.perms.filter((x) => x !== "map.view") });
    await card(p);
    check(!(await shown(p, "[data-map-group]")), "sin permiso de mapa no debería salir «Ver en el mapa»");
    await p.close();
  });

  await part("P7", async (check) => {
    const p = await open({ answers: base });
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    await card(p);
    const members = await p.page.evaluate(() => [...document.querySelectorAll("#detail-overview .member-list > li")].map((li) => li.textContent.replace(/\s+/g, " ").trim()));
    const order = members.map((text) => WOLVES.members.findIndex((m) => text.includes(m.name))).map((i) => WOLVES.members[i]?.name).join(", ");
    check(/^Carla, (Ana, Eloy|Eloy, Ana), (Dani <3, Farah|Farah, Dani <3)$/.test(order), `los conectados van primero, con el líder delante; el orden es: ${order}`);
    check(!members.some((text) => /desde el arranque/.test(text)), "«Alta: 0 s desde el arranque» no debería salir");
    const empty = await p.page.evaluate(() => [...document.querySelectorAll("#detail-overview dt")].filter((dt) => /^[—\s]*$/.test(dt.nextElementSibling?.textContent || "")).map((dt) => dt.textContent.trim()));
    check(!empty.length, `la ficha del grupo no debería enseñar datos vacíos: ${empty.join(", ")}`);
    check(!(await shown(p, "#detail-back")), "si la ficha no viene de otra, no hay «Volver»");
    await p.page.locator(`#detail-overview .member-list [data-card="${CARLA}"]`).first().click();
    await p.until(async () => !/Lobos/.test(flat(await p.page.locator("#detail-title").textContent())));
    if (check(await shown(p, "#detail-back"), "al pasar del grupo a un jugador debería salir #detail-back")) {
      check(/Volver a .*Lobos/.test(flat(await p.page.locator("#detail-back").textContent())), `#detail-back debería decir «Volver a» y el nombre; dice «${flat(await p.page.locator("#detail-back").textContent())}»`);
      await p.page.locator("#detail-back").click();
      check(await p.until(async () => /Lobos/.test(await p.page.locator("#detail-title").textContent())), "«Volver» debería enseñar otra vez el grupo");
      check(!(await shown(p, "#detail-back")), "de vuelta en la primera ficha ya no hay a dónde volver");
      check(await p.page.evaluate(() => document.querySelector("#detail").contains(document.activeElement)), "al volver, el foco debería seguir dentro de la ficha");
    }
    await p.close();
  });

  await part("P8", async (check) => {
    const close = copy(world);
    close.players = [];
    close.flags = [{ ...flagSample, group_id: WOLVES.id, name: WOLVES.name, x: 7000, z: 7600 }, { ...flagSample, group_id: grupos.groups[2].id, name: "La Granja", x: 7800, z: 7600 }];
    let p = await open({ ...phone, answers: { ...base, [API + "map"]: () => copy(close) } });
    await p.tab("map");
    await p.page.waitForSelector(`#markers [data-marker="flag:${WOLVES.id}"]`);
    const a = await box(p, `#markers [data-marker="flag:${WOLVES.id}"]`), b = await box(p, `#markers [data-marker="flag:${grupos.groups[2].id}"]`), gap = b.x - a.x;
    if (check(gap > 14 && gap < 21, `la prueba no ha podido juntar las dos banderas (${gap.toFixed(1)} px)`)) {
      const title = async () => { await p.page.waitForSelector("#detail[open]"); const t = flat(await p.page.locator("#detail-title").textContent()); await p.page.locator("#detail-close").tap(); await p.page.waitForFunction(() => !document.querySelector("#detail").open); await p.page.waitForTimeout(200); return t; };
      await p.page.touchscreen.tap(a.x + gap * 0.4, a.y);
      check(/Lobos/.test(await title()), "entre dos marcadores pegados, el toque debería abrir el más cercano al dedo (el de la izquierda)");
      await p.page.touchscreen.tap(a.x + gap * 0.6, a.y);
      check(/Granja/.test(await title()), "entre dos marcadores pegados, el toque debería abrir el más cercano al dedo (el de la derecha)");
      await p.page.touchscreen.tap(a.x - 19, a.y);
      check(/Lobos/.test(await title().catch(() => "")), "un toque a 19 px del centro de un marcador debería abrirlo");
      await p.page.touchscreen.tap(a.x, a.y + 60);
      await p.page.waitForTimeout(300);
      check(!(await shown(p, "#detail")), "un toque en terreno vacío no debería abrir nada");
    }
    await p.close();
    p = await open({ width: 640, height: 360, answers: base });
    await p.tab("map");
    await p.page.waitForSelector("#markers [data-marker]");
    await p.page.evaluate(() => scrollTo(0, 0));
    const bar = await box(p, "#mobile-nav"), zoom = await box(p, "#zoom-out");
    check(bar && zoom && zoom.bottom <= bar.top + 0.5, `con la pantalla a 640×360 los botones de zoom deberían verse enteros sobre la barra; acaban en ${Math.round(zoom?.bottom)} y la barra empieza en ${Math.round(bar?.top)}`);
    await p.close();
  });

  await part("P9", async (check) => {
    let p = await open({ ...phone, answers: base });
    await p.tab("groups");
    await p.page.waitForSelector("#groups-body [data-group]");
    check(/Líder/.test(await p.page.evaluate(() => document.querySelector("#groups-body [data-group] td").innerText)), "en el móvil el nombre del líder debería ir con la palabra «Líder»");
    await p.close();
    const all = grupos[HISTORY], page = (items, next) => ({ ...copy(all), items, next_before: next });
    p = await open({ answers: { ...base, [HISTORY]: ({ url }) => url.searchParams.get("before") ? page(all.items.slice(6), null) : page(all.items.slice(0, 6), all.items[5].id) } });
    await p.tab("groups");
    await p.page.waitForSelector("#groups-history [data-event-id]");
    const kinds = () => p.page.evaluate(() => [...new Set([...document.querySelectorAll("#groups-history [data-event-id]")].filter((el) => el.getClientRects().length).map((el) => el.dataset.kind))].sort().join(","));
    if (check(await shown(p, "#groups-history .group-kind"), "el historial de grupos debería tener el filtro .group-kind")) {
      await p.page.locator("#groups-history .group-kind").selectOption("members");
      await p.page.waitForTimeout(100);
      check(await kinds() === "joined,leader,left", `con «Miembros» solo salen entradas, salidas y cambios de líder; salen: ${await kinds()}`);
      await p.page.locator("#groups-history .group-kind").selectOption("flag");
      await p.page.waitForTimeout(100);
      check(await kinds() === "created,dissolved", `con «Bandera» solo sale lo de la bandera; salen: ${await kinds()}`);
      await p.page.locator("#groups-history .group-kind").selectOption("");
    }
    await p.page.locator("#group-query").fill("subieron la bandera de nadie");
    await p.page.waitForTimeout(100);
    let note = flat(await p.page.locator("#groups-history").innerText());
    check(/Ver más cambios/.test(note.replace(/Ver más cambios$/, "")) && /cargado/i.test(note), `sin coincidencias y con más páginas debería decir que solo ha buscado en lo cargado y nombrar «Ver más cambios»; dice: ${note.slice(0, 260)}`);
    await p.close();
  });

  await part("P10", async (check) => {
    const all = grupos[HISTORY], first = all.items.filter((i) => i.kind === "first_seen");
    const answers = (next) => ({ ...base, [HISTORY]: ({ url }) => url.searchParams.get("before") ? HANG : { ...copy(all), items: first.slice(0, 3), next_before: next } });
    let p = await open({ answers: answers(4) });
    await p.tab("groups");
    await p.page.waitForSelector("#groups-history summary");
    let text = flat(await p.page.locator("#groups-history summary").first().textContent());
    check(/al menos 3 grupos/i.test(text), `con más páginas por cargar debería decir «al menos 3 grupos»; dice «${text}»`);
    await p.close();
    p = await open({ answers: answers(null) });
    await p.tab("groups");
    await p.page.waitForSelector("#groups-history summary");
    text = flat(await p.page.locator("#groups-history summary").first().textContent());
    check(/había 3 grupos/i.test(text) && !/al menos/i.test(text), `con todo cargado debería decir «había 3 grupos»; dice «${text}»`);
    await p.close();
  });

  await part("P11", async (check) => {
    const event = (id, person, from) => ({ id, at: "2026-12-21T10:00:00Z", not_before: null, kind: "leader", group_id: WOLVES.id, group_name: PACK, ...person, data: { from } });
    const nobody = { steam64: "", name: "" };
    const p = await open({ answers: { ...base, [HISTORY]: () => ({ server_id: "nexo-1", started_at: "2026-12-18T09:00:00Z", next_before: null, items: [
      event(3, { steam64: ANA, name: "Ana" }, nobody), event(2, nobody, { steam64: ANA, name: "Ana" }), event(1, { steam64: ANA, name: "Ana" }, { steam64: CARLA, name: "Carla" })] }) } });
    await p.tab("groups");
    await p.page.waitForSelector("#groups-history [data-event-id]");
    const says = await p.page.evaluate(() => Object.fromEntries([...document.querySelectorAll("#groups-history [data-event-id]")].map((el) => [el.dataset.eventId, el.querySelector("p").textContent.replace(/\s+/g, " ").trim()])));
    check(/Ana es ahora líder/.test(says[3]) && !/en lugar de|Sin nombre/.test(says[3]), `sin líder previo no debería decir «en lugar de»; dice «${says[3]}»`);
    check(/sin líder/i.test(says[2]) && /Ana/.test(says[2]) && !/Sin nombre/.test(says[2]), `si el grupo se queda sin líder debería decirlo y nombrar a Ana; dice «${says[2]}»`);
    check(/Ana es ahora líder.*en lugar de Carla/.test(says[1]), `con los dos, como hasta ahora; dice «${says[1]}»`);
    await p.close();
  });

  await part("P12", async (check) => {
    const p = await open({ answers: base });
    await p.tab("groups");
    await p.page.waitForSelector("#groups-body [data-group]");
    const count = async () => flat(await p.page.locator("#groups-count").textContent());
    check(await count() === "5", `sin buscar, el contador debería decir «5»; dice «${await count()}»`);
    await p.page.locator("#group-query").fill("lobos");
    check(await p.until(async () => await count() === "1 de 5"), `buscando «lobos» debería decir «1 de 5»; dice «${await count()}»`);
    await p.close();
  });

  await part("P13", async (check) => {
    for (const live of [undefined, null]) {
      const p = await open({ answers: { ...base, [API + "state"]: (r) => { const s = withGroups(r); for (const x of s.players) { if (live === undefined) delete x.live_position; else x.live_position = live; } return s; } } });
      await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
      await p.page.evaluate(() => document.querySelector("#players-body .row-link").click());
      await p.page.waitForSelector("#detail[open]");
      const text = flat(await p.page.locator("#detail-overview").innerText());
      check(/Posición del último evento/i.test(text), `sin posición en vivo (${live}) la ficha debería decir «Posición del último evento»`);
      await p.close();
    }
  });

  await part("P15", async (check) => {
    // Con posición en vivo la segunda columna se ensancha y la del Steam64 se queda corta.
    const live = (r) => { const s = withGroups(r); for (const x of s.players) x.live_position = [4500, 6200, 120]; return s; };
    const p = await open({ width: 360, height: 800, touch: true, answers: { ...base, [API + "state"]: live } });
    await p.page.waitForSelector("#players-body .steam-id", { state: "attached" });
    // Los renglones del número en sí: el enlace que lo envuelve es más alto y empieza en otro sitio.
    const cut = await p.page.evaluate(() => [...document.querySelectorAll("#players-body .steam-id")].filter((el) => el.getClientRects().length).filter((el) => {
      const line = document.createRange();
      line.selectNodeContents(document.createTreeWalker(el, NodeFilter.SHOW_TEXT).nextNode());
      return line.getClientRects().length > 1;
    }).length);
    check(cut === 0, `a 360 px hay ${cut} Steam64 partidos en dos líneas`);
    await p.close();
  });

  await part("P16", async (check) => {
    const p = await open({ width: 768, height: 1024, touch: true, answers: base });
    await p.page.waitForSelector("#players-body tr", { state: "attached" });
    const tops = await p.page.evaluate(() => [...document.querySelectorAll("#players-body tr")].slice(0, 2).map((tr) => { const r = tr.getBoundingClientRect(), c = tr.querySelector("td").getBoundingClientRect(); return { top: r.top, left: r.left, cell: c.top, line: parseFloat(getComputedStyle(tr).borderTopWidth) }; }));
    if (tops.length === 2 && Math.abs(tops[0].top - tops[1].top) < 10) check(Math.abs(tops[0].cell - tops[1].cell) <= 0.6 && tops[0].line === tops[1].line, `en la tableta las dos primeras tarjetas deberían empezar igual: ${JSON.stringify(tops)}`);
    await p.close();
  });

  await part("P18", async (check) => {
    const p = await open({ answers: base });
    await p.tab("groups");
    await p.page.waitForSelector("#groups-history [data-event-id]");
    const jumps = await p.page.evaluate(() => { const out = []; let last = 1; for (const h of document.querySelectorAll("#tab-groups h1, #tab-groups h2, #tab-groups h3, #tab-groups h4")) { if (!h.getClientRects().length) continue; const level = Number(h.tagName[1]); if (level > last + 1) out.push(h.tagName + " " + h.textContent.trim().slice(0, 30)); last = level; } return out; });
    check(!jumps.length, `los títulos de Grupos saltan de nivel: ${jumps.join(" · ")}`);
    const cell = flat(await p.page.locator(`#groups-body tr[data-group="${WOLVES.id}"]`).innerText());
    const [x, y, z] = [cell.search(/4\.?500/), cell.search(/8\.?200/), cell.search(/\b300\b/)];
    check(x >= 0 && y > x && (z < 0 || z > y), `la bandera debería ir en el orden X, Z, altura, como en Jugadores; dice «${cell.slice(-60)}»`);
    await p.close();
  });

  // --- Lo mismo a varios anchos: nada se desborda, y lo que cambia con el tamaño. ---
  async function ready(width, height, overrides = {}) {
    const p = await open({ width, height, touch: width <= 850, answers: { ...base, ...overrides } });
    await p.page.waitForSelector("#players-body [data-card]");
    await p.page.evaluate(() => document.fonts.ready);
    return p;
  }
  async function groupCard(p) {
    await card(p);
    await p.page.waitForSelector("#group-history [data-event-id]");
  }
  const light = p => p.page.evaluate(() => document.querySelector('.theme-switch [value="light"]').click());
  const fits = p => p.page.evaluate(() => [...document.querySelectorAll("html, dialog[open], .view:not([hidden])")]
    .every(node => node.scrollWidth <= node.clientWidth + 1));

  await part("P1 · respuesta tardía", async (check) => {
    const p = await ready(1440, 960);
    await p.tab("map");
    await p.page.waitForSelector("#markers .player");
    // Simula un transporte que entrega la respuesta incluso después de abortar.
    await p.page.evaluate(() => {
      const fetchPage = window.fetch, stringify = JSON.stringify;
      window.pending = {};
      window.serialized = { state: 0, map: 0 };
      JSON.stringify = function (data, ...rest) {
        if (data?.players && data?.groups) serialized.state++;
        if (data?.players && data?.flags) serialized.map++;
        return stringify(data, ...rest);
      };
      window.fetch = (url, opts) => {
        const key = url.split("/").pop();
        if (!["state", "map"].includes(key) || pending[key]) return fetchPage(url, opts);
        return new Promise(resolve => {
          pending[key] = { signal: opts.signal, release: () => resolve(new Response("{}", { status: 403 })) };
        });
      };
      document.querySelector("#refresh").click();
    });
    await p.page.waitForFunction(() => pending.state && pending.map);
    await p.page.locator("#refresh").click();
    await p.page.waitForFunction(() => !document.querySelector("#tab-map[aria-busy], #refresh[aria-busy]"));
    const measured = await p.page.evaluate(() => {
      for (const read of Object.values(pending)) read.release();
      return { aborted: Object.values(pending).every(read => read.signal.aborted), ...serialized };
    });
    check(measured.aborted && measured.state === 1 && measured.map === 1, "cancelación y serializaciones " + JSON.stringify(measured));
    await p.page.waitForTimeout(100);
    check(await p.page.locator("#state-error").isHidden() && await p.page.locator("#map-status").isHidden() &&
      await p.page.locator("#markers .player").count() === world.players.length, "el 403 tardío sustituyó la respuesta más reciente");
    await p.close();
  });
  await part("P2 · una lectura del mapa cada vez", async (check) => {
    const p = await open({ clock: true, answers: { ...base, [API + "map"]: HANG } });
    await p.page.waitForSelector("#players-body [data-card]");
    await p.page.evaluate(() => {
      const original = window.fetch;
      window.reads = { active: 0, peak: 0, aborted: 0 };
      window.fetch = (path, opts) => {
        if (!path.endsWith("/map")) return original(path, opts);
        reads.peak = Math.max(reads.peak, ++reads.active);
        opts.signal.addEventListener("abort", () => reads.aborted++, { once: true });
        return original(path, opts).finally(() => reads.active--);
      };
    });
    await p.tab("map");
    await p.advance(17000);
    check(p.count(API + "map") === 2, "falta la nueva lectura del mapa");
    await p.tab("players");
    const result = await p.page.evaluate(() => window.reads);
    check(result.peak === 1 && result.active === 0 && result.aborted === 2, "cancelación o solape del mapa " + JSON.stringify(result));
    await p.close();
  });
  await part("P2 · plazo de la lectura", async (check) => {
    // Sin un reemplazo a los 15 s, el plazo de la propia lectura sigue vigente.
    const p = await open({ clock: true, answers: { ...base, [API + "map"]: HANG,
      "GET /api/me": ({ n, recorded }) => n === 1 ? recorded : HANG } });
    await p.page.waitForSelector("#players-body [data-card]");
    await p.tab("map");
    await p.until(() => p.count(API + "map") === 1);
    await p.advance(19000);
    check(await p.page.locator("#tab-map").getAttribute("aria-busy") === "true", "se cortó antes de tiempo");
    await p.advance(2000);
    check(!await p.page.locator("#tab-map").getAttribute("aria-busy") &&
      /tardó demasiado/.test(await p.page.locator("#map-status").innerText()), "el mapa perdió el límite de 20 s");
    await p.close();
  });
  await part("P6 · una bandera sin nadie", async (check) => {
    const p = await ready(390, 844, { [API + "map"]: { ...copy(world), players: [] } });
    await p.tab("map");
    await p.page.waitForSelector(".marker.flag");
    await p.page.evaluate(() => document.querySelector('[data-layer="flags"]').click());
    await groupCard(p);
    await p.page.locator("#detail [data-map-group]").tap();
    await p.page.waitForFunction(() => {
      const flag = document.querySelector(".marker.flag").getBoundingClientRect();
      const stage = document.querySelector("#map-stage").getBoundingClientRect();
      return flag.width && Math.abs(flag.left + flag.width / 2 - stage.left - stage.width / 2) < 2 &&
        Math.abs(flag.top + flag.height / 2 - stage.top - stage.height / 2) < 2;
    });
    check(await p.page.locator("#map-player-query").inputValue() === WOLVES.name, "el buscador pierde el grupo sin posiciones");
    await p.close();
  });
  for (const [width, height] of [[360, 800], [768, 1024], [1440, 960], [640, 360]]) {
    await part("Ancho " + width, async (check) => {
      const p = await ready(width, height), { page } = p;
      const shot = async name => {
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
        check(await fits(p), "desborda " + name);
        await p.shot(width + "-" + name);
      };
      check(!/cada\s+\d/i.test(await page.locator("#poll-label").textContent()), "intervalo fijo en el pie");
      if (width <= 850) {
        const status = await page.locator("#server-toggle").evaluate(el => ({
          edge: parseFloat(getComputedStyle(el).borderTopWidth), arrow: el.querySelector("[data-icon]").getBoundingClientRect().width
        }));
        check(status.edge && status.arrow, "falta el borde o la flecha");
        check((await page.locator("#server-select").boundingBox()).width <= 250, "selector demasiado ancho");
      }
      if (width !== 640) await shot("cabecera");
      if (width === 360) {
        await groupCard(p);
        const expires = page.locator("#detail-overview .facts time[datetime][title]");
        check(Date.parse(await expires.getAttribute("datetime")) === WOLVES.flag_expires_at * 1000, "caducidad de la bandera incorrecta");
        await shot("grupo");
        await page.locator("#group-history .group-kind").selectOption("flag");
        const kinds = await page.locator("#group-history [data-kind]").evaluateAll(rows => rows.map(row => row.dataset.kind));
        check(kinds.length && kinds.every(k => ["created", "dissolved", "flag_raised", "flag_lowered", "tier"].includes(k)), "filtro de la ficha " + kinds);
        const member = page.locator('#detail .member-list [data-card="' + ANA + '"]');
        await member.tap();
        await page.waitForSelector("#detail-back");
        await shot("volver");
        await page.locator("#detail-back").press("Enter");
        check(await member.evaluate(el => el === document.activeElement), "no devuelve el foco al miembro");
        check(await page.locator("#group-history .group-kind").inputValue() === "flag", "se pierde el filtro al volver");
        await page.locator("#detail-close").tap();
        await light(p);
        await page.evaluate(() => scrollTo(0, 0));
        await shot("grupos-claro");
      }
      if (width === 768) {
        await p.tab("groups");
        await page.locator("#groups-history .group-kind").selectOption("members");
        await page.waitForSelector("#groups-history [data-event-id]");
        await page.locator("#groups-history").evaluate(node => node.scrollIntoView({ block: "start" }));
        await shot("historial-filtrado");
        await light(p);
        await shot("historial-filtrado-claro");
      }
      if (width === 1440) {
        await groupCard(p);
        await page.locator("#detail [data-map-group]").click();
        await page.waitForSelector("#markers .player");
        await shot("mapa-grupo");
        await light(p);
        await shot("mapa-grupo-claro");
      }
      if (width === 640) {
        const tab = page.locator('#mobile-nav [data-view="map"]');
        await tab.tap();
        await page.waitForSelector("#markers .player");
        const outline = () => page.locator("#tab-map h1").evaluate(h => getComputedStyle(h).outlineStyle);
        check(await outline() === "none", "recuadro al tocar");
        await shot("horizontal");
        await page.locator('#mobile-nav [data-view="players"]').click();
        await tab.click();
        check(await outline() === "none", "recuadro con ratón");
        await page.locator('#mobile-nav [data-view="players"]').press("Enter");
        await tab.press("Enter");
        check(await outline() !== "none", "foco invisible con teclado");
      }
      await p.close();
    });
  }
});
