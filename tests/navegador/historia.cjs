// Prueba del contrato «3. Historia de un jugador en el mapa» (CONTRATOS.md): H1 a H9.
// Usa dos historias: una hecha a mano, con puntos a distancias redondas, y la que contestó un central de verdad con una partida de ejemplo.
"use strict";
const { bench, deferred, ANA, BERTO, CARLA, copy } = require("./banco.cjs");

// ---- datos de prueba (forma del contrato y de api.json) -------------------------------
const t = (y, m, d, h = 0, mi = 0) => Date.UTC(y, m - 1, d, h, mi, 0) / 1000;
const NOW = t(2026, 12, 22, 10, 0); // 2026-12-22T10:00:00Z (Europe/Madrid: 11:00)
const GRP = "grp_167104_167104_96732_000001";
const XSS = '<img src=x onerror="window.__xss=1">';
const MAP_KEY = "GET /api/servers/nexo-1/map";
const STATE_KEY = "GET /api/servers/nexo-1/state";
const ROUTE = "GET /api/servers/nexo-1/players/" + ANA + "/history";

// Tres sesiones: la última abierta (end null). La primera es la más nueva.
const S3 = { start: t(2026, 12, 21, 14, 0), end: null, start_known: true, end_known: false, kills: 2, deaths: 1 };
const S2 = { start: t(2026, 12, 20, 18, 0), end: t(2026, 12, 20, 21, 30), start_known: true, end_known: true, kills: 1, deaths: 0 };
const S1 = { start: t(2026, 12, 19, 10, 0), end: t(2026, 12, 19, 11, 0), start_known: false, end_known: true, kills: 3, deaths: 1 };
const SESSIONS = [S3, S2, S1];

// Tramo seguido A→B→C, hueco de 40 minutos y tramo D→E. Puntos a 3.000 m y mundo de 15.360 m.
const A = [3000, 3000], B = [6000, 3000], C = [6000, 6000], D = [9000, 6000], E = [9000, 9000];
const tA = S3.start + 600, tB = S3.start + 1200, tC = S3.start + 1800;
const tD = tC + 2400, tE = tD + 600; // 40 minutos entre C y D
const TRACK3 = [[tA, ...A], [tB, ...B], [tC, ...C], [tD, ...D], [tE, ...E]];
const P1 = [3000, 11000], P2 = [4500, 11000], P3 = [4500, 12500];
const TRACK2 = [[S2.start + 300, ...P1], [S2.start + 600, ...P2], [S2.start + 900, ...P3]];
const Q1 = [2000, 7000], Q2 = [3500, 7000];
const TRACK1 = [[S1.start + 300, ...Q1], [S1.start + 600, ...Q2]];

const ev = (time, text, extra = {}) => ({
  t: time, kind: extra.kind || "action", category: extra.category || "other", role: extra.role || "self",
  important: extra.important === true, text, pos: extra.pos || null, ...extra.more || {},
});
const EVENTS3 = [
  ev(tA, "Llegada a A", { important: true, pos: A }),
  ev(tB, "Llegada a B", { important: true, pos: B }),
  ev(tC, "Llegada a C", { important: true, pos: C }),
  ev(tD, "Llegada a D", { important: true, pos: D }),
  ev(tE, "Llegada a E", { important: true, pos: E }),
  ev(tA + 100, "Objeto sin posición", { category: "item" }),
  ev(tA + 200, "Muerto por Berto", { kind: "death", category: "death", role: "killer", pos: [4500, 3300], more: { other: { steam64: BERTO, name: "Berto" } } }),
  ev(tA + 300, "Golpe de nombre raro", { category: "hit", pos: [5200, 3500], more: { other: { steam64: CARLA, name: XSS } } }),
];
const EVENTS2 = [
  ev(S2.start + 400, "Evento de S2", { important: true, pos: P1 }),
  ev(S2.start + 700, "Rastro de S2 sin posición"),
];
const EVENTS1 = [ev(S1.start + 400, "Evento de S1", { important: true, pos: Q1 })];

const body = (since, until, track, events, extra = {}) => ({
  server_id: "nexo-1", steam64: ANA, name: "Ana", retention_days: 30,
  since, until, track_since: extra.track_since === undefined ? S1.start : extra.track_since,
  truncated: extra.truncated === true, sessions: copy(SESSIONS), track, events,
});
const BODY_S3 = body(S3.start, NOW, TRACK3, EVENTS3);
const BODY_S2 = body(S2.start, S2.end, TRACK2, EVENTS2);
const BODY_S1 = body(S1.start, S1.end, TRACK1, EVENTS1);
const BODY_ALL = body(S1.start, NOW, [...TRACK1, ...TRACK2, ...TRACK3], [...EVENTS1, ...EVENTS2, ...EVENTS3]);

// Mapa: Ana con Steam64, Beto sin Steam64 y la bandera del grupo Nexo.
const MAP = {
  ok: true, world_size: 15360, has_image: false,
  flags: [{ group_id: GRP, name: "Nexo", tier: 3, x: 12913.68, z: 9299.7, members: 1, online_members: null }],
  players: [
    { uid: "uid-ana", steam64: ANA, name: "Ana", x: 4319, z: 4915, event: "disconnected", age_seconds: 1571652.5, online: null, group_id: GRP },
    { uid: "uid-beto", steam64: null, name: "Beto", x: 12953.8, z: 8421.8, event: "disconnected", age_seconds: 1664063.5, online: null, group_id: null },
  ],
};

// Qué ventana pide cada URL de la historia.
function windowKey(url) {
  const since = url.searchParams.get("since"), until = url.searchParams.get("until");
  if (since === null && until === null) return "default";
  const s = Math.round(Number(since)), u = until === null ? null : Math.round(Number(until));
  if (s === S1.start && (u === null || u >= NOW - 2)) return "all";
  if (s === S2.start && u === S2.end) return "s2";
  if (s === S1.start && u === S1.end) return "s1";
  if (s === S3.start && u === null) return "s3";
  return "otra:" + url.search;
}
const WINDOWS = { default: BODY_S3, s3: BODY_S3, s2: BODY_S2, s1: BODY_S1, all: BODY_ALL };
function historyResponder(overrides = {}) {
  return (ctx) => {
    const key = windowKey(ctx.url);
    if (overrides[key]) return overrides[key](ctx);
    if (WINDOWS[key]) return copy(WINDOWS[key]);
    return { status: 400, body: { error: "ventana inesperada: " + ctx.url.search } };
  };
}

// ---- utilidades --------------------------------------------------------------------------
const norm = (s) => String(s || "").replace(/\s+/g, " ").trim();
// Adelanta el reloj falso (los rAF y temporizadores de la página solo corren con esto).
async function tick(p, ms = 80) { await p.page.clock.runFor(ms); await p.page.waitForTimeout(12); }
const pad2 = (n) => String(n).padStart(2, "0");
// Acepta varios formatos de fecha local (dd/mm/aaaa, «21 dic 2026», «21 de diciembre de 2026»).
function hasDate(text, ms) {
  const d = new Date(ms), day = d.getDate(), year = d.getFullYear();
  const month = d.getMonth() + 1;
  const names = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
  const full = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];
  const dmy = new RegExp(`\\b0?${day}[/.-]0?${month}[/.-](?:${year}|\\d{2})\\b`);
  const mname = new RegExp(`\\b0?${day}\\s*(?:de\\s+)?(?:${names[month - 1]}|${full[month - 1]})`, "i");
  return (dmy.test(text) || mname.test(text)) && text.includes(String(year));
}
function hasTime(text, h, m) {
  return text.includes(pad2(h) + ":" + pad2(m)) || text.includes(h + ":" + pad2(m));
}

async function openMap(open, { answers = {}, perms, extraAnswers = {} } = {}) {
  const base = { clock: true, answers: { [MAP_KEY]: MAP, [ROUTE]: historyResponder(answers), ...extraAnswers } };
  if (perms) {
    base.perms = perms;
    // Sin players.view el servidor manda /state recortado (con `me`), no la foto entera.
    if (!perms.includes("players.view")) {
      base.answers[STATE_KEY] = (ctx) => ({ me: { perms }, health: ctx.recorded.health });
    }
  }
  const p = await open(base);
  if (await p.page.locator("#nav-map").count()) await p.tab("map");
  await p.page.waitForSelector(".marker.player", { state: "attached" });
  await tick(p, 120);
  return p;
}

const playerMarker = (p, name) => p.page.locator(`.marker.player[aria-label^="${name} "]`);
async function clickMarker(p, locator) {
  const b = await locator.boundingBox();
  await p.page.mouse.click(b.x + b.width / 2, b.y + b.height / 2);
  await tick(p, 120);
}
async function sessionTexts(p) {
  return (await p.page.locator('#history-sessions button:not([data-session="all"])').allInnerTexts()).map(norm);
}
async function clickSession(p, match) {
  const buttons = p.page.locator('#history-sessions button:not([data-session="all"])');
  const total = await buttons.count();
  for (let i = 0; i < total; i++) {
    const text = norm(await buttons.nth(i).innerText());
    if (match.test(text)) { await buttons.nth(i).click(); await tick(p, 120); return text; }
  }
  return null;
}
// Abre la historia de Ana desde el menú del marcador (con reloj congelado ya en el mapa).
async function enterViaMenu(p) {
  await clickMarker(p, playerMarker(p, "Ana"));
  const hist = p.page.locator('#player-menu [data-player-action="history"]');
  if (!(await hist.count())) return false;
  await hist.click();
  await tick(p, 150);
  return p.page.locator("#map-history").isVisible().catch(() => false);
}
// Espera a que la historia haya pintado datos (sesiones o aviso).
async function waitHistory(p) {
  await p.until(async () => {
    const ok = await p.page.evaluate(() => {
      const panel = document.querySelector("#map-history");
      const status = document.querySelector("#history-status");
      return !!panel && !panel.hidden && (document.querySelectorAll('#history-sessions button:not([data-session="all"])').length > 0 ||
        (!!status && !status.hidden && !/^(Cargando|$)/.test(status.textContent.trim())));
    });
    return ok;
  });
  await tick(p, 120);
}
// Centros de los .history-mark relativos al recuadro del mapa (el lienzo del recorrido).
async function markCenters(p) {
  return p.page.evaluate(() => {
    const canvas = document.querySelector("#history-route") || document.querySelector("#map-stage");
    const rect = canvas ? canvas.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
    const out = {};
    for (const el of document.querySelectorAll(".history-mark")) {
      const r = el.getBoundingClientRect();
      out[(el.getAttribute("aria-label") || el.textContent).trim()] = {
        x: r.left + r.width / 2 - rect.left, y: r.top + r.height / 2 - rect.top,
        w: r.width, h: r.height, visible: r.width > 0 && r.height > 0,
        stageW: rect.width, stageH: rect.height,
      };
    }
    return out;
  });
}
// Centro de #history-cursor relativo al recuadro del mapa (el lienzo del recorrido).
async function cursorPoint(p) {
  return p.page.evaluate(() => {
    const el = document.querySelector("#history-cursor");
    const canvas = document.querySelector("#history-route") || document.querySelector("#map-stage");
    if (!el || !canvas) return null;
    const r = el.getBoundingClientRect(), box = canvas.getBoundingClientRect();
    const shown = !el.hidden && r.width > 0 && r.height > 0 && getComputedStyle(el).display !== "none";
    return { shown, x: r.left + r.width / 2 - box.left, y: r.top + r.height / 2 - box.top };
  });
}
// Busca en el lienzo del recorrido un píxel pintado en un radio de `r` px CSS alrededor de (x, y).
async function sampleRoute(p, x, y, r = 4) {
  return p.page.evaluate(({ x, y, r }) => {
    const c = document.querySelector("#history-route");
    if (!c || !c.width || !c.height || !c.clientWidth) return { ok: false };
    const sx = c.width / c.clientWidth, sy = c.height / c.clientHeight; // devicePixelRatio
    const px = Math.round(x * sx), py = Math.round(y * sy), rr = Math.round(r * Math.max(sx, sy));
    const x0 = Math.max(0, px - rr), y0 = Math.max(0, py - rr);
    const x1 = Math.min(c.width, px + rr + 1), y1 = Math.min(c.height, py + rr + 1);
    if (x1 <= x0 || y1 <= y0) return { ok: true, hit: false, color: null, inCanvas: false };
    const data = c.getContext("2d").getImageData(x0, y0, x1 - x0, y1 - y0).data;
    const w = x1 - x0, h = y1 - y0;
    let hit = false, color = null, nearest = Infinity;
    for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
      const o = (j * w + i) * 4;
      if (data[o + 3] > 24) {
        const d = Math.hypot(x0 + i - px, y0 + j - py);
        hit = true;
        if (d < nearest) { nearest = d; color = [data[o], data[o + 1], data[o + 2], data[o + 3]]; }
      }
    }
    return { ok: true, hit, color, nearest };
  }, { x, y, r });
}
function colorGap(a, b) {
  if (!a || !b) return 0;
  return Math.abs(a[0] - b[0]) + Math.abs(a[1] - b[1]) + Math.abs(a[2] - b[2]);
}
// Punto de la escena que no está encima de ningún .history-mark (para arrastrar el mapa).
function emptyPoint(centers, prefer) {
  const list = Object.values(centers);
  const w = list[0]?.stageW || 0, h = list[0]?.stageH || 0;
  let best = null, bestD = Infinity;
  for (let y = 24; y < h - 16; y += 14) for (let x = 24; x < w - 16; x += 14) {
    if (list.every((m) => Math.abs(x - m.x) > m.w / 2 + 10 || Math.abs(y - m.y) > m.h / 2 + 10)) {
      const d = prefer ? Math.hypot(x - prefer.x, y - prefer.y) : 0;
      if (d < bestD) { bestD = d; best = { x, y }; }
    }
  }
  return best || { x: 10, y: 10 };
}
// Arrastra el mapa en pasos, desde un punto libre de marcas, hasta moverlo (dx, dy) píxeles.
async function dragMap(p, dx, dy) {
  for (let guard = 0; guard < 12 && (Math.abs(dx) > 1 || Math.abs(dy) > 1); guard++) {
    const c = await markCenters(p);
    const sample = Object.values(c)[0];
    const w = sample?.stageW || 400, h = sample?.stageH || 300;
    const sx = Math.max(-150, Math.min(150, dx)), sy = Math.max(-150, Math.min(150, dy));
    const prefer = { x: Math.max(24, Math.min(w - 24, w / 2 - sx)), y: Math.max(24, Math.min(h - 24, h / 2 - sy)) };
    const pt = emptyPoint(c, prefer);
    const stepX = Math.max(-(pt.x - 6), Math.min(w - 6 - pt.x, sx));
    const stepY = Math.max(-(pt.y - 6), Math.min(h - 6 - pt.y, sy));
    if (Math.abs(stepX) < 1 && Math.abs(stepY) < 1) break;
    const box = await p.page.locator("#map-stage").boundingBox();
    await p.page.mouse.move(box.x + pt.x, box.y + pt.y);
    await p.page.mouse.down();
    await p.page.mouse.move(box.x + pt.x + stepX, box.y + pt.y + stepY, { steps: 4 });
    await p.page.mouse.up();
    await tick(p, 90);
    dx -= stepX; dy -= stepY;
  }
}
function findMark(centers, label) {
  const key = Object.keys(centers).find((k) => k.includes(label));
  return key ? centers[key] : null;
}
const dist = (p, q) => Math.hypot(p.x - q.x, p.y - q.y);
const mix = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

// ---- datos de un central de verdad ---------------------------------------------------------
// historia-completa.json trae lo que contestó un central con una partida de ejemplo: cinco sesiones, catorce eventos y 590 puntos.
const real = require("./historia-completa.json");
const routeOf = (steam) => "GET /api/servers/nexo-1/players/" + steam + "/history", IDLE = "76561190000000099"; // Sin ninguna sesión.
const latest = real[ROUTE], oldest = latest.sessions.at(-1), whole = real[ROUTE + "?since=" + oldest.start];
const PLAYER = "#markers .player", HISTORY = '[data-player-action="history"]', SESSION = "#history-sessions button:not([data-session=all])";
const story = (overrides = {}, steam = ANA, name = "Ana") => ({
  [MAP_KEY]: ({ recorded }) => {
    Object.assign(recorded.players[0], { steam64: steam, name, x: 5200, z: 6400 });
    return recorded;
  },
  [ROUTE]: ({ url }) => real[ROUTE + url.search] || latest,
  [routeOf(BERTO)]: real[routeOf(BERTO)],
  [routeOf(IDLE)]: real[routeOf(IDLE)],
  "GET /api/servers/nexo-1/group-history": { items: [], next_before: null },
  ...overrides,
});
const screen = (width) => ({ width, height: width <= 430 ? 844 : 1000, touch: width <= 430 });
async function openStory(open, { width = 1440, answers = story(), perms } = {}) {
  const p = await open({ ...screen(width), answers, perms });
  await p.page.waitForSelector("#nav-map", { state: "attached" });
  await p.tab("map");
  await p.page.waitForSelector(PLAYER);
  await p.frame();
  return p;
}
async function start(p) {
  await p.page.locator(PLAYER).first().click();
  await p.page.locator("#player-menu " + HISTORY).click();
  await p.page.waitForSelector("#map-history");
}
// Ya se ve la ventana que empieza en `since`.
async function ready(p, since = latest.since) {
  await p.page.waitForFunction((t) => document.querySelector("#history-time").min === String(t) && !document.querySelector("#history-clock").hidden, since);
  await p.frame();
}
const text = (p, selector) => p.page.locator(selector).innerText();
const focused = (p, selector) => p.page.evaluate((s) => document.activeElement.matches(s), selector);
const time = (p) => p.page.locator("#history-time").evaluate((r) => r.valueAsNumber);
async function seek(p, value) {
  await p.page.locator("#history-time").evaluate((r, v) => { r.value = v; r.dispatchEvent(new Event("input", { bubbles: true })); }, value);
  await p.frame();
}
const center = async (node) => { const b = await node.boundingBox(); return [b.x + b.width / 2, b.y + b.height / 2]; };
const apart = ([x, y], [a, b]) => Math.hypot(x - a, y - b);
// En el móvil nada se sale de la pantalla, todo lo que se pulsa mide 40 px y el texto, 12.
async function fits(p, check) {
  const faults = await p.page.evaluate(() => {
    const bad = [], root = document.documentElement;
    // En un móvil, innerWidth crece con la página: el ancho de la pantalla lo da clientWidth.
    if (root.scrollWidth > root.clientWidth) bad.push("ancho " + root.scrollWidth + " de " + root.clientWidth);
    for (const n of document.querySelectorAll("#map-history *, #player-menu *, #history-clock *, .history-mark, #history-key")) {
      if (!n.checkVisibility()) continue;
      const r = n.getBoundingClientRect();
      if (n.matches("button, label, select, input[type=range]") && Math.min(r.width, r.height) < 39.9) bad.push(n.outerHTML.slice(0, 60));
      if (parseFloat(getComputedStyle(n).fontSize) < 12 && n.textContent.trim()) bad.push("texto " + n.tagName);
    }
    return bad;
  });
  check(!faults.length, "no cabe o es pequeño en el móvil: " + faults.join(", "));
}

bench("HISTORIA", async ({ open, part, recorded }) => {
  await part("H1", async (check) => {
    const p = await openMap(open);
    try {
      const marker = playerMarker(p, "Ana");
      const box = await marker.boundingBox();
      await p.page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      await tick(p, 120);
      const menu = p.page.locator("#player-menu");
      if (!check(await menu.isVisible().catch(() => false), "al pulsar el jugador Ana en el mapa no aparece #player-menu")) return;
      const text = norm(await menu.innerText());
      check(text.includes("Ana"), `#player-menu debería mostrar el nombre «Ana»; muestra «${text}»`);
      const card = menu.locator('[data-player-action="card"]');
      const hist = menu.locator('[data-player-action="history"]');
      check(await card.isVisible().catch(() => false) && /ver ficha/i.test(norm(await card.innerText().catch(() => ""))),
        "#player-menu debería ofrecer [data-player-action=\"card\"] «Ver ficha»");
      check(await hist.isVisible().catch(() => false) && /ver historia/i.test(norm(await hist.innerText().catch(() => ""))),
        "#player-menu debería ofrecer [data-player-action=\"history\"] «Ver historia»");
      const mb = await menu.boundingBox();
      const gap = mb ? Math.hypot(Math.max(mb.x - (box.x + box.width / 2), 0, box.x + box.width / 2 - (mb.x + mb.width)),
        Math.max(mb.y - (box.y + box.height / 2), 0, box.y + box.height / 2 - (mb.y + mb.height))) : Infinity;
      check(gap <= 120, `#player-menu debería salir junto al marcador; está a ${Math.round(gap)} px`);

      check(await menu.locator("button").count() === 2, "#player-menu solo debería ofrecer la ficha y la historia");
      check(!p.count(ROUTE), "la historia no debería pedirse hasta que se elige");

      // Escape cierra y devuelve el foco al marcador.
      await p.page.keyboard.press("Escape");
      await tick(p, 80);
      check(!(await menu.isVisible().catch(() => false)), "Escape debería cerrar #player-menu");
      const focused = await p.page.evaluate(() => {
        const el = document.activeElement;
        return !!el && el.classList.contains("marker") && (el.getAttribute("aria-label") || "").startsWith("Ana ");
      });
      check(focused, "al cerrar #player-menu con Escape el foco debería volver al marcador de Ana");

      // Pulsar fuera lo cierra.
      await clickMarker(p, marker);
      if (check(await menu.isVisible().catch(() => false), "al volver a pulsar el marcador debería abrirse #player-menu")) {
        const stage = await p.page.locator("#map-stage").boundingBox();
        await p.page.mouse.click(stage.x + 12, stage.y + stage.height - 12);
        await tick(p, 100);
        check(!(await menu.isVisible().catch(() => false)), "al pulsar en otro punto del mapa, #player-menu debería cerrarse");
      }
      await clickMarker(p, marker);
      if (check(await menu.isVisible(), "al volver a pulsar el marcador debería abrirse #player-menu")) {
        await p.page.locator("#tab-map h1").click();
        await tick(p, 100);
        check(!(await menu.isVisible()), "al pulsar fuera del mapa, #player-menu debería cerrarse");
      }

      // Teclado: Intro sobre el marcador abre el menú y Escape lo cierra devolviendo el foco.
      await p.page.evaluate(() => {
        const el = [...document.querySelectorAll(".marker.player")].find((m) => (m.getAttribute("aria-label") || "").startsWith("Ana "));
        el?.focus();
      });
      await p.page.keyboard.press("Enter");
      await tick(p, 120);
      check(await menu.isVisible().catch(() => false), "Intro sobre el marcador (enfocado) debería abrir #player-menu");
      await p.page.keyboard.press("Escape");
      await tick(p, 80);
      check(await p.page.evaluate(() => {
        const el = document.activeElement;
        return !!el && el.classList.contains("marker") && (el.getAttribute("aria-label") || "").startsWith("Ana ");
      }), "tras abrir el menú con Intro y cerrarlo con Escape, el foco debería volver al marcador");

      // Al elegir «Ver ficha» se cierra el menú y sale la ficha.
      await p.page.keyboard.press("Enter");
      await tick(p, 120);
      await menu.locator('[data-player-action="card"]').click();
      await tick(p, 150);
      check(!(await menu.isVisible().catch(() => false)), "al elegir «Ver ficha» debería cerrarse #player-menu");
      check(await p.page.evaluate(() => !!document.querySelector("#detail")?.open), "al elegir «Ver ficha» debería abrirse la ficha (#detail)");
      await p.page.locator("#detail-close").click();
      await tick(p, 100);

      // Al elegir «Ver historia» se cierra el menú y entra el modo historia.
      await clickMarker(p, marker);
      await menu.locator('[data-player-action="history"]').click();
      await tick(p, 150);
      check(!(await menu.isVisible().catch(() => false)), "al elegir «Ver historia» debería cerrarse #player-menu");
      check(await p.page.locator("#map-history").isVisible().catch(() => false), "al elegir «Ver historia» debería abrirse #map-history");

      // Sin Steam64 no hay menú: sale la etiqueta, como hoy.
      await p.page.keyboard.press("Escape");
      await tick(p, 120);
      await clickMarker(p, playerMarker(p, "Beto"));
      check(!(await menu.isVisible().catch(() => false)), "un jugador sin Steam64 no debería abrir #player-menu");
      const tip = p.page.locator("#map-tip");
      check(await tip.isVisible().catch(() => false) && norm(await tip.innerText().catch(() => "")).includes("Beto"),
        "un jugador sin Steam64 debería enseñar su etiqueta (#map-tip) con «Beto»");

      // Las banderas siguen abriendo su grupo directamente.
      await clickMarker(p, p.page.locator(".marker.flag"));
      check(!(await menu.isVisible().catch(() => false)), "al pulsar una bandera no debería salir #player-menu");
      const detailOpen = await p.page.evaluate(() => !!document.querySelector("#detail")?.open);
      const detailText = norm(await p.page.locator("#detail").innerText().catch(() => ""));
      check(detailOpen && /ficha de grupo/i.test(detailText), "al pulsar una bandera debería abrirse su ficha de grupo");
    } finally { await p.close(); }
  });

  await part("H2", async (check) => {
    const p = await open(openMapOpts(open));
    try {
      await p.tab("players");
      await p.page.waitForSelector(`#players-body .row-link[data-card="${ANA}"]`, { state: "attached" });
      await p.page.locator(`#players-body .row-link[data-card="${ANA}"]`).click();
      await tick(p, 150);
      if (!check(await p.page.evaluate(() => !!document.querySelector("#detail")?.open), "al abrir la ficha de Ana no se abrió #detail")) return;
      const button = p.page.locator('#detail [data-player-action="history"]');
      if (!check(await button.isVisible().catch(() => false), "la ficha de Ana (con map.view) debería tener el botón [data-player-action=\"history\"]")) return;
      check(/ver historia/i.test(norm(await button.innerText())), `el botón de la ficha debería decir «Ver historia»; dice «${norm(await button.innerText())}»`);
      await button.click();
      await tick(p, 200);
      check(!(await p.page.evaluate(() => !!document.querySelector("#detail")?.open)), "al pulsar «Ver historia» en la ficha debería cerrarse la ficha");
      check(await p.page.locator("#map-history").isVisible().catch(() => false), "al pulsar «Ver historia» en la ficha debería abrirse el modo historia en el mapa");
      const mapTab = await p.page.evaluate(() => !document.querySelector("#tab-map")?.hidden);
      check(mapTab, "al pulsar «Ver historia» en la ficha debería verse la pestaña del mapa");
      await waitHistory(p);
      const text = norm(await p.page.locator("#map-history").innerText().catch(() => ""));
      check(text.includes("Ana"), `el modo historia debería llevar el nombre del jugador («Ana»); muestra «${text.slice(0, 120)}»`);
    } finally { await p.close(); }

    // Sin map.view la ficha no enseña el botón.
    const q = await open(openMapOpts(open, { perms: ["players.view"] }));
    try {
      await q.tab("players");
      await q.page.waitForSelector(`#players-body .row-link[data-card="${ANA}"]`, { state: "attached" });
      await q.page.locator(`#players-body .row-link[data-card="${ANA}"]`).click();
      await tick(q, 150);
      check(await q.page.evaluate(() => !!document.querySelector("#detail")?.open), "con players.view debería abrirse la ficha de Ana");
      const visible = await q.page.locator('#detail [data-player-action="history"]').evaluateAll((els) => els.filter((e) => e.getClientRects().length).length).catch(() => 0);
      check(visible === 0, "sin map.view la ficha del jugador no debería enseñar el botón «Ver historia»");
      check(!q.count(ROUTE) && !q.count(MAP_KEY), "sin map.view no debería pedirse ni el mapa ni la historia");
    } finally { await q.close(); }
  });

  await part("H2 · solo con permiso de mapa", async (check) => {
    const perms = ["map.view"];
    const p = await openStory(open, { perms, answers: story({ [STATE_KEY]: ({ recorded }) => ({ me: { perms }, health: recorded.health }) }) }), { page } = p;
    check(!await page.locator("#nav-players").count(), "sin players.view no debería haber sección de jugadores");
    await page.locator(PLAYER).first().click();
    const menu = page.locator("#player-menu");
    check((await menu.innerText()).includes("Ana"), `el menú debería decir «Ana»; dice «${norm(await menu.innerText())}»`);
    const offers = await menu.locator("button").evaluateAll((els) => els.filter((e) => e.getClientRects().length).map((e) => e.dataset.playerAction + ": " + e.textContent.trim()));
    check(offers.join() === "history: Ver historia", `sin players.view el menú solo debería ofrecer «Ver historia»; ofrece ${offers.join(", ") || "nada"}`);
    await page.locator("#player-menu " + HISTORY).click();
    await ready(p);
    await page.locator("[data-session=all]").click();
    await ready(p, oldest.start);
    check(!await page.locator("#history-events button.row-link").count(), "sin players.view los eventos no deberían enlazar a fichas");
    const asked = p.calls.filter((c) => /\/(identity|inventory|cftools|incidents)$/.test(c.path)).map((c) => c.path);
    check(!asked.length, "sin players.view no debería pedir " + asked.join(", "));
    await p.close();
  });

  await part("H2 · panel local", async (check) => {
    const p = await open({ answers: {
      "GET /api/servers": { status: 404, body: {} },
      "GET /api/state": recorded[STATE_KEY].body,
      "GET /api/map": recorded[MAP_KEY].body,
      "GET /api/server-events": { events: [] },
      ["GET /api/players/" + ANA + "/card"]: { steam64: ANA, name: "Ana", actions: [], online: true },
    } });
    await p.page.waitForSelector("#players-body .row-link");
    await p.tab("map");
    await p.page.locator(PLAYER).first().click();
    await p.page.waitForSelector("#detail[open]");
    check(await p.page.locator("#player-menu").isHidden() && !await p.page.locator(HISTORY).count(), "sin central no hay historia que ofrecer: al pulsar al jugador se abre su ficha");
    check(!p.calls.some((c) => c.path.endsWith("/history")) && p.count("GET /api/players/" + ANA + "/card") > 0, "en el panel local la ficha se pide a /api/players/…/card, y la historia no se pide");
    await p.close();
  });

  await part("H3", async (check) => {
    const p = await openMap(open);
    try {
      if (!check(await enterViaMenu(p), "pulsar el marcador de Ana y «Ver historia» no abrió #map-history")) return;
      await waitHistory(p);
      const panel = p.page.locator("#map-history");
      if (!check(await p.page.locator('#history-sessions button:not([data-session="all"])').count() === 3, `#history-sessions debería tener un botón por sesión (3); tiene ${await p.page.locator('#history-sessions button:not([data-session="all"])').count()}`)) return;
      const panelText = norm(await panel.innerText());
      check(panelText.includes("Ana"), `#map-history debería llevar el nombre del jugador («Ana»); muestra «${panelText.slice(0, 140)}»`);
      check(await p.page.locator("#history-exit").isVisible().catch(() => false), "#map-history debería tener #history-exit visible para salir");
      // El lateral de eventos y jugadores ya no se ve.
      check(!(await p.page.locator("#map-side-tabs").isVisible().catch(() => false)) &&
        !(await p.page.locator("#map-side-events").isVisible().catch(() => false)) &&
        !(await p.page.locator("#map-side-players").isVisible().catch(() => false)),
        "en modo historia no debería verse el lateral de eventos y jugadores");
      check(await p.page.locator("#map-layers").isHidden(), "en modo historia no deberían verse las capas del mapa");
      check(await p.page.locator("#map-history time").count() > 0 && await p.page.locator("#map-history time:not([datetime][title*='UTC'])").count() === 0,
        "todas las horas de #map-history deberían llevar la UTC en el title");
      // «Todas» arriba.
      const all = p.page.locator('[data-session="all"]');
      check(await all.isVisible().catch(() => false) && /todas/i.test(norm(await all.innerText().catch(() => ""))),
        "debería haber un botón [data-session=\"all\"] «Todas» a la vista");

      const texts = await sessionTexts(p);
      const openText = texts.find((s) => /en curso/i.test(s));
      check(!!openText, `la sesión abierta (end null) debería decir «En curso»; textos: ${texts.join(" | ")}`);
      const older = texts.find((s) => s !== openText);
      // La primera sale elegida (aria-current="true") y es la más nueva.
      const current = await p.page.locator('#history-sessions button:not([data-session="all"])').evaluateAll((els) => els.map((e) => ({ text: (e.innerText || "").replace(/\s+/g, " ").trim(), current: e.getAttribute("aria-current") })));
      check(current[0]?.current === "true" && current.slice(1).every((b) => b.current !== "true"),
        `la primera sesión debería salir elegida con aria-current="true"; hay: ${current.map((b) => b.current).join(", ")}`);
      check(current[0]?.text === openText, "la primera sesión de la lista debería ser la más nueva (la abierta, «En curso»)");

      // Fecha, horas, duración, bajas y muertes en cada botón, y marcas de aproximada.
      const d3 = new Date(S3.start * 1000), d2 = new Date(S2.start * 1000), d1 = new Date(S1.start * 1000);
      if (openText) {
        check(hasDate(openText, S3.start * 1000), `la sesión abierta debería mostrar su fecha (${d3.toLocaleDateString("es-ES")}); muestra «${openText}»`);
        check(hasTime(openText, 15, 0), `la sesión abierta debería mostrar su hora de inicio, 15:00 en Madrid; muestra «${openText}»`);
        check(/\b20 h\b/.test(openText) || /\b20\s*horas?\b/.test(openText), `la sesión abierta dura 20 h; muestra «${openText}»`);
        check(/bajas?/i.test(openText) && /muertes?/i.test(openText), `la sesión abierta debería decir bajas y muertes; muestra «${openText}»`);
        check(/\b2\b/.test(openText) && /\b1\b/.test(openText), `la sesión abierta tiene 2 bajas y 1 muerte; muestra «${openText}»`);
        check(!/aprox|aproximad|~|≈/i.test(openText), `la sesión abierta tiene horas conocidas; no debería marcarlas como aproximadas: «${openText}»`);
      }
      const s2text = texts.find((s) => hasDate(s, S2.start * 1000));
      if (check(!!s2text, `ningún botón de #history-sessions muestra la fecha de la sesión S2 (${d2.toLocaleDateString("es-ES")}); textos: ${texts.join(" | ")}`)) {
        check(hasTime(s2text, 19, 0) && hasTime(s2text, 22, 30), `la sesión S2 debería mostrar de 19:00 a 22:30 (hora local); muestra «${s2text}»`);
        check(/\b3 h 30 min\b/.test(s2text), `la sesión S2 dura 3 h 30 min; muestra «${s2text}»`);
        check(/bajas?/i.test(s2text) && /muertes?/i.test(s2text), `la sesión S2 debería decir bajas y muertes; muestra «${s2text}»`);
        check(!/aprox|aproximad|~|≈/i.test(s2text), `la sesión S2 tiene horas conocidas; no debería marcarlas como aproximadas: «${s2text}»`);
      }
      const s1text = texts.find((s) => hasDate(s, S1.start * 1000));
      if (check(!!s1text, `ningún botón de #history-sessions muestra la fecha de la sesión S1 (${d1.toLocaleDateString("es-ES")}); textos: ${texts.join(" | ")}`)) {
        check(/aprox|aproximad|~|≈/i.test(s1text), `la sesión S1 tiene start_known=false: debería marcar la hora como aproximada; muestra «${s1text}»`);
        check(hasTime(s1text, 11, 0) && hasTime(s1text, 12, 0), `la sesión S1 debería mostrar sus horas (11:00–12:00 local); muestra «${s1text}»`);
      }
      check(older, "debería haber más de una sesión en la lista");
    } finally { await p.close(); }
  });

  await part("H3 · horas aproximadas y recuentos", async (check) => {
    const p = await openStory(open);
    await start(p);
    await ready(p);
    const texts = (await p.page.locator(SESSION).allInnerTexts()).map(norm);
    check(texts.length === latest.sessions.length, `deberían salir las ${latest.sessions.length} sesiones; salen ${texts.length}`);
    check(/–.*≈/.test(texts[1]), `con end_known=false, la hora aproximada es la del final: «${texts[1]}»`);
    check(/^≈/.test(texts[2]), `con start_known=false, la hora aproximada es la del principio: «${texts[2]}»`);
    check(/2 h 30 min · 1 baja · 1 muerte$/.test(texts.at(-1)), `duración y recuentos en singular: «${texts.at(-1)}»`);
    await p.close();
  });

  await part("H4", async (check) => {
    const late = deferred();
    let s2seen = 0;
    const p = await openMap(open, { answers: { s2: () => { s2seen++; return s2seen === 1 ? late.promise : copy(BODY_S2); } } });
    try {
      if (!check(await enterViaMenu(p), "no se abrió #map-history desde el menú de Ana")) return;
      await waitHistory(p);
      const first = historyCalls(p)[0];
      if (check(!!first, "al entrar en la historia no se pidió GET …/history")) {
        check(first.toString() === "", `la primera petición no debería llevar parámetros; lleva «${first.toString()}»`);
      }
      const texts = await sessionTexts(p);
      // S2: su ventana tarda en contestar.
      if (!check(!!(await clickSession(p, /20\/12\/2026/)), `no hay botón de sesión con la fecha 20/12/2026; hay: ${texts.join(" | ")}`)) return;
      const s2call = historyCalls(p).at(-1);
      check(param(s2call, "since") === S2.start && param(s2call, "until") === S2.end,
        `elegir S2 debería pedir since=${S2.start}&until=${S2.end}; pidió «${s2call.toString()}»`);
      // S1 contesta antes.
      if (!check(!!(await clickSession(p, /19\/12\/2026/)), "no hay botón de sesión con la fecha 19/12/2026")) return;
      const s1call = historyCalls(p).at(-1);
      check(param(s1call, "since") === S1.start && param(s1call, "until") === S1.end,
        `elegir S1 debería pedir since=${S1.start}&until=${S1.end}; pidió «${s1call.toString()}»`);
      await p.until(async () => norm(await p.page.locator("#map-history").innerText()).includes("Evento de S1"));
      await tick(p, 120);
      let panelText = norm(await p.page.locator("#map-history").innerText());
      check(panelText.includes("Evento de S1"), "al elegir S1 deberían verse sus eventos («Evento de S1» en #history-events)");
      let marks = await markCenters(p);
      check(!!findMark(marks, "Evento de S1"), "al elegir S1 debería verse su .history-mark («Evento de S1»)");
      check(!findMark(marks, "Llegada a A"), "al elegir S1 no debería verse el recorrido/marcas de S3");

      // La respuesta de S2 llega tarde: sigue mandando S1.
      late.resolve(copy(BODY_S2));
      await p.page.waitForTimeout(80);
      await tick(p, 150);
      panelText = norm(await p.page.locator("#map-history").innerText());
      check(!panelText.includes("Evento de S2") && panelText.includes("Evento de S1"),
        "si la respuesta de S2 llega después de elegir S1, debería seguir viéndose S1");
      marks = await markCenters(p);
      check(!!findMark(marks, "Evento de S1") && !findMark(marks, "Evento de S2"), "tras llegar tarde S2, las marcas deberían seguir siendo las de S1");
      const current = (await p.page.locator("#history-sessions button:not([data-session=all])[aria-current='true']").allInnerTexts()).map(norm);
      check(current.length === 1 && /19\/12\/2026/.test(current[0]), `la sesión elegida debería seguir siendo S1; elegida: ${current.join(" | ") || "ninguna"}`);

      // La sesión abierta, con el teclado: su ventana no lleva final.
      await p.page.locator('#history-sessions [data-session="0"]').press("Enter");
      await p.until(async () => norm(await p.page.locator("#map-history").innerText()).includes("Llegada a A"));
      const openCall = historyCalls(p).at(-1);
      check(param(openCall, "since") === S3.start && param(openCall, "until") === null,
        `elegir la sesión abierta debería pedir since=${S3.start} y ningún until; pidió «${openCall.toString()}»`);

      // «Todas»: desde el principio de la sesión más vieja.
      const all = p.page.locator('[data-session="all"]');
      if (!check(await all.isVisible().catch(() => false), "no se ve el botón «Todas»")) return;
      await all.click();
      await tick(p, 150);
      const allCall = historyCalls(p).at(-1);
      const as = param(allCall, "since"), au = param(allCall, "until");
      check(as === S1.start && (au === null || au >= NOW - 2),
        `«Todas» debería pedir desde el principio de la sesión más vieja (since=${S1.start}); pidió «${allCall.toString()}»`);
      await p.until(async () => (await rangeInfo(p)).minSec === S1.start);
      await tick(p, 120);
      check(await p.page.locator("#history-sessions [aria-current]").count() === 1, "con «Todas» solo debería haber un botón elegido");
      marks = await markCenters(p);
      check(!!findMark(marks, "Llegada a A") && !!findMark(marks, "Evento de S2") && !!findMark(marks, "Evento de S1"),
        "«Todas» debería enseñar los recorridos y eventos de todas las sesiones");
      panelText = norm(await p.page.locator("#map-history").innerText());
      check(panelText.includes("Llegada a E") && panelText.includes("Evento de S2") && panelText.includes("Evento de S1"),
        "«Todas» debería listar los eventos importantes de todas las sesiones");
    } finally { await p.close(); }
  });

  await part("H5", async (check) => {
    const p = await openMap(open);
    try {
      if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
      await waitHistory(p);
      const canvas = p.page.locator("#history-route");
      if (!check((await canvas.count()) === 1 && (await canvas.evaluate((c) => c.width > 0 && c.height > 0)),
        "no hay <canvas id=\"history-route\"> con tamaño en el mapa")) return;
      // El lienzo del recorrido va encima del terreno y debajo de los marcadores.
      const order = await p.page.evaluate(() => {
        const terrain = document.querySelector("#terrain"), route = document.querySelector("#history-route"), markers = document.querySelector("#markers");
        if (!terrain || !route || !markers) return false;
        return !!((terrain.compareDocumentPosition(route) & Node.DOCUMENT_POSITION_FOLLOWING) &&
          (route.compareDocumentPosition(markers) & Node.DOCUMENT_POSITION_FOLLOWING));
      });
      check(order, "#history-route debería estar después de #terrain y antes de #markers (encima del terreno y debajo de los marcadores)");
      let c = await markCenters(p);
      const names = ["Llegada a A", "Llegada a B", "Llegada a C", "Llegada a D", "Llegada a E"];
      const missing = names.filter((n) => !findMark(c, n));
      if (!check(missing.length === 0, `faltan marcas de eventos importantes sobre el mapa: ${missing.join(", ")}`)) return;
      const inView = (m) => m.visible && m.x >= 0 && m.y >= 0 && m.x <= m.stageW && m.y <= m.stageH;
      check(names.every((n) => inView(findMark(c, n))),
        "al elegir la sesión, todos sus puntos (.history-mark) deberían quedar a la vista dentro del mapa");
      let A5 = findMark(c, "Llegada a A"), B5 = findMark(c, "Llegada a B"), C5 = findMark(c, "Llegada a C"), D5 = findMark(c, "Llegada a D"), E5 = findMark(c, "Llegada a E");
      // A mitad de A→B hay trazo (radio 4 px); a mitad de C→D (hueco de 40 min) no.
      let s = await sampleRoute(p, mix(A5, B5).x, mix(A5, B5).y, 4);
      check(s.ok && s.hit, "a mitad de A→B debería haber trazo en #history-route (buscando en un radio de 4 px)");
      s = await sampleRoute(p, mix(C5, D5).x, mix(C5, D5).y, 4);
      check(s.ok && !s.hit, "a mitad de C→D (hueco de 40 minutos) no debería haber trazo en #history-route (radio de 4 px)");
      // Principio y final distinguibles.
      const cA = await sampleRoute(p, A5.x, A5.y, 7), cE = await sampleRoute(p, E5.x, E5.y, 7);
      check(cA.hit && cE.hit && colorGap(cA.color, cE.color) > 60, "el principio y el final del recorrido deberían distinguirse en #history-route");

      // Mover el mapa con ratón.
      const pt = emptyPoint(c);
      const box = await p.page.locator("#map-stage").boundingBox();
      await p.page.mouse.move(box.x + pt.x, box.y + pt.y);
      await p.page.mouse.down();
      await p.page.mouse.move(box.x + pt.x + 30, box.y + pt.y + 20, { steps: 4 });
      await p.page.mouse.up();
      await tick(p, 120);
      const c2 = await markCenters(p);
      const A6 = findMark(c2, "Llegada a A"), B6 = findMark(c2, "Llegada a B");
      check(!!A6 && !!B6 && Math.hypot(A6.x - A5.x, A6.y - A5.y) > 10, "arrastrar el mapa debería mover las marcas (el recorrido sigue al mapa)");
      s = await sampleRoute(p, mix(A6, B6).x, mix(A6, B6).y, 4);
      check(s.hit, "tras mover el mapa, a mitad de A→B debería seguir habiendo trazo");
      s = await sampleRoute(p, mix(findMark(c2, "Llegada a C"), findMark(c2, "Llegada a D")).x, mix(findMark(c2, "Llegada a C"), findMark(c2, "Llegada a D")).y, 4);
      check(!s.hit, "tras mover el mapa, a mitad de C→D debería seguir sin haber trazo");

      // Acercar el mapa con los botones.
      await p.page.locator("#zoom-in").click();
      await tick(p, 150);
      const c3 = await markCenters(p);
      const a3 = findMark(c3, "Llegada a A"), b3 = findMark(c3, "Llegada a B");
      check(!!a3 && !!b3 && dist(a3, b3) > dist(A5, B5) * 1.15,
        `acercar el mapa debería separar las marcas (antes ${Math.round(dist(A5, B5))} px, ahora ${Math.round(dist(a3, b3))} px)`);
      // Acercar puede dejar puntos fuera de la vista: se arrastra hasta centrar cada tramo y se vuelve a mirar.
      const vw = a3.stageW, vh = a3.stageH;
      await dragMap(p, vw / 2 - mix(a3, b3).x, vh / 2 - mix(a3, b3).y);
      let c4 = await markCenters(p);
      let mm = mix(findMark(c4, "Llegada a A"), findMark(c4, "Llegada a B"));
      s = await sampleRoute(p, mm.x, mm.y, 4);
      check(s.ok && s.hit, "tras acercar y mover el mapa, a mitad de A→B debería seguir habiendo trazo");
      await dragMap(p, vw / 2 - mix(findMark(c4, "Llegada a C"), findMark(c4, "Llegada a D")).x,
        vh / 2 - mix(findMark(c4, "Llegada a C"), findMark(c4, "Llegada a D")).y);
      c4 = await markCenters(p);
      mm = mix(findMark(c4, "Llegada a C"), findMark(c4, "Llegada a D"));
      s = await sampleRoute(p, mm.x, mm.y, 4);
      check(s.ok && !s.hit, "tras acercar y mover el mapa, a mitad de C→D debería seguir sin haber trazo");
    } finally { await p.close(); }
  });

  await part("H5 · hueco justo, teclado y escala", async (check) => {
    const t = latest.since; // Entre el primer punto y el segundo hay 30 s; luego, 601 s; luego, 600 s.
    const track = [[t, 3000, 8000], [t + 30, 5000, 8000], [t + 631, 10000, 8000], [t + 1231, 12000, 8000]];
    const events = track.map(([t, x, z], i) => ({ ...latest.events[0], text: "Marca " + i, t, pos: [x, z] }));
    const p = await openStory(open, { answers: story({ [ROUTE]: { ...latest, until: t + 1231, track, events } }) }), { page } = p;
    await start(p);
    await ready(p);
    const marks = page.locator(".history-mark"), at = (i) => center(marks.nth(i));
    // ¿Hay trazo entre cada marca y la siguiente? Se mira la franja que va de una a otra, sin los 30 px de cada marca.
    const ink = async () => JSON.stringify(await page.evaluate(() => {
      const canvas = document.querySelector("#history-route"), r = canvas.getBoundingClientRect(), ctx = canvas.getContext("2d");
      const x = Array.from(document.querySelectorAll(".history-mark"), (b) => b.getBoundingClientRect().left + 20 - r.left);
      return x.slice(1).map((right, i) => ctx.getImageData(Math.round(x[i] + 30), 0, Math.round(right - x[i] - 60), canvas.height).data.some((v) => v));
    }));
    check(await ink() === "[true,false,true]", "debería haber trazo con 30 y con 600 s entre puntos, y no con 601: " + await ink());
    const [first, second, third] = [await at(0), await at(1), await at(2)];
    check(await page.locator("#history-ticks").evaluate((c) => c.getContext("2d").getImageData(0, 0, c.width, c.height).data.some((v) => v)), "faltan las marcas de los eventos en la barra del tiempo");
    await page.locator("#map-stage").press("ArrowLeft");
    await p.frame();
    check(Math.abs((await at(0))[0] - first[0] - 60) < 1 && await ink() === "[true,false,true]", "la flecha izquierda debería mover 60 px el mapa, con sus marcas y su trazo");
    await page.locator("#zoom-in").click();
    await p.frame();
    const ratio = apart(await at(1), await at(2)) / apart(second, third);
    check(Math.abs(ratio - 1.5) < .02, "al acercar, las marcas deberían separarse 1,5 veces: " + ratio);
    await p.close();
  });

  await part("H6", async (check) => {
    { // eventos marcados, filtro y salto a la posición
      const p = await openMap(open);
      try {
        if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
        await waitHistory(p);
        const imp = p.page.locator("select#history-filter");
        if (!check((await imp.count()) === 1, "debería existir el desplegable #history-filter")) return;
        check((await imp.inputValue()) === "important", "#history-filter debería venir en «Importantes» de entrada");
        const listText = async () => norm(await p.page.locator("#history-events").innerText().catch(() => ""));
        let text = await listText();
        check(text.includes("Llegada a A") && text.includes("Llegada a E"), `con «Importantes», #history-events debería listar los eventos importantes; muestra «${text.slice(0, 140)}»`);
        check(!text.includes("Objeto sin posición"), "con «Importantes» no deberían listarse los eventos no importantes");
        await imp.selectOption("all");
        await tick(p, 100);
        text = await listText();
        check(text.includes("Objeto sin posición") && text.includes("Muerto por Berto") && text.includes("Berto"),
          "con «Todos», #history-events debería listar también los no importantes (con su «other»)");
        check(text.includes(XSS), `el nombre malicioso de «other» debería leerse tal cual en #history-events; muestra «${text.slice(0, 220)}»`);
        const xss = await p.page.evaluate(() => ({
          flag: typeof window.__xss === "undefined" ? "no" : "si",
          imgs: document.querySelectorAll("#history-events img, #history-events [onerror]").length,
        }));
        check(xss.flag === "no" && xss.imgs === 0, "el nombre con <img src=x onerror=…> no debería ejecutarse ni crear un <img> en #history-events");
        // Cada evento lleva hora (local en <time datetime title>, UTC en el title) e icono.
        const row = await p.page.evaluate((label) => {
          const list = document.querySelector("#history-events");
          if (!list) return null;
          const all = [...list.querySelectorAll("*")];
          const leaf = all.filter((el) => el.children.length === 0 && (el.textContent || "").includes(label)).pop() ||
            all.find((el) => (el.textContent || "").includes(label));
          if (!leaf) return null;
          const holder = leaf.closest("li, button") || leaf.parentElement;
          const time = holder?.querySelector("time");
          return { icon: !!holder?.querySelector("svg, [data-icon]"), time: time ? { dt: time.getAttribute("datetime"), title: time.getAttribute("title"), text: time.textContent } : null };
        }, "Llegada a B");
        check(row?.icon === true, "los eventos de #history-events deberían llevar su icono");
        if (check(!!row?.time, "los eventos de #history-events deberían llevar su hora en <time datetime title>")) {
          check(Math.abs(Date.parse(row.time.dt) / 1000 - tB) <= 61, `el datetime de «Llegada a B» debería ser ${new Date(tB * 1000).toISOString()}; es ${row.time.dt}`);
          check(hasTime(norm(row.time.text), 15, 20), `la hora de «Llegada a B» debería verse en hora local (15:20); se ve «${norm(row.time.text)}»`);
          check(/14:20/.test(row.time.title || ""), `el title de la hora debería llevar la hora UTC (14:20); lleva «${row.time.title}»`);
        }
        // Pulsar un evento de la lista: su posición a la vista y #history-time a su hora.
        const rowLocator = p.page.locator("#history-events li, #history-events button").filter({ hasText: "Llegada a B" }).last();
        if (!check(await rowLocator.isVisible().catch(() => false), "no se ve el evento «Llegada a B» en #history-events")) return;
        await rowLocator.click();
        await tick(p, 150);
        const range = await rangeInfo(p);
        check(!!range && Math.abs(range.valueSec - tB) <= 1, `al pulsar «Llegada a B», #history-time debería valer su hora (${tB}); vale ${range?.value} (${range?.valueSec})`);
        const c = await markCenters(p);
        const m = findMark(c, "Llegada a B");
        check(!!m && m.visible && m.x >= 0 && m.y >= 0 && m.x <= m.stageW && m.y <= m.stageH, "al pulsar «Llegada a B», su posición debería quedar a la vista en el mapa");
      } finally { await p.close(); }
    }
    { // 2.000 eventos y 40.000 puntos con «Todas»
      const span = NOW - S1.start;
      const hugeTrack = [], hugeEvents = [];
      for (let i = 0; i < 40000; i++) hugeTrack.push([S1.start + 60 + Math.round(i * (span - 120) / 40000), 1000 + (i * 137) % 13000, 1000 + (i * 911) % 13000]);
      for (let i = 1; i <= 2000; i++) {
        const important = i % 100 === 0;
        hugeEvents.push(ev(S1.start + Math.round(i * (span - 60) / 2001), "Evento " + String(i).padStart(4, "0"), {
          important, pos: important ? [1000 + (i * 37) % 13000, 1000 + (i * 53) % 13000] : null,
        }));
      }
      const HUGE = body(S1.start, NOW, hugeTrack, hugeEvents);
      const p = await openMap(open, { answers: { all: () => HUGE } });
      try {
        if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
        await waitHistory(p);
        const t0 = Date.now();
        await p.page.locator('[data-session="all"]').click();
        // Con más de 500 puntos, la ventana se prepara por fotogramas: hay que ir dejándolos pasar.
        await p.until(async () => { await tick(p, 20); return (await rangeInfo(p)).minSec === S1.start; });
        await tick(p, 80);
        await p.page.locator("#history-filter").selectOption("all");
        await tick(p, 80);
        const reach = await p.page.evaluate(() => {
          const list = document.querySelector("#history-events");
          if (!list) return { first: false, last: false };
          // Se llega a todos bajando o, si va por páginas, con su botón de seguir.
          let text = "", pages = 0;
          for (; pages < 400; pages++) {
            list.scrollTop = list.scrollHeight;
            text += list.textContent || "";
            const next = [...document.querySelectorAll("#map-history button")].filter((b) => /siguiente|ver más|más eventos/i.test(b.textContent) && b.getClientRects().length && !b.disabled).pop();
            if (!next || text.includes("Evento 2000")) break;
            next.click();
          }
          return { first: text.includes("Evento 0001"), last: text.includes("Evento 2000"), pages };
        });
        await tick(p, 80);
        check(reach.first && reach.last, `con «Todas» y 2.000 eventos deberían poder alcanzarse todos (¿primero?: ${reach.first}, ¿último?: ${reach.last})`);
        const range = await rangeInfo(p);
        if (!check(!!range && Number.isFinite(range.min) && Number.isFinite(range.max) && range.max > range.min, "con datos debería haber #history-time con su ventana")) return;
        for (let k = 1; k <= 20; k++) {
          const value = Math.round(range.min + (range.max - range.min) * k / 21);
          await p.page.locator("#history-time").evaluate((el, v) => { el.value = String(v); el.dispatchEvent(new Event("input", { bubbles: true })); }, value);
          await p.page.clock.runFor(32);
        }
        await p.page.waitForTimeout(25);
        const elapsed = Date.now() - t0;
        check(elapsed < 5000, `elegir «Todas» con 2.000 eventos y 40.000 puntos y mover el cursor 20 veces tardó ${elapsed} ms; debería ser menos de 5.000 ms`);
      } finally { await p.close(); }
    }
  });

  await part("H6 · marcas juntas, iconos y enlaces", async (check) => {
    const p = await openStory(open, { answers: story({ [ROUTE]: whole }) }), { page } = p;
    await start(p);
    await ready(p, oldest.start);
    const marks = page.locator(".history-mark"), list = page.locator("#history-events"), important = whole.events.filter((e) => e.important);
    const shown = await marks.evaluateAll((nodes) => nodes.reduce((n, m) => n + Number(m.dataset.cluster || 1), 0));
    check(shown === important.filter((e) => e.pos).length, `entre todas las marcas, contando las que van juntas, deberían estar los eventos importantes con posición; están ${shown}`);
    check((await marks.nth(1).getAttribute("aria-label")).endsWith(important[1].text), "la marca debería llevar el texto de su evento");
    const icons = await list.locator(".history-event svg").evaluateAll((all) => new Set(all.map((i) => i.innerHTML)).size);
    check(icons >= 7, `cada clase de evento debería tener su icono; hay ${icons} distintos`);
    await list.getByText(/AKM/).click();
    await p.frame();
    check(await time(p) === important[1].t && apart(await center(marks.nth(1)), await center(page.locator("#map-stage"))) < 2, "al elegir un evento, su hora y el centro del mapa deberían ser los suyos");
    for (const [link, target, label] of [['[data-card="' + BERTO + '"]', "#detail-kind", "Ficha de jugador"], ["[data-group-card]", "#detail-kind", "Ficha de grupo"], ["[data-match-incident]", "#incident-reference", "Incidencia #1"]]) {
      const button = list.locator(link).first();
      await button.click();
      await page.waitForSelector(target);
      check(await text(p, target) === label, "el enlace debería abrir " + label);
      await page.keyboard.press("Escape");
      await page.waitForSelector(target, { state: "hidden" });
      check(await page.locator("#map-history").isVisible() && await p.until(() => button.evaluate((n) => n === document.activeElement)), "al cerrar " + label + ", el foco debería volver a su enlace en la historia");
    }
    await p.close();
  });

  await part("H6 · elegir entre marcas juntas", async (check) => {
    const [t, ...pos] = latest.track[89]; // Un desmayo, la muerte y otro evento en el mismo sitio.
    const events = [latest.events[0], { ...latest.events[1], t: t - 5, pos }, { ...whole.events[3], t, pos }, { ...whole.events[4], t: t + 10, pos }];
    const p = await openStory(open, { answers: story({ [ROUTE]: { ...latest, events } }) });
    await start(p);
    await ready(p);
    const group = p.page.locator('.history-mark[data-cluster="3"]');
    await group.waitFor();
    for (const wanted of ["Mosin", "se desconectó", "inconsciente", "Mosin"]) { // Primero la muerte, que no puede quedar tapada, y luego los demás.
      await group.evaluate((n) => n.click());
      await p.frame();
      check((await text(p, "#history-selection")).includes(wanted), `pulsar la marca de tres eventos debería empezar por la muerte y pasar por los tres: toca «${wanted}» y sale «${norm(await text(p, "#history-selection"))}»`);
    }
    await p.close();
  });

  await part("H6 · lista larga y marca fuera de la página", async (check) => {
    const events = latest.track.slice(0, 155).map(([t, x, z], i) => ({ ...latest.events[0], t, pos: i === 0 || i === 154 ? [x, z] : null, text: "Registro " + i }));
    const p = await openStory(open, { answers: story({ [ROUTE]: { ...latest, events } }) }), { page } = p;
    await start(p);
    await ready(p);
    check(await page.locator("#history-events .history-event").count() < events.length, "no debería montar de golpe los 155 eventos");
    await page.getByRole("button", { name: "Eventos siguientes" }).press("Enter");
    check(await focused(p, ".history-event"), "al pasar de página, el foco debería ir a la lista");
    await page.getByRole("button", { name: "Eventos anteriores" }).press("Enter");
    await page.locator(".history-mark").last().press("Enter");
    await p.frame();
    check(await time(p) === events.at(-1).t && (await text(p, "#history-events [aria-current]")).includes("Registro 154"), "elegir una marca debería llevar la lista a la página de su evento");
    await p.close();
  });

  await part("H7", async (check) => {
    const p = await openMap(open);
    try {
      if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
      await waitHistory(p);
      const range = await rangeInfo(p);
      if (!check(!!range && range.type === "range", "#history-time debería ser un input type=range")) return;
      check(Math.abs(range.minSec - S3.start) <= 2 && Math.abs(range.maxSec - NOW) <= 2,
        `#history-time debería recorrer la ventana [${S3.start}, ${NOW}]; su min/max son ${range.min}/${range.max}`);
      const c0 = await markCenters(p);
      const A5 = findMark(c0, "Llegada a A"), B5 = findMark(c0, "Llegada a B"), C5 = findMark(c0, "Llegada a C"), D5 = findMark(c0, "Llegada a D");
      const setT = async (target) => setRange(p, Math.round(target * range.scale));
      // A mitad de tiempo entre A y B: cursor a mitad de camino (±2 px) y hora local en #history-moment.
      const tMid = (tA + tB) / 2;
      await setT(tMid);
      let cur = await cursorPoint(p);
      const mid = mix(A5, B5);
      if (!check(!!cur && cur.shown, "al mover #history-time debería verse #history-cursor sobre el mapa")) return;
      check(dist(cur, mid) < 2, `a mitad de tiempo entre A y B, #history-cursor debería estar a mitad de camino (${Math.round(mid.x)}, ${Math.round(mid.y)}); está en (${Math.round(cur.x)}, ${Math.round(cur.y)}) a ${dist(cur, mid).toFixed(1)} px`);
      const moment1 = norm(await p.page.locator("#history-moment").innerText().catch(() => ""));
      check(moment1.length > 0 && moment1.includes("15:15:00"), `#history-moment debería decir la hora local (15:15:00); dice «${moment1}»`);
      const momentTime = await p.page.evaluate(() => {
        const el = document.querySelector("#history-moment time");
        return el ? { dt: el.getAttribute("datetime"), title: el.getAttribute("title"), text: el.textContent } : null;
      });
      check(!!momentTime && Date.parse(momentTime.dt) === tMid * 1000 && hasTime(norm(momentTime.text), 15, 15) && /14:15/.test(momentTime.title || ""),
        "#history-moment debería llevar la hora local en <time datetime title> con la UTC en el title");
      // En el hueco: la última conocida (C).
      const tGap = (tC + tD) / 2;
      await setT(tGap);
      cur = await cursorPoint(p);
      check(!!cur && cur.shown && dist(cur, C5) < 2, `en el hueco entre C y D, #history-cursor debería estar en C (${Math.round(C5.x)}, ${Math.round(C5.y)}); está en (${Math.round(cur?.x)}, ${Math.round(cur?.y)})`);
      const moment2 = norm(await p.page.locator("#history-moment").innerText().catch(() => ""));
      check(moment2 !== moment1, "#history-moment debería cambiar al mover el cursor de tiempo");
      check(hasTime(moment2, 15, 50), `en el hueco, #history-moment debería decir la hora local (15:50); dice «${moment2}»`);
      // Con las flechas del teclado también se mueve.
      await setT(tMid);
      const before = { value: (await rangeInfo(p)).value, cur: await cursorPoint(p), moment: norm(await p.page.locator("#history-moment").innerText()) };
      await p.page.locator("#history-time").focus();
      for (let i = 0; i < 10; i++) await p.page.keyboard.press("ArrowRight");
      await tick(p, 80);
      const after = { value: (await rangeInfo(p)).value, cur: await cursorPoint(p), moment: norm(await p.page.locator("#history-moment").innerText()) };
      check(after.value > before.value, `las flechas del teclado deberían mover #history-time (${before.value} → ${after.value})`);
      check(!!after.cur && dist(after.cur, before.cur) > 1, `las flechas del teclado deberían mover #history-cursor (de (${Math.round(before.cur.x)}, ${Math.round(before.cur.y)}) a (${Math.round(after.cur?.x)}, ${Math.round(after.cur?.y)}))`);
      check(after.moment !== before.moment, "las flechas del teclado deberían actualizar #history-moment");
    } finally { await p.close(); }
  });

  await part("H8", async (check) => {
    const markersOf = (page) => page.evaluate(() => {
      const stage = document.querySelector("#map-stage").getBoundingClientRect();
      return [...document.querySelectorAll(".marker")].map((m) => {
        const r = m.getBoundingClientRect();
        return { key: m.dataset.marker, visible: !m.hidden && r.width > 0 && r.height > 0, x: r.left + r.width / 2 - stage.left, y: r.top + r.height / 2 - stage.top };
      });
    });
    const p = await openMap(open);
    try {
      const before = await markersOf(p.page);
      const layersBefore = await p.page.locator("#map-layers input[type=checkbox]").evaluateAll((els) => els.map((e) => e.checked));
      check(before.filter((m) => m.visible).length >= 3, `antes de entrar deberían verse los marcadores del mapa; se ven ${before.filter((m) => m.visible).length}`);
      if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
      await waitHistory(p);
      const range = await rangeInfo(p);
      await setRange(p, Math.round(((tA + tB) / 2) * range.scale));
      await tick(p, 100);
      const chosen = norm(await p.page.locator("#history-sessions button:not([data-session=all])[aria-current='true']").innerText().catch(() => ""));
      const timeBefore = (await rangeInfo(p)).value;
      const marksBefore = await markCenters(p);
      const shownMarkers = await p.page.evaluate(() => [...document.querySelectorAll(".marker")].filter((m) => !m.hidden && m.getClientRects().length).length);
      check(shownMarkers === 0, `en modo historia no deberían verse los demás jugadores ni las banderas; se ven ${shownMarkers} marcadores`);
      // 16 s con el reloj congelado: pasa un refresco del panel (cada 15 s).
      await p.advance(16000);
      await tick(p, 60);
      await p.page.waitForTimeout(60);
      const chosen2 = norm(await p.page.locator("#history-sessions button:not([data-session=all])[aria-current='true']").innerText().catch(() => ""));
      check(chosen2 === chosen, `un refresco del panel no debería cambiar la sesión elegida; antes «${chosen}», después «${chosen2}»`);
      const timeAfter = (await rangeInfo(p)).value;
      check(timeAfter === timeBefore, `un refresco del panel no debería cambiar el cursor de tiempo; antes ${timeBefore}, después ${timeAfter}`);
      const marksAfter = await markCenters(p);
      const moved = Object.keys(marksBefore).filter((k) => !marksAfter[k] || dist(marksBefore[k], marksAfter[k]) > 0.75);
      check(moved.length === 0, `un refresco del panel no debería mover los .history-mark; se movieron: ${moved.join(", ") || "ninguno"}`);
      // Salir: vuelve todo (lateral, capas y cámara).
      await p.page.locator("#history-exit").click();
      await tick(p, 150);
      check(!(await p.page.locator("#map-history").isVisible().catch(() => false)), "al salir debería ocultarse #map-history");
      check(await p.page.locator("#map-side-tabs").isVisible().catch(() => false), "al salir debería volver el lateral de eventos y jugadores");
      const after = await markersOf(p.page);
      const lost = before.filter((b) => {
        const a = after.find((x) => x.key === b.key);
        return b.visible && (!a || !a.visible || Math.hypot(a.x - b.x, a.y - b.y) > 1);
      });
      check(lost.length === 0, `al salir, los marcadores deberían volver al mismo sitio que antes de entrar; diferencias: ${lost.map((l) => l.key).join(", ") || "ninguna"}`);
      const layersAfter = await p.page.locator("#map-layers input[type=checkbox]").evaluateAll((els) => els.map((e) => e.checked));
      check(JSON.stringify(layersAfter) === JSON.stringify(layersBefore), "al salir, las capas deberían quedar como estaban");
    } finally { await p.close(); }
  });

  await part("H8 · capas, foco y cambio de servidor", async (check) => {
    const late = deferred();
    const p = await openStory(open, { answers: story({
      [MAP_KEY]: ({ recorded, n }) => { recorded.players[0].x += n * 3; return recorded; },
      [ROUTE]: ({ n }) => n === 1 ? latest : late.promise,
    }) }), { page } = p;
    await page.locator("#map-side-tab-players").click();
    await page.uncheck('[data-layer="flags"]');
    await page.locator("#zoom-in").click();
    await p.frame();
    const before = await center(page.locator(PLAYER).first());
    await start(p);
    await ready(p);
    await seek(p, latest.since + 180);
    await page.locator("#zoom-in").click();
    await p.frame();
    const mark = await center(page.locator(".history-mark").first()), maps = p.count(MAP_KEY);
    await page.locator("#refresh").click();
    check(await p.until(() => p.count(MAP_KEY) > maps && p.count(ROUTE) === 2), "«Actualizar» debería volver a pedir el mapa y la historia");
    await p.frame();
    check(await time(p) === latest.since + 180 && apart(mark, await center(page.locator(".history-mark").first())) < 1, "«Actualizar» no debería mover ni la cámara ni el reloj");
    await page.keyboard.press("Escape");
    await p.frame();
    check(await page.locator("#map-side-players").isVisible() && !await page.isChecked('[data-layer="flags"]') && apart(before, await center(page.locator(PLAYER).first())) < 2, "al salir con Escape deberían volver la lista de jugadores, las capas y la cámara de antes");
    check(await focused(p, PLAYER), "al salir con Escape, el foco debería volver al jugador");
    await start(p);
    await p.until(() => p.count(ROUTE) > 2);
    await page.locator("#server-select").selectOption("nexo-2");
    late.resolve(latest);
    await p.frame();
    check(await page.locator("#map-history").isHidden() && !await page.locator(".history-mark").count(), "al cambiar de servidor no debería quedar nada de la historia, ni aunque llegue tarde");
    await p.close();
  });

  await part("H8 · el alfiler vuelve", async (check) => {
    const p = await openStory(open), { page } = p;
    await page.locator("#event-list .event-locate").first().click();
    await page.waitForSelector("#event-pin .pin-dot");
    const before = await text(p, "#event-context");
    await page.locator("#fit-map").click();
    await p.frame();
    await start(p);
    await ready(p);
    check(await page.locator("#event-pin .pin-dot").isHidden() && await page.locator("#event-context").isHidden(), "en modo historia no debería verse el alfiler de un evento");
    await page.locator("#history-exit").click();
    await p.frame();
    check(await page.locator("#event-pin .pin-dot").isVisible() && await text(p, "#event-context") === before, "al salir debería volver el alfiler con su texto");
    await p.close();
  });

  await part("H8 · el mismo evento al refrescar", async (check) => {
    const changed = copy(latest), chosen = latest.events[1];
    changed.events.splice(1, 0, { ...chosen, text: "otro evento simultáneo" }, { ...chosen, kind: "hit" });
    const p = await openStory(open, { answers: story({ [ROUTE]: ({ n }) => n === 1 ? latest : changed }) });
    await start(p);
    await ready(p);
    await p.page.locator('#history-events [data-event="1"]').click();
    await p.page.locator("#refresh").click();
    await p.page.waitForSelector('#history-events [data-event="3"][aria-current=true]');
    check((await text(p, "#history-selection")).includes(chosen.text) && await time(p) === chosen.t, "si al refrescar llegan otros eventos de la misma hora, debería seguir elegido el que estaba");
    await p.close();
  });

  await part("H9", async (check) => {
    { // sin sesiones
      const emptiness = { ...body(S3.start, NOW, [], []), sessions: [] };
      const p = await openMap(open, { answers: { default: () => copy(emptiness), s3: () => copy(emptiness) } });
      try {
        if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
        await waitHistory(p);
        const text = norm(await p.page.locator("#map-history").innerText().catch(() => ""));
        check(/actividad/i.test(text) && /30/.test(text) && /d[ií]as?/i.test(text),
          `sin sesiones debería avisar de que no hay actividad en los últimos 30 días (retention_days); muestra «${text.slice(0, 200)}»`);
        check((await p.page.locator('#history-sessions button:not([data-session="all"])').count()) === 0, "sin sesiones no debería haber botones de sesión");
      } finally { await p.close(); }
    }
    { // con sesión y sin recorrido, con track_since
      const since = t(2026, 12, 18, 9, 0);
      const noTrack = body(S3.start, NOW, [], [], { track_since: since });
      const p = await openMap(open, { answers: { default: () => copy(noTrack), s3: () => copy(noTrack) } });
      try {
        if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
        await waitHistory(p);
        const text = norm(await p.page.locator("#map-history").innerText().catch(() => ""));
        check(/recorrido/i.test(text) && /desde/i.test(text) && hasDate(text, since * 1000),
          `sin recorrido y con track_since debería decir desde cuándo se guarda el recorrido (${new Date(since * 1000).toLocaleDateString("es-ES")}); muestra «${text.slice(0, 220)}»`);
        check(await p.page.locator("#history-status time").count() === 1, "la fecha desde la que se guarda el recorrido debería ir en un <time>");
      } finally { await p.close(); }
    }
    { // con sesión y sin recorrido, track_since null
      const noTrack = body(S3.start, NOW, [], [], { track_since: null });
      const p = await openMap(open, { answers: { default: () => copy(noTrack), s3: () => copy(noTrack) } });
      try {
        if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
        await waitHistory(p);
        const text = norm(await p.page.locator("#map-history").innerText().catch(() => ""));
        check(/recorrido/i.test(text) && /desde/i.test(text) && /actualiza|se actualiz|carga|arranque|inicio/i.test(text),
          `sin recorrido y con track_since null debería decir que se guarda desde la actualización del panel; muestra «${text.slice(0, 220)}»`);
      } finally { await p.close(); }
    }
    { // truncated, y además sin recorrido: salen los dos avisos
      const trunc = body(S3.start, NOW, [], EVENTS3, { truncated: true });
      const p = await openMap(open, { answers: { default: () => copy(trunc), s3: () => copy(trunc) } });
      try {
        if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
        await waitHistory(p);
        const text = norm(await p.page.locator("#history-status").innerText());
        check(text.includes("Hay demasiados eventos: faltan los más antiguos, empezando por los que no son importantes.") && /Sin recorrido\. Se guarda desde/.test(text),
          `con truncated debería avisar de cuáles faltan, sin callarse que no hay recorrido; muestra «${text}»`);
      } finally { await p.close(); }
    }
    { // un 500 y reintentar con éxito
      const p = await openMap(open, { answers: { default: ({ n }) => (n === 1 ? { status: 500, body: { error: "Fallo interno" } } : copy(BODY_S3)) } });
      try {
        if (!check(await enterViaMenu(p), "no se abrió #map-history")) return;
        await p.until(async () => /reintent/i.test(await p.page.locator("#map-history").innerText().catch(() => "")));
        const text = norm(await p.page.locator("#map-history").innerText().catch(() => ""));
        check(text.length > 0 && /no se pudo|error|fallo|no se ha podido/i.test(text), `un 500 al pedir la historia debería mostrar un aviso; muestra «${text.slice(0, 180)}»`);
        const retry = p.page.locator("#map-history button").filter({ hasText: /reintent/i }).first();
        if (!check(await retry.isVisible().catch(() => false), "tras un 500 debería haber un botón para reintentar")) return;
        await retry.click();
        await tick(p, 150);
        await p.until(async () => (await p.page.locator('#history-sessions button:not([data-session="all"])').count()) >= 3);
        await tick(p, 120);
        check((await p.page.locator('#history-sessions button:not([data-session="all"])').count()) === 3, "al reintentar con éxito debería cargarse la historia (3 sesiones)");
        check((await p.page.locator(".history-mark").count()) >= 5, "al reintentar con éxito deberían verse las marcas de eventos importantes");
        check(historyCalls(p).length === 2, `el reintento debería ser una segunda petición a /history; hubo ${historyCalls(p).length}`);
      } finally { await p.close(); }
    }
  });

  await part("H9 · central antiguo", async (check) => {
    const p = await openStory(open, { answers: story({ [ROUTE]: { status: 404, body: {} } }) });
    await start(p);
    await p.page.getByText(/versión del central/).waitFor();
    check(await p.page.locator("#map-history .error").count() === 0, "un central que no sabe de historia no es un error: el aviso no va en rojo");
    await p.close();
  });

  await part("H9 · sin mapa", async (check) => {
    const p = await open({ ...screen(390), clock: true, answers: story({ [MAP_KEY]: { status: 503, body: {} } }) }), { page } = p;
    await page.waitForSelector(`#players-body [data-card="${ANA}"]`, { state: "attached" });
    await page.locator(`#players-body [data-card="${ANA}"]`).first().evaluate((n) => n.click());
    await page.locator("#detail " + HISTORY).first().evaluate((n) => n.click());
    await page.waitForSelector("#history-clock");
    await p.advance(500, 50);
    const mark = page.locator(".history-mark").first(), a = await center(mark);
    await p.drag(a, [a[0] + 45, a[1] + 20]);
    await p.advance(200, 50);
    check(apart(await center(mark), [a[0] + 45, a[1] + 20]) < 3, "sin /map, el recorrido debería poder arrastrarse igual");
    await p.advance(16000);
    check(p.count(ROUTE) === 1, "el refresco automático no debería volver a pedir la historia");
    await p.close();
  });

  await part("Nombres con HTML a 360 px", async (check) => {
    const evil = '<img src=x onerror="alert(1)"> & ' + "Ñ".repeat(220), data = copy(whole);
    data.name = evil;
    for (const e of data.events) {
      e.text += evil;
      if (e.other) e.other.name = evil;
      if (e.group) e.group.name = evil;
    }
    const p = await openStory(open, { width: 360, answers: story({ [ROUTE]: data }, ANA, evil) }), { page } = p;
    await page.locator(PLAYER).first().tap();
    await fits(p, check);
    check((await text(p, "#player-menu")).includes(evil), "el nombre debería leerse tal cual en el menú");
    await page.locator("#player-menu " + HISTORY).tap();
    await ready(p, oldest.start);
    await fits(p, check);
    await page.locator(".history-event").first().tap();
    await fits(p, check);
    check(!await page.locator("#player-menu img, #map-history img, .history-mark img, #history-clock img").count() && (await text(p, "#history-events")).includes(evil), "los nombres deberían leerse tal cual en la historia, sin crear ninguna imagen");
    await p.close();
  });

  await part("H5 · se ve sobre cualquier terreno", async (check) => {
    const t = latest.since, a = [3000, 6000], b = [6000, 6000]; // 3 km en 30 s: a 100 m/s.
    const fast = { ...latest, until: t + 30, track: [[t, ...a], [t + 30, ...b]], events: [{ ...whole.events[1], t: t + 15, pos: [4500, 6000] }] };
    let down = false;
    const p = await open({ clock: true, answers: story({ [ROUTE]: fast, [MAP_KEY]: ({ recorded }) => down ? { status: 503, body: {} } :
      { ...recorded, has_image: true, players: [{ ...recorded.players[0], steam64: ANA }] } }) }), { page } = p;
    // La imagen del mapa: oscura a la izquierda y clara a la derecha.
    const png = await page.evaluate(() => {
      const c = document.createElement("canvas"), ctx = c.getContext("2d");
      c.width = c.height = 256;
      ctx.fillStyle = "#ebe4bc";
      ctx.fillRect(0, 0, 256, 256);
      ctx.fillStyle = "#192613";
      ctx.fillRect(0, 0, 75, 256);
      return c.toDataURL().split(",")[1];
    });
    await page.route("**/map/image", (r) => r.fulfill({ contentType: "image/png", body: Buffer.from(png, "base64") }));
    await p.tab("map");
    await page.waitForFunction(() => document.querySelector("#map-source").textContent === "Imagen del servidor");
    await p.advance(200, 50);
    await page.locator(PLAYER).first().evaluate((n) => n.click());
    await page.locator("#player-menu " + HISTORY).evaluate((n) => n.click());
    await page.waitForSelector("#history-clock");
    await p.advance(300, 50);
    const sample = () => page.evaluate(() => {
      const terrain = document.querySelector("#terrain"), route = document.querySelector("#history-route");
      const x = Math.floor(terrain.width / 2), y = Math.floor(terrain.height / 2);
      const pixel = (c, a, b) => [...c.getContext("2d").getImageData(a, b, 1, 1).data];
      return [-120, 120].map((dx) => [pixel(terrain, x + dx, y + 32), pixel(route, x + dx, y)]);
    });
    const before = await sample();
    check(before[0][0][0] < 60 && before[1][0][0] > 200 && before.every(([, line]) => line[3] > 200), "el trazo debería verse sobre lo oscuro y sobre lo claro, también a 100 m/s: " + JSON.stringify(before));
    down = true;
    await p.advance(75000, 5000);
    check(JSON.stringify(before) === JSON.stringify(await sample()), "si /map deja de contestar, la imagen del mapa debería seguir ahí");
    await p.close();
  });

  await part("H1 · un jugador fuera de la vista", async (check) => {
    const p = await openStory(open), { page } = p;
    await page.locator("#zoom-in").click({ clickCount: 6 });
    await p.frame();
    await page.locator(PLAYER).first().evaluate((n) => n.click());
    check(await page.locator("#player-menu").isHidden(), "no debería abrirse el menú de un jugador que ha quedado fuera de la vista");
    await p.close();
  });

  // Un recorrido completo, con las capturas de cada pantalla. En el móvil se usa con el dedo.
  for (const width of process.env.UI_SHOTS ? [1440, 390] : [390]) await part("Recorrido a " + width, async (check) => {
    const mobile = width === 390;
    let mode = "normal";
    const p = await openStory(open, { width, answers: story({
      [MAP_KEY]: ({ recorded }) => {
        Object.assign(recorded.players[0], { steam64: ANA, name: "Ana", x: 5200, z: 6400 });
        Object.assign(recorded.players[1], { steam64: BERTO, name: "Berto", x: 10600, z: 5400 });
        recorded.players.push({ ...recorded.players[0], uid: "sin-sesiones", steam64: IDLE, name: "Sol", x: 4000, z: 11000 });
        return recorded;
      },
      [ROUTE]: ({ url }) => mode === "error" ? { status: 500, body: {} } : real[ROUTE + url.search] || latest,
    }) }), { page } = p;
    const shot = async (label) => { await p.frame(); await p.shot("historia-" + width + "-" + label); };
    const press = (node) => mobile ? node.tap() : node.click();
    const theme = (value) => page.locator('.theme-switch input[value="' + value + '"]').evaluate((n) => n.click());
    await press(page.locator(PLAYER).first());
    await shot("menu");
    await press(page.locator("#player-menu " + HISTORY));
    await ready(p);
    await shot("ultima");
    if (mobile) {
      await fits(p, check);
      const slider = await page.locator("#history-time").boundingBox(), stage = await page.locator("#map-stage").boundingBox();
      check(slider.y + slider.height < 844 - 53 && stage.y < slider.y && stage.height >= 844 * .6 - 1, "el mapa y la barra del tiempo deberían verse a la vez");
      await p.drag([slider.x + 14, slider.y + 21], [slider.x + slider.width * .68, slider.y + 21]);
      check(await time(p) > latest.since + 1000, "la barra del tiempo debería arrastrarse con el dedo");
      const mark = page.locator(".history-mark").last(), a = await center(mark);
      await p.drag(a, [a[0] + 45, a[1] - 25]);
      await p.frame();
      check(apart(await center(mark), [a[0] + 45, a[1] - 25]) < 3 && !await mark.getAttribute("aria-current"), "arrastrar desde una marca debería mover el mapa, no elegirla");
      await page.waitForTimeout(200);
      await mark.tap();
      check(await time(p) === latest.events[1].t, "un toque en la marca debería elegirla");
    }
    await press(page.locator("[data-session=all]"));
    await ready(p, oldest.start);
    await page.evaluate(() => window.scrollTo(0, 0));
    await shot("todas");
    await theme("light");
    await shot("todas-claro");
    await theme("dark");
    await press(page.locator(".history-event").filter({ hasText: "AKM" }).first());
    await p.frame();
    await shot("evento");
    if (mobile) {
      await page.locator("#history-events").evaluate((n) => n.scrollIntoView({ block: "end" }));
      await shot("lista");
    }
    for (const [name, who, says] of [["sin-recorrido", 1, /desde la actualización/], ["sin-sesiones", 2, /30 días/], ["error", 0, /Reintentar/]]) {
      mode = name;
      await page.locator("#history-exit").click();
      await p.frame();
      await press(page.locator(PLAYER).nth(who));
      await press(page.locator("#player-menu " + HISTORY));
      await page.locator("#history-status").filter({ hasText: says }).waitFor();
      if (mobile) await page.locator("#history-status").evaluate((n) => n.scrollIntoView({ block: "nearest" }));
      await shot(name);
    }
    await p.close();
  });

  // Más pantallas para mirarlas a ojo: abierta, a mitad, con todas las sesiones, en un hueco y en una muerte, en oscuro y en claro.
  if (process.env.UI_SHOTS) await part("Capturas", async () => {
    const t = latest.since, end = latest.until;
    const sessions = Array.from({ length: 15 }, (_, i) => ({ ...latest.sessions[0], start: t - i * 86400, end: end - i * 86400, end_known: true }));
    const track = sessions.slice().reverse().flatMap(({ start }, i) => latest.track.map(([s, x, z]) => [s - t + start, 1100 + x + (i % 3) * 3200, z - 8000 + Math.floor(i / 3) * 2050]));
    const events = sessions.slice().reverse().map(({ start }, i) => ({ ...latest.events[0], t: start, pos: track[i * latest.track.length].slice(1) }));
    const many = { ...latest, since: sessions.at(-1).start, sessions, events, track };
    const pos = latest.track[89].slice(1), at = latest.track[89][0];
    const death = { ...latest, sessions: [{ ...sessions[0], deaths: 1 }, ...sessions.slice(1)], track: latest.track.filter((_, i) => i <= 89 || i >= 140),
      events: [latest.events[0], { ...latest.events[1], t: at - 5, pos }, { ...whole.events[3], t: at, pos }, { ...whole.events[4], t: at + 10, pos }] };
    for (const width of [1440, 390, 640]) {
      const p = await open({ ...screen(width), ...(width === 640 ? { height: 360, touch: true } : {}),
        answers: story({ [ROUTE]: ({ url }) => !url.search ? { ...latest, sessions } : url.searchParams.has("until") ? death : many }) }), { page } = p;
      await p.tab("map");
      await page.waitForSelector(PLAYER);
      await p.frame();
      await start(p);
      await ready(p);
      const shots = async (label) => {
        for (const mode of ["dark", "light"]) {
          await page.locator(`.theme-switch input[value="${mode}"]`).evaluate((n) => n.click());
          await p.frame();
          await p.shot(`historia-${width}-${mode}-${label}`);
        }
      };
      await shots("abierta");
      if (width !== 640) {
        await seek(p, (t + end) / 2);
        await shots("mitad");
        await page.locator("[data-session=all]").evaluate((n) => n.click());
        await ready(p, many.since);
        await page.waitForTimeout(300);
        await shots("todas");
        await page.locator('[data-session="0"]').evaluate((n) => n.click());
        await ready(p);
        await seek(p, at + 810);
        await shots("hueco");
        await seek(p, t);
        const group = page.locator('.history-mark[data-cluster="3"]');
        await group.waitFor();
        await shots("muerte");
        for (let i = 0; i < 2; i++) { await group.evaluate((n) => n.click()); await p.frame(); }
        await shots("copiar");
      }
      await p.close();
    }
  });
});

// ---- utilidades de peticiones y cursor -----------------------------------------------------
function historyCalls(p) {
  return p.calls.filter((c) => c.method === "GET" && c.path === "/api/servers/nexo-1/players/" + ANA + "/history").map((c) => new URLSearchParams(c.search));
}
const param = (q, k) => (q?.has(k) ? Number(q.get(k)) : null);
async function rangeInfo(p) {
  return p.page.evaluate(() => {
    const r = document.querySelector("#history-time");
    if (!r) return null;
    const min = Number(r.min), max = Number(r.max), value = Number(r.value);
    const scale = max > 1e11 ? 1000 : 1; // segundos o milisegundos
    return { min, max, value, scale, type: r.type, minSec: min / scale, maxSec: max / scale, valueSec: value / scale };
  });
}
async function setRange(p, value) {
  await p.page.locator("#history-time").evaluate((el, v) => {
    el.value = String(v);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  }, value);
  await tick(p, 60);
}
function openMapOpts(open, opts = {}) {
  const answers = { [MAP_KEY]: MAP, [ROUTE]: historyResponder(), ...(opts.extraAnswers || {}) };
  const base = { clock: true, answers };
  if (opts.perms) {
    base.perms = opts.perms;
    if (!opts.perms.includes("players.view")) answers[STATE_KEY] = (ctx) => ({ me: { perms: opts.perms }, health: ctx.recorded.health });
  }
  return base;
}
