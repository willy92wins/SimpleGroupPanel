// Toca con el dedo cada botón de cada sección, y lo que se abre dentro, y apunta qué cambia. Se pasa normal e imitando a Safari 16.4, y se comparan:
// lo que solo funciona en una de las dos es un fallo de iPhone. No va en la puerta: tarda unos minutos.
//   node tests/navegador/toques.cjs
//   node tests/navegador/toques.cjs --viejo
//   python tests/navegador/compara-toques.py
// Con --distintos repite solo lo que ha salido distinto, para descartar casualidades. Variables de entorno: SALIDA=<carpeta> donde se guarda (por
// defecto, una temporal), VISTAS=map,social limita las secciones, DENTRO=7 cuántos botones prueba de lo que se abre y A_LA_VEZ=6 cuántas páginas usa.
"use strict";
const fs = require("node:fs"), os = require("node:os"), path = require("node:path"), { bench } = require("./banco.cjs");
const FOLDER = process.env.SALIDA || path.join(os.tmpdir(), "sgpanel-toques"), old = process.argv.includes("--viejo") || process.env.VIEJO;
const FILE = path.join(FOLDER, old ? "viejo.json" : "hoy.json"), read = (file) => JSON.parse(fs.readFileSync(file, "utf8"));
const only = process.argv.includes("--distintos") && new Set(read(path.join(FOLDER, "distintos.json")));
const save = (result) => { fs.mkdirSync(FOLDER, { recursive: true }); fs.writeFileSync(FILE, JSON.stringify(result, null, 1)); };
process.env.PANEL_API ||= path.join(__dirname, "api-lleno.json"); // Con datos en todas las secciones.
const PERIODIC = /^GET \/api\/(me|servers|servers\/[^/]+\/(state|map)|chat\/unread|chat\/messages|tasks\/mentions|social\/alerts\/count|servers\/[^/]+\/incidents)$|^POST \/api\/(session\/touch|chat\/read)$/;
const helpers = () => {
  const shown = (n) => n.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && n.getClientRects().length > 0;
  const where = (n) => { const parts = []; for (; n && n !== document.body; n = n.parentElement) { if (n.id && !/\d{5,}/.test(n.id)) { parts.unshift("#" + CSS.escape(n.id)); break; } parts.unshift(n.tagName.toLowerCase() + ":nth-child(" + ([...n.parentElement.children].indexOf(n) + 1) + ")"); } return parts.join(" > "); };
  const kind = (n) => n.tagName + "." + n.className + "[" + Object.keys(n.dataset).sort() + "]";
  window.T = {
    list: () => [...document.querySelectorAll("a[href]:not([target]), button, summary, select, input:not([type=hidden]):not([type=file]), label, textarea, [role=option], tr[data-player], tr[data-group], tr[data-incident]")]
      .filter((n) => !n.disabled && shown(n) && !(document.querySelector("dialog:modal") && !n.closest("dialog:modal"))).map((n) => ({ at: where(n), kind: kind(n), name: (n.getAttribute("aria-label") || n.innerText || n.id || "").replace(/\s+/g, " ").trim().slice(0, 50) })),
    aim: (at) => { const n = document.querySelector(at); if (!n || !shown(n)) return null; n.scrollIntoView({ block: "center", inline: "center" }); const r = n.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2, hit = document.elementFromPoint(x, y); return { x, y, free: Boolean(hit && (n.contains(hit) || hit.contains(n))), over: hit ? where(hit) : "nada" }; },
    sign: () => ({
      ventanas: [...document.querySelectorAll("dialog[open]")].map((n) => n.id).join(","),
      seccion: [...document.querySelectorAll('section[id^="tab-"]')].filter(shown).map((n) => n.id).join(","),
      abierto: [...document.querySelectorAll('details[open], [aria-expanded="true"], [aria-pressed="true"], [aria-selected="true"], [aria-current]')].filter(shown).map(where).join(" "),
      campos: [...document.querySelectorAll("input, select, textarea")].filter(shown).map((n) => /checkbox|radio/.test(n.type) ? n.checked : n.value).join("|"),
      texto: document.body.innerText.replace(/hace [^\n·.]*|\d+/g, "#").replace(/\s+/g, " ").trim(),
    }),
  };
};
bench("TOQUES", async ({ open }) => {
  const nothing = { status: 200, body: { ok: true, rows: [], events: [], matches: [], present: [], users: [], accounts: [], total: 0, next: null } };
  const answers = { "GET /api/chatty/channels": { status: 200, body: { enabled: true, max_channels: 10, channels: [{ id: "1", login: "canal_uno", display_name: "Canal Uno", enabled: true }, { id: "2", login: "canal_dos", display_name: "Canal Dos", enabled: true }] } } };
  for (const path of ["present", "matches", "events", "accounts"]) answers["GET /api/chatty/" + path] = nothing;
  const views = (process.env.VISTAS || "social,players,groups,map,events,ranking,tasks,incidents,bans,lists,chat,chatty,sessions,audit,access").split(",");
  const result = only ? Object.fromEntries(Object.entries(read(FILE)).filter(([key]) => !only.has(key))) : {}, queue = [], errors = [];
  const start = async (view) => { const p = await open({ width: 390, height: 844, touch: true, answers, init: helpers }); await p.tab(view); await p.page.waitForTimeout(500); return p; };
  const tap = async (p, at) => {
    const spot = await p.page.evaluate((a) => T.aim(a), at); if (!spot) return "no está"; if (!spot.free) return "tapado por " + spot.over;
    await p.page.waitForTimeout(50); const before = p.calls.length;
    await p.page.touchscreen.tap(spot.x, spot.y); await p.page.waitForTimeout(420);
    const asked = p.calls.slice(before).map((c) => [c.method + " " + c.path, c.search.replace(/since=\d+/, "since=#"), JSON.stringify(c.body)]).filter(([route]) => !PERIODIC.test(route)).map((c) => c.join(" ")).sort().join(" ; ");
    return { ...await p.page.evaluate(() => T.sign()), pide: asked };
  };
  const pick = (list) => { const seen = {}; return list.filter((n) => { const same = n.kind + (/\[.+\]$/.test(n.kind) ? "" : n.name); seen[same] = (seen[same] || 0) + 1; return seen[same] <= (/\[.+\]$/.test(n.kind) ? 2 : 1); }); };
  const work = async () => {
    let p = null, view = "", base = "", past = [];
    for (let job; (job = queue.shift());) {
      if (p && view !== job.view) { await p.close(); p = null; }
      if (!p) { p = await start(job.view); view = job.view; past = []; base = JSON.stringify(await p.page.evaluate(() => T.sign())); }
      try {
        let last; const before = new Set((await p.page.evaluate(() => T.list())).map((n) => n.at));
        for (const step of job.steps) last = await tap(p, step.at);
        if (/^tapado/.test(last)) last += " (antes en esta página: " + past.join(", ") + ")"; past.push(job.steps.map((s) => s.at).join(" › "));
        const key = job.view + " › " + job.steps.map((s) => (s.name || s.kind) + " {" + s.at + "}").join(" › ");
        result[key] = last;
        if (!only && job.steps.length === 1 && last.texto && !/^#mobile-nav/.test(job.steps[0].at)) {
          const fresh = pick((await p.page.evaluate(() => T.list())).filter((n) => !before.has(n.at) || last.ventanas)).slice(0, Number(process.env.DENTRO || 7));
          if (last.seccion.includes("tab-" + job.view) || last.ventanas) for (const n of fresh) { const k = job.view + " › " + [...job.steps, n].map((s) => (s.name || s.kind) + " {" + s.at + "}").join(" › "); if (!only || only.has(k)) queue.push({ view: job.view, steps: [...job.steps, n] }); }
        }
        const now = JSON.stringify(await p.page.evaluate(() => T.sign()));
        if (now === base && !last.pide) continue; // No ha cambiado nada: la página vale para el siguiente.
      } catch (error) { errors.push(job.view + ": " + error.message.split("\n")[0]); }
      await p.close(); p = null; save(result);
    }
    if (p) await p.close();
  };
  // Repetir solo unas claves: cada una lleva dentro su sección y los pasos.
  if (only) for (const key of only) { const [view, ...steps] = key.split(" › "); queue.push({ view, steps: steps.map((s) => ({ name: s.slice(0, s.lastIndexOf(" {")), at: s.slice(s.lastIndexOf(" {") + 2, -1) })) }); }
  else for (const view of views) { const p = await start(view); for (const n of pick(await p.page.evaluate(() => T.list()))) queue.push({ view, steps: [n] }); await p.close(); }
  console.log(queue.length + " botones de primer nivel"); let idle = 0; const hands = Number(process.env.A_LA_VEZ || 6);
  await Promise.all(Array.from({ length: hands }, async () => { for (;;) { await work(); idle++; await new Promise((r) => setTimeout(r, 1500)); if (!queue.length && idle >= hands) return; idle--; } }));
  save(result); console.log(Object.keys(result).length + " toques apuntados" + (errors.length ? "; errores: " + [...new Set(errors)].slice(0, 5).join(" | ") : ""));
});
