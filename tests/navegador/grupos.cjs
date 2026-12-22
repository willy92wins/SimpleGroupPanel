// Prueba de navegador de la parte 2 del contrato (Grupos): G1 a G8.
// Comprueba lo que ve y hace una persona: textos, foco, peticiones a la API y posiciones en pantalla.
"use strict";
const { bench, copy, deferred, ANA, BERTO } = require("./banco.cjs");
const example = require("./grupos-ejemplo.json");

const XSS = '<img src=x onerror="window.__xss=1">';
const GRP = {
  aguilas: "grp-aguilas-1", norte: "grp-norte-2", sur: "grp-sur-3", fuego: "grp-fuego-4",
  estrella: "grp-estrella-5", xss: "grp-xss-6", ocaso: "grp-ocaso-7", fantasma: "grp-fantasma-9",
};
const STEAM = {
  ana: "76561191000000101", berto: "76561191000000102", duna: "76561191000000103", elena: "76561191000000104",
  faro: "76561191000000105", gala: "76561191000000106", hugo: "76561191000000107", iris: "76561191000000108",
  javi: "76561191000000109", kira: "76561191000000110", xss: "76561191000000111", luz: "76561191000000112",
  carla: "76561191000000202", surpez: "76561191000000203", marta: "76561191000000204", oscar: "76561191000000205",
  rosa: "76561191000000206",
};
const NOMBRE_GRUPO = {
  [GRP.aguilas]: "Los Águilas", [GRP.norte]: "Los del Norte", [GRP.sur]: "Sur Extremo",
  [GRP.fuego]: "Fuego Lento", [GRP.estrella]: "Estrella Rota", [GRP.xss]: XSS, [GRP.ocaso]: "Grupo Ocaso",
};

// Normaliza para buscar: sin acentos, sin mayúsculas, espacios simples (igual que una persona espera).
const norm = (s) => String(s ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/\s+/g, " ").trim();
const hm = (ms, tz) => new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: tz }).format(new Date(ms));

function miembro(steam64, name, online = false) { return { steam64, name, online, join_uptime_ms: 100000 }; }
function grupo(id, name, leaderUid, leaderName, members, tier) {
  return {
    id, name, leader_uid: leaderUid, leader_name: leaderName, members,
    member_count: members.length, members_online: members.filter((m) => m.online).length,
    tier, deployed_count: 0, deploy_limit: 8 * tier, garden_plot_count: 0, vehicles: 0, storage: null,
    flag_position: [12913, 5, 9299], flag_expires_at: 0,
  };
}
// 6 grupos: uno con acento («Los Águilas»), uno con nombre malicioso y uno que sirve para distinguir
// si la fila nombra al miembro que coincide.
const GRUPOS = [
  grupo(GRP.aguilas, "Los Águilas", STEAM.ana, "Ana Águila", [miembro(STEAM.ana, "Ana Águila", true), miembro(STEAM.hugo, "Hugo Cielo"), miembro(STEAM.carla, "Carla Ávila")], 3),
  grupo(GRP.norte, "Los del Norte", STEAM.berto, "Berto Rivas", [miembro(STEAM.berto, "Berto Rivas", true), miembro(STEAM.duna, "Duna Sol")], 2),
  grupo(GRP.sur, "Sur Extremo", STEAM.elena, "Elena Vega", [miembro(STEAM.elena, "Elena Vega", true), miembro(STEAM.surpez, "Sur Pez")], 2),
  grupo(GRP.fuego, "Fuego Lento", STEAM.faro, "Faro Mar", [miembro(STEAM.faro, "Faro Mar"), miembro(STEAM.iris, "Iris Luna", true)], 1),
  grupo(GRP.estrella, "Estrella Rota", STEAM.gala, "Gala Nuez", [miembro(STEAM.gala, "Gala Nuez")], 1),
  grupo(GRP.xss, XSS, STEAM.luz, "Luz Río", [miembro(STEAM.luz, "Luz Río", true)], 1),
];
function jugador(steam64, name, gid, gname, role, online = false) {
  return {
    steam64, name, group_id: gid, group_name: gname, role, join_uptime_ms: 100000,
    alive: 1, in_players_db: true, adm_name: name, online, online_since: null, position: [4319, 4915, 266.8],
    last_event: { kind: "connected", at: "2026-12-21T12:00:00Z", text: "has been connected", position: [4319, 4915, 266.8] },
    dead: false, dayz_name: name, steam_name: name, avatar_url: "",
    notes: { notes: "", twitch: "", alias: "", updated_at: null, updated_by: null }, can_edit_notes: true,
  };
}
// 12 jugadores: Ana y Hugo en «Los Águilas» (Carla, miembro de ese grupo, no sale en players[]),
// Javi con un group_id que no está en groups[], Kira sin grupo, y uno con el nombre malicioso.
const JUGADORES = [
  jugador(STEAM.ana, "Ana Águila", GRP.aguilas, "Los Águilas", "leader", true),
  jugador(STEAM.berto, "Berto Rivas", GRP.norte, "Los del Norte", "leader", true),
  jugador(STEAM.duna, "Duna Sol", GRP.norte, "Los del Norte", "member"),
  jugador(STEAM.elena, "Elena Vega", GRP.sur, "Sur Extremo", "leader", true),
  jugador(STEAM.faro, "Faro Mar", GRP.fuego, "Fuego Lento", "leader"),
  jugador(STEAM.gala, "Gala Nuez", GRP.estrella, "Estrella Rota", "leader"),
  jugador(STEAM.hugo, "Hugo Cielo", GRP.aguilas, "Los Águilas", "member"),
  jugador(STEAM.iris, "Iris Luna", GRP.fuego, "Fuego Lento", "member", true),
  jugador(STEAM.javi, "Javi Muro", GRP.fantasma, "Grupo Fantasma", "member"),
  jugador(STEAM.kira, "Kira Paz", null, "", ""),
  jugador(STEAM.xss, XSS, GRP.norte, "Los del Norte", "member"),
  jugador(STEAM.luz, "Luz Río", GRP.xss, XSS, "leader", true),
];

// --- Historial de prueba -----------------------------------------------------------------------
function cambio(id, at, kind, extra = {}) {
  return { id, at, not_before: null, kind, group_id: GRP.aguilas, group_name: "Los Águilas", steam64: null, name: "", data: {}, ...extra };
}
// En los datos de verdad el líder y los miembros son { steam64, name }.
const persona = (name) => ({ steam64: "765611900000" + String([...name].reduce((n, c) => n + c.charCodeAt(0), 0)).padStart(5, "0"), name });
// Historial de grp-aguilas-1 en tres páginas (next_before 101, luego 51, luego null). Todos los tipos de la tabla menos dissolved.
const HIST_AGUILAS = [
  [ // página 1 (next_before 101)
    cambio(100, "2026-12-21T14:07:00Z", "joined", { steam64: STEAM.hugo, name: "Hugo Cielo" }),
    cambio(99, "2026-12-20T09:30:00Z", "left", { steam64: STEAM.marta, name: "Marta Sal" }),
    cambio(98, "2026-12-19T18:45:00Z", "leader", { steam64: STEAM.ana, name: "Ana Águila", data: { from: { steam64: STEAM.oscar, name: "Óscar Pino" } } }),
    cambio(97, "2026-12-18T11:20:00Z", "created", { steam64: STEAM.ana, name: "Ana Águila", data: { tier: 1, leader: persona("Ana Águila"), members: [persona("Ana Águila")], flag_expires_at: "2026-12-25T11:20:00Z" } }),
    cambio(96, "2026-12-17T08:05:00Z", "renamed", { data: { from: "Los Halcones", to: "Los Águilas" } }),
    cambio(95, "2026-12-16T20:10:00Z", "tier", { data: { from: 2, to: 3 } }),
  ],
  [ // página 2 (next_before 51)
    cambio(50, "2026-12-15T22:00:00Z", "flag_raised", { data: { from: "2026-12-20T22:00:00Z", to: "2026-12-27T22:00:00Z" } }),
    cambio(49, "2026-12-14T12:30:00Z", "flag_lowered", { data: { from: "2026-12-27T22:00:00Z", to: "2026-12-22T12:30:00Z" } }),
    cambio(48, "2026-12-13T07:15:00Z", "first_seen", { data: { tier: 1, leader: persona("Óscar Pino"), members: [persona("Óscar Pino")], flag_expires_at: "2026-12-20T07:15:00Z" } }),
  ],
  [ // página 3 (next_before null)
    cambio(10, "2026-12-12T16:40:00Z", "joined", { steam64: STEAM.carla, name: "Carla Ávila" }),
  ],
];
const HIST_AGUILAS_TODO = [...HIST_AGUILAS[0], ...HIST_AGUILAS[1], ...HIST_AGUILAS[2]];
// Historial del servidor: cambios de tres grupos, uno de ellos disuelto (grp-ocaso-7 no está en groups[]).
// Dos cambios llevan not_before (hora aproximada) y los demás no.
const HIST_SERVIDOR = [
  cambio(301, "2026-12-21T13:00:00Z", "joined", { not_before: "2026-12-21T12:10:00Z", group_id: GRP.norte, group_name: "Los del Norte", steam64: STEAM.duna, name: "Duna Sol" }),
  cambio(300, "2026-12-20T21:15:00Z", "tier", { group_id: GRP.norte, group_name: "Los del Norte", data: { from: 1, to: 2 } }),
  cambio(299, "2026-12-20T10:00:00Z", "joined", { group_id: GRP.aguilas, group_name: "Los Águilas", steam64: STEAM.hugo, name: "Hugo Cielo" }),
  cambio(298, "2026-12-19T17:45:00Z", "dissolved", { not_before: "2026-12-19T17:00:00Z", group_id: GRP.ocaso, group_name: "Grupo Ocaso", data: { tier: 1, leader: persona("Pablo Ocaso"), members: [persona("Pablo Ocaso")] } }),
  cambio(297, "2026-12-18T09:30:00Z", "left", { group_id: GRP.ocaso, group_name: "Grupo Ocaso", steam64: STEAM.rosa, name: "Rosa Tenaz" }),
  cambio(296, "2026-12-17T09:30:00Z", "created", { group_id: GRP.aguilas, group_name: "Los Águilas", steam64: STEAM.ana, name: "Ana Águila", data: { tier: 1, leader: persona("Ana Águilas"), members: [persona("Ana Águilas")], flag_expires_at: "2026-12-24T09:30:00Z" } }),
];
const HIST_OCASO = [HIST_SERVIDOR[3], HIST_SERVIDOR[4]];
const STARTED = "2026-11-01T08:00:00Z";

// Contesta group-history: el historial paginado del grupo con acento, el del grupo disuelto o el del servidor.
function historiador() {
  return ({ url }) => {
    const q = url.searchParams, gid = q.get("group_id") || "", before = q.get("before") || "";
    const base = { server_id: "nexo-1", started_at: STARTED };
    if (gid === GRP.aguilas) {
      if (!before) return { ...base, items: HIST_AGUILAS[0], next_before: 101 };
      if (before === "101") return { ...base, items: HIST_AGUILAS[1], next_before: 51 };
      if (before === "51") return { ...base, items: HIST_AGUILAS[2], next_before: null };
      return { ...base, items: [], next_before: null };
    }
    if (gid === GRP.ocaso) return { ...base, items: HIST_OCASO, next_before: null };
    if (gid) return { ...base, items: [], next_before: null };
    return { ...base, items: HIST_SERVIDOR, next_before: null };
  };
}

// --- Utilidades dentro de la página ------------------------------------------------------------
const ev = (p, fn, arg) => p.page.evaluate(fn, arg);
async function instalar(p) {
  await p.page.evaluate(() => {
    const norm = (s) => String(s ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/\s+/g, " ").trim();
    const visible = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
    const instante = (dt) => { if (dt == null) return NaN; const s = String(dt).trim(); return /^\d+$/.test(s) ? Number(s) * 1000 : Date.parse(s); };
    // Los cambios pueden ser <li>, <tr>, <article>… o bloques hijos de la lista; se busca el contenedor de cada uno.
    function itemsOf(container) {
      if (!container) return [];
      const out = [];
      for (const t of container.querySelectorAll("time")) {
        let el = t.closest("[data-event-id]") || t.closest("li, tr, article, [role=listitem], [role=row]");
        if (!el || el === container || !container.contains(el)) {
          el = t;
          while (el.parentElement && el.parentElement !== container) {
            const p = el.parentElement;
            const conHora = [...p.children].filter((ch) => ch.querySelector && ch.querySelector("time"));
            if (conHora.length > 1) break;
            el = p;
          }
        }
        if (!out.includes(el)) out.push(el);
      }
      return out;
    }
    // «Caduca el …» también va en un <time>, pero no es cuándo pasó el cambio.
    const esCaducidad = (el, t) => { const r = document.createRange(); r.setStart(el, 0); r.setEndBefore(t); return /(caduca|vence|expira)\S*\s*(el\s*)?$/i.test(r.toString()); };
    const infoTime = (t) => {
      let ms = instante(t.getAttribute("datetime"));
      if (!Number.isFinite(ms)) ms = Date.parse(t.textContent);
      return { datetime: t.getAttribute("datetime"), title: t.getAttribute("title") || "", text: t.textContent.replace(/\s+/g, " ").trim(), ms };
    };
    const lee = (sel) => {
      const c = document.querySelector(sel);
      if (!c) return { existe: false, total: 0, items: [] };
      return {
        existe: true, total: itemsOf(c).length,
        items: itemsOf(c).map((el) => ({
          texto: el.textContent.replace(/\s+/g, " ").trim(), veces: [...el.querySelectorAll("time")].filter((t) => !esCaducidad(el, t)).length,
          times: [...el.querySelectorAll("time")].map(infoTime), visible: visible(el),
          cards: [...el.querySelectorAll("[data-card]")].map((b) => ({ steam: b.getAttribute("data-card"), texto: b.textContent.trim(), tag: b.tagName })),
        })),
      };
    };
    // La tarjeta o sección que envuelve a un elemento con id (por si el id es solo la lista).
    const region = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      return el.closest("article, section.card, .card, dialog article") || el;
    };
    const muestraInstante = (root, iso) => {
      if (!root) return false;
      const ms = Date.parse(iso);
      for (const t of root.querySelectorAll("time")) if (instante(t.getAttribute("datetime")) === ms) return true;
      const txt = root.textContent, d = new Date(ms);
      const dd = String(d.getDate()).padStart(2, "0"), mm = String(d.getMonth() + 1).padStart(2, "0");
      return txt.includes(`${dd}/${mm}/${d.getFullYear()}`) || txt.includes(`${d.getDate()}/${d.getMonth() + 1}/${d.getFullYear()}`);
    };
    window.__t = { norm, visible, instante, itemsOf, infoTime, lee, region, muestraInstante };
  });
}
const lee = (p, sel) => ev(p, (s) => window.__t.lee(s), sel);
const textoDe = (p, sel) => ev(p, (s) => (document.querySelector(s)?.textContent || "").replace(/\s+/g, " ").trim(), sel);

function llamaHistorial(p) {
  return p.calls.filter((c) => c.method === "GET" && c.path === "/api/servers/nexo-1/group-history")
    .map((c) => Object.fromEntries(new URL("http://panel.test" + c.search).searchParams));
}
// Cada hora de un cambio: <time datetime title> con la hora local visible y la UTC en el title.
function revisaHoras(check, item, etiqueta) {
  for (const t of item.times) {
    check(Number.isFinite(t.ms) && !!t.datetime, `${etiqueta}: cada hora debe ir en <time datetime> con un valor válido; hay ${JSON.stringify(t)}`);
    if (!Number.isFinite(t.ms)) continue;
    check(!!t.title, `${etiqueta}: la hora debe llevar title con la hora UTC; hay ${JSON.stringify(t)}`);
    if (t.title) check(t.title.includes(hm(t.ms, "UTC")), `${etiqueta}: el title debía llevar la hora UTC ${hm(t.ms, "UTC")}; hay title=${JSON.stringify(t.title)}`);
    check(t.text.includes(hm(t.ms, "Europe/Madrid")), `${etiqueta}: el texto visible debía llevar la hora local ${hm(t.ms, "Europe/Madrid")}; hay ${JSON.stringify(t.text)}`);
  }
}
// El texto del cambio sin sus horas (para exigir que diga algo en español aparte de la fecha).
function resto(item) {
  let s = item.texto;
  for (const t of item.times) s = s.replace(t.text, " ");
  return s.replace(/\s+/g, " ").trim();
}

// Incidencia de prueba con la regla group_online_limit, con la forma de las centrales de api.json
// (evidence como texto JSON) y los campos de evidence que pide el contrato.
const INCIDENCIA_SINCE = Date.parse("2026-12-21T08:00:00Z") / 1000;
const INCIDENCIA_CUENTAS = { open_critical: 0, open_warning: 1, open_info: 0 };
const INCIDENCIA = {
  id: 41, rule: "group_online_limit", severity: "warning", entity: { kind: "group", id: GRP.norte },
  title: "Máximo de jugadores por grupo",
  evidence: JSON.stringify({
    group_id: GRP.norte, group_name: "Los del Norte", limit: 11, minutes: 25, online: 14, peak: 17,
    since: INCIDENCIA_SINCE - 1500, checked_at: "2026-12-21T08:30:00Z",
    members: [{ steam64: STEAM.berto, name: "Berto Rivas" }, { steam64: STEAM.duna, name: "Duna Sol" }],
  }),
  state: "open", opened_at: INCIDENCIA_SINCE, opened_iso: "2026-12-21T08:00:00+00:00",
  updated_at: INCIDENCIA_SINCE + 1800, updated_iso: "2026-12-21T08:30:00+00:00",
  closed_at: null, closed_iso: null, closed_by: "", note: "",
  first_event_at: INCIDENCIA_SINCE, first_event_iso: "2026-12-21T08:00:00+00:00",
  last_event_at: INCIDENCIA_SINCE + 1800, last_event_iso: "2026-12-21T08:30:00+00:00",
  server_id: "nexo-1", source: "central",
};

// --- Con grupos-ejemplo.json: cinco grupos, uno disuelto y sus cambios en cuatro días ---------------
const HISTORY = "GET /api/servers/nexo-1/group-history";
const base = "GET /api/servers/nexo-1/", route = HISTORY, all = example[route];
const live = example.groups[0], gone = all.items[0], title = "Máximo de jugadores por grupo";
const groupButton = (id) => `button[data-group-card="${id}"]`;
const playerButton = (id) => `button[data-card="${id}"]`;
const card = "#group-history", feed = "#groups-history";
const changes = (root) => root + " [data-event-id]";
const focused = (page, selector) => page.evaluate((s) => document.activeElement.matches(s), selector);
const text = (page, selector) => page.locator(selector).innerText();
const ready = (page, root) => page.locator(changes(root)).first().waitFor({ state: "attached" });
function pageOf(url, items = all.items, size = 50) {
  const id = url.searchParams.get("group_id"), before = url.searchParams.get("before");
  const rows = items.filter((x) => (!id || x.group_id === id) && (!before || x.id < Number(before)));
  return { ...all, items: rows.slice(0, size), next_before: rows.length > size ? rows[size - 1].id : null };
}
function exampleState(s, groups = example.groups) {
  s.groups = copy(groups);
  s.counts.groups = groups.length;
  s.health.rcon.ok = true;
  Object.assign(s.players[0], { name: "Ana", dayz_name: "Ana", group_id: live.id, group_name: groups[0].name, role: "member", online: true });
  Object.assign(s.players[1], { group_id: "otro", group_name: "No disponible" });
  return s;
}
function answers(overrides = {}) {
  return {
    [base + "state"]: ({ recorded }) => exampleState(recorded),
    [route]: ({ url }) => pageOf(url),
    [base + "incidents"]: ({ recorded }) => ({ ...recorded, incidents: [example.incident] }),
    ...overrides,
  };
}
async function escapeDialog(p, selector = "#detail") {
  await p.page.locator(selector).waitFor(); // Si no se ha abierto, la prueba se para aquí en vez de dar por bueno el cierre.
  await p.page.keyboard.press("Escape");
  await p.page.locator(selector).waitFor({ state: "hidden" });
  // El navegador devuelve el foco al cerrar y el panel lo repite al llegar el evento «close»: hay que dejarlo pasar antes de pulsar otra cosa.
  await p.frame();
}
async function openGroups(p) {
  await p.page.waitForSelector("#players-body tr[data-player]", { state: "attached" });
  await p.tab("groups");
}
async function assertFits(page, check, selector) {
  const problems = await page.locator(selector).evaluate((root) => {
    // En un móvil, innerWidth crece con la página: el ancho de la pantalla lo da clientWidth.
    const bad = [], html = document.documentElement, width = html.clientWidth;
    if (root.scrollWidth > root.clientWidth + 1 || html.scrollWidth > width) bad.push("desbordamiento horizontal");
    for (const el of root.querySelectorAll("[data-group-card], .group-log button, .group-log summary, .group-online button, #jump-group-history, #group-query")) {
      const rect = el.getBoundingClientRect();
      if (!rect.height) continue;
      if (rect.height < (el.closest("p, td") ? 24 : 40) || parseFloat(getComputedStyle(el).fontSize) < 12 || rect.right > width + 1) bad.push(el.outerHTML.slice(0, 100));
    }
    return bad;
  });
  check(!problems.length, selector + " a ancho móvil: " + problems.join(", "));
}

bench("GRUPOS", async ({ open, part, recorded }) => {
  function snapshot({ groups = GRUPOS, players = JUGADORES } = {}) {
    const s = copy(recorded["GET /api/servers/nexo-1/state"].body);
    s.players = copy(players); s.groups = copy(groups);
    s.counts = { ...s.counts, players: players.length, groups: groups.length };
    return s;
  }
  const abrirGrupo = async (p, gid) => {
    // La ficha del grupo se abre desde la tabla de Grupos (botón con el nombre o data-group-card).
    await p.page.click(`#groups-body tr[data-group="${gid}"] button`);
    return p.until(async () => ev(p, () => !!document.querySelector("#detail")?.open && (document.querySelector("#detail")?.textContent || "").includes("Ficha de grupo")));
  };

  // ---------------------------------------------------------------------------------------------
  await part("G1", async (check) => {
    const p = await open({ answers: { "GET /api/servers/nexo-1/state": snapshot(), "GET /api/servers/nexo-1/group-history": historiador() } });
    await instalar(p);
    await p.tab("players");
    await p.page.waitForSelector("#players-body tr[data-player]");

    const t = await ev(p, ({ steam, aguilas }) => {
      const fila = (s) => document.querySelector(`#players-body tr[data-player="${s}"]`);
      const boton = (s) => fila(s)?.querySelector(`[data-group-card="${aguilas}"]`);
      const fj = fila(steam.javi);
      const fx = fila(steam.xss);
      return {
        ana: { fila: !!fila(steam.ana), boton: !!boton(steam.ana), texto: (boton(steam.ana)?.textContent || "").trim() },
        hugo: { boton: !!boton(steam.hugo), texto: (boton(steam.hugo)?.textContent || "").trim() },
        javi: { fila: !!fj, texto: (fj?.textContent || ""), tarjetas: fj ? fj.querySelectorAll("[data-group-card]").length : -1, clics: fj ? [...fj.querySelectorAll("button, a")].filter((b) => window.__t.norm(b.textContent).includes("grupo fantasma")).length : -1 },
        xss: { fila: !!fx, texto: (fx?.textContent || ""), ejecutada: typeof window.__xss !== "undefined" },
      };
    }, { steam: STEAM, aguilas: GRP.aguilas });

    check(p.count(HISTORY) === 0, "leer Jugadores no debía pedir el historial de grupos");
    check(t.ana.fila, "no está la fila de Ana en #players-body");
    check(t.ana.boton && t.ana.texto.includes("Los Águilas"), `en Jugadores se esperaba un botón [data-group-card="${GRP.aguilas}"] con «Los Águilas» en la fila de Ana; hay boton=${t.ana.boton} texto=${JSON.stringify(t.ana.texto)}`);
    check(t.javi.fila && t.javi.texto.includes("Grupo Fantasma") && t.javi.tarjetas === 0 && t.javi.clics === 0, `el jugador con un grupo que no está en groups[] debía ver «Grupo Fantasma» como texto normal (sin [data-group-card] ni botón/enlace); hay ${JSON.stringify({ tarjetas: t.javi.tarjetas, clics: t.javi.clics, tiene: t.javi.texto.includes("Grupo Fantasma") })}`);
    check(t.xss.texto.includes(XSS) && !t.xss.ejecutada, `el nombre malicioso debía leerse tal cual en Jugadores y no ejecutarse; hay ejecutada=${t.xss.ejecutada} texto=${JSON.stringify(t.xss.texto.slice(0, 160))}`);

    if (t.ana.boton) {
      // 1) Con ratón, desde la tabla de Jugadores.
      await p.page.click(`#players-body tr[data-player="${STEAM.ana}"] [data-group-card="${GRP.aguilas}"]`);
      await p.until(async () => ev(p, () => !!document.querySelector("#detail")?.open));
      const det = await ev(p, () => ({ open: !!document.querySelector("#detail")?.open, kind: document.querySelector("#detail-kind")?.textContent.trim() || "", title: document.querySelector("#detail-title")?.textContent.trim() || "" }));
      check(det.open && det.kind === "Ficha de grupo" && det.title === "Los Águilas", `al pulsar el grupo se esperaba #detail abierto con «Ficha de grupo» y «Los Águilas»; hay ${JSON.stringify(det)}`);
      check(!p.count(`GET /api/servers/nexo-1/players/${STEAM.ana}/identity`), "pulsar el grupo no debía abrir también la ficha del jugador");
      await p.page.click("#detail-close");
      await p.until(async () => !(await ev(p, () => document.querySelector("#detail")?.open)));
      await p.until(async () => ev(p, (gid) => { const a = document.activeElement; return a?.getAttribute?.("data-group-card") === gid && !!a?.closest?.("#players-body"); }, GRP.aguilas));
      const foco = await ev(p, () => { const a = document.activeElement; return { grupo: a?.getAttribute?.("data-group-card") || "", enTabla: !!a?.closest?.("#players-body"), tag: a?.tagName || "" }; });
      check(foco.grupo === GRP.aguilas && foco.enTabla, `al cerrar la ficha el foco debía volver al botón [data-group-card="${GRP.aguilas}"] que la abrió en Jugadores; está en ${JSON.stringify(foco)}`);
    }
    if (t.hugo.boton) {
      // 2) Con teclado: Intro sobre el botón abre; Escape cierra y devuelve el foco.
      await ev(p, ({ steam, gid }) => document.querySelector(`#players-body tr[data-player="${steam.hugo}"] [data-group-card="${gid}"]`).focus(), { steam: STEAM, gid: GRP.aguilas });
      await p.page.keyboard.press("Enter");
      const abierto = await p.until(async () => ev(p, () => !!document.querySelector("#detail")?.open && (document.querySelector("#detail")?.textContent || "").includes("Ficha de grupo")));
      check(abierto, "con Intro sobre el botón del grupo (fila de Hugo) se esperaba abrir la ficha del grupo; no se abrió");
      await p.page.keyboard.press("Escape");
      await p.until(async () => !(await ev(p, () => document.querySelector("#detail")?.open)));
      await p.until(async () => ev(p, () => { const a = document.activeElement; return !!a?.getAttribute?.("data-group-card") && !!a?.closest?.("#players-body"); }));
      const foco2 = await ev(p, () => { const a = document.activeElement; return { grupo: a?.getAttribute?.("data-group-card") || "", enTabla: !!a?.closest?.("#players-body") }; });
      check(foco2.grupo === GRP.aguilas && foco2.enTabla, `al cerrar con Escape el foco debía volver al botón del grupo (fila de Hugo); está en ${JSON.stringify(foco2)}`);
    }
    // 3) Desde la ficha del jugador, sin soltar el teclado. Al cerrar, el foco vuelve a quien abrió la primera ficha.
    const enlace = `#players-body [data-card="${STEAM.ana}"]`, enFicha = `#detail [data-group-card="${GRP.aguilas}"]`;
    const hayFicha = await p.page.locator(enlace).count() > 0;
    check(hayFicha, "no hay enlace [data-card] a la ficha de Ana en Jugadores");
    if (hayFicha) {
      await p.page.focus(enlace);
      await p.page.keyboard.press("Enter");
      await p.page.waitForSelector("#detail[open]");
      const ficha = await ev(p, (s) => { const b = document.querySelector(s); return { boton: !!b, texto: (b?.textContent || "").trim() }; }, enFicha);
      check(ficha.boton && ficha.texto.includes("Los Águilas"), `en la ficha de Ana se esperaba un botón [data-group-card="${GRP.aguilas}"] con «Los Águilas»; hay ${JSON.stringify(ficha)}`);
      if (ficha.boton) {
        await p.page.focus(enFicha);
        check(await p.page.locator(enFicha).evaluate((b) => getComputedStyle(b).outlineStyle !== "none"), "el botón del grupo en la ficha no enseña el recuadro del teclado");
        await p.page.keyboard.press("Space");
        await ready(p.page, card);
        check(await text(p.page, "#detail-kind") === "Ficha de grupo" && await text(p.page, "#detail-title") === "Los Águilas", "con la barra espaciadora sobre el grupo de la ficha se esperaba su ficha de grupo");
        check(await focused(p.page, "#detail-close"), "al cambiar de ficha con el teclado el foco debía ir a #detail-close");
        await escapeDialog(p);
        check(await p.until(() => focused(p.page, enlace)), "al cerrar, el foco debía volver al enlace de Ana, que abrió la primera ficha");
      } else await escapeDialog(p);
      // La ficha del jugador cuyo grupo no existe: nombre como texto normal, sin botón de grupo.
      await ev(p, ({ javi }) => document.querySelector(`#players-body [data-card="${javi}"]`)?.click(), { javi: STEAM.javi });
      await p.until(async () => ev(p, () => !!document.querySelector("#detail")?.open && (document.querySelector("#detail")?.textContent || "").includes("Javi Muro")));
      const sin = await ev(p, () => { const d = document.querySelector("#detail"); return { botones: d?.querySelectorAll("[data-group-card]").length ?? -1, texto: (d?.textContent || "").replace(/\s+/g, " ").trim() }; });
      check(sin.botones === 0 && sin.texto.includes("Grupo Fantasma"), `la ficha de Javi (grupo fuera de groups[]) debía enseñar «Grupo Fantasma» como texto normal y sin [data-group-card]; hay botones=${sin.botones} tiene=${sin.texto.includes("Grupo Fantasma")} ${JSON.stringify(sin.texto.slice(0, 120))}`);
      await p.page.click("#detail-close").catch(() => {});
    }
    await p.close();
  });

  // ---------------------------------------------------------------------------------------------
  await part("G2", async (check) => {
    const nuevo = grupo("grp-norte-7", "Norte Salvaje", "", "", [], 1);
    const p = await open({ clock: true, answers: {
      "GET /api/servers/nexo-1/state": ({ n }) => (n >= 2 ? snapshot({ groups: [...GRUPOS, nuevo] }) : snapshot()),
      "GET /api/servers/nexo-1/group-history": historiador(),
    } });
    await instalar(p);
    await p.tab("groups");
    await p.page.waitForSelector("#groups-body tr[data-group]");

    const campo = await ev(p, () => {
      const input = document.querySelector("#group-query");
      if (!input) return { existe: false };
      const etiqueta = [input.getAttribute("aria-label") || "",
        input.getAttribute("aria-labelledby") ? (document.getElementById(input.getAttribute("aria-labelledby"))?.textContent || "") : "",
        input.closest("label")?.textContent || "",
        document.querySelector(`label[for="${input.id}"]`)?.textContent || ""].join(" ").replace(/\s+/g, " ").trim();
      return { existe: true, tipo: input.getAttribute("type"), etiqueta, enVista: !!input.closest("#tab-groups") };
    });
    check(campo.existe && campo.enVista, "la vista Grupos no tiene el campo #group-query");
    check(campo.existe && campo.tipo === "search", `#group-query debe ser type=search; es ${JSON.stringify(campo.tipo)}`);
    check(campo.existe && norm(campo.etiqueta).includes("buscar grupo o jugador"), `#group-query debe tener la etiqueta «Buscar grupo o jugador»; tiene ${JSON.stringify(campo.etiqueta)}`);
    if (!campo.existe) return;

    const estado = () => ev(p, () => {
      const body = document.querySelector("#groups-body");
      const filas = body ? [...body.querySelectorAll("tr")].filter((tr) => !tr.querySelector("td.empty") && window.__t.visible(tr)) : [];
      return {
        textos: filas.map((tr) => tr.textContent.replace(/\s+/g, " ").trim()),
        cuerpo: (body?.textContent || "").replace(/\s+/g, " ").trim(),
        cuenta: (document.querySelector("#groups-count")?.textContent || "").trim(),
        valor: document.querySelector("#group-query")?.value,
        foco: document.activeElement?.id || document.activeElement?.tagName || "",
        xss: typeof window.__xss !== "undefined",
      };
    });
    const buscar = async (q) => { await p.page.fill("#group-query", q); await p.page.waitForTimeout(40); return estado(); };

    const inicial = await estado();
    check(inicial.textos.length === 6, `sin búsqueda se esperaban los 6 grupos en #groups-body; hay ${inicial.textos.length}`);
    check(inicial.cuerpo.includes(XSS) && !inicial.xss, `el grupo con nombre malicioso debía leerse tal cual y no ejecutarse; hay xss=${inicial.xss} texto=${JSON.stringify(inicial.cuerpo.slice(0, 200))}`);

    // Búsquedas: nombre (con y sin acento, en mayúsculas), id, miembro y Steam64.
    const casos = [
      ["aguilas", GRP.aguilas], ["LOS ÁGUILAS", GRP.aguilas], ["AGUILAS", GRP.aguilas],
      ["grp-fuego-4", GRP.fuego], ["GRP-FUEGO-4", GRP.fuego],
      ["carla", GRP.aguilas], ["ÁVILA", GRP.aguilas], ["76561191000000202", GRP.aguilas],
      ["sur", GRP.sur], ["pez", GRP.sur],
    ];
    for (const [q, gid] of casos) {
      const e = await buscar(q);
      const texto = e.textos[0] || "";
      check(e.textos.length === 1 && (norm(texto).includes(norm(NOMBRE_GRUPO[gid])) || q === GRP.fuego), `la búsqueda «${q}» debía dejar solo el grupo ${gid} (${NOMBRE_GRUPO[gid].slice(0, 20)}); hay ${e.textos.length} fila(s): ${JSON.stringify(e.textos.map((x) => x.slice(0, 50)))}`);
      check(new RegExp(`(^|\\D)1(\\D|$)`).test(e.cuenta) && new RegExp(`(^|\\D)6(\\D|$)`).test(e.cuenta), `con la búsqueda «${q}» #groups-count debía decir 1 de 6; dice ${JSON.stringify(e.cuenta)}`);
      if (["carla", "ÁVILA", "76561191000000202"].includes(q)) check(texto.includes("Carla Ávila"), `el grupo que coincide solo por su miembro «Carla Ávila» (búsqueda «${q}») debía decir qué miembro coincide en la fila; fila: ${JSON.stringify(texto)}`);
      if (q === "sur") check(!texto.includes("Sur Pez"), `si el grupo coincide por su nombre («sur» → Sur Extremo), la fila no debía presentar al miembro «Sur Pez» como coincidencia; fila: ${JSON.stringify(texto)}`);
      if (q === "pez") check(texto.includes("Sur Pez"), `el grupo que solo coincide por el miembro «Sur Pez» debía nombrarlo en la fila; fila: ${JSON.stringify(texto)}`);
    }
    // Escape vacía la búsqueda.
    await p.page.fill("#group-query", "aguilas");
    await p.page.focus("#group-query");
    await p.page.keyboard.press("Escape");
    await p.page.waitForTimeout(60);
    const trasEsc = await estado();
    check(trasEsc.valor === "" && trasEsc.textos.length === 6 && trasEsc.cuenta === "6", `Escape debía vaciar #group-query y dejar los 6 grupos; hay valor=${JSON.stringify(trasEsc.valor)} filas=${trasEsc.textos.length} cuenta=${JSON.stringify(trasEsc.cuenta)}`);
    check(trasEsc.foco === "group-query", `tras Escape el foco debía seguir en #group-query; está en ${JSON.stringify(trasEsc.foco)}`);
    // Sin resultados.
    const vacio = await buscar("zzzz");
    check(vacio.textos.length === 0 && vacio.cuerpo.includes("Ningún grupo coincide con la búsqueda."), `sin resultados se esperaba «Ningún grupo coincide con la búsqueda.»; hay filas=${vacio.textos.length} texto=${JSON.stringify(vacio.cuerpo.slice(0, 120))}`);
    check(vacio.cuenta === "0 de 6", `sin resultados #groups-count debía decir «0 de 6»; dice ${JSON.stringify(vacio.cuenta)}`);
    check(p.count(HISTORY) === 1, `buscar no debía volver a pedir el historial; peticiones: ${p.count(HISTORY)}`);
    // Con el reloj congelado: el filtro y el foco siguen con datos nuevos.
    await p.page.fill("#group-query", "norte");
    await p.page.focus("#group-query");
    const antes = await estado();
    check(antes.textos.length === 1, `la búsqueda «norte» debía dejar 1 grupo; hay ${antes.textos.length}`);
    await p.advance(16000);
    // El refresco del panel es asíncrono: se espera a que llegue y se pinte el dato nuevo.
    await p.until(async () => p.count("GET /api/servers/nexo-1/state") >= 2);
    await p.until(async () => ev(p, () => (document.querySelector("#groups-body")?.textContent || "").includes("Norte Salvaje")));
    const despues = await estado();
    const nState = p.count("GET /api/servers/nexo-1/state");
    check(nState >= 2, `tras 16 s con el reloj congelado se esperaba una nueva petición de /state; hay ${nState}`);
    check(despues.valor === "norte", `tras 16 s el filtro debía seguir puesto; #group-query vale ${JSON.stringify(despues.valor)}`);
    check(despues.foco === "group-query", `tras 16 s el foco debía seguir en #group-query; está en ${JSON.stringify(despues.foco)}`);
    check(despues.textos.length === 2 && despues.textos.some((x) => x.includes("Los del Norte")) && despues.textos.some((x) => x.includes("Norte Salvaje")), `tras 16 s, con el filtro «norte» y el grupo nuevo, se esperaban 2 filas (Los del Norte y Norte Salvaje); hay ${JSON.stringify(despues.textos.map((x) => x.slice(0, 40)))}`);
    check(/2/.test(despues.cuenta) && /7/.test(despues.cuenta), `#groups-count debía decir 2 de 7 tras llegar el grupo nuevo; dice ${JSON.stringify(despues.cuenta)}`);
    await p.close();
  });

  // ---------------------------------------------------------------------------------------------
  await part("G3", async (check) => {
    // El segundo /state trae un jugador más: así se sabe que el refresco de los 16 s ya se ha pintado.
    const conZoe = snapshot({ players: [...JUGADORES, jugador("76561191000000113", "Zoe Tardía", GRP.norte, "Los del Norte", "member")] });
    const p = await open({ clock: true, answers: {
      "GET /api/servers/nexo-1/state": ({ n }) => (n >= 2 ? conZoe : snapshot()),
      "GET /api/servers/nexo-1/group-history": historiador(),
    } });
    await instalar(p);
    await p.tab("groups");
    await p.page.waitForSelector("#groups-body tr[data-group]");
    const abierta = await abrirGrupo(p, GRP.aguilas);
    check(abierta, "la ficha del grupo no se abrió desde la tabla de Grupos");
    const hay = await p.until(async () => ev(p, () => !!document.querySelector("#group-history")));
    check(hay, "la ficha del grupo no tiene #group-history (el historial del contrato)");
    if (!hay) { await p.close(); return; }
    await p.until(async () => (await lee(p, "#group-history")).total === 6);
    let r = await lee(p, "#group-history");
    check(r.total === 6, `la primera página del historial debía traer 6 cambios; #group-history tiene ${r.total}`);
    // Primera petición: el historial del grupo, sin before (las del servidor no llevan group_id).
    const soloGrupo = () => llamaHistorial(p).filter((q) => q.group_id === GRP.aguilas);
    let L = soloGrupo(p);
    check(L.length === 1, `al abrir la ficha se esperaba 1 petición a group-history del grupo; hay ${L.length}: ${JSON.stringify(L)}`);
    check(L[0] && L[0].group_id === GRP.aguilas && !L[0].before, `la primera petición debía llevar group_id=${GRP.aguilas} y sin before; lleva ${JSON.stringify(L[0])}`);
    check(L[0] && !L[0].steam64, `la petición del historial de un grupo no debía llevar steam64; lleva ${JSON.stringify(L[0])}`);
    const hayMas = () => ev(p, () => { const b = document.querySelector("#group-history-more"); return !!b && window.__t.visible(b); });
    check(await hayMas(), "tras la primera página (next_before 101) debía verse el botón #group-history-more");
    if (!(await hayMas())) { await p.close(); return; }
    // Segunda página: before=101.
    await p.page.click("#group-history-more");
    await p.until(async () => (await lee(p, "#group-history")).total >= 9);
    L = soloGrupo(p);
    check(L.length === 2 && L[1].before === "101" && L[1].group_id === GRP.aguilas, `la segunda página debía pedirse con before=101 y group_id=${GRP.aguilas}; peticiones: ${JSON.stringify(L)}`);
    r = await lee(p, "#group-history");
    check(r.total === 9, `tras la segunda página se esperaban 9 cambios; hay ${r.total}`);
    check(await hayMas(), "tras la segunda página (next_before 51) debía seguir #group-history-more");
    if (await hayMas()) {
      // Tercera página: before=51, next_before null.
      await p.page.click("#group-history-more");
      await p.until(async () => (await lee(p, "#group-history")).total >= 10);
    }
    L = soloGrupo(p);
    check(L.length === 3 && L[2].before === "51" && L[2].group_id === GRP.aguilas, `la tercera página debía pedirse con before=51 y group_id=${GRP.aguilas}; peticiones: ${JSON.stringify(L)}`);
    const r3 = await lee(p, "#group-history");
    check(r3.total === 10, `tras las tres páginas se esperaban 10 cambios; hay ${r3.total}`);
    const fuera = await p.until(async () => ev(p, () => { const b = document.querySelector("#group-history-more"); return !b || !window.__t.visible(b); }));
    check(fuera, "sin más páginas (next_before null) #group-history-more debía desaparecer; sigue a la vista");

    // Orden (del más nuevo al más viejo), horas y texto de cada tipo de cambio.
    const esperado = [
      { nombres: ["Hugo Cielo"], card: STEAM.hugo },
      { nombres: ["Marta Sal"], card: STEAM.marta },
      { nombres: ["Ana Águila"], card: STEAM.ana },
      { nombres: ["Ana Águila"], card: STEAM.ana },
      { nombres: ["Los Halcones", "Los Águilas"] },
      { numeros: [/\b2\b/, /\b3\b/] },
      { palabras: [/bandera/i] },
      { palabras: [/bandera/i] },
      {},
      { nombres: ["Carla Ávila"], card: STEAM.carla },
    ];
    for (let i = 0; i < HIST_AGUILAS_TODO.length; i++) {
      const ex = HIST_AGUILAS_TODO[i], it = r3.items[i], e = esperado[i];
      if (!it) { check(false, `falta el ${i + 1}º cambio (${ex.kind}, ${ex.at}) en #group-history`); continue; }
      check(it.times.some((t) => t.ms === Date.parse(ex.at)), `el ${i + 1}º cambio debía ser ${ex.kind} de ${ex.at} (del más nuevo al más viejo); hay ${JSON.stringify(it.texto.slice(0, 90))} con horas ${JSON.stringify(it.times.map((t) => t.datetime))}`);
      check(it.veces === 1, `el cambio ${ex.kind} sin not_before debía llevar 1 <time>; lleva ${it.veces}`);
      revisaHoras(check, it, `cambio ${ex.kind} (${ex.at})`);
      for (const n of e.nombres || []) check(it.texto.includes(n), `el texto del cambio ${ex.kind} debía nombrar «${n}»; cambio: ${JSON.stringify(it.texto.slice(0, 140))}`);
      for (const re of e.numeros || []) check(re.test(it.texto), `el texto del cambio ${ex.kind} debía nombrar los dos niveles; cambio: ${JSON.stringify(it.texto.slice(0, 140))}`);
      for (const re of e.palabras || []) check(re.test(it.texto), `el texto del cambio ${ex.kind} debía ser claro en español sobre la bandera; cambio: ${JSON.stringify(it.texto.slice(0, 140))}`);
      if (e.card) check(it.cards.some((c) => c.steam === e.card), `el jugador del cambio ${ex.kind} debía ser un enlace a su ficha [data-card="${e.card}"]; hay ${JSON.stringify(it.cards)}`);
      check(resto(it).length >= 6, `el cambio ${ex.kind} debía llevar un texto en español aparte de la hora; cambio: ${JSON.stringify(it.texto.slice(0, 140))}`);
    }
    // Ninguno repetido (los nombres aparecen tantas veces como cambios hablan de ellos).
    const todo = r3.items.map((i) => i.texto).join(" ‖ ");
    for (const [nombre, veces] of [["Hugo Cielo", 1], ["Marta Sal", 1], ["Carla Ávila", 1], ["Ana Águila", 2]]) {
      const n = todo.split(nombre).length - 1;
      check(n === veces, `«${nombre}» debía aparecer ${veces} vez/veces en el historial (sin cambios repetidos); aparece ${n}`);
    }
    // 16 s con el reloj congelado: sigue todo cargado y el foco donde estaba.
    const enfocado = await ev(p, ({ steam }) => { const b = document.querySelector(`#group-history [data-card="${steam}"]`); if (!b) return false; b.focus(); return document.activeElement === b; }, { steam: STEAM.carla });
    check(enfocado, "no se encontró el enlace de Carla Ávila (página 3) en #group-history para poner el foco");
    if (enfocado) {
      await p.advance(16000);
      await p.page.waitForSelector("#refresh[aria-busy]", { state: "detached" });
      const r4 = await lee(p, "#group-history");
      check(p.count("GET /api/servers/nexo-1/state") >= 2, `tras 16 s con el reloj congelado se esperaba una nueva petición de /state; hay ${p.count("GET /api/servers/nexo-1/state")}`);
      check(r4.total === 10, `tras 16 s de refresco el historial debía seguir con los 10 cambios; hay ${r4.total}`);
      check(r4.items.every((i) => i.times.some((t) => Number.isFinite(t.ms))), "tras 16 s los cambios debían conservar sus horas");
      const foco = await ev(p, () => { const a = document.activeElement; return { steam: a?.getAttribute?.("data-card") || "", enHistorial: !!a?.closest?.("#group-history") }; });
      check(foco.steam === STEAM.carla && foco.enHistorial, `tras 16 s el foco debía seguir en el enlace de Carla Ávila dentro de #group-history; está en ${JSON.stringify(foco)}`);
      const mas = await ev(p, () => { const b = document.querySelector("#group-history-more"); return !!b && window.__t.visible(b); });
      check(!mas, "tras 16 s sin más páginas, #group-history-more no debía volver a aparecer");
    }
    // El jugador del historial abre su ficha.
    const clic = await ev(p, ({ steam }) => { const b = document.querySelector(`#group-history [data-card="${steam}"]`); if (!b) return false; b.click(); return true; }, { steam: STEAM.hugo });
    if (clic) {
      const ok = await p.until(async () => ev(p, () => { const d = document.querySelector("#detail"); return !!d?.open && (document.querySelector("#detail-kind")?.textContent || "").includes("Ficha de jugador"); }));
      const t = await textoDe(p, "#detail");
      check(ok && t.includes("Hugo Cielo"), `pulsar el jugador del historial debía abrir su ficha (Ficha de jugador con «Hugo Cielo»); hay ${JSON.stringify(t.slice(0, 140))}`);
    }
    await p.close();
  });

  // ---------------------------------------------------------------------------------------------
  await part("G4", async (check) => {
    const p = await open({ clock: true, answers: {
      "GET /api/servers/nexo-1/state": snapshot(),
      "GET /api/servers/nexo-1/group-history": historiador(),
    } });
    await instalar(p);
    await p.tab("groups");
    const hay = await p.until(async () => ev(p, () => !!document.querySelector("#groups-history")));
    check(hay, "la vista Grupos no tiene la tarjeta #groups-history");
    if (!hay) { await p.close(); return; }
    await p.until(async () => (await lee(p, "#groups-history")).total >= 6);
    const r = await lee(p, "#groups-history");
    check(r.total === 6, `#groups-history debía enseñar los 6 cambios de la primera página; hay ${r.total}`);
    const todo = r.items.map((i) => i.texto).join(" ‖ ");
    for (const n of ["Los del Norte", "Los Águilas", "Grupo Ocaso"]) check(todo.includes(n), `#groups-history debía traer cambios del grupo «${n}»; texto: ${JSON.stringify(todo.slice(0, 220))}`);
    const L0 = llamaHistorial(p);
    check(L0.length >= 1 && !L0[0].group_id, `la primera petición de #groups-history debía ser de todos los grupos (sin group_id); lleva ${JSON.stringify(L0[0])}`);
    // Mismo formato que G3: hora y texto que nombra a quien toca, jugadores como enlaces.
    const esperado = [
      { at: "2026-12-21T13:00:00Z", nombres: ["Duna Sol"], card: STEAM.duna, veces: 2 },
      { at: "2026-12-20T21:15:00Z", numeros: [/\b1\b/, /\b2\b/], veces: 1 },
      { at: "2026-12-20T10:00:00Z", nombres: ["Hugo Cielo"], card: STEAM.hugo, veces: 1 },
      { at: "2026-12-19T17:45:00Z", nombres: ["Grupo Ocaso"], veces: 2 },
      { at: "2026-12-18T09:30:00Z", nombres: ["Rosa Tenaz"], card: STEAM.rosa, veces: 1 },
      { at: "2026-12-17T09:30:00Z", nombres: ["Ana Águila"], card: STEAM.ana, veces: 1 },
    ];
    for (let i = 0; i < esperado.length; i++) {
      const ex = esperado[i], it = r.items[i];
      if (!it) { check(false, `falta el ${i + 1}º cambio de #groups-history (${ex.at})`); continue; }
      check(it.times.some((t) => t.ms === Date.parse(ex.at)), `el ${i + 1}º cambio de #groups-history debía tener la hora ${ex.at}; hay ${JSON.stringify(it.texto.slice(0, 90))} con horas ${JSON.stringify(it.times.map((t) => t.datetime))}`);
      check(it.veces === ex.veces, `el cambio ${ex.at} debía llevar ${ex.veces} <time>; lleva ${it.veces}`);
      revisaHoras(check, it, `cambio del servidor ${ex.at}`);
      for (const n of ex.nombres || []) check(it.texto.includes(n), `el texto del cambio ${ex.at} debía nombrar «${n}»; cambio: ${JSON.stringify(it.texto.slice(0, 140))}`);
      for (const re of ex.numeros || []) check(re.test(it.texto), `el texto del cambio ${ex.at} debía nombrar los dos niveles; cambio: ${JSON.stringify(it.texto.slice(0, 140))}`);
      if (ex.card) check(it.cards.some((c) => c.steam === ex.card), `el jugador del cambio ${ex.at} debía ser un enlace a su ficha [data-card="${ex.card}"]; hay ${JSON.stringify(it.cards)}`);
      check(resto(it).length >= 6, `el cambio ${ex.at} debía llevar un texto en español aparte de la hora; cambio: ${JSON.stringify(it.texto.slice(0, 140))}`);
    }
    // El nombre del grupo disuelto abre su ficha, que dice su nombre, «Grupo disuelto» y su historial.
    const abrible = await ev(p, () => {
      const c = document.querySelector("#groups-history");
      const cand = [...c.querySelectorAll("button, a, [role=button], [data-group-card]")].filter((el) => window.__t.visible(el) && window.__t.norm(el.textContent).includes("grupo ocaso"));
      if (!cand.length) return { pulsado: false };
      cand[0].click();
      return { pulsado: true, tag: cand[0].tagName };
    });
    check(abrible.pulsado, "en #groups-history el nombre del grupo disuelto «Grupo Ocaso» debía poder pulsarse para abrir su ficha");
    if (abrible.pulsado) {
      await p.until(async () => ev(p, () => { const d = document.querySelector("#detail"); const h = d?.querySelector("#group-history"); return !!d?.open && !!h && h.querySelectorAll("time").length >= 2; }));
      const det = await ev(p, () => { const d = document.querySelector("#detail"), h = d?.querySelector("#group-history"); return { open: !!d?.open, texto: (d?.textContent || "").replace(/\s+/g, " ").trim(), historia: !!h, horas: h ? h.querySelectorAll("time").length : 0 }; });
      check(det.open && det.texto.includes("Grupo Ocaso"), `la ficha del grupo disuelto debía abrirse con su nombre «Grupo Ocaso»; hay ${JSON.stringify(det.texto.slice(0, 140))}`);
      check(det.texto.includes("Grupo disuelto"), `la ficha del grupo disuelto debía decir «Grupo disuelto»; hay ${JSON.stringify(det.texto.slice(0, 200))}`);
      check(det.historia && det.horas >= 2, `la ficha del grupo disuelto debía enseñar su historial (#group-history con sus cambios); hay historia=${det.historia} horas=${det.horas}`);
      const L2 = llamaHistorial(p);
      check(L2.some((l) => l.group_id === GRP.ocaso), `al abrir el grupo disuelto debía pedirse group-history con group_id=${GRP.ocaso}; peticiones: ${JSON.stringify(L2)}`);
      await p.page.click("#detail-close").catch(() => {});
      await p.until(async () => !(await ev(p, () => document.querySelector("#detail")?.open)));
    }
    // La búsqueda de G2 también filtra #groups-history entre lo cargado.
    await p.page.fill("#group-query", "ocaso");
    await p.page.waitForTimeout(60);
    const filtrado = await lee(p, "#groups-history");
    const vis = filtrado.items.filter((i) => i.visible);
    check(vis.length === 2 && vis.every((i) => norm(i.texto).includes("grupo ocaso")), `con la búsqueda «ocaso», #groups-history debía dejar solo los 2 cambios de Grupo Ocaso; quedan ${vis.length}: ${JSON.stringify(vis.map((i) => i.texto.slice(0, 50)))}`);
    check(vis.every((i) => !i.texto.includes("Duna Sol") && !i.texto.includes("Hugo Cielo")), "con la búsqueda «ocaso» no debían verse cambios de otros grupos en #groups-history");
    await p.page.focus("#group-query");
    await p.page.keyboard.press("Escape");
    await p.page.waitForTimeout(60);
    const tras = await lee(p, "#groups-history");
    const vis2 = tras.items.filter((i) => i.visible);
    check(vis2.length === 6, `al vaciar la búsqueda con Escape debían volver los 6 cambios a #groups-history; hay ${vis2.length}`);
    await p.close();
  });

  // ---------------------------------------------------------------------------------------------
  await part("G5", async (check) => {
    const p = await open({ answers: { "GET /api/servers/nexo-1/state": snapshot(), "GET /api/servers/nexo-1/group-history": historiador() } });
    await instalar(p);
    await p.tab("groups");
    const hay = await p.until(async () => (await lee(p, "#groups-history")).total >= 4);
    check(hay, "no se cargó #groups-history con cambios para comprobar la hora aproximada");
    if (!hay) { await p.close(); return; }
    const r = await lee(p, "#groups-history");
    const conAprox = r.items.find((i) => i.texto.includes("Duna Sol"));
    const exacto = r.items.find((i) => i.texto.includes("Hugo Cielo"));
    check(!!conAprox, `se esperaba el cambio de «Duna Sol» (con not_before) en #groups-history; hay ${JSON.stringify(r.items.map((i) => i.texto.slice(0, 40)))}`);
    check(!!exacto, `se esperaba el cambio de «Hugo Cielo» (sin not_before) en #groups-history; hay ${JSON.stringify(r.items.map((i) => i.texto.slice(0, 40)))}`);
    if (conAprox) {
      check(conAprox.veces === 2, `con not_before el cambio debía enseñar dos <time> (entre … y …); hay ${conAprox.veces} en ${JSON.stringify(conAprox.texto.slice(0, 120))}`);
      check(norm(conAprox.texto).includes("entre"), `con not_before el texto debía decir «entre … y …»; hay ${JSON.stringify(conAprox.texto.slice(0, 160))}`);
      const ms = conAprox.times.map((t) => t.ms).sort((a, b) => a - b);
      const esp = [Date.parse("2026-12-21T12:10:00Z"), Date.parse("2026-12-21T13:00:00Z")].sort((a, b) => a - b);
      check(ms.length === 2 && ms[0] === esp[0] && ms[1] === esp[1], `las dos horas debían ser not_before (12:10 UTC) y at (13:00 UTC); hay ${JSON.stringify(conAprox.times.map((t) => t.datetime))}`);
      revisaHoras(check, conAprox, "cambio con not_before (Duna Sol)");
    }
    if (exacto) {
      check(exacto.veces === 1, `sin not_before el cambio debía enseñar un solo <time>; hay ${exacto.veces}`);
      check(exacto.times[0] && exacto.times[0].ms === Date.parse("2026-12-20T10:00:00Z"), `la hora del cambio sin not_before debía ser 2026-12-20T10:00:00Z; hay ${JSON.stringify(exacto.times.map((t) => t.datetime))}`);
      revisaHoras(check, exacto, "cambio sin not_before (Hugo Cielo)");
    }
    await p.close();
  });

  // ---------------------------------------------------------------------------------------------
  await part("G6", async (check) => {
    const NO_CAMBIOS = /no hay cambios|sin cambios|ning[uú]n cambio/i;
    // (a) Vacío con started_at: dice que no hay cambios y desde cuándo se miran.
    {
      const p = await open({ clock: true, answers: { "GET /api/servers/nexo-1/state": snapshot(), "GET /api/servers/nexo-1/group-history": { server_id: "nexo-1", started_at: STARTED, items: [], next_before: null } } });
      await instalar(p);
      await p.tab("groups");
      await p.until(async () => ev(p, (iso) => /no hay cambios|sin cambios|ning[uú]n cambio/i.test(window.__t.region("#groups-history")?.textContent || ""), STARTED));
      const reg = await ev(p, (iso) => { const r = window.__t.region("#groups-history"); return r ? { existe: true, texto: r.textContent.replace(/\s+/g, " ").trim(), desde: window.__t.muestraInstante(r, iso) } : { existe: false, texto: "" }; }, STARTED);
      check(reg.existe, "la vista Grupos no tiene #groups-history");
      check(NO_CAMBIOS.test(reg.texto), `sin cambios y con started_at, #groups-history debía avisar de que no hay cambios; texto: ${JSON.stringify(reg.texto)}`);
      check(reg.desde && await p.page.locator(`#groups-history time[datetime^="${STARTED.slice(0, 19)}"][title*=UTC]`).count() === 1, `sin cambios debía decir desde cuándo se miran (started_at ${STARTED}), con la hora UTC en el title; texto: ${JSON.stringify(reg.texto)}`);
      if (reg.existe) {
        const abierta = await abrirGrupo(p, GRP.aguilas);
        const hayH = abierta && await p.until(async () => ev(p, () => !!document.querySelector("#group-history")));
        if (hayH) {
          await p.until(async () => ev(p, () => /no hay cambios|sin cambios|ning[uú]n cambio/i.test(window.__t.region("#group-history")?.textContent || "")));
          const g = await ev(p, (iso) => { const r = window.__t.region("#group-history"); return r ? { texto: r.textContent.replace(/\s+/g, " ").trim(), desde: window.__t.muestraInstante(r, iso) } : null; }, STARTED);
          check(NO_CAMBIOS.test(g?.texto || ""), `la ficha del grupo sin cambios debía avisar de que no hay cambios; texto: ${JSON.stringify(g?.texto)}`);
          check(!!g?.desde, `la ficha del grupo sin cambios debía decir desde cuándo se miran (started_at); texto: ${JSON.stringify(g?.texto)}`);
        } else check(hayH, "la ficha del grupo no tiene #group-history");
      }
      await p.close();
    }
    // (b) Vacío con started_at null: dice que no hay cambios y no enseña fechas inválidas.
    {
      const p = await open({ clock: true, answers: { "GET /api/servers/nexo-1/state": snapshot(), "GET /api/servers/nexo-1/group-history": { server_id: "nexo-1", started_at: null, items: [], next_before: null } } });
      await instalar(p);
      await p.tab("groups");
      await p.until(async () => ev(p, () => /no hay cambios|sin cambios|ning[uú]n cambio/i.test(window.__t.region("#groups-history")?.textContent || "")));
      const reg = await ev(p, () => { const r = window.__t.region("#groups-history"); return r ? { existe: true, texto: r.textContent.replace(/\s+/g, " ").trim() } : { existe: false, texto: "" }; });
      check(reg.existe, "la vista Grupos no tiene #groups-history");
      check(NO_CAMBIOS.test(reg.texto), `sin cambios y started_at null, #groups-history debía avisar de que no hay cambios; texto: ${JSON.stringify(reg.texto)}`);
      check(!/\binvalid\b|undefined|\bNaN\b/i.test(reg.texto), `con started_at null no debía aparecer una fecha inválida, «undefined» ni «NaN»; texto: ${JSON.stringify(reg.texto)}`);
      await p.close();
    }
    // (c) Un 500 y reintentar con éxito.
    {
      let n = 0;
      const p = await open({ answers: { "GET /api/servers/nexo-1/state": snapshot(), "GET /api/servers/nexo-1/group-history": () => (++n === 1 ? { status: 500, body: { error: "fallo de prueba" } } : { server_id: "nexo-1", started_at: STARTED, items: HIST_SERVIDOR, next_before: null }) } });
      await instalar(p);
      await p.tab("groups");
      await p.until(async () => ev(p, () => {
        const r = window.__t.region("#groups-history"); if (!r) return false;
        return [...r.querySelectorAll("button")].some((x) => window.__t.visible(x) && /reintent|volver a intentar|otra vez/i.test(x.textContent));
      }));
      const info = await ev(p, () => {
        const r = window.__t.region("#groups-history");
        const b = r ? [...r.querySelectorAll("button")].find((x) => window.__t.visible(x) && /reintent|volver a intentar|otra vez/i.test(x.textContent)) : null;
        const texto = r ? r.textContent.replace(/\s+/g, " ").trim() : "";
        return { existe: !!r, texto, boton: b ? b.textContent.trim() : "", aviso: texto.replace(b ? b.textContent.trim() : "\u0000", " ").replace(/\s+/g, " ").trim() };
      });
      check(info.existe, "la vista Grupos no tiene #groups-history");
      check(!!info.boton, `si falla el historial (500) debía haber un botón para reintentar en #groups-history; texto: ${JSON.stringify(info.texto.slice(0, 200))}`);
      check(info.aviso.length > 5 && !NO_CAMBIOS.test(info.aviso), `si falla el historial (500) debía verse un aviso; texto: ${JSON.stringify(info.texto.slice(0, 200))}`);
      if (info.boton) {
        await p.page.evaluate(() => {
          const r = window.__t.region("#groups-history");
          [...r.querySelectorAll("button")].find((x) => window.__t.visible(x) && /reintent|volver a intentar|otra vez/i.test(x.textContent)).click();
        });
        await p.until(async () => (await lee(p, "#groups-history")).total >= 6);
        const r = await lee(p, "#groups-history");
        check(r.total === 6, `tras reintentar con éxito debían aparecer los 6 cambios en #groups-history; hay ${r.total}`);
        check(p.count("GET /api/servers/nexo-1/group-history") === 2, `reintentar debía repetir la petición (2 en total); hay ${p.count("GET /api/servers/nexo-1/group-history")}`);
      }
      await p.close();
    }
    // (d) Una cuenta sin players.view no pide el historial. El banco espera #nav-players al abrir (solo
    // existe con players.view), así que se abre con todos los permisos y se le quitan en caliente:
    // la siguiente vuelta de /api/me llega sin players.view y el panel recarga la cuenta, como siempre que cambian.
    {
      const me = copy(recorded["GET /api/me"].body);
      const perms = me.perms.filter((x) => x !== "players.view");
      const parcial = { me: { ...me, owner: false, perms }, health: snapshot().health };
      const p = await open({ clock: true, answers: {
        "GET /api/me": ({ n }) => (n === 1 ? undefined : { ...me, owner: false, perms }),
        "GET /api/servers/nexo-1/state": ({ n }) => (n === 1 ? snapshot() : parcial),
      } });
      await instalar(p);
      await p.page.click("#refresh");
      await p.page.waitForFunction(() => !!document.querySelector(".tab") && !document.querySelector("#nav-players"), null, { timeout: 8000 }).catch(() => {});
      const reducida = await ev(p, () => ({ jugadores: !!document.querySelector("#nav-players"), pestañas: [...document.querySelectorAll(".tab")].map((b) => b.id) }));
      check(!reducida.jugadores, `la cuenta de prueba debía quedarse sin players.view tras recargar; pestañas: ${JSON.stringify(reducida.pestañas)}`);
      const antesState = p.count("GET /api/servers/nexo-1/state");
      await p.advance(16000);
      await p.until(async () => p.count("GET /api/servers/nexo-1/state") > antesState);
      const nh = p.count("GET /api/servers/nexo-1/group-history");
      check(nh === 0, `una cuenta sin players.view no debía pedir el historial de grupos; ha hecho ${nh} peticiones`);
      const nav = await ev(p, () => ({ grupos: !!document.querySelector("#nav-groups") && !document.querySelector("#nav-groups").hidden, tarjetas: document.querySelectorAll("[data-group-card]").length }));
      check(!nav.grupos, `sin players.view la pestaña Grupos no debía estar a la vista; hay ${JSON.stringify(nav)}`);
      await p.close();
    }
    // (e) Un central anterior no tiene esa ruta: se dice sin tono de error y sin botón para reintentar.
    {
      const p = await open({ answers: { "GET /api/servers/nexo-1/state": snapshot(), [HISTORY]: { status: 404, body: {} } } });
      await p.page.click(`#players-body tr[data-player="${STEAM.ana}"] [data-group-card="${GRP.aguilas}"]`);
      await p.page.locator(card).getByText("Este servidor no ofrece historial de grupos.").waitFor();
      check(!await p.page.locator(card + " :is(.error, button)").count(), "con un central que no tiene el historial (404) no debía haber un error en rojo ni un botón para reintentar");
      await p.close();
    }
  });

  // ---------------------------------------------------------------------------------------------
  await part("G7", async (check) => {
    const estado = snapshot();
    estado.incidents = INCIDENCIA_CUENTAS;
    const p = await open({ answers: {
      "GET /api/servers/nexo-1/state": estado,
      "GET /api/servers/nexo-1/group-history": historiador(),
      "GET /api/servers/nexo-1/incidents": ({ url }) => (url.searchParams.get("state") === "closed" ? { server_id: "nexo-1", incidents: [], count: 0, counts: INCIDENCIA_CUENTAS } : { server_id: "nexo-1", incidents: [INCIDENCIA], count: 1, counts: INCIDENCIA_CUENTAS }),
    } });
    await instalar(p);
    await p.tab("incidents");
    const conFila = await p.until(async () => ev(p, () => !!document.querySelector("#incidents-body tr[data-incident]")));
    check(conFila, "la bandeja de incidencias no pintó ninguna fila");
    if (!conFila) { await p.close(); return; }
    const bandeja = await ev(p, () => {
      const b = document.querySelector("#incidents-body");
      const tr = [...b.querySelectorAll("tr")].find((r) => window.__t.norm(r.textContent).includes("maximo de jugadores por grupo"));
      return { texto: b.textContent.replace(/\s+/g, " ").trim(), fila: !!tr, filaTexto: tr ? tr.textContent.replace(/\s+/g, " ").trim() : "" };
    });
    check(bandeja.fila, `en la bandeja, la regla group_online_limit debía llamarse «Máximo de jugadores por grupo»; #incidents-body dice ${JSON.stringify(bandeja.texto.slice(0, 220))}`);
    check(!bandeja.texto.includes("group_online_limit"), `la bandeja no debía enseñar el identificador crudo «group_online_limit»; aparece en ${JSON.stringify(bandeja.texto.slice(0, 220))}`);
    if (!bandeja.fila) { await p.close(); return; }
    const abrirIncidencia = () => ev(p, () => {
      const tr = [...document.querySelectorAll("#incidents-body tr")].find((r) => window.__t.norm(r.textContent).includes("maximo de jugadores por grupo"));
      if (!tr) return false;
      tr.querySelector("button").click();
      return true;
    });
    await abrirIncidencia();
    await p.until(async () => ev(p, () => !!document.querySelector("#incident-detail")?.open));
    const det = await ev(p, () => {
      const d = document.querySelector("#incident-detail");
      const clon = d.cloneNode(true);
      clon.querySelectorAll("#incident-raw, pre").forEach((n) => n.remove());
      return {
        open: !!d.open, titulo: (document.querySelector("#incident-title")?.textContent || "").trim(),
        texto: clon.textContent.replace(/\s+/g, " ").trim(),
        times: [...clon.querySelectorAll("time")].map(window.__t.infoTime),
        cards: [...clon.querySelectorAll("[data-card]")].map((b) => ({ steam: b.getAttribute("data-card"), texto: b.textContent.trim() })),
      };
    });
    check(det.open && det.titulo === "Máximo de jugadores por grupo", `el detalle debía titularse «Máximo de jugadores por grupo»; #incident-title dice ${JSON.stringify(det.titulo)}`);
    for (const [que, n] of [["Conectados", 14], ["Máximo permitido", 11], ["Pico de conectados", 17]]) check(new RegExp(`${que}\\s*${n}(\\D|$)`).test(det.texto), `el detalle debía decir «${que} ${n}»; texto: ${JSON.stringify(det.texto.slice(0, 320))}`);
    check(det.texto.includes("25 min"), `el detalle debía decir los minutos (25 min); texto: ${JSON.stringify(det.texto.slice(0, 320))}`);
    const sinceMs = Date.parse("2026-12-21T07:35:00Z");
    check(det.times.some((t) => t.ms === sinceMs && t.title.includes("UTC")), `el detalle debía enseñar desde cuándo (2026-12-21T07:35:00Z) como <time> con la hora UTC en el title; hay ${JSON.stringify(det.times.map((t) => t.datetime))}`);
    check(det.cards.some((c) => c.steam === STEAM.berto && c.texto.includes("Berto Rivas")) && det.cards.some((c) => c.steam === STEAM.duna && c.texto.includes("Duna Sol")), `el detalle debía enlazar a la ficha de los miembros (Berto Rivas y Duna Sol); hay ${JSON.stringify(det.cards)}`);
    // El miembro abre su ficha.
    const hayBerto = det.cards.some((c) => c.steam === STEAM.berto);
    if (hayBerto) {
      await ev(p, ({ steam }) => document.querySelector(`#incident-detail [data-card="${steam}"]`)?.click(), { steam: STEAM.berto });
      const ok = await p.until(async () => ev(p, () => { const d = document.querySelector("#detail"); return !!d?.open && (document.querySelector("#detail-kind")?.textContent || "").includes("Ficha de jugador") && (d.textContent || "").includes("Berto Rivas"); }));
      const t = await textoDe(p, "#detail");
      check(ok, `pulsar el miembro Berto Rivas debía abrir su ficha (Ficha de jugador con «Berto Rivas»); hay ${JSON.stringify(t.slice(0, 140))}`);
      await p.page.click("#detail-close").catch(() => {});
      await p.until(async () => !(await ev(p, () => document.querySelector("#detail")?.open)));
    }
    // El grupo de la incidencia abre su ficha y, al cerrarla, el foco vuelve a la incidencia.
    await abrirIncidencia();
    await p.page.waitForSelector("#incident-detail[open]");
    const boton = "#incident-facts " + groupButton(GRP.norte);
    if (check(await p.page.locator(boton).count() === 1, "en el detalle de la incidencia el grupo «Los del Norte» debía abrir su ficha con un botón")) {
      await p.page.press(boton, "Enter");
      await ready(p.page, card).catch(() => {});
      check(await text(p.page, "#detail-kind") === "Ficha de grupo" && await text(p.page, "#detail-title") === "Los del Norte", `pulsar el grupo de la incidencia debía abrir la ficha de «Los del Norte»; hay ${JSON.stringify((await textoDe(p, "#detail")).slice(0, 160))}`);
      await escapeDialog(p);
      check(await p.until(() => focused(p.page, boton)), "al cerrar la ficha del grupo el foco debía volver a la incidencia");
    }
    await p.close();
  });

  // ---------------------------------------------------------------------------------------------
  for (const [width, height] of [[1440, 1000], [768, 1024], [390, 844]]) await part("G8 · " + width, async (check) => {
    // Un segundo Hugo en otro nivel, y un líder que no figura entre los miembros: pasa mientras el mod no ha escrito su ficha.
    const grupos = copy(GRUPOS), touch = width < 1000;
    grupos[1].members.push(miembro("76561191000000207", "Hugo Norte"));
    grupos[3].members.shift();
    const p = await open({ width, height, touch, answers: { "GET /api/servers/nexo-1/state": () => snapshot({ groups: grupos }), "GET /api/servers/nexo-1/group-history": historiador() } }), { page } = p;
    await p.tab("groups");
    await page.waitForSelector("#groups-body tr[data-group]");
    await page.waitForSelector("#groups-history time");
    const leer = () => ev(p, () => ({
      filas: [...document.querySelectorAll("#groups-body tr[data-group]")].map((n) => n.dataset.group), cuenta: document.querySelector("#groups-count").textContent.trim(), tabla: document.querySelector("#groups-body").innerText,
      nivel: document.querySelector("#groups-tier").value, limpiar: !document.querySelector("#groups-clear").disabled, foco: document.activeElement.id, historial: document.querySelector("#groups-history").innerText,
    }));
    const pide = async (texto, nivel) => { await page.locator("#group-query").fill(texto); await page.locator("#groups-tier").selectOption(nivel); return leer(); };
    let e = await leer();
    check(e.filas.length === 6 && e.cuenta === "6" && !e.limpiar, `sin filtros debían salir los 6 grupos y «Limpiar filtros» apagado; hay ${e.filas.length}, cuenta ${e.cuenta}`);
    const niveles = await page.$$eval("#groups-tier option", (all) => all.map((n) => n.value));
    check(niveles.join() === ",1,2,3", "el desplegable debía ofrecer los niveles que hay, en orden: " + niveles);
    e = await pide("", "2");
    check(e.filas.join() === [GRP.norte, GRP.sur].join() && e.cuenta === "2 de 6" && e.limpiar, `con el nivel 2 debían quedar Norte y Sur; hay ${e.filas}, cuenta ${e.cuenta}`);
    e = await pide("hugo", "2");
    check(e.filas.join() === GRP.norte && e.cuenta === "1 de 6", `con «hugo» y el nivel 2 debía quedar Norte; hay ${e.filas}, cuenta ${e.cuenta}`);
    check(e.tabla.includes("Coincide con Hugo Norte"), "con el nivel puesto debía seguir diciendo quién coincide: " + e.tabla.slice(0, 120));
    e = await pide("hugo", "1");
    check(!e.filas.length && e.cuenta === "0 de 6" && e.tabla.includes("Ningún grupo coincide con los filtros."), `con «hugo» y el nivel 1 no debía quedar ninguno, y decirlo; hay ${e.filas}, cuenta ${e.cuenta}: ${e.tabla.slice(0, 120)}`);
    e = await pide("faro", "");
    check(e.filas.join() === GRP.fuego && !e.tabla.includes("Coincide con"), `«faro» debía encontrar al líder que no figura entre los miembros, sin presentarlo como coincidencia; hay ${e.filas}: ${e.tabla.slice(0, 120)}`);
    e = await pide(STEAM.faro, "");
    check(e.filas.join() === GRP.fuego, "el Steam64 del líder debía encontrar su grupo; hay " + e.filas);
    e = await pide("aguilas", "3");
    check(e.historial.includes("Los Águilas") && !e.historial.includes("Los del Norte"), "la búsqueda debía filtrar también la actividad: " + e.historial.slice(0, 200));
    if (touch) await page.locator("#groups-clear").tap(); else await page.locator("#groups-clear").click();
    e = await leer();
    check(e.filas.length === 6 && !e.nivel && !e.limpiar && e.historial.includes("Los del Norte"), `«Limpiar filtros» debía dejarlo todo como al principio; hay ${e.filas.length} filas, nivel «${e.nivel}»`);
    check(e.foco === "group-query", "«Limpiar filtros» debía dejar el foco en el buscador; está en " + e.foco);
    // Llega una foto en la que ya nadie tiene el nivel elegido.
    await pide("", "3");
    grupos[0].tier = 2;
    await page.evaluate(() => document.querySelector("#refresh").click());
    check(await p.until(async () => !(await leer()).filas.length), "el refresco no llega a la tabla");
    e = await leer();
    check(e.nivel === "3" && e.cuenta === "0 de 6", `el nivel elegido debía aguantar aunque deje de haber grupos con él; nivel «${e.nivel}», cuenta ${e.cuenta}`);
    check(!await page.locator('img[src="x"]').count(), "el nombre malicioso se ha usado como HTML");
    if (touch) {
      const alto = width === 390 ? 40 : 44;
      const chicos = await page.$$eval("#groups-tools :is(input, select, button)", (all, min) => all.map((n) => ({ id: n.id, alto: Math.round(n.getBoundingClientRect().height), letra: parseFloat(getComputedStyle(n).fontSize) })).filter((m) => m.alto < min || (m.letra < 16 && m.id !== "groups-clear")), alto);
      check(!chicos.length, `los filtros debían medir ${alto} px de alto y llevar letra de 16: ` + JSON.stringify(chicos));
      check(await ev(p, () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1), "la página se desborda a lo ancho");
    }
    await p.shot("grupos-nivel-" + width);
    await p.close();
  });

  // --- Con grupos-ejemplo.json --------------------------------------------------------------------
  await part("G3 · solape, refresco y cambio de nivel", async (check) => {
    let tier = 2;
    const p = await open({ clock: true, answers: answers({
      [base + "state"]: ({ recorded, n }) => {
        const s = exampleState(recorded);
        s.groups[0].tier = tier;
        s.groups[0].members[0].online = n % 2 === 1;
        return s;
      },
      [route]: ({ url }) => {
        const items = tier === 2 ? all.items : [{ ...all.items.find((i) => i.kind === "tier"), at: "2026-12-22T01:00:00Z", id: 19, data: { from: 2, to: 1 } }, ...all.items];
        const data = pageOf(url, items, 4);
        if (url.searchParams.has("before")) data.items.unshift(items.find((i) => i.id === Number(url.searchParams.get("before"))));
        return data;
      },
    }) }), { page } = p;
    await page.click("#players-body " + groupButton(live.id));
    await ready(page, card);
    const rows = page.locator(changes(card)), more = page.locator("#group-history-more");
    check(await rows.count() === 4 && p.calls.some((c) => c.path.endsWith("/group-history") && new URLSearchParams(c.search).get("group_id") === live.id), "primera página asociada al grupo");
    await more.press("Enter");
    await more.waitFor({ state: "detached" });
    const expected = example[route + "?group_id=" + live.id].items;
    check(await focused(page, `#group-history [data-event-id="${expected[4].id}"]`), "al paginar el foco sigue por el primer evento añadido");
    check(p.calls.some((c) => c.search.includes("before=" + expected[3].id)) && await rows.count() === expected.length, "cursor, final y solapamiento sin duplicados");
    const detail = await text(page, card);
    for (const phrase of ["Berto salió", "Farah entró", "Carla", "Ana", "Los Lobos", "subió del nivel 1 al 2", "ya existía"]) check(detail.includes(phrase), phrase);
    check(!detail.includes("Cuervos") && await page.locator(changes(card) + " time[datetime][title*=UTC]").count() >= expected.length, "horas y aislamiento");
    const ana = page.locator(card + " " + playerButton(ANA)).last();
    await ana.focus();
    const top = await page.locator("#detail").evaluate((el) => el.scrollTop);
    await p.advance(16000);
    check(p.count(route) === 2 && await rows.count() === expected.length && top > 0 && await page.locator("#detail").evaluate((el) => el.scrollTop) === top && await ana.evaluate((el) => el === document.activeElement), "refresco sin reinicio, petición ni pérdida de foco");
    tier = 1;
    await p.advance(16000);
    check(await p.until(async () => (await text(page, card)).includes("bajó del nivel 2 al 1")) && p.count(route) === 3 && await rows.count() === expected.length + 1, "se actualiza el grupo sin perder páginas");
    check(await ana.evaluate((el) => el === document.activeElement) && !await more.count(), "conserva el foco y el final tras insertar un cambio");
    await ana.press("Enter");
    check(await text(page, "#detail-kind") === "Ficha de jugador" && !await page.locator(card).isVisible(), "enlace al jugador desde el historial");
    await p.close();
  });

  await part("G4 · páginas, días y filtro", async (check) => {
    const p = await open({ clock: true, answers: answers({
      [route]: ({ url }) => url.search ? pageOf(url) : example[route + "?limit=8"],
    }) }), { page } = p;
    await openGroups(p);
    await ready(page, feed);
    check(await page.locator(changes(feed)).count() === 8, "primera página global");
    await page.click("#groups-history-more");
    await page.waitForSelector("#groups-history details");
    check(p.calls.some((c) => c.search === "?before=11") && !await page.locator("#groups-history-more").count(), "siguiente página global");
    const days = await page.locator(feed + " .group-day").allTextContents();
    check(days.length === 4 && days[0].includes("21") && days[3].includes("18"), "días locales descendentes");
    const summary = page.locator(feed + " summary");
    check(await summary.count() === 1 && (await summary.innerText()).includes("6 grupos"), "agrupa los seis grupos iniciales");
    await summary.press("Enter");
    check(await page.locator(feed + " details[open] [data-group-card]").count() === 6, "los seis grupos son navegables");
    await p.advance(16000);
    check(p.count(route) === 2 && await page.locator(feed + " details[open]").count() === 1, "conserva el despliegue y las páginas");
    const approximate = page.locator(feed + ' [data-kind="created"]');
    const words = await approximate.innerText();
    check(words.includes("Iria") && words.includes("puso la bandera") && /entre .*19:00:20\s+y\s+.*01:00:20/s.test(words), "intervalo en hora de Madrid entre dos días");
    for (const iso of [all.items[2].not_before, all.items[2].at]) {
      check(await approximate.locator(`time[datetime="${iso}"][title*="UTC"]`).count() === 1, "extremo " + iso);
    }
    await page.fill("#group-query", BERTO);
    check((await text(page, feed)).includes("Berto") && !(await text(page, feed)).includes(gone.group_name), "filtra cambios por Steam64");
    check((await summary.innerText()).includes("6 grupos") && await page.locator(feed + " details[open] [data-group-card]").count() === 1, "el filtro no altera el total de grupos iniciales");
    await page.fill("#group-query", "CUÉRVOS");
    check((await text(page, feed)).includes("Subieron la bandera") && !(await text(page, feed)).includes("Berto") && p.count(route) === 2, "filtro local por nombre");
    const link = page.locator(feed + " " + groupButton(gone.group_id)).first();
    await link.press("Enter");
    await ready(page, card);
    check(await text(page, "#detail-title") === gone.group_name && (await text(page, "#detail-overview")).includes("Grupo disuelto"), "ficha del grupo disuelto");
    check(await page.locator(changes(card)).count() === 4 && (await text(page, card)).includes("Bajaron la bandera") &&
      await page.locator(card + ' time[datetime="2027-01-26T17:30:20Z"][title*="UTC"]').count() === 1, "cambios de bandera y caducidad");
    await escapeDialog(p);
    check(await p.until(() => link.evaluate((el) => document.activeElement === el)), "foco al grupo disuelto");
    await p.close();
  });

  await part("G6 · al paginar", async (check) => {
    const p = await open({ answers: answers({
      [route]: ({ n, url }) => n === 2 ? { status: 500, body: {} } : pageOf(url, all.items, 5),
    }) }), { page } = p;
    await page.click("#players-body " + groupButton(live.id));
    await page.click("#group-history-more");
    const retry = page.locator(card).getByRole("button", { name: "Reintentar" });
    await retry.waitFor();
    check(await page.locator(changes(card)).count() === 5, "la página anterior sigue visible tras el error");
    await retry.press("Enter");
    await retry.waitFor({ state: "detached" });
    const pages = p.calls.filter((c) => c.path.endsWith("group-history"));
    check(pages.length === 3 && pages[1].search === pages[2].search && await page.locator(changes(card)).count() === 8, "reintenta el mismo cursor en el mismo grupo");
    await p.close();
  });

  await part("G7 · sin players.view", async (check) => {
    // open espera #nav-players. La segunda carga entra con una cuenta que carece de ese botón.
    let restricted = false;
    const p = await open({ answers: answers({
      "GET /api/me": ({ recorded }) => restricted ? { ...recorded, owner: false, perms: ["incidents.view"] } : recorded,
      [base + "state"]: ({ recorded }) => restricted ? { me: {}, health: recorded.health } : recorded,
    }) }), { page } = p;
    restricted = true;
    await page.reload();
    await page.waitForSelector("#nav-incidents", { state: "attached" });
    await p.tab("incidents");
    await page.locator("#incidents-body").getByText(title, { exact: true }).click();
    check(!await page.locator("#nav-groups, #incident-detail [data-card], #incident-detail [data-group-card], #incidents-body [data-group-card]").count() &&
      !await page.locator("#incident-profile").isVisible() && !p.count(route), "sin players.view no hay enlaces ni consultas de grupos");
    await p.close();
  });

  await part("Panel local", async (check) => {
    const s = exampleState(copy(recorded[base + "state"].body));
    const own = { ...s.players[0], self: true, actions: [], group: { ...live, role: "member" } };
    const p = await open({ answers: {
      "GET /api/me": ({ recorded }) => ({ ...recorded, steam64: ANA, owner: false, perms: ["players.view"] }),
      "GET /api/me/card": own,
      "GET /api/servers": { status: 404, body: {} }, "GET /api/state": s,
      ["GET /api/players/" + ANA + "/card"]: { ...s.players[0], actions: [], group: { ...live, role: "member" } },
    } }), { page } = p;
    await page.click("#players-body " + playerButton(ANA));
    await page.click("#player-summary " + groupButton(live.id));
    check(await text(page, "#detail-title") === live.name && !await page.locator(card).isVisible(), "enlace desde la ficha local");
    await escapeDialog(p);
    await p.tab("groups");
    await page.fill("#group-query", "Dani");
    check(await text(page, "#groups-count") === "1 de 5" && !await page.locator(feed).isVisible() && !p.calls.some((c) => c.path.includes("group-history")), "búsqueda sin historial en local");
    await page.fill("#group-query", "");
    const nivel = String(s.groups[0].tier), suyos = s.groups.filter((g) => String(g.tier) === nivel).length;
    await page.selectOption("#groups-tier", nivel);
    check(suyos < 5 && await page.locator("#groups-body tr[data-group]").count() === suyos, `filtrar por nivel en local debía dejar ${suyos} grupos; hay ${await page.locator("#groups-body tr[data-group]").count()}`);
    await page.click("#groups-clear");
    check(await page.locator("#groups-body tr[data-group]").count() === 5, "limpiar los filtros en local debía dejar los 5 grupos");
    await p.tab("self");
    const ownButton = "#self-mount " + groupButton(live.id);
    await page.press(ownButton, "Enter");
    await escapeDialog(p);
    check(await p.until(() => focused(page, ownButton)), "al cerrar se recupera el foco en Mi personaje");
    await p.close();
  });

  await part("Nombres y teclado a 360 px", async (check) => {
    const bad = 'Jara <img src=x onerror="window.intruso=1"> & ' + "Ñ".repeat(115);
    const groups = copy(example.groups);
    groups[0].name = groups[0].members[0].name = bad;
    const items = copy(all.items);
    for (const i of items) {
      i.group_name = bad;
      if (i.kind === "renamed") i.data.from = bad;
      if (i.kind === "left") i.name = bad;
      if (i.data.leader) i.data.leader.name = bad;
    }
    const p = await open({ width: 360, height: 844, touch: true, answers: answers({
      [base + "state"]: ({ recorded }) => exampleState(recorded, groups),
      [route]: ({ url }) => pageOf(url, items),
      [base + "incidents"]: ({ recorded }) => {
        const incident = copy(example.incident);
        incident.evidence.members[0].name = bad;
        return { ...recorded, incidents: [incident] };
      },
    }) }), { page } = p;
    await page.click("#players-body " + playerButton(ANA));
    await assertFits(page, check, "#detail");
    await page.click("#detail " + groupButton(live.id));
    await ready(page, card);
    check((await text(page, card)).includes(bad) && await text(page, "#detail-title") === bad, "nombre de jugador y grupo literal");
    await assertFits(page, check, "#detail");
    await escapeDialog(p);
    await openGroups(p);
    await ready(page, feed);
    await page.locator(feed + " summary").click();
    await assertFits(page, check, "#tab-groups");
    await page.fill("#group-query", "jara");
    check((await text(page, feed)).includes(bad), "conserva el nombre literal en la búsqueda");
    await p.tab("incidents");
    await page.locator("#incidents-body").getByText(title, { exact: true }).click();
    await assertFits(page, check, "#incident-detail");
    check((await text(page, "#incident-evidence")).includes(bad) && !await page.locator("img[src=x], [onerror]").count() && !await page.evaluate(() => window.intruso), "los nombres no generan etiquetas ni atributos");
    await p.close();
  });

  await part("G3 · respuesta tardía", async (check) => {
    const late = deferred();
    const p = await open({ answers: answers({
      [route]: ({ url }) => url.searchParams.get("group_id") === live.id ? late.promise : pageOf(url),
    }) }), { page } = p;
    await page.click("#players-body " + groupButton(live.id));
    await p.until(() => p.count(route) === 1);
    await escapeDialog(p);
    await openGroups(p);
    await ready(page, feed);
    await page.locator(feed + " " + groupButton(gone.group_id)).first().click();
    await ready(page, card);
    late.resolve(example[route + "?group_id=" + live.id]);
    await p.until(() => p.calls.filter((c) => c.path.endsWith("group-history")).every((c) => c.done));
    await page.waitForTimeout(80);
    check(await text(page, "#detail-title") === gone.group_name && !(await text(page, card)).includes("Berto") && await page.locator(changes(card)).count() === 4, "la ficha anterior no contamina la actual");
    await p.close();
  });
});
