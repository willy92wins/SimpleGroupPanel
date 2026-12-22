// Todo a hora local: ni UTC suelto, ni ISO crudo, ni una fecha con hora fuera de <time>, en dos zonas horarias. Con «Europe/Madrid» como argumento, solo esa.
"use strict";
const { bench, ANA } = require("./banco.cjs");
const W = "2026-12-20T23:30:47Z", S = "2026-07-20T22:30:47Z"; // Invierno y verano; en Madrid ya es el día siguiente.
const API = "GET /api/servers/nexo-1/";
function localText(iso, tz) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("es-ES", { timeZone: tz, day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(new Date(iso)).map((x) => [x.type, x.value]));
  return `${p.day}/${p.month}/${p.year} ${p.hour}:${p.minute}:${p.second}`;
}
// Días locales que debe pedir el filtro, incluido el cambio de hora de marzo de 2027.
const ZONES = {
  "Europe/Madrid": { zone: /Hora local · UTC\+[12]\b/, "2026-12-20": ["2026-12-19T23:00:00.000Z", "2026-12-20T23:00:00.000Z"], "2026-07-20": ["2026-07-19T22:00:00.000Z", "2026-07-20T22:00:00.000Z"], "2027-03-28": ["2027-03-27T23:00:00.000Z", "2027-03-28T22:00:00.000Z"] },
  "America/New_York": { zone: /Hora local · UTC−[45]\b/, "2026-12-20": ["2026-12-20T05:00:00.000Z", "2026-12-21T05:00:00.000Z"], "2026-07-20": ["2026-07-20T04:00:00.000Z", "2026-07-21T04:00:00.000Z"], "2027-03-14": ["2027-03-14T05:00:00.000Z", "2027-03-15T04:00:00.000Z"] },
};
const entries = { configured: true, truncated: false, entries: [
  { cftools_id: "c1", steam64: ANA, name: "Ana", comment: "", expires_at: new Date(Date.now() + 5 * 864e5).toISOString(), created_at: W, from_api: true },
  { cftools_id: "c2", steam64: "", name: "Berto", comment: "", expires_at: null, created_at: S, from_api: false }] };

// Revisa lo que se ve dentro de `selector`.
function scan(selector) {
  const out = { times: [], bad: [] }, rootNode = document.querySelector(selector);
  if (!rootNode) return { times: [], bad: ["no existe " + selector] };
  const seen = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !e.closest("[hidden]"); };
  const p2 = (n) => String(n).padStart(2, "0");
  const walker = document.createTreeWalker(rootNode, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const text = n.textContent.trim(), el = n.parentElement;
    if (!text || el.closest("script, style, pre, option") || !seen(el)) continue;
    const where = el.closest("[id]")?.id || "?";
    if (/\bUTC\b/.test(text) && !/^Hora local · UTC[+−]\d/.test(text) && !/Día \(UTC\)/.test(text)) out.bad.push(`UTC a la vista en #${where}: «${text}»`);
    if (/\d{4}-\d\d-\d\dT\d\d:/.test(text)) out.bad.push(`ISO crudo en #${where}: «${text}»`);
    const bare = el.cloneNode(true); bare.querySelectorAll("time").forEach((t) => t.remove());
    if (/\d\d\/\d\d\/\d{4}\s+\d\d:\d\d/.test(bare.textContent) && !el.closest("time") && !/hora del servidor/i.test(el.textContent + (el.closest("[title]")?.title || ""))) out.bad.push(`fecha y hora fuera de <time> en #${where}: «${text}»`);
  }
  for (const node of rootNode.querySelectorAll("time[datetime]")) {
    if (!seen(node)) continue;
    const iso = node.getAttribute("datetime"), text = node.textContent.replace(/\s+/g, " ").trim(), title = node.title || node.closest("[title]")?.title || "";
    if (!/(?:Z|[+-]\d\d:\d\d)$/.test(iso)) { // Sin zona: hora del servidor, tal cual y avisado.
      if (!/hora del servidor/i.test(text + title)) out.bad.push(`hora sin zona sin avisar «hora del servidor»: «${text}»`);
      if (!text.includes(iso.slice(11, 16))) out.bad.push(`hora sin zona convertida: «${text}» (${iso})`);
      out.times.push({ iso, text, title }); continue;
    }
    const d = new Date(iso), hm = p2(d.getHours()) + ":" + p2(d.getMinutes());
    const utc = `${p2(d.getUTCDate())}/${p2(d.getUTCMonth() + 1)}/${d.getUTCFullYear()} ${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}:${p2(d.getUTCSeconds())} UTC`;
    const local = `${p2(d.getDate())}/${p2(d.getMonth() + 1)}/${d.getFullYear()} ${hm}:${p2(d.getSeconds())}`;
    if (!/\d\d:\d\d/.test(text)) { if (!title.includes(local)) out.bad.push(`«${text}» no enseña la hora y su tooltip no lleva la local ${local} (title: «${title}»)`); }
    else if (!text.includes(hm)) out.bad.push(`«${text}» no es la hora local ${hm} de ${iso}`);
    const day = /(\d\d?)(?:\/\d\d\/\d{4}|\s+(?:ene|feb|mar|abr|may|jun|jul|ago|sept?|oct|nov|dic)\b)/i.exec(text);
    if (day && Number(day[1]) !== d.getDate()) out.bad.push(`«${text}» no lleva el día local ${d.getDate()} de ${iso}`);
    const inner = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let t = inner.nextNode(); t; t = inner.nextNode()) if (/\d\d?(?:\/\d\d\/\d{4}|\s+[a-z]{3,4}\s+\d{4})/i.test(t.textContent) && getComputedStyle(t.parentElement).whiteSpace !== "nowrap") out.bad.push(`la fecha se puede partir en dos líneas: «${text}»`);
    if (!title.includes(utc)) out.bad.push(`falta el tooltip «${utc}» en «${text}» (title: «${title}»)`);
    out.times.push({ iso, text, title });
  }
  return out;
}

const answers = {
  [API + "leaderboard"]: { configured: true, stat: "kills", cached_at: Date.now() / 1000 - 600, rows: [{ rank: 1, name: "Ana", kills: 3, deaths: 1, steam64: ANA }] },
  [API + "cftools/info"]: { configured: true, uptime_s: 60, gametime: "12:00", next_restart_utc: new Date(Date.now() + 3600e3).toISOString() },
  [API + `players/${ANA}/identity`]: ({ recorded }) => ({ ...recorded, can_edit_notes: true, notes: { ...recorded?.notes, notes: "Ojo con este", twitch: "", updated_by: { steam64: ANA, name: "Dev" }, updated_at: Date.parse(W) / 1000 } }),
  [API + "whitelist"]: entries, [API + "priority"]: entries,
};

bench("HORA LOCAL", async ({ open, part, recorded }) => {
  // Las sesiones activas y el historial tienen respuestas distintas, con cualquier filtro de fechas.
  const sessions = ({ url }) => recorded[url.searchParams.get("active") === "1" ? "GET /api/sessions?active=1&limit=51" : "GET /api/sessions?limit=51"].body;

  await Promise.all(Object.entries(ZONES).map(([tz, want]) => part(tz, async (check) => {
    const p = await open({ tz, answers: { ...answers, "GET /api/sessions": sessions } }), { page } = p;
    async function look(name, selector, minimum) {
      const r = await page.evaluate(scan, selector);
      for (const bad of new Set(r.bad)) check(false, `${name}: ${bad}`);
      check(r.times.length >= minimum, `${name}: ${r.times.length} horas en <time>, se esperaban al menos ${minimum}`);
      await p.shot(`hora-${tz}-${name}`);
      return r;
    }
    // Hasta que haya llegado y esté pintado todo lo pedido. Cuenta fotogramas, no milisegundos: vale igual en un equipo lento.
    const quiet = async () => { let calm = 0; await p.until(async () => { await p.frame(); calm = p.calls.every((c) => c.done) ? calm + 1 : 0; return calm > 3; }); };
    const tab = async (name, ready) => { await p.tab(name); if (ready) check(await page.waitForSelector(ready).catch(() => null), `${name}: no aparece ${ready}`); };
    const zone = async (name) => check(want.zone.test(await page.locator("#tab-" + name).innerText()), `${name}: falta «Hora local · UTC±n»`);

    await tab("players", "#players-body .row-link");
    await page.waitForSelector("#server-bans-body tr", { state: "attached" }).catch(() => {});
    await quiet();
    const players = await look("Jugadores", "#tab-players", 6);
    check(players.times.some((t) => t.iso === W && t.text.includes(localText(W, tz))), `Jugadores: «Último evento» no muestra ${localText(W, tz)}`);
    check(players.times.some((t) => !/Z$/.test(t.iso) && t.text.includes("20/12/2026 23:30:47")), "Jugadores: la hora sin zona de un agente antiguo no se conserva como 20/12/2026 23:30:47");
    const since = await page.locator("[data-online-since]").first().getAttribute("title").catch(() => "");
    check(since?.includes(localText(S, tz)), `Jugadores: el tooltip «Conectado desde» dice «${since}», se esperaba ${localText(S, tz)}`);
    const photo = await page.locator(".snapshot-age").first().getAttribute("title").catch(() => "");
    check(photo?.includes(localText(W, tz)), `Servidores: el tooltip «Última foto» dice «${photo}», se esperaba ${localText(W, tz)}`);
    await zone("players");
    // Una hora sin zona (agente antiguo) no rompe una etiqueta ni deja el separador en otra línea.
    const pill = await page.evaluate(() => {
      const box = document.createElement("div"); box.style.cssText = "position:fixed;left:0;top:0;width:900px;z-index:99";
      box.innerHTML = `<p><span class="badge warn">Última foto</span></p><p><span class="badge warn">Última foto, del ${localTime("2026-12-20T23:30:47")}</span></p><p>${localTime("2026-12-20T23:30:47")} · <i>StorageLogger</i></p>`;
      document.body.append(box);
      const [plain, dated] = box.querySelectorAll(".badge"), note = [...dated.querySelectorAll("*")].find((e) => !e.children.length && /servidor/.test(e.textContent)) || dated;
      const mod = box.querySelector("i").getBoundingClientRect(), first = box.lastElementChild.querySelector("time").getClientRects()[0];
      const out = { plain: plain.getBoundingClientRect().height, dated: dated.getBoundingClientRect().height, note: getComputedStyle(note).color, pill: getComputedStyle(dated).color, line: Math.abs(mod.bottom - first.bottom) };
      box.remove(); return out;
    });
    check(Math.abs(pill.plain - pill.dated) <= 1, `Etiqueta con «hora del servidor»: mide ${pill.dated} px de alto y una normal ${pill.plain}`);
    check(pill.note === pill.pill, `Etiqueta con «hora del servidor»: el aviso va en ${pill.note} y la etiqueta en ${pill.pill}`);
    check(pill.line < 6, `«hora del servidor · StorageLogger»: lo que sigue baja ${pill.line} px a otra línea`);

    await page.evaluate(() => document.querySelector("#players-body .row-link").click());
    check(await page.waitForSelector("#detail[open] time").catch(() => null), "Ficha: no aparece ninguna hora");
    await quiet();
    await look("Ficha de jugador", "#detail", 3);
    const note = await page.locator("#detail .team-notes .meta time").first().innerText({ timeout: 1500 }).catch(() => "");
    check(note.includes(localText(W, tz)), `Notas del equipo: la última edición dice «${note}» en <time>, se esperaba ${localText(W, tz)}`);
    await page.keyboard.press("Escape");

    await tab("incidents", "#incidents-body tr[data-incident], #incidents-body .row-link");
    await quiet();
    await look("Incidencias", "#tab-incidents", 16);
    await zone("incidents");
    const head = await page.evaluate(() => {
      const e = document.getElementById("incidents-evaluated"), was = e.innerHTML; e.textContent = "Evaluado hace 3 s";
      const r = e.getBoundingClientRect(), z = document.querySelector("#tab-incidents [data-local-zone]").getBoundingClientRect(); e.innerHTML = was;
      return [Math.max(0, z.left - r.right, r.left - z.right), Math.max(0, z.top - r.bottom, r.top - z.bottom)];
    });
    check(head[0] < 48 && head[1] < 24, `Incidencias: «Evaluado hace…» queda a ${head.map(Math.round).join(" y ")} px de la zona horaria`);
    const total = await page.locator("#incidents-body tr").count();
    for (let i = 0; i < total; i++) {
      const label = (await page.locator("#incidents-body tr").nth(i).innerText()).replace(/\s+/g, " ").slice(0, 60);
      await page.evaluate((n) => document.querySelectorAll("#incidents-body tr")[n].querySelector("button:not([data-steam]):not([data-player]), .row-link")?.click(), i);
      if (!check(await page.waitForSelector("#incident-detail[open]").catch(() => null), `no se abre la incidencia ${i}: ${label}`)) continue;
      await page.waitForTimeout(60);
      await look("Detalle de incidencia " + i, "#incident-detail", 1);
      await page.keyboard.press("Escape");
      await page.waitForTimeout(40);
    }

    await tab("audit", "#audit-body time, #audit-body tr td.mono");
    await look("Auditoría", "#tab-audit", 3);
    await zone("audit");
    check(await page.evaluate(() => [...document.querySelectorAll("#audit-body time span")].every((e) => getComputedStyle(e).display !== "block")), "Auditoría: la fecha y la hora son dos bloques sueltos para un lector de pantalla");
    for (const view of ["audit", "sessions"]) {
      if (view === "sessions") {
        await tab("sessions", "#sessions-list table");
        await look("Sesiones activas", "#tab-sessions", 1);
        await zone("sessions");
        check(await page.locator("#sessions-filters input[type=date]").count() === 0, "Sesiones: sobran los filtros por fecha");
        await page.evaluate(() => { const r = document.querySelector('#tab-sessions input[name=active][value="0"]'); r.checked = true; r.dispatchEvent(new Event("input", { bubbles: true })); r.dispatchEvent(new Event("change", { bubbles: true })); r.closest("form")?.requestSubmit(); });
        await quiet();
        await look("Sesiones, historial", "#tab-sessions", 4);
      }
      for (const day of Object.keys(want).filter((k) => k !== "zone")) {
        if (!await page.locator(`#tab-${view} input[name=since]`).count()) continue;
        const from = p.calls.length, last = () => p.calls.slice(from).filter((c) => c.method === "GET" && c.path === "/api/" + view).pop();
        await page.evaluate(([v, d]) => { const box = document.getElementById("tab-" + v); for (const n of ["until", "since"]) { const e = box.querySelector(`input[name=${n}]`); e.min = ""; e.value = d; e.dispatchEvent(new Event("input", { bubbles: true })); e.dispatchEvent(new Event("change", { bubbles: true })); } box.querySelector("form")?.requestSubmit(); }, [view, day]);
        await p.until(() => new URLSearchParams(last()?.search).get("since") === want[day][0]);
        const q = new URLSearchParams(last()?.search);
        check(q.get("since") === want[day][0] && q.get("until") === want[day][1], `${view}: el día ${day} pide ${q.get("since")} → ${q.get("until")}, se esperaba ${want[day].join(" → ")}`);
      }
    }
    await tab("access", "#access-body tr"); await look("Cuentas", "#tab-access", 1); await zone("access");
    await tab("bans"); await quiet(); await look("Bans", "#tab-bans", 2); await zone("bans");
    await tab("ranking"); await quiet(); await look("Ranking", "#tab-ranking", 1);
    await tab("lists"); await quiet(); await look("Whitelist y prioridad", "#tab-lists", 4);
    await tab("map"); await quiet(); await zone("map");
    const mine = await page.evaluate(() => document.getElementById("my-history-title").closest("dialog, section, article").querySelector("[data-local-zone]")?.textContent || "");
    check(want.zone.test(mine), `Mis sesiones: falta «Hora local · UTC±n» («${mine}»)`);
    for (const [width, height] of [[390, 844], [1200, 900], [1440, 1000]]) {
      await page.setViewportSize({ width, height });
      await page.waitForTimeout(60);
      const foot = await page.evaluate(() => {
        const box = document.querySelector(".statusline .clock"), own = (e) => [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim();
        const label = [...box.querySelectorAll("*")].find((e) => { const r = e.getBoundingClientRect(); return /servidor/i.test(own(e)) && r.width > 20 && r.height > 8; });
        return { label: label ? own(label) : "", right: Math.round(box.getBoundingClientRect().right), wide: document.documentElement.scrollWidth, view: innerWidth };
      });
      check(foot.label, `Reloj del pie a ${width} px: no dice que es la hora del servidor`);
      check(foot.right <= foot.view && foot.wide <= foot.view, `Reloj del pie a ${width} px: se sale de la pantalla (${foot.right} y ${foot.wide} de ${foot.view})`);
      await p.shot(`hora-${tz}-pie-${width}`);
    }
    const clock = await page.locator("#game-clock span[title^='Próximo reinicio']").first().getAttribute("title").catch(() => "");
    check(clock && !/UTC/.test(clock), `Reloj: el tooltip del reinicio sigue en UTC: «${clock}»`);
    await p.close();
  })));
});
