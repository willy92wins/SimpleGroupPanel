// Móvil a 360, 390 y 430 px, tableta y escritorio: M1 a M4 y M7 del contrato. El mapa con el dedo (M5 y M6) está en mapa.cjs, y que vaya suave (M8), en mapa_peso.cjs.
"use strict";
const fs = require("node:fs"), path = require("node:path");
const { bench, ANA, BERTO } = require("./banco.cjs");

const views = ["social", "players", "groups", "map", "events", "ranking", "tasks", "incidents", "bans",
  "lists", "chat", "chatty", "sessions", "audit", "access"];
const quick = ["players", "map", "incidents", "chat"];
const task = {
  id: 7, column: "pendiente", title: "Revisar el reinicio", body: "Confirmar la hora con el equipo.",
  position: 1, label: "config", created_at: 1797890200, created_by: { name: "Ana" },
  comment_count: 0, attachment_count: 0, attachments: [], assignee: null,
};
const viewport = (width) => ({ width, height: 844, touch: true });
const bar = "#mobile-nav", sheet = "#mobile-sections", more = "#mobile-more";
const ids = (page, selector) => page.locator(selector + " [data-view]").evaluateAll(nodes => nodes.map(n => n.dataset.view));
const focused = (page, selector) => page.evaluate(s => document.activeElement.matches(s), selector);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function fixtures(recorded) {
  const base = "/api/servers/nexo-1/";
  return {
    ["GET " + base + "tasks"]: { ...recorded["GET " + base + "tasks"].body, tasks: [task] },
    ["GET " + base + "tasks/7"]: { task, comments: [] },
    "GET /api/chatty/channels": { enabled: true, channels: [{ id: 1, login: "nexo", display_name: "Nexo", status: {
      mode: "helix", live: true, present: 2, viewer_count: 7, last_event_at: 1797890200,
    } }] },
    "GET /api/chatty/accounts": { accounts: [] },
    "GET /api/chatty/present": { total: 2, viewers: ["ana", "berto"].map(login => ({ login, channel_id: 1, since: 1797890100, last_seen: 1797890200 })) },
    "GET /api/chatty/events": { events: Array.from({ length: 10 }, (_, i) => ({
      at: 1797890200 - i * 60, kind: "message", channel: { login: "nexo" }, user: { login: "ana" }, text: "Mensaje " + (i + 1),
    })) },
    "GET /api/chatty/matches": { matches: [{ id: 1, incident_id: 11, server_id: "nexo-1", player_name: "Dev",
      steam64: ANA, viewer_login: "ana", channel: "nexo", name_source: "dayz", last_at: 1797890200 }] },
    "GET /api/me/sessions": recorded["GET /api/sessions?active=1&limit=51"].body,
    "GET /api/tasks/mentions": { unread: 2, items: [] },
    "GET /api/social/feed": { posts: Array.from({ length: 8 }, (_, i) => ({
      id: i + 1, created_at: 1797890200 - i * 120, author: { display_name: "Ana", handle: "ana", steam64: ANA },
      body: ["¿Alguien cerca de la costa?", "Vuelvo al servidor esta noche.", "Nos vemos en Chernarus."][i % 3],
      like_count: i, media: [], can_moderate: true,
    })), next_cursor: null },
    "GET /api/social/alerts": { unread: 3, items: [] },
    "GET /api/social/alerts/count": { unread: 3 },
    "GET /api/chat/unread": ({ n }) => ({ mentions: n === 1 ? 4 : 0, unread: { admins: n === 1 ? 4 : 0, nexobot: 0 } }),
    "GET /api/chat/messages": ({ url, recorded }) => ({ ...recorded,
      messages: url.searchParams.has("after") ? [] : [
        { id: 1, at: 1797890200, author: { id: ANA, name: "Ana" }, text: "¿Quién revisa el reinicio de esta noche?" },
        { id: 2, at: 1797890380, author: { id: BERTO, name: "Berto" }, text: "Puedo estar a las 22:00." },
      ],
    }),
  };
}

// Todo lo que se ve: nada se sale ni se corta a lo ancho, los textos se leen y lo que se pulsa cabe bajo un dedo.
// Una casilla comparte área con su etiqueta. A un enlace dentro de un texto y a un marcador del mapa les bastan 24 px.
// Con words: false no mira si los textos caben, solo que no ensanchen nada.
function inspect(words) {
  const faults = new Set(), elements = document.querySelectorAll("body *"), range = document.createRange();
  const visible = node => node.checkVisibility({ visibilityProperty: true }) && node.getClientRects().length;
  const name = el => el.id || el.className || el.outerHTML.slice(0, 60);
  // innerWidth no vale aquí: en un móvil crece con la página.
  const width = document.documentElement.clientWidth, widths = [document.documentElement, ...document.querySelectorAll(".view:not([hidden]), dialog[open], .table-wrap:has(.reflow)")];
  for (const root of widths) {
    if (root.scrollWidth > root.clientWidth + 1) faults.add("ancho " + name(root) + " " + root.scrollWidth + "/" + root.clientWidth);
  }
  for (const el of elements) {
    if (!(el instanceof HTMLElement) || el.closest(".sr-only, .skip:not(:focus), .reflow thead") || !visible(el)) continue;
    const rect = el.getBoundingClientRect(), style = getComputedStyle(el);
    if (!rect.width || !rect.height || style.clipPath === "inset(50%)") continue;
    const font = parseFloat(style.fontSize), texts = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim());
    if (font < 12 && texts.length) faults.add(name(el) + " texto " + font);
    for (const where of ["::before", "::after"]) {
      const { content, fontSize } = getComputedStyle(el, where);
      if (/^"[^"]/.test(content) && parseFloat(fontSize) < 12) faults.add(name(el) + " texto de " + where + " " + parseFloat(fontSize));
    }
    if (words && texts.length && el.closest(".view")) {
      const boxes = texts.map(n => { range.selectNodeContents(n); return range.getBoundingClientRect(); });
      if (boxes.some(r => r.width && r.height && (r.left < -1 || r.right > width + 1))) faults.add(name(el) + " texto fuera de pantalla");
      else if (/hidden|clip/.test(style.overflowX) && el.scrollWidth > el.clientWidth + 1) faults.add(name(el) + " texto cortado " + el.scrollWidth + "/" + el.clientWidth);
    }
    if (el.matches("input:not([type=checkbox],[type=radio],[type=range],[type=file]), textarea, select, [contenteditable=true]") && font < 16)
      faults.add(name(el) + " campo " + font);
    if (!el.matches("button, a[href], input, select, textarea, summary, [role=button], [role=option], [role=tab], [role=link], [role=switch], label:has(input:is([type=radio],[type=checkbox]))")) continue;
    const target = el.matches("input[type=checkbox], input[type=radio]") ? el.closest("label") || el : el;
    const r = target.getBoundingClientRect();
    const small = el.matches(".marker") || (el.matches("a[href], .row-link") && el.closest("td, p, .event-summary, .chat-row, .task-comment"));
    if (Math.min(r.width, r.height) < (small ? 24 : 40) - .01) faults.add(name(target) + " " + Math.round(r.width) + "×" + Math.round(r.height));
    if ((r.left < -1 || r.right > width + 1) && !el.closest(".table-wrap, .detail-tabs, #map-stage")) faults.add(name(el) + " fuera de pantalla");
  }
  return [...faults];
}
async function audit(page, check, label, words = true) {
  const errors = await page.evaluate(inspect, words);
  check(!errors.length, label + " · " + errors.join(", "));
}

async function settle(page, id) {
  const ready = {
    players: "#players-body .row-link", groups: "#groups-body .row-link", incidents: "#incidents-body tr[data-incident]",
    events: "#events-body tr", social: "#social-list .social-post", tasks: "#task-open-7", chat: "#chat-archive .chat-row",
    chatty: "#chatty-feed-body time", audit: "#audit-body time", access: "#access-body tr", sessions: "#sessions-list tr",
    lists: "#entry-lists .entry-body > *", map: "#event-list li", bans: "#cf-ban-body tr", ranking: "#ranking-stat option",
  };
  await page.locator(ready[id]).first().waitFor({ state: "attached" });
  // Tampoco puede estar cargando nada de dentro: el historial de Grupos se pide aparte.
  if (id !== "chat") await page.waitForFunction(id => !document.querySelector(`#tab-${id}[aria-busy="true"], #tab-${id} [aria-busy="true"]`), id);
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

async function go(page, id, check) {
  const direct = (await ids(page, bar)).includes(id);
  if (!direct) await page.tap(more);
  await page.tap((direct ? bar : sheet) + ' [data-view="' + id + '"]');
  await settle(page, id);
  check(!await page.isVisible(sheet) && await page.isVisible("#tab-" + id), "tocar " + id + " no abre su sección o deja la hoja abierta");
  const active = page.locator(bar + ' [aria-current="page"]');
  check(await active.count() === 1 && await active.getAttribute(direct ? "data-view" : "id") === (direct ? id : "mobile-more"), "al abrir " + id + ", la barra no la marca como actual (aria-current)");
  check(await focused(page, "#tab-" + id + " h1") && await page.evaluate(() => scrollY === 0), "al abrir " + id + ", el foco no va a su título o la página no empieza arriba");
}

// M1. La cabecera es corta y dentro de ella se leen el servidor elegido y su estado, y están a mano buscar, incidencias y menciones.
async function header(page, check, id) {
  const at = await page.evaluate((id) => {
    const top = document.querySelector(".topbar").getBoundingClientRect(), range = document.createRange(), pen = document.createElement("canvas").getContext("2d");
    const inside = (r) => r.width > 0 && r.height > 0 && r.top >= 0 && r.left >= 0 && r.bottom <= top.bottom && r.right <= document.documentElement.clientWidth;
    const select = document.querySelector("#server-select"), style = getComputedStyle(select), name = select.selectedOptions[0].textContent.trim();
    const status = document.querySelector("#server-current .server-status"), words = document.createTreeWalker(status, NodeFilter.SHOW_TEXT);
    pen.font = style.font;
    let read = "";
    while (words.nextNode()) {
      const node = words.currentNode;
      range.selectNodeContents(node);
      if (!node.parentElement.closest(".sr-only") && node.parentElement.checkVisibility({ visibilityProperty: true }) && inside(range.getBoundingClientRect())) read += node.data;
    }
    return {
      y: top.y, height: top.height, title: document.querySelector(`#tab-${id} h1`).getBoundingClientRect().top,
      name: pen.measureText(name).width <= select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) + 1, read,
      out: ["#server-select", "#server-current .server-status", "#search-toggle", "#open-incidents", "#open-mentions"].filter((s) => {
        const el = document.querySelector(s);
        return !el?.checkVisibility({ visibilityProperty: true }) || !inside(el.getBoundingClientRect());
      }),
    };
  }, id);
  check(at.y === 0 && at.height <= 64 && at.title >= at.height && at.title < 90, `${id}: la cabecera va de ${at.y} a ${at.y + at.height} y el título empieza en ${at.title}`);
  check(!at.out.length, `${id}: no se ve en la cabecera ${at.out.join(", ")}`);
  check(at.name && /en línea/i.test(at.read), `${id}: en la cabecera no se leen enteros el servidor y su estado («${at.read}»)`);
}
// M1 y M2. Al final de la sección se lee todo por encima de la barra, y arriba sigue habiendo como mucho 64 px fijos.
async function ending(page, check, id) {
  const at = await page.evaluate((id) => {
    scrollTo(0, document.documentElement.scrollHeight);
    const nav = document.getElementById("mobile-nav").getBoundingClientRect(), view = document.getElementById("tab-" + id);
    let fixed = 0, low = view.getBoundingClientRect().bottom, last = id;
    for (const el of document.querySelectorAll("body *")) {
      if (!el.getClientRects().length || !/fixed|sticky/.test(getComputedStyle(el).position)) continue;
      const r = el.getBoundingClientRect();
      if (r.top <= .5 && r.width > 1 && r.height > 1 && r.height <= innerHeight / 2) fixed = Math.max(fixed, r.bottom);
    }
    // Lo que se sale de una caja con su propio desplazamiento no cuenta: se ve al moverla.
    const hidden = (el) => {
      const r = el.getBoundingClientRect();
      for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
        const style = getComputedStyle(box), b = box.getBoundingClientRect();
        if (style.overflowY !== "visible" && (r.bottom > b.bottom + 1 || r.top < b.top - 1)) return true;
      }
      return false;
    };
    for (const el of view.querySelectorAll("*")) {
      const r = el.getBoundingClientRect();
      if (r.bottom <= low || r.width < 1 || r.height < 1 || el.closest(".sr-only") || !el.checkVisibility({ visibilityProperty: true })) continue;
      if (!el.matches("button, a[href], input, select, textarea, label, summary, img, canvas, table") && ![...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim())) continue;
      if (!hidden(el)) { low = r.bottom; last = el.id || el.className || el.tagName; }
    }
    return { bar: nav.bottom === innerHeight, top: nav.top, low, last, fixed };
  }, id);
  check(at.bar && at.low <= at.top + 1, `${id}: al final, «${at.last}» acaba en ${Math.round(at.low)} y la barra empieza en ${Math.round(at.top)}${at.bar ? "" : ", sin llegar al borde de abajo"}`);
  check(at.fixed <= 64, `${id}: al bajar, lo fijo de arriba ocupa ${at.fixed} px`);
}

async function dialogs(p, width, check) {
  const { page } = p;
  async function popup(trigger, dialog, ready, shot) {
    const source = page.locator(trigger).first();
    await source.tap();
    await page.waitForSelector(dialog + "[open]");
    if (ready) await page.locator(ready).first().waitFor({ state: "visible" });
    await audit(page, check, dialog + " desde " + trigger);
    if (shot && width === 390) await p.shot(shot);
    await page.keyboard.press("Escape");
    await page.waitForSelector(dialog, { state: "hidden" });
    check(await p.until(() => source.evaluate(el => el === document.activeElement)), "al cerrar " + dialog + ", el foco no vuelve a " + trigger);
  }
  await go(page, "players", check);
  await popup("#players-body .row-link", "#detail", "#detail-overview .profile-name", "390-ficha");
  await go(page, "groups", check);
  await popup("#groups-body .row-link", "#detail", "#detail-title");
  await go(page, "incidents", check);
  await popup("#incidents-body [data-focus^='incident:']", "#incident-detail", "#incident-facts dt");
  await go(page, "chatty", check);
  await popup("#chatty-matches-body [data-match-incident]", "#incident-detail", "#incident-facts dt");
  await go(page, "tasks", check);
  await popup("#task-open-7", "#task-detail", "#task-comments > *");
  await popup("#task-new", "#task-editor", "#task-description");
  await page.tap(more);
  const before = p.count("GET /api/servers/nexo-1/state");
  await page.tap(sheet + " #refresh");
  // El panel ya los pide solo cada 15 s: con más margen, valdría esa petición por la del botón.
  check(await p.until(() => p.count("GET /api/servers/nexo-1/state") > before, 2000), "Actualizar no vuelve a pedir los datos");
  await popup("#open-health", "#health-dialog", "#health");
  await popup("#my-sessions", "#my-sessions-dialog", "#mine-list tr, #mine-list .empty");
  await page.keyboard.press("Escape");
  await page.click("#search-toggle");
  await page.fill("#global-search", "Dev");
  check(!await page.isVisible(bar), "la barra sigue a la vista mientras se escribe en la búsqueda");
  await page.waitForSelector("#search-results [role=option]");
  await audit(page, check, "búsqueda");
  await page.click("#search-close");
  check(await focused(page, "#search-toggle"), "al cerrar la búsqueda, el foco no vuelve a su botón");
  await popup("#open-mentions", "#task-mentions", "#task-mentions-title");
}

async function matrix(p, width, check) {
  const { page } = p;
  await page.waitForSelector("#players-body .row-link");
  await page.waitForSelector("#mobile-nav [data-view=chat] .count");
  await page.waitForFunction(() => document.getElementById("header-mentions-count").textContent === "5");
  check(same(await ids(page, bar), quick), "con todos los permisos, la barra no lleva Jugadores, Mapa, Incidencias y Chat");
  check(await page.innerText("#header-mentions-count") === "5" && (await page.innerText("#header-incidents-count")).startsWith("2"), "la cabecera no cuenta 5 menciones y 2 incidencias");
  await page.focus(more);
  await page.keyboard.press("Enter");
  check(await page.evaluate(() => document.querySelector("#mobile-sections").matches(":modal") && document.activeElement.closest("dialog")?.id === "mobile-sections"), "la hoja «Más» no es modal o no recibe el foco");
  check(same(await ids(page, sheet), views), "la hoja no trae todas las secciones, en su orden");
  check(await page.evaluate(() => {
    const ids = [...document.querySelectorAll("[id]")].map(node => node.id);
    return new Set(ids).size === ids.length;
  }), "hay identificadores repetidos en la página");
  check(await page.evaluate(() => [...document.querySelectorAll("#mobile-views button, #mobile-nav [data-view]")].every(button => {
    const tab = document.getElementById("nav-" + button.dataset.view);
    return tab.firstElementChild.isEqualNode(button.firstElementChild) && tab.textContent.trim() === button.textContent.trim();
  })), "algún botón del móvil no lleva el nombre, el icono y el contador de su pestaña");
  for (const selector of ["#my-sessions", "#open-health", "#refresh", "#logout"]) {
    check(await page.isVisible(sheet + " " + selector) && await page.isEnabled(sheet + " " + selector), selector + " no se ve en la hoja o está desactivado");
  }
  check(await page.locator(sheet + " .theme-switch label:visible").count() === 3, "en la hoja no se ven los tres temas");
  check(await page.locator(sheet).evaluate(d => d.scrollHeight <= d.clientHeight + 1), "la hoja no cabe entera");
  for (const [id, value] of Object.entries({ chat: 4, incidents: 2, tasks: 2, social: 3 })) {
    for (const where of quick.includes(id) ? [sheet, bar] : [sheet]) {
      const badge = page.locator(where + " [data-view=" + id + "] .count");
      check(await badge.isVisible() && await badge.innerText() === String(value), "en " + where + ", el contador de " + id + " no dice " + value);
    }
  }
  await audit(page, check, "hoja");
  if (width === 390) await p.shot("390-hoja");
  await page.keyboard.press("Shift+Tab");
  check(await focused(page, "#logout"), "con la hoja abierta, Mayús+Tab no va del primer botón al último");
  await page.keyboard.press("Escape");
  await page.waitForSelector(sheet, { state: "hidden" });
  check(await focused(page, more), "al cerrar la hoja con Escape, el foco no vuelve a «Más»");
  await page.click(more);
  await page.touchscreen.tap(10, 10);
  check(!await page.isVisible(sheet) && await focused(page, more), "tocar fuera no cierra la hoja o no devuelve el foco a «Más»");
  await page.click(more);
  await page.locator(sheet + " [data-view=groups]").press("Space");
  check(await focused(page, "#tab-groups h1"), "la barra espaciadora no elige la sección en la hoja");
  await page.tap("#server-toggle");
  await page.waitForSelector("#server-panel");
  check(await page.locator("#server-list .server-status").count() === 2 && await page.innerText("#server-count") === "2", "el desplegable de servidores no trae los dos, cada uno con su estado");
  await audit(page, check, "servidores");
  await page.keyboard.press("Escape");
  check(await focused(page, "#server-toggle") && !await page.isVisible("#server-panel"), "Escape no cierra los servidores o no devuelve el foco a su botón");
  await page.click(more);
  await page.click(sheet + " [data-view=audit]");
  check(await focused(page, "#tab-audit h1"), "pulsar con el ratón no elige la sección en la hoja");
  await page.click("#open-incidents");
  check(await focused(page, "#tab-incidents h1"), "el botón de incidencias de la cabecera no abre su sección");
  for (const id of views) {
    await go(page, id, check);
    await header(page, check, id);
    await audit(page, check, id);
    if (width === 390 || (width === 360 && ["players", "incidents"].includes(id))) await p.shot(width + "-" + id);
    if (id === "events") {
      await page.click("#events-filters summary");
      await audit(page, check, "filtros de eventos");
      await page.click("#events-filters summary");
    }
    if (id === "map") {
      await page.click("#map-side-tab-players");
      await audit(page, check, "jugadores del mapa");
    }
    if (id === "social") {
      const menu = page.locator(".social-menu").nth(4);
      await menu.evaluate(node => {
        const nav = document.getElementById("mobile-nav").getBoundingClientRect();
        scrollBy(0, node.getBoundingClientRect().bottom - nav.top + 52);
      });
      await menu.locator("summary").click();
      await page.waitForSelector(".social-menu[open] > div");
      check(await p.until(() => menu.evaluate(el => el.querySelector("div").getBoundingClientRect().bottom <=
        document.getElementById("mobile-nav").getBoundingClientRect().top)), "el menú de una publicación de Nexo queda debajo de la barra");
      await audit(page, check, "menú de Nexo");
      await page.keyboard.press("Escape");
    }
    if (id === "chatty") {
      await page.click("#chatty-feed-channel");
      await page.waitForSelector("#chatty-feed-options label");
      await audit(page, check, "selector de Chatty");
      check(await page.evaluate(() => {
        const options = document.getElementById("chatty-feed-options").getBoundingClientRect();
        return options.top >= document.querySelector(".topbar").getBoundingClientRect().bottom &&
          options.bottom <= document.getElementById("mobile-nav").getBoundingClientRect().top;
      }), "las opciones de canal de Chatty no caben entre la cabecera y la barra");
      await page.keyboard.press("Escape");
      await page.locator("#chatty-feed-body").evaluate(el => el.scrollIntoView({ block: "start" }));
      if (width === 390) await p.shot("390-chatty-lista");
    }
    if (id === "chat") {
      await page.fill("#chat-text", "Lo reviso yo.");
      check(!await page.isVisible(bar) && await page.evaluate(() => document.querySelector("#chat-text").getBoundingClientRect().bottom <= innerHeight), "al escribir en el chat, la barra no se quita o el campo no se ve");
      if (width === 390) await p.shot("390-chat-foco");
      await page.setViewportSize({ width, height: 465 });
      // El panel se ajusta con el aviso de que la ventana ha encogido, que puede llegar un poco después.
      check(!await page.isVisible(bar) && await p.until(() => page.evaluate(() => {
        const box = document.activeElement.getBoundingClientRect();
        return document.activeElement.id === "chat-text" && box.top >= 0 && box.bottom <= innerHeight;
      })), "con el teclado del móvil abierto, el campo del chat no se ve entero");
      await page.setViewportSize({ width, height: 844 });
      await page.keyboard.press("Tab");
      check(await page.isVisible(bar), "al dejar de escribir en el chat, la barra no vuelve");
    }
    await ending(page, check, id);
  }
  await dialogs(p, width, check);
  if (width === 390) {
    await page.tap(more);
    const scheme = () => page.evaluate(() => getComputedStyle(document.documentElement).colorScheme);
    await page.tap('.theme-switch label[title="Seguir el tema del sistema"]');
    for (const colorScheme of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme });
      check(await scheme() === colorScheme, `con el sistema en ${colorScheme}, seguirlo deja el panel en ` + await scheme());
    }
    await page.emulateMedia({ colorScheme: "light" });
    await page.tap('.theme-switch label[title="Oscuro"]');
    check(await scheme() === "dark", "el tema oscuro no manda sobre el del sistema");
    await page.emulateMedia({ colorScheme: null });
    await page.tap('.theme-switch label[title="Claro"]');
    check(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme === "light" && document.querySelector('.theme-switch input[value="light"]').checked), "tocar el tema Claro no lo pone");
    await p.shot("390-claro-hoja");
    await page.keyboard.press("Escape");
    for (const id of ["players", "incidents", "events", "chat"]) {
      await go(page, id, check);
      await p.shot("390-claro-" + id);
    }
    await page.tap(more);
    const [request] = await Promise.all([page.waitForRequest((r) => new URL(r.url()).pathname === "/logout"), page.tap(sheet + " #logout")]);
    check(request.method() === "POST", "Salir no cierra la sesión");
  }
}

// Nombres de jugador de 60 letras y de grupo de 24, sin un espacio, y uno que es HTML.
const LONG = "L".repeat(60), GROUP = "G".repeat(24), HTML = '<img src=x onerror="window.__xss=1">';
function longNames(recorded) {
  return {
    ...fixtures(recorded),
    "GET /api/servers/nexo-1/state": ({ recorded: state }) => {
      const group = state.groups[0];
      [LONG, HTML].forEach((name, i) => Object.assign(state.players[i], { name, dayz_name: name, steam_name: name, group_name: GROUP, group_id: group.id }));
      Object.assign(group, { name: GROUP, leader_name: LONG, member_count: 2, members_online: 1, members: [
        { steam64: ANA, name: LONG, join_uptime_ms: 167104, online: false }, { steam64: BERTO, name: HTML, join_uptime_ms: 167104, online: true },
      ] });
      return state;
    },
    "GET /api/servers/nexo-1/map": ({ recorded: map }) => {
      [map.players[0].name, map.players[1].name, map.flags[0].name] = [LONG, HTML, GROUP];
      return map;
    },
  };
}
async function names(open, recorded, width, check) {
  const denied = width === 390 ? ["incidents", "chat"] : [], perms = recorded["GET /api/me"].body.perms.filter((perm) => !["incidents.view", "chat.use"].includes(perm));
  const p = await open({ ...viewport(width), answers: longNames(recorded), perms: denied.length ? perms : undefined }), { page } = p;
  const allowed = views.filter((id) => !denied.includes(id)), told = (ok, text) => check(ok, width + " · " + text);
  try {
    await settle(page, "players");
    await page.tap(more);
    told(same(await ids(page, sheet), allowed) && same(await ids(page, bar), denied.length ? ["players", "map", "social", "groups"] : quick), "la barra o la hoja no llevan las secciones de esa cuenta");
    await page.keyboard.press("Escape");
    const read = await page.locator("#players-body [data-card]").allInnerTexts();
    told(read.includes(LONG) && read.includes(HTML), "los nombres no se leen tal cual: " + read.join(" | "));
    for (const id of allowed) {
      await go(page, id, told);
      await audit(page, told, "nombres largos en " + id);
      await ending(page, told, id);
    }
    told(await page.evaluate(() => window.__xss === undefined && !document.querySelector('img[src="x"]')), "se ha usado como HTML el nombre de un jugador");
  } finally { await p.close(); }
}

async function accounts(open, recorded, check) {
  let perms = ["players.view", "map.view"], absent = false;
  const answers = {
    "GET /api/me": ({ recorded }) => ({ ...recorded, owner: false, perms }),
    "GET /api/servers/nexo-1/state": ({ recorded }) => {
      if (!perms.includes("players.view")) return { me: {}, health: recorded.health };
      if (absent) recorded.health.groups.status = "absent";
      return recorded;
    },
  };
  const p = await open({ ...viewport(390), answers });
  const { page } = p;
  try {
    await settle(page, "players");
    check(same(await ids(page, bar), ["players", "map", "social", "groups"]), "sin chat ni incidencias, la barra no se completa con las dos secciones siguientes");
    await page.click(more);
    check(same(await ids(page, sheet), ["social", "players", "groups", "map", "events", "ranking"]), "la hoja no lleva solo las secciones de una cuenta que ve jugadores y mapa");
    await page.click(sheet + " [data-view=groups]");
    absent = true;
    await page.click(more);
    await page.click("#refresh");
    await page.waitForSelector("#nav-groups[hidden]", { state: "attached" });
    check(!await page.locator(sheet + " [data-view=groups]").count() && (await ids(page, bar))[3] === "events", "cuando el servidor deja de tener grupos, su sección no se va o su hueco no se llena");
    absent = false;
    await page.click("#refresh");
    await page.waitForSelector(sheet + " [data-view=groups]");
    check(!p.calls.some(c => /\/(chat|tasks|incidents|audit|sessions|users|bans-online)(\/|$)/.test(c.path)), "una cuenta que ve jugadores y mapa pide datos de otras secciones");
    // open() espera siempre #nav-players. Al recargar se vuelve a leer la identidad con los permisos nuevos.
    perms = [];
    const start = p.calls.length;
    await page.reload();
    await page.waitForSelector("#tab-social:not([hidden])");
    await page.tap(more);
    check(same(await ids(page, bar), ["social", "ranking"]) && same(await ids(page, sheet), ["social", "ranking"]), "una cuenta sin permisos no ve solo Nexo y Ranking");
    check(!await page.isVisible("#open-health") && !await page.isVisible("#open-incidents"), "una cuenta sin permisos ve la salud o las incidencias");
    await audit(page, check, "sin permisos");
    await page.tap(sheet + " [data-view=social]");
    check(await focused(page, "#tab-social h1"), "al abrir Nexo, el foco no va a su título");
    check(p.calls.slice(start).every(c => /^\/api\/(icons$|me$|servers$|servers\/nexo-1\/(state|cftools\/info)$|social\/|session\/touch$)/.test(c.path)), "una cuenta sin permisos pide datos que no puede ver");
  } finally { await p.close(); }

  // El nombre de un servidor no tiene tope. Aunque sea una sola palabra que no cabe, no ensancha ninguna sección.
  const long = "<b>Nombre</b>" + "ServidorLargo".repeat(12);
  const scope = await open({ ...viewport(360), answers: {
    ...fixtures(recorded),
    "GET /api/servers": ({ recorded }) => { recorded.servers[0].name = long; return recorded; },
    "GET /api/servers/_panel/tasks": recorded["GET /api/servers/nexo-1/tasks"].body,
  } });
  try {
    const { page } = scope;
    await settle(page, "players");
    for (const id of views) {
      await scope.tab(id);
      await settle(page, id);
      await audit(page, check, "servidor largo en " + id, false);
    }
    await page.tap("#server-toggle");
    await audit(page, check, "servidor largo");
    await page.keyboard.press("Escape");
    await page.selectOption("#server-select", "_panel");
    await page.waitForSelector("#tab-tasks:not([hidden])");
    await page.tap(more);
    check(same(await ids(page, sheet), ["social", "tasks", "sessions", "audit", "access"]), "con el Panel elegido, la hoja no lleva solo sus secciones");
    check(same(await ids(page, bar), ["social", "tasks", "sessions", "audit"]), "con el Panel elegido, la barra no lleva sus cuatro primeras secciones");
    await page.keyboard.press("Escape");
    await page.click("#server-toggle");
    await page.keyboard.press("Escape");
    check(!await page.isVisible("#server-panel") && await focused(page, "#server-toggle"), "con el Panel elegido, Escape no cierra los servidores o no devuelve el foco");
    await page.selectOption("#server-select", "nexo-1");
    check(same(await ids(page, bar), quick), "al volver a un servidor, la barra no recupera sus secciones");
  } finally { await scope.close(); }
}

async function orientations(p, check) {
  const { page } = p;
  await settle(page, "players");
  for (const [width, height] of [[768, 1024], [844, 390], [850, 1024]]) {
    await page.setViewportSize({ width, height });
    await page.waitForSelector(bar);
    await audit(page, check, width + " Jugadores");
    const top = await page.locator(".topbar").boundingBox(), bottom = await page.locator(bar).boundingBox();
    check(top.height + bottom.height <= height / 3, width + " · la cabecera y la barra se comen más de un tercio del alto");
    if (width !== 850) await p.shot(width === 844 ? "844-horizontal" : "768-tableta");
    if (width === 768) {
      for (const id of views) {
        await p.tab(id);
        await settle(page, id);
        await audit(page, check, width + " " + id);
      }
      await p.tab("players");
    }
    await page.click("#search-toggle");
    await page.waitForSelector("#search-dialog[open]");
    await page.keyboard.press("Escape");
    await page.click(more);
    await audit(page, check, width + " hoja");
    await page.keyboard.press("Escape");
  }
  await page.click(more);
  await page.setViewportSize({ width: 851, height: 900 });
  await page.waitForSelector(".tabs");
  check(!await page.isVisible(sheet) && !await page.isVisible(bar) && await page.isVisible(".topbar #refresh"), "al ensanchar la ventana, el panel no vuelve al escritorio");
}

// M7. A 1440 px nada se mueve sin querer: cada pieza está donde dice escritorio.json y mide lo mismo. Si el cambio es a propósito,
// node tests/navegador/movil.cjs M7 --actualiza lo vuelve a grabar, y el fichero va en la misma PR.
// Se mide con letras sin ancho: el de un texto cambia de un ordenador a otro con la fuente y el suavizado de Windows, y las cajas no.
async function desktop(p, check) {
  const { page } = p, file = path.join(__dirname, "escritorio.json"), now = {};
  await page.waitForSelector("#players-body .row-link");
  await page.waitForSelector("#server-bans-body tr");
  check(!await page.isVisible(bar) && !await page.isVisible(sheet), "la barra y la hoja del móvil se ven en escritorio");
  await page.evaluate(() => {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync('@font-face { font-family: "Sin ancho"; src: local("Arial"), local("Liberation Sans"); size-adjust: 0%; } *, ::before, ::after { font-family: "Sin ancho" !important; }');
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  });
  for (const id of views) {
    await p.tab(id);
    await settle(page, id);
    now[id] = await page.evaluate((id) => {
      const out = {}, times = {};
      const pieces = `.topbar, .topbar button, #server-select, .rail, .brand, .brand :is(svg, strong, small), .tabs button, .operator, .theme-switch, .statusline, #tab-${id} h1, #tab-${id} > .card`;
      for (const el of document.querySelectorAll(pieces)) {
        const name = el.id ? "#" + el.id : el.tagName.toLowerCase() + [...el.classList].map((c) => "." + c).join("");
        times[name] = (times[name] || 0) + 1;
        const { x, y, width, height } = el.getBoundingClientRect();
        out[times[name] > 1 ? `${name} (${times[name]})` : name] = [...[x, y, width, height].map((v) => Math.round(v * 10) / 10), parseFloat(getComputedStyle(el).fontSize)];
      }
      return out;
    }, id);
  }
  // Lo que está igual en todas las secciones se guarda una vez.
  const all = Object.fromEntries(Object.entries(now[views[0]]).filter(([name, box]) => views.every((id) => same(now[id][name], box))));
  if (process.argv.includes("--actualiza")) {
    const own = views.map((id) => [id, Object.fromEntries(Object.entries(now[id]).filter(([name]) => !all[name]))]);
    const block = (list) => "{\n" + Object.entries(list).map(([name, box]) => `    ${JSON.stringify(name)}: ${JSON.stringify(box)}`).join(",\n") + "\n  }";
    fs.writeFileSync(file, "{\n" + [["todas", all], ...own].map(([id, list]) => `  ${JSON.stringify(id)}: ${block(list)}`).join(",\n") + "\n}\n");
    return console.log("grabado " + file);
  }
  const saved = JSON.parse(fs.readFileSync(file, "utf8")), what = ["x", "y", "ancho", "alto", "letra"];
  for (const id of views) {
    const want = { ...saved.todas, ...saved[id] }, changes = [];
    for (const name of new Set([...Object.keys(want), ...Object.keys(now[id])])) {
      const before = want[name], after = now[id][name];
      if (!before || !after) changes.push(`${name} ${before ? "ya no está" : "es nuevo"}`);
      else for (let i = 0; i < 5; i++) if (Math.abs(before[i] - after[i]) > 1) changes.push(`${name}: ${what[i]} ${before[i]} → ${after[i]}`);
    }
    check(!changes.length, `${id}: ${changes.slice(0, 6).join("; ")}${changes.length > 6 ? ` y ${changes.length - 6} más` : ""}. Si es a propósito, vuelve a grabar escritorio.json`);
  }
}

bench("MÓVIL", async ({ open, part, recorded }) => {
  for (const width of [360, 390, 430]) {
    await part("M1 a M4 · " + width, async check => {
      const p = await open({ ...viewport(width), answers: fixtures(recorded) });
      try { await matrix(p, width, check); } finally { await p.close(); }
    });
  }
  await part("M2 · permisos y servidores", check => accounts(open, recorded, check));
  await part("M3 · tableta y horizontal", async check => {
    const p = await open({ ...viewport(768), answers: fixtures(recorded) });
    try { await orientations(p, check); } finally { await p.close(); }
  });
  await part("M4 · nombres largos", check => Promise.all([360, 390, 430].map(width => names(open, recorded, width, check))));
  await part("M7", async check => {
    const p = await open({ width: 1440, answers: fixtures(recorded) });
    try { await desktop(p, check); } finally { await p.close(); }
  });
});
