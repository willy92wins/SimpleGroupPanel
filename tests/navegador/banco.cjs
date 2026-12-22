// Banco común de las pruebas de navegador del panel. Abre los estáticos reales con la CSP del servidor y contesta /api/* con lo grabado
// en api.json o con lo que defina cada prueba. Nada sale a la red.
//   node tests/navegador/<prueba>.cjs                   todas sus partes
//   node tests/navegador/<prueba>.cjs R1 "R2 · móvil"   solo esas
//   node tests/navegador/<prueba>.cjs --viejo           imitando a Safari 16.4 (lo mismo que VIEJO=1)
// Variables de entorno: UI_SHOTS=<carpeta> guarda capturas. PANEL_STATIC=<carpeta sgpanel/static> prueba otra copia del panel. PANEL_API=<fichero>
// contesta con otras respuestas grabadas. CHROMIUM_PATH=<ejecutable> usa otro Chromium en vez del que instala Playwright. TROZO=2/3 hace el segundo tercio.
// TARDE=400 retrasa al azar cada respuesta, de 200 a 400 ms: si algo falla solo así, la prueba no espera a que lleguen los datos.
"use strict";
const fs = require("node:fs"), path = require("node:path");
const { chromium } = require("playwright-core");
const args = process.argv.slice(2), only = args.filter((a) => !a.startsWith("--")), old = args.includes("--viejo") || Boolean(process.env.VIEJO);
const STATIC = path.resolve(process.env.PANEL_STATIC || path.join(__dirname, "../../sgpanel/static"));
const MIME = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".webp": "image/webp", ".png": "image/png", ".woff2": "font/woff2" };
const ANA = "76561190000000001", BERTO = "76561190000000002", CARLA = "76561190000000003";
const HANG = Symbol("no contesta nunca"), DOWN = Symbol("sin red");
// Una respuesta que se suelta cuando la prueba quiera: answers: { ruta: () => late.promise }, y luego late.resolve(cuerpo).
function deferred() { const d = {}; d.promise = new Promise((resolve) => { d.resolve = resolve; }); return d; }
const copy = (value) => JSON.parse(JSON.stringify(value));
// --viejo quita del navegador lo que Safari 16.4 (el suelo del panel) no tiene. Las pruebas tienen que salir igual.
// checkVisibility y requestIdleCallback se quedan porque los usan las pruebas; viejos.cjs (V7) vigila que el panel no los use.
const oldSafari = () => {
  const drop = (object, ...names) => { for (const name of names) if (object) delete object[name]; };
  drop(AbortSignal, "any"); drop(URLSearchParams.prototype, "size"); drop(URL, "canParse", "parse"); drop(Object, "groupBy"); drop(Map, "groupBy");
  drop(Promise, "withResolvers", "try"); drop(RegExp, "escape"); drop(Math, "sumPrecise", "f16round"); drop(Uint8Array, "fromBase64", "fromHex");
  drop(Set.prototype, "union", "intersection", "difference", "symmetricDifference", "isSubsetOf", "isSupersetOf", "isDisjointFrom");
  drop(Object.getPrototypeOf(Object.getPrototypeOf([][Symbol.iterator]())), "map", "filter", "take", "drop", "flatMap", "reduce", "toArray", "forEach", "some", "every", "find");
  drop(Blob.prototype, "bytes"); drop(Response.prototype, "bytes"); drop(Request.prototype, "bytes"); drop(ReadableStream.prototype, "values", Symbol.asyncIterator); drop(ReadableStream, "from");
  drop(Element.prototype, "moveBefore", "setHTMLUnsafe", "getHTML", "ariaNotify"); drop(Document.prototype, "startViewTransition", "moveBefore", "caretPositionFromPoint");
  drop(HTMLElement.prototype, "showPopover", "hidePopover", "togglePopover", "popover"); drop(HTMLDialogElement.prototype, "requestClose", "closedBy"); drop(HTMLSelectElement.prototype, "showPicker");
  drop(CanvasRenderingContext2D.prototype, "reset", "letterSpacing", "filter"); drop(PointerEvent.prototype, "getCoalescedEvents", "getPredictedEvents", "persistentDeviceId");
  drop(window, "scheduler", "navigation", "Iterator", "CloseWatcher", "EditContext", "Highlight"); drop(Navigator.prototype, "connection", "vibrate");
  // En iPhone, tocar algo que no es pulsable no genera click: solo cuentan enlaces, controles, cursor: pointer y lo que escucha click por debajo de body.
  const listens = new WeakSet(), add = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, ...rest) {
    if (type === "click" && this instanceof Element && this !== document.body && this !== document.documentElement) listens.add(this);
    return add.call(this, type, ...rest);
  };
  add.call(window, "click", (event) => {
    if (!event.isTrusted) return;
    for (let n = event.target; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
      if (listens.has(n) || n.matches("a[href], button, input, select, textarea, label, summary") || getComputedStyle(n).cursor === "pointer") return;
    }
    event.stopImmediatePropagation();
  }, true);
  // Safari no da el foco a botones, enlaces ni casillas al pulsarlos: va al contenedor más cercano que lo acepte o, si no hay, a ninguno.
  const shy = (n) => !n.hasAttribute("tabindex") && n.matches("button, a[href], input:is([type=checkbox], [type=radio], [type=button], [type=submit], [type=reset])");
  const takes = (n) => !n.disabled && (n.hasAttribute("tabindex") || n.isContentEditable || n.matches("input, textarea, select, summary"));
  add.call(window, "mousedown", (event) => {
    if (!event.isTrusted || event.defaultPrevented) return;
    let n = event.target;
    while (n && !shy(n) && !takes(n)) n = n.parentElement;
    if (!n || !shy(n)) return;
    event.preventDefault();
    while (n && (shy(n) || !takes(n))) n = n.parentElement;
    if (n) n.focus({ preventScroll: true }); else document.activeElement?.blur();
  });
};

// En Playwright, press() y focus() no esperan a que el botón se vea, y en uno oculto la tecla se pierde sin avisar. Aquí esperan.
function waitToSee(page) {
  const locator = Object.getPrototypeOf(page.locator("html"));
  for (const name of ["press", "focus"]) {
    const onPage = page[name], onLocator = locator[name];
    page[name] = async (selector, ...rest) => { await page.locator(selector).first().waitFor(); return onPage.call(page, selector, ...rest); };
    if (onLocator.waits) continue;
    locator[name] = async function (...args) { await this.waitFor(); return onLocator.apply(this, args); };
    locator[name].waits = true;
  }
}

// Cada prueba recibe { open, check, part, recorded } y puede abrir varios paneles. Sale con 0 si no falla nada, con 1 si falla algo.
// part("R1", async () => {…}) aísla una parte: si se para, se apunta como fallo de R1 y las demás siguen.
async function bench(name, test) {
  const csp = fs.readFileSync(path.join(STATIC, "../app.py"), "utf8").match(/"(default-src 'self'; img-src [^"]+)"/)[1];
  const recorded = JSON.parse(fs.readFileSync(process.env.PANEL_API || path.join(__dirname, "api.json"), "utf8"));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined });
  const fails = [], missing = new Set();
  const check = (ok, text) => { if (!ok) fails.push(text); return Boolean(ok); };
  const [turn, turns] = (process.env.TROZO || "1/1").split("/").map(Number);
  let asked = 0, done = 0;
  const part = async (label, run) => {
    if (asked++ % turns !== turn - 1) return;
    // P2 vale también para «P2 · en el móvil», pero no para P25.
    if (only.length && !only.some((name) => label === name || (label.startsWith(name) && !/[\p{L}\p{N}]/u.test(label[name.length])))) return;
    done++;
    try { await run((ok, text) => check(ok, label + ": " + text)); }
    catch (error) { fails.push(label + ": se ha parado: " + String(error.message).split("\n").slice(0, 3).join(" ")); }
  };

  // answers: { "GET /api/ruta": cuerpo | { status, body } | HANG | DOWN | ({ n, url, body, recorded }) => cualquiera de las anteriores }.
  // n cuenta las peticiones a esa ruta desde 1. La ruta va sin la parte de «?…»; url.searchParams la trae.
  // clock: true congela el reloj de la página en `now`; avanza con page.clock.runFor(ms). perms: permisos de la cuenta.
  async function open({ width = 1440, height = 1000, touch = false, clock = false, now = "2026-12-22T10:00:00Z", tz = "Europe/Madrid", answers = {}, perms, hash = "", init } = {}) {
    const context = await browser.newContext({ viewport: { width, height }, timezoneId: tz, locale: "es-ES", reducedMotion: "reduce", hasTouch: touch, isMobile: touch, deviceScaleFactor: touch ? 2 : 1 });
    const page = await context.newPage(), calls = [], seen = new Map();
    // Son topes, no pausas: solo se agotan si algo falla, y en el CI todo va más despacio.
    page.setDefaultTimeout(15000);
    page.setDefaultNavigationTimeout(30000);
    waitToSee(page);
    let cdp;
    page.on("pageerror", (error) => fails.push("error de JavaScript: " + (error.stack || error.message).split("\n").slice(0, 4).map((line) => line.trim()).join(" | ")));
    if (clock) {
      // install lo deja corriendo a la vez que el del ordenador: pauseAt es lo que lo para, y no puede ir hacia atrás. De ahí la hora de margen.
      await page.clock.install({ time: new Date(Date.parse(now) - 3600000) });
      await page.clock.pauseAt(new Date(now));
      // El reloj falso no alcanza a AbortSignal.timeout: se rehace con setTimeout, que sí lo sigue.
      await page.addInitScript(() => {
        AbortSignal.timeout = (ms) => { const c = new AbortController(); setTimeout(() => c.abort(new DOMException("signal timed out", "TimeoutError")), ms); return c.signal; };
      });
    }
    if (old) await page.addInitScript(oldSafari);
    if (init) await page.addInitScript(init); // Para quitar o cambiar algo del navegador antes de que cargue el panel.
    await page.route("**/*", async (route) => {
      const request = route.request(), url = new URL(request.url()), method = request.method();
      if (url.origin !== "http://panel.test") return route.abort();
      if (!url.pathname.startsWith("/api/")) {
        const file = path.join(STATIC, url.pathname === "/" ? "index.html" : url.pathname.replace(/^\/static\//, ""));
        if (!fs.existsSync(file)) return route.fulfill({ status: 404, body: "" });
        return route.fulfill({ body: fs.readFileSync(file), contentType: MIME[path.extname(file)] || "application/octet-stream", headers: { "content-security-policy": csp } });
      }
      const key = method + " " + url.pathname, n = (seen.get(key) || 0) + 1;
      seen.set(key, n);
      let body = null;
      try { body = request.postDataJSON(); } catch { /* Sin cuerpo JSON. */ }
      const call = { method, path: url.pathname, search: url.search, body, done: false, at: Date.now() };
      calls.push(call);
      const saved = recorded[key + url.search] || recorded[key] || recorded[Object.keys(recorded).find((k) => k.split("?")[0] === key)];
      if (process.env.TARDE) await new Promise((r) => setTimeout(r, process.env.TARDE * (.5 + Math.random() / 2)));
      let answer = answers[key];
      if (typeof answer === "function") answer = await answer({ n, url, body, recorded: copy(saved?.body ?? null) });
      if (answer === HANG) return;
      if (answer === DOWN) { call.done = true; return route.abort("failed").catch(() => {}); }
      if (answer === undefined && key === "GET /api/me" && perms) answer = { ...saved.body, owner: false, perms };
      if (answer === undefined && !saved) missing.add(key);
      const status = answer?.status && Object.hasOwn(answer, "body") ? answer.status : answer === undefined ? saved?.status || 200 : 200;
      const json = answer?.status && Object.hasOwn(answer, "body") ? answer.body : answer ?? saved?.body ?? (method === "GET" ? {} : { ok: true });
      await route.fulfill({ status, json }).catch(() => { /* La página ya canceló la petición. */ });
      call.done = true;
    });
    await page.goto("http://panel.test/" + hash);
    await page.waitForSelector("[id^=nav-]", { state: "attached" });
    await page.waitForFunction(() => document.body.dataset.ready !== "0" && document.querySelector(".nav-item, [role=tab][id^=nav-]"));
    return {
      page, context, calls,
      count: (route) => calls.filter((c) => c.method + " " + c.path === route).length,
      // Con clock: true, adelanta el reloj segundo a segundo. Entre uno y otro espera a que llegue lo que se acaba de pedir, tarde lo que tarde el
      // ordenador; lo que no contesta nunca solo frena la primera vez.
      advance: async (ms, step = 1000) => {
        for (let left = ms; left > 0; left -= step) {
          await page.clock.runFor(Math.min(step, left));
          await page.waitForTimeout(12);
          while (calls.some((c) => !c.done && Date.now() - c.at < 400)) await page.waitForTimeout(8);
          await page.evaluate("0");
        }
      },
      // Deja pasar los fotogramas que haya pendientes, también con el reloj parado: el mapa coloca los marcadores en el siguiente.
      frame: () => clock ? page.clock.runFor(50) : page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done))))),
      // Espera de verdad (no por el reloj de la página) hasta que `test` sea cierto; devuelve si llegó a serlo.
      until: async (test, ms = 10000) => { for (const end = Date.now() + ms; Date.now() < end; await new Promise((r) => setTimeout(r, 25))) if (await test()) return true; return Boolean(await test()); },
      // Dedos de verdad, con touch: true. fingers("touchStart", [[x, y], [x, y]]); en "touchEnd" se pasan los que se levantan, donde estaban ([] los levanta todos). Un dedo puede llevar su número: [x, y, 1].
      fingers: async (type, points) => {
        cdp ??= await context.newCDPSession(page);
        await cdp.send("Input.dispatchTouchEvent", { type, touchPoints: points.map(([x, y, id], i) => ({ x, y, id: id ?? i })) });
      },
      // Arrastra un dedo de un punto a otro en varios pasos y lo levanta.
      drag: async (from, to, steps = 8) => {
        cdp ??= await context.newCDPSession(page);
        const send = (type, points) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: points.map(([x, y]) => ({ x, y, id: 0 })) });
        await send("touchStart", [from]);
        for (let i = 1; i <= steps; i++) await send("touchMove", [[from[0] + (to[0] - from[0]) * i / steps, from[1] + (to[1] - from[1]) * i / steps]]);
        await send("touchEnd", []);
      },
      // Cambia de sección por su botón, esté o no a la vista.
      tab: async (name) => { await page.evaluate((id) => document.getElementById("nav-" + id).click(), name); await page.waitForFunction((id) => !document.getElementById("tab-" + id).hidden, name); },
      shot: async (label) => { if (process.env.UI_SHOTS) { fs.mkdirSync(process.env.UI_SHOTS, { recursive: true }); await page.screenshot({ path: path.join(process.env.UI_SHOTS, label.replace(/[^\w-]+/g, "_") + ".png") }); } },
      close: () => context.close(),
    };
  }

  try { await test({ open, check, part, recorded: copy(recorded) }); }
  catch (error) { fails.push("la prueba se ha parado: " + String(error.message).split("\n").slice(0, 3).join(" ")); }
  await browser.close();
  if (!done && (asked || only.length)) fails.push(`no se ha hecho ninguna parte (${only.join(", ") || "todas"}, trozo ${turn} de ${turns})`);
  if (missing.size) console.log("Rutas sin grabar (se contestan vacías): " + [...missing].join(", "));
  for (const text of new Set(fails)) console.log("FALLO " + text);
  console.log(fails.length ? `${name}: ${new Set(fails).size} fallos` : `${name} OK`);
  process.exit(fails.length ? 1 : 0);
}
module.exports = { bench, STATIC, HANG, DOWN, deferred, ANA, BERTO, CARLA, copy };
