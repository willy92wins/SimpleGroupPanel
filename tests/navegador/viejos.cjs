// Navegadores que el panel ya admitía: Safari 16.4 a 17.3 (un iPhone 8 o X se queda en iOS 16) no tiene AbortSignal.any.
const fs = require("node:fs"), path = require("node:path");
const { bench, HANG, STATIC } = require("./banco.cjs");
bench("VIEJOS", async ({ open, check, part }) => {
  await part("V1", async () => {
    const init = () => { delete AbortSignal.any; };
    const p = await open({ touch: true, width: 390, height: 844, clock: true, init });
    check(await p.page.evaluate(() => typeof AbortSignal.any === "undefined"), "la prueba no ha quitado AbortSignal.any");
    check(await p.until(async () => await p.page.locator("#players-body tr[data-player]").count() > 0), "el panel no arranca: no sale ningún jugador");
    const before = p.count("GET /api/servers/nexo-1/state");
    await p.advance(16000);
    check(p.count("GET /api/servers/nexo-1/state") > before, "el panel no se refresca solo");
    await p.tab("map");
    check(await p.until(async () => await p.page.locator("#map-stage [data-marker]").count() > 0), "el mapa no carga");
    await p.close();
  });
  await part("V2", async () => {
    // El botón de actualizar corta una petición colgada también sin AbortSignal.any.
    let hung = 0;
    const p = await open({ clock: true, init: () => { delete AbortSignal.any; }, answers: {
      "GET /api/servers/nexo-1/state": ({ n, recorded }) => n === 2 ? (hung++, HANG) : recorded,
    } });
    await p.until(async () => await p.page.locator("#players-body tr[data-player]").count() > 0);
    await p.advance(16000);
    check(hung === 1, "la segunda foto no se quedó colgada (preparación)");
    const before = p.count("GET /api/servers/nexo-1/state");
    await p.page.evaluate(() => document.getElementById("refresh").click());
    check(await p.until(() => p.count("GET /api/servers/nexo-1/state") > before), "actualizar no corta la petición colgada");
    // Y sin tocar nada, el plazo de 20 s la da por perdida.
    await p.close();
  });
  await part("V3", async () => {
    let hung = 0;
    const p = await open({ clock: true, init: () => { delete AbortSignal.any; }, answers: {
      "GET /api/servers/nexo-1/state": ({ n, recorded }) => n === 2 ? (hung++, HANG) : recorded,
    } });
    await p.until(async () => await p.page.locator("#players-body tr[data-player]").count() > 0);
    await p.advance(16000);
    const before = p.count("GET /api/servers/nexo-1/state");
    await p.advance(40000);
    check(hung === 1 && p.count("GET /api/servers/nexo-1/state") > before, "una petición colgada para el refresco para siempre");
    await p.close();
  });
  await part("V4", async () => {
    // Con mala cobertura cada lectura del mapa tarda 7 s y llega una foto nueva cada 5 s: el mapa tiene que cargar igual.
    let second = 0;
    const slow = [];
    const p = await open({ touch: true, width: 390, height: 844, clock: true, answers: {
      "GET /api/servers": ({ n, recorded }) => { recorded.servers[0].last_snapshot_at = new Date(Date.UTC(2026, 11, 22, 10, 0, n)).toISOString(); return recorded; },
      "GET /api/servers/nexo-1/map": ({ recorded }) => new Promise((done) => slow.push({ at: second, send: () => done(recorded) })),
    } });
    await p.tab("map");
    const states = p.count("GET /api/servers/nexo-1/state");
    let shown = 0;
    for (; second < 30 && !shown; second++) {
      await p.advance(1000);
      for (const read of slow) if (second - read.at >= 7) read.send();
      await p.page.waitForTimeout(20);
      shown = await p.page.locator("#map-stage [data-marker]").count();
    }
    check(p.count("GET /api/servers/nexo-1/state") - states >= 1, "la foto no se sigue pidiendo mientras tarda el mapa");
    check(shown > 0, "el mapa no llega a cargar en 30 s: cada foto nueva cancela la lectura anterior (" + slow.length + " lecturas)");
    await p.close();
  });
  await part("V5", async () => {
    // URLSearchParams.size no existe antes de Safari 17: el contador de filtros de Eventos y el enlace para compartir dependían de él.
    const p = await open({ init: () => { delete URLSearchParams.prototype.size; } });
    await p.tab("events");
    await p.page.evaluate(() => { const box = document.querySelector("#events-categories input"); box.click(); });
    const read = () => p.page.evaluate(() => ({ text: document.querySelector("#events-filters summary").textContent, share: !document.querySelector("#events-share").hidden }));
    await p.until(async () => /activo/.test((await read()).text));
    const { text, share } = await read();
    check(/ · 1 activo$/.test(text), "el resumen de filtros dice " + JSON.stringify(text));
    check(share, "con un filtro puesto no sale el enlace para compartir");
    await p.close();
  });
  await part("V6", async () => {
    // El nombre que abre una ficha va subrayado: Safari no entiende «underline dotted color» en una sola propiedad hasta la 26.2.
    const css = ["app.css", "social.css", "chatty.css", "tasks.css", "login.css", "inventory-db.css"].map((f) => fs.readFileSync(path.join(STATIC, f), "utf8")).join("\n");
    const bad = [...css.matchAll(/text-decoration:\s*([^;}]+)/g)].map((m) => m[1].trim()).filter((v) => !/^(none|underline|line-through|inherit)$/.test(v));
    check(!bad.length, "subrayados que Safari descarta: " + bad.join(" / "));
  });
  await part("V7", async () => {
    const uses = fs.readdirSync(STATIC).filter((f) => f.endsWith(".js")).filter((f) => /checkVisibility|requestIdleCallback|scrollend/.test(fs.readFileSync(path.join(STATIC, f), "utf8")));
    check(!uses.length, "usa funciones que Safari 16.4 no tiene: " + uses.join(", "));
  });
  await part("V8", async () => {
    // Tocar fuera cierra los menús de Nexo y el selector de Chatty. En iPhone, una zona vacía solo recibe pointerdown: nunca click.
    const channels = { status: 200, body: { enabled: true, max_channels: 10, channels: [{ id: "1", login: "canal_uno", display_name: "Canal Uno", enabled: true }, { id: "2", login: "canal_dos", display_name: "Canal Dos", enabled: true }] } };
    const nothing = { status: 200, body: { ok: true, rows: [], events: [], matches: [], present: [], users: [], accounts: [], total: 0, next: null } };
    const answers = { "GET /api/chatty/channels": channels };
    for (const path of ["present", "matches", "events", "accounts"]) answers["GET /api/chatty/" + path] = nothing;
    const p = await open({ width: 390, height: 844, touch: true, answers });
    const press = (selector) => p.page.evaluate((s) => document.querySelector(s).dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, pointerType: "touch" })), selector);
    await p.tab("social");
    await p.page.evaluate(() => {
      const menu = document.createElement("details"); menu.className = "social-menu"; menu.id = "menu-prueba"; menu.open = true;
      menu.innerHTML = "<summary>Más</summary><div><button type=button>Fijar</button></div>"; document.querySelector("#tab-social").append(menu);
    });
    const menuOpen = () => p.page.evaluate(() => document.getElementById("menu-prueba").open);
    await press("#menu-prueba > div");
    check(await menuOpen(), "tocar dentro del menú de una publicación lo cierra");
    await p.page.evaluate(() => document.querySelector("#menu-prueba button").addEventListener("click", () => { window.PULSADO = true; }));
    await p.page.locator("#menu-prueba button").tap();
    check(await p.page.evaluate(() => window.PULSADO === true), "tocar una opción del menú de una publicación no hace nada");
    await p.page.evaluate(() => { document.getElementById("menu-prueba").open = true; }); // Elegir una opción cierra el menú: se reabre.
    await press("main");
    check(!(await menuOpen()), "el menú de una publicación sigue abierto al tocar fuera");
    await p.tab("chatty");
    const button = p.page.locator("#chatty-matches-channel");
    await p.page.waitForFunction(() => !document.getElementById("chatty-matches-channel").disabled);
    const pickerOpen = async () => await button.getAttribute("aria-expanded") === "true" && await p.page.locator("#chatty-matches-options").isVisible();
    await button.tap();
    check(await pickerOpen(), "el selector de canales no se abre al tocarlo");
    await p.page.locator("#chatty-matches-options label").first().tap();
    check(await pickerOpen(), "marcar un canal cierra el selector");
    check(await p.page.locator("#chatty-matches-options input[type=checkbox]").first().isChecked(), "tocar un canal no lo marca");
    await press("main");
    check(!(await pickerOpen()), "el selector de canales sigue abierto al tocar fuera");
    await button.tap();
    check(await pickerOpen(), "el selector no se vuelve a abrir");
    await button.tap();
    check(!(await pickerOpen()), "tocar otra vez el botón no cierra el selector");
    await p.close();
  });
});
