// Prueba de navegador de la parte 17 del contrato: buscar en el chat (Q1 a Q12). Un central falso con mensajes inventados
// contesta /api/chat/search, /api/chat/messages y /api/chat/unread como el de verdad, para cualquier camino que elija la pantalla.
"use strict";
const { bench, deferred, ANA, BERTO, CARLA, copy } = require("./banco.cjs");

const T0 = Date.parse("2026-12-22T10:00:00Z");
const EVA = "76561190000000005", EVA2 = "76561190000000006", JOSE = "76561190000000007", PICARO = "76561190000000008";
const XSS = '<img src=x onerror="window.__xss=1">';
const A = { id: ANA, name: "ANA", bot: false }, B = { id: BERTO, name: "BERTO", bot: false }, C = { id: CARLA, name: "CARLA", bot: false };
const E1 = { id: EVA, name: "EVA", bot: false }, E2 = { id: EVA2, name: "EVA", bot: false };
const J = { id: JOSE, name: "JOSÉ", bot: false }, P = { id: PICARO, name: XSS, bot: false }, BOT = { id: "nexobot", name: "NexoBot", bot: true };
const WHO = [A, B, C, E1, E2];
const SEARCH = "GET /api/chat/search", MESSAGES = "GET /api/chat/messages", UNREAD = "GET /api/chat/unread", READ = "POST /api/chat/read";

// Lo mismo que hace el central: sin mayúsculas ni tildes, y las marcas en letras de Unicode (no en unidades de JavaScript).
const plain = (text) => String(text).normalize("NFKD").replace(/\p{M}+/gu, "").toLowerCase();
function excerpt(text, words) {
  const line = text.trim().split(/\s+/).join(" "), chars = [...line], letters = chars.map((ch) => plain(ch)), origin = [];
  letters.forEach((p, index) => { for (let k = 0; k < p.length; k++) origin.push(index); });
  const searched = letters.join(""), found = new Set();
  for (const word of words) for (let at = searched.indexOf(word); at >= 0; at = searched.indexOf(word, at + 1)) {
    for (let k = origin[at]; k <= origin[at + word.length - 1]; k++) found.add(k);
  }
  const runs = [];
  letters.forEach((p, index) => {
    const last = runs[runs.length - 1];
    if (last && last[1] === index) { if (found.has(index) || !p) last[1] = index + 1; }
    else if (found.has(index)) runs.push([index, index + 1]);
  });
  let begin = 0, end = chars.length;
  if (end > 240) {
    const [first, after] = runs.length ? runs[0] : [0, 0];
    begin = Math.max(0, Math.min(first - 60, end - 240));
    if (begin) { const space = chars.indexOf(" ", begin); begin = Math.min(space < 0 ? 0 : space + 1, first); }
    const cut = Math.max(begin + 240, after);
    if (cut < end) {
      let space = -1;
      for (let k = Math.min(cut, chars.length - 1); k >= after; k--) if (chars[k] === " ") { space = k; break; }
      end = space > begin ? space : cut;
    }
  }
  const shift = begin - (begin ? 1 : 0);
  const marks = runs.filter(([from, to]) => from < end && to > begin).map(([from, to]) => [Math.max(from, begin) - shift, Math.min(to, end) - shift]);
  return { excerpt: (begin ? "…" : "") + chars.slice(begin, end).join("") + (end < chars.length ? "…" : ""), marks };
}

// Más de 200 mensajes en los dos canales: tildes, eñes, emojis (también compuestos), nombres repetidos, uno largo, el bot y HTML.
function conversation(gap) {
  const list = [];
  const say = (channel, author, text) => list.push({ channel, author: { ...author }, text, mentions: [] });
  for (let i = 0; i < 190; i++) {
    const channel = i % 4 === 3 ? "nexobot" : "admins";
    say(channel, WHO[i % 5], i % 7 === 0 && i <= 154 ? `aviso de patrulla número ${i / 7 + 1}` : `mensaje ${i + 1} de la jornada en el servidor`);
  }
  say("admins", A, "🚙 el camión de ANA ya está en la base");
  say("admins", C, "👨‍👩‍👧 la casa nueva del norte tiene dos plantas");
  say("admins", B, "nota larga " + "palabras de relleno que no dicen nada ".repeat(3) + "y entonces el camión apareció en la curva " +
    "y siguió el camino con más relleno ".repeat(6));
  say("admins", A, "el ñandú cruzó la carretera al amanecer");
  say("admins", J, "¿alguien vio al ñandú? yo no");
  say("admins", J, "hola a todos, vuelvo esta noche");
  say("admins", A, "¿quién tiene la linterna?");
  say("admins", B, "la linterna está en la mochila, linterna y pilas");
  say("admins", C, "guarda la linterna en el coche");
  say("nexobot", E1, "pide la linterna prestada");
  say("admins", E2, "mi linterna no funciona");
  say("nexobot", A, "la linterna del bot no sirve");
  say("admins", B, "deja la linterna junto a la puerta");
  say("admins", C, "vi un ornitorrinco en el río");
  say("nexobot", BOT, "**Respuesta** sobre el camión: está junto al granero");
  say("nexobot", B, "pregunta al bot por el mapa");
  say("admins", A, "el mapa de la base está en la pared");
  say("admins", C, "abre el mapa y mira el norte");
  say("admins", A, "la casa del lago está libre");
  say("nexobot", C, "el bot confirma que la casa está lejos");
  say("admins", C, `${XSS} veneno en el camión`);
  say("admins", P, "veneno para el camión");
  say("admins", B, "el camión azul pasó por la base");
  list.forEach((m, index) => { m.id = index + 1; m.at = (T0 - (list.length - index) * gap) / 1000; });
  return list;
}

// Central falso: las tres respuestas del contrato se calculan desde la lista; lo demás es lo de siempre (participantes, leer, enviar).
function central(overrides = {}, gap = 60000) {
  const messages = conversation(gap);
  const c = { messages, botEnabled: true, account: "password", read: { admins: 0, nexobot: 0 } };
  c.say = (channel, author, text) => {
    const message = { id: messages[messages.length - 1].id + 1, at: Date.now() / 1000, author: { ...author }, text, mentions: [], channel };
    messages.push(message);
    return message;
  };
  c.words = (q) => plain(String(q).trim()).split(/\s+/).filter(Boolean);
  c.hits = (q, { channel = null, before = null } = {}) => {
    const words = c.words(q), channels = channel ? [channel] : c.botEnabled ? ["admins", "nexobot"] : ["admins"];
    return messages.filter((m) => channels.includes(m.channel) && (before == null || m.id < before) &&
      words.every((w) => plain(m.text).includes(w) || plain(m.author.name).includes(w))).sort((a, b) => b.id - a.id);
  };
  c.cut = (message, q) => excerpt(message.author.bot ? message.text.replaceAll("**", "") : message.text, c.words(q));
  c.search = (params) => {
    const q = params.get("q") ?? "";
    if (!q.trim() || [...q.trim()].length > 2000) return { status: 400, body: { detail: "escribe lo que quieres buscar" } };
    const limit = Math.max(1, Math.min(Number(params.get("limit") || 20), 100));
    const before = params.get("before_id") === null ? null : Number(params.get("before_id"));
    const found = c.hits(q, { channel: params.get("channel"), before });
    return {
      results: found.slice(0, limit).map((m) => {
        const cut = c.cut(m, q);
        return { id: m.id, at: m.at, author: { ...m.author }, channel: m.channel, excerpt: cut.excerpt, marks: cut.marks };
      }),
      has_more: found.length > limit,
    };
  };
  c.page = (params) => {
    const channel = params.get("channel") || "admins", limit = Math.max(1, Math.min(Number(params.get("limit") || 50), 100));
    const after = params.get("after_id"), before = params.get("before_id");
    const list = messages.filter((m) => m.channel === channel).sort((a, b) => a.id - b.id);
    let rows, more;
    if (after !== null) { rows = list.filter((m) => m.id > Number(after)); more = rows.length > limit; rows = rows.slice(0, limit); }
    else {
      const desc = list.filter((m) => before === null || m.id < Number(before)).reverse();
      more = desc.length > limit; rows = desc.slice(0, limit).reverse();
    }
    return { messages: rows.map((m) => copy(m)), has_more: more, bot_busy: false, bot_phase: null, bot_tool: null };
  };
  c.latest = (channel) => messages.filter((m) => m.channel === channel).reduce((top, m) => Math.max(top, m.id), 0);
  c.answers = {
    [SEARCH]: ({ url }) => c.search(url.searchParams),
    [MESSAGES]: ({ url }) => c.page(url.searchParams),
    [UNREAD]: () => {
      const unread = {};
      for (const channel of ["admins", "nexobot"]) {
        unread[channel] = messages.filter((m) => m.channel === channel && m.id > c.read[channel] && m.author.id !== c.account).length;
      }
      return { mentions: 0, last_read_id: c.read.admins, latest_id: messages[messages.length - 1].id, unread };
    },
    "GET /api/chat/participants": () => {
      const people = [];
      for (const m of messages) if (!m.author.bot && !people.some((p) => p.id === m.author.id)) people.push({ ...m.author });
      if (c.botEnabled) people.push({ id: "nexobot", name: "NexoBot", bot: true });
      return { participants: people };
    },
    [READ]: ({ body }) => {
      const channel = body?.channel === "nexobot" ? "nexobot" : "admins";
      c.read[channel] = Math.max(c.read[channel], Math.min(Number(body?.last_id ?? 0), c.latest(channel)));
      return { ok: true };
    },
    "POST /api/chat/messages": ({ body }) => ({
      message: copy(c.say(body?.channel === "nexobot" ? "nexobot" : "admins", { id: c.account, name: "Dev", bot: false }, String(body?.text ?? ""))),
    }),
    ...overrides,
  };
  return c;
}

bench("BUSCAR EN EL CHAT (Q1 a Q12)", async ({ open, part, recorded }) => {
  const calls = (p, route) => p.calls.filter((c) => c.method + " " + c.path === route);
  const searches = (p) => calls(p, SEARCH).map((c) => new URLSearchParams(c.search));
  const chatCalls = (p) => [...new Set(p.calls.filter((c) => c.path.startsWith("/api/chat/")).map((c) => c.method + " " + c.path))];
  const rows = (p) => p.page.locator("#chat-scroll [data-message]").evaluateAll((els) => els.map((e) => Number(e.dataset.message)));
  const resultIds = (p) => p.page.locator("#chat-results [data-chat-result]").evaluateAll((els) => els.map((e) => Number(e.dataset.chatResult)));
  const status = async (p) => (await p.page.locator("#chat-search-status").textContent()).trim();
  const tab = (p, name) => p.page.locator("#chat-tabs [role=tab]", { hasText: name });
  const below = (p) => p.page.locator("#chat-scroll").evaluate((log) => log.scrollHeight - log.clientHeight - log.scrollTop);
  const toEnd = (p) => p.page.locator("#chat-scroll").evaluate((log) => { log.scrollTop = log.scrollHeight; });
  const clockFmt = new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Madrid" });
  const hasClock = (value, at) => {
    const [h, m] = clockFmt.format(new Date(at * 1000)).split(":");
    return new RegExp("(?:^|\\D)0?" + Number(h) + ":" + m + "(?!\\d)").test(value);
  };
  // Abre el panel y espera a que el chat haya cargado y marcado lo leído (como hace el de verdad al entrar).
  async function chatPanel(c, options = {}) {
    const p = await open({ clock: true, answers: c.answers, ...options });
    if (!(await p.page.locator("#nav-chat").count())) return p;
    await p.tab("chat");
    await p.page.waitForSelector("#chat-scroll [data-message]", { state: "attached" });
    await p.until(() => calls(p, READ).length >= 1);
    return p;
  }
  async function searchNow(p, value) {
    await p.page.fill("#chat-search", value);
    await p.page.press("#chat-search", "Enter");
    await p.page.waitForFunction(() => {
      const node = document.querySelector("#chat-search-status");
      return node && !node.textContent.trim().startsWith("Buscando");
    });
  }
  // Un mensaje con al menos 50 antes y más de 50 después en su canal (para mirar uno antiguo de verdad).
  function oldTarget(c) {
    for (const m of c.hits("patrulla").slice(0, 20)) {
      const ids = c.messages.filter((x) => x.channel === m.channel).map((x) => x.id), at = ids.indexOf(m.id);
      if (at >= 50 && ids.length - at - 1 >= 51) return m;
    }
    return null;
  }
  async function openResult(p, q, id) {
    await searchNow(p, q);
    await p.page.waitForSelector(`#chat-results [data-chat-result="${id}"]`);
    await p.page.click(`#chat-results [data-chat-result="${id}"]`);
    await p.page.waitForSelector(`[data-message="${id}"][data-found]`);
  }
  // Lo que se ve de un resultado: quién, fecha y hora en su <time>, el trozo y cada tramo de marks en un <mark>.
  async function checkResult(p, check, c, m, q, { channel = true } = {}) {
    const want = c.cut(m, q), where = `resultado ${m.id} de «${q}»`;
    const info = await p.page.locator(`#chat-results [data-chat-result="${m.id}"]`).evaluate((node) => ({
      text: node.textContent,
      marks: [...node.querySelectorAll("mark")].map((mark) => mark.textContent),
      times: [...node.querySelectorAll("time")].map((t) => ({ text: t.textContent, datetime: t.getAttribute("datetime") })),
    }));
    check(info.text.includes(m.author.name), `${where}: no dice quién lo escribió (${m.author.name})`);
    const time = info.times[0] || { text: "", datetime: "" };
    check(info.times.length > 0 && hasClock(time.text, m.at) && /\d{1,2}\/\d{1,2}/.test(time.text) && Math.abs(Date.parse(time.datetime) / 1000 - m.at) < 1,
      `${where}: la fecha y la hora no van en su <time>: ${JSON.stringify(info.times)}`);
    check(info.marks.length === want.marks.length && want.marks.every(([a, b], i) => info.marks[i] === [...want.excerpt].slice(a, b).join("")),
      `${where}: las marcas no son los tramos de marks ${JSON.stringify(want.marks)}: ${JSON.stringify(info.marks)}`);
    check(info.text.includes(want.excerpt), `${where}: no enseña el trozo ${JSON.stringify(want.excerpt)}`);
    if (channel) check(info.text.includes(m.channel === "nexobot" ? "NexoBot" : "Administradores"), `${where}: no dice en qué pestaña está`);
  }

  // Q1. El buscador está en la vista Chat, tipo search, con su nombre, y sigue a la vista con resultados y con un mensaje abierto.
  await part("Q1", async (check) => {
    const c = central(), p = await chatPanel(c), box = p.page.locator("#chat-search");
    check(await box.isVisible(), "#chat-search no está a la vista en el escritorio");
    check(await box.getAttribute("type") === "search", `#chat-search es type=${await box.getAttribute("type")}`);
    check(await p.page.getByRole("searchbox", { name: "Buscar en el chat", exact: true }).count() === 1, "el buscador no se llama «Buscar en el chat» para el lector de pantalla");
    await searchNow(p, "ornitorrinco");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    check(await box.isVisible(), "el buscador deja de verse con los resultados");
    await p.page.locator("#chat-results [data-chat-result]").first().click();
    await p.page.waitForSelector("[data-message][data-found]");
    check(await box.isVisible(), "el buscador deja de verse con un mensaje abierto");
    await p.close();
  });

  // Q2. Un cuarto de segundo tras la última tecla, al momento con Intro (sin repetir), nada si está vacío y sin channel.
  await part("Q2", async (check) => {
    const c = central(), p = await chatPanel(c);
    await p.page.fill("#chat-search", "cam");
    await p.advance(200);
    check(searches(p).length === 0, "pide la búsqueda antes del cuarto de segundo");
    await p.page.fill("#chat-search", "camion");
    await p.advance(200);
    check(searches(p).length === 0, "no espera un cuarto de segundo desde la última tecla");
    await p.advance(100);
    check(searches(p).length === 1, `un cuarto de segundo después pide ${searches(p).length} veces, no una`);
    const first = searches(p)[0] || new URLSearchParams();
    check(first.get("q") === "camion" && first.get("limit") === "20" && !first.has("channel"),
      `la petición no es /api/chat/search?q=…&limit=20 sin channel: ${first.toString()}`);
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    await p.page.fill("#chat-search", "linterna");
    await p.page.press("#chat-search", "Enter");
    check(await p.until(() => searches(p).length === 2), "Intro no busca al momento");
    await p.advance(1000);
    check(searches(p).length === 2 && searches(p)[1].get("q") === "linterna",
      `con Intro pide de más o no busca: ${searches(p).map((s) => s.toString()).join(" | ")}`);
    await p.page.fill("#chat-search", "");
    await p.page.fill("#chat-search", "   ");
    await p.advance(1000);
    check(searches(p).length === 2, "con espacios en blanco pide una búsqueda");
    check(!(await p.page.locator("#chat-results").isVisible()) && await p.page.locator("#chat-scroll").isVisible(), "al dejarlo vacío no se cierra la búsqueda");
    await p.close();
  });

  // Q2. Una respuesta que llega tarde no pisa a otra más nueva.
  await part("Q2 · respuesta vieja", async (check) => {
    const c = central(), base = c.answers[SEARCH], late = deferred();
    c.answers[SEARCH] = ({ url }) => (url.searchParams.get("q") === "linterna" ? late.promise : base({ url }));
    const p = await chatPanel(c);
    await p.page.fill("#chat-search", "linterna");
    await p.advance(300);
    check(searches(p).length === 1 && (await status(p)) === "Buscando…", `mientras llega la búsqueda dice «${await status(p)}»`);
    const newer = c.hits("ornitorrinco")[0];
    await p.page.fill("#chat-search", "ornitorrinco");
    await p.advance(300);
    await p.page.waitForSelector(`#chat-results [data-chat-result="${newer.id}"]`);
    check((await status(p)) === "1 mensaje", `con una sola coincidencia dice «${await status(p)}»`);
    late.resolve(c.search(new URLSearchParams("q=linterna&limit=20")));
    await new Promise((resolve) => setTimeout(resolve, 250));
    await p.advance(100);
    check(String(await resultIds(p)) === String([newer.id]) && (await status(p)) === "1 mensaje",
      `la respuesta vieja de «linterna» pisa a la de «ornitorrinco»: ${await resultIds(p)} / ${await status(p)}`);
    await p.close();
  });

  // Q3. Los resultados: orden, quién, fecha y hora en <time>, el trozo con cada tramo en un <mark>, la pestaña y el sitio del historial.
  await part("Q3", async (check) => {
    const c = central(), p = await chatPanel(c);
    check(c.messages.length > 200, `la prueba necesita más de 200 mensajes y hay ${c.messages.length}`);
    await searchNow(p, "camion");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    const want = c.hits("camion");
    check(want.length >= 5 && want.length < 20, `la prueba necesita entre 5 y 19 resultados de «camion» y hay ${want.length}`);
    check(String(await resultIds(p)) === String(want.map((m) => m.id)), `los resultados no van en el orden en que llegan: ${await resultIds(p)}`);
    check(await p.page.locator("#chat-results").isVisible() && !(await p.page.locator("#chat-scroll").isVisible()), "#chat-results no ocupa el sitio del historial");
    const tabs = await p.page.locator("#chat-tabs [role=tab]").evaluateAll((els) => els.map((el) => [el.getAttribute("aria-selected"), el.tabIndex]));
    check(tabs.length === 2 && tabs.every(([selected]) => selected === "false"), "con resultados de las dos pestañas, una sale elegida");
    check(tabs.some(([, index]) => index === 0), "con resultados no se llega a las pestañas con el tabulador");
    for (const m of want) await checkResult(p, check, c, m, "camion");
    const car = want.find((m) => m.text.startsWith("🚙")), cut = c.cut(car, "camion");
    check(cut.excerpt.indexOf("camión") !== cut.marks[0][0], `la prueba necesita un emoji delante de la marca: ${cut.excerpt} ${JSON.stringify(cut.marks)}`);
    const long = want.find((m) => m.text.startsWith("nota larga")), longCut = c.cut(long, "camion");
    check(longCut.excerpt.startsWith("…") && longCut.excerpt.endsWith("…") && longCut.marks[0][0] > 50, "la prueba necesita un trozo recortado por los dos lados");
    check(want.some((m) => m.author.bot), "la prueba necesita un mensaje del bot");
    await searchNow(p, "casa");
    const family = c.hits("casa").find((m) => m.text.startsWith("👨‍👩‍👧")), famCut = c.cut(family, "casa");
    check(Boolean(family) && famCut.marks[0][0] !== famCut.excerpt.indexOf("casa"), "la prueba necesita un emoji compuesto delante de la marca");
    for (const m of c.hits("casa")) await checkResult(p, check, c, m, "casa");
    // Buscar por el nombre de quien escribe, con tilde, y sin marcas en el texto.
    await searchNow(p, "jose");
    const byName = c.hits("jose");
    check(byName.length >= 2 && byName.every((m) => m.author.name === "JOSÉ" && c.cut(m, "jose").marks.length === 0), "la prueba necesita encontrar por el nombre, sin marcas");
    check(String(await resultIds(p)) === String(byName.map((m) => m.id)), "no encuentra por el nombre de quien escribe");
    for (const m of byName) await checkResult(p, check, c, m, "jose");
    // Nombres repetidos: dos cuentas que se llaman EVA, y una palabra dos veces en el mismo mensaje.
    await searchNow(p, "linterna");
    const twice = c.hits("linterna").find((m) => m.text.split("linterna").length > 2);
    check(twice && c.cut(twice, "linterna").marks.length === 2 && c.cut(twice, "linterna").marks[0][1] < c.cut(twice, "linterna").marks[1][0],
      "la prueba necesita un mensaje con dos marcas separadas");
    for (const m of c.hits("linterna")) await checkResult(p, check, c, m, "linterna");
    await p.close();
  });

  // Q3. Con NexoBot apagado, solo Administradores y sin decir la pestaña.
  await part("Q3 · sin NexoBot", async (check) => {
    const c = central();
    c.botEnabled = false;
    const p = await chatPanel(c);
    await searchNow(p, "linterna");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    const want = c.hits("linterna");
    check(want.length === 5 && want.every((m) => m.channel === "admins"), `la prueba necesita 5 resultados de Administradores y hay ${want.length}`);
    check(String(await resultIds(p)) === String(want.map((m) => m.id)), `con NexoBot apagado salen resultados de más: ${await resultIds(p)}`);
    for (const m of want) await checkResult(p, check, c, m, "linterna", { channel: false });
    check(!(await p.page.locator("#chat-results").innerText()).includes("Administradores"), "con NexoBot apagado dice en qué pestaña está");
    await p.close();
  });

  // Q3. Si NexoBot se apaga mientras se ven los resultados, el chat se entera como siempre.
  await part("Q3 · NexoBot se apaga", async (check) => {
    const c = central(), p = await chatPanel(c);
    await searchNow(p, "linterna");
    c.botEnabled = false;
    await p.advance(40000);
    check(!(await p.page.locator("#chat-tabs").isVisible()), "con los resultados a la vista no se entera de que NexoBot se ha apagado");
    await p.close();
  });

  // Q4. Cuántos hay, «Buscando…», «Ver más antiguos» (añade debajo sin mover lo que se ve) y sin resultados.
  await part("Q4", async (check) => {
    const c = central(), base = c.answers[SEARCH], hold = deferred();
    c.answers[SEARCH] = ({ url }) => (url.searchParams.get("q") === "patrulla" && !url.searchParams.has("before_id") ? hold.promise : base({ url }));
    const p = await chatPanel(c);
    await p.page.fill("#chat-search", "patrulla");
    await p.advance(300);
    check((await status(p)) === "Buscando…" && await p.page.locator("#chat-search-status").getAttribute("role") === "status",
      `mientras llega no dice «Buscando…» en una zona role=status: «${await status(p)}»`);
    hold.resolve(c.search(new URLSearchParams("q=patrulla&limit=20")));
    await p.page.waitForFunction(() => document.querySelectorAll("#chat-results [data-chat-result]").length === 20);
    const all = c.hits("patrulla");
    check(all.length > 20 && all.length < 40, `la prueba necesita más de 20 y menos de 40 resultados de «patrulla»: ${all.length}`);
    check((await status(p)) === "Más de 20 mensajes", `con has_more dice «${await status(p)}»`);
    const more = p.page.locator("#chat-results-more");
    check(await more.isVisible() && (await more.textContent()).trim() === "Ver más antiguos", "no sale «Ver más antiguos» con has_more");
    check(String(await resultIds(p)) === String(all.slice(0, 20).map((m) => m.id)), "la primera página no son los 20 más nuevos");
    await more.scrollIntoViewIfNeeded();
    const before = await p.page.evaluate(() => {
      const first = document.querySelector("#chat-results [data-chat-result]"), boxes = [];
      for (let node = first.parentElement; node; node = node.parentElement) if (node.scrollHeight > node.clientHeight + 1) boxes.push(node);
      window.__nodes = [...document.querySelectorAll("#chat-results [data-chat-result]")];
      window.__boxes = boxes;
      return boxes.map((node) => node.scrollTop);
    });
    await more.click();
    await p.page.waitForFunction(() => document.querySelectorAll("#chat-results [data-chat-result]").length === 23);
    check(String(await resultIds(p)) === String(all.map((m) => m.id)), `al pedir más no salen los 23 en orden: ${await resultIds(p)}`);
    const after = await p.page.evaluate(() => window.__boxes.map((node) => node.scrollTop));
    check(await p.page.evaluate(() => {
      const now = [...document.querySelectorAll("#chat-results [data-chat-result]")];
      return window.__nodes.every((node, i) => node === now[i] && node.isConnected);
    }), "«Ver más antiguos» vuelve a pintar los resultados que ya estaban");
    check(after.every((value, i) => Math.abs(value - before[i]) <= 2), `«Ver más antiguos» mueve lo que se estaba viendo: scroll ${before} → ${after}`);
    check((await status(p)) === "23 mensajes" && !(await more.isVisible()), `con todo cargado dice «${await status(p)}» y «Ver más antiguos» ${await more.isVisible() ? "sigue" : "no"} a la vista`);
    for (const [q, words] of [["linterna", "7 mensajes"], ["ornitorrinco", "1 mensaje"]]) {
      await searchNow(p, q);
      check((await status(p)) === words && !(await more.isVisible()), `«${q}»: dice «${await status(p)}» y «Ver más antiguos» ${await more.isVisible() ? "se ve" : "no se ve"}`);
    }
    await searchNow(p, "zzznoexiste");
    check((await status(p)) === "Ningún mensaje con «zzznoexiste»." && (await resultIds(p)).length === 0, `sin resultados dice «${await status(p)}»`);
    await p.close();
  });

  // Q4. Si falla: el error y «Reintentar», que vuelve a buscar.
  await part("Q4 · error", async (check) => {
    const c = central(), base = c.answers[SEARCH];
    let broken = true;
    c.answers[SEARCH] = (ctx) => (broken ? { status: 500, body: { detail: "prueba: el buscador se ha roto" } } : base(ctx));
    const p = await chatPanel(c);
    await p.page.fill("#chat-search", "ornitorrinco");
    await p.page.press("#chat-search", "Enter");
    await p.page.waitForSelector("#chat-search-retry:visible");
    const shown = await status(p);
    check(shown.includes("el buscador se ha roto") || /error/i.test(shown), `si falla no dice el error: «${shown}»`);
    check((await p.page.locator("#chat-search-retry").textContent()).trim() === "Reintentar", "el botón de reintentar no dice «Reintentar»");
    broken = false;
    await p.page.click("#chat-search-retry");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    check((await status(p)) === "1 mensaje" && !(await p.page.locator("#chat-search-retry").isVisible()), `«Reintentar» no vuelve a buscar: «${await status(p)}»`);
    await p.close();
  });

  // Q4. Si falla «Ver más antiguos», el error y «Reintentar» salen al final, donde se estaba mirando, y al acertar se ve lo que llega.
  await part("Q4 · error al pedir más", async (check) => {
    const c = central(), base = c.answers[SEARCH];
    let broken = true;
    c.answers[SEARCH] = (ctx) => (broken && ctx.url.searchParams.has("before_id") ? { status: 500, body: { detail: "prueba: el buscador se ha roto" } } : base(ctx));
    const p = await chatPanel(c);
    await searchNow(p, "patrulla");
    const result = async (index) => `#chat-results [data-chat-result="${(await resultIds(p))[index]}"]`;
    const inView = (selector) => p.page.locator(selector).evaluate((el) => {
      const r = el.getBoundingClientRect(), box = document.querySelector("#chat-results").getBoundingClientRect();
      return r.height > 0 && r.top >= Math.max(0, box.top) - 1 && r.bottom <= Math.min(innerHeight, box.bottom) + 1;
    });
    await p.page.locator("#chat-results-more").scrollIntoViewIfNeeded();
    await p.page.click("#chat-results-more");
    await p.page.waitForSelector("#chat-search-retry:visible");
    const last = await result(19);
    check(await inView("#chat-search-retry") && await inView(last), "si falla «Ver más antiguos», la lista salta o «Reintentar» no queda a la vista");
    check(await p.page.evaluate((selector) => document.querySelector(selector).getBoundingClientRect().bottom <=
      document.querySelector("#chat-search-retry").getBoundingClientRect().top + 1, last), "«Reintentar» no está al final de la lista");
    const words = await p.page.locator("#chat-search-retry").evaluate((el) => el.parentElement.innerText.replace("Reintentar", "").trim());
    check(words.length > 0, "junto a «Reintentar» no dice qué ha pasado");
    broken = false;
    await p.page.press("#chat-search-retry", "Enter");
    await p.page.waitForFunction(() => document.querySelectorAll("#chat-results [data-chat-result]").length === 23);
    check(await inView(await result(20)), "al reintentar, lo que llega queda fuera de la vista");
    check(await p.page.evaluate(() => Boolean(document.activeElement.closest("#chat-results"))), "al reintentar se pierde el foco");
    check((await status(p)) === "23 mensajes" && !(await p.page.locator("#chat-search-retry").isVisible()), `al reintentar dice «${await status(p)}» o sigue «Reintentar»`);
    await p.close();
  });

  // Q5. Abrir uno de la otra pestaña: su canal, los 50 que acaban en él y los 50 siguientes, a la vista, señalado y con el foco.
  await part("Q5", async (check) => {
    const c = central(), p = await chatPanel(c);
    const target = c.hits("casa").find((m) => m.channel === "nexobot");
    check(Boolean(target), "la prueba necesita un resultado del canal de NexoBot");
    await searchNow(p, "casa");
    await p.page.waitForSelector(`#chat-results [data-chat-result="${target.id}"]`);
    await p.page.click(`#chat-results [data-chat-result="${target.id}"]`);
    await p.page.waitForSelector(`[data-message="${target.id}"][data-found]`);
    check(await tab(p, "NexoBot").getAttribute("aria-selected") === "true", "no lleva a la pestaña de su canal");
    const asked = calls(p, MESSAGES).map((call) => new URLSearchParams(call.search));
    const ending = asked.find((q) => q.get("channel") === "nexobot" && q.get("before_id") === String(target.id + 1) && q.get("limit") === "50");
    const following = asked.find((q) => q.get("channel") === "nexobot" && q.get("after_id") === String(target.id) && q.get("limit") === "50");
    check(Boolean(ending) && Boolean(following), "no pide los 50 que acaban en él (before_id=id+1) y los 50 siguientes (after_id=id)");
    const channelIds = c.messages.filter((m) => m.channel === "nexobot").map((m) => m.id), at = channelIds.indexOf(target.id);
    const want = channelIds.slice(Math.max(0, at - 49), at + 51);
    check(String(await rows(p)) === String(want), `la conversación no son los 50 que acaban en él y los 50 siguientes (${(await rows(p)).length} filas)`);
    const found = p.page.locator(`[data-message="${target.id}"]`);
    check(await p.page.locator("[data-message][data-found]").count() === 1 && await found.getAttribute("data-found") !== null, "la fila abierta no lleva data-found o lo llevan otras");
    check(await found.evaluate((node) => {
      const r = node.getBoundingClientRect(), box = node.closest("#chat-scroll")?.getBoundingClientRect(), w = document.documentElement.clientWidth, h = innerHeight;
      return r.width > 0 && r.height > 0 && r.top >= Math.max(0, box ? box.top : 0) - 1 && r.bottom <= Math.min(h, box ? box.bottom : h) + 1 && r.left >= -1 && r.right <= w + 1;
    }), "el mensaje abierto no está a la vista");
    check(await found.evaluate((node) => Boolean(document.activeElement && document.activeElement.closest(`[data-message="${node.dataset.message}"]`))), "el mensaje abierto no tiene el foco");
    const seen = await found.innerText();
    check(seen.includes(target.text) && seen.includes("CARLA"), `la fila abierta no enseña el mensaje: ${seen.slice(0, 120)}`);
    check(/\d{1,2}\/\d{1,2}/.test(await found.locator("time").first().getAttribute("aria-label") || ""), "la hora de la fila no dice el día al lector de pantalla");
    check(!(await p.page.locator("#chat-results").isVisible()), "siguen a la vista los resultados");
    await p.close();
  });

  // Q5. El día, entre mensajes de días distintos y antes del primero: uno por día, también en el chat de siempre y al cargar por arriba o por abajo.
  await part("Q5 · los días", async (check) => {
    const c = central({}, 3600000), p = await chatPanel(c), target = oldTarget(c);
    const dayKey = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Madrid", year: "numeric", month: "2-digit", day: "2-digit" });
    async function days(where) {
      const seen = await p.page.locator("#chat-scroll :is([data-chat-day], [data-message])").evaluateAll((els) => els.map((el) => el.dataset.chatDay || Number(el.dataset.message)));
      const want = [];
      let last;
      for (const id of await rows(p)) {
        const day = dayKey.format(new Date(c.messages[id - 1].at * 1000));
        if (day !== last) want.push(last = day);
        want.push(id);
      }
      const only = (list) => list.filter((value) => typeof value === "string").join(", ");
      check(new Set(want.filter((value) => typeof value === "string")).size > 1, `${where}: la prueba necesita más de un día`);
      check(String(seen) === String(want), `${where}: no hay un día delante de cada grupo. Salen ${only(seen)} y son ${only(want)}`);
    }
    await days("el chat de siempre");
    const words = new Map(await p.page.locator("#chat-scroll [data-chat-day]").evaluateAll((els) => els.map((el) => [el.dataset.chatDay, el.textContent.trim()])));
    check(words.get("2026-12-22") === "Hoy" && words.get("2026-12-21") === "Ayer", `el día de hoy y el de ayer dicen «${words.get("2026-12-22")}» y «${words.get("2026-12-21")}»`);
    await openResult(p, "patrulla", target.id);
    await days("un mensaje abierto");
    for (const [button, where] of [["#chat-older", "al cargar anteriores"], ["#chat-newer", "al ver los siguientes"]]) {
      const count = (await rows(p)).length;
      await p.page.locator(button).evaluate((node) => node.click());
      check(await p.until(async () => (await rows(p)).length > count), `${where}: no llega nada`);
      await days(where);
    }
    await p.close();
  });

  // Q6. Mirando un mensaje antiguo: lo que llega no se mezcla, no se marca leído y los sin leer siguen al día.
  await part("Q6 · mirando uno antiguo", async (check) => {
    const c = central(), p = await chatPanel(c);
    const target = oldTarget(c);
    check(target && c.hits("patrulla").indexOf(target) < 20, "la prueba necesita un mensaje antiguo en la primera página de resultados");
    const reads = calls(p, READ).length;
    await openResult(p, "patrulla", target.id);
    check(await p.page.locator("#chat-newer").isVisible() && (await p.page.locator("#chat-newer").textContent()).trim() === "Ver los siguientes", "no sale «Ver los siguientes» con mensajes por debajo");
    check(await p.page.locator("#chat-latest").isVisible() && (await p.page.locator("#chat-latest").textContent()).trim() === "Ir a lo último", "no sale «Ir a lo último»");
    const shown = await rows(p);
    check(calls(p, READ).length === reads, "abrir un mensaje antiguo ya marca como leído");
    const fresh = c.say("admins", B, "mensaje nuevo mientras miras uno viejo"), unreadBefore = calls(p, UNREAD).length;
    await p.advance(12000);
    check(calls(p, READ).length === reads, "mirando uno antiguo marca como leído");
    check(await p.page.locator(`[data-message="${fresh.id}"]`).count() === 0 && String(await rows(p)) === String(shown), "los mensajes que llegan se mezclan con los antiguos");
    check(await p.until(() => calls(p, UNREAD).length > unreadBefore), "mirando uno antiguo deja de mirar los sin leer");
    const counter = await p.page.evaluate(() => {
      const node = document.querySelector("#chat-unread-admins");
      return node ? { text: node.textContent.trim(), shown: Boolean(node.checkVisibility() && !node.closest("[hidden]")) } : null;
    });
    check(counter && counter.shown && counter.text === "1", `el contador de sin leer de Administradores no sigue al día: ${JSON.stringify(counter)}`);
    await p.close();
  });

  // Q6. «Cargar mensajes anteriores» funciona como siempre y no mueve lo que se estaba viendo.
  await part("Q6 · anteriores", async (check) => {
    const c = central(), p = await chatPanel(c);
    const target = oldTarget(c);
    check(Boolean(target), "la prueba necesita un mensaje antiguo con 50 anteriores");
    await openResult(p, "patrulla", target.id);
    const shown = await rows(p), first = shown[0];
    check(shown.length > 50, `la prueba necesita que queden mensajes anteriores: ${shown.length} filas`);
    await p.page.locator("#chat-scroll").evaluate((log) => { log.scrollTop = 100; });
    const top = () => p.page.locator(`[data-message="${first}"]`).evaluate((node) => node.getBoundingClientRect().top);
    const before = await top();
    // Playwright lo llevaría arriba del todo, y allí el chat los carga él solo.
    await p.page.locator("#chat-older").evaluate((button) => button.click());
    check(await p.until(async () => (await rows(p)).length > shown.length), "«Cargar mensajes anteriores» no trae los anteriores");
    const older = await rows(p);
    const left = c.messages.filter((m) => m.channel === target.channel && m.id < first).length;
    check(String(older.slice(older.length - shown.length)) === String(shown) && older.length === shown.length + Math.min(50, left), "al cargar anteriores no se añaden 50 por delante");
    check(Math.abs(await top() - before) <= 3, `«Cargar mensajes anteriores» mueve lo que se estaba viendo: ${before} → ${await top()}`);
    await p.close();
  });

  // Q6. «Ver los siguientes» baja de 50 en 50 hasta el final, y entonces es el chat de siempre: llegan los nuevos y se marcan leídos.
  await part("Q6 · hasta el final", async (check) => {
    const c = central(), p = await chatPanel(c);
    const target = oldTarget(c);
    check(Boolean(target), "la prueba necesita un mensaje antiguo con más de 50 siguientes");
    const reads = calls(p, READ).length;
    await openResult(p, "patrulla", target.id);
    const channelIds = c.messages.filter((m) => m.channel === target.channel).map((m) => m.id);
    for (let turns = 0; await p.page.locator("#chat-newer").isVisible(); turns++) {
      check(turns < 10, "«Ver los siguientes» no llega al final en diez clics");
      if (turns >= 10) break;
      const count = (await rows(p)).length;
      await p.page.click("#chat-newer");
      check(await p.until(async () => (await rows(p)).length > count), `«Ver los siguientes» no trae los 50 que siguen (${count} filas)`);
    }
    const all = await rows(p);
    check(!await p.page.locator("#chat-newer").isVisible() && all[all.length - 1] === channelIds[channelIds.length - 1],
      `«Ver los siguientes» no baja hasta el final: acaba en ${all[all.length - 1]} y el canal en ${channelIds[channelIds.length - 1]}`);
    check(await below(p) > 100, "la prueba necesita que lo último quede fuera de la vista");
    const fresh = c.say("admins", C, "llega cuando ya no queda nada por debajo");
    await p.advance(9000);
    check(await p.page.locator(`[data-message="${fresh.id}"]`).count() === 1, "en el final del chat no llegan los mensajes nuevos");
    check(calls(p, READ).length === reads, "marca como leído lo que aún no se ha visto");
    await toEnd(p);
    await p.advance(4000);
    check(await p.until(() => calls(p, READ).length > reads && calls(p, READ).at(-1).body?.last_id === fresh.id),
      `al bajar del todo no se marca leído hasta el nuevo: ${JSON.stringify(calls(p, READ).at(-1)?.body)}`);
    const second = c.say("admins", A, "y otro más, que el chat sigue vivo");
    await p.advance(6000);
    check(await p.page.locator(`[data-message="${second.id}"]`).isVisible(), "el chat no sigue vivo después de llegar al final");
    await p.close();
  });

  // Q6. Abrir uno viejo con menos de 50 detrás trae todo lo demás, pero no lo da por leído. «Ir a lo último» solo tiene que bajar.
  await part("Q6 · lo que no se ha visto", async (check) => {
    const c = central(), p = await chatPanel(c), unread = p.page.locator("#chat-unread-nexobot");
    const target = c.hits("patrulla").slice(0, 20).filter((m) => m.channel === "nexobot").at(-1);
    const later = c.messages.filter((m) => m.channel === "nexobot" && m.id > target.id).length;
    check(later > 20 && later < 50, `la prueba necesita entre 20 y 50 mensajes detrás y hay ${later}`);
    await p.advance(12000);
    check(await p.until(() => unread.isVisible()), "la prueba necesita mensajes sin leer en NexoBot");
    await openResult(p, "patrulla", target.id);
    await p.advance(12000);
    const read = () => calls(p, READ).filter((call) => call.body?.channel === "nexobot");
    check(!read().length && await unread.isVisible(), "da por leídos los de NexoBot que no se han visto");
    const shown = await rows(p);
    await p.page.click("#chat-latest");
    await p.advance(4000);
    check(await p.until(() => read().at(-1)?.body?.last_id === c.latest("nexobot")), "«Ir a lo último» no marca como leído hasta el último");
    check(await below(p) <= 6 && !(await p.page.locator("#chat-latest").isVisible()) && !(await unread.isVisible()), "«Ir a lo último» no baja del todo o no quita su aviso");
    check(String(await rows(p)) === String(shown), "«Ir a lo último» vuelve a cargar lo que ya estaba");
    await p.close();
  });

  // Q6. «Ir a lo último» vuelve al chat de siempre; enviar un mensaje, también.
  await part("Q6 · volver a lo último", async (check) => {
    const c = central(), p = await chatPanel(c);
    const target = oldTarget(c);
    check(Boolean(target), "la prueba necesita un mensaje antiguo con 50 siguientes");
    await openResult(p, "patrulla", target.id);
    const fresh = c.say("admins", B, "mensaje nuevo mientras miras uno viejo");
    await p.advance(6000);
    check(await p.page.locator(`[data-message="${fresh.id}"]`).count() === 0, "antes de volver a lo último ya se mezcla el mensaje nuevo");
    const reads = calls(p, READ).length;
    await p.page.click("#chat-latest");
    check(await p.until(async () => await p.page.locator(`[data-message="${fresh.id}"]`).isVisible()), "«Ir a lo último» no enseña el mensaje nuevo");
    const lastRead = calls(p, READ).at(-1);
    check(calls(p, READ).length > reads && lastRead?.body?.last_id === fresh.id, `«Ir a lo último» no marca como leído hasta el último: ${JSON.stringify(lastRead?.body)}`);
    check(!(await p.page.locator("#chat-newer").isVisible()) && !(await p.page.locator("#chat-latest").isVisible()), "al volver a lo último siguen los botones de la conversación antigua");
    await openResult(p, "patrulla", target.id);
    const sent = "respuesta desde la búsqueda";
    await p.page.fill("#chat-text", sent);
    await p.page.press("#chat-text", "Enter");
    check(await p.until(() => calls(p, "POST /api/chat/messages").some((call) => call.body?.text === sent && call.body?.channel === "admins")), "enviar desde un mensaje antiguo no manda el mensaje por su canal");
    const mine = c.messages[c.messages.length - 1];
    check(await p.until(async () => await p.page.locator(`[data-message="${mine.id}"]`).isVisible()), "enviar un mensaje no vuelve a lo último con el enviado");
    check(!(await p.page.locator("#chat-newer").isVisible()) && !(await p.page.locator("#chat-latest").isVisible()), "tras enviar siguen los botones de la conversación antigua");
    await p.close();
  });

  // Q6. Abrir uno de los últimos (no queda nada por debajo): es el chat de siempre y sigue vivo.
  await part("Q6 · el último", async (check) => {
    const c = central(), p = await chatPanel(c);
    const last = c.messages.filter((m) => m.channel === "admins").pop();
    await searchNow(p, "azul");
    check(String(await resultIds(p)) === String([last.id]), `«azul» debería encontrar solo el último mensaje de Administradores: ${await resultIds(p)}`);
    await p.page.click(`#chat-results [data-chat-result="${last.id}"]`);
    await p.page.waitForSelector(`[data-message="${last.id}"][data-found]`);
    check(!(await p.page.locator("#chat-newer").isVisible()), "con el último abierto sale «Ver los siguientes» sin nada por debajo");
    const fresh = c.say("admins", B, "llega después del último abierto"), reads = calls(p, READ).length;
    await p.advance(9000);
    check(await p.page.locator(`[data-message="${fresh.id}"]`).isVisible(), "con el último abierto no llegan los mensajes nuevos");
    const lastRead = calls(p, READ).at(-1);
    check(calls(p, READ).length > reads && lastRead?.body?.last_id === fresh.id, `con el último abierto no se marcan como leídos: ${JSON.stringify(lastRead?.body)}`);
    const second = c.say("admins", C, "y el chat sigue vivo");
    await p.advance(6000);
    check(await p.page.locator(`[data-message="${second.id}"]`).isVisible(), "el chat deja de estar vivo tras abrir el último");
    await p.close();
  });

  // Q7. «Volver a los resultados»: la lista donde estaba, el foco en el que se abrió y sin pedirla otra vez.
  await part("Q7", async (check) => {
    const c = central(), p = await chatPanel(c);
    await searchNow(p, "linterna");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    const ids = await resultIds(p), target = ids[2];
    await p.page.click(`#chat-results [data-chat-result="${target}"]`);
    await p.page.waitForSelector(`[data-message="${target}"][data-found]`);
    const back = p.page.locator("#chat-results-back");
    check(await back.isVisible() && (await back.textContent()).trim() === "Volver a los resultados", "con un mensaje abierto no sale «Volver a los resultados»");
    await p.page.evaluate(() => { window.__results = [...document.querySelectorAll("#chat-results [data-chat-result]")]; });
    const before = searches(p).length;
    await back.click();
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    await p.until(async () => await p.page.locator("#chat-results").isVisible());
    check(searches(p).length === before, "«Volver a los resultados» vuelve a pedir la búsqueda");
    check(String(await resultIds(p)) === String(ids), "al volver no enseña la lista donde estaba");
    check(await p.page.evaluate(() => {
      const now = [...document.querySelectorAll("#chat-results [data-chat-result]")];
      return window.__results.every((node, i) => node === now[i] && node.isConnected);
    }), "al volver vuelve a pintar la lista");
    check(await p.page.evaluate((id) => document.activeElement === document.querySelector(`#chat-results [data-chat-result="${id}"]`), target),
      "al volver el foco no está en el resultado que se abrió");
    check(!(await p.page.locator("#chat-scroll").isVisible()), "al volver a los resultados sigue a la vista el historial");
    await p.close();
  });

  // Q8. Cerrar con Esc, con su botón de borrar o dejándolo vacío: vuelve el chat donde estaba, o el mensaje abierto, y el borrador sigue ahí.
  await part("Q8", async (check) => {
    const c = central(), p = await chatPanel(c);
    const draft = "borrador a medio escribir", initial = await rows(p);
    await p.page.fill("#chat-text", draft);
    await p.page.locator("#chat-scroll").evaluate((log) => { log.scrollTop = 200; });
    await searchNow(p, "linterna");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    await p.page.press("#chat-search", "Escape");
    check(!(await p.page.locator("#chat-results").isVisible()) && await p.page.locator("#chat-scroll").isVisible(), "Esc no cierra la búsqueda");
    check(String(await rows(p)) === String(initial), "al cerrar con Esc no vuelve el chat donde estaba");
    check(await p.page.inputValue("#chat-text") === draft, "Esc pierde el borrador");
    check(await tab(p, "Administradores").getAttribute("aria-selected") === "true", "al cerrar la búsqueda la pestaña no vuelve a estar elegida");
    const top = await p.page.locator("#chat-scroll").evaluate((log) => log.scrollTop);
    check(Math.abs(top - 200) <= 2, `al cerrar la búsqueda el chat no queda donde estaba: de 200 a ${top}`);
    await toEnd(p);
    await searchNow(p, "casa");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    const fresh = c.say("admins", B, "llega mientras se busca");
    await p.page.click("#chat-search-clear");
    check(!(await p.page.locator("#chat-results").isVisible()) && (await p.page.inputValue("#chat-search")) === "", "su botón de borrar no cierra la búsqueda o no vacía el buscador");
    check(await p.until(async () => await p.page.locator(`[data-message="${fresh.id}"]`).count() === 1 && await below(p) <= 6), "si se estaba abajo del todo, al cerrar no se ve lo último");
    check(await p.page.inputValue("#chat-text") === draft, "el botón de borrar pierde el borrador");
    await searchNow(p, "casa");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    await p.page.fill("#chat-search", "");
    check(!(await p.page.locator("#chat-results").isVisible()) && await p.page.locator("#chat-scroll").isVisible(), "dejarlo vacío no cierra la búsqueda");
    check(await p.page.inputValue("#chat-text") === draft, "dejarlo vacío pierde el borrador");
    await searchNow(p, "linterna");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    const opened = (await resultIds(p))[0];
    check(c.messages.find((m) => m.id === opened).channel === "admins", "la prueba necesita abrir uno del canal de Administradores");
    await p.page.click(`#chat-results [data-chat-result="${opened}"]`);
    await p.page.waitForSelector(`[data-message="${opened}"][data-found]`);
    await p.page.press("#chat-search", "Escape");
    check(!(await p.page.locator("#chat-results").isVisible()) && await p.page.locator(`[data-message="${opened}"][data-found]`).isVisible(),
      "con un mensaje abierto, Esc deja de verlo");
    check(await p.page.inputValue("#chat-text") === draft, "Esc con un mensaje abierto pierde el borrador");
    await p.page.fill("#chat-search", "patrulla");
    await p.page.press("#chat-search", "Enter");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    await tab(p, "NexoBot").click();
    check(await p.until(async () => !(await p.page.locator("#chat-results").isVisible())), "pulsar una pestaña no cierra la búsqueda");
    check(await p.until(async () => (await tab(p, "NexoBot").getAttribute("aria-selected")) === "true"), "pulsar una pestaña no enseña ese canal");
    const newest = c.messages.filter((m) => m.channel === "nexobot").slice(-50).map((m) => m.id);
    check(await p.until(async () => String(await rows(p)) === String(newest)), `la pestaña no enseña el canal por lo último: ${(await rows(p)).length} filas`);
    await tab(p, "Administradores").click();
    check(await p.until(async () => (await rows(p)).length === 50), "al volver a Administradores no carga lo último");
    check(await p.page.inputValue("#chat-text") === draft, "cambiar de pestaña pierde el borrador");
    await p.close();
  });

  // Q9. La búsqueda de la cabecera: dos letras o más, un cuarto de segundo, limit=20, grupo «Chat» el último, «Ver más» y el fallo.
  await part("Q9", async (check) => {
    const c = central(), base = c.answers[SEARCH], p = await chatPanel(c);
    await p.page.fill("#global-search", "p");
    await p.advance(600);
    check(searches(p).length === 0, "con una sola letra pide /api/chat/search");
    await p.page.fill("#global-search", "pa");
    await p.advance(200);
    check(searches(p).length === 0, "pide en la cabecera antes de un cuarto de segundo");
    await p.advance(150);
    const asked = searches(p)[0] || new URLSearchParams();
    check(searches(p).length === 1 && asked.get("q") === "pa" && asked.get("limit") === "20" && !asked.has("channel"),
      `la cabecera no pide /api/chat/search?q=…&limit=20: ${searches(p).map((q) => q.toString()).join(" | ")}`);
    const hold = deferred();
    c.answers[SEARCH] = ({ url }) => (url.searchParams.get("q") === "mapa" ? hold.promise : base({ url }));
    await p.page.fill("#global-search", "mapa");
    await p.advance(300);
    const groups = p.page.locator("#search-results [role=group]");
    check(await groups.count() >= 1 && (await groups.first().innerText()).includes("Mapa"), "los demás grupos de la cabecera esperan al chat");
    const note = await p.page.locator("#search-note").textContent();
    check(note.includes("Buscando en el chat…"), `mientras busca en el chat la nota dice «${note}»`);
    hold.resolve(c.search(new URLSearchParams("q=mapa&limit=20")));
    const chatGroupReady = () => [...document.querySelectorAll("#search-results [role=group]")].some((g) => (g.getAttribute("aria-label") || "").startsWith("Chat"));
    await p.page.waitForFunction(chatGroupReady);
    const lastIsChat = () => {
      const found = [...document.querySelectorAll("#search-results [role=group]")];
      return found.length > 0 && (found[found.length - 1].getAttribute("aria-label") || "").startsWith("Chat");
    };
    check(await p.page.evaluate(lastIsChat), "el grupo «Chat» no es el último de la cabecera");
    const chatGroup = groups.last(), options = chatGroup.locator('[role="option"]'), want = c.hits("mapa").slice(0, 5);
    check(await options.count() === want.length, `el grupo «Chat» trae ${await options.count()} opciones y son ${want.length}`);
    for (const [i, m] of want.entries()) {
      const line = await options.nth(i).innerText(), cut = c.cut(m, "mapa");
      check(line.includes(cut.excerpt) && line.includes(m.author.name) && hasClock(line, m.at) && line.includes(m.channel === "nexobot" ? "NexoBot" : "Administradores"),
        `la opción ${i + 1} no lleva el trozo, quién, cuándo y en qué pestaña: «${line}»`);
    }
    const pick = want.findIndex((m) => m.channel === "nexobot");
    check(pick >= 0, "la prueba necesita un resultado de NexoBot en la cabecera");
    await options.nth(pick).click();
    await p.page.waitForSelector(`[data-message="${want[pick].id}"][data-found]`);
    check(await p.page.locator("#tab-chat").isVisible() && await tab(p, "NexoBot").getAttribute("aria-selected") === "true", "elegir una opción de la cabecera no la abre como en Q5");
    check(!(await p.page.locator("#search-results").isVisible()), "la búsqueda de la cabecera sigue abierta al elegir");
    await p.page.fill("#global-search", "patrulla");
    await p.advance(300);
    await p.page.waitForFunction(chatGroupReady);
    const chatOptions = groups.last().locator('[role="option"]'), chatCount = await chatOptions.count();
    const chatLast = (await chatOptions.last().innerText()).trim();
    check(chatCount === 6 && chatLast === "Ver más", `con has_more la cabecera trae ${chatCount} opciones y la última es «${chatLast}»`);
    const before = searches(p).length;
    await chatOptions.last().click();
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    check(await p.page.locator("#tab-chat").isVisible() && (await p.page.inputValue("#chat-search")) === "patrulla", "«Ver más» no lleva al chat con la búsqueda puesta");
    check(searches(p).length === before, "«Ver más» vuelve a pedir lo que la cabecera ya tiene");
    check((await resultIds(p)).length === 20 && (await status(p)) === "Más de 20 mensajes", `«Ver más» no enseña los resultados en el chat: «${await status(p)}»`);
    await p.page.fill("#global-search", "linterna");
    await p.advance(300);
    await p.page.waitForFunction(chatGroupReady);
    const again = searches(p).length, opened = c.hits("linterna")[2];
    await groups.last().locator('[role="option"]').nth(2).click();
    await p.page.waitForSelector(`[data-message="${opened.id}"][data-found]`);
    await p.page.click("#chat-results-back");
    check(String(await resultIds(p)) === String(c.hits("linterna").map((m) => m.id)) && searches(p).length === again,
      `desde la cabecera, «Volver a los resultados» no enseña los de siempre o los pide otra vez: ${(await resultIds(p)).length}`);
    check(await p.page.evaluate((id) => document.activeElement.dataset.chatResult === id, String(opened.id)), "al volver, el foco no está en el que se abrió desde la cabecera");
    c.answers[SEARCH] = (ctx) => (ctx.url.searchParams.get("q") === "mapa" ? { status: 500, body: { detail: "prueba" } } : base(ctx));
    await p.page.fill("#global-search", "mapa");
    await p.advance(400);
    await p.page.waitForFunction(() => document.querySelector("#search-note").textContent.includes("No se ha podido buscar en el chat."));
    const labels = await p.page.locator("#search-results [role=group]").evaluateAll((els) => els.map((e) => e.getAttribute("aria-label") || ""));
    check(labels.length >= 1 && labels.every((label) => !label.startsWith("Chat")), `si falla el chat no salen los demás grupos o sale el grupo «Chat»: ${labels.join(" | ")}`);
    await p.close();
  });

  // Q10. Sin permiso de chat: ni buscador ni grupo «Chat», y ninguna petición al chat.
  await part("Q10", async (check) => {
    const c = central(), p = await open({ clock: true, answers: c.answers, perms: ["players.view", "map.view", "incidents.view"] });
    check(!(await p.page.locator("#chat-search").isVisible()), "sin permiso de chat hay buscador a la vista");
    await p.page.fill("#global-search", "camion");
    await p.advance(1500);
    check(!chatCalls(p).length, "sin permiso de chat pide " + chatCalls(p).join(", "));
    const labels = await p.page.locator("#search-results [role=group]").evaluateAll((els) => els.map((e) => e.getAttribute("aria-label") || ""));
    check(!labels.some((label) => label.startsWith("Chat")), "sin permiso de chat sale el grupo «Chat»: " + labels.join(" | "));
    await p.page.fill("#global-search", "mapa");
    await p.advance(600);
    check((await p.page.locator("#search-results [role=group]").first().innerText()).includes("Mapa"), "sin permiso de chat la búsqueda de la cabecera no encuentra lo demás");
    await p.close();
  });

  // Q10. Un 403 del chat: se dice el error y no se sigue pidiendo lo que la cuenta no puede ver.
  await part("Q10 · 403 del chat", async (check) => {
    const c = central(), denied = () => ({ status: 403, body: { detail: "prueba: chat sin permiso" } });
    const p = await open({ clock: true, answers: { ...c.answers, [MESSAGES]: denied, [UNREAD]: denied } });
    await p.tab("chat");
    check(await p.until(async () => /prueba: chat sin permiso|No tienes permiso/.test(await p.page.locator("#tab-chat").innerText())), "con un 403 del chat no dice el error");
    await p.advance(30000);
    check(calls(p, MESSAGES).length <= 2 && calls(p, UNREAD).length <= 2, `con un 403 del chat sigue pidiendo: ${calls(p, MESSAGES).length} de mensajes y ${calls(p, UNREAD).length} de sin leer`);
    check(!calls(p, READ).length, "con un 403 del chat manda marcar como leído");
    await p.close();
  });

  // Q10. El panel local: sin central no hay buscador ni grupo «Chat» y no sale ninguna petición al chat.
  await part("Q10 · panel local", async (check) => {
    const c = central();
    const local = {
      ...c.answers,
      "GET /api/servers": { status: 404, body: {} },
      "GET /api/state": () => copy(recorded["GET /api/servers/nexo-1/state"].body),
      "GET /api/map": () => copy(recorded["GET /api/servers/nexo-1/map"].body),
      "GET /api/server-events": { events: [] },
    };
    const p = await open({ clock: true, answers: local });
    check(!(await p.page.locator("#chat-search").isVisible()), "en el panel local hay buscador de chat");
    await p.page.fill("#global-search", "mapa");
    await p.advance(1500);
    check(!chatCalls(p).length, "en el panel local pide " + chatCalls(p).join(", "));
    const labels = await p.page.locator("#search-results [role=group]").evaluateAll((els) => els.map((e) => e.getAttribute("aria-label") || ""));
    check(labels.some((label) => label.startsWith("Vistas")) && !labels.some((label) => label.startsWith("Chat")), "en el panel local los grupos son: " + labels.join(" | "));
    await p.close();
  });

  // Q11. Un texto o un nombre con <img onerror> sale como texto en los resultados, en la conversación y en la cabecera.
  await part("Q11", async (check) => {
    const c = central(), p = await chatPanel(c);
    await searchNow(p, "veneno");
    await p.page.waitForSelector("#chat-results [data-chat-result]");
    const want = c.hits("veneno");
    check(want.length === 2 && want.some((m) => m.author.name === XSS) && want.some((m) => m.text.includes(XSS)), "la prueba necesita un texto y un nombre con HTML");
    const list = await p.page.locator("#chat-results").innerText();
    check(list.includes(XSS), "el HTML no sale como texto en los resultados");
    check(await p.page.locator("#chat-results img").count() === 0 && await p.page.evaluate(() => !("__xss" in window)), "el HTML se ha pintado o ejecutado en los resultados");
    for (const m of want) {
      await openResult(p, "veneno", m.id);
      const seen = await p.page.locator(`[data-message="${m.id}"]`).innerText();
      check(seen.includes(XSS), `el HTML no sale como texto en la conversación (${m.id}): ${seen.slice(0, 120)}`);
      check(await p.page.locator('#tab-chat img[src="x"]').count() === 0 && await p.page.evaluate(() => !("__xss" in window)), "el HTML se ha pintado o ejecutado en la conversación");
      await p.page.click("#chat-results-back");
      await p.page.waitForSelector("#chat-results [data-chat-result]:visible");
    }
    await p.page.fill("#global-search", "veneno");
    await p.advance(400);
    await p.page.waitForFunction(() => [...document.querySelectorAll("#search-results [role=group]")].some((g) => (g.getAttribute("aria-label") || "").startsWith("Chat")));
    const options = await p.page.locator('#search-results [role="group"]:last-child').innerText();
    check(options.includes(XSS), "el HTML no sale como texto en la cabecera");
    check(await p.page.locator("#search-results img").count() === 0 && await p.page.evaluate(() => !("__xss" in window)), "el HTML se ha pintado o ejecutado en la cabecera");
    await p.close();
  });

  // Q12. A 360 × 640: el buscador (detrás de su botón si hace falta), los resultados y el mensaje abierto caben, lo que se toca mide 44 px y la letra 16.
  await part("Q12", async (check) => {
    const c = central(), p = await open({ clock: true, answers: c.answers, width: 360, height: 640, touch: true });
    await p.tab("chat");
    await p.page.waitForSelector("#chat-scroll [data-message]", { state: "attached" });
    const box = p.page.locator("#chat-search");
    if (!(await box.isVisible())) {
      const opener = p.page.getByRole("button", { name: "Buscar en el chat", exact: true });
      check(await opener.isVisible(), "en el móvil no hay ni buscador ni botón «Buscar en el chat»");
      await opener.tap();
      check(await box.isVisible(), "el botón «Buscar en el chat» no abre el buscador");
      check(await p.page.evaluate(() => document.activeElement === document.querySelector("#chat-search")), "al abrir el buscador no le da el foco");
    }
    const fit = () => p.page.evaluate(() => {
      const root = document.documentElement, width = root.clientWidth, shown = (el) => el.checkVisibility({ visibilityProperty: true }) && el.getClientRects().length > 0;
      const targets = [...document.querySelectorAll("#chat-search-open, #chat-search, #chat-search-clear, #chat-results-back, #chat-results-more, #chat-search-retry, " +
        "#chat-newer, #chat-latest, #chat-older, #chat-send, #chat-tabs [role=tab], #chat-results [data-chat-result]")].filter(shown);
      return {
        overflow: root.scrollWidth - width,
        out: targets.filter((el) => { const r = el.getBoundingClientRect(); return r.left < -1 || r.right > width + 1; }).map((el) => el.id || el.textContent.slice(0, 20)),
        small: targets.filter((el) => { const r = el.getBoundingClientRect(); return Math.min(r.width, r.height) < 44 - 0.01; })
          .map((el) => `${el.id || el.textContent.slice(0, 20)} ${Math.round(el.getBoundingClientRect().width)}×${Math.round(el.getBoundingClientRect().height)}`),
        font: parseFloat(getComputedStyle(document.querySelector("#chat-search")).fontSize),
      };
    });
    const audit = async (where) => {
      const at = await fit();
      check(at.overflow <= 1, `${where}: la página se sale a lo ancho (${at.overflow} px)`);
      check(!at.out.length, `${where}: se sale de la pantalla ${at.out.join(", ")}`);
      check(!at.small.length, `${where}: lo que se toca mide menos de 44 px: ${at.small.join(", ")}`);
      check(at.font >= 16, `${where}: la letra del buscador mide ${at.font} px`);
    };
    await audit("buscador");
    await p.page.fill("#chat-search", "patrulla");
    await p.page.press("#chat-search", "Enter");
    await p.page.waitForFunction(() => document.querySelectorAll("#chat-results [data-chat-result]").length === 20);
    await audit("resultados");
    const first = (await resultIds(p))[0];
    await p.page.locator(`#chat-results [data-chat-result="${first}"]`).tap();
    await p.page.waitForSelector(`[data-message="${first}"][data-found]`);
    await audit("mensaje abierto");
    check(await p.page.locator(`[data-message="${first}"][data-found]`).isVisible(), "en el móvil el mensaje abierto no está a la vista");
    await p.close();
  });

  // Q12. Escribiendo con un mensaje antiguo abierto y el teclado fuera se sigue leyendo; y «Ver más» de la cabecera no lo saca.
  await part("Q12 · teclado", async (check) => {
    const c = central(), p = await open({ clock: true, answers: c.answers, width: 390, height: 844, touch: true });
    await p.tab("chat");
    await p.page.waitForSelector("#chat-scroll [data-message]", { state: "attached" });
    await openResult(p, "patrulla", oldTarget(c).id);
    await p.page.locator("#chat-text").tap();
    await p.page.setViewportSize({ width: 390, height: 400 });
    await p.advance(300);
    await p.painted(); // El aviso de que la ventana ha encogido llega con el fotograma siguiente.
    const view = await p.page.evaluate(() => ({ log: document.querySelector("#chat-scroll").clientHeight, focus: document.activeElement.id, send: document.querySelector("#chat-send").getBoundingClientRect().bottom }));
    check(view.log >= 100, `escribiendo con el teclado fuera, del chat se ven ${view.log} px`);
    check(view.focus === "chat-text" && view.send <= 401, `escribiendo con el teclado fuera, se pierde el foco o «Enviar» queda tapado: ${JSON.stringify(view)}`);
    await p.page.setViewportSize({ width: 390, height: 844 });
    await p.page.tap("#search-toggle");
    await p.page.fill("#global-search", "patrulla");
    await p.advance(300);
    await p.page.waitForFunction(() => [...document.querySelectorAll("#search-results [role=group]")].some((g) => (g.getAttribute("aria-label") || "").startsWith("Chat")));
    await p.page.locator('#search-results [role="group"]').last().locator('[role="option"]').last().tap();
    await p.page.waitForSelector("#chat-results [data-chat-result]:visible");
    check(await p.page.evaluate(() => !document.activeElement.matches("input, textarea")), "«Ver más» de la cabecera saca el teclado y tapa los resultados");
    await p.close();
  });
});
