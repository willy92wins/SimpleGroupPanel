// Prueba del contrato «1. Refresco» (CONTRATOS.md): R1 a R7. Las respuestas las da el banco y el tiempo lo marca el reloj de la página, que solo se mueve aquí.
"use strict";
const { bench, HANG, DOWN, deferred, ANA, BERTO, CARLA, copy } = require("./banco.cjs");
const me = "GET /api/me", servers = "GET /api/servers", base = servers + "/nexo-1/", next = servers + "/nexo-2/";
const state = base + "state", map = base + "map", localState = "GET /api/state", localMap = "GET /api/map";
const perms = ["players.view", "map.view"];
// Un nombre con HTML: se lee tal cual y no se ejecuta.
const CUARTO = "76561190000000004", XSS = '<img src=x onerror="window.__xss=1">';
const fail = status => ({ status, body: { detail: "Error de prueba " + status } });
const text = (p, selector) => p.page.locator(selector).textContent();
const click = (p, selector) => p.page.locator(selector).evaluate(node => node.click());
const idle = p => p.page.waitForSelector("#refresh[aria-busy]", { state: "detached" });
const ready = async p => {
  await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
  await idle(p);
  return p;
};
async function showMap(p) {
  await p.tab("map");
  await p.page.waitForSelector("#markers .player", { state: "attached" });
  await p.frame();
  await click(p, "#map-side-tab-players");
}
const wake = p => p.page.evaluate(() => window.dispatchEvent(new Event("online")));
async function refresh(p) {
  await wake(p);
  await idle(p);
  await p.page.waitForSelector("#tab-map[aria-busy]", { state: "detached" });
  await p.frame(); // El mapa se dibuja, y cambia su aviso, en el fotograma siguiente.
}
// ¿Se cumple `test` antes de que pasen `ms` en el reloj de la página? Con él ya parado, se espera lo que tarde el ordenador en entregar lo que se pidió.
async function within(p, test, ms = 1000) {
  for (let spent = 0; spent < ms; spent += 50) {
    if (await test()) return true;
    await p.page.clock.runFor(50);
  }
  return p.until(test);
}
const labels = p => p.page.locator("#markers [aria-label]").evaluateAll(list => list.map(el => el.getAttribute("aria-label")).join(" | "));

bench("REFRESCO", async ({ open, part, recorded }) => {
  function photo(name = "Ana") {
    const data = copy(recorded[state].body);
    data.health.online_source = "slplayers";
    Object.assign(data.players[0], { uid: "ana", name, dayz_name: name, alive: true, online: true, live_position: [6123, 8234, 117] });
    Object.assign(data.players[1], { uid: "berto", online: false, online_since: null, live_position: null });
    data.players[1].last_event.position = [10734, 5240, 256];
    return data;
  }
  function points(name = "Ana") {
    const data = copy(recorded[map].body);
    Object.assign(data.players[0], { uid: "ana", name, x: 6123, z: 8234, online: true, live: true, age_seconds: 91 });
    Object.assign(data.players[1], { uid: "berto", name: "Berto", x: 10734, z: 5240, online: false, live: false, age_seconds: 37, steam64: BERTO });
    return data;
  }
  const panel = (answers = {}, options = {}) => open({ clock: true, perms, answers: { [state]: photo(), [map]: points(), ...answers }, ...options }).then(ready);

  // R1. Una petición colgada no para el panel: se corta, se vuelve a pedir y sale lo nuevo.
  for (const route of [me, servers, state, map]) await part("R1 " + route, async check => {
    let stuck = false;
    const p = await panel({
      [route]: ({ n, recorded }) => {
        if (n === 2) { stuck = true; return HANG; }
        if (route === servers && n > 2) Object.assign(recorded.servers[0], { name: "Recuperado", status: "agent_down" });
        if (route === state) return photo(n > 2 ? "Recuperada" : "Ana");
        if (route === map) {
          const data = points(n > 2 ? "Recuperada" : "Ana");
          if (n > 2) data.players[0].x = 7123;
          return data;
        }
        if (route === me && n > 2) recorded.name = "Recuperada";
        return recorded;
      },
    });
    if (route === map) await showMap(p);
    await p.page.evaluate(path => {
      const original = window.fetch;
      window.fetch = (url, options) => {
        if (url === path) {
          window.fetch = original;
          const started = performance.now();
          options.signal?.addEventListener("abort", () => { window.cutoff = performance.now() - started; });
        }
        return original(url, options);
      };
    }, route.slice(4));
    if (route === servers) await p.advance(5500);
    else await wake(p);
    check(await p.until(() => stuck), "no se llegó a la petición colgada");
    await p.advance(26000);
    const cutoff = await p.page.evaluate(() => window.cutoff);
    if (route === map) check(cutoff >= 14000 && cutoff < 17000, "el siguiente sondeo no sustituye al mapa colgado: " + cutoff);
    else check(Math.abs(cutoff - 20000) < 100, "no cancela a los 20 segundos: " + cutoff);
    check(await p.until(() => p.count(route) >= 3), "no reintenta en el siguiente sondeo");
    const selector = route === map ? "#map-player-list" : route === me ? "#account-name" : route === servers ? "#server-list" : "#players-body";
    check(await p.until(async () => (await text(p, selector)).includes(route === map ? "7123" : route === servers ? "Recuperado" : "Recuperada")), "no llega la respuesta nueva");
    if (route === map) check(await p.until(async () => (await labels(p)).includes("Recuperada")), "los marcadores siguen con la respuesta anterior: " + await labels(p));
    if (route === servers) check(await p.until(async () => /sin conexión/i.test(await text(p, "#server-current"))), "la cabecera sigue diciendo " + await text(p, "#server-current"));
    await p.close();
  });

  await part("R1 cuerpo, señales y órdenes", async check => {
    const deferredOrder = deferred();
    const p = await panel({
      "GET /api/me/sessions": HANG,
      "POST /api/session/touch": () => deferredOrder.promise,
      ["PUT /api/players/" + ANA + "/notes"]: () => deferredOrder.promise,
      ["DELETE /api/me/alts/" + BERTO]: () => deferredOrder.promise,
    });
    await p.page.evaluate(([ana, berto]) => {
      const fetchOriginal = window.fetch;
      window.results = {};
      window.fetch = async (path, opts) => {
        if (path === "/api/state") return { ok: true, status: 200, json: () => new Promise((resolve, reject) => {
          opts.signal.addEventListener("abort", () => reject(opts.signal.reason));
        }) };
        return fetchOriginal(path, opts);
      };
      const save = key => error => { results[key] = error.message; };
      request("/api/state").catch(save("body"));
      request("/api/me/sessions").catch(save("normal"));
      const control = new AbortController();
      request("/api/me/sessions", undefined, "GET", control.signal).catch(save("own"));
      for (const [verb, url] of [["POST", "/api/session/touch"], ["PUT", "/api/players/" + ana + "/notes"], ["DELETE", "/api/me/alts/" + berto]]) {
        request(url, {}, verb).then(() => { results[verb] = "ok"; }, save(verb));
      }
    }, [ANA, BERTO]);
    await p.advance(18500);
    check(await p.page.evaluate(() => !results.body), "corta el cuerpo antes de 20 s");
    await p.advance(3000);
    check(await p.page.evaluate(() => /tardó|tiempo|espera/i.test(results.body) && !/signal/i.test(results.body)), "el cuerpo no tiene un límite comprensible");
    await p.advance(20500);
    check(await p.page.evaluate(() => !results.normal), "corta los demás GET antes de 45 s");
    await p.advance(5000);
    check(await p.page.evaluate(() => !!results.normal && !results.own && !results.POST && !results.PUT && !results.DELETE), "señal o plazos incorrectos");
    deferredOrder.resolve({ ok: true, notes: "", alias: "", twitch: "" });
    check(await p.until(() => p.page.evaluate(() => ["POST", "PUT", "DELETE"].every(k => results[k] === "ok"))), "alguna orden no llegó a completarse");
    await p.close();
  });

  await part("R1 una orden tarda 60 s", async check => {
    const inbox = copy(recorded[base + "incidents?state=open&limit=200"].body), incident = inbox.incidents[0], late = deferred();
    const order = "POST /api/incidents/" + incident.id + "/close", row = `#incidents-body tr[data-incident="${incident.id}"]`;
    const p = await open({ clock: true, answers: { [order]: () => late.promise, [base + "incidents"]: () => inbox } });
    await p.tab("incidents");
    await p.page.click(row + " [data-incident-ignore]");
    check(await p.until(() => p.count(order) === 1), "«Ignorar» no da la orden");
    await p.advance(60000);
    const button = await p.page.evaluate(s => { const b = document.querySelector(s); return b && (b.disabled || b.getAttribute("aria-busy") === "true"); }, row + " [data-incident-ignore]");
    check(p.count(order) === 1, `a los 60 s la orden se ha repetido: ${p.count(order)} veces`);
    check(button, "a los 60 s la orden sigue en curso y el botón ya no lo dice");
    inbox.incidents = inbox.incidents.filter(i => i.id !== incident.id);
    late.resolve({ incident: { ...incident, state: "closed", closed_at: 1797892000, closed_iso: "2026-12-22T10:26:40Z", closed_by: "Dev", note: "Ignorada a mano" } });
    check(await p.until(async () => !await p.page.locator(row).count()), "al contestar, la incidencia sigue en la bandeja");
    await p.close();
  });

  // R2. Al volver a la pestaña o a la red, refresca en menos de 1 s; el mapa, solo si está abierto. Al ocultarse no pide nada.
  const see = (p, visible) => p.page.evaluate(v => {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => v ? "visible" : "hidden" });
    Object.defineProperty(document, "hidden", { configurable: true, get: () => !v });
    document.dispatchEvent(new Event("visibilitychange"));
  }, visible);
  await part("R2", async check => {
    const p = await panel();
    const seen = visible => see(p, visible);
    for (const open of [true, false]) {
      if (open) await showMap(p); else await p.tab("players");
      const where = open ? "con el mapa abierto" : "con el mapa cerrado";
      for (const event of ["visibilitychange", "online"]) {
        const before = [p.count(state), p.count(map)];
        if (event === "visibilitychange") {
          await seen(false);
          await p.page.waitForTimeout(80);
          check(p.count(state) === before[0] && p.count(map) === before[1], "refresca al ocultarse, " + where);
          await seen(true);
        } else await wake(p);
        check(await within(p, () => p.count(state) > before[0] && (!open || p.count(map) > before[1])), `no reacciona en menos de 1 s a ${event}, ${where}`);
        await idle(p);
        if (!open) check(p.count(map) === before[1], "pide el mapa sin estar abierto, tras " + event);
      }
    }
    await p.close();
  });

  // R2. Escondida no pide nada, en ninguna sección, y al volver lo pide todo.
  for (const tab of ["players", "chat"]) await part("R2 · escondida, con " + (tab === "chat" ? "el chat" : "la lista de jugadores"), async check => {
    const p = await panel({}, { perms: undefined });
    await p.tab(tab);
    await p.advance(4000);
    await idle(p);
    await see(p, false);
    const before = p.calls.length;
    await p.advance(120000);
    const asked = [...new Set(p.calls.slice(before).map(c => c.method + " " + c.path))];
    check(!asked.length, "en dos minutos escondida pide " + asked.join(", "));
    const wanted = [state, servers, tab === "chat" ? "GET /api/chat/messages" : "GET /api/chat/unread", "GET /api/tasks/mentions"], counts = wanted.map(p.count);
    await see(p, true);
    for (const [i, route] of wanted.entries()) check(await within(p, () => p.count(route) > counts[i]), "al volver no pide " + route);
    await p.close();
  });

  // R7. Con el chat abierto, lo pendiente del otro canal va cada diez segundos y no con cada petición de mensajes.
  await part("R7 · chat", async check => {
    const p = await panel({}, { perms: undefined });
    await p.tab("chat");
    await p.advance(4000);
    const before = ["messages", "unread"].map(name => p.count("GET /api/chat/" + name));
    await p.advance(60000);
    const [messages, unread] = ["messages", "unread"].map((name, i) => p.count("GET /api/chat/" + name) - before[i]);
    check(messages >= 18, `en un minuto pide los mensajes ${messages} veces`);
    check(unread >= 4 && unread <= 7, `en un minuto pide lo pendiente ${unread} veces`);
    await p.close();
  });

  // R3. Sigue a la foto del servidor elegido. Sin foto nueva, cada 15 s. Nunca dos /state a la vez.
  await part("R3", async check => {
    let version = 0, slow = false;
    const hold = deferred();
    const p = await panel({
      [servers]: ({ n, recorded }) => {
        recorded.servers[1].last_snapshot_at = String(n);
        recorded.servers[0].last_snapshot_at = "2026-12-22T10:00:" + ["00", "10", "20"][version] + "Z";
        return recorded;
      },
      [state]: () => slow ? hold.promise : photo("Ana " + version),
      [map]: () => points("Ana " + version),
    });
    await showMap(p);
    await p.advance(5500);
    check(p.count(state) === 1 && p.count(map) === 1, "refresca por otro servidor");
    for (version = 1; version <= 2; version++) {
      const before = p.count(servers);
      await p.advance(5000);
      check(p.count(servers) === before + 1 && await p.until(() => p.count(state) === version + 1 && p.count(map) === version + 1), "no sigue la foto " + version);
      check(await p.until(async () => (await labels(p)).includes("Ana " + version)), "el mapa no enseña la foto " + version + ": " + await labels(p));
      await idle(p);
      await p.advance(5000);
      check(p.count(state) === version + 1 && p.count(map) === version + 1, "refresco adicional por reloj");
    }
    version = 2;
    await p.advance(10500);
    check(await p.until(() => p.count(state) === 4 && p.count(map) === 4), "no recupera la cadencia de 15 s");
    await idle(p);
    slow = true;
    await wake(p);
    check(await p.until(() => p.count(state) === 5), "no se retuvo /state");
    await wake(p);
    await wake(p);
    await p.advance(1500);
    check(p.count(state) === 5, "dos /state simultáneos");
    slow = false;
    hold.resolve(photo());
    await idle(p);
    check(p.count(state) === 6, "no agrupa los avisos pendientes en un refresco");
    await p.close();
  });

  await part("R3 sin foto nueva", async check => {
    const p = await panel();
    await p.advance(10000);
    check(p.count(state) === 1, `en 10 s y con dos /api/servers iguales pide /state ${p.count(state) - 1} veces de más`);
    await p.advance(50000);
    check(p.count(state) >= 4 && p.count(state) <= 5, `en 60 s tendría que pedir /state 4 o 5 veces, una cada 15 s: ${p.count(state)}`);
    await p.close();
  });

  await part("R3 /state no contesta", async check => {
    const p = await panel({ [state]: ({ n }) => n === 1 ? photo() : HANG });
    await p.page.evaluate(() => {
      const original = window.fetch;
      window.reads = { now: 0, peak: 0 };
      window.fetch = (url, opts) => {
        if (!url.endsWith("/state")) return original(url, opts);
        reads.peak = Math.max(reads.peak, ++reads.now);
        return original(url, opts).finally(() => { reads.now--; });
      };
    });
    await p.advance(45000);
    const peak = await p.page.evaluate(() => reads.peak);
    check(p.count(state) >= 3 && peak === 1, `lo vuelve a pedir, y nunca dos veces a la vez: ${p.count(state)} peticiones, ${peak} a la vez`);
    await p.close();
  });

  // R4. Un fallo suelto no vacía la pantalla, y se dice de cuándo es lo que se ve. Pasados 60 s, o con 401, 403 o 404, sí.
  const warnings = async p => Promise.all(["#state-error", "#map-status"].map(s => text(p, s)));
  const warned = async (p, check, why) => {
    const all = await warnings(p);
    check(all.every(t => /no se pudieron actualizar.*hace \d+ s/i.test(t)), `no avisa con la antigüedad de cada lectura ${why}: ${all.join(" | ")}`);
    check(await p.page.locator("#map-status").isVisible() && await p.page.locator("#state-error").isVisible(), `el aviso no está a la vista ${why}`);
    check(await p.page.locator("#markers .player:visible").count() === 2, `pierde marcadores ${why}`);
    await p.tab("players");
    check(await p.page.locator("#players-body .row-link", { hasText: "Ana" }).isVisible(), `pierde jugadores ${why}`);
    await p.tab("map");
    return all;
  };
  await part("R4 fallos y recuperación", async check => {
    let badState, badMap, name = "Ana";
    const p = await panel({ [state]: () => badState || photo(name), [map]: () => badMap || points(name) });
    await showMap(p);
    badState = DOWN;
    badMap = fail(503);
    await p.advance(5200);
    await refresh(p);
    const first = await warned(p, check, "sin red y con un 503");
    check(first.every(t => /hace [45] s/.test(t)), "la antigüedad no es la de la última lectura buena: " + first.join(" | "));
    await p.advance(3300);
    const later = await warnings(p);
    check(later.every((t, i) => t !== first[i] && /hace [789] s/.test(t)), "el aviso no avanza solo: " + later.join(" | "));
    badState = badMap = null;
    name = "Ana Renovada";
    await refresh(p);
    check(await p.until(() => p.page.evaluate(() => ["state-error", "map-status"].every(id => document.getElementById(id).hidden))), "sigue avisando al recuperarse");
    check((await labels(p)).includes("Ana Renovada"), "al recuperarse, el mapa no enseña lo nuevo: " + await labels(p));
    await p.tab("players");
    check((await text(p, "#players-body")).includes("Ana Renovada"), "al recuperarse, Jugadores no enseña lo nuevo");
    await p.tab("map");
    await refresh(p);
    badState = fail(500);
    badMap = DOWN;
    await p.advance(55000);
    await warned(p, check, "con un 500 y sin red, a los 55 s");
    await p.tab("players");
    await p.advance(7000);
    const empty = await text(p, "#players-body");
    check(empty.includes("No se pudo cargar el directorio.") && !empty.includes("Ana"), "conserva el directorio más de 60 s");
    check(await p.page.locator("#markers .player").count() === 0, "conserva marcadores más de 60 s");
    await p.close();
  });

  await part("R4 sin respuesta", async check => {
    const p = await panel({ [state]: ({ n }) => n === 1 ? photo() : HANG, [map]: ({ n }) => n === 1 ? points() : HANG });
    await showMap(p);
    await p.advance(45000);
    await warned(p, check, "con las dos lecturas colgadas");
    await p.close();
  });

  await part("R4 sesión caducada", async check => {
    const p = await panel({ [state]: ({ n }) => n === 1 ? photo() : fail(401) });
    await wake(p);
    check(await p.until(() => p.page.url().endsWith("/login#sesion-caducada")), "el 401 no sale del panel");
    await p.close();
  });

  await part("R4 descarga interrumpida", async check => {
    const p = await panel();
    await p.page.evaluate(() => {
      const original = window.fetch;
      window.fetch = (url, opts) => url.endsWith("/state") ?
        new Response(new ReadableStream({ start(c) { c.error(new TypeError("red interrumpida")); } })) : original(url, opts);
    });
    await refresh(p);
    check((await text(p, "#players-body")).includes("Ana") && /hace/.test(await text(p, "#state-error")), "borra la foto al cortarse el cuerpo tras un 200");
    await p.close();
  });

  for (const status of [403, 404]) await part("R4 " + status, async check => {
    const p = await panel({ [state]: ({ n }) => n === 1 ? photo() : fail(status), [map]: ({ n }) => n === 1 ? points() : fail(status) });
    await showMap(p);
    await refresh(p);
    check(await p.page.locator("#markers .player").count() === 0 && !/hace/.test(await text(p, "#map-status")), "mantiene las posiciones");
    await p.tab("players");
    const list = await text(p, "#players-body");
    check(list.includes("No se pudo cargar el directorio.") && !list.includes("Ana"), "mantiene el directorio");
    await p.close();
  });

  await part("R4 cambio de servidor", async check => {
    const hold = deferred();
    const p = await panel({
      [state]: ({ n }) => n === 1 ? photo() : fail(502),
      [map]: ({ n }) => n === 1 ? points() : DOWN,
      [next + "state"]: ({ n }) => n === 1 ? hold.promise : photo("Vecina"), [next + "map"]: fail(503),
      [next + "cftools/info"]: {}, [next + "server-events"]: { events: [] },
    });
    await showMap(p);
    await refresh(p);
    check(/hace/.test(await text(p, "#state-error")) && /hace/.test(await text(p, "#map-status")), "faltan avisos antes de cambiar");
    await click(p, '[data-server="nexo-2"]');
    check(await p.until(() => p.count(next + "state") === 1), "no cambia de servidor");
    await p.frame();
    check(await p.page.locator("#markers .player").count() === 0 && !(await text(p, "#players-body")).includes("Ana"), "mezcla servidores con una petición en vuelo");
    check(await p.until(async () => !(await text(p, "#state-error")) && !/hace/.test(await text(p, "#map-status"))), "quedan avisos del anterior");
    hold.resolve(fail(500));
    await idle(p);
    await p.tab("players");
    check((await text(p, "#players-body")).includes("No se pudo cargar el directorio."), "reutiliza la foto del anterior");
    await refresh(p);
    check((await text(p, "#players-body")).includes("Vecina"), "no enseña a los jugadores del servidor nuevo cuando contesta");
    await p.close();
  });

  // R5. La posición es la de ahora si se sabe; si no, la del último evento, y se dice cuál es.
  async function card(p, steam) {
    const button = p.page.locator('#players-body [data-card="' + steam + '"]');
    await button.focus();
    await button.press("Enter");
    await p.page.waitForSelector("#detail[open] .profile-xy");
    return button;
  }
  async function closeCard(p, button, check) {
    await p.page.keyboard.press("Escape");
    check(await p.until(() => button.evaluate(node => node === document.activeElement)), "no devuelve el foco al cerrar la ficha");
  }
  const cardRoutes = Object.assign({}, ...[[BERTO, "Berto"], [CARLA, "Carla"], [CUARTO, XSS]].flatMap(([steam64, name]) => ["identity", "cftools"].map(route => {
    const body = copy(recorded[base + "players/" + ANA + "/" + route].body);
    return { [base + "players/" + steam64 + "/" + route]: Object.assign(body, { steam64, name, dayz_name: name }) };
  })));
  await part("R5", async check => {
    const data = photo();
    const more = (steam64, name, live, event) => {
      const player = { ...copy(data.players[1]), uid: "uid-" + steam64, steam64, name, dayz_name: name, steam_name: name, live_position: live };
      player.last_event.position = event;
      data.players.push(player);
      return player;
    };
    delete more(CARLA, "Carla", null, [5555, 6666, 7]).live_position; // Un central antiguo no manda la clave.
    more(CUARTO, XSS, [7777, 8888, 9], [1200, 1300, 1]);
    const p = await panel({ ...cardRoutes, [state]: data });
    for (const [steam, position, old, live] of [[ANA, "6123, 8234, 117", "4319", true], [BERTO, "10734, 5240, 256", "—", false], [CARLA, "5555, 6666, 7", "—", false], [CUARTO, "7777, 8888, 9", "1200", true]]) {
      const cell = await text(p, `#players-body tr:has([data-card="${steam}"]) [data-label="Posición"]`);
      check(cell.includes(position) && !cell.includes(old), "orden o procedencia de las coordenadas: " + cell);
      const button = await card(p, steam);
      const section = await text(p, "#detail .profile-facts section:last-child"), [x, z, y] = position.split(", ").map(n => n.replace(/(?<=\d)(?=\d{3}$)/, "\\.?"));
      check(new RegExp((live ? "En vivo" : "último evento") + `.*X ${x}(?!\\d).*Z ${z}(?!\\d).*Altura · ${y} m`, "is").test(section) && live === /en vivo/i.test(section), "posición incorrecta en la ficha " + section);
      if (steam === CUARTO) check((await text(p, "#detail-title")).includes(XSS), "el nombre con HTML no se lee tal cual en la ficha: " + await text(p, "#detail-title"));
      await closeCard(p, button, check);
    }
    check((await text(p, "#players-body")).includes(XSS) && await p.page.evaluate(() => !("__xss" in window)), "el nombre con HTML no se lee tal cual, o se ha ejecutado");
    await p.close();
  });

  // R6. El marcador, su etiqueta y la lista dicen «En vivo» o de hace cuánto es la posición.
  await part("R6", async check => {
    const data = points();
    const more = (uid, steam64, name, age_seconds, x) => { const player = { ...data.players[1], uid, steam64, name, age_seconds, x, z: 9000 }; data.players.push(player); return player; };
    delete more("carla", CARLA, "Carla", 300, 3000).live; // Un central antiguo no manda la clave.
    more("cuarto", CUARTO, XSS, 3, 5000).live = true;
    more("eva", "76561190000000005", "Eva", 120, 13000);
    const p = await panel({ [map]: data });
    await showMap(p);
    for (const [id, name, age] of [["ana", "Ana"], ["berto", "Berto", "37 s"], ["carla", "Carla", "5 min"], ["cuarto", XSS], ["eva", "Eva", "2 min"]]) {
      const marker = p.page.locator('#markers [data-id="' + id + '"]');
      await marker.focus();
      const places = [await marker.getAttribute("aria-label"), await text(p, "#map-tip"), await text(p, '#map-player-list [data-marker="player:' + id + '"]')];
      check(places.every(s => s.includes(name) && (age ? s.includes("hace " + age) && !/En vivo/.test(s) : /En vivo/.test(s) && !/hace|Último registro/.test(s))), "marcador, etiqueta o lista de " + id + ": " + places.join(" | "));
    }
    check(!await p.page.locator('img[src="x"]').count(), "el nombre malicioso se ha usado como HTML en el mapa");
    check(!/última posición ADM/i.test(await text(p, "#tab-map")), "nota antigua de las capas");
    await p.close();
  });

  // R7. Un refresco no repinta lo que no está a la vista ni lo que no ha cambiado, y al abrirlo sale lo último.
  await part("R7", async check => {
    let version = "uno";
    const p = await panel({ [state]: () => {
      const data = photo("Ana " + version);
      data.groups[0].name = "Grupo " + version;
      return data;
    } });
    const observe = (...selectors) => p.page.evaluate(selectors => {
      window.changes = [];
      window.observer?.disconnect();
      window.observer = new MutationObserver(list => changes.push(...list.map(r => r.target.nodeName)));
      for (const s of selectors) observer.observe(document.querySelector(s), { childList: true, subtree: true, attributes: true, characterData: true });
    }, selectors);
    const quiet = () => p.page.evaluate(() => !changes.length);
    await p.tab("groups");
    await showMap(p);
    await p.advance(300);
    await observe("#players-body", "#groups-body", "#markers", "#map-player-list");
    await refresh(p);
    check(await quiet(), "reescribe las tablas o los marcadores con datos idénticos");
    version = "dos";
    await refresh(p);
    check(await quiet(), "reescribe las tablas ocultas al cambiar /state");
    await p.tab("groups");
    check((await text(p, "#groups-body")).includes("Grupo dos"), "abre Grupos desactualizado");
    await observe("#groups-body", "#players-body");
    await refresh(p);
    check(await quiet(), "reescribe Grupos sin cambios");
    version = "tres";
    await refresh(p);
    check((await text(p, "#groups-body")).includes("Grupo tres") && !(await text(p, "#players-body")).includes("Ana tres"), "no aísla Grupos de Jugadores");
    await p.tab("players");
    check((await text(p, "#players-body")).includes("Ana tres"), "abre Jugadores desactualizado");
    await observe("#groups-body", "#players-body");
    await refresh(p);
    check(await quiet(), "reescribe Jugadores sin cambios");
    version = "cuatro";
    await refresh(p);
    check((await text(p, "#players-body")).includes("Ana cuatro"), "con Jugadores a la vista no sale lo último");
    await p.close();
  });

  await part("R7 muchos jugadores", async check => {
    let version = "uno";
    const many = () => {
      const data = photo("Ana " + version), [, berto] = data.players;
      data.players = Array.from({ length: 1000 }, (_, n) => ({ ...berto, uid: "p" + n, steam64: String(76561190000001000 + n * 16), name: `Persona ${n} ${version}`, dayz_name: null }));
      return data;
    };
    const p = await panel({ [state]: many });
    const rows = () => p.page.locator("#players-body tr[data-player]").count();
    await p.page.evaluate(() => {
      window.built = 0;
      const link = playerLink;
      playerLink = (...args) => { built++; return link(...args); };
    });
    const built = () => p.page.evaluate(() => { const n = built; built = 0; return n; });
    check(await rows() === 60, "no empieza con 60 filas: " + await rows());
    version = "dos";
    await refresh(p);
    const once = await built();
    check(once >= 60 && once <= 120, "un refresco construye filas que no se ven: " + once);
    check((await text(p, "#players-body")).includes("Persona 59 dos"), "con muchos jugadores no sale lo último");
    // Al bajar, las filas nuevas salen con los datos de ahora, y un refresco no las quita.
    await p.page.locator("#players-body tr[data-player]").last().evaluate(row => row.scrollIntoView());
    check(await p.until(async () => await rows() === 260), "al bajar no salen más filas: " + await rows());
    check((await text(p, "#players-body")).includes("Persona 259 dos"), "las filas nuevas salen con datos viejos");
    version = "tres";
    await refresh(p);
    check(await rows() >= 260 && (await text(p, "#players-body")).includes("Persona 259 tres"), "el refresco quita filas ya desplegadas: " + await rows());
    await p.page.fill("#search", "persona 7 tres");
    check(await p.until(async () => await rows() === 1), "el buscador no filtra entre muchos: " + await rows());
    await p.close();
  });

  await part("R7 muchos en el mapa", async check => {
    let round = 0;
    const many = () => {
      const data = points(), [ana, berto] = data.players;
      data.players = Array.from({ length: 600 }, (_, n) => ({ ...berto, uid: "p" + n, steam64: String(76561190000001000 + n * 16), name: "Persona " + n, age_seconds: 7200 }));
      data.players.push({ ...ana, x: 6123 + round * 40 });
      return data;
    };
    const p = await panel({ [map]: many });
    await showMap(p);
    const listed = p.page.locator("#map-player-list li"), last = listed.last();
    // La lista se dibuja según se baja; en el mapa están todos desde el principio.
    while (await listed.count() < 601) {
      const before = await listed.count();
      await last.scrollIntoViewIfNeeded();
      if (!await p.until(async () => await listed.count() > before)) break;
    }
    check(await listed.count() === 601 && await p.page.locator("#markers .player").count() === 601, "no salen todos en el mapa y en su lista: " + await listed.count());
    await p.page.evaluate(() => {
      window.touched = new Set();
      const seen = (target) => touched.add((target.nodeType === 1 ? target : target.parentElement).closest("[data-marker]")?.dataset.marker);
      window.observer = new MutationObserver(list => { for (const r of list) seen(r.target); });
      for (const s of ["#markers", "#map-player-list"]) observer.observe(document.querySelector(s), { childList: true, subtree: true, attributes: true, characterData: true });
    });
    round = 1;
    await refresh(p);
    const touched = await p.page.evaluate(() => [...window.touched].filter(Boolean));
    check(touched.length === 1 && touched[0] === "player:ana", "si solo se mueve una persona, reescribe a " + touched.length);
    check((await text(p, '#map-player-list [data-marker="player:ana"]')).includes("6163, 8234"), "la que se mueve sale con la posición de antes");
    // La última de la lista está muy abajo: al llegar a ella se ve entera y se puede pulsar.
    const name = await last.locator(".map-player-name").textContent();
    await last.scrollIntoViewIfNeeded();
    await last.locator(".map-player").click();
    check(await p.until(async () => (await text(p, "#event-context")).includes(name)), "no se puede localizar a la última de la lista: " + name);
    check(await last.locator('.map-player[aria-current="true"]').count() === 1, "la elegida no queda marcada");
    await refresh(p);
    check(await last.locator('.map-player[aria-current="true"]').count() === 1, "el refresco desmarca a la elegida");
    await p.close();
  });

  await part("R7 textos", async check => {
    let round = 0;
    const p = await panel({
      [state]: () => {
        const data = photo();
        data.health.server_time = `2026-07-14T10:0${round}:00Z`;
        Object.assign(data.health.server, { status: "online", fps_avg: 900 + round, age_s: 2 + round });
        return data;
      },
      [map]: () => { const data = points(); data.players[0].x += round * 40; return data; } });
    await showMap(p);
    await refresh(p);
    await p.page.evaluate(() => {
      window.replaced = new Set();
      new MutationObserver(list => { for (const { target } of list) replaced.add(target.id || target.className || target.nodeName); }).observe(document.body, { childList: true, subtree: true });
    });
    const texts = () => p.page.evaluate(() => ["#clock", "#server-list .snapshot-age", "#map-player-list .map-player-meta"].map(s => document.querySelector(s).textContent));
    const before = await texts();
    round = 1;
    await refresh(p);
    await p.advance(3000);
    const after = await texts(), same = after.filter((t, i) => t === before[i]);
    check(!same.length, "no cambia la hora, la antigüedad o la posición: " + same.join(" | "));
    const replaced = await p.page.evaluate(() => [...window.replaced]);
    check(!replaced.length, "cambia un texto quitando el nodo y poniendo otro, o rehace algo que no se ve: " + replaced.join(", "));
    // La salud y las cifras de Jugadores no se tocan sin verlas; al abrirlas salen con lo último, y ahí sí siguen al día.
    const health = () => text(p, "#health");
    await click(p, "#open-health");
    check((await health()).includes("901"), "la salud del servidor se abre con lo de antes: " + await health());
    round = 2;
    await refresh(p);
    check((await health()).includes("902"), "con la salud del servidor abierta no llega lo nuevo: " + await health());
    await p.page.keyboard.press("Escape");
    round = 3;
    await refresh(p);
    await p.tab("players");
    check((await text(p, "#performance")).includes("903"), "Jugadores se abre con los FPS de antes: " + await text(p, "#performance"));
    round = 4;
    await refresh(p);
    check((await text(p, "#performance")).includes("904"), "con Jugadores a la vista no llegan los FPS nuevos: " + await text(p, "#performance"));
    await p.close();
  });

  await part("Versiones anteriores y permisos", async check => {
    const p = await panel({ [state]: recorded[state].body, [map]: recorded[map].body });
    check((await text(p, "#players-body")).includes("4319, 4915, 267"), "pierde la posición sin live_position");
    const button = await card(p, ANA);
    check((await text(p, "#detail")).includes("Posición del último evento"), "falta el origen de la posición antigua");
    await closeCard(p, button, check);
    await showMap(p);
    check(!/En vivo/.test(await text(p, "#map-player-list")), "deduce live sin esa clave");
    await p.close();
    const data = photo(XSS);
    for (const player of data.players) { delete player.live_position; delete player.last_event.position; }
    const limited = await panel({ [state]: data }, { perms: ["players.view"] });
    await refresh(limited);
    check(!limited.count(map) && !await limited.page.locator("#nav-map").count(), "mapa sin permiso");
    check(!(await limited.page.locator("#players-body img").count()) && (await text(limited, "#players-body")).includes("<img"), "nombre sin escapar");
    await limited.close();
  });

  await part("Panel local", async check => {
    let bad = false;
    const p = await panel({
      [servers]: fail(404), [localState]: () => bad ? DOWN : photo(), [localMap]: () => bad ? fail(500) : points(),
      "GET /api/server-events": { events: [] },
      ["GET /api/players/" + ANA + "/card"]: { steam64: ANA, name: "Ana", actions: [], online: true },
    });
    check((await text(p, "#players-body")).includes("6123, 8234, 117"), "falta la posición local");
    const button = await card(p, ANA);
    check(/En vivo.*X 6123.*Z 8234/s.test(await text(p, "#detail")), "ficha local sin posición en vivo");
    await closeCard(p, button, check);
    await showMap(p);
    bad = true;
    await refresh(p);
    check(p.count(localState) === 2 && p.count(localMap) === 2 && p.count(servers) === 1, "sondeo local incorrecto");
    check(/hace/.test(await text(p, "#state-error")) && /hace/.test(await text(p, "#map-status")) && /En vivo/.test(await text(p, "#map-player-list")), "no conserva el mapa o el directorio local");
    await p.close();
  });

  for (const width of [1440, 390, 360]) await part("Presentación " + width, async check => {
    let bad = false;
    const mobile = width < 500;
    const p = await panel({ ...cardRoutes, [state]: () => bad ? DOWN : photo(), [map]: () => bad ? fail(503) : points() },
      { width, height: mobile ? 844 : 1000, touch: mobile });
    const shot = async label => {
      // En un móvil, innerWidth crece con la página: el ancho de la pantalla lo da clientWidth.
      check(await p.page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), "desborda " + label);
      if (width !== 360) await p.shot(width + "-" + label);
    };
    const scroll = selector => p.page.locator(selector).evaluate(node => node.scrollIntoView({ block: "center" }));
    if (mobile) await scroll("#players-body");
    await shot("jugadores");
    for (const steam of [ANA, BERTO]) {
      const button = await card(p, steam);
      await shot(steam === ANA ? "ficha-vivo" : "ficha-evento");
      await closeCard(p, button, check);
    }
    await showMap(p);
    if (mobile) await scroll("#map-stage");
    for (const id of ["ana", "berto"]) {
      await p.page.locator('#markers [data-id="' + id + '"]').evaluate(node => node.focus({ preventScroll: true }));
      await shot("mapa-" + id);
    }
    await p.page.keyboard.press("Escape");
    if (mobile) {
      await scroll("#map-player-list");
      check(await p.page.locator("#map-player-list").evaluate(list => list.clientHeight >= list.firstElementChild.offsetHeight &&
        [...list.querySelectorAll(".map-player-meta")].every(meta => meta.scrollWidth <= meta.clientWidth)), "lista lateral oculta o cortada");
      await shot("lateral");
    }
    bad = true;
    await p.advance(6500);
    await refresh(p);
    if (mobile) await scroll("#map-stage");
    await shot("mapa-aviso");
    await p.tab("players");
    await shot("jugadores-aviso");
    await click(p, 'input[name="theme"][value="light"]');
    await shot("jugadores-claro");
    await p.close();
  });
});
