// Comparar dos jugadores en el mapa: C1 a C25 de CONTRATOS.md. El servidor falso recorta la historia por la ventana pedida, como el de verdad.
"use strict";
const { bench, deferred, copy, HANG, ANA, BERTO, CARLA } = require("./banco.cjs");
const base = "GET /api/servers/nexo-1/", N = 1797930000, NOW = N + 3480;
const route = (steam) => base + "players/" + steam + "/history";
const span = (start, end) => ({ start, end, start_known: true, end_known: end != null, kills: 0, deaths: 0 });
const ev = (t, kind, text, pos, extra = {}) => ({ t, kind, category: "connection", role: "self", important: true, text, pos, ...extra });
const walk = (from, to, x, z, dx, dz) => { const out = []; for (let t = from, i = 0; t <= to; t += 30, i++) out.push([t, x + dx * i, z + dz * i]); return out; };
const KILL = N - 16000;
const PEOPLE = {
  [ANA]: { name: "Ana",
    sessions: [span(N, null), span(N - 20000, N - 14000), span(N - 60000, N - 57000)],
    track: [...walk(N - 60000, N - 57000, 2000, 2000, 5, 0), ...walk(N - 20000, N - 14000, 5000, 5000, 10, 0), ...walk(N, NOW, 9000, 9000, 5, 5)],
    events: [ev(N - 20000, "connected", "se conectó", [5000, 5000]), ev(N - 17000, "emote", "gesto de Ana", [6000, 5000], { category: "other", important: false }),
      ev(KILL, "killed", 'mató al jugador "Berto" con AKM a 45.2 m', [6330, 5000], { category: "death", role: "killer", other: { steam64: BERTO, name: "Berto" } }),
      ev(N - 14000, "disconnected", "se desconectó", [7000, 5000], { category: "disconnection" }), ev(N, "connected", "se conectó", [9000, 9000])] },
  [BERTO]: { name: "Berto",
    sessions: [span(N - 18000, N - 12000), span(N - 90000, N - 88000)],
    track: [...walk(N - 90000, N - 88000, 3000, 3000, 0, 5), ...walk(N - 18000, KILL, 6300, 7000, 0, -30), ...walk(KILL + 300, N - 12000, 11000, 11000, 0, 5)],
    events: [ev(N - 18000, "connected", "se conectó", [6300, 7000]),
      ev(KILL, "killed", 'asesinado por el jugador "Ana" con AKM a 45.2 m', [6300, 5020], { category: "death", other: { steam64: ANA, name: "Ana" } }),
      ev(N - 12000, "disconnected", "se desconectó", [11000, 11600], { category: "disconnection" })] },
  [CARLA]: { name: "Carla", sessions: [], track: [], events: [] },
};
// `change` recibe una copia de los datos del jugador y los cambia antes de recortarlos; now: hasta cuándo llegan los de una sesión abierta.
const answer = (steam, change, now = () => NOW) => ({ url }) => {
  const p = copy(PEOPLE[steam]);
  change?.(p);
  const q = url.searchParams, last = p.sessions[0];
  const since = q.has("since") ? Number(q.get("since")) : last?.start ?? null, until = q.has("until") ? Number(q.get("until")) : last ? last.end ?? now() : null;
  if (since > until) return { status: 400, body: { detail: "since no puede ser mayor que until" } };
  const inside = (t) => since != null && t >= since && t <= until;
  return { server_id: "nexo-1", steam64: steam, name: p.name, retention_days: 30, since, until, track_since: p.track[0]?.[0] ?? null, truncated: Boolean(p.truncated),
    sessions: p.sessions, track: p.track.filter((x) => inside(x[0])), events: p.events.filter((x) => inside(x.t)) };
};
const renamed = (name) => (p) => { p.name = name; };
const DOWNED = { status: 500, body: { detail: "fallo" } };
const person = (steam64, name, x, z, i) => ({ uid: "uid-" + i, steam64, name, x, z, event: "connected", age_seconds: 5, online: true, live: true, group_id: null });
const map = ({ recorded }) => ({ ...recorded, players: [person(ANA, "Ana", 5200, 6400, 1), person(BERTO, "Berto", 8000, 9000, 2), person(CARLA, "Carla", 11000, 4000, 3), person(null, "Sin cuenta", 3000, 12000, 4)] });
const mapNamed = (name) => (r) => { const m = map(r); m.players[0].name = m.players[1].name = name; return m; };
const answers = (more = {}) => ({ [base + "map"]: map, [route(ANA)]: answer(ANA), [route(BERTO)]: answer(BERTO), [route(CARLA)]: answer(CARLA), [base + "group-history"]: { items: [], next_before: null }, ...more });

const PHONE = { width: 390, height: 844, touch: true };
const tick = (page) => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
const text = (page, s) => page.locator(s).innerText();
const row = (name) => `#map-player-list li:has(.map-player-name:text-is("${name}"))`;
const cmp = (name) => row(name) + " button.map-compare";
const session = (page, i) => page.locator('#history-sessions [data-session]:not([data-session="all"])').nth(i);
const shared = '#history-events [data-player="both"]', current = '#history-events [aria-current="true"]';
const position = (page) => text(page, "#history-position");
const zoom = (page) => page.locator("#zoom-level").evaluate((n) => parseInt(n.value || n.textContent, 10));
const focused = (page, selector) => page.evaluate((s) => document.activeElement.matches(s), selector);
const marked = (page, name) => page.locator(cmp(name)).getAttribute("aria-pressed").then((value) => value === "true");
const queries = (p, steam) => p.calls.filter((c) => c.path.endsWith(steam + "/history")).map((c) => new URLSearchParams(c.search));
const last = (p, steam) => { const q = queries(p, steam).at(-1); return [Number(q.get("since")), Number(q.get("until"))]; };
const rows = (page) => page.$$eval("#history-events .history-event", (all) => all.map((n) => ({ who: n.dataset.player, text: n.innerText.replace(/\s+/g, " ") })));

async function list(open, options = {}) {
  const p = await open({ ...options, answers: answers(options.answers) });
  p.press = (selector) => options.touch ? p.page.locator(selector).tap() : p.page.locator(selector).click();
  await p.tab("map");
  await p.page.evaluate(() => document.getElementById("map-side-tab-players").click());
  await p.page.waitForSelector("#map-player-list .map-compare");
  return p;
}
async function settled(p, since = N - 20000) {
  await p.page.waitForFunction((t) => document.querySelector("#history-time").min === String(t) && !document.querySelector("#history-clock").hidden, since);
  await tick(p.page);
}
async function compare(open, options = {}, a = "Ana", b = "Berto") {
  const p = await list(open, options);
  await p.press(cmp(a));
  await p.press(cmp(b));
  await p.page.waitForSelector("#map-history[data-comparing]");
  if (options.wait !== false) await settled(p, options.since);
  return p;
}
async function seek(page, t) {
  await page.locator("#history-time").evaluate((r, v) => { r.value = v; r.dispatchEvent(new Event("input", { bubbles: true })); }, t);
  await tick(page);
}
// Cuántos píxeles del recorrido son de un color.
const ink = (page, hex) => page.evaluate((h) => {
  const c = document.querySelector("#history-route"), d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data, want = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  let n = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 200 && want.every((v, k) => Math.abs(d[i + k] - v) < 12)) n++;
  return n;
}, hex);
// De qué color es el recorrido en un punto del mundo: el más vivo de los píxeles de alrededor, porque la línea es fina.
const inkAt = (page, x, z) => page.evaluate(([a, b]) => {
  const c = document.querySelector("#history-route"), p = project(mapView(), a, b), k = c.width / c.clientWidth, d = c.getContext("2d").getImageData(Math.round(p.x * k) - 3, Math.round(p.y * k) - 3, 7, 7).data;
  const all = Array.from({ length: 49 }, (_, i) => [...d.slice(i * 4, i * 4 + 3)]), sum = (v) => v[0] + v[1] + v[2];
  return "#" + all.reduce((best, v) => sum(v) > sum(best) ? v : best).map((v) => v.toString(16).padStart(2, "0")).join("");
}, [x, z]);
const A = "#6ae7ff", B = "#ffcb6b";
// Si el centro de lo que diga `selector` cae dentro del mapa. Con varios, cuántos caen fuera.
const outside = (page, selector) => page.$$eval(selector, (all) => {
  const s = document.querySelector("#map-stage").getBoundingClientRect();
  return all.filter((n) => { const r = n.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2; return !n.checkVisibility() || x <= s.left || x >= s.right || y <= s.top || y >= s.bottom; }).length;
});
const inside = async (page, selector) => !await outside(page, selector);

bench("COMPARAR", async ({ open, part, recorded }) => {
  await part("C1", async (check) => {
    // Desde la segunda respuesta Berto está en otro sitio: con los mismos datos el panel no vuelve a pintar la lista.
    const p = await list(open, { answers: { [base + "map"]: (r) => { const m = map(r); if (r.n > 1) m.players[1].x = 8123; return m; } } }), { page } = p, bar = page.locator("#compare-bar");
    check(await page.locator(cmp("Sin cuenta")).isDisabled() && (await page.locator(cmp("Sin cuenta")).getAttribute("title") || "").length > 5, "quien no tiene Steam64 se puede marcar o no dice por qué no");
    const label = await page.locator(cmp("Ana")).evaluate((n) => (n.getAttribute("aria-label") || n.textContent) + "");
    check(/comparar/i.test(label) && label.includes("Ana"), "el botón no dice qué hace ni con quién: " + label);
    check(await bar.isHidden(), "sale la barra sin haber marcado a nadie");
    await page.locator(cmp("Ana")).focus();
    await page.keyboard.press("Enter");
    check(await marked(page, "Ana") && (await bar.innerText()).includes("Ana"), "marcar a Ana no la deja marcada o la barra no la nombra");
    check(!queries(p, ANA).length, "marcar a uno ya pide su historia");
    await page.evaluate(() => document.querySelector("#refresh").click());
    check(await p.until(async () => (await text(page, row("Berto"))).includes("8123")), "el refresco no llega a la lista");
    check(await marked(page, "Ana"), "el refresco quita la marca");
    check(await focused(page, ".map-compare"), "el refresco quita el foco del botón");
    await page.locator(cmp("Ana")).click();
    check(!await marked(page, "Ana") && await bar.isHidden(), "pulsar otra vez no desmarca");
    await page.locator(cmp("Ana")).click();
    await page.locator("#compare-cancel").click();
    check(await bar.isHidden(), "«Cancelar» no desmarca");
    await page.locator(cmp("Ana")).click();
    await page.locator("#map-stage").focus();
    await page.keyboard.press("Escape");
    check(await bar.isHidden(), "Escape no desmarca");
    await page.locator(row("Ana") + " button.map-player").click();
    check(await page.locator("#event-context").isVisible() && await bar.isHidden(), "localizar a un jugador ya no va como antes");
    await p.close();
  });

  await part("C1 · con el teclado", async (check) => {
    let first = true;
    const p = await list(open, { answers: { [base + "map"]: (r) => { const m = map(r); m.players[0].online = first; return m; } } }), { page } = p;
    await page.locator(cmp("Ana")).focus();
    await page.keyboard.press("Space");
    // Ana se desconecta y baja en la lista: la marca y el foco van con ella.
    first = false;
    await page.evaluate(() => document.querySelector("#refresh").click());
    await page.waitForFunction(() => document.querySelector("#map-player-list li").dataset.marker === "player:uid-2");
    check(await focused(page, cmp("Ana").replace(/:has\(.+?\)\)/, '[data-marker="player:uid-1"]')) && await marked(page, "Ana"), "al cambiar el orden de la lista se pierde el foco o la marca");
    await page.locator(cmp("Berto")).press("Enter");
    await settled(p);
    check(await focused(page, "#history-exit"), "al entrar en la comparación, el foco no va a «Salir»");
    await page.locator("#history-next").press("Enter");
    await page.locator("#history-next").press("Enter");
    check(await page.locator(current).getAttribute("data-player") === BERTO, "«Siguiente» no pasa de un jugador al otro");
    await page.locator("#history-prev").press("Enter");
    check(await page.locator(current).getAttribute("data-player") === ANA, "«Anterior» no vuelve al otro jugador");
    await page.locator("#history-time").press("ArrowRight");
    check(await page.locator("#history-time").inputValue() === String(N - 20000 + 30), "la flecha no avanza 30 s: " + (await page.locator("#history-time").inputValue() - N + 20000));
    await page.keyboard.press("Escape");
    check(await focused(page, '[data-marker="player:uid-2"] .map-compare'), "al salir con Escape, el foco no vuelve al último botón pulsado");
    await p.close();
  });

  await part("C2", async (check) => {
    const p = await list(open), { page } = p, marker = (name) => page.locator(`#markers .player[aria-label^="${name}"]`), action = page.locator('#player-menu [data-player-action="compare"]');
    await marker("Berto").click();
    check(await page.locator("#player-menu button").count() === 2, "sin nadie marcado, el menú del marcador ha cambiado");
    await page.keyboard.press("Escape");
    await page.locator(cmp("Ana")).click();
    await marker("Ana").click();
    check(!await action.count(), "el menú ofrece comparar a Ana consigo misma");
    await page.keyboard.press("Escape");
    check(await page.locator("#compare-bar").isVisible(), "cerrar el menú con Escape también desmarca");
    await marker("Berto").click();
    check((await action.innerText()).trim() === "Comparar con Ana", "el menú no dice con quién se compara: " + await action.innerText());
    await action.click();
    await settled(p);
    check(await page.locator("#map-history[data-comparing]").count() === 1, "no se compara desde el marcador");
    await page.locator("#history-exit").click();
    await marker("Berto").click();
    await page.locator('#player-menu [data-player-action="history"]').click();
    await settled(p, N - 18000);
    await page.locator("#history-compare").click();
    check(await page.locator("#map-history").isHidden() && await page.locator("#map-side-players").isVisible() && (await text(page, "#compare-bar")).includes("Berto") && await marked(page, "Berto"), "«Comparar» en la historia de Berto no vuelve a la lista con él marcado");
    await page.locator(cmp("Ana")).click();
    await settled(p, N - 18000);
    check(await page.locator("#history-players [data-compare-player]").first().getAttribute("data-compare-player") === BERTO, "el primero marcado no es A");
    for (const steam of [ANA, BERTO]) check(last(p, steam).join() === [N - 18000, N - 12000].join(), "no se ha pedido la sesión del primero marcado: " + last(p, steam).map((t) => t - N));
    await p.close();
  });

  await part("C3", async (check) => {
    const p = await compare(open);
    for (const steam of [ANA, BERTO]) {
      const q = queries(p, steam);
      check(q.length === 2 && !q[0].has("since") && !q[0].has("until"), "la primera petición lleva tramo, o hay de más: " + q.join(" | "));
      check(last(p, steam).join() === [N - 20000, N - 14000].join(), "no se ha pedido la sesión en la que coinciden: " + last(p, steam).map((t) => t - N));
    }
    await session(p.page, 0).click();
    await settled(p, N);
    for (const steam of [ANA, BERTO]) check(last(p, steam).join() === [N, NOW].join(), "una sesión abierta no llega hasta lo último de los dos: " + last(p, steam).map((t) => t - N));
    await p.close();
  });

  await part("C4 y C5", async (check) => {
    const p = await compare(open), { page } = p;
    const name = await page.locator("#map-history").evaluate((n) => n.getAttribute("aria-label") || (n.getAttribute("aria-labelledby") || "").split(" ").map((id) => document.getElementById(id)?.textContent).join(" "));
    check(name.includes("Ana") && name.includes("Berto"), "el nombre de la sección no dice a quién se compara: " + name);
    const chips = await page.$$eval("#history-players [data-compare-player]", (all) => all.map((n) => [n.dataset.comparePlayer, n.innerText.replace(/\s+/g, " "), Boolean(n.querySelector(`[data-compare-remove="${n.dataset.comparePlayer}"]`))]));
    check(chips.length === 2 && chips[0][0] === ANA && /\bA\b/.test(chips[0][1]) && chips[0][1].includes("Ana") && chips[1][0] === BERTO && /\bB\b/.test(chips[1][1]) && chips[1][1].includes("Berto") && chips.every((c) => c[2]), "no queda claro quién es A y quién B, o no se les puede quitar: " + JSON.stringify(chips));
    const a = await ink(page, A), b = await ink(page, B);
    check(a > 60 && b > 60, `falta uno de los recorridos: ${a} px de A y ${b} de B`);
    const colors = [await inkAt(page, 5500, 5000), await inkAt(page, 6300, 6000)];
    check(colors.join() === [A, B].join(), "los recorridos no van cada uno en su color: " + colors);
    for (const other of ["#d4b8ff", "#86f5b2"]) check(await ink(page, other) < 5, "un recorrido cambia de color con la sesión: " + other);
    check(!await outside(page, ".history-mark"), "el encuadre deja marcas fuera");
    await p.close();
  });

  await part("C5 · sin líneas inventadas", async (check) => {
    // Un punto quieto de cada uno, lejos: si hubiera una línea que los une, se verían cientos de píxeles.
    const still = (steam, x) => answer(steam, (p) => { p.track = [[N - 17000, x, x]]; p.events = []; });
    const p = await compare(open, { answers: { [route(ANA)]: still(ANA, 3000), [route(BERTO)]: still(BERTO, 12000) } });
    const a = await ink(p.page, A), b = await ink(p.page, B);
    check(a > 0 && b > 0 && a < 500 && b < 500, `hay una línea que une a los dos, o falta su punto: ${a} px de A y ${b} de B`);
    await p.close();
  });

  await part("C6 y C7", async (check) => {
    const p = await compare(open), { page } = p;
    let all = await rows(page);
    check(all.map((r) => r.who).join() === [ANA, BERTO, "both", ANA].join(), "los eventos de los dos no van por hora o la muerte sale dos veces: " + JSON.stringify(all));
    check(all[0].text.includes("Ana") && /\bA\b/.test(all[0].text) && all[1].text.includes("Berto") && /\bB\b/.test(all[1].text), "los eventos no dicen de quién son: " + JSON.stringify(all.slice(0, 2)));
    const kill = all.find((r) => r.who === "both")?.text || "";
    check(kill.includes("Ana") && kill.includes("Berto") && /\bA\b/.test(kill) && /\bB\b/.test(kill) && kill.includes("AKM"), "la muerte entre los dos no nombra a los dos: " + kill);
    const marks = page.locator(".history-mark"), death = page.locator(".history-mark.symbol-death");
    check(await marks.count() === 4 && await death.count() === 1 && await death.locator("[data-letter]").count() === 2, "marcas: " + await marks.count() + ", de muerte " + await death.count() + ", con letras " + await death.locator("[data-letter]").count());
    await page.locator(shared).click();
    await tick(page);
    check(/6300\D+5020/.test(await position(page)), "la muerte no está donde cayó la víctima: " + await position(page));
    await page.evaluate(() => { window.copied = ""; Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { window.copied = t; } } }); });
    await page.locator("#history-events .history-event").first().click();
    await page.locator("#history-copy").click();
    check(/ · Ana · /.test(await page.evaluate(() => window.copied)), "«Copiar» no dice de quién es el evento: " + await page.evaluate(() => window.copied));
    await page.locator("#history-next").click();
    check(await page.locator(current).getAttribute("data-player") === BERTO, "«Siguiente» no pasa al otro jugador");
    await page.locator("#history-filter").selectOption("all");
    all = await rows(page);
    check(all.length === 5 && all.some((r) => r.text.includes("gesto de Ana")), "el filtro «Todos» no los enseña todos: " + JSON.stringify(all));
    await page.locator("#history-filter").selectOption("combat");
    all = await rows(page);
    check(all.length === 1 && all[0].who === "both", "el filtro «Combate» no deja solo la muerte: " + JSON.stringify(all));
    await p.close();
  });

  await part("C6 · páginas", async (check) => {
    const hits = answer(ANA, (p) => { p.events = Array.from({ length: 102 }, (_, i) => ev(N - 20000 + i, "hit", "Golpe " + i, null, { category: "hit" })); });
    const p = await compare(open, { answers: { [route(ANA)]: hits } }), { page } = p;
    await page.locator("#history-events [data-page]").click();
    check(await text(page, "#history-count") === "101 a 104 de 104", "la segunda página no trae el resto de los dos: " + await text(page, "#history-count"));
    await page.locator(`#history-events [data-player="${BERTO}"]`).first().click();
    await page.locator("#history-prev").click();
    check(await page.locator(current).getAttribute("data-player") === ANA, "en la segunda página, «Anterior» no pasa al otro jugador");
    await p.close();
  });

  await part("C8", async (check) => {
    const p = await compare(open), { page } = p, a = page.locator("#history-cursor"), b = page.locator("#history-cursor-b");
    await seek(page, N - 19000);
    check(await a.isVisible() && await b.isHidden(), "se ve el cursor de Berto antes de que entrara, o falta el de Ana");
    await seek(page, N - 17000);
    check(await a.isVisible() && await b.isVisible() && await a.innerText() === "A" && await b.innerText() === "B", "faltan cursores o su letra");
    const [ba, bb] = [await a.boundingBox(), await b.boundingBox()];
    check(Math.hypot(ba.x - bb.x, ba.y - bb.y) > 5, "los dos cursores están en el mismo sitio");
    // Ana, en el punto 100: x 6000. Berto, 1000 s después de entrar: z 7000 − 30·(1000/30) = 6000.
    const where = await position(page), spoken = await page.locator("#history-time").getAttribute("aria-valuetext");
    for (const [label, t] of [["lo que se ve", where], ["lo que oye un lector", spoken]]) check(/6000\D+5000/.test(t) && /6300\D+6000/.test(t) && t.includes("A") && t.includes("B"), label + " no dice dónde estaba cada uno: " + t);
    await seek(page, KILL + 200);
    check(await b.evaluate((n) => n.classList.contains("is-gap")) && !await a.evaluate((n) => n.classList.contains("is-gap")), "el hueco sin datos de Berto no se nota solo en su cursor");
    await p.close();
  });

  await part("C8 · los dos en el mismo sitio", async (check) => {
    const together = answer(BERTO, (p) => { p.track = [[N - 18000, 5667, 5000], [N - 17970, 5677, 5000]]; });
    const p = await compare(open, { answers: { [route(BERTO)]: together } }), { page } = p;
    await seek(page, N - 18010);
    check(await page.locator("#history-cursor-b").isHidden(), "se ve a Berto antes de conectarse");
    await seek(page, N - 18000);
    const letters = await page.locator("#history-cursor b, #history-cursor-b b").evaluateAll((all) => all.map((n) => n.getBoundingClientRect()));
    check(letters.length === 2 && letters[0].right <= letters[1].left, "las letras de los cursores se pisan: " + JSON.stringify(letters));
    await p.close();
  });

  await part("C9", async (check) => {
    const slow = deferred();
    let hold = false;
    const p = await compare(open, { answers: { [route(BERTO)]: async (r) => { if (hold && Number(r.url.searchParams.get("since")) === N) await slow.promise; return answer(BERTO)(r); } } }), { page } = p;
    const all = await page.$$eval('#history-sessions [data-session]:not([data-session="all"])', (n) => n.map((b) => [b.dataset.player, b.innerText, b.getAttribute("aria-current")]));
    check(all.map((s) => s[0]).join() === [ANA, BERTO, ANA, ANA, BERTO].join(), "las sesiones de los dos no van de la más nueva a la más vieja: " + all.map((s) => s[0]));
    check(all.every((s) => (s[0] === ANA ? /\bA\b/ : /\bB\b/).test(s[1])) && all[2][2] === "true", "las sesiones no llevan su letra o no está marcada la elegida: " + JSON.stringify(all));
    await session(page, 1).click();
    await settled(p, N - 18000);
    check(last(p, ANA).join() === [N - 18000, N - 12000].join(), "elegir una sesión de Berto no cambia el tramo de Ana");
    hold = true;
    await session(page, 0).click(); await session(page, 2).click();
    await settled(p, N - 20000);
    slow.resolve();
    await page.waitForTimeout(200);
    check(await page.locator("#history-time").getAttribute("min") === String(N - 20000), "una respuesta que llega tarde pisa la última elección");
    await page.locator('[data-session="all"]').click();
    await settled(p, N - 90000);
    check(last(p, ANA)[0] === N - 90000, "«Todas» no empieza en la más vieja de los dos");
    await p.close();
  });

  await part("C9 · dos sesiones que empiezan a la vez", async (check) => {
    let more = false;
    const p = await compare(open, { since: N - 18000, answers: { [route(ANA)]: answer(ANA, (p) => {
      p.sessions = [span(N - 18000, N - 14000), span(N - 60000, N - 57000)];
      if (more) p.sessions.unshift(span(N - 5000, N - 4000));
    }) } }), { page } = p, chosen = page.locator('#history-sessions [aria-current="true"]');
    await page.locator(`#history-sessions [data-player="${BERTO}"]`).first().click();
    await page.waitForFunction((steam) => document.querySelector('#history-sessions [aria-current="true"]')?.dataset.player === steam, BERTO);
    await settled(p, N - 18000);
    await page.locator(shared).click();
    more = true;
    await page.evaluate(() => document.querySelector("#refresh").click());
    await page.waitForFunction(() => document.querySelectorAll("#history-sessions [data-player]").length === 5);
    check(await chosen.getAttribute("data-player") === BERTO && await chosen.getAttribute("data-session") === "2", "al llegar una sesión nueva se confunden las dos que empezaron a la vez");
    check(await page.locator(current).getAttribute("data-player") === "both" && Number(await page.locator("#history-time").inputValue()) === KILL, "al actualizar se pierde el evento elegido");
    check(await page.locator("#history-selection").isVisible() && (await text(page, "#history-selection")).includes("AKM"), "al actualizar se cierra el detalle del evento elegido");
    await p.close();
  });

  await part("C10", async (check) => {
    for (const [remove, left, since] of [[ANA, "Berto", N - 18000], [BERTO, "Ana", N]]) {
      const p = await compare(open), { page } = p;
      await page.locator(`[data-compare-remove="${remove}"]`).click();
      await page.waitForFunction(() => !document.querySelector("#map-history").hasAttribute("data-comparing"));
      await settled(p, since);
      check((await text(page, "#history-name")).includes(left), "al quitar a uno no queda " + left);
      check(await page.locator("#history-players").isHidden() && await page.locator("#history-cursor-b").isHidden() && !await page.locator("#map-history [data-letter], #history-cursor[data-letter], #history-cursor-b[data-letter]").count() && (await rows(page)).every((r) => !r.who), "quedan restos de la comparación en la historia de " + left);
      await page.keyboard.press("Escape");
      check(await page.locator("#map-history").isHidden() && await page.locator("#map-side-players").isVisible() && await page.locator("#compare-bar").isHidden(), "Escape no sale del todo de la historia de " + left);
      await p.close();
    }
    const p = await list(open), { page } = p;
    await page.locator("#zoom-in").click(); await page.locator("#zoom-in").click();
    const before = await zoom(page);
    await page.locator(cmp("Ana")).click(); await page.locator(cmp("Berto")).click();
    await settled(p);
    await page.keyboard.press("Escape");
    await tick(page);
    check(await zoom(page) === before && await page.locator("#markers").isVisible() && await page.locator("#map-side-players").isVisible(), "al salir no vuelven la cámara, las capas o el lateral de antes");
    check(!await page.locator('.map-compare[aria-pressed="true"]').count(), "al salir queda alguien marcado");
    await p.close();
  });

  for (const action of ["quitar", "salir"]) await part("C10 · " + action + " con una respuesta por llegar", async (check) => {
    const late = deferred();
    const p = await compare(open, { wait: false, answers: { [route(BERTO)]: async (r) => { if (r.url.searchParams.has("since")) await late.promise; return answer(BERTO)(r); } } }), { page } = p;
    check(await p.until(() => p.count(route(BERTO)) === 2), "no se ha llegado a pedir el tramo de Berto");
    if (action === "quitar") { await page.locator(`[data-compare-remove="${BERTO}"]`).click(); await settled(p, N); } else await page.locator("#history-exit").click();
    late.resolve();
    await p.until(() => p.calls.filter((c) => c.path.endsWith("/history")).every((c) => c.done));
    await tick(page);
    check(!await page.locator("#map-history[data-comparing], #history-events [data-player]").count(), "vuelve la comparación");
    if (action === "salir") check(await page.locator("#map-history").isHidden() && !await page.locator(".history-mark").count(), "vuelve la historia");
    else check(await text(page, "#history-name") === "Ana" && await page.locator("#history-clock").isVisible(), "se pierde la historia de Ana");
    await p.close();
  });

  await part("C10 · otro servidor", async (check) => {
    const second = "GET /api/servers/nexo-2/";
    const p = await list(open, { answers: {
      [second + "map"]: map({ recorded: recorded[base + "map"].body }), [second + "state"]: recorded[base + "state"].body, [second + "server-events"]: { events: [] },
      [second + "cftools/info"]: {}, [second + "group-history"]: { items: [], next_before: null },
    } }), { page } = p;
    await page.locator(cmp("Ana")).click();
    await page.locator("#server-select").evaluate((n) => { n.value = "nexo-2"; n.dispatchEvent(new Event("change", { bubbles: true })); });
    check(await p.until(() => p.count(second + "map") > 0), "no se cambió de servidor");
    await page.waitForSelector(cmp("Berto"));
    check(await page.locator("#compare-bar").isHidden() && !await page.locator('.map-compare[aria-pressed="true"]').count(), "sigue marcado quien se marcó en el otro servidor");
    await page.locator(cmp("Berto")).click();
    check(!p.calls.some((c) => c.path.endsWith("/history")), "compara con alguien del servidor anterior");
    await p.close();
  });

  await part("C10 y C13 · otra cuenta", async (check) => {
    let limited = false;
    const p = await list(open, { answers: {
      "GET /api/me": ({ recorded }) => limited ? { ...recorded, owner: false, perms: ["map.view"] } : recorded,
      [base + "state"]: ({ recorded }) => limited ? { me: {}, health: recorded.health } : recorded,
    } }), { page } = p;
    await page.locator(cmp("Ana")).click();
    limited = true;
    const reload = page.waitForEvent("load");
    await page.evaluate(() => document.querySelector("#refresh").click());
    await reload;
    await page.waitForSelector("#nav-map");
    await p.tab("map");
    await page.evaluate(() => document.getElementById("map-side-tab-players").click());
    await page.waitForSelector(cmp("Ana"));
    check(await page.locator("#compare-bar").isHidden() && !await page.locator("#nav-players").count(), "queda algo de la cuenta anterior");
    // Sin permiso para ver fichas se compara igual, sin enlaces a ellas.
    await page.locator(cmp("Ana")).click();
    await page.locator(cmp("Berto")).click();
    await settled(p);
    check(await page.locator(shared).count() === 1 && !await page.locator("#map-history [data-card]").count(), "sin permiso para las fichas, no compara o las enlaza");
    await p.close();
  });

  await part("C11", async (check) => {
    let broken = true;
    const p = await compare(open, { since: N, answers: { [route(BERTO)]: (r) => broken ? DOWNED : answer(BERTO)(r) } }), { page } = p;
    await page.waitForSelector("#history-retry");
    check((await text(page, "#history-status")).includes("Berto"), "no dice de quién falta la historia: " + await text(page, "#history-status"));
    check(await ink(page, A) > 60 && (await rows(page)).some((r) => r.who === ANA), "el fallo de Berto no deja ver a Ana");
    broken = false;
    await page.locator("#history-retry").click();
    await page.waitForSelector("#history-retry", { state: "detached" });
    await settled(p);
    check(await ink(page, B) > 60, "«Reintentar» no trae a Berto");
    await p.close();
    const q = await compare(open, { answers: { [route(ANA)]: DOWNED, [route(BERTO)]: DOWNED }, wait: false });
    await q.page.waitForSelector("#history-retry");
    check(await q.page.locator("#history-clock").isHidden(), "fallan los dos y sale la línea de tiempo");
    await q.close();
    const r = await compare(open, { since: N }, "Ana", "Carla");
    check((await text(r.page, "#history-status")).includes("Carla"), "no dice quién no tiene actividad: " + await text(r.page, "#history-status"));
    await r.close();
  });

  await part("C11 · de quién es cada aviso", async (check) => {
    const p = await compare(open, { answers: { [route(ANA)]: answer(ANA, (p) => { p.track = []; }), [route(BERTO)]: answer(BERTO, (p) => { p.truncated = true; }) } });
    const status = await text(p.page, "#history-status");
    check(/Ana\s*·\s*Sin recorrido/.test(status) && /Berto\s*·\s*Hay demasiados/.test(status), "los avisos no dicen de quién son: " + status);
    await p.close();
  });

  await part("C12", async (check) => {
    const p = await compare(open), { page } = p;
    await page.locator(shared).click();
    await tick(page);
    const look = () => page.evaluate(() => [document.querySelector("#zoom-level").value, document.querySelector("#history-marks").style.transform, document.querySelector("#history-time").value, document.querySelector('#history-events [aria-current="true"]')?.dataset.player].join("|"));
    const before = await look(), asked = queries(p, BERTO).length;
    await page.locator("#refresh").click();
    check(await p.until(() => queries(p, BERTO).length > asked && queries(p, ANA).length > asked), "«Actualizar» no vuelve a pedir a los dos");
    await page.waitForTimeout(250);
    check(await look() === before, "«Actualizar» mueve la cámara, el tiempo o el evento: " + before + " → " + await look());
    await p.close();
  });

  await part("C13", async (check) => {
    const p = await open({ answers: answers(), perms: recorded["GET /api/me"].body.perms.filter((x) => x !== "map.view") });
    check(!await p.page.locator("#nav-map").count() || await p.page.locator("#nav-map").isHidden(), "se ve el mapa sin permiso");
    check(!p.calls.some((c) => c.path.endsWith("/history")), "se pide una historia sin permiso");
    await p.close();
  });

  for (const width of [360, 390]) await part("C14 · " + width, async (check) => {
    const p = await list(open, { width, height: 800, touch: true }), { page } = p;
    const faults = (scope) => page.evaluate((s) => {
      const html = document.documentElement, bad = html.scrollWidth > html.clientWidth ? [`ancho ${html.scrollWidth} de ${html.clientWidth}`] : [];
      for (const n of document.querySelectorAll(s)) {
        if (!n.checkVisibility()) continue;
        const r = n.getBoundingClientRect();
        if (n.matches("button:not(.row-link), select") && Math.min(r.width, r.height) < 39.9) bad.push(`${Math.round(r.width)}×${Math.round(r.height)} ` + n.outerHTML.slice(0, 70));
        if (parseFloat(getComputedStyle(n).fontSize) < 12 && [...n.childNodes].some((c) => c.nodeType === 3 && c.data.trim())) bad.push("letra " + n.outerHTML.slice(0, 60));
      }
      return bad.join(", ");
    }, scope);
    await page.locator(cmp("Ana")).tap();
    let bad = await faults("#map-player-list *, #compare-bar, #compare-bar *");
    check(!bad, "en la lista: " + bad);
    await p.shot(`comparar-${width}-marcada`);
    await page.locator(cmp("Berto")).tap();
    await settled(p);
    bad = await faults("#map-history *, #history-clock *, .history-mark, #history-key *");
    check(!bad, "al comparar: " + bad);
    const seen = await page.evaluate(() => ["#map-stage", "#history-clock"].map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [Math.round(r.top), Math.round(r.bottom), innerHeight]; }));
    check(seen.every(([top, bottom, h]) => top >= 0 && bottom <= h), "el mapa y la línea de tiempo no se ven a la vez: " + JSON.stringify(seen));
    await p.shot("comparar-" + width);
    await p.close();
  });

  await part("C14 · nombres con HTML", async (check) => {
    const hostile = '"><img src=x onerror="window.inyectado=1">' + "W".repeat(350);
    const p = await list(open, { ...PHONE, width: 360, answers: { [base + "map"]: mapNamed(hostile), [route(ANA)]: answer(ANA, renamed(hostile)), [route(BERTO)]: answer(BERTO, renamed(hostile)) } }), { page } = p;
    const pick = (i) => page.locator(`#map-player-list [data-marker="player:uid-${i}"] .map-compare`).tap();
    await pick(1);
    check((await page.locator("#compare-bar").textContent()).includes(hostile), "la barra no enseña el nombre tal cual");
    await pick(2);
    await settled(p);
    await page.locator(shared).tap();
    check(!await page.locator("#tab-map img[src=x], #player-menu img[src=x]").count() && !await page.evaluate(() => window.inyectado), "el nombre de un jugador se interpreta como HTML");
    check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), "un nombre largo ensancha la página");
    check(await page.locator("[data-compare-player]").count() === 2 && await page.locator(shared).count() === 1, "con el mismo nombre se confunden los dos");
    await page.locator(`[data-compare-remove="${ANA}"]`).tap();
    await settled(p, N - 18000);
    check(await page.locator("#history-name").textContent() === hostile && !await page.locator("#map-history [data-letter]").count(), "al quitar a uno queda el que no es, o alguna letra");
    await p.close();
  });

  await part("C15", async (check) => {
    // Los dos con sesiones cerradas; Ana entra mientras se compara.
    let now = N - 100, joined = false;
    const strict = (steam) => answer(steam, (p) => { if (!joined) p.sessions = p.sessions.filter((s) => s.end != null); }, () => now);
    const p = await compare(open, { answers: { [route(ANA)]: strict(ANA), [route(BERTO)]: strict(BERTO) } }), { page } = p;
    joined = true; now = N + 600;
    await page.locator("#refresh").click();
    await p.until(async () => await page.locator('#history-sessions [data-session]:not([data-session="all"])').count() === 5);
    check(!/(^|\D)0 s/.test(await session(page, 0).innerText()), "la sesión abierta sale con una duración de 0 s: " + await session(page, 0).innerText());
    await session(page, 0).click();
    await settled(p, N);
    check(last(p, ANA)[1] === N + 600 && !await page.locator("#history-retry").count(), "la sesión abierta no llega hasta ahora: " + (last(p, ANA)[1] - N));
    now = N + 1200;
    await page.locator('[data-session="all"]').click();
    await settled(p, N - 90000);
    check(last(p, BERTO)[1] === N + 1200, "«Todas» se queda con una hora vieja: " + (last(p, BERTO)[1] - N));
    check([ANA, BERTO].flatMap((steam) => queries(p, steam)).every((q) => !q.has("until") || Number(q.get("until")) >= Number(q.get("since"))), "se ha pedido un tramo que acaba antes de empezar");
    await p.close();
  });

  await part("C15 · la sesión se cierra entretanto", async (check) => {
    let closed = false;
    const p = await compare(open, { since: N - 18000, answers: { [route(ANA)]: answer(ANA, (p) => { p.sessions = [...closed ? [span(N - 13000, null)] : [], span(N - 18000, closed ? N - 15000 : null)]; }, () => N - 12500), [route(BERTO)]: answer(BERTO, null, () => N - 12500) } }, "Berto", "Ana"), { page } = p;
    closed = true;
    await page.locator(`#history-sessions [data-player="${ANA}"]`).first().click();
    await page.waitForFunction((t) => document.querySelector("#history-time").max === String(t), N - 15000);
    for (const steam of [ANA, BERTO]) check(last(p, steam).join() === [N - 18000, N - 15000].join(), "no se ha usado el final de la sesión que se cerró: " + last(p, steam).map((t) => t - N));
    await p.close();
  });

  await part("C16", async (check) => {
    const p = await compare(open, { clock: true, wait: false, answers: { [route(BERTO)]: HANG } }), { page } = p;
    await p.advance(47000);
    check(await p.until(() => queries(p, ANA).some((q) => q.has("since"))), "Berto no contesta y no se pide el tramo de Ana");
    await p.advance(47000);
    check(await p.until(async () => (await rows(page)).some((r) => r.who === ANA)) && (await text(page, "#history-status")).includes("Berto"), "Berto no contesta y no se ve a Ana, o no se dice quién falta: " + await text(page, "#history-status"));
    await p.close();
    const q = await compare(open, { answers: { [route(ANA)]: DOWNED, [route(BERTO)]: DOWNED }, wait: false });
    await q.page.waitForSelector("#history-retry");
    check(queries(q, ANA).length === 1 && queries(q, BERTO).length === 1, "tras fallar los dos se lanza una segunda petición");
    await q.close();
  });

  await part("C17", async (check) => {
    const p = await compare(open), { page } = p, camera = () => page.locator("#history-marks").evaluate((n) => n.style.transform);
    await seek(page, N - 17000);
    const box = await page.locator("#history-cursor").boundingBox();
    // Acercar con la rueda sobre Ana hasta perder de vista a Berto.
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    for (let i = 0; i < 14 && await inside(page, "#history-cursor-b"); i++) { await page.mouse.wheel(0, -240); await tick(page); }
    check(await inside(page, "#history-cursor") && !await inside(page, "#history-cursor-b"), "no se ha conseguido dejar a Ana dentro y a Berto fuera");
    const before = await zoom(page), at = await camera();
    await page.locator("#history-time").focus();
    await page.keyboard.press("ArrowRight"); await tick(page); await tick(page);
    check(await zoom(page) === before && await camera() === at, `mover el tiempo con uno a la vista mueve la cámara: zoom ${before} → ${await zoom(page)}`);
    await seek(page, N - 14100); await tick(page);
    check(await zoom(page) === before && (await inside(page, "#history-cursor") || await inside(page, "#history-cursor-b")), `con los dos fuera, no sigue a ninguno o cambia el zoom: ${before} → ${await zoom(page)}`);
    await p.close();
  });

  for (const width of [1440, 390]) await part("C18 · " + width, async (check) => {
    const p = await compare(open, width === 390 ? PHONE : {}), { page } = p;
    await p.press(".history-mark.symbol-death .icon");
    await tick(page); await tick(page);
    check(await page.locator(current).getAttribute("data-player") === "both", "tocar la muerte en el mapa no la elige");
    check(/6330\D+5000/.test(await position(page)) && /6300\D+5020/.test(await position(page)), "no dice dónde estaba cada uno en la muerte: " + await position(page));
    const roles = await text(page, "#history-selection");
    check(/Víctima\s+B\s+Berto/.test(roles) && /Autor\s+A\s+Ana/.test(roles), "no dice quién mató a quién: " + roles);
    check(await zoom(page) <= 400, "se acerca más de 4 aumentos: " + await zoom(page));
    await p.shot("comparar-muerte-" + width);
    // Cuando Ana se desconecta, Berto está a más de 7 km.
    await page.locator("#history-events .history-event").nth(3).click(); await tick(page); await tick(page);
    check(await inside(page, "#history-cursor") && await inside(page, "#history-cursor-b"), "al elegir un evento no caben los dos");
    await p.close();
  });

  await part("C19", async (check) => {
    const p = await compare(open, { init: () => {
      const draw = CanvasRenderingContext2D.prototype.fillText;
      window.routeLetters = [];
      CanvasRenderingContext2D.prototype.fillText = function (letter, x, y, ...rest) {
        if (this.canvas.id === "history-route") window.routeLetters.push({ letter, x, y });
        return draw.call(this, letter, x, y, ...rest);
      };
    } });
    const labels = await p.page.evaluate(() => {
      const canvas = document.querySelector("#history-route").getBoundingClientRect();
      const starts = [...document.querySelectorAll(".history-mark.symbol-login")].map((node) => {
        const r = node.getBoundingClientRect();
        return { letter: node.querySelector("[data-letter]").dataset.letter, x: r.x + r.width / 2 - canvas.x, y: r.y + r.height / 2 - canvas.y };
      });
      const drawn = [...new Map(window.routeLetters.map((p) => [JSON.stringify(p), p])).values()];
      return {
        all: drawn.map((p) => p.letter).sort().join(""),
        near: starts.length === 2 && starts.every((s) => drawn.some((p) => p.letter === s.letter && Math.hypot(s.x - p.x, s.y - p.y) < 44)),
        overlap: drawn.some((a, i) => drawn.slice(i + 1).some((b) => Math.abs(a.x - b.x) < 18 && Math.abs(a.y - b.y) < 18)),
      };
    });
    check(labels.all === "ABB" && labels.near && !labels.overlap, "cada tramo (uno de Ana, dos de Berto) debía llevar su letra junto al inicio, sin pisarse: " + JSON.stringify(labels));
    await p.close();
  });

  for (const width of [1440, 1024, 390]) await part("C20 · " + width, async (check) => {
    const long = "[CLAN] Comandante Larguísimo";
    const p = await list(open, { ...(width === 390 ? PHONE : { width }), answers: { [base + "map"]: mapNamed(long), [route(ANA)]: answer(ANA, renamed(long)), [route(BERTO)]: answer(BERTO, renamed(long)) } }), { page } = p;
    for (const i of [1, 2]) await p.press(`#map-player-list [data-marker="player:uid-${i}"] .map-compare`);
    await settled(p);
    const chips = await page.$$eval("#history-players [data-compare-player]", (all) => all.map((chip) => {
      const tail = chip.dataset.comparePlayer.slice(-5), walker = document.createTreeWalker(chip, NodeFilter.SHOW_TEXT);
      let seen = false;
      while (walker.nextNode()) {
        const i = walker.currentNode.data.indexOf(tail);
        if (i < 0) continue;
        const range = document.createRange();
        range.setStart(walker.currentNode, i); range.setEnd(walker.currentNode, i + 5);
        const r = range.getBoundingClientRect();
        seen = true;
        for (let box = walker.currentNode.parentElement; box !== chip.parentElement; box = box.parentElement) {
          const b = box.getBoundingClientRect();
          if (getComputedStyle(box).overflowX !== "visible" && (r.right > b.right + 1 || r.left < b.left - 1)) seen = false;
        }
      }
      return [seen, Math.round(chip.querySelector("strong").getBoundingClientRect().width)];
    }));
    check(chips.length === 2 && chips.every(([seen]) => seen), "con dos nombres iguales no se lee entero el final del Steam64: " + JSON.stringify(chips));
    check(width < 1000 || chips.every(([, w]) => w >= 110), "al nombre le quedan menos de 110 px: " + JSON.stringify(chips));
    check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), "la página se sale a lo ancho");
    await p.shot("comparar-nombres-" + width);
    await p.close();
  });

  await part("C21", async (check) => {
    const near = (steam) => answer(steam, (p) => { p.events = p.events.filter((e) => e.kind === "connected").map((e) => ({ ...e, pos: [6300, 7000] })); });
    const p = await compare(open, { answers: { [route(ANA)]: near(ANA), [route(BERTO)]: near(BERTO) } });
    const letters = await p.page.locator(".history-mark").evaluateAll((all) => all.map((n) => [...n.querySelectorAll("[data-letter]")].map((l) => l.dataset.letter).sort().join("")));
    check(letters.length === 1 ? letters[0] === "AB" : letters.sort().join() === "A,B", "dos eventos en el mismo sitio no llevan las dos letras: " + JSON.stringify(letters));
    await p.close();
  });

  await part("C22", async (check) => {
    const p = await compare(open), bands = await p.page.evaluate(() => {
      const c = document.querySelector("#history-ticks"), d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data, out = { a: [0, 0], b: [0, 0] };
      for (let y = 0; y < c.height; y++) for (let x = 0; x < c.width; x++) {
        const i = (y * c.width + x) * 4, half = y < c.height / 2 ? 0 : 1;
        if (d[i + 3] < 200) continue;
        for (const [k, want] of [["a", [106, 231, 255]], ["b", [255, 203, 107]]]) if (want.every((v, j) => Math.abs(d[i + j] - v) < 14)) out[k][half]++;
      }
      return out;
    });
    check(bands.a[0] > 3 && !bands.a[1] && bands.b[1] > 3 && !bands.b[0], "en la línea de tiempo, A no va arriba y B abajo (píxeles en cada mitad): " + JSON.stringify(bands));
    await p.close();
  });

  await part("C23", async (check) => {
    const p = await list(open), { page } = p, live = page.locator("#compare-status");
    check(await live.getAttribute("role") === "status" && await live.evaluate((n) => n.checkVisibility() && !n.closest("#compare-bar")), "la región que anuncia los cambios no está siempre en la página");
    await page.locator(cmp("Ana")).click();
    const said = await live.innerText();
    check(/Ana\b/.test(said) && !/AnaE/.test(await page.locator("#compare-bar").evaluate((n) => n.textContent)), "marcar a Ana no se anuncia, o su nombre va pegado al texto que sigue: " + said);
    await page.evaluate(() => document.getElementById("map-side-tab-events").click());
    // En un iPhone, tocar la pestaña no le da el foco.
    await page.evaluate(() => document.activeElement.blur());
    await page.keyboard.press("Escape"); await tick(page);
    check(await page.evaluate(() => document.activeElement !== document.body && document.activeElement.checkVisibility()), "al cancelar con el lateral en Eventos se pierde el foco");
    check(await live.innerText() !== said && (await live.innerText()).length > 3, "cancelar no se anuncia");
    await p.close();
  });

  await part("C24", async (check) => {
    const p = await compare(open), { page } = p;
    await session(page, 3).click();
    await settled(p, N - 60000);
    const said = await text(page, "#history-status");
    check(said.includes("Berto") && said.includes("Sin actividad en este tramo.") && !/Se guarda desde/.test(said), "no dice que Berto no jugó en ese tramo: " + said);
    await p.close();
  });

  for (const width of [1440, 390]) await part("C25 · " + width, async (check) => {
    const size = width === 390 ? PHONE : { width };
    const both = await compare(open, { ...size, wait: false, answers: { [route(ANA)]: DOWNED, [route(BERTO)]: DOWNED } });
    await both.page.waitForSelector("#history-retry");
    check(!await both.page.locator("#history-status").evaluate((n) => [n, ...n.querySelectorAll("*")].some((x) => x.scrollHeight > x.clientHeight + 1 && getComputedStyle(x).overflowY !== "visible")), "el aviso de que han fallado los dos sale cortado");
    await both.close();
    const one = await compare(open, { ...size, since: N, answers: { [route(BERTO)]: DOWNED } });
    await one.page.waitForSelector("#history-retry");
    check(await one.page.locator("#history-retry").evaluate((n) => { const r = n.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }), "«Reintentar» queda fuera de la pantalla");
    await one.shot("comparar-falla-uno-" + width);
    await one.close();
  });

  await part("Panel local", async (check) => {
    const p = await open({ answers: {
      "GET /api/servers": { status: 404, body: {} }, "GET /api/state": recorded[base + "state"].body, "GET /api/map": recorded[base + "map"].body, "GET /api/server-events": { events: [] },
    } });
    await p.tab("map");
    await p.page.locator("#map-side-tab-players").click();
    await p.page.waitForSelector(".map-player");
    check(!await p.page.locator(".map-compare").count() && await p.page.locator("#history-compare").isHidden(), "el panel local, que no guarda historia, ofrece comparar");
    await p.close();
  });
});
