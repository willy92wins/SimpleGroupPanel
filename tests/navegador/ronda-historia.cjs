// Segunda vuelta del modo historia (contrato, parte 6: P19 a P31). Lo que es solo de aspecto se mira en capturas.
"use strict";
const { bench, copy, DOWN, deferred, ANA } = require("./banco.cjs");
const real = require("./historia-completa.json");
const grupos = require("./grupos-ejemplo.json");
const API = "GET /api/servers/nexo-1/", MAP = API + "map", STATE = API + "state", ROUTE = API + "players/" + ANA + "/history";
const NOW = Date.parse("2026-12-22T10:00:00Z") / 1000, T0 = NOW - 7200; // T0 son las 09:00 en Madrid.
const flat = (text) => String(text ?? "").replace(/\s+/g, " ").trim();
const ev = (t, text, extra = {}) => ({ t, kind: "emote", category: "interaction", role: "self", important: false, text, pos: null, ...extra });
const connect = (t, pos = null) => ev(t, "se conectó", { kind: "connected", category: "connection", important: true, pos });
const leave = (t, pos = null) => ev(t, "se desconectó", { kind: "disconnected", category: "disconnection", important: true, pos });
const faint = (t, pos = null) => ev(t, "quedó inconsciente", { kind: "unconscious", important: true, pos });
const killed = (t, pos = null) => ev(t, "asesinado por Berto", { kind: "killed", category: "death", important: true, pos });
const kills = (t, pos = null, text = "mató al jugador \"Eva\"") => ev(t, text, { kind: "killed", category: "death", role: "killer", important: true, pos });
const session = (start, end, extra = {}) => ({ start, end, start_known: true, end_known: end != null, kills: 0, deaths: 0, ...extra });
// n + 1 puntos [t, x, z] en línea recta de a hasta b.
const line = (a, b, n) => Array.from({ length: n + 1 }, (_, i) => a.map((v, k) => Math.round(v + (b[k] - v) * i / n)));
// La ruta del central: la ventana pedida, o la última sesión. `sessions` va de la más nueva a la más vieja.
const central = ({ sessions, track = [], events = [], ...over }) => ({ url }) => {
  const q = (k) => url.searchParams.has(k) ? Number(url.searchParams.get(k)) : null, last = sessions[0], all = q("since") === null;
  const since = all ? last.start : q("since"), until = (all ? last.end : q("until")) ?? NOW, inside = (t) => t >= since - 0.5 && t <= until + 0.5;
  return copy({ server_id: "nexo-1", steam64: ANA, name: "Ana", retention_days: 30, since, until, track_since: sessions.at(-1).start, truncated: false, sessions,
    track: track.filter((p) => inside(p[0])), events: events.filter((e) => inside(e.t)), ...over });
};
const recording = ({ url }) => {
  const since = url.searchParams.get("since"), until = url.searchParams.has("until");
  return copy(real[ROUTE + url.search] || real[Object.keys(real).find((k) => k.startsWith(ROUTE) && k.includes("since=" + Math.round(Number(since)) + (until ? "&" : "")) && k.includes("until") === until)] || real[ROUTE]);
};

bench("RONDA HISTORIA", async ({ open, part, recorded }) => {
  const world = copy(recorded[MAP].body), sample = world.players[0], WOLVES = grupos.groups[0];
  world.players = [{ ...sample, uid: "uid-0", steam64: ANA, name: "Ana", online: true, event: "position", age_seconds: 5, x: 5200, z: 6400, group_id: WOLVES.id },
    { ...sample, uid: "uid-1", steam64: null, name: "Vecino", online: true, event: "position", age_seconds: 5, x: 12000, z: 2500, group_id: null }];
  world.flags = [{ ...world.flags[0], group_id: WOLVES.id, name: WOLVES.name, x: 9000, z: 11000 }];
  const withGroups = ({ recorded: r }) => { r.groups = copy(grupos.groups); Object.assign(r.players.find((x) => x.steam64 === ANA), { name: "Ana", dayz_name: "Ana" }); return r; };
  const base = { [STATE]: withGroups, [MAP]: () => copy(world), [API + "group-history"]: () => ({ server_id: "nexo-1", started_at: null, items: [], next_before: null }) };
  const phone = { width: 390, height: 844, touch: true };

  const see = (p, sel) => p.page.evaluate((s) => { const el = document.querySelector(s); return !!el && el.getClientRects().length > 0; }, sel);
  const box = (p, sel) => p.page.evaluate((s) => { const el = document.querySelector(s); if (!el || !el.getClientRects().length) return null; const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: r.width, h: r.height }; }, sel);
  const text = async (p, sel) => flat(await p.page.evaluate((s) => document.querySelector(s)?.textContent, sel));
  const zoom = async (p) => Number((await text(p, "#zoom-level")).replace(/[^\d]/g, ""));
  const chosen = (p) => p.page.evaluate(() => document.querySelector('#history-events [data-event][aria-current="true"]')?.dataset.event ?? null);
  const menu = async (p) => {
    await p.tab("map");
    // Existe unos 10 ms antes de pintarse, y sin pintar nadie puede tocarlo.
    await p.page.waitForSelector('#markers [data-marker="player:uid-0"]:not([hidden])', { state: "attached" });
    await p.page.evaluate(() => document.querySelector('#markers [data-marker="player:uid-0"]').click());
    await p.page.waitForSelector("#player-menu", { state: "visible" });
  };
  const loaded = async (p) => {
    await p.page.waitForFunction(() => !document.querySelector("#history-clock").hidden && document.querySelector("#history-sessions [data-session]"));
    await p.page.waitForTimeout(300);
  };
  const enter = async (p) => { await menu(p); await p.page.locator('#player-menu [data-player-action="history"]').click(); await loaded(p); };
  const pick = async (p, key) => { await p.page.evaluate((k) => document.querySelector(`#history-sessions [data-session="${k}"]`).click(), key); await p.page.waitForTimeout(80); await loaded(p); };
  const moveTo = async (p, t) => {
    await p.page.locator("#history-time").evaluate((el, v) => { el.value = String(v); el.dispatchEvent(new Event("input", { bubbles: true })); }, t);
    await p.page.waitForTimeout(120);
  };
  const cursor = (p) => box(p, "#history-cursor");
  const listed = async (p, i) => { await p.page.locator(`#history-events [data-event="${i}"]`).first().click(); await p.page.waitForTimeout(150); };
  const theme = (p, value) => p.page.evaluate((v) => { const r = document.querySelector(`.theme-switch input[value=${v}]`); r.checked = true; r.dispatchEvent(new Event("change", { bubbles: true })); }, value);

  // Lo que se ve del recorrido en una franja de la pantalla: la misma foto con él y sin él, comparadas píxel a píxel.
  const seen = async (p, zone) => {
    const clip = { x: Math.round(zone.left), y: Math.round(zone.top), width: Math.round(zone.right - zone.left), height: Math.round(zone.bottom - zone.top) };
    const photo = async (route) => {
      await p.page.evaluate((on) => { for (const el of document.querySelector("#map-stage").children) if (el.id !== "terrain") el.style.visibility = on && el.tagName === "CANVAS" ? "" : "hidden"; }, route);
      return (await p.page.screenshot({ clip })).toString("base64");
    };
    const pair = [await photo(false), await photo(true)];
    await p.page.evaluate(() => { for (const el of document.querySelector("#map-stage").children) el.style.visibility = ""; });
    p.lab ??= await p.context.newPage();
    const out = await p.lab.evaluate(async (images) => {
      const [a, b] = await Promise.all(images.map(async (data) => {
        const image = new Image(); image.src = "data:image/png;base64," + data; await image.decode();
        const c = document.createElement("canvas"); c.width = image.width; c.height = image.height;
        const ctx = c.getContext("2d"); ctx.drawImage(image, 0, 0); return ctx.getImageData(0, 0, c.width, c.height);
      }));
      const lin = (v) => (v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
      const lum = ({ data }, i) => 0.2126 * lin(data[i]) + 0.7152 * lin(data[i + 1]) + 0.0722 * lin(data[i + 2]);
      const columns = []; let ink = 0;
      for (let x = 0; x < a.width; x++) {
        let best = 1;
        for (let y = 0; y < a.height; y++) { const i = 4 * (y * a.width + x), p = lum(a, i), q = lum(b, i); best = Math.max(best, (Math.max(p, q) + 0.05) / (Math.min(p, q) + 0.05)); ink += Math.abs(p - q); }
        columns.push(best);
      }
      columns.sort((x, y) => x - y);
      return { contrast: columns[Math.floor(columns.length / 2)], ink };
    }, pair);
    await p.page.bringToFront();
    return out;
  };

  await part("P19", async (check) => {
    const at = (s, x, z) => [T0 + s, x, z];
    // Camina de A a B, muere allí, reaparece en C (a 50 m/s en línea recta), camina a D, un administrador lo lleva a E (166 m/s) y camina a F.
    const A = at(0, 3000, 3000), B = at(600, 6000, 3000), C = at(720, 6000, 9000), D = at(1320, 9000, 9000), E = at(1350, 9000, 4000), F = at(1950, 12000, 4000);
    const story = { sessions: [session(T0, T0 + 2000, { deaths: 1 })], track: [...line(A, B, 10), ...line(C, D, 10), ...line(E, F, 10)],
      events: [ev(T0 + 630, "murió desangrado", { kind: "died", category: "death", important: true, pos: [B[1], B[2]] })] };
    const p = await open({ answers: { ...base, [ROUTE]: central(story) } });
    await enter(p);
    const where = async (t) => { await moveTo(p, t); const c = await cursor(p), s = await box(p, "#history-route"); return { x: c.x - s.left, y: c.y - s.top }; };
    const a = await where(A[0]), f = await where(F[0]), k = (f.x - a.x) / (F[1] - A[1]);
    const place = (x, z) => ({ x: a.x + (x - A[1]) * k, y: a.y - (z - A[2]) * k });
    const ink = (from, to) => { const m = place((from[1] + to[1]) / 2, (from[2] + to[2]) / 2); return p.page.evaluate(({ x, y }) => [...document.querySelectorAll("#map-stage > canvas:not(#terrain)")].some((c) => {
      if (!c.width || !c.getClientRects().length) return false;
      const sx = c.width / c.clientWidth, sy = c.height / c.clientHeight, r = Math.round(9 * sx), px = Math.round(x * sx), py = Math.round(y * sy);
      const d = c.getContext("2d").getImageData(Math.max(0, px - r), Math.max(0, py - r), 2 * r, 2 * r).data; for (let i = 3; i < d.length; i += 4) if (d[i] > 24) return true; return false; }), m); };
    check(await ink(A, B) && await ink(C, D) && await ink(E, F), "los tramos que sí caminó deberían verse");
    check(!(await ink(B, C)), "al morir se corta la línea: no hay camino entre donde murió y donde reapareció");
    check(!(await ink(D, E)), "un salto a más de 100 m/s no es un camino: no debería haber línea");
    const dead = await where(T0 + 690), died = place(B[1], B[2]);
    check(Math.hypot(dead.x - died.x, dead.y - died.y) < 4, "entre morir y reaparecer, el cursor debería quedarse donde murió");
    await p.close();
  });

  await part("P20", async (check) => {
    const card = (p) => p.page.evaluate(() => { const s = (q) => { const el = document.querySelector(q); return !!el && el.getClientRects().length > 0; }; return { menu: s("#player-menu"), title: s("#detail-title"), name: document.querySelector("#detail-title")?.textContent.trim() }; });
    let p = await open({ answers: base });
    await menu(p);
    await p.page.locator('#markers [data-marker^="flag:"]').first().focus();
    await p.page.keyboard.press("Enter");
    await p.until(async () => (await card(p)).title);
    let now = await card(p);
    check(now.title && !now.menu && now.name === WOLVES.name, `con el menú abierto, abrir una bandera con el teclado debería enseñar la ficha del grupo; se ve ${JSON.stringify(now)}`);
    await p.close();
    p = await open({ answers: base });
    await menu(p);
    await p.page.locator("#global-search").focus();
    await p.page.fill("#global-search", "Berto");
    await p.page.waitForSelector('#search-results [role="option"]');
    await p.page.keyboard.press("Enter");
    await p.until(async () => (await card(p)).title);
    now = await card(p);
    check(now.title && !now.menu && now.name === "Berto", `con el menú abierto, abrir un resultado de la búsqueda debería enseñar su ficha; se ve ${JSON.stringify(now)}`);
    await p.close();
  });

  await part("P21", async (check) => {
    const first = session(T0 - 86400, T0 - 82800, { end_known: true }), open1 = session(T0, null);
    const walk = line([T0, 3000, 3000], [T0 + 3000, 9000, 6000], 100), more = line([T0 + 3030, 9000, 6000], [T0 + 3300, 9300, 6300], 9);
    const before = { sessions: [open1, first], track: walk, events: [connect(T0, [3000, 3000]), kills(T0 + 1500, [6000, 4500])] };
    const after = { sessions: [session(T0 + 5000, null), session(T0, T0 + 3300, { kills: 1 }), first], track: [...walk, ...more], events: [...before.events, leave(T0 + 3300, [9300, 6300])] };
    let story = before, late = null, down = false;
    const p = await open({ answers: { ...base, [ROUTE]: (r) => down ? DOWN : late ? late.promise.then(() => central(story)(r)) : central(story)(r) } });
    await enter(p);
    const press = async (wait = true) => {
      const n = p.count(ROUTE);
      await p.page.evaluate(() => document.querySelector("#refresh").click());
      const asked = await p.until(() => p.count(ROUTE) > n);
      if (wait) await p.page.waitForTimeout(500);
      return asked;
    };
    const look = async () => ({ zoom: await zoom(p), at: await cursor(p), event: await p.page.evaluate(() => document.querySelector('#history-events [aria-current="true"]')?.textContent.replace(/\s+/g, " ") ?? "") });
    await listed(p, 1);
    const was = await look();
    story = after;
    check(await press(), "en modo historia, «Actualizar» debería volver a pedir la historia");
    const rows = await p.page.evaluate(() => [...document.querySelectorAll('#history-sessions [data-session]:not([data-session="all"])')].map((b) => ({ on: b.getAttribute("aria-current") === "true", text: b.textContent.replace(/\s+/g, " ") })));
    check(rows.length === 3, `al llegar una sesión nueva, la lista debería tener 3; tiene ${rows.length}`);
    const mine = rows.findIndex((r) => r.on);
    check(mine === 1 && /1 baja/.test(rows[1]?.text) && !/En curso/.test(rows[1]?.text), `debería seguir elegida la misma sesión, ya cerrada y con su baja; sale: ${JSON.stringify(rows)}`);
    let now = await look();
    check(now.zoom === was.zoom && now.at && Math.hypot(now.at.x - was.at.x, now.at.y - was.at.y) < 2 && /Eva/.test(now.event), `«Actualizar» no debería mover la cámara, el cursor ni el evento elegido: ${JSON.stringify({ was, now })}`);
    await moveTo(p, T0 + 2010);
    const value = () => p.page.locator("#history-time").evaluate((el) => el.valueAsNumber);
    await press();
    check(Math.abs(await value() - (T0 + 2010)) < 2, "«Actualizar» no debería mover el cursor de tiempo");
    late = deferred();
    await press(false);
    await p.page.waitForTimeout(250);
    const during = await p.page.evaluate(() => ({ marks: document.querySelectorAll("#history-marks .history-mark").length, route: document.querySelector("#history-route").width > 0 && !document.querySelector("#history-route").hidden, clock: !document.querySelector("#history-clock").hidden }));
    check(during.marks > 0 && during.route && during.clock, `mientras llega lo nuevo se debería seguir viendo lo anterior: ${JSON.stringify(during)}`);
    late.resolve(); late = null;
    await p.page.waitForTimeout(400);
    down = true;
    await press();
    check(await see(p, "#history-clock") && await p.page.locator("#history-marks .history-mark").count() > 0, "si «Actualizar» falla, debería quedarse lo que se veía");
    check(await see(p, "#history-status") && (await text(p, "#history-status")).length > 10, "si «Actualizar» falla, debería avisar en #history-status");
    await p.close();
  });

  await part("P22", async (check) => {
    const story = { sessions: [session(T0, null)], track: line([T0, 3000, 3000], [T0 + 3000, 9000, 6000], 100), events: [connect(T0, [3000, 3000]), kills(T0 + 1500, [6000, 4500])] };
    let p = await open({ answers: { ...base, [MAP]: DOWN, [ROUTE]: central(story) } });
    await p.page.waitForSelector(`#players-body [data-card="${ANA}"]`, { state: "attached" });
    await p.page.evaluate((id) => document.querySelector(`#players-body [data-card="${id}"]`).click(), ANA);
    await p.page.locator('#detail [data-player-action="history"]').first().click();
    await loaded(p);
    const state = () => p.page.evaluate(() => { const c = document.querySelector("#history-route"); let ink = 0; if (c.width) { const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data; for (let i = 3; i < d.length; i += 4) if (d[i]) ink++; } return { ink, marks: document.querySelectorAll("#history-marks .history-mark").length, cursor: !document.querySelector("#history-cursor").hidden, zoom: !document.querySelector("#zoom-in").disabled }; });
    const s = await state();
    check(s.ink > 100 && s.marks === 2 && s.cursor, `con /map caído, la historia debería dibujarse igual: ${JSON.stringify(s)}`);
    if (check(s.zoom, "con /map caído, en la historia se debería poder acercar")) {
      const z = await zoom(p);
      await p.page.locator("#zoom-in").click();
      check(await p.until(async () => await zoom(p) > z), "acercar debería funcionar con /map caído");
    }
    await p.close();
    let down = false;
    p = await open({ clock: true, answers: { ...base, [MAP]: () => down ? DOWN : copy(world), [ROUTE]: central(story) } });
    await p.tab("map");
    await p.advance(300, 50);
    await p.page.evaluate(() => document.querySelector('#markers [data-marker="player:uid-0"]').click());
    await p.page.evaluate(() => document.querySelector('#player-menu [data-player-action="history"]').click());
    await p.page.waitForFunction(() => !document.querySelector("#history-clock").hidden);
    await p.advance(400, 50);
    const terrain = () => p.page.evaluate(() => { const c = document.querySelector("#terrain"), d = c.width ? c.getContext("2d").getImageData(0, 0, c.width, c.height).data : []; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n++; return n; });
    const drawn = await terrain();
    check(drawn > 1000, `la prueba no ha conseguido que se pinte el terreno (${drawn})`);
    down = true;
    await p.advance(75000, 5000);
    check(await terrain() > drawn * 0.5, "si /map lleva un rato fallando, el terreno no debería borrarse en modo historia");
    check(!(await p.page.locator("#zoom-in").isDisabled()), "si /map lleva un rato fallando, se debería poder seguir acercando");
    await p.close();
  });

  await part("P23", async (check) => {
    for (const [name, size] of [["escritorio", { width: 1440, height: 900 }], ["móvil", phone]]) {
      const p = await open({ ...size, answers: { ...base, [ROUTE]: recording } });
      await enter(p);
      for (const key of ["0", "2", "4"]) {
        await pick(p, key);
        const out = await p.page.evaluate(() => { const s = document.querySelector("#map-stage").getBoundingClientRect(); return [...document.querySelectorAll("#history-marks .history-mark")].map((m) => { const r = m.getBoundingClientRect(); return { x: r.left + r.width / 2 - s.left, y: r.top + r.height / 2 - s.top, name: m.getAttribute("aria-label") }; }).filter((m) => m.x < 8 || m.y < 8 || m.x > s.width - 8 || m.y > s.height - 8); });
        check(!out.length, `${name}, sesión ${key}: quedan eventos importantes fuera del mapa: ${JSON.stringify(out)}`);
      }
      await pick(p, "all");
      const wide = await zoom(p), i = await p.page.evaluate(() => [...document.querySelectorAll("#history-marks .history-mark")].at(-1).dataset.event);
      await listed(p, i);
      const near = await zoom(p), stage = await box(p, "#map-stage"), c = await cursor(p);
      check(near <= Math.max(400, wide), `${name}: al elegir un evento con el mapa al ${wide} %, no debería acercarse más del 400 %; queda al ${near} %`);
      check(c && Math.hypot(c.x - stage.x, c.y - stage.y) < 8, `${name}: el evento elegido debería quedar en el centro del mapa`);
      for (let n = 0; n < 12 && await zoom(p) < 700; n++) await p.page.evaluate(() => document.querySelector("#zoom-in").click());
      const close = await zoom(p);
      await listed(p, await p.page.evaluate(() => document.querySelector("#history-events [data-event]").dataset.event));
      check(await zoom(p) === close, `${name}: si ya se estaba más cerca (${close} %), elegir un evento no debería cambiar el zoom; queda al ${await zoom(p)} %`);
      await p.close();
    }
  });

  await part("P24", async (check) => {
    // Quince sesiones, cada una en su franja horizontal del mapa.
    const starts = Array.from({ length: 15 }, (_, i) => T0 - (14 - i) * 7200), many = { sessions: starts.map((s) => session(s, s + 1800)).reverse(), track: starts.flatMap((s, i) => line([s, 2000, 1400 + i * 850], [s + 1800, 12000, 1400 + i * 850], 60)), events: starts.map((s, i) => connect(s, [2000, 1400 + i * 850])) };
    const one = { sessions: [session(T0, T0 + 1200)], track: line([T0, 2000, 7000], [T0 + 1200, 13000, 7000], 40), events: [connect(T0, [2000, 7000]), kills(T0 + 600, [7500, 7000]), leave(T0 + 1200, [13000, 7000])] };
    for (const mode of ["dark", "light"]) {
      const name = mode === "dark" ? "oscuro" : "claro";
      let p = await open({ width: 1440, height: 900, answers: { ...base, [ROUTE]: central(many) } });
      await theme(p, mode);
      await enter(p);
      await pick(p, "all");
      const band = async (i) => { await moveTo(p, starts[i] + 900); const c = await cursor(p); return { left: c.x - 150, right: c.x - 30, top: c.y - 6, bottom: c.y + 6 }; };
      const bands = []; for (const i of [3, 7, 11, 14, 13]) bands.push(await band(i));
      await p.page.waitForTimeout(250);
      for (const [n, i] of [[0, 3], [1, 7], [2, 11], [3, 14]]) { const { contrast } = await seen(p, bands[n]); check(contrast >= 2, `${name}: en «Todas», la sesión ${i} casi no se ve sobre el mapa (contraste ${contrast.toFixed(2)}; mínimo 2)`); }
      const { contrast } = await seen(p, bands[4]);
      check(contrast >= 3, `${name}: el tramo elegido debería destacar sobre el mapa (contraste ${contrast.toFixed(2)}; mínimo 3)`);
      await p.close();
      p = await open({ width: 1440, height: 900, answers: { ...base, [ROUTE]: central(one) } });
      await theme(p, mode);
      await enter(p);
      const sides = async () => { const c = await cursor(p), y = { top: c.y - 7, bottom: c.y + 7 }; return { left: { ...y, left: c.x - 170, right: c.x - 45 }, right: { ...y, left: c.x + 45, right: c.x + 170 } }; };
      const ratio = async (z) => { const l = await seen(p, z.left), r = await seen(p, z.right); return l.ink / Math.max(r.ink, 1e-6); };
      await moveTo(p, T0 + 600);
      const zones = await sides(), moved = await ratio(zones);
      check(moved >= 1.3, `${name}: al mover el tiempo, lo andado debería verse más fuerte que lo que queda (tinta ×${moved.toFixed(2)}; mínimo ×1.3)`);
      await listed(p, 1);
      const picked = await ratio(await sides());
      check(picked >= 1.3, `${name}: al elegir un evento, lo andado debería verse más fuerte que lo que queda (tinta ×${picked.toFixed(2)}; mínimo ×1.3)`);
      await pick(p, "all");
      await pick(p, "0");
      const fresh = await ratio(zones);
      check(fresh > 0.7 && fresh < 1.4, `${name}: recién abierta la sesión, todo el recorrido debería verse igual (tinta ×${fresh.toFixed(2)})`);
      await p.close();
    }
  });

  await part("P25", async (check) => {
    const old = session(T0 - 86400, T0 - 82800);
    const events = [connect(T0, [3000, 3000]), kills(T0 + 600, [4000, 3400]), faint(T0 + 1200, [5000, 3800]), killed(T0 + 1200, [5000, 3800]), ev(T0 + 1800, "emote EmoteThroat", { pos: [6000, 4200] }), leave(T0 + 6000)];
    // Entre T0 + 2400 y T0 + 5400 no hay puntos: un hueco de 50 minutos.
    const story = { sessions: [session(T0, T0 + 6000), old], track: [...line([T0, 3000, 3000], [T0 + 2400, 7000, 4600], 80), ...line([T0 + 5400, 9000, 9000], [T0 + 6000, 10000, 9400], 20)], events: [connect(T0 - 86400, [2000, 2000]), ...events] };
    const p = await open({ answers: { ...base, [ROUTE]: central(story) } });
    await enter(p);
    if (!check(await see(p, "#history-prev") && await see(p, "#history-next"), "deberían existir #history-prev y #history-next")) return p.close();
    const names = await p.page.evaluate(() => ["prev", "next"].map((k) => { const el = document.querySelector("#history-" + k); return (el.getAttribute("aria-label") || el.textContent).trim(); }));
    check(names[0] === "Evento anterior" && names[1] === "Evento siguiente", `los botones deberían llamarse «Evento anterior» y «Evento siguiente»; se llaman ${JSON.stringify(names)}`);
    const off = (k) => p.page.locator("#history-" + k).isDisabled(), go = async (k) => { await p.page.locator("#history-" + k).click(); await p.page.waitForTimeout(90); return chosen(p); };
    check(await off("prev"), "recién abierta la sesión no hay evento anterior");
    const path = []; for (let i = 0; i < 9 && !(await off("next")); i++) path.push(await go("next"));
    check(path.join() === "0,1,2,3,5", `«siguiente» debería pasar por los cinco importantes en orden, también los que coinciden en hora; pasa por ${path.join()}`);
    check(await off("next"), "en el último evento, «siguiente» debería quedar desactivado");
    const back = []; for (let i = 0; i < 9 && !(await off("prev")); i++) back.push(await go("prev"));
    check(back.join() === "3,2,1,0" && await off("prev"), `«anterior» debería deshacer el camino hasta el primero; pasa por ${back.join()}`);
    await moveTo(p, T0 + 900);
    check(await go("next") === "2", "tras mover el tiempo entre dos eventos, «siguiente» debería elegir el de después");
    await moveTo(p, T0 + 900);
    check(await go("prev") === "1", "tras mover el tiempo entre dos eventos, «anterior» debería elegir el de antes");
    if (await p.page.locator("#history-filter").count()) {
      await p.page.locator("#history-filter").selectOption("all");
      await moveTo(p, T0 + 1500);
      check(await go("next") === "4", "con «Todos», «siguiente» debería pasar también por los no importantes");
    }
    const range = p.page.locator("#history-time"), value = () => range.evaluate((el) => el.valueAsNumber);
    for (const [key, step] of [["0", 30], ["all", 300]]) {
      await pick(p, key);
      await moveTo(p, T0 + 600);
      await range.focus();
      const v = await value();
      await p.page.keyboard.press("ArrowRight");
      const w = await value();
      check(Math.abs(w - v - step) < 1.5, `con ${key === "all" ? "«Todas»" : "una sesión"}, la flecha derecha debería avanzar ${step} s; avanza ${(w - v).toFixed(1)}`);
      await p.page.keyboard.press("ArrowLeft"); await p.page.keyboard.press("ArrowLeft");
      check(Math.abs(await value() - (v - step)) < 1.5, `con ${key === "all" ? "«Todas»" : "una sesión"}, la flecha izquierda debería retroceder ${step} s`);
    }
    await pick(p, "0");
    const mark = () => p.page.evaluate(() => { const c = document.querySelector("#history-cursor"), look = (pseudo) => { const s = getComputedStyle(c, pseudo); return [s.borderTopStyle, s.borderTopColor, s.opacity, s.backgroundColor, s.boxShadow, s.outlineStyle, s.filter, s.content].join("|"); }; return { gap: c.classList.contains("is-gap"), look: look() + look("::before") + look("::after") }; });
    await moveTo(p, T0 + 1000);
    const walking = await mark(), says = await text(p, "#history-position");
    check(!walking.gap && /X ?[\d.]+/.test(says) && !/última/i.test(says), `caminando, debería decir las coordenadas; dice «${says}»`);
    await moveTo(p, T0 + 2400 + 1260);
    const lost = await mark(), said = await text(p, "#history-position");
    check(/^Última conocida hace .*21.*X ?7[.]?000.*Z ?4[.]?600/.test(said), `en un hueco debería decir «Última conocida hace 21 min» y las coordenadas; dice «${said}»`);
    check(lost.gap && lost.look !== walking.look, "en un hueco, #history-cursor debería llevar is-gap y verse distinto");
    await p.close();
  });

  await part("P25b", async (check) => {
    // En un servidor de verdad la primera muestra llega unos segundos después de conectarse, y la conexión no trae posición.
    const late = { sessions: [session(T0, T0 + 3600), session(T0 - 86400, T0 - 82800)], events: [connect(T0 - 86400), connect(T0), killed(T0 + 1210, [4300, 3500])],
      track: [...line([T0 - 86396, 2000, 2000], [T0 - 82800, 2600, 2200], 60), ...line([T0 + 4, 3000, 3000], [T0 + 1204, 4300, 3500], 40), ...line([T0 + 1230, 9000, 9000], [T0 + 3600, 9900, 9400], 60)] };
    const p = await open({ answers: { ...base, [ROUTE]: central(late) } });
    await enter(p);
    const look = async () => ({ says: await text(p, "#history-position"), ...await p.page.evaluate(() => { const c = document.querySelector("#history-cursor"); return { hidden: c.hidden, gap: c.classList.contains("is-gap") }; }) });
    const at = (v, x) => new RegExp(`^X ?${x}\\b`).test(v.says) && !v.hidden && !v.gap;
    let now = await look();
    check(at(now, 3000), `recién abierta, debería decir dónde apareció; dice ${JSON.stringify(now)}`);
    await pick(p, "all");
    await moveTo(p, T0);
    now = await look();
    check(at(now, 3000), `con «Todas», al empezar la segunda sesión debería decir dónde apareció, no la posición de la anterior; dice ${JSON.stringify(now)}`);
    await moveTo(p, T0 - 20);
    now = await look();
    check(now.gap && /última conocida/i.test(now.says), `desconectado, la última conocida; dice ${JSON.stringify(now)}`);
    await moveTo(p, T0 + 1215);
    now = await look();
    check(now.gap && /última conocida[\s\S]*X ?4300/i.test(now.says), `recién muerto, sigue donde murió y no donde reaparece; dice ${JSON.stringify(now)}`);
    await p.close();
  });

  await part("P26", async (check) => {
    const at = (n) => [4000 + n * 900, 5000 + n * 600];
    const story = { sessions: [session(T0, T0 + 3600)], track: line([T0, 4000, 5000], [T0 + 3600, 9000, 8300], 120), events: [connect(T0, at(0)), ev(T0 + 300, "entró en el grupo", { kind: "joined", category: "group", important: true }),
      ev(T0 + 600, "golpeado por Berto", { kind: "hit", category: "hit", pos: at(1) }), faint(T0 + 900, at(2)), kills(T0 + 1200, at(3)), ev(T0 + 1500, "emote EmoteThroat", { pos: at(4) }), leave(T0 + 3600, at(5))] };
    let p = await open({ answers: { ...base, [ROUTE]: central(story) } });
    await enter(p);
    if (!check(await p.page.locator("select#history-filter").count() === 1, "debería existir el desplegable #history-filter")) { await p.close(); return; }
    const filter = p.page.locator("#history-filter");
    const options = await filter.evaluate((el) => [...el.options].map((o) => o.value + "=" + o.textContent.trim()).join(","));
    check(options === "important=Importantes,combat=Combate,all=Todos" && await filter.inputValue() === "important", `opciones de #history-filter: ${options}; de entrada, ${await filter.inputValue()}`);
    check(await p.page.locator("#history-important").count() === 0, "la casilla #history-important ya no debería estar");
    const shown = () => p.page.evaluate(() => ({ list: [...document.querySelectorAll("#history-events [data-event]")].map((b) => b.dataset.event).join(), marks: [...document.querySelectorAll("#history-marks .history-mark")].map((b) => b.dataset.event).sort().join() }));
    const want = async (value, list, marks) => { await filter.selectOption(value); await p.page.waitForTimeout(150); const s = await shown(); check(s.list === list && s.marks === marks, `con «${value}» deberían salir ${list} en la lista y ${marks} en el mapa; salen ${s.list} y ${s.marks}`); };
    await want("important", "0,1,3,4,6", "0,3,4,6");
    await want("combat", "2,3,4", "3,4");
    await want("all", "0,1,2,3,4,5,6", "0,3,4,6");
    await p.close();
    const long = { sessions: [session(T0, T0 + 3600)], track: [], events: Array.from({ length: 250 }, (_, i) => kills(T0 + i * 10, null, "baja número " + i)) };
    p = await open({ answers: { ...base, [ROUTE]: central(long) } });
    await enter(p);
    const page = async () => ({ rows: await p.page.locator("#history-events [data-event]").count(), text: await text(p, "#map-history") });
    let now = await page();
    check(now.rows === 100 && /1 a 100 de 250/.test(now.text), `con 250 eventos deberían salir 100 y decir «1 a 100 de 250»; salen ${now.rows}`);
    await p.page.locator("#map-history button", { hasText: /siguientes/i }).first().click();
    now = await page();
    check(now.rows === 100 && /101 a 200 de 250/.test(now.text), `la segunda página debería decir «101 a 200 de 250»; salen ${now.rows} filas`);
    await p.close();
  });

  await part("P27", async (check) => {
    const D = [8000, 6000];
    const reach = async (p, want, near = Infinity) => {
      const got = new Set();
      for (let n = 0; n < 14 && got.size < want; n++) {
        // Marcas que se pueden pulsar: su icono está encima de todo en su centro y dentro del mapa.
        const free = await p.page.evaluate(({ at, near }) => { const s = document.querySelector("#map-stage").getBoundingClientRect(); return [...document.querySelectorAll("#history-marks .history-mark")].filter((m) => at.includes(m.dataset.event) || m.dataset.cluster).map((m) => { const r = (m.querySelector(".icon") || m).getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2; return { x, y, ok: Math.hypot(x - s.left - s.width / 2, y - s.top - s.height / 2) < near && x > s.left && y > s.top && x < s.right && y < s.bottom && document.elementFromPoint(x, y)?.closest(".history-mark") === m }; }).filter((m) => m.ok); }, { at: p.there, near: near === Infinity ? 1e9 : near });
        if (!free.length) break;
        const m = free[n % free.length];
        await p.page.mouse.click(m.x, m.y);
        await p.page.waitForTimeout(260);
        const id = await chosen(p);
        if (p.there.includes(id)) got.add(id);
      }
      return got;
    };
    const death = { sessions: [session(T0, T0 + 1300, { deaths: 1 })], track: line([T0, 3000, 3000], [T0 + 1200, ...D], 40), events: [connect(T0, [3000, 3000]), faint(T0 + 1170, D), killed(T0 + 1200, D), leave(T0 + 1260, D)] };
    let p = await open({ width: 1440, height: 900, answers: { ...base, [ROUTE]: central(death) } });
    p.there = ["1", "2", "3"];
    await enter(p);
    const seen = await p.page.evaluate(() => [...document.querySelectorAll("#history-marks .history-mark")].filter((m) => Number(m.dataset.event) > 0).map((m) => m.getAttribute("aria-label")));
    check(seen.some((label) => /asesinado por Berto/.test(label)), `la muerte queda tapada por otro evento del mismo punto: ${JSON.stringify(seen)}`);
    await p.page.locator("#history-marks .history-mark", { has: p.page.locator("svg") }).last().click();
    check(await chosen(p) === "2", `la primera pulsación en el grupo debería elegir la muerte (2); elige ${await chosen(p)}`);
    let got = await reach(p, 3);
    check(got.size === 3, `inconsciente, muerte y desconexión en el mismo punto: desde el mapa solo se llega a ${[...got].join() || "ninguno"}`);
    await p.close();
    const crowd = { sessions: [session(T0, T0 + 3600)], track: line([T0, 3000, 3000], [T0 + 3600, ...D], 120), events: Array.from({ length: 70 }, (_, i) => i < 5 ? kills(T0 + i * 40, D, "baja junta " + i) : kills(T0 + i * 40, [2000 + (i % 9) * 1300, 2500 + Math.floor(i / 9) * 1300], "baja suelta " + i)) };
    p = await open({ width: 1440, height: 900, answers: { ...base, [ROUTE]: central(crowd) } });
    p.there = ["0", "1", "2", "3", "4"];
    await enter(p);
    await listed(p, 0);
    got = await reach(p, 4, 70);
    check(got.size >= 4, `con muchas marcas y cinco en el mismo punto, desde el mapa solo se llega a ${[...got].join() || "ninguna"}`);
    await p.close();
    // Con el dedo cuenta el icono que se ve (va por encima del punto), no el punto de la marca de al lado.
    const near = { sessions: [session(T0, T0 + 3600)], track: line([T0, 1000, 1000], [T0 + 3600, 9000, 9000], 60), events: [connect(T0, [5000, 5000]), connect(T0 + 1800, [5000, 6200])] };
    p = await open({ width: 390, height: 844, touch: true, answers: { ...base, [ROUTE]: central(near) } });
    await enter(p);
    await p.page.waitForTimeout(200);
    const icons = await p.page.evaluate(() => [...document.querySelectorAll("#history-marks .history-mark")].map((m) => { const b = m.querySelector(".icon").getBoundingClientRect(); return { event: m.dataset.event, x: b.x + b.width / 2, y: b.y + b.height / 2 }; }));
    const low = icons.find((m) => m.event === "0"), high = icons.find((m) => m.event === "1");
    check(icons.length === 2 && low.y - high.y > 30 && low.y - high.y < 45, `preparación: dos marcas a unos 37 px, y salen ${JSON.stringify(icons)}`);
    await p.page.touchscreen.tap(low.x, low.y);
    await p.page.waitForTimeout(300);
    check(await chosen(p) === "0", `tocar el icono de abajo elige la marca ${await chosen(p)}`);
    await p.close();
    // Y con el ratón: la zona invisible de una marca no tapa el icono de la de al lado. A 37 px, sea cual sea el encuadre.
    const places = () => p.page.evaluate(() => [...document.querySelectorAll("#history-marks .history-mark")].map((m) => { const b = m.querySelector(".icon").getBoundingClientRect(); return { event: m.dataset.event, x: b.x + b.width / 2, y: b.y + b.height / 2 }; }));
    const apart = (list) => { const a = list.find((m) => m.event === "0"), b = list.find((m) => m.event === "1"); return a && b ? a.y - b.y : 0; };
    let metres = 3000;
    for (const last of [false, true]) {
      p = await open({ width: 1440, height: 900, answers: { ...base, [ROUTE]: central({ ...near, events: [connect(T0, [5000, 5000]), connect(T0 + 1800, [5000, 5000 + metres])] }) } });
      await enter(p);
      if (last) break;
      metres *= 37 / apart(await places());
      await p.close();
    }
    for (const [first, then] of [["1", "0"], ["0", "1"]]) {
      let now = await places();
      check(now.length === 2 && apart(now) > 30 && apart(now) < 46, `preparación con ratón: dos marcas juntas, y salen ${JSON.stringify(now)}`);
      await p.page.mouse.click(now.find((m) => m.event === first).x, now.find((m) => m.event === first).y);
      await p.page.waitForTimeout(250);
      check(await chosen(p) === first, `con el ratón, el icono ${first} elige la marca ${await chosen(p)}`);
      now = await places();
      await p.page.mouse.click(now.find((m) => m.event === then).x, now.find((m) => m.event === then).y);
      await p.page.waitForTimeout(250);
      check(await chosen(p) === then, `con el ratón y la marca ${first} elegida, el icono ${then} elige la ${await chosen(p)}`);
      await p.page.keyboard.press("Escape").catch(() => {});
      if (!(await see(p, "#map-history"))) { await enter(p); }
    }
    await p.close();
  });

  await part("P28", async (check) => {
    const story = { sessions: [session(T0, T0 + 6000), session(T0 - 86400, T0 - 82800, { start_known: false })], track: [...line([T0, 5000, 5000], [T0 + 2400, 7000, 6000], 80), ...line([T0 + 5400, 7000, 7000], [T0 + 6000, 7500, 7400], 20)], events: [connect(T0, [5000, 5000]), kills(T0 + 600, [5500, 5250]), leave(T0 + 6000, [7500, 7400])] };
    const p = await open({ answers: { ...base, [ROUTE]: central(story) } });
    await enter(p);
    const labels = await p.page.evaluate(() => [...document.querySelectorAll("#history-marks .history-mark")].map((m) => m.getAttribute("aria-label")));
    check(labels.length === 3 && labels.some((l) => /09:10/.test(l) && /mató al jugador "Eva"/.test(l)), `la etiqueta de cada marca debería llevar hora y texto: ${JSON.stringify(labels)}`);
    const says = () => p.page.locator("#history-time").getAttribute("aria-valuetext");
    await moveTo(p, T0 + 1200);
    let now = await says();
    check(/09:20/.test(now) && /X ?6[.]?000/.test(now), `aria-valuetext debería decir la hora y dónde estaba; dice «${now}»`);
    await moveTo(p, T0 + 3900);
    now = await says();
    check(/última/i.test(now), `en un hueco, aria-valuetext debería decir que es la última posición conocida; dice «${now}»`);
    await p.page.locator("#fit-map").click(); await p.page.waitForTimeout(120);
    const fit = await zoom(p);
    await p.page.locator("#zoom-out").click(); await p.page.locator("#zoom-out").click();
    await p.page.locator("#map-stage").focus();
    await p.page.keyboard.press("Home");
    await p.page.waitForTimeout(150);
    check(fit > 150 && await zoom(p) === fit, `«Inicio» debería encuadrar el recorrido (${fit} %), no el mundo; queda al ${await zoom(p)} %`);
    const names = await p.page.evaluate(() => { const by = (el) => el.getAttribute("aria-label") || (el.getAttribute("aria-labelledby") || "").split(/\s+/).map((id) => document.getElementById(id)?.textContent || "").join(" ") || el.textContent; const all = document.querySelector('#history-sessions [data-session="all"]'), rough = document.querySelector('#history-sessions [data-session="1"]');
      const heard = (el) => { const c = el.cloneNode(true); for (const x of c.querySelectorAll("[aria-hidden=true]")) x.remove(); for (const x of c.querySelectorAll("[aria-label]")) x.textContent = x.getAttribute("aria-label"); return el.getAttribute("aria-label") || c.textContent; };
      return { panel: by(document.querySelector("#map-history")).replace(/\s+/g, " ").trim(), all: heard(all).replace(/\s+/g, " ").trim(), rough: heard(rough).replace(/\s+/g, " ").trim() }; });
    check(names.panel === "Historia de Ana", `#map-history debería llamarse «Historia de Ana»; se llama «${names.panel}»`);
    check(/Todas/.test(names.all) && /2/.test(names.all), `el botón «Todas» debería decir cuántas son; dice «${names.all}»`);
    check(/aprox/i.test(names.rough), `una hora aproximada debería leerse como tal; se lee «${names.rough}»`);
    await p.close();
  });

  await part("P29", async (check) => {
    for (const size of [{ width: 640, height: 360, touch: true }, { width: 720, height: 450 }]) {
      const p = await open({ ...size, answers: { ...base, [ROUTE]: recording } });
      await enter(p);
      const name = `${size.width}×${size.height}`, stage = await box(p, "#map-stage"), clock = await box(p, "#history-clock"), bar = await box(p, "#mobile-nav");
      const clear = await p.page.evaluate(() => { const r = document.querySelector("#map-stage").getBoundingClientRect(); return !!document.elementFromPoint(r.left + r.width / 2, r.top + 3)?.closest("#map-stage"); });
      check(stage && clock && bar && stage.top >= 0 && clear && stage.bottom <= clock.top + 1 && clock.bottom <= bar.top + 0.5, `${name}: el mapa y la línea de tiempo deberían verse enteros a la vez; mapa ${Math.round(stage?.top)}–${Math.round(stage?.bottom)}, línea ${Math.round(clock?.top)}–${Math.round(clock?.bottom)}, barra desde ${Math.round(bar?.top)}`);
      check(stage?.h >= 110, `${name}: el mapa se queda en ${Math.round(stage?.h)} px de alto; hacen falta 110`);
      await p.close();
    }
  });

  await part("P30", async (check) => {
    const story = { sessions: [session(T0, T0 + 3600)], track: line([T0, 4000, 5000], [T0 + 3600, 9000, 8300], 120), events: [connect(T0), kills(T0 + 600, [4460, 8190])] };
    const located = '#event-context [data-player-action="history"]';
    const perms = ["map.view"]; // Ve el mapa, pero no puede abrir fichas.
    let p = await open({ perms, answers: { ...base, [STATE]: ({ recorded: r }) => ({ me: { perms }, health: r.health }), [ROUTE]: central(story) } });
    await p.tab("map");
    await p.page.waitForSelector("#markers [data-marker]", { state: "attached" });
    await p.page.evaluate(() => document.querySelector("#map-side-tab-players").click());
    const row = (name) => p.page.locator("#map-player-list li", { hasText: name }).locator(".map-player");
    await row("Vecino").click();
    check(await see(p, "#event-context") && !(await see(p, located)), "un jugador sin Steam64 no tiene historia: sin botón");
    await row("Ana").click();
    if (check(await see(p, located) && /Ver historia/.test(await text(p, located)), "al localizar a un jugador, #event-context debería llevar «Ver historia»")) {
      await p.page.locator(located).click();
      await loaded(p);
      check(await see(p, "#map-history") && await text(p, "#history-name") === "Ana", "«Ver historia» del aviso debería abrir la historia de Ana");
    }
    await p.close();
    p = await open({ answers: { ...base, [ROUTE]: central(story), [API + "server-events"]: ({ recorded: r }) => { r.events = [{ ...r.events[0], t: T0, steam64: ANA, name: "Ana", pos: [4319, 4915] }]; return r; } } });
    await p.tab("map");
    await p.page.locator("#event-list .event-locate").first().click();
    check(await see(p, located), "al localizar un evento de un jugador con Steam64, #event-context debería llevar «Ver historia»");
    await p.page.locator("#event-dismiss").click();
    await p.page.locator("#fit-map").click();
    await p.page.waitForTimeout(250); // El mapa se recoloca en el siguiente fotograma.
    await enter(p);
    await listed(p, 1);
    if (check(await see(p, "#history-copy") && /Copiar/.test(await p.page.evaluate(() => { const el = document.querySelector("#history-copy"); return el.getAttribute("aria-label") || el.textContent; })), "#history-selection debería llevar #history-copy «Copiar»")) {
      await p.page.evaluate(() => { window.__copied = []; Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { window.__copied.push(t); } } }); });
      await p.page.locator("#history-copy").click();
      await listed(p, 0);
      await p.page.locator("#history-copy").click();
      const [first, second] = await p.page.evaluate(() => window.__copied);
      check(first === '22/12/2026 09:10:00 · Ana · mató al jugador "Eva" · X 4460 · Z 8190', `«Copiar» debería dar fecha, jugador, texto y coordenadas; da «${first}»`);
      check(second === "22/12/2026 09:00:00 · Ana · se conectó", `sin posición, «Copiar» no debería inventarla; da «${second}»`);
    }
    await p.close();
  });

  await part("P31", async (check) => {
    const story = { sessions: [session(T0, T0 + 3600), session(T0 - 86400, T0 - 82800, { start_known: false })], track: line([T0, 4000, 5000], [T0 + 3600, 9000, 8300], 120), events: [connect(T0, [4000, 5000])], truncated: true };
    const p = await open({ answers: { ...base, [ROUTE]: central(story) } });
    await menu(p);
    const usual = await text(p, "#fit-map");
    check(await text(p, "#detail-kind") === "Jugador en el mapa", `el menú debería decir «Jugador en el mapa»; dice «${await text(p, "#detail-kind")}»`);
    await p.page.locator('#player-menu [data-player-action="history"]').click();
    await loaded(p);
    const rows = await p.page.locator("#history-sessions").innerText();
    check(/09:00/.test(rows) && !/\d\d:\d\d:\d\d/.test(rows), `las horas de las sesiones deberían ir sin segundos: ${flat(rows)}`);
    check(/≈ ?hora aproximada/i.test(await text(p, "#history-key")), "#history-key debería explicar «≈ hora aproximada»");
    check(await text(p, "#fit-map") === "Encuadrar recorrido", `en modo historia, #fit-map debería decir «Encuadrar recorrido»; dice «${await text(p, "#fit-map")}»`);
    let note = await text(p, "#history-status");
    check(/Hay demasiados eventos: faltan los más antiguos/.test(note) && !/Elige una sesión/.test(note), `con truncated debería explicar qué falta; dice «${note}»`);
    await pick(p, "all");
    note = await text(p, "#history-status");
    check(/Hay demasiados eventos: faltan los más antiguos/.test(note) && /Elige una sesión/.test(note), `en «Todas» y con truncated, debería explicar qué falta y qué hacer; dice «${note}»`);
    await p.page.locator("#history-exit").click();
    check(await text(p, "#fit-map") === usual, "al salir, #fit-map debería volver a su texto");
    await p.close();
  });
});
