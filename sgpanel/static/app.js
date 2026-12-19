"use strict";

const POLL_MS = 15000;
const CF_POLL_MS = 60000;
const CHAT_POLL_MS = 3000;
const TASK_POLL_MS = 20000;
const SERVER_POLL_MS = 5000;
const $ = (selector) => document.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const state = { me: null, data: null, health: null, error: "", tab: "", filter: "", selected: null, bans: null, bansRcon: null, map: null };
let servers = [], server = null, receivedAt = 0;
// Ámbito exclusivo de Tareas. La lista y sus métricas solo contienen servidores reales.
const panelBoard = { id: "_panel", name: "Panel" };
function findServer(id, me = state.me) {
  if (id === panelBoard.id) return has("tasks.view", me) ? panelBoard : null;
  return servers.find((item) => item.id === id);
}
const serverStatuses = {
  online: "En línea", agent_down: "Agente sin conexión", server_down: "Servidor caído", unknown: "Sin datos",
};
// Cada serie se corta al perder dos ciclos de su fuente.
const fpsHistory = new Map();
function sampleFps(id, avg, period) {
  if (!Number.isFinite(avg) || avg < 0) {
    fpsHistory.delete(id);
    return;
  }
  const now = performance.now();
  const last = fpsHistory.get(id);
  const samples = last && now < last.expires ? last.samples : [];
  samples.push(avg);
  if (samples.length > 24) samples.shift();
  fpsHistory.set(id, { expires: now + 2 * period, samples });
}
function fpsTrend(id) {
  const entry = fpsHistory.get(id);
  if (!entry || performance.now() >= entry.expires) return "";
  const values = entry.samples;
  const low = Math.min(...values), high = Math.max(...values);
  const points = values.map((value, i) => {
    const x = values.length === 1 ? 61 : 3 + 58 * i / (values.length - 1);
    const y = high === low ? 10 : 17 - 14 * (value - low) / (high - low);
    return [x, y];
  });
  const label = values.length === 1 ? "Primera lectura" :
    `${values.length} lecturas · ${reading(low)} – ${reading(high)} FPS`;
  return `<span class="trend" title="${label}">
    <svg viewBox="0 0 64 20" fill="none" aria-hidden="true">
      <path d="M2 10H62" stroke="currentColor" stroke-dasharray="2 3" opacity=".35"/>
      <polyline points="${points.join(" ")}" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <circle cx="61" cy="${points.at(-1)[1]}" r="2.5" fill="currentColor"/>
    </svg>${reading(values.at(-1))} FPS<span class="sr-only"> · ${label}</span></span>`;
}
// El cliente portable solo sabe montar Chernarus (worlds_chernarusplus_data.pbo, gamemap.py:72).
function portableWorld() { return !server || !server.map || /^chernarus/i.test(server.map); }
function serverPath(resource, id = server?.id) {
  if (id === panelBoard.id && resource !== "tasks" && !resource.startsWith("tasks/")) {
    throw new Error("Selecciona un servidor para esta acción.");
  }
  return (id ? "/api/servers/" + encodeURIComponent(id) : "/api") + "/" + resource;
}
async function loadServers(me = state.me) {
  let data;
  try { data = await request("/api/servers"); }
  catch (error) {
    if (!state.me && error.status === 404) return; // Panel 1.x
    throw error;
  }
  if (!Array.isArray(data.servers) || !data.servers.length) throw new Error("No hay servidores disponibles.");
  servers = data.servers;
  receivedAt = performance.now();
  let id = server?.id;
  if (!id && me.perms.includes("map.view")) {
    const linked = eventLink()?.get("server");
    if (servers.some((s) => s.id === linked)) id = linked;
  }
  if (!id) {
    try { id = localStorage.getItem("sgp-server"); } catch { /* Almacenamiento deshabilitado. */ }
  }
  const selected = findServer(id, me);
  if (server && !selected) {
    // Un cambio de configuración invalida también las confirmaciones de órdenes abiertas.
    location.reload();
    throw new Error("El servidor seleccionado ya no está disponible.");
  }
  server = selected || servers[0];
  for (const s of servers) {
    if (s.status !== "online" || !me.perms.includes("players.view")) fpsHistory.delete(s.id);
    else if (Object.hasOwn(s, "fps")) sampleFps(s.id, s.fps?.avg, SERVER_POLL_MS);
  }
  renderServers(me);
  globalSearch.refresh();
}
let pollingServers = false;
async function pollServers() {
  if (pollingServers) return;
  pollingServers = true;
  try { await loadServers(); }
  catch (error) {
    renderServers();
    notice($("#server-note"), "No se pudo actualizar la lista de servidores. " + error.message);
  } finally { pollingServers = false; }
}
function renderServerAge() {
  renderGameClock();
  renderRankingAge();
  const elapsed = (performance.now() - receivedAt) / 1000;
  $$("#server-list .snapshot-age").forEach((node, i) => {
    const seconds = servers[i].age_seconds;
    node.textContent = seconds == null ? "Sin foto" : "Hace " + age(seconds + elapsed);
  });
}
function renderServers(me = state.me) {
  const select = $("#server-select");
  const options = servers.map((s) => `<option value="${esc(s.id)}">${esc(s.name || s.id)}</option>`).join("");
  put(select, has("tasks.view", me) ?
    `<optgroup label="Tareas generales"><option value="${panelBoard.id}">${panelBoard.name}</option></optgroup><optgroup label="Servidores">${options}</optgroup>` : options);
  select.value = server.id;
  $("#be-scope").hidden = server === panelBoard;
  $("#be-server").textContent = server === panelBoard ? "" : server.name || server.id;
  setCount("#server-count", servers.length);
  const status = (s) => `<span class="server-status ${esc(s.status)}">${esc(serverStatuses[s.status])}</span>`;
  const online = (n) => n == null ? "Sin recuento" : reading(n) + (n === 1 ? " jugador" : " jugadores");
  put($("#server-current"), server === panelBoard ? "Servidores" : status(server));
  put($("#server-list"), servers.map((s) => `
    <button class="server-row-button" data-server="${esc(s.id)}" data-focus="server:${esc(s.id)}" aria-current="${s.id === server.id}">
      <span class="server-name">${esc(s.name || s.id)}${s.id === server.id ? icon("check") : ""}</span>
      <span class="server-line">${status(s)}<span class="server-fps">${fpsTrend(s.id)}</span></span>
      <span class="server-meta"><span title="Jugadores en línea">${icon("users")}${online(s.counts?.online)}<span class="sr-only"> en línea</span></span>
        <span class="snapshot-age" title="Última foto · ${esc(dateTime(s.last_snapshot_at))}"></span></span>
    </button>`).join(""));
  renderServerAge();
  document.body.classList.toggle("no-snapshot", server.status === "unknown");
  renderServerNote();
}
function renderServerNote() {
  if (!server) return;
  const messages = {
    agent_down: "El agente no responde. Se muestra la última foto recibida.",
    server_down: "El servidor está detenido o ha dejado de enviar latidos.",
    unknown: "Todavía no se ha recibido la primera foto de este servidor.",
  };
  const message = messages[server.status];
  notice($("#server-note"), message && !["chat", "sessions", "audit", "tasks", "social"].includes(state.tab) ? (server.name || server.id) + " · " + message : "");
}
function selectServer(id, loadTasks = true) {
  const selected = findServer(id);
  if (!selected || server.id === id) return;
  globalSearch.close();
  const scopeChanged = server === panelBoard || selected === panelBoard;
  server = selected;
  try { localStorage.setItem("sgp-server", id); } catch { /* La selección sigue activa en esta página. */ }
  // Invalidar también las respuestas e imágenes que estén en vuelo, incluso entre mapas iguales.
  for (const name of ["self", "map", "incidents", "bans", "ranking", "tasks", "lists"]) {
    viewRequests[name]++;
    $("#tab-" + name).removeAttribute("aria-busy");
  }
  state.data = state.health = state.bans = state.bansRcon = state.selected = null;
  clearProfiles(document);
  resetServerViews();
  clearOwnPicker();
  put($("#self-updated"), "");
  put($("#self-mount"), "");
  if (scopeChanged) {
    const previousTab = state.tab;
    renderNavigation();
    switchTab(server === panelBoard ? "tasks" : state.tab, false);
    if (state.tab !== previousTab) window.scrollTo(0, 0);
  }
  if (server !== panelBoard) syncGroupsTab();
  state.error = state.filter = $("#search").value = "";
  notice($("#state-error"), "");
  notice($("#bans-status"), "");
  setCount("#guid-count", null);
  setCount("#ip-count", null);
  put($("#guid-body"), empty(5, "Cargando bans…"));
  put($("#ip-body"), empty(3, "Cargando bans…"));
  inbox.rows = [];
  inbox.counts = inbox.detail = null;
  put($("#incidents-body"), empty(8, "Cargando incidencias…"));
  put($("#incidents-list-note"), "");
  background.version++;
  background.bitmap?.close();
  background.bitmap = background.configured = activeTip = null;
  camera.size = 0;
  $("#map-coords").textContent = "X — · Z —";
  clearServerEvents();
  if (eventHistory) resetEventHistory();
  indexPlayers();
  eventsError = "";
  renderEventStatus();
  updateMap(null, null, false);
  renderServers();
  renderHealth();
  if (allowedView("players")) { renderPlayers(); renderGroups(); }
  renderIncidentCounts();
  if (loadTasks && state.tab === "tasks") loadView("tasks");
  refresh();
}
const views = [
  ["self", "Mi personaje", "user", "", "Cuenta"],
  ["social", "Nexo", "social", "", "Cuenta"],
  ["players", "Jugadores", "users", "players.view", "Servidor"],
  ["groups", "Grupos", "layers", "players.view", "Servidor"],
  ["map", "Mapa", "map", "map.view", "Servidor"],
  ["events", "Eventos", "log", "map.view", "Servidor"],
  ["ranking", "Ranking", "ranking", "", "Servidor"],
  ["tasks", "Tareas", "tasks", "tasks.view", "Servidor"],
  ["incidents", "Incidencias", "alert", "incidents.view", "Administración"],
  ["bans", "Bans", "ban", "players.ban", "Administración"],
  ["lists", "Whitelist y prioridad", "listCheck", "", "Administración"],
  ["chat", "Chat", "chat", "chat.use", "Administración"],
  ["chatty", "Chatty", "eye", "chatty.view", "Administración"],
  ["access", "Accesos", "key", "users.view", "Administración"],
  ["sessions", "Sesiones", "clock", "audit.view", "Administración"],
  ["audit", "Auditoría", "log", "audit.view", "Administración"],
];
const viewKeys = { self: "p", social: "n", players: "j", groups: "g", map: "m", events: "e", ranking: "r", tasks: "k", incidents: "i", bans: "b", lists: "w", chat: "c", chatty: "t", access: "a", sessions: "s", audit: "u" };
const centralViews = ["sessions", "audit", "access", "social"];
const has = (perm, me = state.me) => me?.perms.includes(perm) === true;
const isPassword = () => !state.me.steam64 && state.me.session.idle_minutes === 0;
function allowedView(name) {
  if (server === panelBoard && name !== "tasks" && !centralViews.includes(name)) return false;
  return permittedView(name);
}
function permittedView(name) {
  const view = views.find(([id]) => id === name);
  if (!state.me || !view) return false;
  if (name === "social") return !!server;
  if (name === "ranking") return !!server;
  if (name === "tasks") return !!server && has("tasks.view");
  if (name === "lists") return !!server && entryLists.some((list) => has(list.perm));
  if ((name === "chat" || name === "events" || name === "chatty") && !server) return false;
  if (name === "self") return !!state.me.steam64;
  if (name === "groups" && state.health?.groups?.status === "absent") return false;
  if (["access", "sessions"].includes(name) && isPassword()) return false;
  return has(view[3]);
}
function syncGroupsTab() {
  const tab = $("#nav-groups");
  if (!tab) return;
  const focused = document.activeElement === tab;
  tab.hidden = $('[data-shortcut="groups"]').hidden = !allowedView("groups");
  if (tab.hidden && state.tab === "groups") {
    switchTab("players", false);
    if (focused) $("#nav-players").focus();
  }
}
function accountAccess({ name, dayz_name, steam_name, avatar_url, alts, ...account }) {
  return JSON.stringify(account);
}
function renderAccountIdentity(me) {
  put($("#account-avatar"), steamAvatar(me.avatar_url));
  $("#account-name").textContent = me.name || (me.steam64 ? "Cuenta de Steam" : isPassword() ? "Administración local" : "Acceso de emergencia");
}
function configureAccount(me) {
  state.me = me;
  if (server) {
    document.body.classList.add("central");
    $(".brand small").textContent = "Central";
    $("#local-title").hidden = true;
    $("#server-picker").hidden = $("#server-toggle").hidden = $("#server-panel").hidden = false;
    $("#storage-column").hidden = $("#incident-sources").hidden = true;
    $("#player-tab-inventory").hidden = true;
    setupServerViews();
    setInterval(renderServerAge, 1000);
    setInterval(pollServers, SERVER_POLL_MS);
  }
  const localActions = ["reset", "dissolve_group", "remove_member", "order_reconciled", "incident_seen", "incident_close"];
  put($("#audit-action-list"), Object.entries(auditActions)
    .filter(([key]) => server ? !key.startsWith("inventory_") && !localActions.includes(key) :
      !key.startsWith("task_") && !key.startsWith("social_") && key !== "player_notes_update")
    .map(([key, label]) => `<option value="${esc(key)}">${esc(label)}</option>`).join(""));
  renderNavigation();
  // Preparar una sola vez las vistas disponibles al volver a un servidor real.
  if (permittedView("tasks")) taskBoard.startMentions();
  if (permittedView("chat")) setupChat();
  if (permittedView("events")) setupEventHistory();
  if (permittedView("chatty")) window.Chatty?.setup();
  $(".account").hidden = false;
  renderAccountIdentity(me);
  put($("#account-steam"), steamProfileLink(me.steam64, "account-steam"));
  $("#account-role").hidden = !me.owner;
  $("#account-role").textContent = "Dueño";
  $("#my-sessions").hidden = false;
  const initial = allowedView("social") && socialLink() ? "social" :
    server === panelBoard ? "tasks" :
    allowedView("events") && restoreEventLink() ? "events" :
    allowedView("players") ? "players" : $(".tab")?.dataset.tab;
  $("#startup-status").hidden = !!initial;
  if (initial) switchTab(initial, initial === "tasks");
  else $("#startup-status").textContent = "Tu cuenta no tiene acceso a las vistas de este panel.";
  for (const key of ["sgp-permission-message", "sgp-applied-edit"]) {
    const message = sessionStorage.getItem(key);
    if (message) { sessionStorage.removeItem(key); toast(message, key === "sgp-permission-message"); }
  }
}
function renderNavigation() {
  let section = "";
  const available = views.filter(([id]) => allowedView(id));
  // En el central, Accesos es global: va al final, dentro de «Panel central».
  const navViews = server ? [...available.filter(([id]) => id !== "access"), ...available.filter(([id]) => id === "access")] : available;
  const nav = navViews.map(([id, label, glyph, , category]) => {
    if (id === "lists") label = listTitle();
    if (id !== "social" && (server === panelBoard || (server && centralViews.includes(id)))) category = "Panel central";
    const heading = category !== section ? '<span class="nav-label" aria-hidden="true">' + category + "</span>" : "";
    section = category;
    const count = id === "incidents" ? ' <span id="nav-incidents-count" class="count">—</span>' :
      id === "chat" || id === "tasks" ? ` <span id="nav-${id}-count" class="count" hidden></span>` : "";
    const tab = `<button id="nav-${id}" class="tab" data-tab="${id}" role="tab" aria-selected="false" aria-controls="tab-${id}" tabindex="-1">${icon(glyph)}${label}${count}</button>`;
    return heading + tab;
  }).join("");
  put($(".tabs"), nav);
  bindTabs($$(".tab"), (button) => switchTab(button.dataset.tab));
  if (permittedView("tasks")) taskBoard.renderMentionCount();
  $("#global-search").disabled = $("#search-toggle").disabled = $("#quick-search").hidden = false;
  $(".statusline .clock").hidden = server === panelBoard;
  const hideHealth = !!server && !allowedView("players");
  $(".header-health").hidden = hideHealth;
  $("#open-health").hidden = hideHealth || server?.status === "unknown";
  $("#open-incidents").hidden = !allowedView("incidents");
  put($("#shortcut-list"), available.map(([id, label]) =>
    `<div data-shortcut="${id}"><dt>${id === "lists" ? listTitle() : label}</dt><dd><kbd>g</kbd> <kbd>${viewKeys[id]}</kbd></dd></div>`).join("") +
    "<div><dt>Buscar en el panel</dt><dd><kbd>/</kbd>, <kbd>Ctrl</kbd> + <kbd>K</kbd> o <kbd>⌘</kbd> + <kbd>K</kbd></dd></div>" +
    "<div><dt>Mostrar atajos</dt><dd><kbd>?</kbd></dd></div>");
}
const icons = {
  social: '<circle cx="6" cy="12" r="3"/><circle cx="18" cy="5" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 10.5 6.8-4m-6.8 7 6.8 4"/>',
  heart: '<path d="M20.5 5.5a5.3 5.3 0 0 0-7.5 0l-1 1-1-1a5.3 5.3 0 0 0-7.5 7.5l8.5 8 8.5-8a5.3 5.3 0 0 0 0-7.5Z"/>',
  tasks: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 8v7m4-7v4m4-4v9"/>',
  photo: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8" cy="9" r="1.5"/><path d="m3 17 5-4 3 2 5-6 5 5"/>',
  move: '<circle cx="5" cy="12" r="1.25"/><circle cx="12" cy="12" r="1.25"/><circle cx="19" cy="12" r="1.25"/>',
  clip: '<path d="m20 11-8.5 8.5a6 6 0 0 1-8.5-8.5l8-8A4 4 0 0 1 17 9l-8 8a2 2 0 0 1-3-3l8-8"/>',
  remove: '<path d="M3 6h18M9 6V3h6v3m-10 0 1 15h12l1-15M10 10v7m4-7v7"/>',
  ranking: '<path d="M3 21h18M4 17v-6h5v6M9 17V4h6v13m0-9h5v9"/>',
  listCheck: '<path d="m3 6 2 2 4-4M12 6h9M3 13l2 2 4-4m3 2h9M3 20h18"/>',
  chart: '<path d="M3 3v18h18M7 16l4-6 4 3 6-9"/>',
  priority: '<path d="m5 12 7-7 7 7m-14 7 7-7 7 7"/>',
  external: '<path d="M14 4h6v6m0-6L10 14m0-9H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-5"/>',
  arrow: '<path d="M5 12h14m-5-5 5 5-5 5"/>',
  terminal: '<path d="m4 6 6 6-6 6m8 0h8"/>',
  keyboard: '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M6 9h.1M10 9h.1M14 9h.1M18 9h.1M6 12h.1M10 12h.1M14 12h.1M18 12h.1M8 15h8"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  user: '<circle cx="12" cy="8" r="3.5"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  key: '<circle cx="8" cy="10" r="4"/><path d="m11 13 7 7 3-3-2-2-2 2"/>',
  users: '<circle cx="9" cy="8" r="3"/><path d="M3 20v-2a6 6 0 0 1 12 0v2m1-15a3 3 0 0 1 0 6m2 3a5 5 0 0 1 3 5"/>',
  backpack: '<rect x="5" y="6" width="14" height="15" rx="4"/><path d="M9 6V5a3 3 0 0 1 6 0v1M8 13h8v5H8zM9 10h6"/>',
  layers: '<path d="m3 8 9-5 9 5-9 5zm0 5 9 5 9-5m-18 5 9 5 9-5"/>',
  map: '<path d="m3 5 6-2 6 3 6-2v15l-6 2-6-3-6 2zm6-2v15m6-12v15"/>',
  ban: '<circle cx="12" cy="12" r="9"/><path d="m6 6 12 12"/>',
  chat: '<path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-6 4V6a2 2 0 0 1 2-2Z"/><path d="M7 9h10M7 13h6"/>',
  send: '<path d="m21 3-7 18-3-8-8-3 18-7Zm0 0L11 13"/>',
  alert: '<path d="M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3zM12 9v4m0 3v.5"/>',
  chevron: '<path d="m6 9 6 6 6-6"/>',
  inbox: '<path d="M3 15 6 5h12l3 10v4H3zm0 0h5l2 3h4l2-3h5"/>',
  log: '<path d="M6 3h9l3 3v15H6zm3 5h4m-4 4h6m-6 4h6"/>',
  pulse: '<path d="M2 12h5l3-8 4 16 3-8h5"/>',
  logout: '<path d="M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5"/>',
  server: '<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h2m-2 11h2"/>',
  refresh: '<path d="M20 5v5h-5M4 19v-5h5"/><path d="M5 8a8 8 0 0 1 13-3l2 3M4 16l2 3a8 8 0 0 0 13-3"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  filter: '<path d="M3 4h18l-7 9v6l-4 2v-8z"/>',
  copy: '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5V3H3v12h2"/>',
  sliders: '<path d="M4 7h8m4 0h4M4 17h3m4 0h9"/><circle cx="14" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  minus: '<path d="M5 12h14"/>', plus: '<path d="M5 12h14m-7-7v14"/>',
  fit: '<path d="M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5"/>',
  flag: '<path d="M5 22V3h14l-3 5 3 5H7v9z"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
};
function icon(name) {
  return `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name]}</svg>`;
}
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
const failedAvatars = new Set();
function steamAvatar(value, emblem = false) {
  // Comprobar la URL original: new URL normaliza incluso un puerto :443 explícito.
  const valid = typeof value === "string" && /^https:\/\/(?:[a-z0-9-]+\.)+steamstatic\.com\/[^\s\\"'<>\x00-\x1f\x7f]+$/i.test(value);
  const size = emblem ? 48 : 26;
  const photo = valid && !failedAvatars.has(value) ? `<img src="${esc(value)}" alt="" width="${size}" height="${size}" loading="lazy" referrerpolicy="no-referrer">` : "";
  return `<span class="steam-avatar${emblem ? " character-emblem" : ""}" aria-hidden="true">${icon("user")}${photo}</span>`;
}
document.addEventListener("error", (event) => {
  const image = event.target;
  if (!image.matches?.(".steam-avatar > img")) return;
  failedAvatars.add(image.getAttribute("src"));
  if (failedAvatars.size > 128) failedAvatars.delete(failedAvatars.values().next().value);
  image.remove();
}, true);
document.addEventListener("load", (event) => {
  if (event.target.matches?.(".steam-avatar > img")) event.target.classList.add("loaded");
}, true);
function accountCell(avatar, name, detail) {
  return `<div class="account-cell">${steamAvatar(avatar)}<div>${name}<span class="secondary mono">${detail}</span></div></div>`;
}
function steamProfileLink(steam, focus) {
  const text = esc(steam);
  if (typeof steam !== "string" || !/^\d{17}$/.test(steam)) return text;
  const focusAttr = focus ? ` data-focus="${esc(focus)}"` : "";
  return `<a class="steam-profile mono" href="https://steamcommunity.com/profiles/${text}" target="_blank" rel="noopener noreferrer"${focusAttr}>${text}</a>`;
}
function linkedIds(value, focus, render = steamProfileLink) {
  return String(value ?? "").split(/(\b\d{17}\b)/).map((part, index) =>
    index % 2 ? render(part, focus && focus + ":" + index) : esc(part)).join("");
}
function recoverFocus(node) {
  if (!node) return;
  let target = node.isConnected ? node : null;
  if (!target && node.id) target = document.getElementById(node.id);
  if (!target && node.dataset.focus) target = document.querySelector(`[data-focus="${CSS.escape(node.dataset.focus)}"]`);
  if (target && !target.disabled && target.getClientRects().length) target.focus({ preventScroll: true });
}
function put(node, html) {
  if (node.renderedHTML === html) return;
  const focused = node.contains(document.activeElement) ? document.activeElement : null;
  node.innerHTML = html;
  if (node.matches("tbody, #sessions-list, #mine-list")) {
    const table = node.closest("table") || node.querySelector("table");
    if (table) prepareTable(table);
  }
  node.renderedHTML = html;
  recoverFocus(focused);
}
// Al apilar las filas en móvil, se reutilizan las cabeceras visibles de cada modo.
function prepareTable(table) {
  table.classList.add("reflow");
  if (table.closest(".directory")) return; // El directorio ya etiqueta su distribución específica.
  const headers = $$("th:not([hidden])", table);
  for (const row of table.tBodies[0].rows) {
    for (const cell of row.cells) {
      if (cell.colSpan === 1) cell.dataset.label = headers[cell.cellIndex]?.textContent || "";
    }
  }
}
function notice(node, message) {
  put(node, linkedIds(message, node.id));
  node.hidden = !message;
}
function toast(message, bad = false, action) {
  const node = $("#toast");
  node.classList.toggle("bad", bad);
  put(node, linkedIds(message, node.id) + (action ? ` <button class="button small">${esc(action.label)}</button>` : ""));
  if (action) node.querySelector("button").onclick = action.run;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(function dismiss() {
    if (node.contains(document.activeElement)) toast.timer = setTimeout(dismiss, 1000);
    else put(node, "");
  }, 6500);
}
function csrfToken() {
  const match = document.cookie.match(/(?:^|;\s*)sgp_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}
function expiredSession() { location.replace("/login#sesion-caducada"); }
function permissionMessage(detail) { return "No tienes permiso." + (detail ? " " + detail : ""); }
let lastDenial = null;
function reloadAccount(me) {
  const photoNotice = has("inventory.view") && !me?.perms.includes("inventory.view") && state.selected?.inventory?.withheld;
  if (photoNotice) sessionStorage.setItem(photoNotice.applied ? "sgp-applied-edit" : "sgp-permission-message", photoNotice.message);
  else if (lastDenial && performance.now() - lastDenial.at < POLL_MS) sessionStorage.setItem("sgp-permission-message", lastDenial.message);
  location.reload();
}
async function request(path, body, method = body === undefined ? "GET" : "POST", signal) {
  const options = { credentials: "same-origin", headers: { Accept: "application/json" }, signal };
  if (method !== "GET") {
    options.method = method;
    options.headers["Content-Type"] = "application/json";
    options.headers["X-CSRF-Token"] = csrfToken();
    if (body !== undefined) options.body = JSON.stringify(body);
  }
  let response;
  try { response = await fetch(path, options); }
  catch { throw new Error("No se pudo contactar con el panel."); }
  if (response.status === 401) {
    expiredSession();
    throw Object.assign(new Error("La sesión ha caducado."), { status: 401 });
  }
  // Solo estas operaciones confirman el cambio sin devolver un recibo JSON.
  if (response.status === 204 && (
    (method === "POST" && /^\/api\/servers\/[^/]+\/(?:whitelist|priority)$/.test(path)) ||
    (method === "DELETE" && /^\/api\/(?:servers\/[^/]+\/(?:whitelist|priority)|cftools\/bans)\/[^/]+$/.test(path))
  )) return;
  const payload = await response.json().catch(() => null);
  const optionalProfile = method === "GET" && /^\/api\/servers\/[^/]+\/players\/\d+\/(?:cftools|identity)$/.test(path);
  const centralInventory = server && /^\/api\/servers\/[^/]+\/players\/\d+\/inventory(?:\/snapshot)?$/.test(path);
  if (centralInventory && method === "POST" && response.status === 202 && payload?.order_id && payload.ok !== false) return payload;
  // El POST puede contestar 202 solo con command_id, o 200 con el resultado del agente.
  if (response.ok && server && path.startsWith("/api/servers/") && payload?.command_id) return payload;
  // Crear, editar, asignar, mover y comentar devuelven directamente la tarea o el comentario.
  const taskRoute = path === "/api/tasks/mentions" || /^\/api\/servers\/[^/]+\/tasks(?:\/|$)/.test(path);
  if (response.ok && method === "POST" && /^\/api\/servers\/[^/]+\/tasks(?:\/\d+(?:\/(?:assign|move|comments))?)?$/.test(path) &&
      payload?.ok !== false && Number.isInteger(payload?.id)) return payload;
  if (response.ok && method === "POST" && /^\/api\/servers\/[^/]+\/tasks\/\d+\/mentions\/read$/.test(path) &&
      payload?.ok !== false && Number.isInteger(payload?.unread) && payload.unread >= 0) return payload;
  // El envío de chat devuelve el mensaje guardado sin el indicador ok.
  if (response.ok && method === "POST" && path === "/api/chat/messages" && payload?.ok !== false && payload?.message?.id != null) return payload;
  // El PUT devuelve la ficha de notas guardada directamente.
  if (response.ok && method === "PUT" && /^\/api\/players\/\d{17}\/notes$/.test(path) && payload?.ok !== false &&
      ["notes", "alias", "twitch"].every((key) => typeof payload?.[key] === "string")) return payload;
  // Nexo devuelve directamente el recurso o los contadores actualizados.
  const socialRoute = path.startsWith("/api/social/");
  const validWrite = method === "GET" || (socialRoute ?
    payload && window.Social?.validReceipt(path, method, payload) : payload?.ok === true);
  if (!response.ok || !payload || payload.ok === false || !validWrite) {
    let detail = payload?.error || payload?.detail;
    if (!taskRoute && response.status === 429 && detail === "demasiadas subidas en curso") detail = "Ya hay cuatro subidas en curso desde tu IP (429).";
    if (!taskRoute && response.status === 429 && detail === "demasiadas peticiones") detail = "El panel ha recibido demasiadas peticiones (429).";
    if (response.status === 408) detail = "El panel agotó el tiempo de espera al recibir la petición (408).";
    const error = new Error(response.status === 403 ? permissionMessage(detail) : detail || `Respuesta inesperada del panel (HTTP ${response.status}).`);
    if (response.status === 403 && !centralInventory && !optionalProfile && !taskRoute && !socialRoute) {
      lastDenial = { message: error.message, at: performance.now() };
      toast(error.message, true);
    }
    error.status = response.status;
    if ([429, 503].includes(error.status)) error.retryAfter = response.headers.get("Retry-After");
    error.result = payload?.result;
    error.receipt = payload;
    throw error;
  }
  return payload;
}

const number = new Intl.NumberFormat("es-ES", { maximumFractionDigits: 2 });
const eventNames = { connected: "Conexión", disconnected: "Desconexión", connecting: "Conectando", action: "Acción", hit: "Daño", other: "Otro evento" };
const roleNames = { leader: "Líder", member: "Miembro" };
const groupStatusNames = { ok: "Legible", backup: "Copia de respaldo", missing: "Ausente", unreadable: "Ilegible" };
function dateTime(iso) {
  if (!iso) return "—";
  return iso.replace(/^(\d{4})-(\d\d)-(\d\d)T/, "$3/$2/$1 ");
}
function timeTag(iso, compactUTC = false) {
  if (!iso) return "—";
  const formatted = compactUTC ? dateTime(iso).replace(/(?:Z|\+00:00)$/, "") : dateTime(iso);
  const parts = formatted.split(" ").map((part) => '<span class="nowrap">' + esc(part) + "</span>");
  return '<time datetime="' + esc(iso) + '">' + parts.join(" ") + "</time>";
}
function duration(minutes) {
  if (minutes === null) return "permanente";
  const d = Math.floor(minutes / 1440), h = Math.floor(minutes % 1440 / 60), m = minutes % 60;
  if (d) return d + " d" + (h ? " " + h + " h" : "");
  if (h) return h + " h" + (m ? " " + m + " min" : "");
  return m + " min";
}
function age(seconds) {
  if (seconds == null) return "sin fecha";
  if (seconds < 60) return Math.floor(seconds) + " s";
  return duration(Math.floor(seconds / 60));
}
function position(coords) { return coords?.length ? coords.map(Math.round).join(", ") : "—"; }
function whenJoined(ms) { return ms == null ? "—" : age(ms / 1000) + " desde el arranque"; }
function badge(label, tone = "") { return `<span class="badge ${tone}">${esc(label)}</span>`; }
const unidentifiedHint = "No se puede abrir la ficha sin un Steam64 válido.";
function connection(online) { return online == null ? badge("Sin confirmar", "warn") : online ? badge("En línea", "good") : badge("Desconectado"); }
// El agente envía UTC con Z. Comprobamos el día porque Date normaliza fechas como el 30 de febrero.
function onlineFor(since) {
  const utc = typeof since === "string" && /^\d{4}-\d{2}-(\d{2})T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$/.exec(since);
  if (!utc) return "";
  const start = Date.parse(since);
  if (!Number.isFinite(start) || new Date(start).getUTCDate() !== Number(utc[1])) return "";
  const elapsed = Date.now() - start;
  if (elapsed < -60000) return ""; // Admitimos hasta un minuto de desfase entre navegador y agente.
  const minutes = Math.floor(Math.max(0, elapsed) / 60000);
  return minutes < 1 ? "< 1 min" : duration(minutes);
}
function onlineLabel(since) { const time = onlineFor(since); return time ? "En línea · " + time : ""; }
function onlineBadge(online, since) {
  const label = online === true && onlineLabel(since);
  if (!label) return connection(online);
  return `<span class="badge good" data-online-since="${esc(since)}" title="Conectado desde ${esc(dateTime(since).replace(/Z$/, ""))} UTC">${esc(label)}</span>`;
}
// Cada sondeo retira los contadores de quienes ya no están en línea.
function updateOnlineTimes() {
  for (const node of document.querySelectorAll("[data-online-since]")) {
    const text = onlineLabel(node.dataset.onlineSince);
    if (text && node.textContent !== text) node.textContent = text;
  }
}
// Quién está conectado lo decide el agente (`online_source`): `players.json` de
// StorageLogger, RCon o solo el total del latido. Un agente viejo sin ese campo
// sigue dependiendo de RCon.
function onlineListKnown(health = state.data?.health) {
  if (!health) return false;
  const source = health.online_source;
  return source === "slplayers" || (source !== "heartbeat" && !!health.rcon?.ok);
}
function onlineCountKnown(health = state.data?.health) {
  return !!health && (!!health.online_source || !!health.rcon?.ok);
}
function onlineOf(player) { return onlineListKnown() && player.steam64 ? player.online : null; }
function empty(columns, message, error = false) { return `<tr><td class="empty${error ? " error-text" : ""}" colspan="${columns}">${icon(error ? "alert" : "inbox")}${esc(message)}</td></tr>`; }
function facts(items) {
  return '<dl class="facts">' + items.map(([label, value, mono, render = esc]) =>
    `<div><dt>${esc(label)}</dt><dd${mono ? ' class="mono"' : ""}>${render(value ?? "—")}</dd></div>`).join("") + "</dl>";
}
function setCount(id, count) { $(id).textContent = count == null ? "—" : number.format(count); }
function showDialog(dialog, opener) {
  if (dialog.open) return;
  dialog.opener = opener || document.activeElement;
  dialog.showModal();
}
function reading(value, format = number.format) {
  return Number.isFinite(value) && value >= 0 ? format(value) : "—";
}
function heartbeatStatus(status) {
  switch (status) {
    case "online": return ["En línea", "good"];
    case "stale": return ["Sin latido — posible caída", "bad"];
    case "stopped": return ["Detenido", "warn"];
    default: return ["Sin latido", ""];
  }
}
function sourceHealthRows(health, online) {
  const channel = state.data.admin_channel;
  const groups = health.groups, rcon = health.rcon, db = health.players_db, adm = health.adm;
  const resetModes = { pending: "Pendiente de verificar", queued: "En cola", delete: "Borrado con copia", alive0: "Alive = 0 con copia" };
  return [
    ["RCon", online ? (rcon.ok ? rcon.players + " en línea" : "Conectado") : "Sin conexión", online ? "good" : "bad", online ? "" : rcon.error],
    ...(groups.status === "absent" ? [] : [
      ["Grupos", groupStatusNames[groups.status] || groups.status, groups.red ? "bad" : groups.status === "backup" ? "warn" : "good", groups.corrupt_marker ? "El mod ha marcado groups.json como corrupto y ha suspendido el guardado." : groups.error],
    ]),
    ["Vehículos", groupStatusNames[health.vehicles.status] || health.vehicles.status, health.vehicles.status === "ok" ? "good" : "warn", health.vehicles.error],
    ["Registro ADM", adm.status === "ok" ? "Último evento hace " + age(adm.age_seconds) : "Sin registro legible", adm.status === "ok" ? "good" : "warn", adm.error || adm.file],
    ["Identidades BE", online ? health.identities.text : "Cruce pendiente de RCon", !online || health.identities.ok === false ? "warn" : health.identities.ok ? "good" : "", ""],
    ["Base de jugadores", db.ok ? db.rows + (db.rows === 1 ? " registro" : " registros") : "Ilegible", db.ok ? "good" : "bad", db.error],
    ...(server ? [] : [
      ["Reset de personaje", resetModes[health.reset_mode] || health.reset_mode, health.reset_mode === "pending" ? "warn" : "", ""],
      ["Canal de admin", channel.alive ? "Activo" : "Inactivo", channel.alive ? "good" : "warn", channel.alive ? "Latido hace " + age(channel.age_seconds) : channel.reason],
    ]),
    ["Hora del servidor", dateTime(health.server_time), "", ""],
  ];
}
function renderDiagnostics(heartbeat, rows) {
  const hasData = has("players.view") && !!state.data && !!heartbeat;
  $(".diagnostics").hidden = !hasData;
  $("#local-monitor").hidden = !!server || !hasData;
  const live = hasData && heartbeat.status === "online" && (!server || server.status === "online");
  $("#metric-uptime").textContent = live ? reading(heartbeat.uptime_s, age) : "—";
  if (!hasData) return;
  const [label, tone] = heartbeatStatus(heartbeat.status);
  if (!server) {
    put($("#monitor-data"), `<strong>${esc(heartbeat.world || "Servidor local")}</strong>
      <div class="server-line">${badge(label, tone)}${fpsTrend(null)}</div>
      <div class="server-meta"><span>Tiempo activo</span>${esc($("#metric-uptime").textContent)}</div>`);
  }
  // La escala engloba las dos medidas de la misma foto. No presupone un tope de FPS.
  const values = [heartbeat.fps_avg, heartbeat.fps_min].filter(Number.isFinite);
  const scale = Math.max(10, Math.ceil(Math.max(...values) / 10) * 10);
  const meter = (name, value) => `<div class="fps-reading"><span>${name}</span>
    <strong>${reading(value)}</strong>${Number.isFinite(value) ?
      `<meter min="0" max="${scale}" value="${value}" aria-label="${name}"></meter>` : ""}</div>`;
  const chart = live && values.length ?
    `<div class="fps-scale">${meter("FPS medios", heartbeat.fps_avg)}${meter("FPS mínimos", heartbeat.fps_min)}
      <div class="ticks" aria-hidden="true">${[0, .25, .5, .75, 1].map(n => `<span>${reading(n * scale)}</span>`).join("")}</div></div>` :
    `<p class="empty">${server?.status === "agent_down" ? "Agente sin conexión" : esc(label)} · Sin lectura de FPS</p>`;
  put($("#performance"), chart + facts([
    ["Mundo", heartbeat.world || "—", true],
    ["Identidades en el latido", reading(heartbeat.identities), true],
    ["Intervalo de latido", reading(heartbeat.interval_s, age), true],
    ["Antigüedad del latido", reading(heartbeat.age_s, age), true],
  ]));
  put($("#source-summary"), rows.slice(0, -1).map(([name, value, severity]) =>
    `<div><dt>${esc(name)}</dt><dd>${badge(value, severity)}</dd></div>`).join(""));
}
function renderHealth() {
  const health = state.health;
  const online = state.tab === "bans" && state.bansRcon !== null ? state.bansRcon : health?.rcon?.ok;
  const node = $("#rcon-status");
  node.className = "badge" + (online == null ? "" : online ? " good" : " bad");
  node.textContent = online == null ? "RCon sin datos" : online ? "RCon conectado" : "RCon sin conexión";
  const dot = $("#health-dot");
  dot.className = "signal";
  const pill = $("#server-heartbeat");
  pill.hidden = !health || server?.status === "agent_down";
  const hideHealth = !!server && !allowedView("players");
  $(".header-health").hidden = hideHealth;
  $("#open-health").hidden = hideHealth || server?.status === "unknown";
  if (server && server !== panelBoard && !Object.hasOwn(server, "fps")) {
    const trend = $("#server-list [aria-current=true] .server-fps");
    if (trend) put(trend, health ? fpsTrend(server.id) : "");
  }
  if (!health) {
    renderDiagnostics(null, []);
    $("#open-health").title = "Estado sin actualizar";
    $("#open-health").setAttribute("aria-label", "Salud del servidor · Estado sin actualizar");
    put($("#health"), '<p class="notice error">Estado del servidor sin actualizar.</p>');
    $("#clock").textContent = "—";
    return;
  }

  const heartbeat = health.server;
  const [label, tone] = heartbeatStatus(heartbeat?.status);
  const fps = reading(heartbeat?.fps_avg), uptime = reading(heartbeat?.uptime_s, age);
  pill.className = "badge heartbeat" + (tone ? " " + tone : "");
  const status = $("#heartbeat-status");
  if (status.textContent !== label) status.textContent = label;
  const metrics = $("#heartbeat-metrics");
  metrics.hidden = heartbeat?.status !== "online";
  metrics.textContent = metrics.hidden ? "" : fps + " FPS · " + uptime;

  const details = facts([["FPS medio", fps], ["FPS mínimo", reading(heartbeat?.fps_min)],
    ["Jugadores en línea", reading(heartbeat?.identities)], ["Mapa", heartbeat?.world || "—"],
    ["Tiempo activo", uptime], ["Antigüedad del latido", reading(heartbeat?.age_s, age)]]);
  const serverRow = '<div class="health-row server-row"><dt>Servidor</dt><dd>' + badge(label, tone) + details + "</dd></div>";
  const rows = state.data ? sourceHealthRows(health, online) : [];
  renderDiagnostics(heartbeat, rows);
  const tones = [tone, ...rows.map((row) => row[2])];
  const overall = ["bad", "warn", "good"].find((severity) => tones.includes(severity));
  if (overall) dot.classList.add(overall);
  $("#open-health").title = { bad: "Hay fuentes con errores", warn: "Hay avisos", good: "Fuentes operativas" }[overall] || "Estado sin confirmar";
  $("#open-health").setAttribute("aria-label", "Salud del servidor · " + $("#open-health").title);
  $("#clock").textContent = dateTime(health.server_time);
  put($("#health"), "<dl>" + serverRow + rows.map(([name, value, tone, note]) =>
    `<div class="health-row"><dt>${esc(name)}</dt><dd>${badge(value, tone)}${note ? '<span class="secondary">' + esc(note) + "</span>" : ""}</dd></div>`).join("") + "</dl>");
}

function playerKey(player) { return player.uid || player.steam64; }
const snapshotPlayers = new Map(), steamByUid = new Map();
const playerSearch = new WeakMap();
function indexPlayers() {
  snapshotPlayers.clear();
  steamByUid.clear();
  for (const player of state.data?.players || []) {
    playerSearch.set(player, searchText([player.name, player.uid, player.steam64, player.group_name].join(" ")));
    if (!validSteam(player.steam64)) continue;
    snapshotPlayers.set(player.steam64, player);
    if (player.uid) steamByUid.set(player.uid, player.steam64);
  }
  // El sondeo incremental no vuelve a enviar todos los eventos cuando se identifica un UID.
  for (const row of eventRows.values()) {
    const entry = row.eventEntry;
    if (!entry.steam64 && entry.uid && row.eventSteam !== steamByUid.get(entry.uid)) renderEventRow(row, entry);
  }
}
function searchText(value) {
  return String(value ?? "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
}
function matchesTask(task, needle) {
  return searchText(task.title).includes(needle) ||
    (/^#?\d+$/.test(needle) && String(task.id).includes(needle.replace(/^#/, "")));
}
// Una lectura por servidor, también al salir y volver durante el mismo minuto.
const serverBanChecks = new Map();
let serverBanRequest = null;
function serverBanRow(player, ban, index, checkedAt) {
  const { steam64, name, cftools_id } = player;
  const key = "server-ban:" + steam64 + ":" + (ban.id || index);
  const profile = /^[0-9a-f]{24}$/.test(cftools_id) ?
    `<a class="cf-profile" href="https://app.cftools.cloud/profile/${cftools_id}" target="_blank" rel="noopener noreferrer" data-focus="${esc(key)}:profile">CFTools${icon("external")}<span class="sr-only"> de ${esc(name || steam64)} (nueva pestaña)</span></a>` : "";
  const online = onlineOf(snapshotPlayers.get(steam64) || player);
  const inactive = cfTimestamp(ban.expires_at) <= cfTimestamp(checkedAt) ? "Expirado" : "Inactivo";
  return `<tr${ban.active ? "" : ' class="ban-inactive"'}><td><div class="ban-player">${playerLink(steam64, name || "Sin nombre", key)}${profile}</div></td>
    <td>${connection(online)}</td><td>${ban.active ? badge("Activo", "bad") : badge(inactive)}</td>
    <td>${esc(ban.reason || "Sin motivo indicado")}</td><td>${cfTime(ban.created_at)}</td>
    <td>${ban.active && ban.expires_at == null ? "Permanente" : cfTime(ban.expires_at)}</td></tr>`;
}
function renderServerBans({ data, error, active }) {
  const body = $("#server-bans-body"), status = $("#server-bans-status");
  const current = [], inactive = [];
  let message;
  if (error) {
    message = error.status === 503 ? "CFTools pide esperar por el límite de consultas. Se reintentará automáticamente." :
      "No se pudieron consultar los baneos. " + esc(error.message);
  } else if (!data) {
    message = "Comprobando los baneos…";
  } else if (!data.configured) {
    message = "CFTools sin configurar. Falta <code>banlist_id</code> o faltan las credenciales.";
  } else if (data.detail) {
    message = "No se pudieron consultar los baneos. " + esc(data.detail);
  } else {
    for (const player of data.players) {
      player.bans.forEach((ban, index) => {
        (ban.active ? current : inactive).push(serverBanRow(player, ban, index, data.checked_at));
      });
    }
    const unmatched = data.truncated ? `${number.format(data.unchecked)} sin comprobar` : `${number.format(data.clean)} sin baneos`;
    message = [
      `<strong class="nowrap">${number.format(data.players.length)} con baneo (${number.format(active.size)} ${active.size === 1 ? "activo" : "activos"})</strong>`,
      `<span class="nowrap">${unmatched}</span>`,
      `<span class="nowrap">${number.format(data.unknown)} sin identificar en CFTools</span>`,
    ].join('<span class="separator"> · </span>');
    if (data.truncated) message += '<span class="secondary">Lista incompleta. Puede haber más baneos de los que se muestran.</span>';
    else if (!data.players.length) message += '<span class="secondary">Ningún jugador del servidor tiene baneos</span>';
  }
  put($("#server-bans-checked"), data?.configured && !data.detail ? "Lista propia · Comprobado " + cfTime(data.checked_at) : "");
  const failed = !!(error || data?.detail);
  status.classList.toggle("notice", failed || !!data?.truncated);
  status.classList.toggle("error", failed);
  status.classList.toggle("warn", !failed && !!data?.truncated);
  put(status, message);
  put(body, current.join("") + inactive.join(""));
  body.closest(".table-wrap").hidden = !current.length && !inactive.length;
  $("#server-bans").hidden = false;
}
function cancelServerBans() {
  serverBanRequest?.controller.abort();
  serverBanRequest = null;
}
function invalidateServerBans() {
  // La lista es común a todos los servidores. Retirar también las marcas antiguas.
  cancelServerBans();
  serverBanChecks.clear();
  $("#server-bans").hidden = true;
  if (allowedView("players")) renderPlayers();
  if (state.tab === "players") loadServerBans();
}
async function loadServerBans() {
  if (state.tab !== "players" || !server || server.status === "unknown" || !allowedView("players") || !has("players.ban")) return;
  const id = server.id, now = performance.now(), previous = serverBanChecks.get(id);
  if (serverBanRequest?.id === id) return;
  if (serverBanRequest) cancelServerBans();
  if (previous && now < previous.nextRead) {
    // La foto de conexión puede cambiar antes de que caduque la banlist.
    renderServerBans(previous);
    return;
  }
  if ($("#server-bans").hidden) renderServerBans({});
  const controller = new AbortController();
  serverBanRequest = { id, controller };
  const check = { nextRead: now + CF_POLL_MS };
  try {
    check.data = await request(serverPath("cftools/bans-online"), undefined, "GET", controller.signal);
  } catch (error) {
    check.error = error;
  }
  if (controller.signal.aborted) return;
  serverBanRequest = null;
  if (server?.id !== id || state.tab !== "players" || !has("players.ban") || !allowedView("players")) return;
  const players = check.data?.configured && !check.data.detail ? check.data.players : [];
  check.active = new Set(players.filter((p) => p.bans.some((ban) => ban.active)).map((p) => p.steam64));
  serverBanChecks.set(id, check);
  renderServerBans(check);
  const before = previous?.active || new Set();
  if (before.size !== check.active.size || [...before].some((steam) => !check.active.has(steam))) renderPlayers();
}
function renderPlayers() {
  const data = state.data;
  const activeBans = has("players.ban") ? serverBanChecks.get(server?.id)?.active : null;
  setCount("#metric-online", onlineCountKnown(data?.health) ? data.counts.online : null);
  setCount("#metric-players", data?.counts.players);
  setCount("#metric-groups", data?.counts.groups);
  // Sin un mod de grupos compatible (SimpleGroup ausente) la columna y el contador no dicen nada.
  const groupsOn = data?.health?.groups?.status !== "absent", columns = groupsOn ? 7 : 6;
  $("#players-group-col").hidden = !groupsOn;
  $("#metric-groups-tile").hidden = !groupsOn;
  const needle = searchText(state.filter.trim());
  const players = data?.players.filter((p) => !needle || playerSearch.get(p).includes(needle));
  setCount("#players-count", players?.length);
  const rows = players?.map((p) => {
    const key = playerKey(p), event = p.last_event, identified = validSteam(p.steam64);
    const banMark = identified && activeBans?.has(p.steam64) ? " " + badge("Ban CFTools", "bad") : "";
    const activity = server && event && snapshotEvent(event);
    const eventLabel = activity ? [activity.label, activity.detail].filter(Boolean).join(" · ") :
      event ? eventNames[event.kind] || event.kind : "—";
    return `<tr data-player="${esc(key)}"${identified ? "" : ' title="' + esc(unidentifiedHint) + '"'}>
      <td class="identity">${identified ? playerLink(p.steam64, p.name || "Sin nombre", "player:" + key) :
        esc(p.name || "Personaje sin identificar") + '<span class="sr-only"> · ' + esc(unidentifiedHint) + '</span>'}${banMark}</td>
      <td class="mono steam-id">${identified ? steamProfileLink(p.steam64, "player-steam:" + key) : "Pendiente"}</td>
      <td data-label="Conexión">${onlineBadge(onlineOf(p), p.online_since)}</td>
      ${groupsOn ? `<td data-label="Grupo">${esc(p.group_name || "—")}<span class="secondary">${esc(roleNames[p.role])}</span></td>` : ""}
      <td data-label="Personaje">${p.alive == null ? "—" : p.alive ? "Vivo" : "Muerto / nuevo"}</td>
      <td data-label="Último evento">${esc(eventLabel)}${event ? '<span class="secondary mono">' + timeTag(event.at) + "</span>" : ""}</td>
      <td class="mono" data-label="Posición">${esc(position(event?.position))}</td></tr>`;
  });
  const body = $("#players-body");
  if (rows?.length) { putPlayerRows(body, rows, needle); return; }
  body.playerRows = null;
  playerRows.observer?.disconnect();
  const direct = !server && canOpenCard(needle) ?
    `<tr><td class="empty" colspan="${columns}">` + playerLink(needle, "Abrir ficha", "search:" + needle) + " · " + steamProfileLink(needle, "search-steam:" + needle) + "</td></tr>" : "";
  put(body, direct || empty(columns, state.error ? "No se pudo cargar el directorio." : !data ? "Cargando jugadores…" : needle ? "Ningún jugador coincide con la búsqueda." : "Sin jugadores registrados.", !!state.error));
}
// El directorio se pinta por tandas. Con miles de jugadores, maquetar todas las filas en cada
// tecla del buscador bloqueaba la página (3000 filas: ~0,7-1 s por pulsación, casi todo estilo y
// maquetación). Cada tanda se maqueta sin que se note y la siguiente llega cuando el scroll se
// acerca al final; no hay tope: todas las filas siguen accesibles.
const PLAYER_BATCH = 200, PLAYER_PREFETCH = 40;
const playerRows = { rows: [], shown: 0, needle: null, observer: null };
function putPlayerRows(body, rows, needle) {
  const all = rows.join("");
  if (body.playerRows === all) return;
  // Un refresco del sondeo con la misma búsqueda conserva lo ya desplegado (y el scroll).
  const keep = needle === playerRows.needle ? playerRows.shown : 0;
  playerRows.rows = rows;
  playerRows.needle = needle;
  playerRows.shown = Math.min(rows.length, Math.max(PLAYER_BATCH, keep));
  put(body, rows.slice(0, playerRows.shown).join(""));
  body.playerRows = all;
  watchPlayerRows(body);
}
function watchPlayerRows(body) {
  playerRows.observer ??= new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    const { rows, shown } = playerRows, more = rows.slice(shown, shown + PLAYER_BATCH).join("");
    playerRows.shown = Math.min(rows.length, shown + PLAYER_BATCH);
    body.insertAdjacentHTML("beforeend", more);
    body.renderedHTML += more;
    watchPlayerRows(body);
  });
  playerRows.observer.disconnect();
  if (playerRows.shown >= playerRows.rows.length) return;
  // La fila previa adelanta la tanda; la última cubre el salto directo al final con la barra.
  playerRows.observer.observe(body.rows[Math.max(0, playerRows.shown - PLAYER_PREFETCH)]);
  playerRows.observer.observe(body.rows[playerRows.shown - 1]);
}
const configLabels = {
  m_MaxGroupSize: "Miembros por grupo", m_BuildRadiusMeters: "Radio de construcción (m)",
  m_TerritoryRadiusMeters: "Radio de territorio (m)", m_ValidationTickSeconds: "Intervalo de validación (s)",
  m_InviteDurationSeconds: "Duración de la invitación (s)", m_MaxGardenPlotsPerFlag: "Parcelas por bandera",
  m_ConfigVersion: "Versión de configuración", m_TierDeployLimits: "Desplegables por nivel",
};
const noStorage = '<span class="storage-missing">Sin recuento del mod</span>';
function groupStorage(group) {
  return state.data?.storage_meta?.available === true ? group.storage : null;
}
function renderGroups() {
  const groups = state.data?.groups;
  setCount("#groups-count", groups?.length);
  const rows = groups?.map((g) => {
    const storage = groupStorage(g);
    return `<tr data-group="${esc(g.id)}">
    <td><button class="row-link" data-focus="group:${esc(g.id)}">${esc(g.name || g.id)}</button><span class="secondary">${g.leader_uid ? playerLink(g.leader_uid, g.leader_name, "leader:" + g.id) : esc(g.leader_name || "Sin líder")}</span></td>
    ${server ? "" : '<td class="num">' + (storage ? reading(storage.deployed_total) : noStorage) + "</td>"}
    <td class="num">${esc(g.member_count)}</td><td class="num">${onlineListKnown() ? esc(g.members_online) : "—"}</td>
    <td class="num">${esc(g.tier)}</td><td class="num">${esc(g.deployed_count)} / ${esc(g.deploy_limit ?? "—")}</td>
    <td class="num">${esc(g.garden_plot_count)}</td><td class="num">${esc(g.vehicles)}</td><td class="mono">${esc(position(g.flag_position))}</td></tr>`;
  }).join("");
  const groupState = state.data?.health.groups;
  const unreadable = groupState && ["unreadable", "missing"].includes(groupState.status);
  put($("#groups-body"), rows || empty(server ? 8 : 9, state.error || unreadable ? "No se pudieron leer los grupos." : groups ? "Sin grupos registrados." : "Cargando grupos…", !!state.error || unreadable));
  const cfg = state.data?.config;
  put($("#modconfig"), cfg?.available ? Object.entries(configLabels).filter(([key]) => key in cfg).map(([key, label]) =>
    `<div><dt>${label}</dt><dd>${esc(Array.isArray(cfg[key]) ? cfg[key].join(" / ") : cfg[key])}</dd></div>`).join("") : "");
  $("#config-note").textContent = cfg?.available ? "Los cambios en config.json se aplican al reiniciar el servidor." : cfg?.error || (state.error ? "Configuración sin actualizar." : "Cargando configuración…");
}
const incidentRules = {
  mod_read_only: "Mod en solo lectura", save_failed: "Fallo de guardado",
  build_blocked_daily: "Colocaciones bloqueadas", drop_blocked_daily: "Objetos soltados bloqueados",
  flag_expiring: "Bandera próxima a caducar",
  panel_while_playing: "Conectado al panel y jugando", panel_while_playing_recent: "Entró al juego tras salir del panel",
  stream_sniping_suspect: "Stream sniping (mismo servidor)",
  stream_sniping_possible: "Posible stream sniping (silenciosa)",
};
const incidentStates = { open: "Abierta", seen: "Vista", closed: "Cerrada" };
const inbox = { rows: [], detail: null, marking: new Set(), actionError: "", matchSeq: 0 };
function incidentKey(item) { return item && (item.source || "local") + ":" + item.id; }
function canManageIncident(item) {
  return item && item.state !== "closed" && item.source !== "agent" &&
    (!server || item.source === "central") && has("incidents.manage");
}
function incidentDate(iso) { return dateTime(iso).replace(/(?:Z|\+00:00)$/, " UTC"); }
function incidentTime(item, first, cell = false) {
  if (item.source === "agent") {
    const iso = first ? item.opened_at : item.details?.last_iso;
    return cell ? timeTag(iso, true) : incidentDate(iso);
  }
  const event = first ? item.first_event_iso : item.last_event_iso;
  const stamp = event || (first ? item.opened_iso : item.updated_iso);
  const fallback = first ? "Hora de apertura" : "Hora de actualización";
  if (cell) return timeTag(stamp, true) + (!event ? '<span class="secondary">' + fallback + "</span>" : "");
  return incidentDate(stamp) + (!event ? " · " + fallback + " (registro antiguo)" : "");
}
function incidentSeverity(severity) {
  if (severity === "info") return badge("Silenciosa");
  return severity === "critical" ? badge("Crítica", "bad") : severity === "warning" ? badge("Aviso", "warn") : badge(severity);
}
function renderIncidentCounts() {
  if (!allowedView("incidents")) return;
  const counts = state.data?.incidents || inbox.counts;
  const total = counts ? counts.open_critical + counts.open_warning : null;
  const open = total == null ? "Incidencias" : number.format(total) + (total === 1 ? " abierta" : " abiertas");
  const critical = counts?.open_critical || 0;
  const breakdown = critical ? number.format(critical) + (critical === 1 ? " crítica" : " críticas") : "";
  const label = counts ? `Incidencias, ${open}${breakdown ? ", " + breakdown : ""}` : "Incidencias, recuento no disponible";
  setCount("#nav-incidents-count", total);
  $("#nav-incidents-count").hidden = total == null;
  $("#nav-incidents-count").classList.toggle("critical-count", critical > 0);
  $("#nav-incidents").setAttribute("aria-label", label);
  $("#nav-incidents").title = label;
  $("#open-incidents").setAttribute("aria-label", label);
  $("#header-incidents-count").textContent = open;
  $("#header-critical").hidden = !critical;
  $("#header-critical").textContent = breakdown;
}
function incidentEntity(item) {
  const entity = item.entity;
  if (entity.kind === "player") {
    const player = state.data?.players.find((p) => p.steam64 === entity.steam64 || p.uid === entity.steam64);
    const steam = player?.steam64 || entity.steam64;
    return { type: "Jugador", name: player?.name || item.evidence?.player_name, id: steam, key: canOpenCard(steam) ? steam : null };
  }
  if (entity.kind === "group") {
    const group = state.data?.groups.find((g) => g.id === entity.id);
    return { type: "Grupo", name: group?.name || item.evidence?.group_name || entity.id, id: entity.id, key: group?.id };
  }
  return { type: "Mod", name: "SimpleGroup" };
}
function incidentFilter() { return $("#incident-states input:checked").value; }
function incidentsPath(filter, severity, limit = 200, serverId = server?.id) {
  const params = new URLSearchParams({ state: filter, limit });
  if (severity) params.set("severity", severity);
  return serverPath("incidents?", serverId) + params;
}
function incidentRows(data) {
  if (!server) return data.incidents;
  // Las incidencias abiertas del agente tienen IDs propios y un formato distinto al del central.
  const rules = { read_only: "mod_read_only", build_blocked: "build_blocked_daily", drop_blocked: "drop_blocked_daily" };
  return data.incidents.map((item) => {
    // El GET central puede traer la evidencia de Chatty como JSON en texto, el POST como objeto.
    if (item.source === "central" && typeof item.evidence === "string" &&
        ["stream_sniping_suspect", "stream_sniping_possible"].includes(item.rule)) {
      try { return { ...item, evidence: JSON.parse(item.evidence) }; }
      catch { return item; } // Conservar los datos originales para «Ver datos».
    }
    if (item.source !== "agent") return item;
    const evidence = item.details || {};
    const entity = evidence.group_id ? { kind: "group", id: evidence.group_id } :
      evidence.steam64 ? { kind: "player", steam64: evidence.steam64 } : { kind: "mod" };
    return { ...item, rule: rules[item.kind] || item.kind, entity, evidence, state: "open" };
  });
}
function renderIncidentRows(incidents) {
  inbox.rows = incidents;
  const filter = incidentFilter();
  const rows = inbox.rows.map((item) => {
    const entity = incidentEntity(item);
    const key = incidentKey(item);
    const busy = inbox.marking.has(key);
    const ignore = canManageIncident(item)
      ? `<div class="actions"><button type="button" class="button small" data-incident-ignore data-focus="ignore:${esc(key)}"
          title="Cierra al instante con la nota «Ignorada a mano»" aria-label="Ignorar ${esc(item.title || incidentRules[item.rule] || item.rule)}"
          aria-busy="${busy}"${busy ? " disabled" : ""}>Ignorar</button></div>`
      : "";
    const count = item.rule === "save_failed" ? item.evidence?.count :
      ["build_blocked_daily", "drop_blocked_daily"].includes(item.rule) ? item.evidence?.total : null;
    const groupLink = item.entity.kind === "group" && entity.key;
    const entityName = groupLink ? `<button type="button" class="row-link" data-incident-group="${esc(entity.key)}" data-focus="incident-group:${esc(key)}" aria-haspopup="dialog">${esc(entity.name)}</button>` :
      playerLink(item.entity.kind === "player" ? entity.id : null, entity.name, "incident-player:" + key);
    return `<tr data-incident="${esc(item.id)}" data-source="${esc(item.source)}"><td>${incidentSeverity(item.severity)}</td>
      <td><button class="row-link" aria-haspopup="dialog" data-focus="incident:${esc(key)}">${esc(incidentRules[item.rule] || item.rule)}</button>${item.rule === "panel_while_playing" ? "" : '<span class="secondary">' + linkedIds(item.title, "incident-title:" + key) + "</span>"}</td>
      <td>${entityName}<span class="secondary">${esc(entity.type)}</span></td>
      <td class="mono">${incidentTime(item, true, true)}</td><td class="mono">${incidentTime(item, false, true)}</td>
      <td class="num">${count == null ? "—" : number.format(count)}</td><td>${badge(incidentStates[item.state] || item.state)}</td>
      <td class="incident-row-actions">${ignore}</td></tr>`;
  }).join("");
  const stateLabel = { open: "abiertas", seen: "vistas", closed: "cerradas" }[filter];
  const emptyLabel = "Sin incidencias " + stateLabel + ($("#incident-severity").value ? " de esta severidad" : "");
  put($("#incidents-body"), rows || `<tr><td class="empty incident-empty" colspan="8">${icon("inbox")}<strong>${emptyLabel}</strong></td></tr>`);
  const count = incidents.length;
  const summary = count === 200 ? "Últimas 200 incidencias" : `${number.format(count)} ${count === 1 ? "incidencia" : "incidencias"}`;
  const info = inbox.counts?.open_info;
  const silent = filter === "open" && info > 0
    ? ` · ${number.format(info)} ${info === 1 ? "silenciosa abierta" : "silenciosas abiertas"} en el servidor (fuera del aviso de cabecera)`
    : "";
  put($("#incidents-list-note"), summary + (filter === "open" ? " · Incluye las marcadas como vistas" : "") + silent + " · Horas en UTC");
}
function renderIncidentSources(data) {
  const { rules, ingest } = data;
  const evaluated = rules.filter((r) => r.available && !r.reason).length;
  const status = { ok: "Lectura correcta", missing: "Sin carpeta de eventos", error: "Error de lectura" }[ingest.status] || "Sin confirmar";
  $("#incidents-evaluated").textContent = data.evaluated_iso ? "Última evaluación · " + incidentDate(data.evaluated_iso) : "Pendiente de evaluación";
  $("#incident-sources-status").textContent = `${evaluated} de ${rules.length} reglas evaluadas · ${status}`;
  const ruleList = rules.map((r) => {
    const label = !r.available ? "No disponible" : r.reason ? "Activa · sin evaluar" : "Activa";
    return `<li><div><span>${esc(incidentRules[r.rule] || r.rule)}</span>${badge(label, r.available && !r.reason ? "good" : "warn")}</div>${r.reason ? '<p class="secondary">' + esc(r.reason) + "</p>" : ""}</li>`;
  }).join("");
  const problem = ingest.status === "missing" ? "Activa m_EventsEnabled en el mod para registrar eventos." : ingest.error;
  put($("#incident-sources-body"), `<section><h3>Reglas de detección</h3><ul>${ruleList}</ul></section>
    <section><h3>Ingesta de eventos</h3>${badge(status, ingest.status === "ok" ? "good" : ingest.status === "error" ? "bad" : "warn")}
      ${problem ? '<p class="secondary">' + esc(problem) + "</p>" : ""}
      ${facts([["Último evento", ingest.last_event ? incidentDate(ingest.last_event) : "Sin eventos registrados"], ["Líneas saltadas", number.format(ingest.skipped)]])}</section>`);
}
function incidentEvidence(item) {
  const e = item.evidence;
  let fields = [];
  switch (item.rule) {
    case "panel_while_playing": {
      const health = { ok: "Disponible", missing: "Ausente", stale: "Sin actualizar", unavailable: unavailable, error: "Error" };
      return facts([["Inicio del solape", cardDate(e.overlap?.first_iso)], ["Última coincidencia", cardDate(e.overlap?.last_iso)],
        ["Duración", e.overlap?.seconds == null ? unavailable : age(e.overlap.seconds)], ["IP", e.ips?.join(", ") || unavailable, true],
        ["Fuentes", e.sources?.join(", ").toUpperCase() || unavailable], ["RCon", health[e.health?.rcon] || e.health?.rcon || unavailable],
        ["Registro ADM", health[e.health?.adm] || e.health?.adm || unavailable],
        ...(e.playing?.length ? [["Cuentas en juego", e.playing.join(", "), false, (ids) => linkedPlayers(ids, "playing:" + item.id)]] : [])]) +
        adminHistory("Sesiones implicadas", e.sessions, (s) => esc(s.session_id) + " · " + esc(s.ip || unavailable) + '<span class="secondary">Inicio · ' + esc(cardDate(s.created_at)) + "</span>") +
        adminHistory("Actividad durante el solape", e.actions, (a) => esc(auditActions[a.action] || a.action) + " · " + esc(cardDate(a.at_iso)) + '<span class="secondary">' + linkedPlayers(a.target || "—", "overlap:" + item.id + ":" + a.at_iso) + "</span>") +
        (e.actions_truncated ? '<p class="meta">Se muestran ' + esc(e.actions?.length) + " de " + esc(e.actions_total) + " acciones.</p>" : "");
    }
    case "panel_while_playing_recent":
      fields = [["Salida del panel", cardDate(e.logout_iso)], ["Entrada al juego", cardDate(e.joined_iso)], ["Sesión", e.session_id, true]];
      break;
    case "mod_read_only": {
      const health = e.health || {};
      fields = [["Archivo de grupos", groupStatusNames[health.status] || health.status], ["Origen", health.source],
        ["Marca de corrupción", health.corrupt_marker == null ? null : health.corrupt_marker ? "Presente" : "Ausente"],
        ["Error de lectura", health.error], ["Arranque en solo lectura", e.event && incidentDate(e.event.at_iso || e.event.t)]];
      break;
    }
    case "save_failed":
      fields = [["Fallos registrados", e.count], ["Primer fallo", incidentDate(e.first_iso)], ["Último fallo", incidentDate(e.last_iso)],
        ["Último mensaje del mod", e.last_detail || e.detail, false, linkedIds]];
      break;
    case "build_blocked_daily":
    case "drop_blocked_daily":
      fields = [["Día (UTC)", e.date], [item.rule === "build_blocked_daily" ? "Intentos de construir o desplegar bloqueados" : incidentRules.drop_blocked_daily, e.total],
        ["Umbral diario", e.threshold], ["Último bloqueo", incidentDate(e.last_iso)]];
      break;
    case "stream_sniping_suspect":
    case "stream_sniping_possible": {
      const labels = window.Chatty?.matchLabels(e);
      if (item.rule === "stream_sniping_possible") {
        const reasons = {
          other_server: "El jugador está en otro servidor que el streamer",
          streamer_offline: "El streamer no estaba conectado",
          no_streamer_steam64: "El canal no tiene Steam64 del streamer",
        };
        const playerServer = e.server_id || item.server_id;
        fields.push(["Motivo", Object.hasOwn(reasons, e.reason) ? reasons[e.reason] : e.reason],
          ["Servidor del jugador", findServer(playerServer)?.name || playerServer]);
        if (e.streamer_server_id) fields.push(["Servidor del streamer", findServer(e.streamer_server_id)?.name || e.streamer_server_id]);
      }
      fields.push(["Canal", e.channel], ["Espectador", e.viewer_login], ["Nick del jugador", e.player_name],
        ["Origen del nick", labels?.source || e.name_source],
        ["Puntuación", e.score == null ? null : e.score >= 0.999 ? "idéntico" : "parecido al " + Math.round(e.score * 100) + " %"],
        ["Regla", e.match_rule === "approx" ? "Coincidencia aproximada" : e.match_rule],
        ["Lista", labels?.mode || e.presence_mode], ["En directo", e.live == null ? "Desconocido" : e.live ? "Sí" : "No"]);
      break;
    }
    case "flag_expiring":
      fields = [["Caducidad", incidentDate(e.expires_iso)], ["Tiempo restante al evaluar", e.hours_left == null ? null : number.format(e.hours_left) + " h"],
        ["Miembros del grupo", e.members], ["Miembros en línea", e.members_online], ["Comprobación", incidentDate(e.checked_iso)]];
      break;
  }
  const known = fields.filter(([, value]) => value != null && value !== "" && value !== "—");
  return known.length ? facts(known) : '<p class="secondary">Sin evidencia detallada para esta regla.</p>';
}
const auditActions = { kick: "Expulsión", ban: "Ban", unban: "Retirada de ban", reset: "Reset de personaje", login: "Acceso", logout: "Salida", dissolve_group: "Disolver grupo", remove_member: "Sacar miembro", order_reconciled: "Orden conciliada", inventory_snapshot: "Foto de inventario", inventory_add: "Añadir objeto", inventory_remove: "Quitar objeto", inventory_cancel: "Cancelar orden" };
const auditResults = { ok: ["Correcto", "good"], error: ["Error", "bad"], fail: ["Fallido", "bad"], locked: ["Bloqueado", "bad"], csrf: ["CSRF inválido", "bad"], pending: ["Pendiente", "warn"], queued: ["En cola", "warn"], cancelled: ["Cancelada", "warn"], unknown: ["Sin confirmar", "warn"] };
Object.assign(auditActions, {
  login_ok: "Acceso correcto", login_failed: "Acceso fallido", login_denied: "Acceso denegado",
  session_start: "Inicio de sesión", session_end: "Fin de sesión", grant: "Conceder permiso", revoke: "Retirar permiso",
  disable: "Deshabilitar cuenta", enable: "Rehabilitar cuenta", card_view: "Consulta de ficha", map_view: "Consulta de mapa",
  player_notes_update: "Notas del jugador",
  emergency_link_created: "Enlace de emergencia", incident_seen: "Incidencia vista", incident_close: "Cierre de incidencia",
  task_create: "Crear tarea", task_edit: "Editar tarea", task_move: "Mover tarea",
  task_delete: "Borrar tarea", task_comment_delete: "Borrar comentario de tarea",
  social_post_create: "Crear publicación", social_post_edit: "Editar publicación", social_post_delete: "Borrar publicación",
  social_post_hide: "Ocultar publicación", social_post_unhide: "Mostrar publicación",
  social_report: "Denunciar publicación", social_report_resolve: "Resolver denuncia",
  social_mute: "Silenciar cuenta en Nexo", social_unmute: "Quitar silencio en Nexo",
});
const endReasons = { logout: "Salió del panel", idle_timeout: "Inactividad", absolute_timeout: "Tope de duración", revoked: "Revocada", disabled: "Cuenta deshabilitada" };
const steamLoginFailures = {
  timeout: "Steam no respondió a tiempo.",
  ns: "La respuesta de Steam no corresponde a OpenID 2.0.",
  redirect: "Steam devolvió una redirección durante la verificación.",
  busy: "Todas las verificaciones de Steam estaban ocupadas.",
};
function renderAudit(entries) {
  put($("#audit-body"), entries.map((e) => {
    const result = auditResults[e.result] || [e.result, ""];
    const actor = linkedPlayers(e.steam64 || e.actor || "—", "actor:" + e.id);
    const provenance = [e.ip, e.session_id].filter(Boolean).join(" · ");
    const scope = server && e.server_id ? `<span class="secondary">${esc(e.server_id)}</span>` : "";
    let detail = e.detail;
    if (e.action === "session_end") detail = endReasons[detail] || detail;
    if (e.action === "login_failed" && Object.hasOwn(steamLoginFailures, detail)) detail = detail + " · " + steamLoginFailures[detail];
    return `<tr><td class="mono">${timeTag(e.at_iso, true)}</td><td>${esc(auditActions[e.action] || e.action)}${scope}</td>
      <td class="mono">${actor}<span class="secondary">${esc(provenance)}</span></td><td class="mono">${linkedPlayers(e.target || "—", "target:" + e.id)}</td><td>${badge(...result)}</td><td>${linkedPlayers(detail || "—", "audit-detail:" + e.id)}</td></tr>`;
  }).join("") || empty(6, "Sin entradas de auditoría."));
}
// La lista es global. Ni el cambio de servidor ni una orden de RCon pendiente
// invalidan esta lectura. Un cambio confirmado en CFTools sí la invalida.
const masterBans = { data: null, controller: null, nextRead: 0, filter: "all" };
function masterBanRow(ban) {
  const { steam64, cftools_id, ban_id, expires_at } = ban;
  const key = "master:" + ban_id, name = ban.name || "Sin nombre";
  const steam = validSteam(steam64);
  const player = steam ? playerLink(steam64, name, key) : /^[0-9a-f]{24}$/.test(cftools_id) ?
    `<a class="row-link" href="https://app.cftools.cloud/profile/${cftools_id}" target="_blank" rel="noopener noreferrer" data-focus="${esc(key)}">${esc(name)}${icon("external")}<span class="sr-only"> (CFTools, nueva pestaña)</span></a>` : esc(name);
  const minutes = Math.ceil((cfTimestamp(expires_at) - Date.now()) / 60000);
  const remaining = !ban.active ? badge("Inactivo") : expires_at == null ? badge("Permanente", "warn") :
    Number.isFinite(minutes) ? duration(Math.max(0, minutes)) : "—";
  const account = steam ? steamProfileLink(steam64, key + ":steam") : cftools_id ? "CFTools · " + esc(cftools_id) : "—";
  const copy = !steam && cftools_id ? `<button type="button" class="button small" data-copy-id="${esc(cftools_id)}" data-focus="${esc(key)}:copy" aria-label="Copiar ID de CFTools de ${esc(name)}">Copiar ID</button>` : "";
  return `<tr${ban.active ? "" : ' class="ban-inactive"'}><td>${player}<span class="secondary mono">${account}</span></td>
    <td>${esc(ban.reason || "Sin motivo indicado")}</td><td>${remaining}</td><td>${cfTime(ban.created_at)}</td>
    <td><div class="actions">${copy}${revokeButton(ban, "master:")}</div></td></tr>`;
}
function renderMasterRows() {
  const { data, filter } = masterBans;
  const body = $("#cf-ban-body"), toggle = $("#cf-inactive");
  const bans = data?.bans || [], active = bans.filter((ban) => ban.active);
  const inactive = bans.length - active.length;
  const visible = toggle.checked ? bans : active;
  const term = $("#cf-ban-search").value.toLocaleLowerCase().trim();
  const matches = visible.filter((ban) =>
    (filter === "all" || (ban.expires_at == null ? "permanent" : "temporary") === filter) &&
    [ban.name || "Sin nombre", ban.steam64, ban.cftools_id, ban.reason].some((value) => String(value ?? "").toLocaleLowerCase().includes(term)));
  $("#cf-ban-count").textContent = data ? number.format(active.length) + (active.length === 1 ? " activo" : " activos") : "—";
  $("#cf-ban-tools").hidden = !bans.length;
  setCount("#cf-inactive-count", inactive);
  toggle.parentElement.hidden = !inactive;
  for (const button of $$("#cf-ban-tools [data-filter]")) button.setAttribute("aria-pressed", String(filter === button.dataset.filter));
  $("#cf-ban-results").textContent = number.format(matches.length) + " de " + number.format(visible.length);
  let rows = matches.map(masterBanRow).join("");
  if (!rows && visible.length) rows = empty(5, "Sin coincidencias.");
  if (!rows && data && $("#cf-ban-status").hidden) rows = empty(5, inactive ? "Sin baneos activos en CFTools." : "Sin baneos en CFTools.");
  body.closest(".table-wrap").hidden = !rows;
  put(body, rows);
}
function renderMasterBans(data, error) {
  const card = $("#cf-banlist"), status = $("#cf-ban-status");
  const hadFocus = card.contains(document.activeElement);
  const stale = error && masterBans.data && transientCfError(error);
  if (!stale) masterBans.data = data?.configured && data.unknown === false && Array.isArray(data.bans) ? data : null;
  let message = "", detail = "", hint = "", tone = "", retry = false;
  if (error) {
    const wait = error.status === 429 || error.message === "CFTools pide esperar";
    message = wait ? "CFTools pide esperar. Vuelve a intentarlo en unos instantes." : cfError(error);
    if (stale) message = "Sin actualizar · " + message;
    tone = wait || stale ? "warn" : "error";
    retry = true;
  } else if (data?.configured === false) {
    message = "No hay lista de baneos de CFTools configurada en el central.";
  } else if (!masterBans.data) {
    message = "CFTools no devuelve la lista de baneos ahora mismo.";
    detail = (data?.detail || "").replace(/^CFTools no devuelve la lista de baneos ahora mismo[. …]*/i, "");
    hint = "El fallo de la consulta no modifica los baneos de CFTools. Para comprobar un jugador, abre su ficha o búscalo en CFTools.";
    tone = "warn";
    retry = true;
  }
  if (data?.truncated || masterBans.data?.truncated) {
    message += (message ? " " : "") + "La lista de CFTools está incompleta.";
    hint ||= "Algunos baneos pueden no aparecer aquí. Comprueba el jugador concreto desde su ficha.";
    tone ||= "warn";
  }
  status.className = "notice " + tone;
  put(status.firstElementChild, `<strong>${esc(message)}</strong>${detail ? ` <small>${esc(detail)}</small>` : ""}${hint ? `<p>${esc(hint)}</p>` : ""}`);
  $("#cf-ban-retry").hidden = !retry;
  status.hidden = !message;
  renderMasterRows();
  if (hadFocus && (!card.contains(document.activeElement) || !document.activeElement.getClientRects().length)) {
    recoverFocus($("#cf-banlist-title"));
  }
}
function masterBansBusy(busy) {
  const retry = $("#cf-ban-retry");
  if (busy) $("#cf-banlist").setAttribute("aria-busy", "true");
  else $("#cf-banlist").removeAttribute("aria-busy");
  retry.setAttribute("aria-disabled", String(busy));
  retry.textContent = busy ? "Cargando…" : "Reintentar";
}
function invalidateMasterBans() {
  invalidateServerBans();
  masterBans.controller?.abort();
  masterBans.controller = null;
  masterBans.nextRead = 0;
  masterBansBusy(false);
  if (state.tab === "bans") loadMasterBans(true);
}
async function loadMasterBans(force = false) {
  if (!server || !has("players.ban") || masterBans.controller || (!force && performance.now() < masterBans.nextRead)) return;
  const controller = masterBans.controller = new AbortController();
  $("#cf-banlist").hidden = false;
  masterBansBusy(true);
  try {
    const data = await request("/api/cftools/banlist", undefined, "GET", controller.signal);
    if (!controller.signal.aborted) renderMasterBans(data);
  } catch (error) {
    if (!controller.signal.aborted) renderMasterBans(null, error);
  } finally {
    if (!controller.signal.aborted) {
      masterBans.controller = null;
      masterBans.nextRead = performance.now() + CF_POLL_MS;
      masterBansBusy(false);
    }
  }
}
function renderBans(data, error) {
  state.bans = data;
  state.bansRcon = data ? true : error?.status === 503 ? false : null;
  renderHealth();
  notice($("#bans-status"), error ? (error.status === 503 ? "RCon sin conexión. No se puede consultar la lista de bans." : "No se pudo cargar la lista de bans. " + error.message) : "");
  setCount("#guid-count", data?.guid_bans.length);
  setCount("#ip-count", data?.ip_bans.length);
  const remaining = (ban) => `<td class="nowrap">${ban.minutes_left === null ? badge("permanente", "warn") : esc(duration(ban.minutes_left))}</td>`;
  const guidRows = data?.guid_bans.map((b) => `<tr><td>${playerLink(b.steam64, b.name || (b.steam64 ? "Sin nombre" : "Sin identificar"), "ban:" + b.guid)}<span class="secondary mono">${steamProfileLink(b.steam64 || "—", "ban-steam:" + b.guid)}</span></td>
    <td class="mono">${esc(b.guid)}</td>${remaining(b)}<td>${linkedIds(b.reason || "—", "ban-reason:" + b.guid)}</td>
    <td><button class="button small danger nowrap" data-unban="${esc(b.guid)}" data-focus="unban:${esc(b.guid)}">Quitar ban</button></td></tr>`).join("");
  const ipRows = data?.ip_bans.map((b) => `<tr><td class="mono">${esc(b.ip)}</td>${remaining(b)}<td>${linkedIds(b.reason || "—", "ban-reason:" + b.ip)}</td></tr>`).join("");
  put($("#guid-body"), guidRows || empty(5, error ? "Lista por GUID no disponible." : "Sin bans por GUID.", !!error));
  put($("#ip-body"), ipRows || empty(3, error ? "Lista por IP no disponible." : "Sin bans por IP.", !!error));
}
function actionButton(action, label, key, blocked = "") {
  const perm = { ban: "players.ban", kick: "players.kick", reset: "players.reset", remove: "groups.manage", dissolve: "groups.manage" }[action];
  if (!has(perm) || (server && !["ban", "kick"].includes(action))) return "";
  return `<button type="button" class="button small danger" data-action="${action}" data-id="${esc(key)}" data-focus="${esc(action + ":" + key)}"${blocked ? ' disabled title="' + esc(blocked) + '"' : ""}>${esc(label)}</button>`;
}
function rconGate(steam) {
  if (!steam) return "Steam64 desconocido";
  if (!server && !state.data?.health.rcon.ok) return "RCon sin conexión confirmada";
  return "";
}
const channelOff = "Canal de admin inactivo. Activa m_AdminQueueEnabled en config.json del mod.";
function storageBreakdown(counts, emptyText) {
  const entries = Object.entries(counts ?? {});
  return entries.length ? facts(entries.map(([name, count]) => [name, reading(count)])) : '<p class="secondary">' + esc(emptyText) + "</p>";
}
function storageDetail(group) {
  const storage = groupStorage(group);
  const title = '<h3 id="storage-title">Almacenes</h3>';
  if (!storage) return title + "<p>" + noStorage + "</p>";

  const stamp = Date.parse(storage.scanned_at);
  const scan = Number.isFinite(stamp)
    ? `<time datetime="${esc(storage.scanned_at)}" title="${esc(storage.scanned_at)}">Escaneado hace ${age(Math.max(0, (Date.now() - stamp) / 1000))}</time>`
    : "Sin fecha de escaneo";
  const classes = $("#storage-classes");
  const keepOpen = classes?.open && classes.dataset.group === group.id;
  const unbound = storage.vehicles_unbound;
  return `<div class="storage-heading">${title}<span class="meta">${scan}</span></div>
    <dl class="storage-totals">
      <div><dt>Desplegados</dt><dd>${reading(storage.deployed_total)}</dd></div>
      <div><dt>Huertos</dt><dd>${reading(storage.garden_total)}</dd></div>
      <div><dt>Vehículos</dt><dd>${reading(storage.vehicles_total)}</dd></div>
    </dl>
    <h4>Por categoría</h4>${storageBreakdown(storage.by_category, "Sin categorías.")}
    <details id="storage-classes" data-group="${esc(group.id)}"${keepOpen ? " open" : ""}><summary id="storage-classes-toggle">Ver por clase</summary>
      ${storageBreakdown(storage.by_type, "Sin clases desplegadas.")}</details>
    <h4>Vehículos por tipo</h4>${storageBreakdown(storage.vehicles_by_type, "Sin vehículos por tipo.")}
    ${unbound > 0 ? '<p class="notice warn">' + icon("alert") + reading(unbound) + (unbound === 1 ? " vehículo sin vincular" : " vehículos sin vincular") + "</p>" : ""}`;
}
function groupDetail(g) {
  const gate = server || state.data.admin_channel.alive ? "" : channelOff;
  const members = g.members.map((m) => {
    const leader = m.steam64 === g.leader_uid;
    return `<li><span class="member-name">${playerLink(m.steam64, m.name || "Sin nombre", "member:" + m.steam64)}</span> ${connection(onlineOf(m))}
      <span class="secondary mono">${steamProfileLink(m.steam64 || "Steam64 desconocido", "member-steam:" + m.steam64)}</span>
      <span class="secondary">${leader ? "Líder" : "Miembro"} · Alta: ${esc(whenJoined(m.join_uptime_ms))}</span>
      <div class="actions">${actionButton("ban", "Banear", m.steam64, rconGate(m.steam64))}
      ${actionButton("remove", "Sacar del grupo", m.steam64, gate || (!m.steam64 && "Steam64 desconocido"))}</div></li>`;
  }).join("");
  return `<h2 id="detail-title">${esc(g.name)}</h2><p class="secondary mono">${esc(g.id)}</p>` +
    facts([["Líder", g.leader_name || "", false, (name) => g.leader_uid ? playerLink(g.leader_uid, name, "group-leader:" + g.id) : esc(name || "Sin líder")],
      ["Miembros", g.member_count], ["En línea", state.data.health.rcon.ok ? g.members_online : "Sin confirmar"],
      ["Nivel", g.tier], ["Desplegables", g.deployed_count + " / " + (g.deploy_limit ?? "—")], ["Parcelas", g.garden_plot_count],
      ["Vehículos protegidos", g.vehicles], ["Bandera (X, altura, Z)", position(g.flag_position), true]]) +
    (server ? "" : '<section class="group-storage" aria-labelledby="storage-title">' + storageDetail(g) + "</section>") +
    `<h3>Miembros del grupo</h3><ul class="member-list">${members || '<li class="muted">Sin miembros.</li>'}</ul>
      ${!server && has("groups.manage") ? '<h3>Administración del grupo</h3><div class="actions">' + actionButton("dissolve", "Disolver grupo", g.id, gate) + "</div>" : ""}
      ${has("groups.manage") && gate ? '<p class="secondary">' + esc(gate) + "</p>" : ""}`;
}
const unavailable = "No disponible";
const validSteam = (steam) => typeof steam === "string" && /^7656119\d{10}$/.test(steam);
function canOpenCard(steam) {
  return validSteam(steam) && (allowedView("players") || (!server && steam === state.me?.steam64));
}
function playerLink(steam, label, focus, entry, query) {
  const name = query ? eventHighlight(label, query) : esc(label || "Sin nombre");
  const allowed = canOpenCard(steam);
  if (entry && !allowed) return `<span class="event-player" title="${validSteam(steam) ? permissionMessage() : unidentifiedHint}">${name}</span>`;
  const card = allowed ? `<button type="button" class="row-link" data-card="${esc(steam)}" data-focus="${esc(focus)}" aria-haspopup="dialog">${name}</button>` : name;
  return !label && steam ? card + " · " + steamProfileLink(steam, focus + ":steam") : card;
}
// Actor y destino pueden venir como Steam64 a secas o dentro de una etiqueta de auditoría.
function linkedPlayers(value, focus) {
  return linkedIds(value, focus, (steam, key) => {
    const profile = steamProfileLink(steam, key);
    if (!canOpenCard(steam)) return profile;
    const name = snapshotPlayers.get(steam)?.name;
    return playerLink(steam, name || steam, key + ":card") + (name ? " · " + profile : "");
  });
}
function cardDate(value) {
  return value == null ? unavailable : incidentDate(typeof value === "number" ? new Date(value * 1000).toISOString().replace(/\.\d{3}Z$/, "Z") : value);
}
function cardBlock(title, glyph, body, wide = false) {
  return `<section class="card character-block${wide ? " wide" : ""}"><h3>${icon(glyph)}${esc(title)}</h3>${body}</section>`;
}
const missingBlock = '<p class="muted">No disponible</p>';
function savedEquipment(photo) {
  if (!photo) return missingBlock;
  function itemRow(item, slot) {
    const children = (item.attachments || []).map((a) => itemRow(a, inventorySlot(a)))
      .concat((item.cargo?.items || []).map((cell) => itemRow(cell.item, "Carga")));
    const health = inventoryHealth(item), quantity = inventoryQuantity(item);
    const metrics = [health && "Salud " + health, quantity && "Cantidad " + quantity].filter(Boolean);
    const title = `<span class="gear-slot">${esc(slot)}</span> <b>${esc(item.type)}</b>${metrics.length ? ' <small>' + esc(metrics.join(" · ")) + "</small>" : ""}`;
    return children.length ? `<li><details><summary>${title}</summary><ul>${children.join("")}</ul></details></li>` : "<li>" + title + "</li>";
  }
  const doc = photo.items;
  const items = (doc?.hands ? [itemRow(doc.hands, "Manos")] : []).concat((doc?.attachments || []).map((item) => itemRow(item, inventorySlot(item))));
  const stamp = cardDate(photo.taken_at);
  const source = { live: "Capturada en vivo", disconnect: "Al desconectar" }[photo.source] || unavailable;
  // BRIEF v2.1: la foto guardada puede venir de StorageLogger o de SimpleGroup.
  const modNames = { storagelogger: "StorageLogger", simplegroup: "SimpleGroup" };
  const mod = photo.source_mod ? " · " + esc(modNames[photo.source_mod] || photo.source_mod) : "";
  const note = photo.stale ? badge("Última foto, del " + stamp, "warn") : esc(stamp);
  return `<p class="equipment-stamp">${note}<span class="meta">${esc(source)}${mod} · ${esc(photo.count ?? unavailable)} objetos</span></p>` +
    (photo.truncated ? '<p class="notice warn">El mod ha recortado esta foto.</p>' : "") +
    (items.length ? '<ul class="gear-list">' + items.join("") + "</ul>" : '<p class="muted">Sin objetos en la foto.</p>');
}
function disconnectPoint(card) {
  const last = card.last_disconnect;
  if ((!card.self && !has("map.view")) || !Array.isArray(last?.pos) || !last.pos.every(Number.isFinite) || last.pos.length !== 3) return null;
  // El ADM escribe X, Z, altura. La foto del mod usa el vector de mundo X, altura, Z.
  return { x: last.pos[0], z: last.pos[last.source === "adm" ? 1 : 2] };
}
function disconnectBlock(card) {
  const last = card.last_disconnect;
  if (!last) return missingBlock;
  const point = disconnectPoint(card);
  const source = { adm: "Registro ADM", snapshot: "Foto guardada" }[last.source] || unavailable;
  const map = point ? '<figure class="local-map"><canvas id="card-map" width="640" height="240" aria-hidden="true"></canvas><figcaption id="card-map-caption" class="meta">Rejilla · 500 m por cuadro</figcaption></figure>' : "";
  return `<p class="disconnect-date">${esc(cardDate(last.at))}<span class="secondary">${esc(source)}</span></p>${map}` +
    '<p class="secondary">Posición · <span class="mono">' + (point ? esc("X " + number.format(point.x) + " · Z " + number.format(point.z)) : unavailable) + "</span></p>";
}
let cardTerrain = null, cardTerrainFor = "";
async function drawCardMap(card) {
  const canvas = $("#card-map"), point = disconnectPoint(card);
  if (!canvas || !point) return;
  const ctx = canvas.getContext("2d"), w = canvas.width, h = canvas.height;
  const scale = w / 4000, left = Math.floor(point.x / 500) * 500 - 1750, north = Math.ceil(point.z / 500) * 500 + 500;
  function draw(terrain) {
    const colors = getComputedStyle(canvas);
    ctx.fillStyle = colors.backgroundColor;
    ctx.fillRect(0, 0, w, h);
    if (terrain?.bitmap) ctx.drawImage(terrain.bitmap, -left * scale, (north - terrain.size) * scale, terrain.size * scale, terrain.size * scale);
    ctx.strokeStyle = terrain?.bitmap ? "rgba(255,255,255,.48)" : colors.borderTopColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = Math.ceil(left / 500) * 500; (x - left) * scale <= w; x += 500) {
      ctx.moveTo((x - left) * scale, 0); ctx.lineTo((x - left) * scale, h);
    }
    for (let z = Math.floor(north / 500) * 500; (north - z) * scale <= h; z -= 500) {
      ctx.moveTo(0, (north - z) * scale); ctx.lineTo(w, (north - z) * scale);
    }
    ctx.stroke();
    ctx.fillStyle = colors.backgroundColor; ctx.fillRect(9, 8, 39, 29);
    ctx.fillStyle = colors.color; ctx.font = "18px sans-serif"; ctx.fillText("↑ N", 14, 29);
    const px = (point.x - left) * scale, py = (north - point.z) * scale;
    ctx.beginPath(); ctx.arc(px, py, 12, 0, Math.PI * 2);
    ctx.fillStyle = colors.color; ctx.fill(); ctx.strokeStyle = colors.backgroundColor; ctx.lineWidth = 4; ctx.stroke();
  }
  draw(null);
  if (!has("map.view")) return;
  if (!cardTerrain || cardTerrainFor !== (server?.id || "")) {
    cardTerrainFor = server?.id || "";
    cardTerrain = (async () => {
      const meta = state.map || await request(serverPath("map"));
      let image = meta.has_image ? await readBitmap(serverPath("map/image")) : {};
      if (!image.bitmap && portableWorld()) image = await readBitmap("/__client/map.png");
      return image.bitmap ? { size: meta.world_size, bitmap: image.bitmap } : null;
    })().catch(() => { cardTerrain = null; return null; });
  }
  const terrain = await cardTerrain;
  if (canvas.isConnected && state.selected?.card === card) {
    draw(terrain);
    $("#card-map-caption").textContent = terrain?.bitmap ? "Imagen del terreno · 500 m por cuadro" : "Rejilla · 500 m por cuadro";
  }
}
function adminHistory(title, rows, renderRow) {
  if (rows == null) return "";
  return '<details class="history-list"><summary>' + esc(title) + ' <span class="count">' + rows.length + "</span></summary>" +
    (rows.length ? "<ul>" + rows.map((row) => "<li>" + renderRow(row) + "</li>").join("") + "</ul>" : '<p class="meta">Sin registros.</p>') + "</details>";
}
function cardAdmin(admin) {
  let html = "";
  if (Object.hasOwn(admin, "build_blocked_30d")) html += facts([["Colocaciones y objetos soltados bloqueados en 30 días", admin.build_blocked_30d ?? unavailable]]);
  html += adminHistory("Incidencias", admin.incidents, (row) =>
    `<button type="button" class="row-link" data-card-incident="${esc(row.id)}" data-focus="card-incident:${esc(row.id)}" aria-haspopup="dialog">${esc(incidentRules[row.rule] || row.title)}</button> · ${esc(incidentStates[row.state] || row.state)}<span class="secondary">${esc(incidentTime(row, false))}</span>`);
  html += adminHistory("Actividad en el panel", admin.admin_actions, (row) => esc(auditActions[row.action] || row.action) + " · " + esc(auditResults[row.result]?.[0] || row.result) + '<span class="secondary">' + esc(cardDate(row.at_iso)) + (row.target ? " · " + linkedPlayers(row.target, "card-action:" + row.id) : "") + "</span>");
  html += adminHistory("Operaciones de inventario", admin.inventory_ops, (row) => esc(inventoryActionNames[row.action] || auditActions[row.action] || row.action) + " · " + esc(auditResults[row.result]?.[0] || row.result) + '<span class="secondary">' + esc([row.item_type, cardDate(row.finished_iso || row.at_iso)].filter(Boolean).join(" · ")) + "</span>");
  return cardBlock("Administración", "sliders", html, true);
}
function cardActions(card) {
  const player = state.data?.players.find((p) => p.steam64 === card.steam64);
  const rcon = rconGate(card.steam64);
  const resetGate = rcon || (state.data?.health.reset_mode === "pending" && "Pendiente de verificación") ||
    (card.online === true && "El jugador debe estar desconectado") || (!player?.in_players_db && "Se requiere un personaje en players.db") ||
    (player?.last_event?.kind !== "disconnected" && "Se requiere una desconexión confirmada en el ADM");
  const controls = [
    ["ban", "Banear", rcon], ["kick", "Echar del servidor", rcon || (!card.online && "Se requiere un jugador en línea")],
    ["reset", "Resetear personaje", resetGate],
  ].filter(([verb]) => card.actions.includes(verb)).map(([verb, label, gate]) => actionButton(verb, label, card.steam64, gate)).join("");
  return controls ? '<div class="actions character-actions">' + controls + "</div>" : "";
}
function characterSummary(card) {
  const g = card.group, s = card.stats;
  const group = g ? facts([["Nombre", g.name || unavailable], ["Rol", roleNames[g.role] || g.role || unavailable], ["Nivel", g.tier ?? unavailable], ["ID", g.id || unavailable, true]]) : missingBlock;
  const stats = s ? facts([["Conexiones en 30 días", s.connections_30d ?? unavailable], ["Tiempo en 30 días", s.played_seconds_30d == null ? unavailable : age(s.played_seconds_30d)],
    ["Tiempo total", s.played_seconds_total == null ? unavailable : age(s.played_seconds_total)], ["Primer registro", cardDate(s.first_seen)], ["Última actividad", cardDate(s.last_seen)],
    ["Nombres registrados", s.names?.join(", ") || unavailable]]) +
    '<p class="coverage">' + esc(s.coverage_since ? "Sin datos antes de " + cardDate(s.coverage_since) : "Inicio de cobertura no disponible.") + "</p>" : missingBlock;
  return '<div class="character-grid">' + cardBlock("Última desconexión", "map", disconnectBlock(card)) + cardBlock("Grupo", "layers", group) +
    (Object.hasOwn(card, "equipment") ? cardBlock("Equipo guardado", "backpack", savedEquipment(card.equipment)) : "") +
    cardBlock("Estadísticas", "pulse", stats) + (card.admin ? cardAdmin(card.admin) : "") + "</div>" + cardActions(card);
}
async function openCftools(button) {
  const steam = button.dataset.cftools;
  if (state.me.cftools !== true || !validSteam(steam) || button.hasAttribute("aria-busy")) return;
  const warning = button.closest(".self-account, #detail-overview").querySelector(".cftools-error");
  notice(warning, "");
  // Reservamos la pestaña en el gesto de usuario. Con window.open(..., "noopener")
  // no tendríamos referencia para navegarla o cerrarla si falla la consulta.
  const tab = window.open("about:blank", "_blank");
  if (!tab) { notice(warning, "Permite las ventanas emergentes para abrir CFTools."); return; }
  tab.opener = null;
  const page = tab.document;
  page.title = page.body.textContent = "Consultando CFTools…";
  button.setAttribute("aria-busy", "true");
  try {
    const { url } = await request("/api/cftools/" + steam);
    if (typeof url !== "string" || !url.startsWith("https://app.cftools.cloud/")) throw new Error("URL de CFTools no válida.");
    if (tab.closed || !page.defaultView) return;
    const link = page.createElement("a");
    link.rel = "noopener noreferrer";
    link.href = url;
    link.click();
  } catch (error) {
    if (!tab.closed && page.defaultView) tab.close();
    notice(warning, error.status === 404 ? "CFTools no conoce esta cuenta" : error.message);
  } finally { button.removeAttribute("aria-busy"); }
}
function cftoolsButton(steam) {
  return state.me.cftools === true && validSteam(steam) ?
    `<button type="button" class="button small" data-cftools="${esc(steam)}" data-focus="cftools:${esc(steam)}" aria-label="Abrir perfil de CFTools en otra pestaña">CFTools${icon("external")}</button>` : "";
}
function characterName(steam, ...names) {
  return names.find((name) => name && name !== steam && name !== "Sin nombre") || "Sin nombre";
}
function profileSteam(steam, focus) {
  const copy = validSteam(steam) ? `<button type="button" class="button small" data-copy-id="${esc(steam)}" data-focus="${esc(focus)}:copy" aria-label="Copiar Steam64">Copiar</button>` : "";
  return `<div class="profile-steam">${steamProfileLink(steam, focus)}${copy}</div>`;
}
function profileAvatar(steam, player, account, emblem = true) {
  const own = !account?.alt && steam === state.me.steam64;
  return steamAvatar((!account?.hidden && player?.avatar_url) || account?.avatar_url || (own && state.me.avatar_url), emblem);
}
function profileAlias(notes) {
  if (!notes?.alias) return "";
  const alias = notes.alias.startsWith("@") ? notes.alias : "@" + notes.alias;
  return `<bdi class="profile-alias">${esc(alias)}</bdi>`;
}
function characterHero(steam, name, badges, account, player) {
  const label = account && (account.alt ? "Cuenta alternativa" : "Cuenta principal");
  const emptyAccount = account && !account.player;
  const steamName = player?.steam_name;
  const shortcut = cftoolsButton(steam);
  return `<div class="character-hero">${profileAvatar(steam, player, account)}<div>
    ${account ? '<p class="meta">' + label + "</p>" : ""}<h2${account ? "" : ' id="detail-title"'}>${esc(characterName(steam, name, account?.name, account?.steam_name))}</h2>
    ${profileAlias(player?.notes)}
    ${profileSteam(steam, "card-steam:" + steam)}
    ${steamName && steamName !== name && steamName !== steam ? `<p class="meta">Steam · ${esc(steamName)}</p>` : ""}
    ${emptyAccount ? '<p class="muted">No tienes personaje en este servidor todavía</p>' : ""}
    <div class="character-badges">${badges}${shortcut}</div></div></div>` +
    (shortcut ? '<p class="notice error cftools-error" role="alert" hidden></p>' : "");
}
function characterOverview(card, account) {
  if (!card) return characterHero(account.steam64, "", "", account);
  const alive = card.alive == null ? badge("Vida · No disponible") : card.alive ? badge("Vivo", "good") : badge("Muerto", "bad");
  const online = card.online == null ? badge("Conexión · No disponible") : connection(card.online);
  return characterHero(account?.steam64 || card.steam64, card.name || card.steam_name, alive + online, account, card) +
    '<p class="uid-line">UID de DayZ <span class="mono">' + esc(card.uid || unavailable) + "</span></p>";
}
// Estadísticas del servidor. Una cifra ausente y un cero se presentan de forma distinta.
const cfDate = new Intl.DateTimeFormat("es-ES", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC",
});
function cfTimestamp(value) {
  if (typeof value === "number") return value * 1000;
  if (typeof value !== "string" || !value) return NaN;
  // El servidor también puede devolver la hora UTC sin el sufijo Z.
  return Date.parse(/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?$/.test(value) ? value + "Z" : value);
}
function cfTime(value) {
  const date = new Date(cfTimestamp(value));
  if (!Number.isFinite(date.getTime())) return "—";
  return `<time datetime="${date.toISOString()}">${esc(cfDate.format(date))} UTC</time>`;
}
function expiry(value) { return value == null ? "Permanente" : "Hasta " + cfTime(value); }
function played(seconds) {
  return reading(seconds, (s) => {
    const minutes = Math.floor(s % 3600 / 60);
    return s < 3600 ? age(s) : number.format(Math.floor(s / 3600)) + " h" + (minutes ? " " + minutes + " min" : "");
  });
}
function metres(value) { return reading(value, (m) => number.format(m) + " m"); }
const unknownBan = "Estado de baneo desconocido (CFTools no responde)";
const unknownAccountBan = "Estado de baneo desconocido: CFTools aún no conoce esta cuenta (se registra al entrar en un servidor con CFTools)";
function revokeButton(ban, prefix = "") {
  const id = ban.ban_id;
  return has("players.ban") && ban.active === true && typeof id === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(id) ?
    `<button type="button" class="button small danger" data-revoke="${esc(id)}" data-focus="${prefix}revoke:${esc(id)}" aria-haspopup="dialog">Revocar</button>` : "";
}
function banLine(ban, canRevoke) {
  const revoke = canRevoke ? revokeButton(ban) : "";
  return `<span><b>${esc(ban.reason || "Sin motivo indicado")}</b> · ${expiry(ban.expires_at)}</span>${revoke}`;
}
function showPlayerStatus(view, overview, history) {
  const { status, bans, steam } = view;
  const unknown = view.bansUnknown || view.statusUnknown || status?.ban === "unknown";
  const active = status?.ban?.active ? status.ban : bans.find((ban) => ban.active);
  // Solo cruzar por ID o por coincidencia inequívoca de motivo y fecha si la ficha oculta el ID.
  const matches = active ? bans.filter((ban) => ban.active && (active.ban_id ? ban.ban_id === active.ban_id :
    ban.reason === active.reason && ban.expires_at === active.expires_at)) : [];
  const primary = matches.length === 1 ? matches[0] : active;
  const canRevoke = !unknown && overview.id === "detail-overview" && has("players.ban");
  const rows = [];
  if (unknown) {
    const previous = primary || view.lastBan;
    rows.push(`<div class="notice warn cf-unknown">${icon("alert")}<span>${view.cfUnknownAccount && !view.statusUnknown && !view.bansUnknown ? unknownAccountBan : unknownBan}${previous ?
      `<small>Sin actualizar · Último baneo conocido · ${banLine(previous, false)}</small>` : ""}</span></div>`);
  } else {
    // Una lectura vacía no invalida el último baneo mientras quede otra respuesta pendiente.
    if (primary || (!view.loadingStatus && !view.loadingBans)) view.lastBan = primary;
    if (primary) rows.push(`<div class="notice error cf-banned">${badge("Baneado", "bad")}${banLine(primary, canRevoke)}</div>`);
  }
  for (const list of entryLists) {
    const item = status?.[list.key];
    if (item) rows.push(`<div class="cf-access">${badge(list.label, "good")}<span>${expiry(item.expires_at)}${item.comment && has(list.perm) ? " · " + esc(item.comment) : ""}</span></div>`);
    const button = overview.querySelector(`[data-list="${list.key}"]`);
    if (!button) continue;
    button.disabled = !status || !Object.hasOwn(status, list.key) || (!item && !!view.partial);
    button.title = view.disabled ? "CFTools no está configurado en este servidor." :
      button.disabled && view.partial ? "Datos parciales. Comprueba el acceso en la lista." :
      button.disabled ? "Acceso pendiente de confirmar en CFTools." : "";
    button.removeAttribute(item ? "data-add-entry" : "data-remove-entry");
    button.setAttribute(item ? "data-remove-entry" : "data-add-entry", list.key);
    put(button, icon(list.glyph) + (item ? list.remove : list.add));
  }
  put(overview.querySelector(".cf-status"), rows.join(""));
  const others = bans.filter((ban) => ban !== primary);
  const expanded = history.querySelector("details")?.open;
  put(history, others.length ? `<details class="cf-history"><summary data-focus="history:${esc(steam)}">Historial de baneos en CFTools (${others.length})</summary>
    <ul>${others.map((ban) => `<li>${badge(ban.active ? "Activo" : "Inactivo", ban.active ? "bad" : "")}${banLine(ban, canRevoke)}</li>`).join("")}</ul></details>` : "");
  if (expanded && history.firstElementChild) history.firstElementChild.open = true;
}
const zoneLabels = {
  head: "Cabeza", brain: "Cerebro", torso: "Torso", leftarm: "Brazo izq.", rightarm: "Brazo der.",
  lefthand: "Mano izq.", righthand: "Mano der.", leftleg: "Pierna izq.", rightleg: "Pierna der.",
  leftfoot: "Pie izq.", rightfoot: "Pie der.", "": "Sin zona",
};
function zoneFigure(zones, total) {
  // Dibujo propio. Las extremidades incluyen manos y pies, el torso no incluye impactos sin zona.
  const shade = (...keys) => {
    const n = keys.reduce((sum, key) => sum + (zones.get(key) || 0), 0);
    return (.1 + .9 * Math.sqrt(n / total)).toFixed(3);
  };
  return `<svg class="zone-figure" viewBox="0 0 56 120" fill="currentColor" aria-hidden="true">
    <ellipse cx="28" cy="10" rx="8" ry="9" fill-opacity="${shade("head", "brain")}"/>
    <path d="M22 20h12l7 4-2 17-2 10 2 10H17l2-10-2-10-2-17Z" fill-opacity="${shade("torso")}"/>
    <path d="M13 25 8 29 5 48 1 66l5 2 7-20 2-9Z" fill-opacity="${shade("rightarm", "righthand")}"/>
    <path d="m43 25 5 4 3 19 4 18-5 2-7-20-2-9Z" fill-opacity="${shade("leftarm", "lefthand")}"/>
    <path d="M17 63h10l-1 24-4 26v5H12l4-7V89Z" fill-opacity="${shade("rightleg", "rightfoot")}"/>
    <path d="M39 63H29l1 24 4 26v5h10l-4-7V89Z" fill-opacity="${shade("leftleg", "leftfoot")}"/>
  </svg>`;
}
function zoneBars(zones, total) {
  if (!total) return '<p class="muted">Sin impactos registrados.</p>';
  const ordered = [...zones].sort(([a, x], [b, y]) => Number(!a) - Number(!b) || y - x);
  const bars = ordered.map(([key, count]) => {
    const label = Object.hasOwn(zoneLabels, key) ? zoneLabels[key] : key;
    const attr = !key ? ' class="no-zone" title="Impactos sin zona anatómica registrada"' :
      ["head", "brain"].includes(key) ? ' class="zone-head"' : "";
    return `<div${attr}><dt>${esc(label)}</dt><dd><meter aria-hidden="true" min="0" max="${total}" value="${count}"></meter>
      <b>${reading(count)}</b><span>${Math.round(100 * count / total)} %</span></dd></div>`;
  }).join("");
  return `<div class="zone-summary">${zoneFigure(zones, total)}<dl class="zone-bars">${bars}</dl></div>`;
}
const weaponColumns = [
  ["kills", "Bajas", "bajas"], ["hits", "Impactos", "imp."], ["damage", "Daño", "daño"], ["longest_kill_m", "Baja más larga", "máx."],
];
function weaponStats(items, { steam, order, expanded }) {
  const title = '<h3 class="profile-label">Armas más usadas</h3>';
  if (!items.length) return title + '<p class="muted">Sin armas registradas.</p>';
  // El servidor elige las primeras 15 por bajas. El orden local nunca modifica ese conjunto.
  const top = items.slice(0, 15).sort((a, b) => (b[order] ?? -1) - (a[order] ?? -1));
  const options = weaponColumns.map(([key, label]) => `<option value="${key}"${key === order ? " selected" : ""}>${label}</option>`);
  const headers = weaponColumns.map(([key, label]) => `<th scope="col"${key === order ? ' aria-sort="descending"' : ""}>
    <button type="button" data-weapon-order="${key}" data-focus="weapon:${esc(steam)}:${key}">${label}</button></th>`);
  const rows = top.map((w) => {
    const cells = weaponColumns.map(([key, , unit]) => {
      const metric = key === "longest_kill_m" ? `<span>máx. </span>${metres(w[key])}` :
        `${reading(w[key])}<span> ${w[key] === 1 && key === "kills" ? "baja" : unit}</span>`;
      return `<td${key === order ? ' class="weapon-score"' : ""}>${metric}</td>`;
    });
    return `<tr><td>${esc(w.name)}</td>${cells.join("")}</tr>`;
  });
  return `<div class="weapon-title">${title}<select aria-label="Ordenar armas de mayor a menor" data-focus="weapon-order:${esc(steam)}">${options.join("")}</select></div>
    <table aria-label="Armas más usadas"><thead><tr><th scope="col">Arma</th>${headers.join("")}</tr></thead>
    <tbody>${rows.join("")}</tbody></table>` +
    (top.length > 5 ? `<button type="button" class="more-weapons" aria-expanded="${expanded}" data-focus="weapons:${esc(steam)}">${expanded ? "Ver menos" : "Ver las " + top.length + " armas"}${icon("chevron")}</button>` : "");
}
function playerStats(s, view, detail) {
  const deaths = s.deaths || {}, kills = s.kills || {}, shots = s.shots || {};
  const zones = new Map(Object.entries(s.zones || {}).filter(([, n]) => Number.isFinite(n) && n > 0));
  const total = [...zones.values()].reduce((sum, n) => sum + n, 0);
  const head = total ? Math.round(100 * (zones.get("head") || 0) / total) + " %" : "—";
  // CFTools puede contar más impactos que disparos (14 / 13 medido): no hay precisión que calcular.
  const overcount = shots.fired > 0 && shots.hit > shots.fired;
  const accuracy = shots.fired > 0 && Number.isFinite(shots.hit) && !overcount ? 100 * shots.hit / shots.fired : null;
  const precision = overcount ? '<span title="CFTools registra más impactos que disparos, así que la precisión no se puede calcular.">— (no calculable)</span>' :
    accuracy == null ? "—" : `<meter min="0" max="100" aria-hidden="true" value="${accuracy}"></meter>${reading(accuracy)} %`;
  const distance = s.distance_m >= 1000 ? reading(s.distance_m, (m) => number.format(m / 1000) + " km") : metres(s.distance_m);
  const items = (pairs) => pairs.map(([label, text, hint]) =>
    `<div><dt>${label}</dt><dd>${text}${hint ? "<small>" + hint + "</small>" : ""}</dd></div>`).join("");
  const names = (s.names || []).map((name) => `<bdi>${esc(name)}</bdi>`).join(" · ") || "—";
  const parts = [deaths.environment, deaths.explosion, deaths.infected, s.suicides];
  const rest = parts.every(Number.isFinite) ? deaths.total - parts.reduce((sum, n) => sum + n, 0) : 0;
  const pve = [kills.infected, kills.animals, kills.ai];
  const average = s.sessions > 0 && Number.isFinite(s.playtime_s) ? "≈ " + played(Math.round(s.playtime_s / s.sessions)) + " / sesión" : "";
  const perSession = s.sessions > 0 && Number.isFinite(kills.players) ? reading(kills.players / s.sessions) + " bajas / sesión" : "";
  const record = s.longest_kill_m > 0 && s.weapons?.find((w) => w.longest_kill_m === s.longest_kill_m);
  const rank = cachedKillRank(view.steam);
  return `<section class="cf-stats" aria-label="Estadísticas">
    <div class="cf-heading"><h2>${icon("chart")}Estadísticas</h2><span class="meta">${esc(server.name || server.id)}</span>
      ${rank ? badge("#" + rank + " en bajas") : ""}
      <button type="button" class="row-link" data-ranking data-focus="ranking:${esc(view.steam)}">Ver ranking ${icon("arrow")}</button></div>
    ${detail ? `<p class="meta cf-loading">${esc(detail)}</p>` : ""}
    <div class="stat-sheet">
      <dl class="stat-highlights">${items([
        ["Tiempo jugado", played(s.playtime_s), average], ["Sesiones", reading(s.sessions), perSession],
        ["K/D", reading(s.kdratio), Number.isFinite(kills.players) && Number.isFinite(deaths.total) ? reading(kills.players) + " bajas · " + reading(deaths.total) + " muertes" : ""],
        ["Bajas de jugadores", reading(kills.players), pve.every(Number.isFinite) ? "+ " + reading(pve.reduce((sum, n) => sum + n, 0)) + " PvE" : ""],
        ["Baja más larga", metres(s.longest_kill_m), record ? esc(record.name) : ""],
      ])}</dl>
      <div class="stat-breakdown">
        <section><h3 class="profile-label">Muertes</h3><dl>${items([
          ["Total", reading(deaths.total)], ["Entorno", reading(deaths.environment)], ["Explosiones", reading(deaths.explosion)],
          ["Infectados", reading(deaths.infected)], ["Suicidios", reading(s.suicides)],
          ...(rest > 0 ? [["Jugadores / otras", reading(rest)]] : []),
        ])}</dl></section>
        <section><h3 class="profile-label">Disparos</h3><dl>${items([
          ["Precisión", precision], ["Impactos / disparos", reading(shots.hit) + " / " + reading(shots.fired)],
          ["A la cabeza", head], ["A jugadores", reading(shots.hit_players)], ["A infectados", reading(shots.hit_infected)],
          ["A animales", reading(shots.hit_animals)], ["A vehículos", reading(shots.hit_vehicles)],
        ])}</dl></section>
        <section><h3 class="profile-label">Otras bajas</h3><dl>${items([
          ["Infectados", reading(kills.infected)], ["Animales", reading(kills.animals)], ["IA", reading(kills.ai)],
        ])}</dl><h3 class="profile-label">Distancia</h3><dl>${items([
          ["Recorrida", distance], ["Disparo más largo", metres(s.longest_shot_m)],
        ])}</dl></section>
      </div>
      <div class="stat-activity">
        <section><h3 class="profile-label">Zonas de impacto</h3>${zoneBars(zones, total)}</section>
        <section class="weapon-stats">${weaponStats(s.weapons || [], view)}</section>
      </div>
      <dl class="stat-connections">${items([["Primera conexión", cfTime(s.first_seen)], ["Última conexión", cfTime(s.last_seen)], ["Alias", names]])}</dl>
    </div>
  </section>`;
}
function clearCftools(node) {
  node.profile?.controller.abort();
  node.profile?.identityController?.abort();
  node.profile = null;
  put(node, "");
}
// La identidad se pide una vez por ficha, al margen del sondeo de CFTools.
async function loadIdentity(profile, selected) {
  profile.identityController = new AbortController();
  const { signal } = profile.identityController;
  let identity;
  try { identity = await request(playerPath(profile.steam, "identity"), undefined, "GET", signal); }
  catch { return; }
  if (signal.aborted || selected !== state.selected || identity.steam64 !== selected.id) return;
  selected.identity = identity;
  renderDetail();
}
function mountCftools(node, overview, steam) {
  if (!validSteam(steam) || !node.isConnected) return;
  const path = playerPath(steam, "cftools");
  if (node.profile?.path !== path) {
    clearCftools(node);
    put(node, '<div class="cf-bans"></div><div class="cf-results"><p class="cf-loading meta" role="status">Cargando estadísticas…</p></div>');
    node.profile = { path, steam, nextRead: 0, bans: [], order: "kills", expanded: false };
    if (overview.id === "detail-overview") loadIdentity(node.profile, state.selected);
  }
  const view = node.profile, history = node.querySelector(".cf-bans"), results = node.querySelector(".cf-results");
  const showStatus = () => showPlayerStatus(view, overview, history);
  showStatus();
  if (performance.now() < view.nextRead) return;
  view.loadingStatus = true;
  view.loadingBans = overview.id === "detail-overview" && has("players.ban");
  view.controller?.abort();
  view.controller = new AbortController();
  const { signal } = view.controller;
  view.nextRead = performance.now() + CF_POLL_MS;
  request(path, undefined, "GET", signal).then((data) => {
    if (signal.aborted) return;
    view.disabled = !data.configured;
    view.loadingStatus = false;
    view.status = data.configured ? data.status : null;
    // Con `cftools_id: null` CFTools no conoce la cuenta: el baneo es desconocido, pero CFTools sí responde.
    view.cfUnknownAccount = data.configured && data.cftools_id === null;
    view.partial = data.detail;
    view.statusUnknown = false;
    showStatus();
    const note = data.detail || "Sin estadísticas registradas en CFTools para este servidor.";
    if (!data.configured || !data.stats) {
      put(results, `<p role="status" class="cf-loading meta">${esc(data.configured ? note :
        "Estadísticas no disponibles: CFTools no está configurado en el panel central.")}</p>`);
      return;
    }
    const weapons = data.stats.weapons || [];
    put(results, playerStats(data.stats, view, data.detail));
    const section = results.querySelector(".weapon-stats");
    function orderWeapons(key) {
      view.order = key;
      put(section, weaponStats(weapons, view));
    }
    section.onclick = (event) => {
      const key = event.target.closest("[data-weapon-order]")?.dataset.weaponOrder;
      if (key) orderWeapons(key);
      if (event.target.closest(".more-weapons")) {
        view.expanded = !view.expanded;
        orderWeapons(view.order);
      }
    };
    section.onchange = (event) => orderWeapons(event.target.value);
  }).catch((error) => {
    if (signal.aborted) return;
    view.status = null;
    view.disabled = view.loadingStatus = false;
    view.partial = null;
    view.statusUnknown = transientCfError(error);
    showStatus();
    put(results, [403, 404].includes(error.status) ? "" : `<p role="status" class="cf-loading meta">${esc(cfError(error))}</p>`);
  });
  if (!view.loadingBans) return;
  request("/api/cftools/bans?steam64=" + encodeURIComponent(steam), undefined, "GET", signal).then((data) => {
    if (signal.aborted) return;
    view.loadingBans = false;
    view.bansUnknown = data.configured && (data.unknown || !Array.isArray(data.bans));
    view.bans = data.configured && !view.bansUnknown ? data.bans : [];
    showStatus();
  }).catch((error) => {
    if (signal.aborted) return;
    view.bans = [];
    view.loadingBans = false;
    view.bansUnknown = transientCfError(error);
    showStatus();
    if (!view.bansUnknown && ![403, 404].includes(error.status)) put(history, `<p class="notice warn">${esc(cfError(error))}</p>`);
  });
}
function refreshCftools(steam) {
  for (const node of $$(".profile-cftools")) {
    if (node.profile?.steam !== steam) continue;
    node.profile.controller.abort();
    node.profile.nextRead = 0;
  }
}

// El ADM entrega «other» y el texto literal. La vida del personaje no fecha una muerte.
function snapshotEvent(event) {
  const kind = event?.kind;
  const text = String(event?.text || "").replace(/\s*\(id=.*$/i, "").trim();
  if (kind === "disconnected" || /^has been disconnected$/i.test(text)) {
    return { label: "Desconexión", detail: /^(?:has been disconnected|desconexión|se desconectó)$/i.test(text) ? "" : text };
  }
  const death = ["death", "died", "killed", "suicide", "bled_out", "hit_dead"].includes(kind) ||
    /^(?:killed by |died\b|committed suicide\b|bled out\b|murió\b|asesinado\b)/i.test(text);
  if (death) {
    // No publicar el UID ni las coordenadas del atacante que puede incluir la línea.
    const killer = text.match(/^killed by Player "([^"]+)"/i);
    const detail = killer ? "A manos de " + killer[1] : text
      .replace(/^killed by /i, "Por ").replace(/^committed suicide$/i, "Suicidio")
      .replace(/^bled out$/i, "Desangramiento").replace(/^died\.?(?:\s+Stats>.*)?$/i, "");
    return { label: "Muerte", detail };
  }
  // La lista periódica de jugadores del ADM: «Player "x" (id=… pos=<…>)» sin nada más.
  if (kind === "other" && !text) return { label: "Posición registrada", detail: "" };
  // «[HP: 10.99] hit by Player "Ana"»: un impacto. Con la vida a 0 es la muerte.
  const hit = kind === "hit" ? text.match(/^(?:\[HP: ([\d.]+)\]\s*)?(?:hit by\s+)?(.*)$/i) :
    text.match(/^(?:\[HP: ([\d.]+)\]\s*)?hit by\s+(.*)$/i);
  if (hit) {
    const hp = hit[1] == null ? null : Number(hit[1]);
    const attacker = hit[2].match(/^Player "([^"]+)"/i);
    const spanish = hit[2].replace(/^golpeado\s+/i, "");
    const cause = attacker ? "Del jugador " + attacker[1] : spanish !== hit[2] ? spanish.charAt(0).toUpperCase() + spanish.slice(1) :
      hit[2] ? "Por " + hit[2] : "";
    const life = Number.isFinite(hp) && hp > 0 ? "vida " + reading(Math.round(hp * 10) / 10) : "";
    if (hp === 0) return { label: "Muerte", detail: cause };
    return { label: "Daño", detail: [cause, life].filter(Boolean).join(" · ") };
  }
  return { label: Object.hasOwn(eventNames, kind) ? eventNames[kind] : kind || "Sin registro",
    detail: kind === "connected" || kind === "connecting" ? "" : text };
}
function snapshotTime(value, local = false) {
  if (!value) return "";
  // Las fechas sin zona son horas del servidor. No convertirlas al huso del navegador.
  const iso = String(value);
  if (local && /(?:Z|[+-]\d\d:\d\d)$/.test(iso) && Number.isFinite(Date.parse(iso))) {
    return `<time datetime="${esc(iso)}" title="${esc(incidentDate(iso))}">${eventDate(Date.parse(iso) / 1000)} · hora local</time>`;
  }
  const date = new Date(iso.slice(0, 10) + "T00:00:00Z");
  const text = incidentDate(iso).replace(/^\d{2}\/\d{2}\/\d{4} /, () =>
    date.toLocaleDateString("es-ES", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }) + " · ");
  return `<time datetime="${esc(iso)}">${esc(text)}</time>`;
}
function profileData(player, steam, focus) {
  function field(label, value, copy = false) {
    if (!value) return "";
    const content = label === "Steam64" ? steamProfileLink(value, focus + "-steam") : esc(value);
    return `<div><dt>${label}</dt><dd><span class="${copy ? "mono" : ""}">${content}</span>${copy ?
      `<button type="button" class="button small" aria-label="Copiar ${label}" data-copy-id="${esc(value)}">Copiar</button>` : ""}</dd></div>`;
  }
  const seconds = Math.floor(player.join_uptime_ms / 1000);
  const uptime = Number.isFinite(player.join_uptime_ms) && seconds >= 0 ?
    `<p>Al unirse al grupo, el servidor llevaba <b>${seconds >= 60 ? duration(Math.floor(seconds / 60)) + " " : ""}${seconds % 60} s</b> activo.</p>` : "";
  return `<details class="profile-data"><summary data-focus="${esc(focus)}">${icon("key")}Datos de la cuenta${icon("chevron")}</summary>
    <dl>${field("Steam64", steam, true)}${field("UID de DayZ", player.uid, true)}
    ${field("Nombre en el ADM", player.adm_name)}${field("ID del grupo", player.group_id)}</dl>${uptime}</details>`;
}
const twitchLogin = /^[A-Za-z0-9_]{3,25}$/;
const twitchChannelUrl = /^https:\/\/(?:www\.)?twitch\.tv\/([A-Za-z0-9_]{3,25})\/?$/;
function teamNotes(player, focus) {
  const data = player?.notes;
  const editable = player?.can_edit_notes === true;
  if (!data) return "";
  const channel = twitchLogin.test(data.twitch) ? data.twitch : "";
  if (!editable && !channel && !data.notes) return "";
  const author = data.updated_by?.name || data.updated_by?.steam64 || "Sin identificar";
  return `<section class="team-notes" aria-labelledby="team-notes-${esc(focus)}">
    <div class="notes-heading">
      <h3 class="profile-label" id="team-notes-${esc(focus)}">${icon("log")}Notas del equipo</h3>
      ${channel ? `<a href="https://www.twitch.tv/${channel}" target="_blank" rel="noopener noreferrer" data-focus="${esc(focus)}:twitch">Twitch · ${channel}${icon("external")}<span class="sr-only"> (nueva pestaña)</span></a>` : ""}
      ${editable ? `<button type="button" class="button small" data-edit-notes data-focus="${esc(focus)}:notes" aria-haspopup="dialog">Editar</button>` : ""}
    </div>
    ${data.notes ? `<p class="notes-text">${esc(data.notes)}</p>` : ""}
    ${data.updated_at != null ? `<p class="meta">Última edición: ${esc(author)}, ${eventDate(data.updated_at)}</p>` : ""}
  </section>`;
}
function putProfile(node, html, player) {
  put(node, html);
  const edit = node.querySelector("[data-edit-notes]");
  if (edit) edit.onclick = () => editTeamNotes(edit, player);
}
function editTeamNotes(opener, { steam64, notes }) {
  // El diálogo queda fuera de la ficha para que el sondeo no reemplace el borrador.
  const dialog = $("#notes-editor"), form = $("#notes-form"), errorBox = $("#notes-error");
  const fields = $$("input, textarea", form);
  function fieldError(field, message) {
    $("#" + field.id + "-error").textContent = message;
    if (message) field.setAttribute("aria-invalid", "true");
    else field.removeAttribute("aria-invalid");
  }
  function validate(field, submitting) {
    let text = field.name === "notes" ? field.value : field.value.trim();
    let message = "";
    if (field.dataset.limit) {
      // Contar puntos de código, como len() en el servidor.
      const count = [...text].length, limit = Number(field.dataset.limit);
      $("#" + field.id + "-count").textContent = count + " / " + limit;
      if (count > limit) message = `El máximo es de ${limit} caracteres.`;
    } else if (submitting && text) {
      const login = twitchChannelUrl.exec(text)?.[1] ?? text;
      if (twitchLogin.test(login)) text = login.toLowerCase();
      else message = "Canal de Twitch inválido. Prueba con «mi_canal» o «https://twitch.tv/mi_canal».";
    }
    fieldError(field, message);
    return text;
  }
  notice(errorBox, "");
  for (const field of fields) {
    field.value = notes[field.name];
    validate(field, false);
    field.oninput = () => validate(field, false);
  }
  dialog.oncancel = (event) => { if (form.hasAttribute("aria-busy")) event.preventDefault(); };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (form.hasAttribute("aria-busy")) return;
    notice(errorBox, "");
    const changes = {};
    for (const field of fields) {
      const value = validate(field, true);
      if (value !== notes[field.name]) changes[field.name] = value;
    }
    const invalid = form.querySelector("[aria-invalid]");
    if (invalid) { invalid.focus(); return; }
    if (!Object.keys(changes).length) { dialog.close(); return; }
    form.setAttribute("aria-busy", "true");
    for (const control of form.elements) control.disabled = true;
    let saved;
    try {
      saved = await request("/api/players/" + encodeURIComponent(steam64) + "/notes", changes, "PUT");
    } catch (error) {
      // El 422 de este contrato identifica el campo en el texto de detail.
      const field = error.status === 422 && (/twitch/i.test(error.message) ? form.elements.twitch :
        /usuario/i.test(error.message) ? form.elements.alias : /notas/i.test(error.message) ? form.elements.notes : null);
      if (field) fieldError(field, error.message);
      else notice(errorBox, error.message);
    } finally {
      form.removeAttribute("aria-busy");
      for (const control of form.elements) control.disabled = false;
    }
    if (!saved) {
      (form.querySelector("[aria-invalid]") || form.querySelector("[type=submit]")).focus();
      return;
    }
    const card = snapshotPlayers.get(steam64);
    if (card) card.notes = saved;
    if (state.selected?.id === steam64 && state.selected.kind === "player") {
      if (state.selected.identity) state.selected.identity.notes = saved;
      renderDetail();
    }
    if (state.tab === "self") {
      // El sondeo puede haber reemplazado la ficha mientras se editaba.
      // Actualiza el botón y el texto visibles antes de devolver el foco.
      if (shownOwnAccount?.steam64 === steam64 && shownOwnAccount.player?.can_edit_notes) {
        shownOwnAccount.player.notes = saved;
        renderOwnAccount(shownOwnAccount);
      }
      loadView("self");
    }
    dialog.close();
  };
  showDialog(dialog, opener);
}
function snapshotProfile(player, account) {
  const steam = account?.steam64 || player.steam64;
  const focus = (account ? "account:" : "player:") + steam;
  const label = account ? account.alt ? "Cuenta alternativa" : "Cuenta principal" : "Jugador";
  const name = characterName(steam, player.name, player.dayz_name, player.steam_name);
  const life = player.alive == null ? "" : player.alive ? badge("Vivo", "good") : badge("Muerto", "bad");
  const role = Object.hasOwn(roleNames, player.role) ? roleNames[player.role] : player.role;
  const group = [role, player.group_name].filter(Boolean).join(" de ");
  const online = state.data ? onlineOf(player) : player.online;
  const connectionText = online == null ? `<h3 class="unverified">${icon("alert")}Sin verificar</h3>
    <p>RCon no ha podido confirmar si ${account && !account.alt ? "estás" : "el jugador está"} en línea.</p>` :
    `<h3>${online ? "En línea" : "Desconectado"}</h3>`;
  const event = player.last_event, activity = snapshotEvent(event);
  const [x, z, altitude] = Array.isArray(event?.position) ? event.position : [];
  const positionText = Number.isFinite(x) && Number.isFinite(z) ?
    `<h3 class="profile-xy mono"><span>X ${number.format(x)}</span><span>Z ${number.format(z)}</span></h3>` +
      (Number.isFinite(altitude) ? `<p>Altura · ${number.format(altitude)} m</p>` : "") :
    "<h3>No disponible</h3>" + (steam !== state.me.steam64 && !has("map.view") ? "<p>Se necesita permiso para ver el mapa.</p>" : "");
  const shortcut = cftoolsButton(steam);
  const actions = account ? "" : entryShortcuts(steam) + actionButton("ban", "Banear", steam) + actionButton("kick", "Echar del servidor", steam);
  return `<div class="profile-card">
    <header class="profile-portrait${name.length > 9 ? " long-name" : ""}">
      <svg viewBox="0 0 1000 260" preserveAspectRatio="xMaxYMid slice" aria-hidden="true"><use href="#woodland"/></svg>
      ${profileAvatar(steam, player, account)}
      <div><span class="profile-label">${label}</span>
        <div class="profile-name"><h2${account ? "" : ' id="detail-title"'}>${esc(name)}</h2>${life}</div>
        ${profileAlias(player.notes)}
        ${profileSteam(steam, focus + "-link")}
        ${group ? `<p>${icon("layers")}${esc(group)}</p>` : ""}</div>
    </header>
    <div class="profile-facts">
      <section><span class="profile-label">${icon("pulse")}Conexión actual</span>${connectionText}</section>
      <section><span class="profile-label">${icon("clock")}Último evento</span><h3>${esc(activity.label)}</h3>
        ${activity.detail ? `<p>${esc(activity.detail)}</p>` : ""}${event?.at ? `<p>${snapshotTime(event.at, !account)}</p>` : ""}</section>
      <section><span class="profile-label">${icon("map")}Posición del evento</span>${positionText}</section>
    </div>
    <div class="cf-status" role="status"></div>
    ${teamNotes(player, focus)}
    <div class="profile-footer"><div>${player.steam_name ? `${icon("user")}<span>Nombre en Steam · <b>${esc(player.steam_name)}</b></span>` : ""}${shortcut}</div>${profileData(player, steam, focus)}</div>
  </div>${shortcut ? '<p class="notice error cftools-error" role="alert" hidden></p>' : ""}
  ${actions ? `<div class="actions character-actions">${actions}</div>` : ""}`;
}
function renderProfile(node, player, account) {
  const opened = node.querySelector(".profile-data[open] summary")?.dataset.focus;
  putProfile(node, snapshotProfile(player, account), player);
  const details = node.querySelector(".profile-data");
  if (opened && details.querySelector("summary").dataset.focus === opened) details.open = true;
}
function emptyProfile(account) {
  const shortcut = cftoolsButton(account.steam64);
  // `hidden` (p. ej. "sin permiso") solo llega en una alternativa declarada sin
  // `players.view`: la ficha no puede enseñar sus datos de juego.
  const note = account.hidden ? "Datos ocultos: " + esc(account.hidden) : "Sin personaje en este servidor";
  return `<div class="profile-strip">${profileAvatar(account.steam64, null, account)}<div>
    <h2>${account.alt ? "Cuenta alternativa" : "Cuenta principal"}</h2><p>${note}</p></div>
    ${steamProfileLink(account.steam64, "card-steam:" + account.steam64)}${shortcut}</div><div class="cf-status" role="status"></div>` +
    (shortcut ? '<p class="notice error cftools-error" role="alert" hidden></p>' : "");
}
const ownSelections = new Map();
let shownOwnAccount = null;
let pendingOwnChange = null;
function cancelOwnChange() {
  clearTimeout(pendingOwnChange?.timer);
  pendingOwnChange = null;
}
function clearOwnPicker() {
  cancelOwnChange();
  shownOwnAccount = null;
  $("#self-picker").hidden = true;
  const select = $("#self-select");
  select.onchange = null;
  put(select, "");
  put($("#self-avatar"), "");
  $("#self-status").textContent = "";
}
function ownAccountName({ steam64, player, steam_name, hidden }) {
  return (!hidden && (player?.name || player?.dayz_name || steam_name)) || steam64;
}
function renderOwnAccount(account) {
  shownOwnAccount = account;
  const mount = $("#self-mount");
  const available = !account.hidden && (!account.alt || account.player);
  // Solo cambia la estructura al cambiar de cuenta o perder/recuperar acceso a la ficha.
  const sections = available ? '<div class="profile-cftools"></div><div class="profile-inventory"></div>' : "";
  const layout = `<article class="self-account" data-steam="${esc(account.steam64)}"><div class="profile-overview"></div>${sections}</article>`;
  if (mount.renderedHTML !== layout) clearProfiles(mount);
  put(mount, layout);
  const overview = mount.querySelector(".profile-overview");
  if (account.player && !account.hidden) renderProfile(overview, account.player, account);
  else put(overview, emptyProfile(account));
  if (!available) return;
  mountCftools(mount.querySelector(".profile-cftools"), overview, account.steam64);
  // Para la misma cuenta, mountLoadout reutiliza el inventario y lo relee cuando procede.
  mountLoadout(mount.querySelector(".profile-inventory"), account.steam64);
}
function renderOwnSnapshot(data) {
  const primary = data.accounts?.find((account) => !account.alt);
  if (data.server_id !== server.id || data.steam64 !== state.me.steam64 || !primary) {
    throw new Error("La foto no corresponde a esta cuenta y servidor.");
  }
  rememberOwnName(data);
  put($("#self-updated"), esc(server.name || server.id) + (data.updated_at ? " · Foto del " + snapshotTime(data.updated_at) : ""));
  const picker = $("#self-picker"), select = $("#self-select");
  const key = `sgp-self-account:${server.id}:${data.steam64}`;
  // Durante la espera, el select ya señala el destino, pero la ficha sigue en la cuenta anterior.
  let selected = pendingOwnChange?.from || select.value;
  try { selected ||= sessionStorage.getItem(key); } catch { /* Almacenamiento deshabilitado. */ }
  selected ||= ownSelections.get(key) || primary.steam64;

  function show(steam, announce = false) {
    const account = data.accounts.find((item) => item.steam64 === steam) || primary;
    if (account.alt) ownSelections.set(key, account.steam64);
    else ownSelections.delete(key);
    if (selected !== account.steam64) {
      selected = account.steam64;
      try {
        if (account.alt) sessionStorage.setItem(key, selected);
        else sessionStorage.removeItem(key);
      } catch { /* La elección se conserva en memoria. */ }
    }
    if (!picker.hidden) {
      const value = pendingOwnChange?.to || selected;
      if (select.value !== value) select.value = value;
      put($("#self-avatar"), profileAvatar(account.steam64, account.player, account, false));
    }
    renderOwnAccount(account);
    if (announce) {
      const note = account.hidden ? ", oculta" : !account.player ? ", sin personaje en este servidor" : "";
      $("#self-status").textContent = `Mostrando cuenta ${account.alt ? "alternativa" : "principal"} ${ownAccountName(account)}${note}.`;
    }
  }
  if (data.accounts.length > 1) {
    put(select, data.accounts.map((account) => {
      const note = account.hidden ? " · oculta" : !account.player ? " · sin personaje" : "";
      return `<option value="${esc(account.steam64)}">${esc(ownAccountName(account))} · ${account.alt ? "Alternativa" : "Principal"}${note}</option>`;
    }).join(""));
    picker.hidden = false;
    const apply = () => {
      pendingOwnChange = null;
      if (select.value !== selected) show(select.value, true);
    };
    select.onchange = () => {
      cancelOwnChange();
      pendingOwnChange = { from: selected, to: select.value, apply, timer: setTimeout(() => pendingOwnChange.apply(), 120) };
    };
    // Un refresco durante los 120 ms debe aplicar la foto más reciente sin adelantar el cambio.
    if (pendingOwnChange) {
      if (data.accounts.some((item) => item.steam64 === pendingOwnChange.to)) pendingOwnChange.apply = apply;
      else cancelOwnChange();
    }
  } else clearOwnPicker();
  show(selected);
}
function renderDetail() {
  const selected = state.selected;
  if (!selected) return;
  const { kind, id } = selected;
  const centralPlayer = server && kind === "player" && canOpenCard(id);
  const card = centralPlayer ? snapshotPlayers.get(id) : selected.card;
  $("#detail-kind").textContent = kind === "group" ? "Ficha de grupo" : server ? "Ficha de jugador" : "Ficha de personaje";
  $("#detail").classList.toggle("character-drawer", kind !== "group");
  $("#player-sections").hidden = !card && !centralPlayer;
  if (centralPlayer) {
    const { identity, entry } = selected;
    if (card) renderProfile($("#detail-overview"), {
      ...card,
      // La identidad se pide al abrir y la foto se renueva por sondeo.
      notes: (identity?.notes?.updated_at ?? 0) > (card.notes?.updated_at ?? 0) ? identity.notes : card.notes ?? identity?.notes,
      can_edit_notes: card.can_edit_notes ?? identity?.can_edit_notes,
      name: characterName(id, card.dayz_name, identity?.dayz_name, card.name, identity?.name, card.steam_name, identity?.steam_name),
      steam_name: card.steam_name || identity?.steam_name,
      avatar_url: card.avatar_url || identity?.avatar_url,
    });
    else {
      // Historial y chat pueden sobrevivir a la foto. Las listas usan el Steam64,
      // pero se sigue necesitando la foto para las acciones del agente.
      const shortcuts = entryShortcuts(id);
      const name = characterName(id, identity?.dayz_name, identity?.name, identity?.steam_name, entry?.name, selected.name);
      putProfile($("#detail-overview"), characterHero(id, name, "", null, identity) +
        teamNotes(identity, "player:" + id) +
        '<p class="notice">No hay una ficha actual para este Steam64 en este servidor.</p><div class="cf-status" role="status"></div>' +
        (entry ? facts([["UID de DayZ", entry.uid || unavailable, true], ["Evento", entry.text],
          ["Fecha local", eventDate(entry.t) + " (" + cardDate(entry.t) + ")"], ["Posición", position(entry.pos), true]]) : "") +
        (shortcuts ? `<div class="actions character-actions">${shortcuts}</div>` : ""), identity);
    }
    $("#player-tabs").hidden = true;
    put($("#player-summary"), '<div class="profile-cftools"></div><div class="profile-inventory"></div>');
    mountCftools($("#player-summary .profile-cftools"), $("#detail-overview"), id);
    mountLoadout($("#player-summary .profile-inventory"), id);
    return;
  }
  if (!card) {
    if (server) clearProfiles($("#detail"));
    $("#detail").classList.remove("inventory-open");
    const g = kind === "group" && state.data?.groups.find((item) => item.id === id);
    const flag = kind === "group" && state.map?.flags.find((item) => item.group_id === id);
    const fallback = kind === "group" ? "Grupo no disponible" : server ? "Jugador no disponible en la última foto." : selected.error || "Cargando personaje…";
    put($("#detail-overview"), g ? groupDetail(g) : flag ? '<h2 id="detail-title">' + esc(flag.name) + "</h2>" + facts([["Nivel", flag.tier], ["Miembros", flag.members], ["Bandera", "X " + flag.x + " · Z " + flag.z]]) : '<h2 id="detail-title" role="status">' + esc(fallback) + "</h2>");
    return;
  }
  put($("#detail-overview"), characterOverview(card));
  put($("#player-summary"), characterSummary(card));
  drawCardMap(card);
  const manages = !card.self && (card.actions.includes("inventory.snapshot") && has("inventory.view") || card.actions.includes("inventory.edit") && has("inventory.edit"));
  $("#player-tabs").hidden = !manages;
  $("#player-tab-inventory").hidden = !manages;
  if (!manages) { selected.inventory = null; switchPlayerTab($("#player-tab-summary")); return; }
  if (!selected.inventory) {
    selected.inventory = { steam: card.steam64, name: card.name || card.steam64, mode: "doll", pending: false, message: "" };
    clearInventoryPhoto(selected.inventory);
    for (const selector of ["#inventory-pending-list", "#inventory-order-results"]) put($(selector), "");
    $("#inventory-orders-summary").textContent = "";
    $("#inventory-orders-jump").hidden = true;
    notice($("#inventory-orders-error"), "");
    switchPlayerTab($("#player-tab-summary"));
  }
  selected.inventory.actions = card.actions;
  updateInventoryControls(selected.inventory);
}
async function loadCard(selected) {
  if (server || !selected || selected.kind === "group") return;
  const sequence = selected.sequence = (selected.sequence || 0) + 1;
  const withheld = selected.inventory?.withheld;
  try {
    const card = await request(selected.kind === "self" ? "/api/me/card" : playerPath(selected.id, "card"));
    if (state.selected !== selected || sequence !== selected.sequence) return;
    if (withheld && selected.inventory?.withheld === withheld && card.actions.includes("inventory.snapshot")) {
      selected.inventory.withheld = null;
      selected.inventory.message = "";
    }
    selected.card = card;
    selected.error = "";
  } catch (error) {
    if (state.selected !== selected || sequence !== selected.sequence) return;
    selected.error = error.message;
    selected.card = selected.inventory = null;
    put($("#player-summary"), "");
  }
  renderDetail();
}
function selectOwnCard() {
  $("#self-mount").append($("#detail-body"));
  state.selected = { kind: "self", id: state.me.steam64 };
  renderDetail();
}
function openDetail(kind, id, opener, returnFocus = opener) {
  const entry = opener?.closest("#event-list li, #events-body tr")?.eventEntry;
  if (kind === "player" && !canOpenCard(id)) {
    toast(!validSteam(id) ? unidentifiedHint : permissionMessage());
    return;
  }
  if ($("#detail").open && opener?.closest("#incident-detail")) $("#incident-detail").close();
  $("#detail").append($("#detail-body"));
  let name = opener?.matches("[data-card]") ? opener.textContent : opener?.item?.name;
  if (opener?.matches("mark > [data-card]")) name = name.replace(/^@/, "");
  state.selected = { kind, id, entry, name };
  renderDetail();
  showDialog($("#detail"), returnFocus);
  $("#detail").scrollTop = 0;
  if (kind === "player") loadCard(state.selected);
}

function renderIncidentDetail(item, problem = "") {
  inbox.detail = item;
  const entity = incidentEntity(item);
  const closed = item.state === "closed";
  const focused = document.activeElement;
  $("#incident-reference").textContent = "Incidencia #" + item.id;
  put($("#incident-badges"), incidentSeverity(item.severity) + " " + badge(incidentStates[item.state] || item.state));
  $("#incident-title").textContent = incidentRules[item.rule] || item.rule;
  notice($("#incident-description"), item.rule === "panel_while_playing" ? "" : item.title);
  const summary = [[entity.type, entity.name || "Sin nombre", false, (name) =>
    item.entity.kind === "player" ? playerLink(entity.id, name, "incident-entity:" + item.id) : esc(name)]];
  if (item.entity.kind === "player" && entity.id) summary.push(["Steam64", entity.id, true, steamProfileLink]);
  else if (entity.id && entity.name !== entity.id) summary.push(["ID de grupo", entity.id, true]);
  summary.push(["Primera vez", incidentTime(item, true)], ["Última vez", incidentTime(item, false)]);
  put($("#incident-facts"), facts(summary));
  const profile = $("#incident-profile");
  profile.hidden = !entity.key;
  profile.textContent = "Abrir ficha de " + entity.type.toLowerCase();
  notice($("#incident-profile-note"), has("players.view") && entity.id && !entity.key ? "Ficha no disponible en el directorio." : "");
  const showProof = item.evidence != null && (!item.rule.startsWith("panel_while_playing") || has("audit.view"));
  $("#incident-proof").hidden = !showProof;
  put($("#incident-evidence"), showProof ? incidentEvidence(item) : "");
  put($("#incident-raw"), showProof ? linkedIds(JSON.stringify(item.evidence, null, 2), "incident-raw:" + item.id) : "");
  $("#incident-resolution").hidden = !closed;
  if (closed) put($("#incident-closure"), facts([
    ["Quién la cerró", item.closed_by === "system" ? "Sistema (cierre automático)" : item.closed_by || "Sin identificar", false, linkedPlayers],
    ["Fecha de cierre", incidentDate(item.closed_iso)], ["Nota", item.note || "Sin nota registrada", false, linkedIds],
  ]));
  notice($("#incident-message"), problem || (closed ? "" : inbox.actionError));
  $("#incident-actions").hidden = !canManageIncident(item);
  $("#incident-seen").hidden = item.state !== "open";
  const busy = inbox.marking.has(incidentKey(item));
  for (const button of $$("#incident-actions button")) {
    button.disabled = !!problem || busy;
    button.setAttribute("aria-busy", String(busy));
    button.setAttribute("aria-label", button.textContent + " · " + (item.title || $("#incident-title").textContent));
  }
  if (focused === $("#incident-seen") && item.state === "seen" && !$("#incident-close").disabled) $("#incident-close").focus();
  if (closed && $("#incident-actions").contains(focused)) $("#incident-dismiss").focus();
  if (closed && action?.incidentKey === incidentKey(item) && !sending && $("#action-dialog").open && !$("#action-submit").hidden) {
    $("#action-dialog").opener = $("#incident-dismiss");
    receipt(action, item.closed_by === "system" ? "La incidencia se resolvió sola mientras estaba abierto el diálogo." : "La incidencia ya se ha cerrado.", "warn");
  }
}
async function syncIncidentDetail(sequence) {
  const selected = inbox.detail;
  if (!selected) return;
  const matches = (item) => incidentKey(item) === incidentKey(selected);
  const row = inbox.rows.find(matches);
  if (row || selected.state === "closed") {
    renderIncidentDetail(row || selected);
    return;
  }
  // Puede haber pasado al historial entre dos sondeos de la bandeja.
  try {
    const data = await request(incidentsPath("all", selected.severity, 1000));
    if (sequence !== viewRequests.incidents || inbox.detail !== selected) return;
    const current = incidentRows(data).find(matches);
    renderIncidentDetail(current || selected, current ? "" : "La incidencia ya no figura entre los resultados recientes.");
  } catch (error) {
    if (sequence === viewRequests.incidents && inbox.detail === selected) renderIncidentDetail(selected, "Detalle sin actualizar. " + error.message);
  }
}
function openIncident(item, opener) {
  if (!item) return;
  inbox.actionError = "";
  $(".incident-raw").open = false;
  renderIncidentDetail(item);
  showDialog($("#incident-detail"), opener);
  $("#incident-detail").scrollTop = 0;
}
async function openMatchIncident(button) {
  if (!allowedView("incidents") || button.disabled) return;
  const seq = ++inbox.matchSeq;
  const current = () => seq === inbox.matchSeq && state.tab === "chatty";
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  try {
    // Chatty reúne todos los servidores. El id enlazado pertenece siempre al central.
    const data = await request(incidentsPath("all", "", 1000, button.dataset.serverId || server.id));
    if (!current()) return;
    const item = incidentRows(data).find((row) => row.source === "central" && String(row.id) === button.dataset.matchIncident);
    if (item) openIncident(item, button);
    else toast("La incidencia no figura entre las más recientes de este servidor.", true);
  } catch (error) {
    if (current()) toast(error.message, true);
  } finally {
    button.disabled = false;
    button.setAttribute("aria-busy", "false");
    if (current() && document.activeElement === document.body) recoverFocus(button);
  }
}
function lostIncidentRowFocus() {
  // El repintado deja el foco en body y un segundo clic puede llevarlo al main con tabindex.
  return state.tab === "incidents" && (document.activeElement === document.body || document.activeElement === $("#workspace"));
}
function applyIncidentResult(item, fromRow) {
  // Una lectura iniciada antes del POST ya no representa el estado confirmado.
  if (!server || server.id === item.server_id) viewRequests.incidents++;
  const key = incidentKey(item);
  const index = inbox.rows.findIndex((row) => incidentKey(row) === key);
  if (index >= 0) {
    const filter = incidentFilter();
    const belongs = filter === "open" ? item.state !== "closed" : filter === item.state;
    const body = $("#incidents-body");
    const focused = body.rows[index].contains(document.activeElement) || (fromRow && lostIncidentRowFocus());
    const updated = inbox.rows.slice();
    if (belongs) updated[index] = item;
    else updated.splice(index, 1);
    renderIncidentRows(updated);
    if (!belongs) {
      const target = body.rows[Math.min(index, updated.length - 1)]?.querySelector("button") || $("#incident-states input:checked");
      if (focused) target.focus({ preventScroll: true });
      const dialog = $("#incident-detail");
      if (dialog.opener?.dataset.focus === "incident:" + key) dialog.opener = target;
    }
  }
  if (incidentKey(inbox.detail) === key) renderIncidentDetail(item);
}
async function saveIncident(item, closure, fromRow = false) {
  const key = incidentKey(item);
  if (!canManageIncident(item) || inbox.marking.has(key)) throw new Error("La incidencia ya no se puede modificar.");
  inbox.marking.add(key);
  const repaint = () => {
    if (inbox.rows.some((row) => incidentKey(row) === key)) renderIncidentRows(inbox.rows);
    if (incidentKey(inbox.detail) === key) renderIncidentDetail(inbox.detail);
  };
  repaint();
  let updated;
  try {
    const data = closure ? await request("/api/incidents/" + item.id + "/close", closure)
      : await request("/api/incidents/" + item.id + "/seen", {});
    if (data.incident?.id !== item.id || (closure && data.incident.state !== "closed")) {
      throw new Error("El panel no confirmó el cambio de la incidencia.");
    }
    updated = { ...data.incident, source: item.source, server_id: item.server_id };
  } finally {
    inbox.marking.delete(key);
    if (!updated) repaint();
  }
  applyIncidentResult(updated, fromRow);
}
async function quickIncidentAction(item, ignore = false, rowButton = null) {
  const key = incidentKey(item);
  if (!canManageIncident(item) || (!ignore && item.state !== "open") || inbox.marking.has(key)) return;
  inbox.actionError = "";
  try {
    await saveIncident(item, ignore ? { note: "Ignorada a mano" } : null, !!rowButton);
    if (incidentKey(inbox.detail) === key) {
      if (ignore) $("#incident-detail").close();
      else $("#incident-close").focus();
    }
    toast(ignore ? "Incidencia ignorada." : "Incidencia marcada como vista.");
  } catch (error) {
    if (incidentKey(inbox.detail) === key) {
      inbox.actionError = error.message;
      renderIncidentDetail(inbox.detail);
      const retry = $(ignore ? "#incident-ignore" : "#incident-seen");
      (retry.disabled || !retry.getClientRects().length ? $("#incident-dismiss") : retry).focus();
    }
    toast(error.message, true);
  }
  if (rowButton && lostIncidentRowFocus()) {
    recoverFocus(rowButton);
    // Un sondeo puede haber retirado la fila antes de recibir la respuesta.
    if (lostIncidentRowFocus()) $("#incident-states input:checked").focus({ preventScroll: true });
  }
  refresh();
}
function closeIncident(opener) {
  const item = inbox.detail;
  if (!canManageIncident(item) || inbox.marking.has(incidentKey(item))) return;
  openAction({
    incidentKey: incidentKey(item), title: "Cerrar incidencia", description: `#${item.id} · ${item.title}`, submit: "Confirmar cierre",
    fields: '<label class="field">Nota de cierre<textarea name="note" required rows="3" aria-describedby="incident-note-help" placeholder="Indica cómo se resolvió"></textarea><small id="incident-note-help">Obligatoria · <span id="incident-note-count">0</span> / 500 caracteres</small></label>',
    validate: (form, values) => {
      const note = values.get("note").trim();
      if (!note) return invalid(form.elements.note, "Escribe una nota de cierre.");
      return [...note].length <= 500 || invalid(form.elements.note, "La nota admite hasta 500 caracteres.");
    },
    run: async (values) => {
      await saveIncident(item, { note: values.get("note").trim() });
      if ($("#action-dialog").open) $("#action-dialog").opener = $("#incident-dismiss");
      return { message: "Incidencia cerrada. La nota se ha guardado en el historial." };
    },
  }, opener);
}

const inventorySlots = {
  headgear: "Cabeza", head: "Cabeza", mask: "Máscara", face: "Cara", eyewear: "Gafas",
  body: "Cuerpo", vest: "Chaleco", back: "Espalda", legs: "Piernas", feet: "Pies",
  shoulder: "Hombro", melee: "Cuerpo a cuerpo", gloves: "Guantes", hips: "Cintura",
  armband: "Brazalete", mag: "Cargador", weaponmagazine: "Cargador", optic: "Óptica", weaponoptics: "Óptica",
};
function rawInventorySlot(item) {
  return item.slot || item.path?.at(-1)?.slot || "";
}
function inventorySlot(item) {
  const slot = rawInventorySlot(item);
  if (!slot) return "Ranura sin especificar";
  const key = slot.toLowerCase();
  return Object.hasOwn(inventorySlots, key) ? inventorySlots[key] : slot;
}
function switchPlayerTab(tab) {
  if (tab.hidden) return;
  const inventoryOpen = tab.id === "player-tab-inventory";
  for (const button of $$("#player-tabs [role=tab]")) {
    const active = button === tab;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    $("#" + button.getAttribute("aria-controls")).hidden = !active;
  }
  $("#detail").classList.toggle("inventory-open", inventoryOpen);
  if (inventoryOpen) {
    updateInventoryAge();
    refreshInventoryOrders();
  }
}
const inventoryChannelDown = "El canal del mod está inactivo. Vuelve a consultar cuando recupere la conexión.";
const inventoryUnsupported = "El mod no soporta inventario. Para consultarlo, actualiza el mod.";
const inventoryAbsence = new Map([
  ["not_online", "El jugador no está conectado y no hay foto guardada."],
  ["not_alive", "El jugador está conectado, pero su personaje está muerto."],
]);
const inventoryVerbs = { inventory_add: "añadir objetos", inventory_remove: "quitar objetos", inventory_cancel: "cancelar órdenes" };
function mayUseInventory(view, edit = false) {
  return has(edit ? "inventory.edit" : "inventory.view") && view?.actions.includes(edit ? "inventory.edit" : "inventory.snapshot") && (edit || !view.withheld);
}
function inventoryGate(view, verb) {
  if (!mayUseInventory(view, verb !== "inventory_snapshot")) return permissionMessage();
  const channel = state.data?.admin_channel;
  if (!view.steam) return "Se necesita el Steam64 del jugador para consultar su inventario.";
  if (!channel) return "Aún no se conoce el estado del canal del mod.";
  if (!channel.alive) return inventoryChannelDown;
  if (channel.actions?.includes(verb)) return "";
  return verb === "inventory_snapshot" ? inventoryUnsupported : `Esta versión del mod no permite ${inventoryVerbs[verb]}.`;
}
function updateInventoryControls(view) {
  if (view.photo && !mayUseInventory(view)) clearInventoryPhoto(view);
  const gate = inventoryGate(view, "inventory_snapshot");
  const addGate = inventoryGate(view, "inventory_add"), removeGate = inventoryGate(view, "inventory_remove");
  const busy = view.pending || !!view.editing;
  const button = $("#inventory-load");
  button.hidden = !mayUseInventory(view);
  const editable = mayUseInventory(view, true);
  const inDoll = view.mode === "doll" && !!view.photo;
  $("#inventory-add").hidden = !editable || inDoll;
  $("#inventory-list-actions").hidden = !editable || inDoll;
  $("#inventory-remove").hidden = !editable || inDoll;
  $("#inventory-to-list").textContent = editable ? "Editar en la lista" : "Ver en la lista";
  button.disabled = !!gate || !!view.editing;
  button.setAttribute("aria-disabled", String(!!gate || busy));
  button.setAttribute("aria-busy", String(view.pending));
  $("#inventory-load-label").textContent = view.pending ? "Consultando…" : "Consultar inventario";
  const item = view.entries?.[view.index]?.item;
  const addressNote = view.photo?.source === "disconnect" && item && !item.path ? "La foto no incluye la ruta de este objeto." : "";
  $("#inventory-add").disabled = !!addGate || busy;
  $("#inventory-add").title = addGate;
  $("#inventory-remove").disabled = !item || !!removeGate || !!addressNote || busy;
  $("#inventory-remove").title = removeGate || addressNote;
  notice($("#inventory-address-note"), addressNote);
  $("#inventory-orders").hidden = !mayUseInventory(view);
  if ($("#inventory-orders").hidden) $("#inventory-orders-jump").hidden = true;
  if (!view.photo) {
    const caption = view.pending ? "La respuesta puede tardar unos segundos." : view.message ? "Sin foto disponible" : "Sin consultar";
    put($("#inventory-origin"), `<span class="meta">${caption}</span>`);
  }
  const channelNotice = (mayUseInventory(view) ? gate : "") || (mayUseInventory(view, true) ? addGate || removeGate : "");
  const message = channelNotice || (view.pending ? "Consultando el inventario." : view.message);
  const status = $("#inventory-status");
  status.className = channelNotice || (message && !view.pending) ? "notice" + (channelNotice || view.error ? " error" : "") : "sr-only";
  const announcement = message || (view.entries ? `Inventario recibido. Objetos en la foto: ${view.entries.length}.` : "");
  if (status.textContent !== announcement) status.textContent = announcement;
}
function inventoryFailure(error) {
  if (error.status === 503) return inventoryChannelDown;
  if (error.status === 409) return inventoryUnsupported;
  if (error.status === 502 || error.result === "bad_data") return "El mod devolvió una foto de inventario no válida.";
  if (error.result === "ok") return "La consulta terminó sin una foto de inventario utilizable.";
  if (error.result === "failed") return error.message === "snapshot too large" ? "La foto supera el tamaño máximo del canal del mod." : "El mod no pudo obtener el inventario. " + error.message;
  if (deadlineOrder(error.receipt)) return "Plazo vencido. Consulta el equipo guardado tras la conciliación.";
  if (error.result === "cancelled") return "La consulta de inventario se canceló antes de recibir la foto.";
  if (error.result === "unknown") return "El mod no confirmó el resultado de la consulta. Puedes volver a consultar el inventario.";
  return error.message;
}
async function consultInventory() {
  const view = state.selected?.inventory;
  if (!view || view.pending || view.editing || $("#inventory-load").disabled) return;
  view.pending = true;
  view.message = "";
  view.error = false;
  updateInventoryControls(view);
  try {
    const photo = await request(playerPath(view.steam, "inventory/snapshot"), {});
    if (state.selected?.inventory !== view) return;
    if (photo.photo_withheld === "permission") withheldInventoryPhoto(view, false);
    else if (photo.result === "ok" && photo.data) renderInventoryPhoto(view, photo);
    else if (inventoryAbsence.has(photo.result)) view.message = inventoryAbsence.get(photo.result);
    else throw new Error("No se recibió una foto del inventario.");
  } catch (error) {
    if (state.selected?.inventory !== view) return;
    view.message = inventoryAbsence.get(error.result) || inventoryFailure(error);
    view.error = !inventoryAbsence.has(error.result);
  } finally {
    view.pending = false;
    if (state.selected?.inventory === view) {
      if (view.message) markInventoryStale(view);
      updateInventoryControls(view);
    }
  }
}
function updateInventoryAge() {
  if (!$("#detail").open || $("#player-inventory").hidden) return;
  const time = $("#inventory-age");
  if (!time) return;
  const seconds = Math.max(0, (Date.now() - Date.parse(time.dateTime)) / 1000);
  const text = "hace " + age(seconds);
  if (time.textContent !== text) time.textContent = text;
}
function inventoryOrigin(photo, stale = false) {
  const offline = photo.source === "disconnect";
  const stamp = photo.taken_at;
  const date = new Date(typeof stamp === "number" ? stamp * 1000 : Date.parse(stamp));
  let when = "fecha desconocida";
  if (Number.isFinite(date.getTime())) {
    // Sin hora del mod, taken_at es la recepción del panel, incluso para una foto antigua.
    const raw = photo.data.taken_at;
    const receipt = offline && !(Number.isFinite(raw) || (typeof raw === "string" && raw.length));
    when = (receipt ? "recibida " : "") + `<time id="inventory-age" datetime="${date.toISOString()}" title="${esc(date.toLocaleString("es-ES"))}">hace ${age(Math.max(0, (Date.now() - date.getTime()) / 1000))}</time>`;
  }
  const source = offline ? "Foto al desconectar" : stale ? "Capturada en vivo" : "En vivo";
  return badge(stale ? "Foto obsoleta" : source, offline || stale ? "warn" : "good") +
    ` <span aria-hidden="true">·</span> <span>${stale ? source + " · " : ""}${when}</span>`;
}
function markInventoryStale(view) {
  if (view.photo) put($("#inventory-origin"), inventoryOrigin(view.photo, true));
}
function clearInventoryPhoto(view) {
  view.photo = null;
  view.entries = null;
  view.index = 0;
  $("#inventory-layout").hidden = true;
  $("#inventory-truncated").hidden = true;
  $("#paperdoll-count").textContent = "";
  for (const id of ["inventory-tree", "inventory-object", "inventory-cargo", "inventory-contents", "paperdoll-slots", "paperdoll-other-slots"]) {
    put($("#" + id), "");
  }
}
function withheldInventoryPhoto(view, applied) {
  const message = applied ? "Edición aplicada; la foto no se muestra porque ya no tienes permiso." :
    "La foto no se muestra porque ya no tienes permiso.";
  view.withheld = { message, applied };
  view.message = message;
  view.error = !applied;
  return { message, tone: applied ? "success" : "warn" };
}
function inventoryHealth(item) {
  return item.health01 == null ? null : number.format(item.health01 * 100) + " %";
}
function inventoryQuantity(item) {
  if (item.quantity_max != null) return (item.quantity ?? "—") + "/" + item.quantity_max;
  return item.quantity == null ? null : String(item.quantity);
}
function cargoPosition(place) { return `Fila ${place.row + 1}, col. ${place.col + 1}`; }

// Por filas, de izquierda a derecha. Las coordenadas pertenecen al SVG propio.
const paperdollSlots = new Map([
  ["headgear", ["Cabeza", 85, 24]],        ["eyewear", ["Gafas", 85, 44]],
  ["mask", ["Cara / Máscara", 85, 57]],    ["back", ["Espalda", 108, 99]],
  ["shoulder", ["Hombro · Shoulder", 52, 94]], ["melee", ["Hombro · Melee", 118, 94]],
  ["body", ["Cuerpo", 85, 143]],           ["vest", ["Chaleco", 85, 112]],
  ["armband", ["Brazalete", 43, 120]],     ["gloves", ["Manos · Guantes", 26, 201]],
  ["hips", ["Cadera / Cinturón", 85, 195]], ["hands", ["En las manos", 145, 215]],
  ["legs", ["Piernas", 70, 260]],          ["feet", ["Pies", 69, 402]],
]);
function paperdollSlotKey(view, item) {
  if (item === view.photo.data.hands) return "hands";
  const key = rawInventorySlot(item).toLowerCase();
  if (key === "head") return "headgear";
  if (key === "face") return "mask";
  return key;
}
function inventoryItemName(item) {
  return [item.display_name, item.displayName, item.name].find((name) => typeof name === "string" && name.trim()) || item.type;
}
// La foto da salud relativa. Los cortes corresponden a los valores de daño vanilla.
const inventoryHealthLevels = [
  [0, "ruined", "Ruinoso"], [0.3, "badly-damaged", "Muy dañado"], [0.5, "damaged", "Dañado"],
  [0.7, "worn", "Usado"], [1, "pristine", "Prístino"],
];
function inventoryCondition(item) {
  const health = item.health01;
  const level = Number.isFinite(health) && inventoryHealthLevels.find(([limit]) => health <= limit);
  const [, tone, label] = level || [null, "unknown", "Estado desconocido"];
  return `<span class="inventory-condition ${tone}">${label}</span>`;
}
// Dibujos propios de las ranuras y familias de objetos del inventario de lectura.
const gearPaths = {
  headgear: "M3 15v-3a9 9 0 0 1 18 0v3H3Zm0 0-1 2h13l2 3h3l1-5M8 5v5m8-5v5",
  mask: "m4 6 8 3 8-3v9l-8 6-8-6Zm4 7 4 3 4-3",
  eyewear: "M2 9h8v4a4 4 0 0 1-8 0Zm12 0h8v4a4 4 0 0 1-8 0Zm-4 2h4M2 9l2-4m18 4-2-4",
  body: "m9 3-5 3-2 12 4 1 2-9-1 11h10l-1-11 2 9 4-1-2-12-5-3-3 4Zm3 4v14M8 15h2m4 0h2",
  vest: "M5 3h4q3 8 6 0h4v6l2 3-2 9H5l-2-9 2-3Zm3 7h8M5 14h14m-9 0v6m4-6v6",
  back: "M9 5V3h6v2M5 9q0-4 4-4h6q4 0 4 4v12H5ZM3 12v7m18-7v7M8 21v-7h8v7M9 10h6",
  armband: "m3 8 16-4 2 12-16 4Zm1 3 15-4M5 17l15-4",
  gloves: "M7 21 3 12q-1-4 2-3l3 4V5q0-3 3-1v6-7q1-2 3 0v7-6q1-2 3 1v6-4q2-2 3 1l-1 8-3 5ZM8 18h9",
  hips: "M2 9h7v6H2Zm13 0h7v6h-7ZM9 8h6v8H9Zm4 4h3M5 9v6m14-6v6",
  legs: "M6 3h12l2 18h-6l-2-11-2 11H4Zm0 4h12M6 13h3m6 0h3",
  feet: "M5 3h8v9l7 3q2 1 1 5H3v-6Zm-2 14h18M9 7h4m-4 3h4",
  hands: "m2 16 4-3 6 1 5-4q3-1 3 2l-7 7-5 1-4 2ZM8 8l5-3 4 2-5 3Zm0 0v3m5-6V2",
  mag: "M7 3h10v14l-2 4H7Zm3 4h4m-4 4h4m-4 4h3",
  optic: "M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18Zm0 0v5m0 8v5M3 12h5m8 0h5",
  can: "M5 6q7-5 14 0v13q-7 4-14 0Zm0 0q7 4 14 0M5 10q7 4 14 0M5 16q7 4 14 0",
  flask: "M9 2h6v5l3 4v10H6V11l3-4Zm0 4h6M6 12h12M6 18h12",
  aid: "M4 5h16l2 3v10l-2 2H4l-2-2V8Zm8 4v7m-3.5-3.5h7",
  roll: "M4 12a8 8 0 1 0 16 0 8 8 0 0 0-16 0Zm5 0a3 3 0 1 0 6 0 3 3 0 0 0-6 0Zm11 0v8h-8",
  box: "m3 7 9-4 9 4v10l-9 4-9-4Zm0 0 9 4 9-4m-9 4v10M8 5l9 4v4",
};
function gearIcon(key) {
  return `<svg class="gear-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${gearPaths[key]}"/></svg>`;
}
function gearGlyph(item) {
  const name = item.type;
  if (/magazine|^mag_/i.test(name)) return "mag";
  if (/optic|scope/i.test(name)) return "optic";
  if (/bottle|canteen|flask/i.test(name)) return "flask";
  if (/can$|canned/i.test(name)) return "can";
  if (/aid|bandage|vitamin|tablet|medical/i.test(name)) return "aid";
  if (/tape|rope|roll/i.test(name)) return "roll";
  return "box";
}
const gearSlots = [
  ["headgear", "Cabeza"], ["eyewear", "Ojos"], ["mask", "Cara"], ["back", "Espalda"],
  ["body", "Cuerpo"], ["vest", "Chaleco"], ["armband", "Brazalete"], ["gloves", "Guantes"],
  ["hips", "Cintura"], ["legs", "Piernas"], ["feet", "Pies"],
];
const gearStates = {
  pristine: ["●", "Prístino"], worn: ["◕", "Desgastado"], damaged: ["◐", "Dañado"],
  "badly-damaged": ["◔", "Muy dañado"], ruined: ["×", "Ruina"], unknown: ["?", "Sin estado"],
};
function gearItem(item, label, glyph, place) {
  const type = String(item.type);
  const name = type.replace(/_(?:green|olive|black|white|blue|red|grey|brown|tan|beige|camo)$/i, "")
    .replace(/_/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2");
  const level = Number.isFinite(item.health01) && inventoryHealthLevels.find(([limit]) => item.health01 <= limit);
  const tone = level ? level[1] : "unknown", [symbol, condition] = gearStates[tone];
  const qty = inventoryQuantity(item);
  const title = [type, label, rawInventorySlot(item), condition, inventoryHealth(item), qty,
    place && `${cargoPosition(place)} · ${place.w} × ${place.h}`].filter(Boolean).join(" · ");
  const coords = place ? ` data-cell="${esc([place.col, place.row, place.w, place.h].join(","))}"` : "";
  return `<button type="button" class="gear-piece ${tone}" aria-label="${esc(title)}"${coords}>
    ${place ? "" : `<span class="gear-label">${esc(label)}</span>`}
    ${gearIcon(glyph)}<strong>${esc(name)}</strong>
    <span class="gear-info"><span class="gear-health">${symbol}<span>${condition}</span></span>${qty == null ? "" : `<b>${esc(qty)}</b>`}</span>
    </button>`;
}
function gearGrid(cargo, name) {
  const { w, h } = cargo, cells = [], outside = [];
  const valid = (n) => Number.isSafeInteger(n) && n > 0;
  const grid = valid(w) && valid(h);
  for (const p of cargo.items || []) {
    const fits = grid && Number.isSafeInteger(p.col) && p.col >= 0 && Number.isSafeInteger(p.row) && p.row >= 0 && valid(p.w) && valid(p.h) &&
      p.col + p.w <= w && p.row + p.h <= h;
    if (fits) cells.push(gearItem(p.item, name, gearGlyph(p.item), p));
    else outside.push(gearItem(p.item, "Fuera de rejilla", gearGlyph(p.item)));
  }
  return (grid ? `<div class="gear-grid" data-size="${esc(w)},${esc(h)}" role="group" aria-label="${esc(name)} · ${esc(w)} × ${esc(h)}">${cells.join("")}</div>` : "") +
    (outside.length ? `<p class="notice warn">Hay objetos fuera de la rejilla indicada.</p><div class="gear-extras">${outside.join("")}</div>` : "");
}
// Solo se aplican números enteros comprobados. No se emiten estilos en el HTML.
function positionGear(root) {
  for (const board of $$(".gear-grid", root)) {
    const [w, h] = board.dataset.size.split(",");
    board.style.setProperty("--cols", w);
    board.style.setProperty("--rows", h);
    for (const cell of board.children) {
      const [x, y, width, height] = cell.dataset.cell.split(",").map(Number);
      cell.style.gridColumn = `${x + 1} / span ${width}`;
      cell.style.gridRow = `${y + 1} / span ${height}`;
    }
  }
}
function gearPhoto(photo) {
  const slots = new Map(), extra = [], packs = [], accessories = [];
  let partial = photo.truncated;
  const aliases = new Map([["head", "headgear"], ["face", "mask"], ["eyes", "eyewear"], ["belt", "hips"]]);
  for (const item of photo.attachments || []) {
    const raw = rawInventorySlot(item).toLowerCase(), key = aliases.get(raw) || raw;
    if (gearSlots.some(([slot]) => slot === key) && !slots.has(key)) slots.set(key, item);
    else extra.push(item);
  }
  if (photo.hands) slots.set("hands", photo.hands);
  function contents(item, label, glyph) {
    partial ||= item.truncated;
    const children = item.attachments || [];
    const extras = children.length ? `<div class="gear-extras">${children.map((child) =>
      gearItem(child, inventorySlot(child), gearGlyph(child))).join("")}</div>` : "";
    const name = String(item.type).replace(/_/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2");
    if (item.cargo) {
      const { w, h } = item.cargo;
      packs.push(`<section class="gear-pack"><h4>${gearIcon(glyph)}<span>${esc(label)} <b>${esc(name)}</b></span>
        <span class="mono">${esc(w)} × ${esc(h)}</span></h4>${extras}${gearGrid(item.cargo, name)}</section>`);
    } else if (extras) {
      accessories.push(`<section class="gear-accessories"><h4>Accesorios · ${esc(name)}</h4>${extras}</section>`);
    }
    for (const child of children) contents(child, inventorySlot(child), gearGlyph(child));
    for (const cell of item.cargo?.items || []) contents(cell.item, name, gearGlyph(cell.item));
  }
  for (const [key, label] of [["hands", "En las manos"], ...gearSlots]) {
    const item = slots.get(key);
    if (item) contents(item, label, key);
  }
  for (const item of extra) contents(item, inventorySlot(item), gearGlyph(item));
  const equipped = [...gearSlots, ["hands", "En las manos"]].map(([key, label]) => {
    const item = slots.get(key);
    return item ? gearItem(item, label, key) :
      `<div class="gear-empty"><span class="gear-label">${label}</span>${gearIcon(key)}<span>${partial ? "Sin confirmar" : "Vacía"}</span></div>`;
  });
  const others = extra.length ? `<section class="gear-accessories"><h4>Otros</h4><div class="gear-extras">${extra.map((item) =>
    gearItem(item, rawInventorySlot(item) || "Otros", gearGlyph(item))).join("")}</div></section>` : "";
  const legend = Object.entries(gearStates).filter(([key]) => key !== "unknown").map(([key, [symbol, label]]) =>
    `<span class="${key}"><b>${symbol}</b>${label}</span>`).join("");
  return `${partial ? '<p class="notice warn">Foto incompleta. Pueden faltar objetos o accesorios.</p>' : ""}
    <div class="gear-layout"><div class="gear-equipped">
      <h3 class="profile-label">${icon("user")}Equipo</h3>
      <div class="gear-board"><div class="gear-figure" aria-hidden="true"><svg viewBox="0 0 180 430"><use href="#loadout-survivor"/></svg></div>
        ${equipped.join("")}</div>
      ${accessories.join("")}${others}<div class="gear-legend">${legend}</div>
    </div><div class="gear-cargo"><h3 class="profile-label">${icon("layers")}Contenedores</h3>
      ${packs.join("") || '<p class="muted">Sin contenedores visibles.</p>'}
    </div></div>`;
}
function bindGearTips(node, signal) {
  const tip = node.querySelector(".gear-tip");
  let piece;
  function hide() { tip.hidden = true; piece = null; }
  function positionTip() {
    if (!piece || tip.hidden) return;
    const r = piece.getBoundingClientRect();
    if (r.bottom < 0 || r.top > innerHeight || !piece.isConnected) { hide(); return; }
    const x = Math.min(innerWidth - tip.offsetWidth - 14, r.left + (r.width - tip.offsetWidth) / 2);
    const y = r.top - tip.offsetHeight - 8;
    tip.style.left = Math.max(8, x) + "px";
    tip.style.top = Math.min(innerHeight - tip.offsetHeight - 8, y >= 60 ? y : r.bottom + 8) + "px";
  }
  function show(event) {
    if (event.target === tip) return;
    piece = event.target.closest(".gear-piece");
    if (!piece) { hide(); return; }
    put(tip, esc(piece.getAttribute("aria-label")));
    tip.hidden = false;
    positionTip();
  }
  node.addEventListener("focusin", show, { signal });
  node.addEventListener("focusout", hide, { signal });
  node.addEventListener("pointerover", show, { signal });
  node.addEventListener("pointerleave", hide, { signal });
  node.addEventListener("click", show, { signal });
  node.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !tip.hidden) { event.preventDefault(); hide(); }
  }, { signal });
  window.addEventListener("scroll", positionTip, { capture: true, signal });
  window.addEventListener("resize", positionTip, { signal });
}
// Cada ficha es dueña de sus peticiones y de un único plazo, independiente del refresco de /state.
function stopGearPoll(view) {
  clearInterval(view.timer);
  clearTimeout(view.timeout);
  view.timer = null;
}
function disposeLoadout(node) {
  if (!node.loadout) return;
  node.loadout.inventoryDb?.dispose(node);
  stopGearPoll(node.loadout);
  node.loadout.controller.abort();
  node.loadout = null;
  put(node, "");
}
function clearProfiles(root) {
  for (const node of $$(".profile-cftools", root)) clearCftools(node);
  for (const node of $$(".profile-inventory", root)) disposeLoadout(node);
}
function mountLoadout(node, steam, initial) {
  if (!validSteam(steam) || !node.isConnected) return;
  // Solo la cuenta de la sesión puede consultar su inventario sin inventory.view.
  if (steam !== state.me.steam64 && !has("inventory.view")) {
    disposeLoadout(node);
    node.hidden = true;
    return;
  }
  const path = playerPath(steam, "inventory");
  if (node.loadout?.path === path) {
    const view = node.loadout;
    if (!view.inventoryDb && !view.timer && !view.expired && !node.hidden) view.read();
    return;
  }
  disposeLoadout(node);
  const view = node.loadout = { path, controller: new AbortController(), read: () => update(false) };
  const { signal } = view.controller;
  node.hidden = false;
  put(node, `<section class="loadout" aria-label="Inventario">
    <div class="gear-heading"><h2>${icon("backpack")}Inventario</h2><span class="gear-stamp"></span>
      <button type="button" class="button gear-refresh" hidden>${icon("refresh")}Pedir foto nueva</button></div>
    <p class="gear-status" role="status">Cargando inventario…</p>
    <div class="gear-content"></div><div class="gear-tip" role="tooltip" hidden></div></section>`);
  const button = node.querySelector(".gear-refresh"), stamp = node.querySelector(".gear-stamp");
  const content = node.querySelector(".gear-content"), status = node.querySelector(".gear-status");
  bindGearTips(node, signal);
  button.onclick = () => update(true);

  function message(text, warn = false) {
    status.classList.toggle("warn", warn);
    status.hidden = !text;
    put(status, (text ? icon(warn ? "alert" : "clock") : "") + esc(text));
  }
  function waitForPhoto() {
    message("Pidiendo foto…");
    if (view.timer) return;
    view.deadline = Date.now() + 120000;
    view.timer = setInterval(() => {
      if (Date.now() < view.deadline) view.read();
    }, 5000);
    view.timeout = setTimeout(() => {
      stopGearPoll(view);
      view.expired = true;
      view.inflight?.abort();
      button.disabled = false;
      message("La foto sigue pendiente. Se ha detenido la consulta tras dos minutos.", true);
    }, 120000);
  }
  async function update(post) {
    if (signal.aborted || (post && (button.hidden || button.disabled))) return;
    if (view.inflight) {
      if (post) view.refreshRequested = true;
      return;
    }
    const controller = view.inflight = new AbortController();
    if (post) { view.expired = false; button.disabled = true; message("Pidiendo foto…"); }
    try {
      const result = initial ?? await request(post ? path + "/snapshot" : path, post ? {} : undefined, post ? "POST" : "GET",
        AbortSignal.any([signal, controller.signal]));
      initial = null;
      if (signal.aborted || controller.signal.aborted) return;
      if (post) { waitForPhoto(); return; }
      const { photo, source_mod, taken_at, can_refresh, pending } = result;
      if (result.steam64 !== steam || (photo?.player?.steam64 && photo.player.steam64 !== steam)) {
        throw new Error("La foto no corresponde al jugador.");
      }
      if (photo?.schema === 2 && window.SGInventoryDb) {
        stopGearPoll(view);
        view.controller.abort();
        view.inventoryDb = window.SGInventoryDb;
        // Entregar el GET ya hecho. Si el agente vuelve a la foto del mod, reutilizarla también.
        initial = result;
        view.inventoryDb.mount(node, steam, async (dbSignal) => {
          const data = initial ?? await request(path, undefined, "GET", dbSignal);
          initial = null;
          if (!dbSignal.aborted && data.photo?.schema !== 2) {
            disposeLoadout(node);
            mountLoadout(node, steam, data);
          }
          return data;
        });
        return;
      }
      button.hidden = can_refresh !== true;
      put(stamp, photo ? [snapshotTime(taken_at || photo.taken_at), esc(source_mod)].filter(Boolean).join(" · ") : "");
      const html = photo ? gearPhoto(photo) :
        `<p class="gear-absent">${icon("inbox")}Sin foto de inventario: se guarda al desconectarse</p>`;
      if (content.renderedHTML !== html) {
        node.querySelector(".gear-tip").hidden = true;
        put(content, html);
        positionGear(content);
      }
      if (pending) waitForPhoto();
      else { stopGearPoll(view); message(""); }
    } catch (error) {
      if (signal.aborted || controller.signal.aborted) return;
      if (error.status === 403) {
        stopGearPoll(view);
        view.controller.abort();
        node.hidden = true;
        put(node, "");
        return;
      }
      if (!post) {
        button.hidden = true;
        put(content, "");
        put(stamp, "");
        node.querySelector(".gear-tip").hidden = true;
      }
      const warning = {
        409: "No hay canal disponible para pedir una foto nueva.",
        429: "Espera 30 segundos entre solicitudes de foto.",
        503: "Agente sin conexión. El inventario no está disponible.",
      };
      message(warning[error.status] || "No se pudo consultar el inventario.", true);
    } finally {
      if (view.inflight === controller) view.inflight = null;
      button.disabled = !!view.timer;
      if (view.refreshRequested) { view.refreshRequested = false; update(true); }
    }
  }
  view.read();
}

function containedLabel(view, entry) {
  const n = entry.contained;
  const partial = view.photo.data.truncated || entry.partial;
  return `${n} ${n === 1 ? "objeto" : "objetos"}${partial ? (n === 1 ? " visible" : " visibles") : ""}`;
}
function renderPaperdoll(view) {
  const slots = new Map(), other = [];
  function occupied(label, index) {
    const entry = view.entries[index], { item } = entry;
    const count = item.cargo || entry.contained || entry.partial ? `<span class="slot-count">${containedLabel(view, entry)}</span>` : "";
    return `<button type="button" class="paperdoll-slot occupied" data-doll-item="${index}" aria-controls="inventory-inspector" aria-pressed="false">
      <span class="slot-label">${esc(label)}</span><strong>${esc(inventoryItemName(item))}</strong>
      <span class="slot-meta">${inventoryCondition(item)}${count}</span></button>`;
  }
  view.entries.forEach(({ item, parent }, index) => {
    if (parent !== null) return;
    const key = paperdollSlotKey(view, item);
    if (!paperdollSlots.has(key)) {
      other.push(occupied(rawInventorySlot(item) || "Ranura sin especificar", index));
      return;
    }
    if (!slots.has(key)) slots.set(key, []);
    slots.get(key).push(occupied(paperdollSlots.get(key)[0], index));
  });
  const emptyLabel = view.photo.data.truncated ? "Sin confirmar" : "Vacía";
  const rows = Array.from(paperdollSlots, ([key, [label]]) => {
    const buttons = slots.get(key);
    return buttons ? `<div class="paperdoll-stack">${buttons.join("")}</div>` :
      `<div class="paperdoll-slot vacant"><span class="slot-label">${label}</span><span>${emptyLabel}</span></div>`;
  });
  put($("#paperdoll-slots"), rows.join(""));
  put($("#paperdoll-other-slots"), other.join(""));
  $("#paperdoll-other").hidden = !other.length;
  const summary = view.photo.data.truncated ? "con objeto visible" : "ocupadas";
  $("#paperdoll-count").textContent = `${slots.size} de ${paperdollSlots.size} ranuras ${summary}`;
  $("#paperdoll-marker").setAttribute("visibility", "hidden");
}
function inventoryBranch(view, index) {
  const { item, slot, parent, place, cargoNumber, children } = view.entries[index];
  const location = place ? "Carga · " + cargoPosition(place) : parent !== null ? "Adjunto · " + slot : slot;
  const health = inventoryHealth(item), quantity = inventoryQuantity(item);
  const metrics = [health && "Salud " + health, quantity && "Cantidad " + quantity].filter(Boolean).join(" · ");
  const reference = place ? `<span class="inventory-ref"><span class="sr-only">Objeto </span>${cargoNumber}</span> ` : "";
  const hideSlot = parent === null && item === view.photo.data.hands;
  return `<li><button type="button" class="inventory-item" data-inventory-item="${index}" aria-pressed="false">
    <span class="${hideSlot ? "sr-only" : "inventory-location"}">${reference}${esc(location)}</span><strong>${esc(inventoryItemName(item))}</strong>
    ${metrics ? '<span class="inventory-metrics">' + esc(metrics) + "</span>" : ""}</button>
    ${children.length ? "<ul>" + children.map((child) => inventoryBranch(view, child)).join("") + "</ul>" : ""}</li>`;
}
function renderInventoryPhoto(view, photo) {
  const { hands, attachments, truncated } = photo.data;
  const previous = view.entries?.[view.index]?.item;
  const sameSource = view.photo?.source === photo.source;
  view.photo = photo;
  view.withheld = null;
  view.message = "";
  view.error = false;
  view.entries = [];
  function indexItem(item, slot, parent = null, place = null, cargoNumber = null) {
    const index = view.entries.length;
    const entry = { item, slot, parent, place, cargoNumber, root: parent === null ? index : view.entries[parent].root };
    view.entries.push(entry);
    entry.children = (item.attachments || []).map((child) => indexItem(child, inventorySlot(child), index))
      .concat((item.cargo?.items || []).map((cell, n) => indexItem(cell.item, "Carga", index, cell, n + 1)));
    entry.contained = view.entries.length - index - 1;
    entry.partial = item.truncated || entry.children.some((child) => view.entries[child].partial);
    return index;
  }
  const handsList = hands ? inventoryBranch(view, indexItem(hands, "Manos")) : "";
  const equipment = attachments.map((item) => inventoryBranch(view, indexItem(item, inventorySlot(item)))).join("");
  function section(title, rows, emptyLabel) {
    return `<section><h3>${title}</h3>${rows ? "<ul>" + rows + "</ul>" : '<p class="meta">' + emptyLabel + "</p>"}</section>`;
  }
  put($("#inventory-tree"), section("Manos", handsList, "Manos vacías.") + section("Equipo", equipment, "Sin equipo en las ranuras."));
  renderPaperdoll(view);
  put($("#inventory-origin"), inventoryOrigin(photo));
  $("#inventory-truncated").hidden = !truncated;
  $("#inventory-inspector").hidden = !view.entries.length;
  $("#inventory-layout").hidden = false;
  const key = photo.source === "disconnect" ? "path" : "net";
  const selected = sameSource && previous?.[key] ? view.entries.findIndex(({ item }) =>
    item.type === previous.type && JSON.stringify(item[key]) === JSON.stringify(previous[key])) : -1;
  view.index = Math.max(0, selected);
  switchInventoryMode($("#inventory-tab-" + view.mode));
}
function renderInventoryCargo(view, owner) {
  const target = $("#inventory-cargo");
  if (owner === null) { put(target, ""); return; }
  const { item } = view.entries[owner], { w, h } = item.cargo;
  let cells = "", outside = false;
  view.entries.forEach((entry, index) => {
    const p = entry.place;
    if (entry.parent !== owner || !p) return;
    if (p.col + p.w > w || p.row + p.h > h) { outside = true; return; }
    const label = `${entry.cargoNumber}. ${entry.item.type} · ${cargoPosition(p)} · ${p.w} × ${p.h}`;
    cells += `<button type="button" class="inventory-cell" data-inventory-item="${index}" aria-pressed="false" aria-label="${esc(label)}" title="${esc(label)}">
      <b>${entry.cargoNumber}</b>${p.w > 1 ? "<span>" + esc(entry.item.type) + "</span>" : ""}</button>`;
  });
  const grid = w && h ? `<div class="inventory-scroll"><div class="inventory-grid" role="group" aria-labelledby="inventory-cargo-title">${cells}</div></div>` : "";
  put(target, `<div class="inventory-cargo-heading"><h4 id="inventory-cargo-title">Carga de ${esc(item.type)}</h4><span class="count">${w} × ${h}</span></div>${grid}` +
    (outside ? '<p class="meta">Hay objetos fuera de la rejilla indicada por el mod. Puedes consultarlos en la lista.</p>' : ""));
  if (!grid) return;
  const board = target.querySelector(".inventory-grid");
  board.style.setProperty("--cols", w);
  board.style.setProperty("--rows", h);
  for (const cell of board.children) {
    const p = view.entries[cell.dataset.inventoryItem].place;
    cell.style.gridColumn = `${p.col + 1} / span ${p.w}`;
    cell.style.gridRow = `${p.row + 1} / span ${p.h}`;
  }
}
function switchInventoryMode(tab) {
  const view = state.selected?.inventory;
  if (!view?.photo) return;
  view.mode = tab.id === "inventory-tab-doll" ? "doll" : "list";
  $("#inventory-layout").dataset.view = view.mode;
  for (const button of $$("#inventory-views [role=tab]")) {
    const active = button === tab;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    $("#" + button.getAttribute("aria-controls")).hidden = !active;
  }
  if (view.entries.length) selectInventoryItem(view.index);
  else {
    for (const id of ["inventory-object", "inventory-contents", "inventory-cargo"]) put($("#" + id), "");
    updateInventoryControls(view);
  }
}
function showPaperdollContents(view, rootIndex) {
  const root = view.entries[rootIndex], { item, children } = root;
  const position = paperdollSlots.get(paperdollSlotKey(view, item));
  const marker = $("#paperdoll-marker");
  marker.setAttribute("visibility", position ? "visible" : "hidden");
  if (position) marker.setAttribute("transform", `translate(${position[1]} ${position[2]})`);
  for (const button of $$("#inventory-doll [data-doll-item]")) {
    button.setAttribute("aria-pressed", String(Number(button.dataset.dollItem) === rootIndex));
  }
  const heading = rootIndex === view.index ? "Contenido" : "Contenido de " + inventoryItemName(item);
  const empty = root.partial || view.photo.data.truncated ? "Sin objetos visibles en esta foto." : "Sin contenido.";
  put($("#inventory-contents"), `<h4>${esc(heading)}</h4>` + (children.length ?
    "<ul>" + children.map((child) => inventoryBranch(view, child)).join("") + "</ul>" : `<p class="meta">${empty}</p>`));
}
function selectInventoryItem(index, opener) {
  const view = state.selected?.inventory, entry = view?.entries?.[index];
  if (!entry) return;
  view.index = index;
  const { item, slot, parent, place } = entry;
  const doll = view.mode === "doll";
  const name = doll ? inventoryItemName(item) : item.type;
  const position = doll && parent === null ? paperdollSlots.get(paperdollSlotKey(view, item)) : null;
  const fields = [["Ranura", position ? position[0] : slot], ["Salud", inventoryHealth(item)]];
  if (!doll || inventoryQuantity(item) != null) fields.push(["Cantidad", inventoryQuantity(item)]);
  if (name !== item.type) fields.push(["Clase", item.type, true]);
  if (!doll) fields.push(["Net", item.net.join(", "), true]);
  if (parent !== null) fields.push(["Contenedor", view.entries[parent].item.type, true]);
  if (place) fields.push(["Posición", `${cargoPosition(place)} · ${place.w} × ${place.h}`]);
  put($("#inventory-object"), `<h4 class="inventory-class">${esc(name)}</h4>${doll ? inventoryCondition(item) : ""}${facts(fields)}`);
  $("#inventory-doll-actions").hidden = $("#inventory-contents").hidden = !doll;
  if (doll) showPaperdollContents(view, entry.root);
  renderInventoryCargo(view, doll ? null : item.cargo ? index : place ? parent : null);
  for (const button of $$("#inventory-layout [data-inventory-item]")) {
    button.setAttribute("aria-pressed", String(Number(button.dataset.inventoryItem) === index));
  }
  if (opener && !opener.isConnected) {
    $("#inventory-tree [data-inventory-item='" + index + "']").focus();
  }
  updateInventoryControls(view);
}

const inventoryOrdersByPlayer = new Map();
const inventoryActionNames = { inventory_add: "Añadir", inventory_remove: "Quitar" };
function playerOrders(steam) {
  if (!inventoryOrdersByPlayer.has(steam)) inventoryOrdersByPlayer.set(steam, { pending: new Map(), results: [], version: 0, loaded: false, error: "" });
  return inventoryOrdersByPlayer.get(steam);
}
function inventoryResult(code, detail) {
  if (code === "ok" && /snapshot too large/i.test(detail || "")) return appliedWithoutPhoto(false);
  const changed = code === "not_found" && /character changed/i.test(detail);
  const obsolete = code === "not_found" || code === "type_mismatch";
  if (obsolete) return {
    message: changed ? "El personaje ha cambiado. La orden no se aplicó. Vuelve a consultar el inventario." :
      "El objeto ya no está ahí. Vuelve a consultar el inventario.",
    tone: "warn", consult: true,
  };
  const messages = {
    ok: "Orden aplicada.", cancelled: "Orden cancelada.", expired: "La orden caducó tras 30 días.",
    bad_class: "El mod no reconoce la clase como objeto de inventario.",
    no_space: "No hay espacio en el destino elegido.", not_online: "El jugador no está conectado.",
    not_alive: "El personaje está muerto. La orden no se aplicó.",
  };
  return { message: messages[code] || "El mod no pudo confirmar la operación.", tone: code === "ok" ? "success" : ["cancelled", "expired"].includes(code) ? "warn" : "error" };
}
function appliedWithoutPhoto(invalidPhoto) {
  return { message: invalidPhoto ? "Edición aplicada. La foto nueva no es válida." :
    "Edición aplicada, sin foto nueva: la foto supera el tamaño máximo.", tone: "success", consult: true };
}
function deadlineOrder(row) {
  return row?.status === "cancelled" && row.detail?.startsWith("sin respuesta del mod en");
}
function inventoryEditFailure(error, verb) {
  if (error.status === 503) return inventoryChannelDown;
  if (error.status === 409) return `Esta versión del mod no permite ${inventoryVerbs[verb]}. Actualiza el mod.`;
  if (error.status === 400) return "El panel rechazó los datos de la orden (400). " + error.message;
  if (error.status === 404 && verb === "inventory_cancel") return "La orden ya no está pendiente. Consulta su resultado en la ficha.";
  if (error.status === 502) return "El mod devolvió una foto no válida. Vuelve a consultar el inventario antes de repetir la orden.";
  return error.result ? inventoryResult(error.result, error.message).message : error.message;
}
function orderByline(actor) { return actor ? " · Enviada por " + actor : ""; }
function renderInventoryOrders(view) {
  if (!mayUseInventory(view) || state.selected?.inventory !== view) return;
  const orders = playerOrders(view.steam), rows = [...orders.pending.values()];
  const pending = rows.filter((row) => !row.checking).length;
  setCount("#inventory-orders-count", orders.loaded || rows.length ? pending : null);
  const jump = $("#inventory-orders-jump");
  jump.hidden = !rows.length && !orders.results.length;
  jump.textContent = pending ? (pending === 1 ? "1 orden pendiente" : number.format(pending) + " órdenes pendientes") : "Ver resultados";
  const summary = rows.length ? "" : orders.loaded ? "Ninguna orden pendiente." : orders.error ? "" : "Consultando…";
  const status = $("#inventory-orders-summary");
  if (status.textContent !== summary) status.textContent = summary;
  const cancelGate = inventoryGate(view, "inventory_cancel");
  notice($("#inventory-orders-error"), orders.error || (pending && mayUseInventory(view, true) && !inventoryGate(view, "inventory_snapshot") ? cancelGate : ""));
  const focused = document.activeElement?.closest("[data-inventory-cancel]");
  const body = rows.map((row) => {
    const disabled = row.cancelling || cancelGate;
    const label = row.cancelling ? "Cancelación solicitada" : "Cancelar";
    const control = !mayUseInventory(view, true) ? "" : row.checking ? '<span class="meta">' + (row.awaitingLate ? "Plazo vencido · en conciliación" : "Comprobando resultado…") + "</span>" :
      `<button type="button" class="button small" aria-haspopup="dialog" data-inventory-cancel="${esc(row.id)}" data-focus="cancel-${esc(row.id)}"
        aria-label="${esc(label + ' · ' + inventoryActionNames[row.action] + ' ' + row.type)}"${disabled ? " disabled" : ""}>${label}</button>`;
    const operator = row.actor ? `<span class="secondary">Enviada por ${linkedPlayers(row.actor, "order-actor:" + row.id)}</span>` : "";
    return `<tr><td>${timeTag(row.created_iso)}</td><td>${esc(inventoryActionNames[row.action])}${operator}</td><td class="mono">${esc(row.type)}</td><td>${control}</td></tr>`;
  }).join("");
  put($("#inventory-pending-list"), body ? `<div class="table-wrap"><table aria-label="Órdenes pendientes del jugador">
    <thead><tr><th>Fecha y hora</th><th>Acción</th><th>Objeto</th><th><span class="sr-only">Gestión de la orden</span></th></tr></thead><tbody>${body}</tbody></table></div>` : "");
  const results = orders.results.map((row) =>
    `<li><strong>${esc(inventoryActionNames[row.action])} <span class="mono">${esc(row.type)}</span></strong>
     <span class="order-outcome ${row.tone}">${linkedPlayers(row.message + orderByline(row.actor), "order-result:" + row.id)}</span></li>`).join("");
  put($("#inventory-order-results"), results ? `<h4>Resultados recientes</h4><ul>${results}</ul>` : "");
  if (focused && document.activeElement === document.body) $("#inventory-orders-title").focus();
}
async function refreshInventoryOrders() {
  const view = state.selected?.inventory;
  if (!mayUseInventory(view) || $("#player-inventory").hidden) return;
  const orders = playerOrders(view.steam), version = ++orders.version;
  renderInventoryOrders(view);
  try {
    const data = await request(playerPath(view.steam, "inventory/pending"));
    if (version !== orders.version) return;
    orders.loaded = true;
    orders.error = "";
    const ids = new Set(data.pending.map((row) => row.id));
    for (const row of data.pending) orders.pending.set(row.id, { ...orders.pending.get(row.id), ...row, checking: false });
    for (const [id, row] of orders.pending) {
      if (ids.has(id)) continue;
      if (!mayUseInventory(view, true)) { orders.pending.delete(id); continue; }
      // Solo después de que /pending confirme el cierre. El sondeo del servidor conserva así la foto de auditoría.
      row.checking = true;
      try {
        const order = await request("/api/orders/" + encodeURIComponent(id));
        if (version !== orders.version) return;
        if (deadlineOrder(order) || order.status === "unknown") {
          row.awaitingLate = true;
          continue;
        }
        if (!["ok", "error", "cancelled"].includes(order.status)) continue;
        const result = inventoryResult(order.result, order.detail);
        orders.pending.delete(id);
        orders.results.unshift({ ...row, ...result, actor: order.actor });
        if (state.selected?.inventory === view && (result.consult || order.result === "ok")) markInventoryStale(view);
        if (action?.queueId === id && action.view.steam === view.steam) receipt(action, result.message + orderByline(order.actor), result.tone, result.consult);
      } catch (error) {
        if (version !== orders.version) return;
        orders.error = error.message;
      }
    }
  } catch (error) {
    if (version !== orders.version) return;
    orders.error = "No se pudo actualizar la lista de pendientes. " + error.message;
  }
  renderInventoryOrders(view);
}
function inventoryAddress(view, item, parent = false) {
  const key = view.photo.source === "disconnect" ? "path" : "net";
  return { [(parent ? "parent_" : "") + key]: item[key] };
}
async function editInventory(spec, payload) {
  const { view, verb } = spec;
  view.editing = true;
  updateInventoryControls(view);
  try {
    let response;
    try {
      response = await request(playerPath(view.steam, "inventory/" + verb.slice("inventory_".length)), { ...payload, confirm: true });
    } catch (error) {
      if (deadlineOrder(error.receipt)) {
        spec.queueId = error.receipt.order_id;
        if (!mayUseInventory(view)) return { order: spec.queueId, message: "Plazo vencido. Pendiente de conciliación con el mod.", tone: "warn" };
        playerOrders(view.steam).pending.set(spec.queueId, { id: spec.queueId, action: verb, type: payload.type, checking: true, awaitingLate: true });
        return { message: "Plazo vencido. Pendiente de conciliación con el mod.", tone: "warn" };
      }
      if (error.receipt?.applied !== true || error.receipt.has_photo !== false) throw error;
      response = error.receipt;
    }
    if (response.result === "queued") {
      const orders = playerOrders(view.steam);
      spec.queueId = response.order_id;
      const closed = orders.results.find((row) => row.id === spec.queueId);
      if (closed) return closed;
      orders.version++;
      if (!orders.pending.has(spec.queueId)) orders.pending.set(spec.queueId, { id: spec.queueId, action: verb, type: payload.type });
      renderInventoryOrders(view);
      return { order: mayUseInventory(view) ? null : spec.queueId, message: "Se aplicará cuando el jugador vuelva a conectarse.", tone: "warn" };
    }
    const result = inventoryResult(response.result, response.detail);
    if (response.applied === true && response.has_photo === false) {
      if (state.selected?.inventory === view) markInventoryStale(view);
      if (response.photo_withheld === "permission") return withheldInventoryPhoto(view, true);
      return appliedWithoutPhoto(response.result === "bad_data");
    }
    if (response.result === "ok") {
      if (response.data && state.selected?.inventory === view) renderInventoryPhoto(view, response);
      result.message = verb === "inventory_add" ? `Se añadió ${payload.type} al inventario.` : `Se quitó ${payload.type} con todo su contenido.`;
    } else if (result.consult && state.selected?.inventory === view) {
      view.message = result.message;
      view.error = true;
      markInventoryStale(view);
    }
    return result;
  } finally {
    view.editing = false;
    if (state.selected?.inventory === view) updateInventoryControls(view);
  }
}
function removeInventoryItem(opener) {
  const view = state.selected.inventory, entry = view.entries[view.index];
  const place = entry.place ? cargoPosition(entry.place) : entry.slot;
  const location = entry.parent === null ? place : place + " · " + view.entries[entry.parent].item.type;
  const spec = {
    view, verb: "inventory_remove", title: "Quitar del inventario", submit: "Quitar objeto",
    description: `Se quitará ${entry.item.type} del inventario de ${view.name} (${location}). También se borrará todo su contenido, incluidos los cargadores y los adjuntos.`,
    run: () => editInventory(spec, { type: entry.item.type, ...inventoryAddress(view, entry.item) }),
  };
  openAction(spec, opener);
}
function addInventoryItem(opener) {
  const view = state.selected.inventory, item = view.entries?.[view.index]?.item;
  const container = item && (item.cargo || item.attachments?.length) ? item : null;
  const canTarget = container && (view.photo.source !== "disconnect" || container.path);
  const destination = container ? `<fieldset class="presets"><legend>Destino</legend>
    <label class="preset"><input class="sr-only" type="radio" name="destination" value="player" ${canTarget ? "" : "checked"}><span>Inventario del jugador</span></label>
    <label class="preset"><input class="sr-only" type="radio" name="destination" value="container" ${canTarget ? "checked" : "disabled"}><span>Dentro de ${esc(container.type)}</span></label></fieldset>
    ${canTarget ? "" : '<p class="meta">La foto no incluye la ruta del contenedor.</p>'}` : "";
  const spec = {
    view, verb: "inventory_add", title: "Añadir objeto", submit: "Añadir objeto",
    description: `Se añadirá una pieza al inventario de ${view.name}.`,
    fields: destination + `<div class="field class-field"><label for="inventory-class-input">Clase del objeto</label>
      <div class="class-input">${icon("search")}<input id="inventory-class-input" name="type" type="text" required maxlength="64" pattern="[A-Za-z0-9_]{1,64}"
        autocomplete="off" spellcheck="false" placeholder="Buscar o escribir la clase" aria-describedby="inventory-class-hint"
        role="combobox" aria-autocomplete="list" aria-controls="inventory-class-list" aria-expanded="false">
        <ul id="inventory-class-list" role="listbox" aria-label="Clases disponibles" hidden></ul></div>
      <small id="inventory-class-hint" role="status">Consultando las clases disponibles…</small></div>
      <label class="field">Cantidad (opcional)<input name="quantity" type="number" inputmode="numeric" min="1" max="1000000" step="1" placeholder="Por defecto">
      <small>Unidades o munición de la pieza. Deja el campo vacío para usar la cantidad del mod.</small></label>`,
    run: (values) => editInventory(spec, {
      type: values.get("type"), quantity: values.get("quantity") ? Number(values.get("quantity")) : null,
      ...(values.get("destination") === "container" ? inventoryAddress(view, container, true) : { parent_net: null }),
    }),
  };
  openAction(spec, opener);
  if (action === spec) bindInventorySearch();
}
function bindInventorySearch() {
  const input = $("#inventory-class-input"), list = $("#inventory-class-list"), hint = $("#inventory-class-hint");
  let version = 0, timer, active = -1, available = true;
  function expand(show) {
    list.hidden = !show || !list.childElementCount;
    if (available) input.setAttribute("aria-expanded", String(!list.hidden));
    if (list.hidden) {
      list.children[active]?.setAttribute("aria-selected", "false");
      active = -1;
      input.removeAttribute("aria-activedescendant");
    }
  }
  async function search(sequence) {
    if (!input.isConnected || input.disabled || !$("#action-dialog").open) return;
    try {
      const data = await request("/api/inventory/classes?q=" + encodeURIComponent(input.value));
      if (!input.isConnected || sequence !== version) return;
      available = data.available;
      if (!available) {
        for (const attr of ["role", "aria-autocomplete", "aria-controls", "aria-expanded"]) input.removeAttribute(attr);
        input.placeholder = "Escribe la clase exacta";
        hint.textContent = "Escribe la clase exacta. Configura types_xml en [dayz] para activar el buscador.";
        return;
      }
      list.innerHTML = data.classes.map((name, i) => `<li id="inventory-option-${i}" role="option" aria-selected="false">${esc(name)}</li>`).join("");
      hint.textContent = data.total ? (data.total > data.classes.length ? `Primeras ${data.classes.length} de ${number.format(data.total)} clases.` :
        data.total === 1 ? "Una clase disponible." : `${number.format(data.total)} clases disponibles.`) : "Sin coincidencias. Puedes escribir la clase exacta.";
      expand(document.activeElement === input);
    } catch (error) {
      if (input.isConnected && sequence === version) hint.textContent = error.status === 403 ? error.message : "No se pudo cargar el catálogo. Puedes escribir la clase exacta.";
    }
  }
  function choose(option) {
    input.value = option.textContent;
    input.setCustomValidity("");
    expand(false);
    hint.textContent = "Clase seleccionada.";
  }
  input.addEventListener("input", () => {
    if (!available) return;
    expand(false);
    list.replaceChildren();
    hint.textContent = "Buscando clases…";
    clearTimeout(timer);
    const sequence = ++version;
    timer = setTimeout(() => search(sequence), 250);
  });
  input.addEventListener("blur", () => expand(false));
  input.addEventListener("focus", () => expand(available));
  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      expand(false);
    } else if (event.key === "Enter" && active >= 0) {
      event.preventDefault();
      choose(list.children[active]);
    } else if (list.childElementCount && ["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      expand(true);
      list.children[active]?.setAttribute("aria-selected", "false");
      active = event.key === "ArrowDown" ? Math.min(active + 1, list.children.length - 1) : active <= 0 ? list.children.length - 1 : active - 1;
      const option = list.children[active];
      option.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({ block: "nearest" });
    }
  });
  list.addEventListener("mousedown", (event) => event.preventDefault());
  list.addEventListener("click", (event) => {
    const option = event.target.closest("[role=option]");
    if (option) choose(option);
  });
  input.addEventListener("invalid", () => input.setCustomValidity("Escribe una clase de hasta 64 letras, números o guiones bajos."));
  input.focus();
  search(version);
}
function cancelInventoryOrder(id, opener) {
  const view = state.selected.inventory, orders = playerOrders(view.steam), row = orders.pending.get(id);
  if (!row || row.cancelling || row.checking) return;
  const spec = {
    view, verb: "inventory_cancel", title: "Cancelar orden pendiente", submit: "Cancelar orden", dismiss: "Volver",
    description: `Se solicitará cancelar la orden de ${inventoryActionNames[row.action].toLowerCase()} ${row.type} del jugador ${view.name}.`,
    run: async () => {
      await request(playerPath(view.steam, "inventory/pending/" + encodeURIComponent(id) + "/cancel"), { confirm: true });
      spec.queueId = id;
      const closed = orders.results.find((item) => item.id === id);
      if (closed) return closed;
      orders.version++;
      if (orders.pending.has(id)) orders.pending.get(id).cancelling = true;
      renderInventoryOrders(view);
      return { message: "Cancelación solicitada. El mod confirmará el resultado.", tone: "warn" };
    },
  };
  openAction(spec, opener);
}

let action = null;
let sending = false;
function renderActionSubmit(button, label, danger) {
  button.className = "button " + (danger ? "danger-primary" : "accent");
  put(button, (danger ? icon("alert") : "") + esc(label));
}
function openAction(spec, opener) {
  if (sending) { toast("Hay una orden en curso."); return; }
  action = spec;
  $("#action-dialog").classList.toggle("inventory-action", !!spec.verb);
  $("#action-title").textContent = spec.title;
  $("#action-description").textContent = spec.server ? (spec.server.name || spec.server.id) + " · " + spec.description : spec.description;
  $("#action-fields").innerHTML = spec.fields || "";
  $("#action-fields").hidden = false;
  $("#action-cancel").textContent = spec.dismiss || "Cancelar";
  $("#action-consult").hidden = true;
  const submit = $("#action-submit");
  renderActionSubmit(submit, spec.submit, !spec.positive && spec.verb !== "inventory_add");
  submit.hidden = false;
  submit.disabled = false;
  notice($("#action-status"), "");
  showDialog($("#action-dialog"), opener);
  ($("#action-fields").querySelector("input:enabled:not([readonly]), textarea:enabled:not([readonly])") || $("#action-cancel")).focus();
}
function receipt(spec, message, tone, consult = false) {
  if (action !== spec || !$("#action-dialog").open) {
    const source = spec.server ? `${spec.server.name || spec.server.id} · ${spec.title} · ` : "";
    toast(source + message, tone === "error");
    return;
  }
  const status = $("#action-status");
  status.className = "notice " + tone;
  if (spec.banSteam && tone === "warn") {
    const [headline, ...details] = message.split("\n");
    put(status, `<strong>${esc(headline)}</strong>\n${esc(details.join("\n"))}`);
    status.hidden = false;
  } else notice(status, message);
  $("#action-fields").hidden = true;
  $("#action-submit").hidden = true;
  $("#action-consult").hidden = !consult || !!inventoryGate(spec.view, "inventory_snapshot");
  if (spec.verb === "inventory_cancel") $("#action-dialog").opener = $("#inventory-orders-title");
  if (spec.verb === "inventory_remove") $("#action-dialog").opener = $("#inventory-load");
  if (spec.returnFocus && tone === "success") $("#action-dialog").opener = spec.returnFocus;
  $("#action-cancel").textContent = "Cerrar";
  $("#action-cancel").focus();
}
async function commandResult(target, reply, current = () => true) {
  const id = reply.command_id;
  if (!id) throw new Error("No se recibió el identificador de la orden.");
  const path = serverPath("commands/" + encodeURIComponent(id), target.id);
  let command = reply;
  // El POST devuelve el resultado plano. El GET confirma la consulta en ok y anida el
  // resultado real en command.result. Nunca repetir la emisión para consultar su estado.
  while (command.status !== "done" && command.status !== "expired") {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    if (!current()) return null;
    try { command = (await request(path)).command; }
    catch (error) { throw new Error("Orden enviada, resultado sin confirmar. " + error.message); }
    if (command?.id !== id || command.server_id !== target.id) throw new Error("La respuesta no corresponde a esta orden.");
    if (!["pending", "done", "expired"].includes(command.status)) throw new Error("Estado de orden desconocido.");
  }
  const result = command === reply ? reply : command.result;
  if (command.status === "expired") throw new Error("Orden caducada · " + (result?.detail || "expired"));
  if (result?.ok !== true) throw new Error("Error de la orden · " + (result?.detail || "El agente no confirmó el resultado."));
  return result;
}
async function submitAction(event) {
  event.preventDefault();
  const spec = action, form = event.currentTarget;
  if (!spec || sending || $("#action-submit").hidden) return;
  const values = new FormData(form);
  if (spec.validate && !spec.validate(form, values)) return;
  sending = true;
  $("#action-submit").disabled = true;
  for (const field of form.querySelectorAll("input, textarea")) field.disabled = true;
  $("#action-status").className = "notice";
  notice($("#action-status"), spec.server && !spec.direct && !spec.banSteam ? "En cola · Esperando la respuesta del agente…" : "Enviando la orden…");
  try {
    if (spec.server && server.id !== spec.server.id) throw new Error("Ha cambiado el servidor. Vuelve a abrir la acción.");
    let result = await spec.run(values);
    if (spec.banSteam && result.via === "agent") {
      // El respaldo puede seguir en cola (202). Esperar la confirmación antes de anunciar el baneo.
      if (result.command_id) await commandResult(spec.server, result);
      const reason = result.fallback_reason ? "\nMotivo del respaldo: " + result.fallback_reason : "";
      result = { message: "CFTools no respondía: baneado solo en el servidor" + reason +
        "\nNo se ha registrado en CFTools ni en otros servidores de la red.", tone: "warn" };
    } else if (spec.banSteam && result.ok === true && result.via === "cftools") {
      invalidateMasterBans();
      result = { message: "Baneo confirmado en CFTools." };
    } else if (spec.server && !spec.direct) {
      const completed = await commandResult(spec.server, result);
      result = { message: "Orden completada" + (completed.detail ? " · " + completed.detail : "") };
    }
    if (spec.banSteam) refreshCftools(spec.banSteam);
    receipt(spec, result.message, result.tone || (result.order ? "" : "success"), result.consult);
    if (result.order) watchOrder(spec, result.order);
  } catch (error) {
    if (spec.direct && spec.positive && spec === action && $("#action-dialog").open && [409, 429, 503].includes(error.status)) {
      $("#action-status").className = "notice error";
      notice($("#action-status"), cfError(error));
      for (const field of form.querySelectorAll("input, textarea")) field.disabled = false;
      $("#action-submit").disabled = false;
      updateEntryExpiry(form);
      (form.elements.steam64.readOnly ? form.elements.comment : form.elements.steam64).focus();
    } else if (spec.incidentKey && spec === action && $("#action-dialog").open && ![404, 409].includes(error.status)) {
      $("#action-status").className = "notice error";
      notice($("#action-status"), error.message);
      form.elements.note.disabled = false;
      $("#action-submit").disabled = false;
      form.elements.note.focus();
    } else {
      receipt(spec, spec.verb ? inventoryEditFailure(error, spec.verb) : spec.direct || spec.banSteam ? cfError(error) : error.message, "error");
    }
  } finally {
    sending = false;
    refresh();
  }
}
function invalid(input, message) {
  input.setCustomValidity(message);
  input.reportValidity();
  return false;
}
function reasonField(max, initial = "") {
  return `<label class="field">Motivo <textarea name="reason" maxlength="${max}" required rows="2" placeholder="Indica el motivo">${esc(initial)}</textarea><small>Obligatorio · Máximo ${max} caracteres</small></label>`;
}
function cleanReason(values) { return String(values.get("reason") || "").replace(/["\x00-\x1f\x7f]/g, " ").trim(); }
function validateReason(form, values) {
  return !!cleanReason(values) || invalid(form.elements.reason, "Escribe un motivo.");
}
function entryShortcuts(steam) {
  const filtered = state.tab === "events" && eventHistory?.filters.get("steam64") === steam;
  const events = allowedView("events") && validSteam(steam) && !filtered ?
    '<button type="button" class="button small" id="events-only">' + icon("log") + 'Ver eventos</button>' : "";
  return events + entryLists.filter((list) => has(list.perm)).map(({ key, add, glyph }) =>
    `<button type="button" class="button small" aria-haspopup="dialog" data-list="${key}" data-steam="${esc(steam)}"
      data-focus="${key}:action:${esc(steam)}" disabled>${icon(glyph)}${add}</button>`).join("");
}
const localExpiry = new Intl.DateTimeFormat("es-ES", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short",
});
function updateEntryExpiry(form) {
  const preset = form.elements.expiry.value, field = form.elements.expires_at;
  const exact = preset === "custom";
  field.closest("label").hidden = field.disabled = !exact;
  field.setCustomValidity("");
  const end = exact ? new Date(field.value) : new Date();
  if (!exact) end.setDate(end.getDate() + Number(preset));
  const preview = $("#entry-preview");
  preview.dataset.end = preset !== "0" && Number.isFinite(end.getTime()) ? end.toISOString() : "";
  preview.textContent = preset === "0" ? "Acceso permanente, sin fecha de fin." :
    preview.dataset.end ? "Hasta el " + localExpiry.format(end) + " (hora local)." : "Elige la fecha y hora locales.";
}
function entryChanged(steam) {
  refreshCftools(steam);
  cfPolling.lists.dirty = true;
}
function addEntry(list, opener) {
  const steam = opener.dataset.steam || "";
  if (steam && !validSteam(steam)) return;
  const presets = [["0", "Permanente"], ["7", "7 días"], ["30", "30 días"], ["90", "90 días"], ["custom", "Fecha exacta"]];
  openAction({
    server, direct: true, positive: true, title: list.add, submit: list.add,
    description: "La entrada se aplicará en este servidor.",
    fields: `<label class="field">Steam64<input name="steam64" inputmode="numeric" autocomplete="off"
      value="${esc(steam)}" required${steam ? " readonly" : ""}></label>
      <label class="field">Comentario<textarea name="comment" required rows="2"></textarea>
        <small>Obligatorio · Máximo 256 caracteres</small></label>
      <fieldset class="presets"><legend>Caducidad</legend>${presets.map(([value, name]) =>
        `<label class="preset"><input class="sr-only" type="radio" name="expiry" value="${value}"${value === "0" ? " checked" : ""}><span>${name}</span></label>`).join("")}</fieldset>
      <label class="field" hidden>Fecha y hora locales<input type="datetime-local" name="expires_at" required disabled></label>
      <p class="meta" role="status" id="entry-preview">Acceso permanente, sin fecha de fin.</p>`,
    validate(form, values) {
      const steam64 = values.get("steam64").trim();
      if (!validSteam(steam64)) return invalid(form.elements.steam64, "Introduce un Steam64 válido de 17 cifras.");
      values.set("steam64", steam64);
      const length = [...values.get("comment").trim()].length;
      if (!length || length > 256) return invalid(form.elements.comment, "Escribe un comentario de 1 a 256 caracteres.");
      const end = $("#entry-preview").dataset.end;
      if (values.get("expiry") !== "0" && !(Date.parse(end) > Date.now())) return invalid(form.elements.expires_at, "Elige una fecha futura.");
      values.set("expires_at", end || "");
      return true;
    },
    run: async (values) => {
      const steam64 = values.get("steam64");
      await request(serverPath(list.key), {
        steam64, comment: values.get("comment").trim(), expires_at: values.get("expires_at") || null,
      });
      entryChanged(steam64);
      return { message: list.label + " · Entrada añadida para " + steam64 + "." };
    },
  }, opener);
}
function removeEntry(list, opener) {
  const steam = opener.dataset.steam, fromCard = opener.closest("#detail");
  const entry = fromCard ? fromCard.querySelector(".profile-cftools")?.profile?.status?.[list.key] :
    list.entries?.find((item) => item.steam64 === steam || (!validSteam(item.steam64) && item.cftools_id === steam));
  // Sin Steam64 conocido se quita por el ID de CFTools de la entrada (la API no da el Steam64).
  const byCftools = !fromCard && /^[0-9a-f]{24}$/.test(steam || "");
  if (!entry || !(validSteam(steam) || byCftools) || (fromCard && steam !== state.selected?.id)) return;
  const name = fromCard ? $("#detail-title").textContent : entry.name;
  openAction({
    server, direct: true, title: list.remove, submit: "Quitar",
    returnFocus: fromCard ? opener : $("#" + list.key + " input"),
    description: "Se quitará la siguiente cuenta de esta lista.",
    fields: `<p>${esc(name || "Sin nombre")} · ${byCftools ? "CFTools · " : ""}${esc(steam)}</p>` +
      (entry.comment ? `<p class="meta">${esc(entry.comment)}</p>` : ""),
    run: async () => {
      await request(serverPath(list.key + "/" + encodeURIComponent(steam)), undefined, "DELETE");
      entryChanged(steam);
      return { message: "Entrada eliminada de " + list.label + "." };
    },
  }, opener);
}
function revokeBan(opener) {
  const id = opener.dataset.revoke, fromList = opener.closest("#cf-banlist");
  const ban = fromList && masterBans.data?.bans?.find((item) => item.ban_id === id && item.active);
  const steam = fromList ? ban?.steam64 : state.selected?.id;
  if (!has("players.ban") || !id || (fromList ? !ban : !validSteam(steam))) return;
  const account = steam || ban?.cftools_id;
  const name = fromList ? ban.name : $("#detail-title")?.textContent;
  const named = name && name !== "Sin nombre" && name !== account;
  const target = named ? name + (account ? ` (${account})` : "") : account;
  const reason = ban ? ban.reason || "Sin motivo indicado" : opener.closest("li, .cf-banned").querySelector("b").textContent;
  openAction({
    direct: true, title: "Revocar baneo de CFTools", submit: "Revocar",
    description: (target ? `Se revocará el baneo de ${target} en CFTools.` : "Se revocará este baneo en CFTools.") +
      " El cambio se aplica a todos los servidores.",
    returnFocus: fromList && $("#cf-banlist-title"),
    fields: `<p>${esc(reason)}</p><p class="meta">ID · ${esc(id)}</p>`,
    run: async () => {
      await request("/api/cftools/bans/" + encodeURIComponent(id), undefined, "DELETE");
      // Si falla la relectura, la copia conservada ya debe reflejar la revocación confirmada.
      const cached = masterBans.data?.bans?.find((item) => item.ban_id === id);
      if (cached) {
        cached.active = false;
        renderMasterRows();
      }
      if (validSteam(steam)) refreshCftools(steam);
      invalidateMasterBans();
      return { message: "Baneo revocado en CFTools." };
    },
  }, opener);
}
function cftoolsAction(event) {
  if (!server) return;
  const button = event.target.closest("button[data-add-entry], button[data-remove-entry], button[data-revoke]");
  if (!button || button.disabled) return;
  const { addEntry: add, removeEntry: remove, revoke } = button.dataset;
  if (revoke) return revokeBan(button);
  const list = entryLists.find(({ key, perm }) => key === (add || remove) && has(perm));
  if (list) (add ? addEntry : removeEntry)(list, button);
}
function banPlayer(target, opener) {
  const presets = [["60", "1 h"], ["1440", "1 día"], ["10080", "7 días"], ["43200", "30 días"], ["0", "Permanente"], ["custom", "A medida"]];
  const durationFields = '<fieldset class="presets"><legend>Duración</legend>' + presets.map(([value, name], i) =>
    `<label class="preset"><input class="sr-only" type="radio" name="duration" value="${value}"${i === 0 ? " checked" : ""}><span>${name}</span></label>`).join("") + "</fieldset>" +
    '<label id="custom-duration" class="field" hidden>Minutos<input type="number" name="minutes" min="0" max="5256000" step="1" inputmode="numeric" required disabled><small>De 0 a 5 256 000 minutos. Cero indica un ban permanente.</small></label>';
  openAction({
    server, banSteam: server && target.steam64,
    title: "Banear jugador", description: `${target.name || "Sin nombre"} · Steam64 ${target.steam64}`, submit: "Aplicar ban",
    fields: (server ? '<p class="guid-note">Comprueba la cuenta y la duración. Si CFTools no responde, el baneo solo se aplicará en este servidor.</p>' :
      '<p class="guid-note">El GUID de BattlEye es calculado a partir del Steam64. Comprueba la identidad antes de aplicar el ban.</p>') + durationFields + reasonField(120),
    validate: validateReason,
    run: async (values) => {
      const minutes = Number(values.get("duration") === "custom" ? values.get("minutes") : values.get("duration"));
      const data = await request(playerPath(target.steam64, "ban"), { minutes, reason: cleanReason(values) });
      if (server) return data;
      return { message: `Ban confirmado · ${data.mode === "online" ? "Jugador en línea (online)" : "Jugador desconectado (offline)"}. Duración: ${duration(data.minutes || null)}. GUID: ${data.guid}.` };
    },
  }, opener);
}
function playerPath(steam, verb) { return serverPath("players/" + encodeURIComponent(steam) + "/" + verb); }
function kickPlayer(target, opener) {
  openAction({
    server,
    title: "Echar del servidor", description: `Se expulsará a ${target.name || target.steam64} de la sesión actual.`, submit: "Echar jugador",
    fields: reasonField(80, "Expulsado por un administrador"), validate: validateReason,
    run: async (v) => {
      const data = await request(playerPath(target.steam64, "kick"), { reason: cleanReason(v) });
      if (server) return data;
      return { message: `Expulsión confirmada · ${data.kicked} (puesto RCon ${data.slot}).` };
    },
  }, opener);
}
function resetPlayer(target, opener) {
  const queued = state.data?.health.reset_mode === "queued";
  openAction({
    title: "Resetear personaje", description: `${target.name || target.steam64} · ${queued ? "Se pondrá el reset en cola." : "El panel guardará una copia de players.db antes de resetear el personaje."}`,
    submit: "Confirmar reset", run: async () => {
      const data = await request(playerPath(target.steam64, "reset"), { confirm: true });
      return { message: data.status === "queued" ? "Reset en cola." : "Personaje reseteado. Copia de seguridad: " + data.backup };
    },
  }, opener);
}
function unban(guid, opener) {
  const ban = state.bans?.guid_bans.find((item) => item.guid === guid);
  if (!ban) return;
  openAction({
    server,
    title: "Quitar ban", description: `Se retirará el ban de ${ban.name ? ban.name + " · " : ""}${guid}. El jugador podrá volver a entrar.`,
    submit: "Quitar ban", run: async () => {
      const data = await request(serverPath("bans/guid/" + encodeURIComponent(guid) + "/remove"), {});
      if (server) return data;
      return { message: "Ban retirado y verificado en RCon." };
    },
  }, opener);
}
function groupAction(group, member, opener) {
  const dissolve = !member;
  const label = dissolve ? "Disolver grupo" : "Sacar del grupo";
  const path = "/api/groups/" + encodeURIComponent(group.id);
  openAction({
    title: label, submit: label,
    description: dissolve ? `Se disolverá «${group.name}» (${group.member_count} miembros). La bandera quedará abandonada en el mundo.` :
      `Se sacará a ${member.name || member.steam64} de «${group.name}». Si es el líder, el cargo pasará al miembro más antiguo.`,
    fields: dissolve ? `<label class="field">Escribe el nombre exacto del grupo<input name="groupName" type="text" autocomplete="off" required><small>${esc(group.name)}</small></label>` : "",
    validate: dissolve ? (form, values) => values.get("groupName") === group.name || invalid(form.elements.groupName, "El nombre debe coincidir exactamente.") : null,
    run: async (values) => {
      const data = dissolve ? await request(path + "/dissolve", { confirm_name: values.get("groupName") }) :
        await request(path + "/members/" + encodeURIComponent(member.steam64) + "/remove", {});
      return { order: data.order_id, message: "Orden enviada al mod. Esperando el resultado…" };
    },
  }, opener);
}
async function watchOrder(spec, id) {
  const terminal = { ok: "Orden aplicada", error: "La orden falló", cancelled: "Orden cancelada" };
  const waiting = { pending: "Orden enviada. Esperando la respuesta del mod.", queued: "La orden sigue en cola para el mod." };
  const path = "/api/orders/" + encodeURIComponent(id);
  let delay = 2000, retryDelay = 0, lastMessage = "";
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, delay));
    let order;
    try { order = await request(path); }
    catch (error) {
      if ([401, 403, 404].includes(error.status)) {
        receipt(spec, "Se ha detenido el seguimiento. " + error.message, "error");
        return;
      }
      retryDelay = Math.min(retryDelay ? retryDelay * 2 : 2000, 30000);
      delay = retryDelay;
      const message = `La orden ya se envió. Se reintentará la consulta en ${delay / 1000} s. ${error.message}`;
      if (message !== lastMessage && (action === spec || retryDelay === 2000)) receipt(spec, message, "warn");
      lastMessage = message;
      continue;
    }
    retryDelay = 0;
    const byline = orderByline(order.actor);
    const late = deadlineOrder(order);
    if (!late && Object.hasOwn(terminal, order.status)) {
      const tone = order.status === "ok" ? "success" : order.status === "error" ? "error" : "warn";
      receipt(spec, spec.title + " · " + terminal[order.status] + (order.detail ? ". " + order.detail : "") + byline, tone);
      refresh();
      return;
    }
    const pending = order.status === "pending";
    delay = pending ? 2000 : POLL_MS;
    const status = late ? "Plazo vencido. Pendiente de conciliación con el mod." :
      waiting[order.status] || "Resultado sin confirmar. El seguimiento continúa.";
    const message = status + byline;
    if (action === spec && message !== lastMessage) receipt(spec, message, pending ? "" : "warn");
    lastMessage = message;
  }
}
function detailAction(event) {
  const button = event.target.closest("button[data-action]");
  if (!button || button.disabled || !state.selected) return;
  const verb = button.dataset.action, id = button.dataset.id;
  const group = state.selected.kind === "group" && state.data?.groups.find((g) => g.id === state.selected.id);
  const member = group && group.members.find((m) => m.steam64 === id);
  if (group && (verb === "dissolve" || (verb === "remove" && member))) {
    groupAction(group, verb === "dissolve" ? null : member, button);
    return;
  }
  const target = member || state.selected.card || state.data?.players.find((p) => p.steam64 === id);
  if (!target || !id) return;
  if (verb === "ban") banPlayer(target, button);
  if (verb === "kick") kickPlayer(target, button);
  if (verb === "reset") resetPlayer(target, button);
}
// La cámara trabaja en metros. Sólo la proyección a pantalla invierte Z.
const camera = { size: 0, x: 0, z: 0, zoom: 1 };
const layers = { flags: true, online: true, offline: true, unknown: true };
const hiddenTiers = new Set();
const markers = new Map();
const background = { configured: null, version: 0, bitmap: null, phase: "idle", retry: 0 };
let mapFrame = 0, mapError = "", activeTip = null, drag = null;
let eventPin = null, pendingEventPin = null;
const eventCategories = {
  connection: ["Conexiones", "Conexión", "good"], disconnection: ["Desconexiones", "Desconexión"], death: ["Muertes", "Muerte", "bad"],
  hit: ["Golpes", "Golpe", "warn"], build: ["Construcción", "Construcción", "build"], item: ["Objetos", "Objeto"],
  interaction: ["Interacciones", "Interacción"], other: ["Otros", "Otro"],
};
const eventSets = {
  all: [],
  quiet: Object.keys(eventCategories).filter((key) => key !== "item"),
  combat: ["death", "hit"],
};
const serverEventLimit = 5000; // Capacidad del anillo de ServerLog.
const eventClock = new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const eventRows = new Map(), hiddenEventCategories = new Set();
let eventSince = null, eventRowId = 0, eventsError = "";
function renderEventStatus() {
  const list = $("#event-list");
  list.hidden = !list.querySelector("li:not([hidden])");
  let message = eventsError;
  if (!message) {
    if (eventSince === null) message = "Cargando eventos…";
    else if (!eventRows.size) message = "Todavía no hay eventos del servidor.";
    else if (hiddenEventCategories.size === Object.keys(eventCategories).length) message = "Selecciona una categoría para ver eventos.";
    else if (list.hidden) message = "Sin eventos en las categorías seleccionadas.";
  }
  notice($("#events-status"), message);
}
function eventPosition(entry) {
  return Array.isArray(entry.pos) && entry.pos.length === 2 && entry.pos.every(Number.isFinite) ? entry.pos : null;
}
function eventCategory(key) {
  return Object.hasOwn(eventCategories, key) ? key : "other";
}
function renderEventRow(row, entry) {
  const category = eventCategory(entry.category);
  const [, label, tone] = eventCategories[category];
  const date = new Date(entry.t * 1000);
  const time = `<time datetime="${date.toISOString()}" title="${esc(date.toLocaleDateString("es-ES"))}">${eventClock.format(date)}</time>`;
  const pos = eventPosition(entry);
  row.eventEntry = { ...entry, pos };
  row.eventSteam = entry.steam64 || steamByUid.get(entry.uid);
  const name = entry.name || row.eventSteam;
  const who = name ? playerLink(row.eventSteam, name, row.id + "-player", entry) + " " : "";
  const locate = pos ? `<button type="button" class="event-locate" aria-controls="map-stage" aria-label="Centrar el mapa en X ${pos[0]}, Z ${pos[1]}" aria-describedby="${row.id}-summary" data-focus="${row.id}-locate"${state.map ? "" : " disabled"}>${icon("map")}</button>` : "";
  row.dataset.category = category;
  row.hidden = hiddenEventCategories.has(category);
  put(row, `<div class="event-meta">${time}${badge(label, tone)}${locate}</div><div class="event-summary" id="${row.id}-summary">${who}${esc(entry.text)}</div>`);
}
function mergeServerEvents({ events, categories }) {
  const list = $("#event-list");
  // Conserva también la fracción visible de la primera fila que se está leyendo.
  const anchor = list.scrollTop > 0 && Array.from(list.children).find((row) =>
    !row.hidden && row.offsetTop + row.offsetHeight > list.scrollTop);
  const offset = anchor ? anchor.offsetTop - list.scrollTop : 0;
  const fresh = document.createDocumentFragment();
  for (const entry of events.sort((a, b) => b.t - a.t)) {
    // since incluye su segundo límite. El anillo identifica cada línea por (t, raw).
    const key = entry.t + "|" + entry.raw;
    let row = eventRows.get(key);
    if (!row) {
      row = document.createElement("li");
      row.id = "server-event-" + ++eventRowId;
      row.eventKey = key;
      eventRows.set(key, row);
      fresh.append(row);
    }
    renderEventRow(row, entry);
    eventSince = Math.max(eventSince ?? entry.t, entry.t);
  }
  list.prepend(fresh);
  while (eventRows.size > serverEventLimit) {
    const oldest = list.lastElementChild;
    eventRows.delete(oldest.eventKey);
    oldest.remove();
  }
  if (!eventRows.size) eventSince = 0;
  if (anchor?.isConnected) list.scrollTop = anchor.offsetTop - offset;
  for (const key of Object.keys(eventCategories)) setCount("#event-count-" + key, categories?.[key]);
}
function clearServerEvents() {
  eventRows.clear();
  $("#event-list").replaceChildren();
  eventSince = null;
  scheduleMap();
  for (const key of Object.keys(eventCategories)) setCount("#event-count-" + key, null);
}
async function loadServerEvents(sequence) {
  const params = new URLSearchParams({ limit: String(serverEventLimit) });
  if (eventSince !== null) params.set("since", String(eventSince));
  try {
    let data = await request(serverPath("server-events?") + params);
    if (sequence !== viewRequests.map) return;
    const total = data.categories && typeof data.categories === "object" ?
      Object.values(data.categories).reduce((sum, count) => sum + count, 0) : null;
    // Un anillo continuo no encoge y devuelve la línea del cursor o alguna posterior.
    if (total != null && (total < eventRows.size || (eventRows.size && total && !data.events.length))) {
      clearServerEvents();
      if (data.events.length < total) {
        params.set("since", "0");
        data = await request(serverPath("server-events?") + params);
        if (sequence !== viewRequests.map) return;
      }
    }
    mergeServerEvents(data);
    eventsError = "";
  } catch (error) {
    if (sequence !== viewRequests.map) return;
    eventsError = "No se pudieron actualizar los eventos. " + error.message;
    if (error.status === 401 || error.status === 403) { clearServerEvents(); clearEventPin(); }
  }
  renderEventStatus();
}
function addEventCategories(filters, controls, prefix, checked = true) {
  filters.insertAdjacentHTML("beforeend", Object.entries(eventCategories).map(([key, [label]]) =>
    `<label class="preset" data-category="${key}"><input type="checkbox" class="sr-only" value="${key}" aria-controls="${controls}"${checked ? " checked" : ""}><span>${label} <b id="${prefix}${key}">—</b></span></label>`
  ).join(""));
}
function setupServerEvents() {
  const filters = $("#event-filters"), list = $("#event-list");
  addEventCategories(filters, "event-list", "event-count-");
  filters.addEventListener("change", ({ target }) => {
    if (target.checked) hiddenEventCategories.delete(target.value); else hiddenEventCategories.add(target.value);
    for (const row of eventRows.values()) row.hidden = hiddenEventCategories.has(row.dataset.category);
    list.scrollTop = 0;
    renderEventStatus();
  });
  list.addEventListener("click", (event) => {
    const locate = event.target.closest("button.event-locate:enabled");
    if (!state.map || !locate) return;
    const item = locate.closest("li");
    locateEvent({ entry: item.eventEntry, item });
  });
}
function markLocatedItem(item) {
  for (const row of $$(":is(#event-list, #map-player-list) li.located")) {
    if (row === item) continue;
    row.classList.remove("located");
    row.querySelector("button")?.removeAttribute("aria-current");
  }
  item?.classList.add("located");
  item?.querySelector(":is(.event-locate, .map-player)")?.setAttribute("aria-current", "true");
}
function clearEventPin() {
  eventPin = pendingEventPin = null;
  markLocatedItem(null);
  $("#event-context").hidden = true;
  $("#event-context span").textContent = "";
  scheduleMap();
}
function locateEvent(pin) {
  const { entry, row, item } = pin;
  if (pin.player) entry.pos = pinPosition(pin);
  [camera.x, camera.z] = entry.pos;
  // Con 3x seguía viéndose un tercio del mundo: 6x deja unos 2,5 km de Chernarus en pantalla.
  camera.zoom = Math.max(camera.zoom, 6);
  eventPin = pin;
  markLocatedItem(item);
  const marker = $("#event-pin");
  let text = pin.label;
  if (!text) {
    const [, label] = eventCategories[eventCategory(entry.category)];
    text = [label, eventClock.format(entry.t * 1000), entry.name || entry.steam64].filter(Boolean).join(" · ");
  }
  marker.querySelector(".pin-label").textContent = text;
  marker.classList.toggle("is-player", Boolean(pin.player));
  const halo = marker.querySelector(".pin-halo");
  halo.style.animation = "none";
  void halo.offsetWidth; // Reinicia el pulso al localizar otro evento.
  halo.style.animation = "";
  $("#event-context span").textContent = [pin.player ? "" : eventDate(entry.t), entry.name || entry.steam64, entry.text,
    `X ${Math.round(camera.x)}, Z ${Math.round(camera.z)}`].filter(Boolean).join(" · ");
  $("#event-return").hidden = !row;
  $("#event-context").hidden = false;
  scheduleMap();
  const stage = $("#map-stage"), bounds = stage.getBoundingClientRect();
  if (bounds.top < 0 || bounds.bottom > window.innerHeight) stage.scrollIntoView({ block: "center" });
}
// Un jugador localizado se sigue: cada refresco del mapa mueve el alfiler con su marcador.
function pinPosition(pin) {
  const item = pin.player && markers.get(pin.player)?.item;
  return item ? [item.x, item.z] : pin.entry.pos;
}
function playerPinText(p) {
  return { label: `Jugador · ${p.name || "Sin nombre"} · ${playerStatus(p)}`, name: p.name || "Sin nombre", text: playerStatus(p) };
}
// Al refrescar, la etiqueta y la barra de contexto del jugador seguido no se quedan atrás.
function syncTrackedPin() {
  const item = eventPin?.player && markers.get(eventPin.player)?.item;
  if (!item) return;
  const { label, name, text } = playerPinText(item);
  eventPin.label = label;
  Object.assign(eventPin.entry, { pos: [item.x, item.z], name, text });
  $("#event-pin .pin-label").textContent = label;
  $("#event-context span").textContent = [name, text, `X ${Math.round(item.x)}, Z ${Math.round(item.z)}`].join(" · ");
}
function playerStatus(p) {
  return p.online == null ? "Sin confirmar" : p.online ? "En línea" : "Desconectado";
}
const mapPlayerRows = new Map();
function renderMapPlayers() {
  const list = $("#map-player-list"), players = state.map?.players || [];
  const query = $("#map-player-query").value.trim().toLowerCase(), onlineOnly = $("#map-players-online").checked;
  const online = players.filter((p) => p.online).length;
  const count = $("#map-players-count");
  count.textContent = state.map ? `${number.format(online)}/${number.format(players.length)}` : "—";
  count.title = state.map ? `${online} en línea de ${players.length} con posición` : "";
  // Con la pestaña cerrada basta el contador; al abrirla switchMapSide vuelve a pintar.
  if ($("#map-side-players").hidden) return;
  const rank = (p) => (p.online ? 0 : p.online == null ? 1 : 2);
  const shown = players.filter((p) => (!onlineOnly || p.online) &&
      (!query || (p.name || "").toLowerCase().includes(query) || String(p.uid ?? "").toLowerCase().includes(query)))
    .sort((a, b) => rank(a) - rank(b) || (a.name || "").localeCompare(b.name || "", "es") || String(a.uid ?? "").localeCompare(String(b.uid ?? "")));
  const seen = new Set();
  const rows = shown.map((p) => {
    const key = "player:" + p.uid;
    seen.add(key);
    let row = mapPlayerRows.get(key);
    if (!row) {
      row = document.createElement("li");
      row.dataset.marker = key;
      row.innerHTML = `<button type="button" class="map-player" aria-controls="map-stage"><span class="sr-only">Localizar en el mapa a </span><i aria-hidden="true"></i><span class="map-player-name"></span>${icon("map")}<span class="map-player-meta"></span></button>`;
      mapPlayerRows.set(key, row);
    }
    row.player = p;
    const layer = playerLayer(p), button = row.firstElementChild;
    button.querySelector("i").className = "key " + layer;
    button.querySelector(".map-player-name").textContent = p.name || "Sin nombre";
    button.querySelector(".map-player-meta").textContent = `${playerStatus(p)} · hace ${age(p.age_seconds)} · ${Math.round(p.x)}, ${Math.round(p.z)}`;
    const located = eventPin?.player === key;
    row.classList.toggle("located", located);
    if (located) button.setAttribute("aria-current", "true"); else button.removeAttribute("aria-current");
    return row;
  });
  for (const key of mapPlayerRows.keys()) if (!seen.has(key)) mapPlayerRows.delete(key);
  // Reordenar solo si cambia el orden: mover un nodo le quita el foco.
  const current = Array.from(list.children);
  if (current.length !== rows.length || rows.some((row, i) => current[i] !== row)) {
    const focused = list.contains(document.activeElement) ? document.activeElement.closest("li")?.dataset.marker : null;
    list.replaceChildren(...rows);
    if (focused) mapPlayerRows.get(focused)?.firstElementChild.focus({ preventScroll: true });
  }
  list.hidden = !rows.length;
  notice($("#map-players-status"), !state.map ? (mapError || "Cargando posiciones…") : !players.length ? "Sin posiciones registradas." :
    !rows.length ? "Ningún jugador coincide con la búsqueda." :
    query || onlineOnly ? `${number.format(rows.length)} de ${number.format(players.length)} jugadores` : "");
}
function locatePlayer(row) {
  const p = row.player, key = row.dataset.marker;
  // La capa del jugador puede estar apagada: se enciende para que se vea su marcador bajo el alfiler.
  const layer = playerLayer(p);
  if (!layers[layer]) {
    layers[layer] = true;
    const input = $(`#map-layers input[data-layer="${layer}"]`);
    if (input) input.checked = true;
  }
  const { label, name, text } = playerPinText(p);
  locateEvent({ entry: { pos: [p.x, p.z], name, text }, item: row, player: key, label });
}
function switchMapSide(tab) {
  for (const button of $$("#map-side-tabs [role=tab]")) {
    const active = button === tab;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    $("#" + button.getAttribute("aria-controls")).hidden = !active;
  }
  // El título de la tarjeta sigue a la pestaña; el enlace a Eventos solo tiene sentido en la suya.
  const players = tab.id === "map-side-tab-players";
  $("#events-title > :not([data-icon], #players-title-label)").hidden = players;
  $("#events-title-icon").hidden = players;
  $("#players-title-icon").hidden = !players;
  $("#players-title-label").hidden = !players;
  $("#events-title-meta").hidden = players;
  if (players) renderMapPlayers();
}
function setupMapPlayers() {
  bindTabs($$("#map-side-tabs [role=tab]"), switchMapSide);
  const query = $("#map-player-query");
  query.addEventListener("input", renderMapPlayers);
  $("#map-players-online").addEventListener("change", renderMapPlayers);
  query.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      const first = $("#map-player-list li");
      if (state.map && first) { event.preventDefault(); locatePlayer(first); }
    } else if (event.key === "Escape" && query.value) {
      event.preventDefault();
      event.stopPropagation();
      query.value = "";
      renderMapPlayers();
    }
  });
  $("#map-player-list").addEventListener("click", (event) => {
    const button = event.target.closest("button.map-player");
    if (state.map && button) locatePlayer(button.closest("li"));
  });
}
// El historial conserva sus filtros y su cursor al cambiar de pestaña, nunca de servidor.
let eventHistory, eventSearchTimer, eventRetryTimer, eventRetryAt = 0;
const eventDay = new Intl.DateTimeFormat("es-ES", { day: "2-digit", month: "2-digit", year: "numeric" });
function eventDate(t) {
  const date = new Date(t * 1000);
  return eventDay.format(date) + " " + eventClock.format(date);
}
function eventInputTime(ms) {
  const date = new Date(ms);
  return new Date(ms - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
function socialLink() {
  return new URLSearchParams(location.hash.slice(1)).get("tab") === "social";
}
function eventLink() {
  const link = new URLSearchParams(location.hash.slice(1));
  return link.get("tab") === "events" ? link : null;
}
function syncEventLink() {
  // El formulario se inicializa antes de restaurar la pestaña del enlace.
  if (!state.tab) return;
  const url = new URL(location.href);
  if (state.tab === "events" && eventHistory) {
    const params = new URLSearchParams({ tab: "events", server: server.id });
    for (const [key, value] of eventHistory.filters) params.set(key, value);
    url.hash = params;
  } else if (eventLink()) url.hash = "";
  if (url.href !== location.href) history.replaceState(history.state, "", url);
}
function restoreEventLink() {
  const link = eventLink();
  if (!link || link.get("server") !== server.id) return false;
  $("#events-search").value = (link.get("q") || "").slice(0, 100);
  if (validSteam(link.get("steam64"))) setEventPlayer(link.get("steam64"));
  if (link.has("categories")) {
    const keys = link.get("categories").split(",");
    for (const input of $$("#events-categories input")) input.checked = keys.includes(input.value);
  }
  for (const key of ["since", "until"]) {
    if (/^\d{1,11}$/.test(link.get(key))) $("#events-" + key).value = eventInputTime(Number(link.get(key)) * 1000);
  }
  clearEventPages();
  return true;
}
function setEventPlayer(steam, name) {
  const player = $("#events-player");
  player.dataset.steam = steam;
  player.hidden = false;
  player.title = "Quitar filtro de jugador · " + steam;
  player.setAttribute("aria-label", "Quitar filtro de jugador · " + (name || steam));
  put(player, icon("user") + "Solo " + esc(name || steam) + icon("close"));
}
function resetEventFilters() {
  $("#events-query").reset();
  $("#events-player").hidden = true;
  delete $("#events-player").dataset.steam;
  $("#events-player").removeAttribute("title");
  $("#events-player").removeAttribute("aria-label");
  put($("#events-player"), "");
}
function resetEventHistory() {
  clearEventPin();
  eventRetryAt = 0;
  resetEventFilters();
  clearEventPages();
}
function updateEventClear() {
  // También se pueden limpiar las casillas si se han marcado todas a mano.
  $("#events-clear").disabled = $("#events-player").hidden && !$$("#events-query input").some((input) =>
    input.type === "checkbox" ? input.checked : input.value || !input.validity.valid);
}
function clearEventPages() {
  clearTimeout(eventSearchTimer);
  eventSearchTimer = null;
  eventHistory?.polling?.abort();
  const filters = new URLSearchParams();
  eventHistory = { filters, next: null, pending: [], loaded: 0, matched: 0, busy: false };
  const q = $("#events-search").value.trim(), player = $("#events-player");
  if (q) filters.set("q", q);
  if (!player.hidden) filters.set("steam64", player.dataset.steam);
  const categories = $$("#events-categories input:checked").map((input) => input.value);
  if (categories.length && categories.length < Object.keys(eventCategories).length) filters.set("categories", categories.join(","));
  const since = $("#events-since"), until = $("#events-until");
  // datetime-local expresa hora local y el último minuto se incluye entero.
  const start = Date.parse(since.value) / 1000, end = Date.parse(until.value) / 1000 + 59;
  if (since.value) filters.set("since", String(start));
  if (until.value) filters.set("until", String(end));
  let problem = "";
  if (!since.validity.valid || !until.validity.valid) problem = "Completa la fecha y la hora.";
  else if (start > end) problem = "La fecha de inicio debe ser anterior a la de fin.";
  eventHistory.invalid = !!problem;
  const count = filters.size - Number(filters.has("since") && filters.has("until"));
  $("#events-filters summary").textContent = "Filtros" + (count ? " · " + count + (count === 1 ? " activo" : " activos") : "");
  $("#events-categories").classList.toggle("filtered", count > 0);
  $("#events-all").hidden = filters.has("categories");
  const included = filters.has("categories") ? categories : [];
  for (const button of $$("#events-sets button")) {
    const keys = eventSets[button.dataset.set];
    button.setAttribute("aria-pressed", keys.length === included.length && keys.every((key) => included.includes(key)));
  }
  updateEventClear();
  $("#events-share").hidden = !count || !!problem;
  $("#tab-events").removeAttribute("aria-busy");
  $("#events-new").hidden = $("#events-pager").hidden = true;
  $("#events-total").textContent = problem ? "Revisa los filtros" : "Buscando eventos…";
  $("#events-body").innerHTML = empty(6, problem || "Cargando eventos…", !!problem);
  $("#tab-events .table-wrap").scrollTop = 0;
  setEventCounts();
  syncEventLink();
}
function setEventCounts(categories) {
  const valid = categories && typeof categories === "object" && !Array.isArray(categories);
  for (const key of Object.keys(eventCategories)) setCount("#events-count-" + key, valid ? categories[key] ?? 0 : null);
}
function eventHighlight(text, query) {
  if (!query) return esc(text);
  const literal = query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return String(text ?? "").split(new RegExp("(" + literal + ")", "gi"))
    .map((part, i) => i % 2 ? "<mark>" + esc(part) + "</mark>" : esc(part)).join("");
}
function historyEventRow(entry, query) {
  const row = document.createElement("tr"), date = new Date(entry.t * 1000);
  const [, label, tone] = eventCategories[eventCategory(entry.category)];
  const steam = entry.steam64 || steamByUid.get(entry.uid), name = entry.name || steam;
  const pos = eventPosition(entry), key = "event-history-" + ++eventRowId;
  const who = name ? playerLink(steam, name, key, entry, query) : "—";
  const only = validSteam(steam) && $("#events-player").hidden ?
    `<button type="button" class="event-only" data-steam="${steam}" title="Solo este jugador" aria-label="Solo este jugador · ${esc(name)}">${icon("filter")}</button>` : "";
  const locate = pos ? `<button type="button" class="event-point mono" aria-controls="map-stage" aria-label="Centrar el mapa en X ${pos[0]}, Z ${pos[1]}">${icon("map")}<span>${position(pos)}</span></button>` : "";
  row.eventEntry = entry;
  row.tabIndex = -1;
  row.innerHTML = `<td data-label="Hora" class="mono"><time datetime="${date.toISOString()}" title="${esc(eventDate(entry.t))}">${eventClock.format(date)}</time></td>
    <td data-label="Categoría">${badge(label, tone)}</td><td data-label="Jugador"><div class="event-actor">${who}${only}</div></td>
    <td data-label="Descripción">${eventHighlight(entry.text, query)}</td><td data-label="Posición">${locate}</td>
    <td data-label="Copiar"><button type="button" class="event-copy" aria-label="Copiar texto visible del evento" title="Copiar texto visible">${icon("copy")}</button></td>`;
  return row;
}
function insertEventPage(events, prepend = false) {
  if (!events.length) return;
  const body = $("#events-body"), page = eventHistory, fragment = document.createDocumentFragment();
  const today = new Date(), yesterday = new Date();
  yesterday.setDate(today.getDate() - 1);
  let day = prepend ? "" : body.lastElementChild?.dataset.day, first;
  if (!page.loaded) body.replaceChildren();
  for (const entry of events) {
    const row = historyEventRow(entry, page.filters.get("q"));
    row.dataset.day = eventDay.format(entry.t * 1000);
    if (day !== row.dataset.day) {
      day = row.dataset.day;
      const title = day === eventDay.format(today) ? "Hoy" : (day === eventDay.format(yesterday) ? "Ayer · " : "") + day;
      const separator = document.createElement("tr");
      separator.className = "event-day";
      separator.dataset.day = day;
      separator.innerHTML = `<td colspan="6">${esc(title)}</td>`;
      fragment.append(separator);
    }
    if (prepend) row.classList.add("event-flash");
    fragment.append(row);
    first ||= row;
  }
  if (prepend) {
    if (body.firstElementChild?.dataset.day === day) body.firstElementChild.remove();
    body.prepend(fragment);
  } else body.append(fragment);
  page.loaded += events.length;
  return first;
}
function renderEventPager() {
  const page = eventHistory, more = $("#events-more"), retry = $("#events-retry"), button = $("#events-new");
  const count = page.pending.length;
  const wait = Math.ceil(Math.max(eventRetryAt - Date.now(),
    page.failed === "poll" ? page.nextPoll - performance.now() : 0) / 1000);
  button.hidden = !count && !page.overflow;
  button.textContent = page.overflow || ((count === 1 ? "1 evento nuevo" : number.format(count) + " eventos nuevos") + " · Mostrar");
  const total = number.format(page.matched);
  $("#events-total").textContent = page.error && !page.loaded ? "Error al cargar eventos" :
    page.matched === 1 ? "1 evento" : total + " eventos";
  $("#events-loaded").textContent = page.loaded ? `Mostrando ${number.format(page.loaded)} de ${total}` +
    (page.next == null && !count && !page.overflow ? " · Fin del historial" : "") : "";
  $("#events-pager").hidden = !page.loaded && !page.error;
  $("#events-error").textContent = page.error || "";
  $("#events-error").hidden = !page.error;
  retry.hidden = !page.error;
  retry.disabled = wait > 0 || page.busy || !!page.polling;
  retry.textContent = wait > 0 ? `Reintentar en ${wait} s` : "Reintentar";
  more.hidden = page.next == null || page.failed === "more";
  more.disabled = page.busy || eventRetryAt > Date.now();
  more.textContent = page.busy ? "Cargando…" : "Cargar más";
  clearTimeout(eventRetryTimer);
  if (wait > 0) eventRetryTimer = setTimeout(() => {
    if (page === eventHistory) renderEventPager();
  }, 1000);
}
function eventFailure(page, error, operation) {
  if (error.status === 401 || error.status === 403) {
    resetEventHistory();
    page = eventHistory;
    operation = "initial";
  }
  if ([429, 503].includes(error.status)) {
    const after = error.retryAfter;
    const delay = /^\d+$/.test(after) ? Number(after) * 1000 : Date.parse(after) - Date.now();
    eventRetryAt = Math.max(eventRetryAt, Date.now() + Math.max(30000, Number.isFinite(delay) ? delay : 0));
  }
  setEventCounts();
  page.failed = operation;
  page.error = error.message;
  if (!page.loaded) $("#events-body").innerHTML = empty(6, "No se pudieron cargar los eventos.", true);
  renderEventPager();
}
async function requestEvents(params, signal) {
  const data = await request(serverPath("server-events?") + params, undefined, "GET", signal);
  const { events, matched, next_before: next } = data;
  if (!Number.isInteger(matched) || !Array.isArray(events) || !(next === null || typeof next === "string")) {
    throw new Error("Respuesta de eventos incompleta.");
  }
  return data;
}
// Una sola lectura incremental. El cursor de páginas antiguas sigue disponible durante el sondeo.
async function pollEventHistory(page) {
  if (page.polling || page.overflow || page.failed === "more" || performance.now() < page.nextPoll) return;
  const controller = page.polling = new AbortController();
  page.nextPoll = performance.now() + 5000;
  const params = new URLSearchParams(page.filters);
  const head = page.pending[0] || page.head;
  params.set("since", String(Math.max(Number(params.get("since")), Math.floor(head.t))));
  params.set("limit", "500");
  try {
    const { events, categories, matched } = await requestEvents(params, controller.signal);
    if (page !== eventHistory || controller.signal.aborted) return;
    const overlap = events.findIndex((entry) => entry.t === head.t && entry.raw === head.raw);
    if (overlap < 0 || overlap + page.pending.length > 500) {
      page.overflow = matched > 500 || overlap >= 0 ? "Más de 500 eventos nuevos · Actualizar" :
        "El historial ha cambiado · Actualizar";
    } else {
      page.pending = events.slice(0, overlap).concat(page.pending);
      // matched aquí solo cuenta desde el segundo del sondeo.
      page.matched += overlap;
    }
    if (page.failed !== "more") {
      page.error = page.failed = null;
      setEventCounts(categories);
    }
    renderEventPager();
  } catch (error) {
    if (!controller.signal.aborted && page === eventHistory) eventFailure(page, error, page.failed || "poll");
  } finally {
    page.polling = null;
    if (page === eventHistory && page.error) renderEventPager();
  }
}
async function loadEventHistory(more = false, retry = false) {
  const page = eventHistory, panel = $("#tab-events");
  if (!allowedView("events") || state.tab !== "events" || document.hidden || eventSearchTimer ||
      page.invalid || page.busy || (more && page.next == null)) return;
  if (Date.now() < eventRetryAt) {
    if (!page.error && !page.loaded) eventFailure(page, new Error("Espera para volver a consultar el servidor."), "initial");
    return;
  }
  if (!more && page.head) return pollEventHistory(page);
  if (!retry && page.failed) return;
  if (!more && performance.now() < page.nextPoll) return;
  page.busy = true;
  panel.setAttribute("aria-busy", "true");
  if (more) renderEventPager();
  else $("#events-total").textContent = "Buscando eventos…";
  try {
    const params = new URLSearchParams(page.filters);
    params.set("limit", "100");
    if (more) params.set("before", page.next);
    const { events, categories, matched, next_before: next } = await requestEvents(params);
    if (page !== eventHistory) return;
    if (more && page.next === next) throw new Error("El cursor de eventos no avanzó.");
    const first = insertEventPage(events);
    if (!more) {
      page.head = events[0];
      page.matched = matched;
      if (!first) {
        page.nextPoll = performance.now() + 5000;
        $("#events-body").innerHTML = empty(6, "No hay eventos con estos filtros.");
      }
    }
    page.next = next;
    if (eventRetryAt <= Date.now()) {
      page.error = page.failed = null;
      setEventCounts(categories);
    }
    if (more && first && state.tab === "events") {
      first.focus({ preventScroll: true });
      first.scrollIntoView({ block: "start" });
    }
  } catch (error) {
    if (page === eventHistory) eventFailure(page, error, more ? "more" : "initial");
  } finally {
    if (page === eventHistory) {
      page.busy = false;
      panel.removeAttribute("aria-busy");
      renderEventPager();
    }
  }
}
async function copyEventText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Copiado al portapapeles.");
  } catch { toast("No se pudo copiar. Selecciona y copia el texto manualmente.", true); }
}
function setupEventHistory() {
  const categories = $("#events-categories"), player = $("#events-player"), search = $("#events-search");
  addEventCategories(categories, "events-body", "events-count-", false);
  const compact = matchMedia("(max-width: 700px)");
  const layout = () => { $("#events-filters").open = !compact.matches; };
  layout();
  compact.addEventListener("change", layout);
  const offset = -new Date().getTimezoneOffset();
  $("#events-zone").textContent = "Hora local · UTC" + (offset >= 0 ? "+" : "−") + Math.floor(Math.abs(offset) / 60) +
    (offset % 60 ? ":" + String(Math.abs(offset) % 60).padStart(2, "0") : "");
  resetEventHistory();
  const apply = () => { clearEventPages(); loadEventHistory(); };
  const filterPlayer = (steam, name) => {
    if (state.tab !== "events") $("#events-query").reset();
    setEventPlayer(steam, name);
    clearEventPages();
    switchTab("events");
    player.focus();
  };
  $("#events-query").onsubmit = (event) => {
    event.preventDefault();
    if (eventSearchTimer) apply();
  };
  $("#events-query").oninput = updateEventClear;
  $("#events-query").onchange = ({ target }) => {
    if (target !== search) apply();
  };
  search.oninput = () => {
    clearTimeout(eventSearchTimer);
    eventSearchTimer = null;
    if (search.value.trim() !== (eventHistory.filters.get("q") || "")) eventSearchTimer = setTimeout(apply, 300);
  };
  $("#events-period").onclick = ({ target }) => {
    if (!target.matches("button")) return;
    const minutes = Number(target.dataset.minutes), now = Date.now();
    $("#events-since").value = minutes ? eventInputTime(now - minutes * 60000) : "";
    $("#events-until").value = minutes ? eventInputTime(now) : "";
    apply();
  };
  $("#events-sets").onclick = ({ target }) => {
    if (!target.matches("button")) return;
    const keys = eventSets[target.dataset.set];
    for (const input of $$("input", categories)) input.checked = keys.includes(input.value);
    apply();
  };
  categories.onclick = (event) => {
    const label = event.target.closest("label");
    if (!label || !event.altKey) return;
    event.preventDefault();
    for (const input of $$("input", categories)) input.checked = input === label.control;
    apply();
  };
  $("#events-clear").onclick = () => { resetEventFilters(); apply(); search.focus(); };
  $("#events-share").onclick = () => { syncEventLink(); copyEventText(location.href); };
  player.onclick = () => { player.hidden = true; apply(); search.focus(); };
  $("#detail-overview").addEventListener("click", ({ target }) => {
    if (!target.closest("#events-only") || !allowedView("events")) return;
    const { id, name } = state.selected;
    $("#detail").close();
    filterPlayer(id, name);
  });
  $("#events-body").onanimationend = ({ target }) => target.classList.remove("event-flash");
  $("#events-body").onclick = ({ target }) => {
    const button = target.closest("button"), row = button?.closest("tr"), entry = row?.eventEntry;
    if (!entry) return;
    if (button.dataset.steam) filterPlayer(button.dataset.steam, entry.name);
    if (button.matches(".event-copy")) {
      const fields = [eventDate(entry.t), ...Array.from(row.cells).slice(1, 5).map((cell) => cell.textContent.trim())];
      copyEventText(fields.filter(Boolean).join(" · "));
    }
    if (button.matches(".event-point")) {
      pendingEventPin = { entry, row };
      switchTab("map");
      $("#map-stage").focus();
    }
  };
  $("#event-dismiss").onclick = () => { clearEventPin(); $("#map-stage").focus(); };
  $("#event-return").onclick = () => {
    const row = eventPin.row;
    switchTab("events");
    if (!row?.isConnected) { search.focus(); return; }
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "center" });
    row.classList.add("event-flash");
  };
  $("#events-more").onclick = () => loadEventHistory(true);
  $("#events-retry").onclick = () => loadEventHistory(eventHistory.failed === "more", true);
  $("#events-new").onclick = () => {
    if (eventHistory.overflow) apply();
    else {
      insertEventPage(eventHistory.pending, true);
      eventHistory.head = eventHistory.pending[0];
      eventHistory.pending = [];
      renderEventPager();
    }
    const wrap = $("#tab-events .table-wrap");
    wrap.scrollTop = 0;
    wrap.focus({ preventScroll: true });
    if (compact.matches) wrap.scrollIntoView({ block: "start" });
  };
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) eventHistory.polling?.abort();
    else if (state.tab === "events") loadEventHistory();
  });
  const title = $("#events-title-label");
  const open = document.createElement("button");
  open.type = "button";
  open.className = "row-link";
  open.setAttribute("aria-controls", "tab-events");
  put(open, title.textContent + icon("arrow"));
  title.replaceWith(open);
  open.onclick = () => {
    if (hiddenEventCategories.size) {
      const inputs = $$("input", categories);
      if (inputs.some((input) => input.checked === hiddenEventCategories.has(input.value))) {
        for (const input of inputs) input.checked = !hiddenEventCategories.has(input.value);
        clearEventPages();
      }
    }
    switchTab("events");
    search.focus({ preventScroll: true });
  };
}
const clamp = (n, min, max) => Math.min(max, Math.max(min, n));
function tierColor(tier) {
  const palette = ["var(--text)", "var(--blue)", "var(--amber)", "var(--green)", "var(--danger)"];
  return palette[Math.abs(Math.trunc(Number(tier) || 1) - 1) % palette.length];
}
function mapView() {
  const stage = $("#map-stage"), w = stage.clientWidth, h = stage.clientHeight;
  const scale = (Math.max(1, Math.min(w, h) - 46) / camera.size) * camera.zoom;
  return { w, h, scale, left: w / 2 - camera.x * scale, top: h / 2 - (camera.size - camera.z) * scale };
}
function project(view, x, z) {
  return { x: view.left + x * view.scale, y: view.top + (camera.size - z) * view.scale };
}
function worldAt(view, x, y) {
  return { x: (x - view.left) / view.scale, z: camera.size - (y - view.top) / view.scale };
}
function fitMap() {
  camera.zoom = 1;
  camera.x = camera.z = camera.size / 2;
  scheduleMap();
}
function zoomMap(factor, point) {
  if (!state.map) return;
  const view = mapView();
  const pivot = point || { x: view.w / 2, y: view.h / 2 };
  const anchor = worldAt(view, pivot.x, pivot.y);
  const next = clamp(camera.zoom * factor, 1, 32);
  const scale = view.scale * next / camera.zoom;
  camera.zoom = next;
  camera.x = clamp(anchor.x - (pivot.x - view.w / 2) / scale, 0, camera.size);
  camera.z = clamp(anchor.z + (pivot.y - view.h / 2) / scale, 0, camera.size);
  scheduleMap();
}
function scheduleMap() {
  if (state.tab !== "map" || mapFrame) return;
  mapFrame = requestAnimationFrame(() => { mapFrame = 0; drawMap(); });
}
function imagePhase(phase) {
  background.phase = phase;
  renderImageStatus();
  scheduleMap();
}
function renderImageStatus() {
  const phase = state.map ? background.phase : "idle";
  const labels = { idle: "Sin datos", loading: "Cargando fondo…", server: "Imagen del servidor", portable: "Imagen de DayZ", waiting: "Rejilla", missing: "Rejilla" };
  $("#map-source").textContent = labels[phase];
  const note = phase === "waiting" ? "Generando mapa desde tu DayZ…" : phase === "missing" ?
    server ? "Para añadir el fondo, configura la imagen del terreno en [central.maps] del panel.toml del central" +
      (portableWorld() ? " o abre el panel con el cliente portable y DayZ instalado." : ".") :
    "Para añadir el fondo, configura [map].image en panel.toml o abre el panel con el cliente portable y DayZ instalado." : "";
  notice($("#map-image-note"), note);
}
async function readBitmap(path) {
  const response = await fetch(path, { credentials: "same-origin", mode: "same-origin", cache: path.startsWith("/__client/") ? "no-store" : "default" });
  if (server !== panelBoard && path === serverPath("map/image")) {
    if (response.status === 401) expiredSession();
    if (response.status === 403) toast(permissionMessage("Imagen del mapa."), true);
  }
  if (response.status !== 200) return { status: response.status };
  return { bitmap: await createImageBitmap(await response.blob()) };
}
function useBitmap(bitmap, source, version) {
  if (version !== background.version) { bitmap.close(); return; }
  background.retry = 0;
  background.bitmap?.close();
  background.bitmap = bitmap;
  imagePhase(source);
}
async function portableImage(version) {
  if (version !== background.version) return;
  try {
    const result = await readBitmap("/__client/map.png");
    if (result.bitmap) { useBitmap(result.bitmap, "portable", version); return; }
    if (version !== background.version) return;
    if (result.status === 503) {
      imagePhase("waiting");
      background.retry = setTimeout(() => {
        if (state.tab === "map" && state.map) portableImage(version);
        else background.retry = 0;
      }, 10000);
      return;
    }
  } catch { /* La rejilla sigue disponible si falla la red o la decodificación. */ }
  if (version === background.version) {
    background.retry = 0;
    imagePhase("missing");
  }
}
async function prepareImage(configured, retryMissing) {
  if (background.configured === configured) {
    if (background.phase === "waiting" && !background.retry) {
      imagePhase("loading");
      await portableImage(background.version);
      return;
    }
    if (!(retryMissing && (background.phase === "missing" || (configured && background.phase === "portable")))) return;
  }
  clearTimeout(background.retry);
  background.retry = 0;
  background.configured = configured;
  const version = ++background.version;
  background.bitmap?.close();
  background.bitmap = null;
  imagePhase("loading");
  if (configured) {
    try {
      const result = await readBitmap(serverPath("map/image"));
      if (result.bitmap) { useBitmap(result.bitmap, "server", version); return; }
    } catch { /* El cliente portable es el siguiente origen. */ }
  }
  if (portableWorld()) await portableImage(version);
  else if (version === background.version) imagePhase("missing");
}
function drawGrid(ctx, view) {
  const { w, h, left, top, scale } = view;
  const size = camera.size, side = size * scale;
  const colors = getComputedStyle($("#map-stage"));
  ctx.fillStyle = colors.backgroundColor;
  ctx.fillRect(left, top, side, side);
  if (background.bitmap) ctx.drawImage(background.bitmap, left, top, side, side);
  ctx.strokeStyle = colors.borderTopColor;
  ctx.lineWidth = 1;
  ctx.strokeRect(left, top, side, side);
  ctx.save();
  ctx.beginPath();
  ctx.rect(left, top, side, side);
  ctx.clip();
  // En mundos muy grandes, agrupa kilómetros cuando las líneas caerían en el mismo píxel.
  const step = Math.max(1, Math.ceil(7 / (1000 * scale))) * 1000;
  const labelsEvery = Math.max(1, Math.ceil(40 / (step * scale)));
  const sw = worldAt(view, 0, h), ne = worldAt(view, w, 0);
  const labelY = clamp(Math.min(top + side, h) - 6, 12, h - 4);
  const labelX = Math.max(left, 0) + 4;
  ctx.font = "11px " + colors.getPropertyValue("--mono");
  const label = (value, x, y) => {
    ctx.strokeStyle = colors.backgroundColor; ctx.lineWidth = 3;
    ctx.strokeText(value, x, y);
    ctx.fillStyle = colors.color; ctx.fillText(value, x, y);
  };
  function ticks(low, high, draw) {
    const first = Math.max(0, Math.ceil(low / step)), last = Math.floor(Math.min(size, high) / step);
    for (let i = first; i <= last; i++) draw(i * step, i % labelsEvery === 0);
  }
  function line(x1, y1, x2, y2, major) {
    ctx.beginPath();
    ctx.strokeStyle = background.bitmap ? "white" : colors.color;
    ctx.globalAlpha = background.bitmap ? (major ? .34 : .16) : (major ? .24 : .13);
    ctx.lineWidth = 1; ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    ctx.globalAlpha = 1;
  }
  ticks(sw.x, ne.x, (m, major) => {
    const x = project(view, m, 0).x;
    line(x, 0, x, h, major);
    if (major && x > labelX + 18) label(m / 1000 + " km", x + 3, labelY);
  });
  ticks(sw.z, ne.z, (m, major) => {
    const y = project(view, 0, m).y;
    line(0, y, w, y, major);
    if (major && y >= 12) label(m / 1000 + " km", labelX, Math.min(y - 3, labelY));
  });
  ctx.restore();
}
function playerLayer(p) { return p.online === null ? "unknown" : p.online ? "online" : "offline"; }
function markerLabel(kind, item) {
  const coordinates = `X ${Math.round(item.x)} · Z ${Math.round(item.z)}`;
  if (kind === "flag") return `${item.name || "Bandera"} · Nivel ${item.tier}\n${item.members} miembros · ${item.online_members == null ? "conexión sin confirmar" : item.online_members + " en línea"}\n${coordinates}`;
  const status = item.online == null ? "Sin confirmar" : item.online ? "En línea" : "Desconectado";
  return `${item.name || "Sin nombre"} · ${status}\nÚltimo registro hace ${age(item.age_seconds)}\n${coordinates}`;
}
function syncMarkers(data) {
  const seen = new Set();
  function sync(kind, id, item) {
    const key = kind + ":" + id;
    seen.add(key);
    let node = markers.get(key);
    if (!node) {
      node = document.createElement("button");
      node.type = "button";
      node.dataset.marker = key;
      node.dataset.focus = "map:" + key;
      node.dataset.id = id;
      $("#markers").append(node);
      markers.set(key, node);
    }
    node.item = item;
    node.layer = kind === "flag" ? "flags" : playerLayer(item);
    node.className = "marker " + kind;
    node.setAttribute("aria-label", markerLabel(kind, item).replaceAll("\n", ". "));
    put(node, kind === "flag" ? icon("flag") : `<i class="key ${node.layer}" aria-hidden="true"></i>`);
    if (kind === "flag") node.style.color = tierColor(item.tier);
    node.firstElementChild.style.opacity = node.layer === "offline" ? String(.58 + .42 * Math.exp(-item.age_seconds / 86400)) : "1";
  }
  for (const f of data.flags) sync("flag", f.group_id, f);
  for (const p of data.players) sync("player", p.uid, p);
  for (const [key, node] of markers) {
    if (!seen.has(key)) { node.remove(); markers.delete(key); }
  }
}
function renderTierLayers() {
  const tiers = [...new Set((state.map?.flags || []).map((f) => f.tier))].sort((a, b) => a - b);
  put($("#tier-layers"), tiers.map((tier) =>
    `<label class="layer"><input type="checkbox" data-tier="${esc(tier)}" data-focus="tier:${esc(tier)}"${hiddenTiers.has(tier) ? "" : " checked"}${layers.flags ? "" : " disabled"}><span>Nivel ${esc(tier)}</span><span class="tier-color">${icon("flag")}</span></label>`).join(""));
  $$(".tier-color").forEach((node, i) => { node.style.color = tierColor(tiers[i]); });
}
function updateMap(data, error, retryImage) {
  if (Boolean(data) !== Boolean(state.map)) {
    for (const button of $$("#event-list .event-locate")) button.disabled = !data;
  }
  state.map = data;
  mapError = error ? "No se pudo cargar el mapa. " + error.message : "";
  $("#world-size").textContent = data ? "Mundo de " + number.format(data.world_size / 1000) + " km por lado" : "";
  if (data) {
    if (camera.size !== data.world_size) { camera.size = data.world_size; fitMap(); }
    if (pendingEventPin && state.tab === "map") {
      locateEvent(pendingEventPin);
      pendingEventPin = null;
    }
    syncMarkers(data);
    if (state.tab === "map") prepareImage(data.has_image, retryImage);
  } else {
    syncMarkers({ flags: [], players: [] });
  }
  renderImageStatus();
  renderTierLayers();
  syncTrackedPin();
  renderMapPlayers();
  renderDetail();
  scheduleMap();
}
function displayTip() {
  const tip = $("#map-tip");
  const marker = activeTip && markers.get(activeTip);
  if (!marker || marker.hidden || state.tab !== "map") { tip.hidden = true; return; }
  tip.textContent = markerLabel(marker.layer === "flags" ? "flag" : "player", marker.item);
  tip.hidden = false;
  const stage = $("#map-stage");
  const x = parseFloat(marker.style.left), y = parseFloat(marker.style.top);
  tip.style.left = clamp(x + 14, 4, Math.max(4, stage.clientWidth - tip.offsetWidth - 4)) + "px";
  tip.style.top = clamp(y - tip.offsetHeight - 8, 4, Math.max(4, stage.clientHeight - tip.offsetHeight - 4)) + "px";
}
function drawMap() {
  const stage = $("#map-stage"), canvas = $("#terrain");
  if (!stage.clientWidth || !stage.clientHeight) return;
  const dpi = window.devicePixelRatio || 1;
  const width = Math.round(stage.clientWidth * dpi), height = Math.round(stage.clientHeight * dpi);
  if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpi, 0, 0, dpi, 0, 0);
  ctx.clearRect(0, 0, stage.clientWidth, stage.clientHeight);
  let enabled = 0;
  const pin = $("#event-pin");
  pin.hidden = !eventPin || !state.map;
  if (state.map) {
    const view = mapView();
    drawGrid(ctx, view);
    if (eventPin) {
      const pt = project(view, ...pinPosition(eventPin));
      pin.style.left = pt.x + "px";
      pin.style.top = pt.y + "px";
      // La etiqueta cambia de lado cerca del borde para no salirse del lienzo.
      const label = pin.querySelector(".pin-label");
      pin.classList.toggle("flip-x", pt.x + 24 + label.offsetWidth > view.w && pt.x > view.w / 2);
      pin.classList.toggle("flip-y", pt.y < 46);
    }
    for (const node of markers.values()) {
      const item = node.item;
      const visible = layers[node.layer] && (node.layer !== "flags" || !hiddenTiers.has(item.tier));
      if (visible) enabled++;
      const pt = project(view, item.x, item.z);
      node.hidden = !visible || pt.x < 0 || pt.x > view.w || pt.y < 0 || pt.y > view.h;
      if (!node.hidden) { node.style.left = pt.x + "px"; node.style.top = pt.y + "px"; }
    }
  }
  const status = mapError || (!pin.hidden ? "" : !state.map ? "Cargando posiciones…" : !markers.size ? "Sin posiciones registradas." : !enabled ? "Sin marcadores en las capas visibles." : "");
  const message = $("#map-status");
  if (message.textContent !== status || message.hidden !== !status) notice(message, status);
  $("#zoom-out").disabled = !state.map || camera.zoom <= 1;
  $("#zoom-in").disabled = !state.map || camera.zoom >= 32;
  $("#fit-map").disabled = !state.map;
  $("#zoom-level").value = Math.round(camera.zoom * 100) + " %";
  displayTip();
}
function stagePoint(event) {
  const bounds = $("#map-stage").getBoundingClientRect();
  return { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
}
function setupMap() {
  const stage = $("#map-stage");
  setupServerEvents();
  setupMapPlayers();
  new ResizeObserver(scheduleMap).observe(stage);
  $("#zoom-in").addEventListener("click", () => zoomMap(1.5));
  $("#zoom-out").addEventListener("click", () => zoomMap(1 / 1.5));
  $("#fit-map").addEventListener("click", fitMap);
  $("#map-layers").addEventListener("change", (event) => {
    const input = event.target;
    if (input.dataset.layer) layers[input.dataset.layer] = input.checked;
    if (input.hasAttribute("data-tier")) {
      const tier = Number(input.dataset.tier);
      if (input.checked) hiddenTiers.delete(tier); else hiddenTiers.add(tier);
    }
    renderTierLayers();
    scheduleMap();
  });
  stage.addEventListener("wheel", (event) => {
    if (!state.map || !event.deltaY) return;
    event.preventDefault();
    zoomMap(event.deltaY < 0 ? 1.2 : 1 / 1.2, stagePoint(event));
  }, { passive: false });
  stage.addEventListener("pointerdown", (event) => {
    if (!state.map || drag || event.button !== 0 || event.target.closest("button")) return;
    stage.focus({ preventScroll: true });
    stage.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, px: event.clientX, py: event.clientY, x: camera.x, z: camera.z, scale: mapView().scale };
    stage.classList.add("dragging");
  });
  stage.addEventListener("pointermove", (event) => {
    if (!state.map) return;
    if (drag && drag.id === event.pointerId) {
      camera.x = clamp(drag.x - (event.clientX - drag.px) / drag.scale, 0, camera.size);
      camera.z = clamp(drag.z + (event.clientY - drag.py) / drag.scale, 0, camera.size);
      scheduleMap();
    }
    const pt = stagePoint(event), at = worldAt(mapView(), pt.x, pt.y);
    const inside = at.x >= 0 && at.z >= 0 && at.x <= camera.size && at.z <= camera.size;
    $("#map-coords").textContent = inside ? `X ${Math.round(at.x)} · Z ${Math.round(at.z)}` : "X — · Z —";
  });
  stage.addEventListener("lostpointercapture", () => { drag = null; stage.classList.remove("dragging"); });
  stage.addEventListener("pointerleave", () => { $("#map-coords").textContent = "X — · Z —"; });
  stage.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && activeTip) { activeTip = null; displayTip(); return; }
    if (!state.map || event.target !== stage) return;
    const step = 60 / mapView().scale;
    switch (event.key) {
      case "+": case "=": zoomMap(1.5); break;
      case "-": zoomMap(1 / 1.5); break;
      case "Home": fitMap(); break;
      case "ArrowLeft": camera.x = clamp(camera.x - step, 0, camera.size); break;
      case "ArrowRight": camera.x = clamp(camera.x + step, 0, camera.size); break;
      case "ArrowUp": camera.z = clamp(camera.z + step, 0, camera.size); break;
      case "ArrowDown": camera.z = clamp(camera.z - step, 0, camera.size); break;
      default: return;
    }
    event.preventDefault(); scheduleMap();
  });
  const container = $("#markers");
  for (const type of ["pointerover", "focusin", "pointerout", "focusout"]) {
    container.addEventListener(type, (event) => {
      const marker = event.target.closest("[data-marker]");
      if (!marker || marker.contains(event.relatedTarget)) return;
      activeTip = type === "pointerover" || type === "focusin" ? marker.dataset.marker : null;
      displayTip();
    });
  }
  container.addEventListener("click", (event) => {
    const node = event.target.closest("[data-marker]");
    if (!node) return;
    if (node.layer === "flags") openDetail("group", node.dataset.id, node);
    else if (canOpenCard(node.item.steam64)) openDetail("player", node.item.steam64, node);
    else { activeTip = node.dataset.marker; displayTip(); }
  });
}
// Cada apertura o cambio de canal invalida las respuestas de la vista anterior.
let chatSession, chatTimer, chatOptions, chatMentions = null, chatChannel = "admins", chatReadVersion = 0;
const chatDrafts = { admins: { text: "" }, nexobot: { text: "" } };
const chatDate = new Intl.DateTimeFormat("es-ES", { dateStyle: "short", timeStyle: "short" });
const chatTime = new Intl.DateTimeFormat("es-ES", { hour: "2-digit", minute: "2-digit" });
const chatToolNames = {
  list_servers: "consultando la lista de servidores",
  server_state: "consultando el estado del servidor",
  list_files: "consultando la lista de archivos",
  search_files: "buscando en archivos",
  read_file: "leyendo un archivo",
  chatty_channels: "consultando los canales de Chatty",
  chatty_present: "comprobando quién está en Chatty",
  chatty_search: "buscando en Chatty",
  chatty_player_watch: "consultando la actividad del jugador en Chatty",
  chatty_present_at: "consultando el historial de presencia en Chatty",
  chatty_cross_deaths: "comparando la presencia en Chatty con las muertes",
};
function showChatBotPhase(phase, tool, busy) {
  const indicator = $("#chat-typing"), status = $("#chat-bot-status");
  const working = "NexoBot está preparando la respuesta…";
  let text = busy ? working : "";
  if (phase === "queued") text = "NexoBot tiene el mensaje en cola…";
  if (phase === "thinking") text = "NexoBot está pensando…";
  if (phase === "tools") {
    const action = Object.hasOwn(chatToolNames, tool) ? chatToolNames[tool] : "usando una herramienta";
    text = "NexoBot está " + action + "…";
  }
  if (indicator.textContent === text) return;
  indicator.hidden = !text;
  indicator.textContent = text;
  // La consulta concreta se puede leer sin anunciar cada paso intermedio.
  const announcement = text && phase !== "queued" ? working : text;
  if (status.textContent !== announcement) status.textContent = announcement;
}
function selectChatChannel(channel) {
  chatChannel = channel;
  try { sessionStorage.setItem("sgp-chat-channel", channel); } catch { /* Solo esta página. */ }
  if (chatSession?.open && chatSession.channel !== channel) startChatPolling(true, chatSession);
}
function showChatTabs(session) {
  const admins = $("#chat-history-admins");
  $("#chat-tabs").hidden = !session.botEnabled;
  $("#chat-admin-note").hidden = !session.botEnabled || session.channel !== "admins";
  $("#chat-scroll").setAttribute("role", session.botEnabled ? "group" : "region");
  if (session.botEnabled) {
    admins.setAttribute("role", "tabpanel");
    admins.setAttribute("aria-labelledby", "chat-tab-admins");
  } else {
    admins.removeAttribute("role");
    admins.removeAttribute("aria-labelledby");
  }
}
function showChatChannel(session) {
  const bot = session.channel === "nexobot", input = $("#chat-text");
  showChatTabs(session);
  $("#chat-scroll").setAttribute("aria-label", bot ? "Historial de NexoBot" : "Historial de Administradores");
  for (const tab of $$("#chat-tabs [role=tab]")) {
    const active = tab.dataset.channel === session.channel;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    const panel = $("#" + tab.getAttribute("aria-controls"));
    panel.hidden = !active;
    // Los dos paneles comparten un único historial con sus manejadores de scroll.
    if (active && !panel.contains($("#chat-scroll"))) panel.append($("#chat-scroll"), $("#chat-new"));
  }
  $("#chat-mention-help").hidden = bot;
  $("#chat-bot-help").hidden = !bot;
  $("#chat-label").textContent = bot ? "Pregunta a NexoBot" : "Mensaje para Administradores";
  input.placeholder = bot ? "Pregunta a NexoBot…" : "Escribe un mensaje…";
  if (bot) {
    input.removeAttribute("aria-autocomplete");
    input.removeAttribute("aria-haspopup");
    input.removeAttribute("aria-controls");
  } else {
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-haspopup", "listbox");
    input.setAttribute("aria-controls", "chat-options");
  }
  input.value = chatDrafts[session.channel].text;
  $("#chat-form").hidden = false;
  updateChatDraft();
}
function chatUnread(channel, count) {
  const id = "#chat-unread-" + channel;
  setCount(id, count);
  $(id).parentElement.hidden = !count;
}
function chatCount(count) {
  chatMentions = count;
  const label = count ? "Chat, " + count + (count === 1 ? " mención sin leer" : " menciones sin leer") : "Chat";
  setCount("#nav-chat-count", count);
  $("#nav-chat-count").hidden = !count;
  $("#nav-chat").setAttribute("aria-label", label);
  $("#nav-chat").title = label;
}
async function checkChatMentions(session) {
  if (session.checkingUnread) return;
  const version = chatReadVersion;
  session.checkingUnread = true;
  try {
    const { mentions, unread } = await request("/api/chat/unread");
    if (session !== chatSession || version !== chatReadVersion) return;
    const following = session.open && session.follow ? session.channel : null;
    if (unread && following !== "nexobot") chatUnread("nexobot", unread.nexobot);
    if (following === "admins") return;
    if (unread) chatUnread("admins", unread.admins);
    if ((!session.open || session.channel !== "admins") && chatMentions !== null && mentions > chatMentions) {
      toast(session.botEnabled ? "Te han mencionado en Administradores" : "Te han mencionado en el chat", false, {
        label: session.botEnabled ? "Ir a Administradores" : "Abrir chat",
        run() {
          selectChatChannel("admins");
          if (!chatSession?.open) switchTab("chat");
          $("#chat-text").focus();
        },
      });
    }
    chatCount(mentions);
  } catch (error) {
    // Conservar el recuento ante un fallo transitorio. /api/me renovará la cuenta si perdió el permiso.
    if (session === chatSession && error.status === 403) clearInterval(chatTimer);
  } finally {
    session.checkingUnread = false;
    // Una lectura de cualquier canal invalida el recuento que estaba en vuelo.
    if (session === chatSession && version !== chatReadVersion) checkChatMentions(session);
  }
}
function syncChatPolling() {
  // Abierto lee mensajes, cerrado lee menciones y sin pestaña se detienen ambos.
  const open = allowedView("chat") ? state.tab === "chat" : null;
  if ((chatSession?.open ?? null) === open) return;
  startChatPolling(open);
}
function startChatPolling(open, previous) {
  clearInterval(chatTimer);
  const session = chatSession = {
    open, channel: chatChannel, first: null, last: null,
    people: previous?.people, botEnabled: previous?.botEnabled, peopleAt: previous?.peopleAt,
  };
  if (open !== false && $("#toast button")) put($("#toast"), "");
  if (open) {
    $("#tab-chat").setAttribute("aria-busy", "true");
    $("#chat-empty").textContent = "Cargando mensajes…";
    $("#chat-empty").hidden = false;
    $("#chat-older").hidden = $("#chat-new").hidden = true;
    showChatBotPhase(null);
    // Una preferencia guardada no demuestra que el bot siga disponible.
    if (session.channel === "nexobot" && !session.botEnabled) {
      $("#chat-tabs").hidden = $("#chat-form").hidden = true;
    } else showChatChannel(session);
    if (previous?.channel === "nexobot" && previous.botEnabled === false) {
      session.channelNotice = "NexoBot ya no está disponible. Estás en Administradores.";
    }
    notice($("#chat-status"), session.channelNotice || "");
  }
  $("#chat-archive").replaceChildren();
  $("#chat-messages").replaceChildren();
  chatOptions.close();
  if (open === null) {
    chatMentions = null;
    $("#tab-chat").removeAttribute("aria-busy");
    return;
  }
  const poll = () => open ? loadChat(session) : checkChatMentions(session);
  poll();
  chatTimer = setInterval(poll, open ? CHAT_POLL_MS : 10000);
}
function botText(text, highlight = (value) => value) {
  // Solo se procesa texto escapado. Ninguna captura se interpola en atributos.
  const lines = esc(text).replace(/\r\n?/g, "\n").split("\n");
  const inline = (line) => line.split(/(`[^`]+`)/g).map((part, index) => {
    if (index % 2) return "<code>" + part.slice(1, -1) + "</code>";
    return highlight(part).replace(/\*\*([^*]+)\*\*|\*([^*]+)\*|\b__([^_]+)__\b|\b_([^_]+)_\b/g,
      (_, bold, italic, strong, emphasis) => bold || strong ?
        "<strong>" + (bold || strong) + "</strong>" : "<em>" + (italic || emphasis) + "</em>");
  }).join("");
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
  const listItem = /^\s*([-*+]|\d+\.)\s+(.+)$/;
  const blocks = [];
  for (let i = 0; i < lines.length;) {
    const line = lines[i++];
    if (!line.trim()) continue;
    if (/^\s*```/.test(line)) {
      const code = [];
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) code.push(lines[i++]);
      i++;
      blocks.push("<pre><code>" + code.join("\n") + "</code></pre>");
      continue;
    }
    if (line.includes("|") && lines[i]?.includes("|")) {
      const header = cells(line), separator = cells(lines[i]);
      if (separator.length === header.length && separator.every((cell) => /^:?-+:?$/.test(cell))) {
        i++;
        const rows = [];
        while (lines[i]?.includes("|")) {
          const row = cells(lines[i]);
          if (row.length !== header.length) break;
          rows.push("<tr>" + row.map((cell) => "<td>" + inline(cell) + "</td>").join("") + "</tr>");
          i++;
        }
        blocks.push('<div class="table-wrap"><table><thead><tr>' +
          header.map((cell) => '<th scope="col">' + inline(cell) + "</th>").join("") +
          "</tr></thead><tbody>" + rows.join("") + "</tbody></table></div>");
        continue;
      }
    }
    const item = line.match(listItem);
    if (item) {
      const tag = item[1].endsWith(".") ? "ol" : "ul";
      const items = [item[2]];
      let next;
      while ((next = lines[i]?.match(listItem)) && next[1].endsWith(".") === (tag === "ol")) {
        items.push(next[2]);
        i++;
      }
      blocks.push(`<${tag}>` + items.map((value) => "<li>" + inline(value) + "</li>").join("") + `</${tag}>`);
      continue;
    }
    const heading = line.match(/^#{1,6}\s+(.+)$/);
    blocks.push("<p>" + (heading ? "<strong>" + inline(heading[1]) + "</strong>" : inline(line)) + "</p>");
  }
  return blocks.join("");
}
function chatText({ id, text, mentions }, people, bot) {
  // El servidor identifica las cuentas, no las posiciones. Se busca el nombre más largo primero.
  const format = bot ? botText : esc;
  if (!mentions?.length) return format(text);
  const names = people.filter((p) => mentions.includes(p.id));
  const { steam64, name } = state.me;
  if (name && mentions.includes(steam64) && !names.some((p) => p.id === steam64)) names.push({ id: steam64, name });
  if (mentions.includes("nexobot") && !names.some((p) => p.id === "nexobot")) names.push({ id: "nexobot", name: "NexoBot" });
  if (!names.length) return format(text);
  names.sort((a, b) => b.name.length - a.name.length);
  if (bot) {
    const escaped = names.map((p) => ({ id: p.id, name: esc(p.name) }));
    return botText(text, (part) => highlightMentions(part, escaped, id, true));
  }
  return highlightMentions(text, names, id, false);
}
function highlightMentions(text, names, id, bot) {
  // El bot llega escapado y sus menciones solo se resaltan, incluso con players.view.
  const plain = bot ? (value) => value : esc;
  let html = "", end = 0;
  for (const { index } of text.matchAll(/@/g)) {
    if (index < end || (index && /[\p{L}\p{N}_]/u.test(text[index - 1]))) continue;
    const rest = text.slice(index + 1);
    const match = names.find(({ name }) => rest.slice(0, name.length).toLowerCase() === name.toLowerCase() &&
      !/^[\p{L}\p{N}_]/u.test(rest.slice(name.length)));
    if (!match) continue;
    html += plain(text.slice(end, index));
    end = index + 1 + match.name.length;
    const mine = match.id === state.me.steam64 ? ' class="mine"' : "";
    const label = text.slice(index, end);
    html += `<mark${mine}>${bot ? label : playerLink(match.id, label, "mention:" + id + ":" + index)}</mark>`;
  }
  return html + plain(text.slice(end));
}
function chatRow(message, people) {
  const { author, at } = message, date = new Date(at * 1000);
  const bot = author.bot === true || author.id === "nexobot";
  const own = author.id === state.me.steam64;
  const body = chatText(message, people, bot);
  const content = bot ? `<div class="bot-text"><span class="chat-ai">IA</span> <strong>${esc(author.name)}</strong>${body}</div>` :
    `<span><strong>${playerLink(author.id, author.name || author.id, "chat-author:" + message.id)}:</strong> ${body}</span>`;
  const title = esc(chatDate.format(date));
  return `<div class="chat-row${bot ? " bot" : own ? " own" : ""}" title="${title}">
    <time datetime="${date.toISOString()}" aria-label="${title}">${chatTime.format(date)}</time>
    ${content}</div>`;
}
function chatAtEnd() {
  const log = $("#chat-scroll");
  return log.scrollHeight - log.clientHeight - log.scrollTop <= 6;
}
function chatToEnd() {
  const log = $("#chat-scroll");
  chatSession.follow = true;
  log.scrollTop = log.scrollHeight;
  $("#chat-new").hidden = true;
}
async function loadChatPeople(session) {
  if (session.loadingPeople) { session.refreshPeople = true; return; }
  session.loadingPeople = true;
  session.refreshPeople = false;
  try {
    const { participants } = await request("/api/chat/participants");
    if (session !== chatSession) return;
    const changed = JSON.stringify(participants) !== JSON.stringify(session.people);
    session.people = participants;
    session.peopleAt = Date.now();
    session.botEnabled = participants.some((p) => p.bot === true || p.id === "nexobot");
    const focused = document.activeElement;
    const moveFocus = !session.botEnabled && ($("#chat-tabs").contains(focused) || $("#chat-history-nexobot").contains(focused));
    if (!session.botEnabled && session.channel === "nexobot") {
      selectChatChannel("admins");
    } else if (changed) {
      showChatTabs(session);
      if (chatOptions.completing) chatOptions.show();
    }
    if (moveFocus) $("#chat-text").focus();
  } catch { /* El historial sigue disponible. Se reintenta sin borrar la última lista válida. */ }
  finally {
    session.loadingPeople = false;
    if (session === chatSession && session.refreshPeople && chatOptions.completing) loadChatPeople(session);
  }
}
async function loadChat(session, older = false) {
  const initial = session.last === null;
  const pending = older ? "loadingOlder" : "pending";
  if (session[pending] || (older && (initial || !session.more))) return;
  session[pending] = true;
  if (initial) $("#chat-scroll").setAttribute("aria-busy", "true");
  const { channel } = session;
  const params = new URLSearchParams({ channel, limit: 50 });
  if (older) params.set("before_id", session.first);
  else if (!initial) params.set("after_id", session.last);
  try {
    // Al restaurar NexoBot, no leer ningún canal hasta comprobar los participantes.
    if (channel === "nexobot" && session.botEnabled === undefined) {
      await loadChatPeople(session);
      if (session !== chatSession) return;
      if (session.botEnabled === undefined) {
        $("#chat-empty").hidden = true;
        notice($("#chat-status"), "No se pudo comprobar la disponibilidad de NexoBot. Reintentando…");
        return;
      }
      showChatChannel(session);
    }
    const [data] = await Promise.all([
      request("/api/chat/messages?" + params),
      !older && (!session.people || Date.now() - session.peopleAt >= 30000) ? loadChatPeople(session) : null,
    ]);
    if (session !== chatSession) return;
    const { messages, has_more, bot_busy, bot_phase, bot_tool } = data;
    // Solo los mensajes que llegan en directo se anuncian al lector de pantalla.
    const log = $("#chat-scroll"), list = $(older || initial ? "#chat-archive" : "#chat-messages");
    const follow = initial || chatAtEnd(), height = log.scrollHeight;
    const rows = messages.map((message) => chatRow(message, session.people || [])).join("");
    if (older || initial) {
      session.more = has_more && messages.length > 0;
      $("#chat-older").hidden = !session.more;
    }
    if (messages.length) {
      if (older || session.first == null) session.first = messages[0].id;
      list.insertAdjacentHTML(older ? "afterbegin" : "beforeend", rows);
    }
    if (older) {
      // Medimos justo antes de insertar, por si el operador se movió durante la petición.
      log.scrollTop += log.scrollHeight - height;
      return;
    }
    if (!session.people && !session.botEnabled && (bot_busy || bot_phase)) {
      session.botEnabled = true;
      showChatTabs(session);
    }
    session.last = messages.at(-1)?.id ?? session.last ?? 0;
    if (initial) $("#chat-empty").textContent = "Aún no hay mensajes.";
    $("#chat-empty").hidden = session.first !== null;
    if (channel === "nexobot") showChatBotPhase(bot_phase, bot_tool, bot_busy);
    if (follow) chatToEnd();
    else if (messages.length) $("#chat-new").hidden = false;
    if (initial || messages.length || session.retryRead) {
      session.retryRead = true;
      await request("/api/chat/read", { last_id: session.last, channel });
      chatReadVersion++;
      if (session !== chatSession) {
        checkChatMentions(chatSession);
        return;
      }
      session.retryRead = false;
      chatUnread(channel, 0);
      if (channel === "admins") chatCount(0);
    }
    const warning = channel === "nexobot" ? "No se pudo comprobar la disponibilidad de NexoBot. Reintentando…" :
      "No se pudieron cargar los participantes. Reintentando…";
    notice($("#chat-status"), session.people ? (initial && session.channelNotice || "") : warning);
  } catch (error) {
    if (session !== chatSession) return;
    if (error.status === 403 && !session.retryRead) clearInterval(chatTimer);
    if (initial && session.last === null) $("#chat-empty").hidden = true;
    notice($("#chat-status"), error.message);
  } finally {
    session[pending] = false;
    if (initial && session === chatSession) $("#chat-scroll").removeAttribute("aria-busy");
    if (!older && session === chatSession) checkChatMentions(session);
  }
}

// Cada editor conserva su lista y su selección. El foco sigue en el texto.
function setupMentionOptions(input, list, getPeople, { onChoose, renderOption, onShow } = {}) {
  let completing = false;
  function close() {
    completing = false;
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function select(index) {
    const options = list.children;
    const option = options[(index + options.length) % options.length];
    list.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
    option.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView({ block: "nearest" });
  }
  function show() {
    close();
    const prefix = input.value.slice(0, input.selectionStart);
    const at = prefix.lastIndexOf("@"), query = prefix.slice(at + 1).toLowerCase();
    if (at < 0 || input.selectionStart !== input.selectionEnd || query.includes("\n") ||
        (at && /[\p{L}\p{N}_]/u.test(prefix[at - 1]))) return;
    const people = getPeople();
    if (!people) return;
    completing = true;
    // setRangeText no impone el límite. Contar también la @, el espacio y el texto tras el cursor.
    const tail = input.value.length - input.selectionStart;
    const matches = people.filter(({ name }) => name.toLowerCase().includes(query) &&
      (input.maxLength < 0 || at + name.length + 2 + tail <= input.maxLength));
    if (!matches.length) return;
    list.replaceChildren(...matches.map((person, i) => {
      const option = document.createElement("div");
      option.id = list.id + "-" + i;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.dataset.name = person.name;
      option.append(renderOption ? renderOption(person) : person.name);
      return option;
    }));
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    onShow?.();
    select(0);
  }
  function choose(option) {
    const end = input.selectionStart;
    if (end !== input.selectionEnd || end <= 0) return close();
    const start = input.value.lastIndexOf("@", end - 1);
    if (start < 0) return close();
    input.setRangeText("@" + option.dataset.name + " ", start, end, "end");
    close();
    onChoose?.();
    input.focus();
  }
  list.addEventListener("mousedown", (event) => {
    if (event.target.closest("[role=option]")) event.preventDefault();
  });
  list.addEventListener("click", (event) => {
    const option = event.target.closest("[role=option]");
    if (option) choose(option);
  });
  // Al arrastrar la barra, el navegador puede pasar el foco a la lista.
  list.tabIndex = -1;
  list.addEventListener("focus", () => input.focus({ preventScroll: true }));
  input.addEventListener("blur", (event) => {
    if (event.relatedTarget !== list) close();
  });
  input.addEventListener("selectionchange", () => {
    if (input.selectionStart !== input.selectionEnd) close();
  });
  input.addEventListener("input", show);
  input.addEventListener("click", show);
  input.addEventListener("keydown", (event) => {
    if (event.isComposing || list.hidden) return;
    const key = event.key, current = list.querySelector('[aria-selected="true"]');
    if (key === "Escape") { event.preventDefault(); close(); return; }
    if (key === "ArrowUp" || key === "ArrowDown") {
      event.preventDefault();
      select([...list.children].indexOf(current) + (key === "ArrowDown" ? 1 : -1));
    } else if (!event.shiftKey && (key === "Enter" || key === "Tab")) {
      event.preventDefault();
      choose(current);
    } else if (["ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"].includes(key)) close();
  });
  return { close, show, get completing() { return completing; } };
}
function updateChatDraft() {
  const input = $("#chat-text"), draft = chatDrafts[chatSession.channel];
  if (draft.text !== input.value) {
    draft.text = input.value;
    draft.error = "";
  }
  const length = [...draft.text].length;
  $("#chat-count").textContent = length + " / 2000";
  input.setAttribute("aria-invalid", String(length > 2000));
  notice($("#chat-error"), length > 2000 ? "El mensaje admite hasta 2000 caracteres." : draft.error || "");
  $("#chat-send").disabled = draft.sending || !draft.text.trim() || length > 2000;
}
function setupChat() {
  const log = $("#chat-scroll"), input = $("#chat-text");
  const form = $("#chat-form"), send = $("#chat-send");
  try {
    if (sessionStorage.getItem("sgp-chat-channel") === "nexobot") chatChannel = "nexobot";
  } catch { /* Almacenamiento deshabilitado. */ }
  bindTabs($$("#chat-tabs [role=tab]"), (tab) => selectChatChannel(tab.dataset.channel));
  new ResizeObserver(() => {
    if (chatSession?.open && chatSession.follow) chatToEnd();
  }).observe(log);
  log.addEventListener("scroll", () => {
    if (!chatSession.open) return;
    chatSession.follow = chatAtEnd();
    $("#chat-older").tabIndex = log.scrollTop < 40 ? 0 : -1;
    if (chatSession.follow) $("#chat-new").hidden = true;
    if (log.scrollTop <= 1) loadChat(chatSession, true);
  });
  $("#chat-older").addEventListener("click", () => loadChat(chatSession, true));
  $("#chat-new").addEventListener("click", () => {
    chatToEnd();
    log.focus({ preventScroll: true });
  });
  chatOptions = setupMentionOptions(input, $("#chat-options"), () => {
    if (chatSession.channel !== "admins") return null;
    return (chatSession.people || []).filter((p) => !p.bot && p.id !== "nexobot");
  }, { onChoose: updateChatDraft });
  input.addEventListener("input", (event) => {
    updateChatDraft();
    // El filtro es local. Al iniciar otra mención se incorporan altas o cambios de nombre.
    if (event.data === "@" && chatOptions.completing) loadChatPeople(chatSession);
  });
  input.addEventListener("keydown", (event) => {
    if (event.isComposing || event.defaultPrevented) return;
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!event.repeat && !send.disabled) form.requestSubmit();
    }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!chatSession.open || form.hidden || send.disabled) return;
    const { channel } = chatSession, draft = chatDrafts[channel], text = input.value;
    draft.sending = true;
    draft.error = "";
    updateChatDraft();
    chatOptions.close();
    input.focus();
    try {
      await request("/api/chat/messages", { text, channel });
      if (draft.text === text) draft.text = "";
      // Leer desde el último id mostrado incluye también los mensajes cruzados durante el POST.
      if (chatSession.open && chatSession.channel === channel) loadChat(chatSession);
    } catch (error) {
      draft.error = error.message;
    } finally {
      draft.sending = false;
      if (chatSession.open && chatSession.channel === channel) {
        input.value = draft.text;
        updateChatDraft();
      }
    }
  });
}

const permissionNames = {
  "players.view": "Ver jugadores y grupos", "map.view": "Ver el mapa", "inventory.view": "Consultar inventarios",
  "inventory.edit": "Editar inventarios", "players.kick": "Expulsar jugadores", "players.ban": "Gestionar bans",
  "whitelist.manage": "Gestionar la whitelist", "priority.manage": "Gestionar la cola de prioridad",
  "players.reset": "Resetear personajes", "groups.manage": "Gestionar grupos", "incidents.view": "Ver incidencias",
  "incidents.manage": "Resolver incidencias", "audit.view": "Ver sesiones y auditoría", "users.view": "Ver cuentas", "chat.use": "Usar el chat de administración",
  "chatty.view": "Ver Chatty", "chatty.manage": "Gestionar Chatty",
  "social.moderate": "Moderar la red social",
  "tasks.view": "Ver tareas", "tasks.edit": "Editar tareas", "players.notes": "Editar notas, Twitch y usuario del jugador", "perms.grant": "Gestionar permisos",
};
function panelPermissions() {
  // Notas, tareas, Chatty, Nexo y las listas de CFTools solo existen en el central.
  return Object.keys(permissionNames).filter((perm) => server || (perm !== "players.notes" && perm !== "social.moderate" &&
    !perm.startsWith("tasks.") && !perm.startsWith("chatty.") && !entryLists.some((list) => list.perm === perm)));
}
const roleTemplates = {
  User: [],
  get Moderador() {
    const perms = ["players.view", "map.view", "inventory.view", "incidents.view", "players.kick"];
    if (server) perms.push("tasks.view", "tasks.edit");
    return perms;
  },
  get Admin() { return panelPermissions().filter((perm) => perm !== "perms.grant"); },
};
let accessRows = [];
let altView = null;
function canManageAlts(user) {
  return has("perms.grant") && (!user.owner || state.me.owner);
}
function altIdentity(steam, focus) {
  const name = state.data?.players.find((p) => p.steam64 === steam)?.name
    || accessRows.find((u) => u.steam64 === steam)?.name
    || state.map?.players.find((p) => p.steam64 === steam)?.name
    || (state.selected?.card?.steam64 === steam && state.selected.card.name)
    || (state.me.steam64 === steam && state.me.name);
  return name ? playerLink(steam, name, focus + ":card") + " · " + steamProfileLink(steam, focus) : linkedPlayers(steam, focus);
}
function renderAltList(alts) {
  const rows = alts.map((alt) => `<li><span>${altIdentity(alt, "alt-steam:" + alt)}</span>
    <button class="button small danger" type="button" data-remove-alt="${esc(alt)}" data-focus="remove-alt:${esc(alt)}" aria-label="Quitar alternativa ${esc(alt)}">Quitar</button></li>`);
  put($("#alt-list"), rows.join("") || '<li class="meta">Sin cuentas alternativas declaradas.</li>');
}
async function loadAltList(view) {
  const sequence = ++view.sequence;
  try {
    const data = await request(view.path);
    if (altView === view && sequence === view.sequence) renderAltList(data.alts);
  } catch (error) {
    if (altView === view && sequence === view.sequence) {
      put($("#alt-list"), '<li class="notice error" role="status">' + linkedIds(error.receipt?.detail || error.message, "alt-list") + "</li>");
    }
  }
}
function openAltEditor(mount, user, path) {
  altView = { steam64: user.steam64, path, sequence: 0 };
  mount.append($("#alt-form"));
  $("#alt-form").reset();
  $("#alt-controls").disabled = false;
  notice($("#alt-status"), "");
  renderAltList(user.alts || []);
  loadAltList(altView);
}
function editUserAlts(user, opener) {
  if (!canManageAlts(user)) return;
  put($("#user-alts-account"), altIdentity(user.steam64, "alt-account"));
  openAltEditor($("#user-alts"), user, "/api/users/" + encodeURIComponent(user.steam64) + "/alts");
  showDialog($("#user-alts-dialog"), opener);
}
async function changeAlt(alt, remove = false) {
  const view = altView, controls = $("#alt-controls"), status = $("#alt-status");
  if (!view || controls.disabled) return;
  if (remove && !window.confirm(`¿Quitar ${alt} de las cuentas alternativas de ${view.steam64}?`)) return;
  controls.disabled = true;
  view.sequence++;
  notice(status, "");
  let refreshList = true;
  try {
    const result = remove ? await request(view.path + "/" + encodeURIComponent(alt), undefined, "DELETE")
      : await request(view.path, { steam64: alt });
    if (altView === view) {
      if (!remove) $("#alt-form").reset();
      status.className = "notice success";
      notice(status, remove ? "Cuenta alternativa eliminada." : result.added ? "Cuenta alternativa añadida." : "Esta alternativa ya estaba declarada.");
    }
  } catch (error) {
    refreshList = ![400, 401, 403, 409].includes(error.status);
    const detail = error.receipt?.detail || error.message;
    if (altView === view) {
      status.className = "notice error";
      notice(status, detail);
    } else toast(detail, true);
  } finally {
    if (refreshList && state.tab === "access") loadView("access");
    if (refreshList && altView?.steam64 === view.steam64) await loadAltList(altView);
    if (altView === view) {
      controls.disabled = false;
      if (document.activeElement === document.body || document.activeElement === controls.closest("dialog")) {
        $("#alt-form").elements.steam64.focus();
      }
    }
  }
}
function editablePerms(user) {
  if (!has("perms.grant") || user.owner || user.steam64 === state.me.steam64) return [];
  return panelPermissions().filter((perm) => has(perm) && (perm !== "perms.grant" || state.me.owner));
}
function renderAccess(users) {
  accessRows = users;
  setCount("#access-count", users.length);
  put($("#access-body"), users.map((u) => {
    const steam = esc(u.steam64);
    const permissions = u.perms.length ? `<details class="permission-list"><summary>${u.perms.length} permisos</summary><ul>${u.perms.map((p) => "<li>" + esc(permissionNames[p] || p) + "</li>").join("")}</ul></details>` : '<span class="meta">Sin permisos</span>';
    const edit = editablePerms(u).length ? `<button class="button small" data-user-edit="${steam}" data-focus="edit:${steam}" aria-haspopup="dialog">Editar permisos</button>` : "";
    const manageAlts = canManageAlts(u) ? `<button class="button small" data-user-alts="${steam}" data-focus="manage-alts:${steam}" aria-haspopup="dialog">Gestionar alternativas</button>` : "";
    const alts = u.alts?.length ? `<details class="permission-list"><summary data-focus="alts:${steam}">${u.alts.length} ${u.alts.length === 1 ? "alternativa" : "alternativas"}</summary>
      <ul>${u.alts.map((alt) => "<li>" + altIdentity(alt, "access-alt:" + u.steam64 + ":" + alt) + "</li>").join("")}</ul></details>` : "";
    const disable = state.me.owner && !u.owner && u.steam64 !== state.me.steam64 ? `<button class="button small ${u.disabled ? "" : "danger"}" data-user-disable="${steam}" data-focus="disable:${steam}" aria-haspopup="dialog">${u.disabled ? "Rehabilitar" : "Deshabilitar"}</button>` : "";
    const account = accountCell(u.avatar_url, playerLink(u.steam64, u.name || "Sin nombre", "user:" + u.steam64), steamProfileLink(u.steam64, "user-steam:" + u.steam64));
    return `<tr><td>${account}${alts}</td>
      <td>${badge(u.disabled ? "Deshabilitada" : "Activa", u.disabled ? "bad" : "good")}${u.owner ? " " + badge("Dueño", "warn") : ""}</td>
      <td class="mono">${esc(cardDate(u.last_login))}</td><td>${permissions}</td><td><div class="actions">${edit}${manageAlts}${disable}</div></td></tr>`;
  }).join("") || empty(5, "Todavía no hay cuentas registradas."));
}
function updatePermissionSubmit() {
  const removesGrant = !!$('#action-fields input[name="perm"][checked]:enabled:not(:checked)');
  renderActionSubmit($("#action-submit"), removesGrant ? "Guardar y quitar permisos" : action.submit, removesGrant);
}
function editPermissions(user, opener) {
  const allowed = editablePerms(user);
  if (!allowed.length) return;
  const templates = Object.entries(roleTemplates).filter(([, perms]) => perms.every((perm) => allowed.includes(perm)));
  const shortcuts = '<fieldset class="template-tools"><legend>Plantillas</legend>' +
    templates.map(([name]) => `<button class="button small" type="button" data-template="${name}">${name}</button>`).join(" ") + "</fieldset>";
  const checks = panelPermissions().map((perm) => `<label class="permission-choice">
    <input type="checkbox" name="perm" value="${perm}"${user.perms.includes(perm) ? " checked" : ""}${allowed.includes(perm) ? "" : " disabled"}>
    <span>${permissionNames[perm]}<small class="mono">${perm}</small></span></label>`).join("");
  openAction({
    title: "Editar permisos", description: (user.name || "Sin nombre") + " · " + user.steam64,
    submit: "Guardar cambios", positive: true, fields: shortcuts + '<fieldset class="permissions-grid"><legend>Permisos de la cuenta</legend>' + checks + "</fieldset>",
    run: async (values) => {
      const desired = new Set(values.getAll("perm"));
      const changes = allowed.filter((p) => desired.has(p) !== user.perms.includes(p));
      const path = "/api/users/" + encodeURIComponent(user.steam64) + "/grants";
      let completed = 0;
      try {
        for (const perm of changes) {
          if (desired.has(perm)) await request(path, { perm });
          else await request(path + "/" + encodeURIComponent(perm), undefined, "DELETE");
          completed++;
        }
      } catch (error) {
        throw new Error(`Cambios guardados: ${completed} de ${changes.length}. ${error.message}`);
      }
      return { message: changes.length ? "Permisos actualizados." : "Los permisos ya estaban al día." };
    },
  }, opener);
}
function disableUser(user, opener) {
  if (!state.me.owner || user.owner || user.steam64 === state.me.steam64) return;
  const disabled = !user.disabled;
  openAction({
    title: disabled ? "Deshabilitar cuenta" : "Rehabilitar cuenta", submit: disabled ? "Deshabilitar y cerrar sesiones" : "Rehabilitar", positive: !disabled,
    description: `${user.name || user.steam64} · ${user.steam64}. ` + (disabled ? "Se cerrarán todas sus sesiones y se bloquearán los nuevos accesos." : "Podrá volver a entrar con Steam. Tendrá que iniciar una sesión nueva."),
    run: async () => {
      await request("/api/users/" + encodeURIComponent(user.steam64) + "/disable", { disabled });
      return { message: disabled ? "Cuenta deshabilitada. Sus sesiones se han cerrado." : "Cuenta rehabilitada." };
    },
  }, opener);
}
const pageSize = 50;
const pageState = Object.fromEntries(["audit", "sessions", "mine"].map((key) => [key, { cursors: [null], next: null, filters: {} }]));
function renderPager(key, hidden = false) {
  const page = pageState[key], bar = $("#pager-" + key);
  bar.hidden = hidden || (page.cursors.length === 1 && page.next == null);
  put(bar, `<span class="meta">Página ${page.cursors.length}</span><button class="button small" data-page="prev" data-focus="${key}-prev" ${page.cursors.length === 1 ? "disabled" : ""}>Anterior</button>
    <button class="button small" data-page="next" data-focus="${key}-next" ${page.next == null ? "disabled" : ""}>Siguiente</button>`);
}
function slicePage(key, rows, cursor) {
  const page = pageState[key], limited = rows.slice(0, pageSize);
  page.next = rows.length > pageSize ? limited.at(-1)[cursor] : null;
  renderPager(key);
  return limited;
}
function historyPath(key) {
  const page = pageState[key], params = new URLSearchParams(page.filters);
  const before = page.cursors.at(-1);
  params.set("limit", String(pageSize + 1));
  if (before != null) params.set(key === "audit" ? "before_id" : "before", before);
  return (key === "mine" ? "/api/me/sessions" : "/api/" + key) + "?" + params;
}
function sessionList(key, rows) {
  const own = key === "mine", active = !own && pageState.sessions.filters.active === "1";
  if (active) renderPager(key, true);
  else rows = slicePage(key, rows, "created_at");
  const me = state.me;
  const html = rows.map((s) => {
    const current = s.session_id === me.session.session_id;
    const open = s.ended_at == null, canClose = !own && me.owner && open;
    const self = own && s.steam64 && s.steam64 === me.steam64 ? me : null;
    const name = s.name ?? self?.name;
    const profile = steamProfileLink(s.steam64, key + ":" + s.session_id);
    const who = s.steam64 ? (name ? playerLink(s.steam64, name, key + ":card:" + s.session_id) :
      linkedPlayers(s.steam64, key + ":" + s.session_id)) : s.kind === "emergency" ? "Emergencia" : "Acceso local";
    const detail = s.steam64 && name ? profile : "";
    const account = accountCell(s.avatar_url ?? self?.avatar_url, who + (current ? " " + badge("Esta sesión") : ""), detail);
    const status = open ? badge("Activa", "good") : badge(endReasons[s.end_reason] || s.end_reason || unavailable);
    const end = open ? "En curso" : cardDate(s.ended_at);
    const close = canClose ? `<button class="button small danger" aria-haspopup="dialog" data-close-session="${esc(s.session_id)}" data-focus="close-session:${esc(s.session_id)}">Cerrar sesión</button>` : "";
    return `<tr><td>${account}</td><td class="mono">${esc(s.ip || unavailable)}</td>
      <td>${esc(cardDate(s.created_at))}</td><td>${esc(end)}</td><td>${status}</td>${!own && me.owner ? "<td>" + close + "</td>" : ""}</tr>`;
  }).join("");
  const emptyLabel = own && isPassword() ? "El modo contraseña no registra un historial personal." : "Sin sesiones para esta consulta.";
  put($("#" + key + "-list"), html ? `<div class="table-wrap"><table aria-label="${own ? "Mis sesiones" : "Sesiones del panel"}"><thead><tr><th>Cuenta / Nombre</th><th>IP</th><th>Inicio (UTC)</th><th>Fin (UTC)</th><th>Estado o motivo</th>${!own && me.owner ? '<th><span class="sr-only">Gestión de sesión</span></th>' : ""}</tr></thead><tbody>${html}</tbody></table></div>` : '<p class="empty">' + emptyLabel + "</p>");
}
let mineSequence = 0;
async function loadMySessions() {
  const sequence = ++mineSequence;
  try {
    const data = await request(historyPath("mine"));
    if (sequence !== mineSequence || !$("#my-sessions-dialog").open) return;
    const rows = state.me.steam64 ? data.sessions : data.sessions.filter((s) => s.session_id === state.me.session.session_id);
    sessionList("mine", rows);
  } catch (error) {
    if (sequence !== mineSequence) return;
    put($("#mine-list"), '<p class="notice error">' + esc(error.message) + "</p>");
    renderPager("mine", true);
  }
}
function closePanelSession(button) {
  const id = button.dataset.closeSession;
  if (!state.me.owner || isPassword()) return;
  const own = id === state.me.session.session_id;
  openAction({
    title: own ? "Cerrar tu sesión actual" : "Cerrar sesión del panel", submit: "Revocar sesión",
    description: `Sesión ${id}. ` + (own ? "Tendrás que volver a iniciar sesión." : "La cuenta perderá acceso desde esa sesión y tendrá que volver a entrar."),
    run: async () => {
      await request("/api/sessions/" + encodeURIComponent(id) + "/close", {});
      if (own) expiredSession();
      return { message: "Sesión revocada." };
    },
  }, button);
}
function applyFilters(key) {
  const form = $("#" + key + "-filters"), page = pageState[key];
  if (!form.reportValidity()) return;
  const params = {};
  for (const [name, raw] of new FormData(form)) {
    const value = raw.trim();
    if (!value) continue;
    if (name === "since" || name === "until") {
      const date = new Date(value + "T00:00:00Z");
      if (name === "until") date.setUTCDate(date.getUTCDate() + 1);
      params[name] = date.toISOString();
    } else params[name] = value;
  }
  page.filters = params;
  page.cursors = [null]; page.next = null;
  renderPager(key, true);
  if (key === "audit") put($("#audit-body"), empty(6, "Buscando entradas…"));
  else put($("#sessions-list"), '<p class="empty" role="status">Buscando sesiones…</p>');
  loadView(key);
}
// Las rutas opcionales son del central. El acceso al perfil externo de /api/me
// es independiente de la configuración que devuelve cada una de estas rutas.
const entryLists = [
  { key: "whitelist", perm: "whitelist.manage", label: "Whitelist", add: "Añadir a whitelist", remove: "Quitar de whitelist", glyph: "listCheck" },
  { key: "priority", perm: "priority.manage", label: "Cola de prioridad", add: "Dar prioridad", remove: "Quitar prioridad", glyph: "priority" },
];
function listTitle() {
  const allowed = entryLists.filter((list) => has(list.perm));
  return allowed.length === 1 ? allowed[0].label : "Whitelist y prioridad";
}
const rankColumns = [
  ["kills", "Bajas de jugadores", "kills"], ["deaths", "Muertes", "deaths"], ["suicides", "Suicidios", "suicides"],
  ["playtime", "Tiempo jugado", "playtime_s", played], ["longest_kill", "Baja más larga", "longest_kill_m", metres],
  ["longest_shot", "Disparo más largo", "longest_shot_m", metres], ["kdratio", "K/D", "kdratio"],
  ["kdratio_pve", "K/D contra el entorno"], ["kills_infected", "Bajas de infectados"],
];
function transientCfError(error) {
  return !error.status || error.status === 408 || error.status === 429 || error.status >= 500;
}
function cfError(error) {
  if (error.status === 409) return "La entrada ya existe o ha cambiado (409). Revisa el estado actual antes de reintentar.";
  if (error.status === 429) return "Demasiadas peticiones (429). Espera un momento y vuelve a intentarlo.";
  if (error.status === 503) return "CFTools no está disponible (503). Inténtalo más tarde.";
  return error.message;
}
let gameInfo = null;
function renderGameClock() {
  const node = $("#game-clock"), data = gameInfo?.data;
  const parts = [];
  if (data?.configured) {
    const left = Math.ceil((gameInfo.restart - Date.now()) / 1000);
    if (left > 0) parts.push(`<span title="Próximo reinicio · ${new Date(gameInfo.restart).toISOString().replace("T", " ").slice(0, 19)} UTC">${icon("refresh")}<span>Reinicio<span class="clock-wide"> en</span> ${age(left)}</span></span>`);
    if (data.gametime) parts.push(`<span title="Hora dentro del juego, independiente del reloj del servidor">${icon("clock")}<span><span class="clock-wide">Hora del juego ·</span><span class="clock-short">Juego</span> ${esc(data.gametime)}</span></span>`);
  }
  put(node, parts.join(""));
  node.hidden = !parts.length;
}
async function loadGameClock(force) {
  if (!force && gameInfo && performance.now() < gameInfo.nextRead) return;
  const info = gameInfo = { nextRead: performance.now() + CF_POLL_MS, data: gameInfo?.data, restart: gameInfo?.restart };
  try {
    info.data = await request(serverPath("cftools/info"));
    info.restart = cfTimestamp(info.data.next_restart_utc);
  } catch { info.data = null; }
  if (gameInfo === info) renderGameClock();
}
// Solo los sondeos automáticos comparten el límite. Cambiar el criterio cancela la lectura anterior.
const cfPolling = { lists: {}, ranking: {} };
let currentRanking, killRanking, ownName;
function resetServerViews() {
  taskBoard.reset();
  cancelServerBans();
  $("#server-bans").hidden = true;
  gameInfo = currentRanking = killRanking = ownName = null;
  for (const poll of Object.values(cfPolling)) {
    poll.controller?.abort();
    poll.nextRead = 0;
    poll.dirty = false;
  }
  renderGameClock();
  $("#ranking-server").textContent = $("#lists-server").textContent = server.name || server.id;
  $("#ranking-search").value = "";
  $(".ranking-tools").hidden = $("#ranking-empty").hidden = true;
  notice($("#ranking-warning"), "");
  put($("#ranking-position"), "");
  put($("#ranking-cache"), "");
  put($("#ranking-results"), "");
  for (const list of entryLists) {
    if (!has(list.perm)) continue;
    list.entries = null;
    list.filter = "all";
    const root = $("#" + list.key);
    root.querySelector("input").value = "";
    root.querySelector("[data-add-entry]").disabled = true;
    root.querySelector(".entry-filters").hidden = true;
    notice(root.querySelector(".entry-warning"), "");
    put(root.querySelector(".entry-body"), "");
    setCount("#" + list.key + "-count", null);
  }
}
function setupServerViews() {
  const stat = $("#ranking-stat");
  put(stat, rankColumns.map(([key, label]) => `<option value="${key}">${label}</option>`).join(""));
  stat.onchange = () => loadView("ranking", true);
  $("#ranking-results").onclick = (event) => {
    const key = event.target.closest("[data-stat]")?.dataset.stat;
    if (!key || stat.value === key) return;
    stat.value = key;
    loadView("ranking", true);
  };
  $("#ranking-search").oninput = filterRanking;
  $("#ranking-position").onclick = (event) => {
    if (!event.target.closest("[data-my-row]")) return;
    $("#ranking-search").value = "";
    filterRanking();
    const row = $(".ranking-table .rank-self");
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
  };
  $("#tab-lists h1").textContent = listTitle();
  put($("#entry-lists"), entryLists.filter((list) => has(list.perm)).map(({ key, label, add, glyph }) => `
    <article id="${key}" class="card" aria-labelledby="${key}-title">
      <div class="card-bar"><h2 id="${key}-title">${icon(glyph)}${label}<span id="${key}-count" class="count"></span></h2>
        <button type="button" class="button accent" data-add-entry="${key}" aria-haspopup="dialog">${icon("plus")}${add}</button></div>
      <label class="search">${icon("search")}<span class="sr-only">Buscar en ${label}</span>
        <input type="search" placeholder="Nombre, identificador o comentario"></label>
      <div class="entry-filters" role="group" aria-label="Filtrar por caducidad" hidden>
        <button type="button" data-filter="all">Todas</button><button type="button" data-filter="temporary">Temporales</button>
        <button type="button" data-filter="permanent">Permanentes</button>
      </div>
      <p class="notice warn entry-warning" role="status" hidden></p>
      <div class="entry-body" aria-live="polite"></div>
    </article>`).join(""));
  for (const list of entryLists) {
    if (!has(list.perm)) continue;
    const root = $("#" + list.key);
    root.querySelector("input").oninput = () => renderEntries(list);
    root.querySelector(".entry-filters").onclick = (event) => {
      if (!event.target.dataset.filter) return;
      list.filter = event.target.dataset.filter;
      renderEntries(list);
    };
  }
  resetServerViews();
}
function renderRankingAge() {
  const stamp = cfTimestamp(currentRanking?.cached_at);
  if (!Number.isFinite(stamp)) return put($("#ranking-cache"), "");
  const date = new Date(stamp), minutes = Math.max(0, Math.floor((Date.now() - stamp) / 60000));
  const relative = minutes ? "hace " + duration(minutes) : "hace menos de 1 min";
  put($("#ranking-cache"), `Actualizado ${relative} · <time title="${esc(cfDate.format(date))} UTC" datetime="${date.toISOString()}">${date.toISOString().slice(11, 16)} UTC</time>`);
}
function rememberOwnName(data) {
  if (data.server_id !== server.id || data.steam64 !== state.me.steam64) return;
  const player = data.accounts?.find((a) => !a.alt && a.steam64 === state.me.steam64)?.player;
  ownName = player?.name || player?.dayz_name || "";
}
function rankName(steam) {
  if (!validSteam(steam)) return "";
  const player = snapshotPlayers.get(steam);
  return player?.name || player?.dayz_name || (steam === state.me.steam64 && !has("players.view") ? ownName : "");
}
function uniqueSteam(name) {
  if (!name || !has("players.view")) return null;
  let found = null;
  for (const [steam, player] of snapshotPlayers) {
    if ((player.name || player.dayz_name) !== name) continue;
    if (found) return null;
    found = steam;
  }
  return found;
}
function matchedRank(rows, steam) {
  const name = rankName(steam);
  if (!name || (has("players.view") && uniqueSteam(name) !== steam)) return null;
  const matches = rows.filter((row) => row.name === name);
  return matches.length === 1 && Number.isInteger(matches[0].rank) && matches[0].rank > 0 ? matches[0] : null;
}
function cachedKillRank(steam) {
  return killRanking && matchedRank(killRanking.rows, steam)?.rank;
}
function rankScore(row, stat) {
  const [, label, field, format] = rankColumns.find(([key]) => key === stat);
  if (!field || !Number.isFinite(row[field])) return "";
  const value = reading(row[field], format);
  if (stat === "kills") return " · " + value + (row.kills === 1 ? " baja" : " bajas");
  return " · " + label + " " + value;
}
function rankingPosition(rows, stat, mine) {
  if (!validSteam(state.me.steam64) || !rows.length) return "";
  if (mine) return `<span>Tu puesto por nombre <b>#${mine.rank}${rankScore(mine, stat)}</b></span>
    <button class="row-link" type="button" data-my-row>Ir a mi fila</button>`;
  const name = rankName(state.me.steam64), cutoff = rows.find((row) => row.rank === 25);
  const known = name && !rows.some((row) => row.name === name);
  const message = !known ? "Tu posición no se puede identificar por nombre" :
    cutoff ? "Tu nombre no figura en el top 25" : "Tu nombre no figura en los resultados";
  return `<span>${message}${cutoff ? ` · <b>Corte #25${rankScore(cutoff, stat) || " · valor no disponible"}</b>` : ""}</span>`;
}
function filterRanking() {
  const term = $("#ranking-search").value.trim().toLocaleLowerCase();
  const rows = $$(".ranking-table tbody tr");
  for (const row of rows) row.hidden = !row.dataset.name.toLocaleLowerCase().includes(term);
  $("#ranking-empty").hidden = !rows.length || rows.some((row) => !row.hidden);
}
function rankingTable(rows, stat, mine) {
  if (!rows.length) return '<p class="empty">Todavía no hay resultados para esta estadística.</p>';
  const columns = rankColumns.filter(([, , field]) => field);
  const sorted = columns.some(([key]) => key === stat);
  const heading = columns.map(([key, label]) => `<th scope="col"${key === stat ? ' aria-sort="descending"' : ""}>
    <button type="button" data-stat="${key}" data-focus="stat:${key}">${label}</button></th>`).join("");
  const body = rows.map((row) => {
    const name = row.name || "Sin nombre";
    const steam = rows.filter((r) => r.name === row.name).length === 1 && uniqueSteam(row.name);
    const link = steam ? playerLink(steam, name, "rank:" + steam) : esc(name);
    const values = columns.map(([key, label, field, format]) => ({ key, label, value: reading(row[field], format) }));
    const cells = values.map(({ key, value }) => `<td${key === stat ? ' class="rank-score"' : ""}>${value}</td>`).join("");
    const detail = values.filter(({ key }) => key !== stat).map(({ label, value }) =>
      `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("");
    return `<tr data-name="${esc(row.name)}"${row === mine ? ' class="rank-self" tabindex="-1"' : ""}>
      <td><span class="rank-number" data-rank="${reading(row.rank)}">${reading(row.rank)}</span></td>
      <td><bdi>${link}</bdi>${row === mine ? '<span class="rank-you">Tú</span>' : ""}
        <details class="rank-details"><summary data-focus="rank-detail:${esc(row.rank)}">Ver cifras<span class="sr-only"> de ${esc(name)}</span></summary><dl>${detail}</dl></details></td>${cells}</tr>`;
  }).join("");
  const note = sorted ? "" : '<p class="card-note">El servidor devuelve las posiciones para esta estadística sin incluir su valor.</p>';
  return `${note}<table class="ranking-table" aria-label="Clasificación del servidor">
    <colgroup><col class="rank-pos"><col class="rank-name"><col><col class="rank-short"><col class="rank-count">
      <col class="rank-time"><col><col><col class="rank-short"></colgroup>
    <thead><tr><th scope="col">Pos.</th><th scope="col">Jugador</th>${heading}</tr></thead><tbody>${body}</tbody></table>`;
}
async function loadRanking(sequence, signal) {
  const stat = $("#ranking-stat").value, results = $("#ranking-results"), warning = $("#ranking-warning");
  if (!results.childElementCount) put(results, '<p class="empty">Cargando ranking…</p>');
  try {
    // Sin directorio, consultar la foto del propio servidor solo si aún no llegó desde «Mi personaje».
    if (validSteam(state.me.steam64) && !has("players.view") && ownName == null) {
      const account = await request(serverPath("me/card"), undefined, "GET", signal).catch(() => null);
      if (sequence !== viewRequests.ranking) return;
      if (account) rememberOwnName(account);
    }
    const data = await request(serverPath("leaderboard?stat=" + encodeURIComponent(stat) + "&order=-1&limit=25"), undefined, "GET", signal);
    if (sequence !== viewRequests.ranking) return;
    if (data.configured && (stat !== data.stat || !Array.isArray(data.rows))) throw new Error("No se recibió el ranking solicitado.");
    const opened = new Set($$(".rank-details[open]", results).map((el) => el.closest("tr").dataset.name));
    currentRanking = data.configured ? data : null;
    if (!data.configured || stat === "kills") killRanking = currentRanking;
    const rows = currentRanking?.rows || [], mine = matchedRank(rows, state.me.steam64);
    notice(warning, "");
    $(".ranking-tools").hidden = !rows.length;
    put($("#ranking-position"), rankingPosition(rows, stat, mine));
    put(results, data.configured ? rankingTable(rows, stat, mine) : '<p class="empty">CFTools no está configurado en este servidor.</p>');
    for (const row of $$("tbody tr", results)) {
      if (opened.has(row.dataset.name) && rows.filter((r) => r.name === row.dataset.name).length === 1) row.querySelector("details").open = true;
    }
    filterRanking();
    renderRankingAge();
  } catch (error) {
    if (sequence !== viewRequests.ranking) return;
    if (currentRanking && transientCfError(error)) {
      $("#ranking-stat").value = currentRanking.stat;
      notice(warning, "Sin actualizar · " + cfError(error));
      return;
    }
    currentRanking = killRanking = null;
    notice(warning, "");
    $(".ranking-tools").hidden = $("#ranking-empty").hidden = true;
    put($("#ranking-cache"), "");
    put(results, `<p class="notice error">${esc(cfError(error))}</p>`);
  }
}
const entryDate = new Intl.DateTimeFormat("es-ES", { day: "numeric", month: "short", year: "numeric" });
const addedDate = new Intl.DateTimeFormat("es-ES", { day: "numeric", month: "short" });
function entryExpiry(value) {
  if (value == null) return '<span class="entry-expiry">Permanente</span>';
  const when = new Date(cfTimestamp(value)), now = new Date(), left = when - now;
  if (!Number.isFinite(left)) return '<span class="entry-expiry">Fecha desconocida</span>';
  const day = (date) => Date.UTC(date.getFullYear(), date.getMonth(), date.getDate());
  const days = (day(when) - day(now)) / 86400000;
  const relative = left <= 0 ? "Caducada" : days === 0 ? "Caduca hoy" : days === 1 ? "Mañana" : "En " + days + " d";
  return `<time class="entry-expiry${left < 72 * 3600000 ? " soon" : ""}" datetime="${when.toISOString()}" title="${esc(localExpiry.format(when))}">
    ${relative} · ${esc(entryDate.format(when))}</time>`;
}
function renderEntries(list) {
  if (!list.entries) return;
  const root = $("#" + list.key), term = root.querySelector("input").value.toLocaleLowerCase().trim();
  const filters = root.querySelector(".entry-filters");
  filters.hidden = list.entries.length <= 10;
  if (filters.hidden) list.filter = "all";
  for (const button of $$("[data-filter]", filters)) button.setAttribute("aria-pressed", String(list.filter === button.dataset.filter));
  const matches = list.entries.filter((item) =>
    (list.filter === "all" || (item.expires_at == null ? "permanent" : "temporary") === list.filter) &&
    [item.name, item.steam64, item.cftools_id, item.comment].some((value) => String(value ?? "").toLocaleLowerCase().includes(term)));
  setCount("#" + list.key + "-count", matches.length);
  const rows = matches.map((item) => {
    const known = validSteam(item.steam64), id = known ? item.steam64 : item.cftools_id;
    const name = item.name || "Sin nombre", focus = list.key + ":" + id;
    const label = known ? playerLink(id, name, focus + ":card") : esc(name);
    const remove = id ? `<button type="button" class="button small danger" aria-haspopup="dialog" data-remove-entry="${list.key}"
      data-steam="${esc(id)}" data-focus="${esc(focus)}" aria-label="Quitar a ${esc(name)} de ${list.label}">Quitar</button>` : "";
    const copy = !known && id ? `<button type="button" class="button small" data-copy-id="${esc(id)}" data-focus="${esc(focus)}:copy" aria-label="Copiar ID de CFTools de ${esc(name)}">Copiar ID</button>` : "";
    const action = copy || remove ? `<span class="entry-actions">${copy}${remove}</span>` : "";
    const created = new Date(cfTimestamp(item.created_at));
    const added = Number.isFinite(created.getTime()) ? `<time datetime="${created.toISOString()}" title="${esc(localExpiry.format(created))}">Añadida ${esc(addedDate.format(created))}</time>` : "";
    return `<li><div class="entry-main"><bdi>${label}</bdi>${id ? `<span class="mono">${known ? "" : "CFTools · "}${esc(id)}</span>` : ""}${entryExpiry(item.expires_at)}</div>
      ${action}<div class="entry-meta"><span>${esc(item.comment || "")}</span>
      ${added}${item.from_api === false ? '<span class="entry-origin">CFTools</span>' : ""}</div></li>`;
  }).join("");
  put(root.querySelector(".entry-body"), rows ? `<ul>${rows}</ul>` : `<p class="empty">${term || list.filter !== "all" ? "Sin coincidencias." : "Todavía no hay entradas."}</p>`);
}
async function loadEntries(list, sequence, signal) {
  const root = $("#" + list.key), body = root.querySelector(".entry-body"), add = root.querySelector("[data-add-entry]");
  const warning = root.querySelector(".entry-warning");
  if (!body.childElementCount) put(body, '<p class="empty">Cargando lista…</p>');
  try {
    const data = await request(serverPath(list.key), undefined, "GET", signal);
    if (sequence !== viewRequests.lists) return;
    if (!data.configured) {
      list.entries = null;
      throw new Error("CFTools no está configurado en este servidor.");
    }
    if (!Array.isArray(data.entries)) throw new Error("No se recibió la lista solicitada.");
    notice(warning, "");
    list.entries = data.entries;
    add.disabled = false;
    renderEntries(list);
  } catch (error) {
    if (sequence !== viewRequests.lists) return;
    if (list.entries && transientCfError(error)) {
      notice(warning, "Sin actualizar · " + cfError(error));
      return;
    }
    notice(warning, "");
    root.querySelector(".entry-filters").hidden = true;
    list.entries = null;
    add.disabled = true;
    setCount("#" + list.key + "-count", null);
    put(body, `<p class="notice ${error.status ? "error" : ""}">${esc(cfError(error))}</p>`);
  }
}

const viewRequests = { self: 0, audit: 0, map: 0, bans: 0, incidents: 0, access: 0, sessions: 0, ranking: 0, tasks: 0, lists: 0 };
async function loadView(name, force = false) {
  if (!allowedView(name)) return;
  if (name === "social") return window.Social?.load(force);
  if (name === "chatty") return window.Chatty?.load(force);
  if (name === "events") return loadEventHistory();
  if (!Object.hasOwn(viewRequests, name)) return;
  if (name === "self" && !server) return;
  if (name === "tasks" && !taskBoard.canLoad()) return;
  const panel = $("#tab-" + name);
  if (server?.status === "unknown" && name === "map") return;
  if (name === "bans") loadMasterBans(force);
  // GET bans envía una orden en el central. Una actualización no debe duplicarla.
  if (server && name === "bans" && panel.hasAttribute("aria-busy")) return;
  const poll = cfPolling[name];
  if (poll) {
    const stat = name === "ranking" ? $("#ranking-stat").value : null;
    if (panel.hasAttribute("aria-busy")) {
      if (stat === poll.stat) return;
      poll.controller.abort();
    }
    if (!force && !poll.dirty && performance.now() < poll.nextRead) return;
    poll.stat = stat;
    poll.dirty = false;
    poll.nextRead = performance.now() + CF_POLL_MS;
    poll.controller = new AbortController();
  }
  const sequence = ++viewRequests[name];
  panel.setAttribute("aria-busy", "true");
  const eventsLoad = name === "map" ? loadServerEvents(sequence) : null;
  try {
    if (name === "tasks") return await taskBoard.load(sequence);
    if (name === "ranking") return await loadRanking(sequence, poll.controller.signal);
    if (name === "lists") return await Promise.all(entryLists.filter((list) => has(list.perm)).map((list) => loadEntries(list, sequence, poll.controller.signal)));
    let path;
    if (name === "audit" || name === "sessions") path = historyPath(name);
    else if (name === "access") path = "/api/users";
    else if (name === "incidents") path = incidentsPath(incidentFilter(), $("#incident-severity").value);
    else if (name === "self") {
      path = serverPath("me/card");
      if (!$("#self-mount").hasChildNodes()) put($("#self-mount"), '<p class="muted" role="status">Cargando personaje…</p>');
    } else path = serverPath(name);
    if (server && name === "bans") {
      $("#bans-status").className = "notice";
      notice($("#bans-status"), "Consultando los bans al agente…");
    }
    let data = await request(path);
    if (sequence !== viewRequests[name]) return;
    if (name === "self") renderOwnSnapshot(data);
    if (name === "access") renderAccess(data.users);
    if (name === "sessions") sessionList(name, data.sessions);
    if (name === "audit") renderAudit(slicePage(name, data.entries, "id"));
    if (name === "bans") {
      if (server && data.command_id) {
        notice($("#bans-status"), "Consulta de bans en cola. Esperando al agente…");
        const result = await commandResult(server, data, () => sequence === viewRequests.bans);
        if (sequence !== viewRequests.bans) return;
        data = result.data;
      }
      if (!Array.isArray(data?.guid_bans) || !Array.isArray(data?.ip_bans)) throw new Error("Respuesta de bans incompleta.");
      renderBans(data);
    }
    if (name === "map") updateMap(data, null, force);
    if (name === "incidents") {
      inbox.counts = data.counts;
      renderIncidentCounts();
      renderIncidentRows(incidentRows(data));
      if (!server) renderIncidentSources(data);
      await syncIncidentDetail(sequence);
    }
  } catch (error) {
    if (sequence !== viewRequests[name]) return;
    if (name === "self") {
      clearProfiles($("#self-mount"));
      clearOwnPicker();
      put($("#self-updated"), "");
      const message = error.status === 503 ? "Todavía no hay una foto de este servidor." :
        error.status === 404 ? "Esta sesión no tiene una cuenta de Steam asociada." : error.message;
      put($("#self-mount"), '<p class="notice error" role="status">' + esc(message) + "</p>");
    }
    if (name === "access") { accessRows = []; setCount("#access-count", null); put($("#access-body"), empty(5, error.message, true)); }
    if (name === "audit") put($("#audit-body"), empty(6, "No se pudo cargar la auditoría. " + error.message, true));
    if (name === "sessions") put($("#sessions-list"), '<p class="notice error">' + esc(error.message) + "</p>");
    if (name === "sessions" || name === "audit") renderPager(name, true);
    if (name === "bans") { $("#bans-status").className = "notice error"; renderBans(null, error); }
    if (name === "map") updateMap(null, error, false);
    if (name === "incidents") {
      inbox.rows = [];
      put($("#incidents-body"), empty(8, "No se pudo cargar la bandeja. " + error.message, true));
      put($("#incidents-list-note"), "Bandeja sin actualizar");
      $("#incidents-evaluated").textContent = "";
      $("#incident-sources-status").textContent = "Sin actualizar";
      put($("#incident-sources-body"), '<p class="meta">No se pudo consultar el estado de las reglas y la ingesta.</p>');
      if (error.status === 403 && inbox.detail) {
        inbox.detail = null;
        $("#incident-detail").close();
        $("#incident-proof").hidden = true;
        put($("#incident-evidence"), "");
        put($("#incident-raw"), "");
      } else if (inbox.detail) renderIncidentDetail(inbox.detail, "Detalle sin actualizar. " + error.message);
    }
  } finally {
    if (eventsLoad) await eventsLoad;
    if (sequence === viewRequests[name]) {
      panel.removeAttribute("aria-busy");
      if (name === "tasks") globalSearch.refresh();
      if (poll?.dirty && state.tab === name) loadView(name);
    }
  }
}
let refreshing = false, refreshAgain = false, retryBackground = false;
async function refresh(retryImage = false) {
  retryBackground ||= retryImage;
  if (refreshing) { refreshAgain = true; return; }
  refreshing = true;
  $("#refresh").setAttribute("aria-busy", "true");
  try {
    do {
      refreshAgain = false;
      const retryMissingImage = retryBackground;
      retryBackground = false;
      let requestedId;
      try {
        const me = await request("/api/me");
        if (state.me && accountAccess(me) !== accountAccess(state.me)) {
          // Descarta también las fichas y los diálogos abiertos con los permisos anteriores.
          reloadAccount(me);
          return;
        }
        if (!state.me) {
          await loadServers(me);
          configureAccount(me);
        } else {
          state.me = me;
          renderAccountIdentity(me);
        }
        requestedId = server?.id;
        if (server === panelBoard || server?.status === "unknown") {
          state.data = state.health = null;
        } else {
          const snapshot = await request(serverPath("state"));
          if (requestedId !== server?.id) continue;
          const fullState = !Object.hasOwn(snapshot, "me");
          if (fullState !== has("players.view")) { reloadAccount(); return; }
          state.data = fullState ? snapshot : null;
          state.health = snapshot.health;
        }
        state.error = "";
      } catch (error) {
        if (requestedId && requestedId !== server?.id) continue;
        state.data = null; state.health = null; state.error = error.message;
      }
      notice($("#state-error"), state.error);
      if (!state.me) { $("#startup-status").hidden = true; return; }
      // Panel local y centrales anteriores: el latido solo mide el servidor seleccionado.
      if (server !== panelBoard && (!server || !Object.hasOwn(server, "fps"))) {
        const heartbeat = state.health?.server;
        const live = has("players.view") && (!server || server.status === "online") && heartbeat?.status === "online";
        sampleFps(server?.id ?? null, live ? heartbeat.fps_avg : null, POLL_MS);
      }
      syncGroupsTab();
      if (server && server !== panelBoard) loadGameClock(retryMissingImage);
      renderHealth();
      if (allowedView("players")) { indexPlayers(); renderPlayers(); renderGroups(); }
      loadServerBans();
      globalSearch.refresh();
      renderIncidentCounts(); renderDetail();
      if (!server) await refreshInventoryOrders();
      // Tareas tiene su propio intervalo de 20 s.
      const loading = state.tab === "tasks" && !retryMissingImage ? null : loadView(state.tab, retryMissingImage);
      if (!server || !["bans", "ranking", "lists", "events"].includes(state.tab)) await loading;
      if (!server) await loadCard(state.selected);
      if ($("#my-sessions-dialog").open) await loadMySessions();
      if (altView && !$("#alt-controls").disabled) await loadAltList(altView);
    } while (refreshAgain);
  } finally {
    refreshing = false;
    $("#refresh").removeAttribute("aria-busy");
  }
}
function switchTab(name, load = true) {
  if (!allowedView(name)) return;
  if (name !== "players") cancelServerBans();
  if (state.tab === "tasks" && name !== "tasks") $("#task-detail").close();
  if (name !== "map") pendingEventPin = null;
  if (name !== "events") eventHistory?.polling?.abort();
  if (server && state.tab === "self" && name !== "self") {
    viewRequests.self++;
    $("#tab-self").removeAttribute("aria-busy");
    clearProfiles($("#self-mount"));
    clearOwnPicker();
    put($("#self-mount"), "");
    put($("#self-updated"), "");
  }
  if (!server && name === "self" && state.selected?.kind !== "self") selectOwnCard();
  if (name !== "self" && state.selected?.kind === "self") {
    state.selected = null;
    $("#detail").append($("#detail-body"));
  }
  state.tab = name;
  taskBoard.schedule();
  syncEventLink();
  const interval = cfPolling[name] ? CF_POLL_MS : name === "chat" ? CHAT_POLL_MS : name === "tasks" ? TASK_POLL_MS : POLL_MS;
  $("#poll-label").textContent = "Cada " + age(interval / 1000);
  renderServerNote();
  if (allowedView("players")) renderHealth();
  // Al cambiar de ámbito la vista anterior puede haber perdido su botón.
  for (const [id] of views) $("#tab-" + id).hidden = id !== name;
  for (const button of $$(".tab")) {
    const active = button.dataset.tab === name;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    if (active && $(".tabs").getAttribute("aria-orientation") === "horizontal") {
      button.scrollIntoView({ inline: "nearest", block: "nearest" });
    }
  }
  if (load) window.scrollTo(0, 0);
  syncChatPolling();
  if (name !== "chatty") window.Chatty?.stop();
  if (name !== "social") window.Social?.stop();
  activeTip = null;
  if (name === "map") scheduleMap();
  if (load && name === "players") loadServerBans();
  else if (load && !server && name === "self") loadCard(state.selected);
  else if (load) loadView(name, true);
}
function bindTabs(tabs, activate) {
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => activate(tab));
    tab.addEventListener("keydown", (event) => {
      const visible = tabs.filter((button) => !button.hidden);
      const index = visible.indexOf(tab);
      let next;
      switch (event.key) {
        case "ArrowUp": case "ArrowLeft": next = (index - 1 + visible.length) % visible.length; break;
        case "ArrowDown": case "ArrowRight": next = (index + 1) % visible.length; break;
        case "Home": next = 0; break;
        case "End": next = visible.length - 1; break;
        default: return;
      }
      event.preventDefault();
      visible[next].focus();
      activate(visible[next]);
    });
  });
}
// Cinco coincidencias iniciales por grupo. Jugadores y Tareas delegan el resto
// en su vista filtrada. Los grupos sin filtro propio se amplían aquí.
const globalSearch = (() => {
  const panel = $("#search-panel"), input = $("#global-search"), toggle = $("#search-toggle");
  const dialog = $("#search-dialog"), mobile = matchMedia("(max-width: 720px)");
  const popup = $("#search-popup"), list = $("#search-results"), status = $("#search-status");
  const clear = $("#search-clear"), note = $("#search-note"), expanded = new Set();
  let opener, timer, options = [], active = -1, askedForTasks = false, moving = false;

  function open() {
    if (input.disabled) return;
    if (mobile.matches && !dialog.open) {
      opener = document.activeElement === document.body ? toggle : document.activeElement;
      // Solo al cancelar devolvemos el foco. Evitar que close() lo haga antes de navegar.
      opener.blur();
      render();
      dialog.showModal();
    }
    input.focus();
    input.select();
  }
  function close(restore = false) {
    const target = opener;
    opener = null;
    input.value = "";
    updateQuery();
    popup.hidden = true;
    if (dialog.open) dialog.close();
    if (restore) {
      recoverFocus(target);
      if (panel.contains(document.activeElement) || document.activeElement === document.body) {
        (mobile.matches ? toggle : $("#nav-" + state.tab))?.focus({ preventScroll: true });
      }
    }
  }
  function layout() {
    const keep = dialog.open || panel.contains(document.activeElement) || !!input.value;
    const start = input.selectionStart, end = input.selectionEnd, scroll = popup.scrollTop;
    moving = true;
    if (mobile.matches) {
      dialog.append(panel);
      if (keep) dialog.showModal();
    } else {
      if (dialog.open) dialog.close();
      dialog.before(panel);
    }
    if (keep) {
      if (!timer) render();
      input.focus({ preventScroll: true });
      input.setSelectionRange(start, end);
      popup.scrollTop = scroll;
    }
    moving = false;
  }
  function highlight(index, scroll = false) {
    const previous = document.getElementById(input.getAttribute("aria-activedescendant"));
    previous?.setAttribute("aria-selected", "false");
    active = index;
    const option = document.getElementById("search-option-" + index);
    if (!option) { input.removeAttribute("aria-activedescendant"); return; }
    input.setAttribute("aria-activedescendant", option.id);
    option.setAttribute("aria-selected", "true");
    if (scroll) option.scrollIntoView({ block: "nearest" });
  }
  function activate(index) {
    // Un clic durante el debounce solo puede abrir la misma coincidencia si sigue presente.
    if (timer) {
      const key = options[index]?.key;
      clearTimeout(timer);
      render();
      index = options.findIndex((item) => item.key === key);
    }
    const choice = options[index];
    if (!choice) return;
    if (!choice.run) {
      expanded.add(choice.key);
      render(index);
      input.focus({ preventScroll: true });
      return;
    }
    const origin = opener || (mobile.matches ? toggle : input);
    close();
    choice.run(origin);
  }
  function showPlayers(query) {
    switchTab("players");
    state.filter = $("#search").value = query;
    renderPlayers();
    $("#search").focus();
  }
  function help() {
    const categories = ["vistas"];
    if (allowedView("players")) categories.push("jugadores");
    if (allowedView("groups")) categories.push("grupos");
    if (allowedView("tasks")) categories.push("tareas");
    if (servers.length > 1) categories.push("servidores");
    return "Busca " + new Intl.ListFormat("es", { type: "disjunction" }).format(categories) + ".";
  }
  function render(reveal = -1) {
    timer = null;
    const query = input.value.trim(), needle = searchText(query);
    const previous = options[active]?.key;
    let html = "", total = 0, taskNote = "", busy = false;
    popup.hidden = !needle && !mobile.matches;
    options = [];
    function option(key, glyph, label, detail, run) {
      const index = options.push({ key, run }) - 1;
      const extra = detail ? `<small${validSteam(detail) ? ' class="steam-id"' : ""}>${esc(detail)}</small>` : "";
      return `<div id="search-option-${index}" role="option" aria-selected="false" data-index="${index}">` +
        icon(glyph) + `<span>${esc(label)}</span>` + extra + "</div>";
    }
    function group(name, matches, row, more) {
      if (!matches.length) return;
      total += matches.length;
      const key = "more:" + name, count = number.format(matches.length);
      const shown = expanded.has(key) ? matches : matches.slice(0, 5);
      html += `<div role="group" aria-label="${name}, ${count}"><div class="search-heading" aria-hidden="true">${name}<span class="count">${count}</span></div>`;
      html += shown.map(row).join("");
      if (matches.length > shown.length) html += option(key, "arrow", "Ver " + number.format(matches.length - shown.length) + " más", "", more);
      html += "</div>";
    }
    if (needle) {
      const matches = (value) => searchText(value).includes(needle);
      const label = ([id, name]) => id === "lists" ? listTitle() : name;
      group("Vistas", views.filter((view) => allowedView(view[0]) && matches(label(view))),
        (view) => option("tab:" + view[0], view[2], label(view), "", () => {
          switchTab(view[0]);
          $("#nav-" + view[0]).focus({ preventScroll: true });
        }));

      if (allowedView("players")) {
        const players = (state.data?.players || []).filter((p) => playerSearch.get(p).includes(needle));
        if (server?.status !== "unknown" && canOpenCard(query) && !snapshotPlayers.has(query)) {
          players.unshift({ name: "Abrir ficha por Steam64", steam64: query });
        }
        group("Jugadores", players, (p) => {
          const identified = canOpenCard(p.steam64);
          return option("player:" + playerKey(p), "user", p.name || "Sin nombre", identified ? p.steam64 : "Sin Steam64 · Ver en Jugadores",
            (origin) => identified ? openDetail("player", p.steam64, null, origin) : showPlayers(query));
        }, () => showPlayers(query));
      }
      if (allowedView("groups")) {
        group("Grupos", (state.data?.groups || []).filter((g) => matches(g.name) || matches(g.id)),
          (g) => option("group:" + g.id, "layers", g.name || g.id, g.name && g.id,
            (origin) => openDetail("group", g.id, null, origin)));
      }
      if (allowedView("tasks")) {
        if (!askedForTasks) { askedForTasks = true; taskBoard.prepareSearch(); }
        group("Tareas", taskBoard.tasks.filter((task) => matchesTask(task, needle)),
          (task) => option("task:" + task.id, "tasks", task.title, "#" + task.id, () => taskBoard.openResult(task)),
          () => taskBoard.showMatches(query));
        busy = $("#tab-tasks").hasAttribute("aria-busy");
        if (busy) taskNote = "Buscando tareas…";
        else if (!$("#tasks-error").hidden) taskNote = "No se pudieron actualizar las tareas.";
      }
      if (servers.length > 1) {
        group("Servidores", servers.filter((s) => matches(s.name) || matches(s.id)),
          (s) => option("server:" + s.id, "server", s.name || s.id, s.id === server.id ? "Actual" : s.name && s.id, () => {
            selectServer(s.id);
            $("#server-select").focus();
          }));
      }
    }
    put(list, html);
    list.hidden = !options.length;
    input.setAttribute("aria-expanded", String(!list.hidden));
    const message = !needle ? help() : [!total && !busy ? "Sin resultados." : "", taskNote].filter(Boolean).join(" ");
    note.textContent = message;
    if (message) input.setAttribute("aria-describedby", note.id);
    else input.removeAttribute("aria-describedby");
    const count = total === 1 ? "1 resultado" : number.format(total) + " resultados";
    const announcement = !needle ? "" : !total && busy ? "Buscando tareas para «" + query + "»…" :
      count + " para «" + query + "»." + (taskNote ? " " + taskNote : "");
    if (status.textContent !== announcement) status.textContent = announcement;
    const index = reveal >= 0 ? reveal : options.findIndex((choice) => choice.key === previous);
    if (index < 0) popup.scrollTop = 0;
    highlight(index >= 0 ? index : options.length ? 0 : -1, reveal >= 0);
  }
  function refresh() {
    if (!popup.hidden && !timer) render();
  }
  function updateQuery() {
    clearTimeout(timer);
    clear.hidden = !input.value;
    expanded.clear();
    if (!input.value.trim()) { askedForTasks = false; render(); return; }
    timer = setTimeout(render, 120);
  }

  layout();
  mobile.addEventListener("change", layout);
  toggle.addEventListener("click", open);
  $("#search-close").addEventListener("click", () => close(true));
  dialog.addEventListener("cancel", (event) => { event.preventDefault(); close(true); });
  input.addEventListener("focus", (event) => {
    if (moving || dialog.open || panel.contains(event.relatedTarget)) return;
    opener = event.relatedTarget;
    if (!input.value) render();
  });
  input.addEventListener("input", updateQuery);
  $(".search-bar .search").addEventListener("mousedown", (event) => {
    if (event.target.closest("input, button")) return;
    event.preventDefault();
    input.focus();
  });
  clear.addEventListener("click", () => {
    input.focus();
    input.value = "";
    updateQuery();
  });
  panel.addEventListener("keydown", (event) => {
    if (event.isComposing || event.defaultPrevented) return;
    if (event.key === "Escape") { event.preventDefault(); close(true); return; }
    if (event.target !== input || !["ArrowDown", "ArrowUp", "Enter"].includes(event.key)) return;
    event.preventDefault();
    if (timer) { clearTimeout(timer); render(); }
    if (!options.length) return;
    if (event.key === "Enter") activate(active);
    else highlight((active + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length, true);
  });
  list.addEventListener("mousedown", (event) => {
    if (event.target.closest("[role=option]")) event.preventDefault();
  });
  popup.addEventListener("mouseup", () => {
    if (document.activeElement === popup) input.focus({ preventScroll: true });
  });
  list.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse") return;
    const row = event.target.closest("[role=option]");
    if (row && Number(row.dataset.index) !== active) highlight(Number(row.dataset.index));
  });
  list.addEventListener("click", (event) => {
    const row = event.target.closest("[role=option]");
    if (row) activate(Number(row.dataset.index));
  });
  panel.addEventListener("focusout", (event) => {
    if (!moving && !mobile.matches && !panel.contains(event.relatedTarget)) close();
  });
  document.addEventListener("pointerdown", (event) => {
    if ((timer || !popup.hidden) && !panel.contains(event.target)) close();
  });
  return { open, close, refresh, hasQuery: () => !popup.hidden && !!input.value.trim() };
})();

function setupConsole() {
  $$(".view > .card > .table-wrap table").forEach(prepareTable);
  const themes = $$(".theme-switch input"), enabled = $("#shortcuts-enabled");
  function showPreferences() {
    document.body.classList.toggle("no-keys", !enabled.checked);
    $("#global-search").setAttribute("aria-keyshortcuts", (enabled.checked ? "/ " : "") + "Control+k Meta+k");
  }
  try {
    const preference = localStorage.getItem("sgp-theme");
    const saved = themes.find((radio) => radio.value === preference);
    if (saved) saved.checked = true;
    enabled.checked = localStorage.getItem("sgp-shortcuts") !== "off";
  } catch { /* Las preferencias son opcionales. */ }
  showPreferences();
  $(".theme-switch").addEventListener("change", (event) => {
    try { localStorage.setItem("sgp-theme", event.target.value); } catch { /* Solo esta página. */ }
    scheduleMap();
  });
  matchMedia("(prefers-color-scheme: light)").addEventListener("change", scheduleMap);
  enabled.addEventListener("change", () => {
    showPreferences();
    try { localStorage.setItem("sgp-shortcuts", enabled.checked ? "on" : "off"); } catch { /* Solo esta página. */ }
  });
  $("#poll-label").textContent = "Cada " + age(POLL_MS / 1000);
  $("#inspect-health").addEventListener("click", (event) => showDialog($("#health-dialog"), event.currentTarget));
  $("#shortcuts").addEventListener("click", (event) => showDialog($("#shortcut-dialog"), event.currentTarget));
  $("#quick-search").addEventListener("click", globalSearch.open);
  let prefix = 0;
  document.addEventListener("pointerdown", () => { prefix = 0; });
  document.addEventListener("keydown", (event) => {
    const go = performance.now() < prefix;
    prefix = 0;
    if (event.defaultPrevented || event.repeat || event.isComposing || event.altKey ||
        !state.me || $("dialog[open]:not(#search-dialog)")) return;
    const key = event.key.toLowerCase();
    const editing = event.target.isContentEditable || event.target.closest("input, textarea, select, [role=textbox], [role=combobox]");
    if (editing && event.target !== $("#global-search")) return;
    if ((event.ctrlKey || event.metaKey) && key === "k" && !event.shiftKey) {
      event.preventDefault();
      globalSearch.open();
      return;
    }
    if (editing || event.ctrlKey || event.metaKey || !enabled.checked || $("#search-dialog").open) return;
    if (key === "/") {
      event.preventDefault();
      globalSearch.open();
    } else if (go) {
      const tab = $$(".tab").find((button) => viewKeys[button.dataset.tab] === key);
      if (tab && allowedView(tab.dataset.tab)) {
        event.preventDefault();
        tab.focus();
        switchTab(tab.dataset.tab);
      }
    } else if (key === "g") {
      prefix = performance.now() + 1500;
    } else if (key === "?") {
      event.preventDefault();
      showDialog($("#shortcut-dialog"), document.activeElement);
    }
  });
}
function setup() {
  $("#entry-lists").addEventListener("click", cftoolsAction);
  $("#cf-ban-body").addEventListener("click", cftoolsAction);
  $("#cf-inactive").addEventListener("change", renderMasterRows);
  $("#cf-ban-search").addEventListener("input", renderMasterRows);
  $("#cf-ban-tools .entry-filters").addEventListener("click", (event) => {
    if (!event.target.dataset.filter) return;
    masterBans.filter = event.target.dataset.filter;
    renderMasterRows();
  });
  $("#cf-ban-retry").addEventListener("click", () => loadMasterBans(true));
  $("#detail-body").addEventListener("click", cftoolsAction);
  $("#server-select").addEventListener("change", (event) => selectServer(event.target.value));
  const toggle = $("#server-toggle");
  toggle.addEventListener("click", () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(open));
    if (open) $("#server-list [aria-current=true]")?.focus({ preventScroll: true });
  });
  $("#server-panel").addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !toggle.getClientRects().length) return;
    toggle.setAttribute("aria-expanded", "false");
    toggle.focus();
  });
  $("#server-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-server]");
    if (!button) return;
    selectServer(button.dataset.server);
    if (toggle.getClientRects().length) {
      toggle.setAttribute("aria-expanded", "false");
      toggle.focus();
    }
  });
  setupConsole();
  $$("[data-icon]").forEach((el) => { el.innerHTML = icon(el.dataset.icon); });
  pageState.sessions.filters = { active: "1" };
  for (const key of ["sessions", "audit"]) {
    const form = $("#" + key + "-filters");
    form.addEventListener("submit", (event) => { event.preventDefault(); applyFilters(key); });
    form.addEventListener("reset", () => setTimeout(() => {
      if (key === "audit") form.elements.until.min = "";
      applyFilters(key);
    }, 0));
  }
  $("#sessions-filters").addEventListener("change", (event) => {
    if (event.target.name === "active") applyFilters("sessions");
  });
  $("#audit-filters").addEventListener("input", (event) => {
    if (event.target.name === "since") event.currentTarget.elements.until.min = event.target.value;
  });
  for (const key of Object.keys(pageState)) {
    $("#pager-" + key).addEventListener("click", (event) => {
      const direction = event.target.closest("[data-page]")?.dataset.page, page = pageState[key];
      if (direction === "next" && page.next != null) page.cursors.push(page.next);
      else if (direction === "prev" && page.cursors.length > 1) page.cursors.pop();
      else return;
      page.next = null;
      renderPager(key);
      if (key === "mine") loadMySessions(); else loadView(key);
    });
  }
  $("#my-sessions").addEventListener("click", (event) => {
    pageState.mine.cursors = [null]; pageState.mine.next = null;
    renderPager("mine");
    put($("#mine-list"), '<p class="meta">Cargando sesiones…</p>');
    const section = $("#my-alts");
    section.hidden = !state.me.steam64;
    if (!section.hidden) openAltEditor(section, state.me, "/api/me/alts");
    showDialog($("#my-sessions-dialog"), event.currentTarget);
    loadMySessions();
  });
  $("#alt-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (form.reportValidity()) changeAlt(form.elements.steam64.value);
  });
  $("#alt-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-alt]");
    if (button) changeAlt(button.dataset.removeAlt, true);
  });
  $("#sessions-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-close-session]");
    if (button) closePanelSession(button);
  });
  const resetIncidentRows = () => {
    inbox.rows = [];
    put($("#incidents-body"), empty(8, "Cargando incidencias…"));
    put($("#incidents-list-note"), "");
  };
  $("#open-incidents").addEventListener("click", () => {
    const open = $("#incident-states input[value=open]");
    open.checked = true;
    $("#incident-severity").value = "";
    resetIncidentRows();
    switchTab("incidents");
    open.focus();
  });
  $(".incident-filters").addEventListener("change", () => {
    resetIncidentRows();
    loadView("incidents");
  });
  $("#chatty-matches-body").addEventListener("click", (event) => {
    const button = event.target.closest("[data-match-incident]");
    if (button) openMatchIncident(button);
  });
  $("#incidents-body").addEventListener("click", (event) => {
    if (event.target.closest("[data-card], a[href]")) return;
    const group = event.target.closest("[data-incident-group]");
    if (group) { openDetail("group", group.dataset.incidentGroup, group); return; }
    const row = event.target.closest("tr[data-incident]");
    if (!row) return;
    const item = inbox.rows.find((entry) => String(entry.id) === row.dataset.incident && (entry.source || "") === row.dataset.source);
    const ignore = event.target.closest("[data-incident-ignore]");
    if (ignore) return quickIncidentAction(item, true, ignore);
    if (event.target.closest(".incident-row-actions")) return;
    openIncident(item, row.querySelector("button"));
  });
  $("#incident-seen").addEventListener("click", () => quickIncidentAction(inbox.detail));
  $("#incident-ignore").addEventListener("click", () => quickIncidentAction(inbox.detail, true));
  $("#incident-close").addEventListener("click", (event) => closeIncident(event.currentTarget));
  $("#incident-profile").addEventListener("click", (event) => {
    if (!inbox.detail) return;
    const entity = incidentEntity(inbox.detail);
    if (!entity.key) return;
    if (state.selected?.id === entity.key && (state.selected.kind === "self" || $("#detail").open)) $("#incident-detail").close();
    else openDetail(inbox.detail.entity.kind, entity.key, event.currentTarget);
  });
  bindTabs($$("#player-tabs [role=tab]"), switchPlayerTab);
  bindTabs($$("#inventory-views [role=tab]"), switchInventoryMode);
  $("#inventory-to-list").addEventListener("click", () => {
    switchInventoryMode($("#inventory-tab-list"));
    $("#inventory-tree [aria-pressed=true]")?.focus();
  });
  $("#inventory-to-slots").addEventListener("click", () => $("#inventory-doll [aria-pressed=true]")?.focus());
  $("#inventory-load").addEventListener("click", consultInventory);
  $("#inventory-add").addEventListener("click", (event) => addInventoryItem(event.currentTarget));
  $("#inventory-remove").addEventListener("click", (event) => removeInventoryItem(event.currentTarget));
  $("#inventory-orders-jump").addEventListener("click", () => $("#inventory-orders-title").focus());
  $("#inventory-pending-list").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-inventory-cancel]");
    if (button && !button.disabled) cancelInventoryOrder(button.dataset.inventoryCancel, button);
  });
  $("#action-consult").addEventListener("click", () => {
    if (action?.view !== state.selected?.inventory) return;
    $("#action-dialog").opener = $("#inventory-load");
    $("#action-dialog").close();
    consultInventory();
  });
  $("#inventory-layout").addEventListener("click", (event) => {
    const slot = event.target.closest("button[data-doll-item]");
    if (slot) {
      selectInventoryItem(Number(slot.dataset.dollItem));
      const heading = $("#inventory-detail-title");
      heading.focus({ preventScroll: true });
      if (getComputedStyle($("#inventory-inspector")).position === "static") heading.scrollIntoView({ block: "start" });
      return;
    }
    const item = event.target.closest("button[data-inventory-item]");
    if (item) selectInventoryItem(Number(item.dataset.inventoryItem), item);
  });
  const narrow = matchMedia("(max-width: 850px)");
  const orientTabs = () => {
    $(".tabs").setAttribute("aria-orientation", narrow.matches ? "horizontal" : "vertical");
    toggle.setAttribute("aria-expanded", "false");
  };
  orientTabs();
  narrow.addEventListener("change", orientTabs);
  $("#search").addEventListener("input", (event) => { state.filter = event.target.value; renderPlayers(); });
  for (const [body, key] of [["#players-body", "player"], ["#groups-body", "group"]]) {
    $(body).addEventListener("click", (event) => {
      if (event.target.closest("[data-card], a[href]")) return;
      const row = event.target.closest("tr[data-" + key + "]");
      const button = row?.querySelector("button");
      if (button) openDetail(key, button.dataset.card || row.dataset[key], button);
    });
  }
  $("#guid-body").addEventListener("click", (event) => {
    const button = event.target.closest("[data-unban]");
    if (button) unban(button.dataset.unban, button);
  });
  $("#detail-body").addEventListener("click", (event) => {
    const link = event.target.closest("[data-card-incident]");
    if (!link) { detailAction(event); return; }
    const item = state.selected?.card?.admin?.incidents?.find((row) => row.id === Number(link.dataset.cardIncident));
    if ($("#incident-detail").open && $("#detail").open) $("#detail").close();
    openIncident(item, link);
  });
  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-ranking]")) {
      if ($("#detail").open) {
        $("#detail").opener = $("#ranking-stat");
        $("#detail").close();
      }
      $("#ranking-stat").value = "kills";
      $("#ranking-search").value = "";
      switchTab("ranking");
      $("#ranking-stat").focus({ preventScroll: true });
      return;
    }
    const copy = event.target.closest("[data-copy-id]");
    if (copy) {
      if (navigator.clipboard) navigator.clipboard.writeText(copy.dataset.copyId)
        .then(() => toast("Copiado al portapapeles."), () => toast("Selecciona y copia el identificador manualmente."));
      else toast("Selecciona y copia el identificador manualmente.");
      return;
    }
    const cftools = event.target.closest("button[data-cftools]");
    if (cftools) { openCftools(cftools); return; }
    const link = event.target.closest("button[data-card]");
    if (link) openDetail("player", link.dataset.card, link);
  });
  $("#open-health").addEventListener("click", () => showDialog($("#health-dialog"), $("#open-health")));
  for (const dialog of $$("dialog")) {
    $$("[data-close]", dialog).forEach((b) => b.addEventListener("click", () => dialog.close()));
    dialog.addEventListener("keydown", (event) => {
      if (event.key !== "Tab") return;
      const controls = $$("a[href], button:enabled, input:enabled, textarea:enabled, select:enabled, summary", dialog).filter((el) => el.tabIndex >= 0 && el.getClientRects().length);
      const first = controls[0], last = controls.at(-1);
      const boundary = event.shiftKey ? first : last;
      if (boundary && document.activeElement === boundary) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    });
    dialog.addEventListener("close", () => {
      if (dialog.open) return; // Un cierre anterior puede llegar después de reabrir la ficha.
      if (dialog === $("#detail")) {
        if (server) clearProfiles(dialog);
        state.selected = null;
        put($("#detail-overview"), "");
        if (!server && state.tab === "self") { selectOwnCard(); loadCard(state.selected); }
      }
      if (dialog === $("#incident-detail")) inbox.detail = null;
      if (dialog === $("#action-dialog")) action = null;
      if (dialog.contains($("#alt-form"))) altView = null;
      recoverFocus(dialog.opener);
      if (document.activeElement === document.body) {
        const parent = $("dialog[open]");
        const filter = dialog === $("#incident-detail") && state.tab === "incidents" && $("#incident-states input:checked");
        (parent?.querySelector("[data-close]") || filter || $("#nav-" + state.tab)).focus({ preventScroll: true });
      }
    });
  }
  const form = $("#action-form");
  $("#access-body").addEventListener("click", (event) => {
    const button = event.target.closest("[data-user-edit], [data-user-alts], [data-user-disable]");
    if (!button) return;
    const { userEdit, userAlts, userDisable } = button.dataset;
    const user = accessRows.find((u) => u.steam64 === (userEdit || userAlts || userDisable));
    if (!user) return;
    if (userAlts) editUserAlts(user, button);
    else if (userEdit) editPermissions(user, button);
    else disableUser(user, button);
  });
  form.addEventListener("click", (event) => {
    const button = event.target.closest("[data-template]");
    if (!button || sending) return;
    const perms = roleTemplates[button.dataset.template];
    for (const input of $$('#action-fields input[name="perm"]:enabled')) {
      if (button.dataset.template === "User") input.checked = false;
      else if (perms.includes(input.value)) input.checked = true;
    }
    updatePermissionSubmit();
    $("#action-status").className = "notice";
    notice($("#action-status"), "Plantilla " + button.dataset.template + " seleccionada. Revisa los permisos y guarda los cambios.");
  });
  form.addEventListener("submit", submitAction);
  form.addEventListener("input", (event) => {
    const field = event.target;
    field.setCustomValidity("");
    if (field.name === "steam64" && action?.direct && action.positive) field.value = field.value.trim();
    if (field.name === "expiry" || field.name === "expires_at") updateEntryExpiry(form);
    if (field.name === "perm") updatePermissionSubmit();
    if (action?.incidentKey && field.name === "note") {
      const length = [...field.value.trim()].length;
      $("#incident-note-count").textContent = number.format(length);
      if (length > 500) field.setCustomValidity("La nota admite hasta 500 caracteres.");
    }
  });
  form.addEventListener("change", (event) => {
    if (event.target.name !== "duration") return;
    const custom = event.target.value === "custom";
    $("#custom-duration").hidden = !custom;
    form.elements.minutes.disabled = !custom;
  });
  $("#refresh").addEventListener("click", () => {
    for (const node of $$(".profile-cftools")) if (node.profile) node.profile.nextRead = 0;
    if (chatSession?.open) loadChat(chatSession);
    taskBoard.checkTaskMentions();
    refresh(true);
  });
  $("#logout").addEventListener("click", async () => {
    try {
      const response = await fetch("/logout", { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": csrfToken() } });
      if (response.status === 401) { expiredSession(); return; }
      if (response.status === 403) throw new Error(permissionMessage((await response.json()).detail));
      if (!response.ok) throw new Error("No se pudo cerrar la sesión. Vuelve a intentarlo.");
      location.replace("/login");
    } catch (error) { toast(error.message, true); }
  });
  let lastTouch = -Infinity;
  function touch(event) {
    if (!event.isTrusted || !state.me || performance.now() - lastTouch < 60000) return;
    lastTouch = performance.now();
    request("/api/session/touch", {}).catch((error) => toast(error.message, true));
  }
  for (const type of ["pointerdown", "pointermove", "wheel", "keydown"]) {
    document.addEventListener(type, touch, { passive: true });
  }
  setupMap();
  refresh();
  setInterval(refresh, POLL_MS);
  setInterval(updateInventoryAge, 1000);
  setInterval(updateOnlineTimes, 20000);
}

// Tareas del central. El tablero y la ficha tienen lecturas independientes.
// Los sondeos nunca reemplazan el formulario ni los ficheros pendientes.
const taskBoard = (() => {
  const panel = $("#tab-tasks"), board = $("#tasks-board"), detail = $("#task-detail");
  const editor = $("#task-editor"), mover = $("#task-move"), viewer = $("#task-image");
  const confirmation = $("#task-confirm"), detailBody = $("#task-detail > .dialog-pad");
  const boardError = $("#tasks-error"), detailStatus = $("#task-detail-status");
  const compose = $("#task-compose"), text = $("#task-text"), form = $("#task-form");
  const filters = $("#tasks-filter"), picker = $("#task-picker"), accounts = $("#task-accounts");
  const queryButton = $("#tasks-query");
  const filterKey = () => "sgp-tasks-filter-" + server.id;
  const boardTitle = () => server === panelBoard ? "Tareas del Panel" : "Tareas de " + (server.name || server.id);
  const noAccess = "Ya no tiene acceso a las tareas";
  const editable = () => has("tasks.edit");
  const visible = () => state.tab === "tasks" && !document.hidden;
  const canLoad = () => (visible() || globalSearch.hasQuery()) && !writing && !drag && !mover.open && !picker.open;
  const inColumn = (id) => data.tasks.filter((task) => task.column === id && matchesFilter(task));
  const current = () => data.tasks.find((task) => task.id === selected);
  const columnName = (id) => data.columns.find((col) => col.id === id).label;
  let data, selected, editing, timer, drag, writing, lastComments, detailRequest = 0;
  let missingControls = null, filter = "all", draftAssignee;
  let taskQuery = "", preferredFilter = "all", pendingRender = false, nextRead = 0;
  let mentionNames = [];
  const mentionList = $("#task-options"), bar = $("#task-detail .dialog-bar");
  const taskOptions = setupMentionOptions(text, mentionList, () => data?.assignees || [], {
    renderOption: assigneeInfo, onShow: positionOptions,
  });

  // Las alertas pertenecen a la cuenta. Cambiar de servidor reinicia el tablero, no el sondeo.
  const mentionsDialog = $("#task-mentions"), alertsList = $("#task-mentions-list");
  let unread = null, alerts = [], mentionTimer, checkingMentions, readVersion = 0;
  const knownMentions = new Set(), marking = new Set();
  function renderMentionCount() {
    const nav = $("#nav-tasks"), shortcut = $("#open-mentions");
    const count = unread === 1 ? "1 mención sin leer" : (unread || 0) + " menciones sin leer";
    nav.title = unread ? "Tareas, " + count : "Tareas";
    nav.setAttribute("aria-label", nav.title);
    shortcut.hidden = !unread;
    shortcut.title = "Ver " + count;
    setCount("#header-mentions-count", unread);
    for (const id of ["#nav-tasks-count", "#tasks-mentions-count"]) {
      setCount(id, unread);
      $(id).hidden = !unread;
    }
    if (mentionsDialog.open) renderMentions();
  }
  function renderMentions() {
    const focus = document.activeElement;
    const status = unread === null ? "Cargando menciones…" : !unread ? "No tienes menciones sin leer." :
      unread > alerts.length ? `Se muestran las ${alerts.length} más recientes de ${unread}.` : "";
    message($("#task-mentions-status"), status);
    alertsList.replaceChildren(...alerts.map((item) => {
      const row = el("li"), button = action("", "task-mention", () => openMention(item));
      button.id = "task-mention-" + item.comment_id;
      button.setAttribute("aria-haspopup", "dialog");
      const name = authorName(item.author), time = stamp(item.created_at);
      time.title = time.textContent;
      time.textContent = "Hace " + age(Math.max(0, Date.now() / 1000 - item.created_at));
      const body = el("span", "task-mention-body"), header = el("span", "task-row");
      header.append(el("strong", "", name), findServer(item.server_id)?.name || item.server_id, time);
      body.append(header, el("strong", "", item.task_title), el("span", "muted", item.excerpt));
      button.append(avatar(name, item.author.avatar_url), body);
      row.append(button);
      return row;
    }));
    if (!focus.isConnected) recoverFocus(document.getElementById(focus.id) || mentionsDialog.querySelector("[data-close]"));
  }
  function showMentions(event) {
    renderMentions();
    alertsList.scrollTop = 0;
    showDialog(mentionsDialog, event?.currentTarget || $("#open-mentions"));
    checkTaskMentions();
  }
  $("#tasks-mentions").onclick = showMentions;
  $("#open-mentions").onclick = showMentions;
  async function openMention(item) {
    // El cierre de la lista puede disparar el aviso antes de que se abra la ficha.
    knownMentions.add(item.comment_id);
    mentionsDialog.close();
    if (!permittedView("tasks") || !findServer(item.server_id)) {
      toast("El tablero ya no está disponible.", true);
      checkTaskMentions();
      return;
    }
    if (writing) return toast("Espera a que se guarden los cambios.", true);
    const previousTab = state.tab;
    selectServer(item.server_id, false);
    switchTab("tasks", false);
    if (state.tab !== previousTab) window.scrollTo(0, 0);
    // La carga normal descarta respuestas de otro servidor y conserva los filtros del usuario.
    if (!await loadView("tasks") || !visible() || $("dialog[open]")) return;
    const task = data.tasks.find((entry) => entry.id === item.task_id);
    if (!task) {
      message(boardError, "La tarea ya no está disponible.");
      checkTaskMentions();
      return;
    }
    openDetail(task, $("#task-open-" + task.id) || $("#tasks-mentions"), item.comment_id);
  }
  function startMentions() {
    mentionTimer = setInterval(checkTaskMentions, TASK_POLL_MS);
    document.addEventListener("close", announceMentions, true);
    checkTaskMentions();
  }
  function announceMentions() {
    // El aviso caduca en segundos. Esperar a que se pueda ver y pulsar.
    if (document.hidden || $("dialog[open]")) return;
    const added = alerts.filter((item) => !knownMentions.has(item.comment_id));
    if (!added.length) return;
    for (const item of added) knownMentions.add(item.comment_id);
    const [latest] = added, single = added.length === 1;
    toast(single ? `${authorName(latest.author)} te ha mencionado en «${latest.task_title}»` :
      `Tienes ${added.length} menciones nuevas`, false, {
      label: single ? "Abrir tarea" : "Ver menciones",
      run() {
        put($("#toast"), "");
        if (single) openMention(latest);
        else showMentions();
      },
    });
  }
  function checkTaskMentions() {
    if (!mentionTimer || marking.size || !permittedView("tasks")) return;
    return checkingMentions ||= pollMentions();
  }
  async function pollMentions() {
    const version = readVersion;
    try {
      const result = await request("/api/tasks/mentions");
      if (version !== readVersion || !Number.isInteger(result.unread) || result.unread < 0 || !Array.isArray(result.items)) return;
      if (unread === null) {
        for (const item of result.items) knownMentions.add(item.comment_id);
      }
      unread = result.unread;
      alerts = result.items;
      renderMentionCount();
      announceMentions();
    } catch (error) {
      // Un fallo transitorio conserva la última lista. Un 403 también detiene la relectura al volver.
      if (error.status === 403) {
        clearInterval(mentionTimer);
        mentionTimer = null;
        mentionsDialog.close();
        $("#tasks-mentions").hidden = true;
        alerts = [];
        unread = 0;
        renderMentionCount();
      } else if (mentionsDialog.open) message($("#task-mentions-status"), "No se pudieron actualizar las menciones.");
    } finally {
      checkingMentions = null;
      if (version !== readVersion) checkTaskMentions();
    }
  }
  async function readTaskMentions(comments, sequence, changed) {
    const boardId = server.id, taskId = selected;
    const matches = (item) => item.server_id === boardId && item.task_id === taskId;
    if (!mentionTimer || marking.has(taskId)) return;
    if (!alerts.some(matches)) {
      // Apertura directa antes del sondeo, o una tarea fuera de las 20 más recientes.
      if (!changed || !comments.some((c) => c.author.steam64 !== state.me.steam64 && c.mentions?.includes(state.me.steam64))) return;
      await checkTaskMentions();
      if (!mentionTimer || sequence !== detailRequest || !detail.open || (!alerts.some(matches) && unread <= alerts.length)) return;
    }
    // Una alerta ausente puede haberse borrado o ser posterior al GET de la ficha.
    if (!comments.length) return checkTaskMentions();
    const latest = alerts.find(matches);
    const stale = latest && !comments.some((comment) => comment.id === latest.comment_id);
    const maxId = comments.reduce((max, comment) => Math.max(max, comment.id), 0);
    const version = ++readVersion;
    marking.add(taskId);
    try {
      const result = await request(serverPath("tasks/" + taskId + "/mentions/read", boardId), { up_to_comment_id: maxId });
      if (!mentionTimer) return;
      alerts = alerts.filter((item) => !matches(item) || item.comment_id > maxId);
      if (version === readVersion) unread = result.unread;
      renderMentionCount();
    } catch (error) {
      if (detail.open && selected === taskId) message(detailStatus, "No se pudieron marcar las menciones como leídas. " + error.message, "error");
    } finally {
      marking.delete(taskId);
      if (stale || version !== readVersion || unread !== alerts.length) checkTaskMentions();
    }
  }

  // La lista queda fuera del formulario desplazable para que no recorte las sugerencias.
  function positionOptions() {
    if (mentionList.hidden) return;
    const field = text.getBoundingClientRect(), drawer = detail.getBoundingClientRect();
    const top = Math.max(field.top, compose.getBoundingClientRect().top) - 6;
    mentionList.style.left = field.left - drawer.left - detail.clientLeft + "px";
    mentionList.style.width = field.width + "px";
    mentionList.style.bottom = drawer.bottom - top + "px";
    mentionList.style.setProperty("--mention-space", Math.max(0, top - bar.getBoundingClientRect().bottom) + "px");
  }
  const resizeOptions = new ResizeObserver(positionOptions);
  for (const node of [detail, bar, compose, text]) resizeOptions.observe(node);
  compose.addEventListener("scroll", positionOptions);

  // Compartir la lectura y la invalidación del tablero, sin activar su sondeo
  // ni construir tarjetas en una pestaña oculta por cada búsqueda.
  function prepareSearch() {
    if (!panel.hasAttribute("aria-busy") && performance.now() >= nextRead) loadView("tasks");
  }
  function openResult(task) {
    switchTab("tasks", false);
    openDetail(task, $("#task-open-" + task.id) || $("#nav-tasks"));
  }
  function showMatches(query) {
    taskQuery = searchText(query);
    filter = "all";
    queryButton.firstElementChild.textContent = "Búsqueda «" + query + "»";
    queryButton.title = "Quitar filtro de búsqueda «" + query + "»";
    queryButton.setAttribute("aria-label", queryButton.title);
    queryButton.hidden = false;
    pendingRender = true;
    switchTab("tasks");
    queryButton.focus();
  }
  queryButton.onclick = () => {
    taskQuery = "";
    filter = preferredFilter;
    queryButton.hidden = true;
    render();
    filters.querySelector('[aria-pressed="true"]').focus();
  };

  function matchesFilter(task) {
    if (taskQuery && !matchesTask(task, taskQuery)) return false;
    if (filter === "none") return !task.assignee;
    if (filter === "me") return !!task.assignee && task.assignee.steam64 === state.me.steam64;
    return true;
  }
  filters.onclick = (event) => {
    if (!data || !event.target.value || drag) return;
    preferredFilter = filter = event.target.value;
    try { localStorage.setItem(filterKey(), filter); } catch { /* Solo esta página. */ }
    render();
  };

  function el(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value != null) node.textContent = value;
    return node;
  }
  function glyph(name) {
    const node = el("span");
    put(node, icon(name));
    return node;
  }
  function action(label, className, handler, symbol) {
    const button = el("button", className);
    button.type = "button";
    button.onclick = handler;
    if (symbol) {
      button.title = label;
      button.setAttribute("aria-label", label);
      button.append(glyph(symbol));
    } else button.textContent = label;
    return button;
  }
  function message(node, value = "", kind = "") {
    if (node === detailStatus) {
      node.dataset.kind = kind;
      node.classList.toggle("error", kind === "error");
      node.setAttribute("role", kind === "error" ? "alert" : "status");
    }
    const content = node === boardError ? node.firstElementChild : node;
    content.textContent = value;
    node.hidden = !value;
  }
  $("#tasks-error button").onclick = () => message(boardError);
  function closeDetail() {
    detailRequest++;
    for (const dialog of [picker, viewer, confirmation, editor, detail]) dialog.close();
  }
  function taskMissing(reason) {
    // Una vez avisado, solo el cierre manual descarta el borrador.
    if (missingControls) return;
    picker.close();
    if (!text.value.trim() && !commentImages.hasImages && !editor.open) {
      closeDetail();
      message(boardError, reason);
      return;
    }
    detailRequest++;
    missingControls = $$(
      "#task-compose button[type=submit], #task-form button[type=submit], [data-attach], .task-preview button, " +
      ".task-assignment button, #task-column, #task-edit, #task-delete, #task-comments .task-remove, #task-confirm-delete");
    if (missingControls.includes(document.activeElement)) {
      (editor.open ? $("#task-description") : text).focus({ preventScroll: true });
    }
    missingControls.forEach((node) => { node.disabled = true; });
    const warning = "Esta tarea ya no existe; copia tu texto antes de cerrar.";
    message(detailStatus, warning, "error");
    detailStatus.scrollIntoView({ block: "nearest" });
    if (editor.open) {
      message($("#task-editor-error"), warning);
      $("#task-editor-error").scrollIntoView({ block: "nearest" });
    }
  }
  function reset() {
    if (writing) writing.controls.forEach((node) => { node.disabled = false; });
    writing = drag = data = selected = null;
    mentionNames = [];
    mover.close();
    closeDetail();
    clearDraft();
    board.replaceChildren();
    filters.hidden = true;
    queryButton.hidden = true;
    taskQuery = "";
    pendingRender = false;
    nextRead = 0;
    filter = "all";
    try {
      const saved = localStorage.getItem(filterKey());
      if (saved === "me" || saved === "none") filter = saved;
    } catch { /* Almacenamiento deshabilitado. */ }
    preferredFilter = filter;
    $("#tasks-server").textContent = boardTitle();
    $("#tasks-readonly").hidden = true;
    $("#task-new").hidden = $("#tasks-retry").hidden = true;
    $("#tasks-progress").textContent = "";
    message(boardError);
    message($("#tasks-moved"));
    message($("#tasks-status"));
  }
  function schedule() {
    clearInterval(timer);
    if (visible() && pendingRender) render();
    if (visible()) timer = setInterval(() => loadView("tasks"), TASK_POLL_MS);
  }
  document.addEventListener("visibilitychange", () => {
    schedule();
    if (!document.hidden) checkTaskMentions();
    if (visible()) loadView("tasks");
  });

  async function load(sequence) {
    if (!data) message($("#tasks-status"), "Cargando tareas…");
    try {
      const result = await request(serverPath("tasks"));
      if (sequence !== viewRequests.tasks || !canLoad()) return;
      nextRead = performance.now() + TASK_POLL_MS;
      result.tasks.sort((a, b) => a.position - b.position);
      const changed = JSON.stringify(result) !== JSON.stringify(data);
      $("#tasks-server").textContent = boardTitle();
      if (changed) {
        const peopleChanged = JSON.stringify(result.assignees) !== JSON.stringify(data?.assignees);
        data = result;
        if (peopleChanged) {
          // Los nombres largos tienen prioridad, sin reordenar el selector de asignación.
          mentionNames = (data.assignees || []).map(({ steam64, name }) => ({ id: steam64, name }))
            .sort((a, b) => b.name.length - a.name.length);
          lastComments = null;
          if (taskOptions.completing) taskOptions.show();
        }
        if (visible()) render();
        else pendingRender = true;
        if (editor.open) showDraftAssignee(draftAssignee);
      }
      $("#tasks-retry").hidden = true;
      message(boardError);
      message($("#tasks-status"));
      if (detail.open && !current()) taskMissing("La tarea ya no está disponible.");
      else if (detail.open) loadDetail();
      return true;
    } catch (error) {
      if (sequence !== viewRequests.tasks || !canLoad()) return;
      const unavailable = [403, 404].includes(error.status);
      if (unavailable) reset();
      message($("#tasks-status"));
      message(boardError, error.message);
      $("#tasks-retry").hidden = unavailable;
    }
  }
  $("#tasks-retry").onclick = () => loadView("tasks");

  function tag(label) {
    const node = el("span", "task-tag", data.labels.find((item) => item.id === label)?.label);
    node.dataset.label = label || "";
    node.hidden = !label;
    return node;
  }
  function authorName(author) {
    return author?.name?.trim() || "Sin nombre";
  }
  function avatar(name, url) {
    const initial = [...name][0].toUpperCase();
    const node = el("span", "task-avatar", initial);
    node.setAttribute("aria-hidden", "true");
    if (url) {
      put(node, steamAvatar(url));
      node.querySelector("svg").replaceWith(el("span", "", initial));
    }
    return node;
  }
  function assigneeName(person) {
    return person ? person.name?.trim() || person.steam64 : "Sin asignar";
  }
  function assigneeInfo(person, compact = false) {
    const node = el("span", "task-person");
    const name = assigneeName(person);
    if (person) {
      const photo = avatar(name, person.avatar_url);
      if (person.assignable === false) {
        node.classList.add("inactive");
        node.title = photo.title = noAccess;
      }
      node.append(photo);
    } else {
      const marker = el("span", "task-avatar unassigned");
      marker.setAttribute("aria-hidden", "true");
      node.append(marker);
    }
    node.append(el("span", "task-person-name", name));
    if (node.title && !compact) node.append(el("span", "badge warn", "Sin acceso"));
    return node;
  }
  function card(task) {
    const item = el("li", "task-card");
    item.dataset.id = task.id;
    const open = action("", "task-open", () => openDetail(task, open));
    open.id = "task-open-" + task.id;
    open.setAttribute("aria-haspopup", "dialog");
    const top = el("span", "task-row task-top");
    const label = tag(task.label);
    top.append(label, el("span", "mono", "#" + task.id));
    const foot = el("span", "task-row task-foot");
    const description = ["Tarea #" + task.id + ": " + task.title, label.textContent];
    if (task.assignee) {
      const person = assigneeInfo(task.assignee, true);
      foot.append(person);
      description.push("Asignada a " + assigneeName(task.assignee), person.title);
    }
    for (const [symbol, count, unit] of [
      ["chat", task.comment_count, "comentario"], ["photo", task.attachment_count, "captura"],
    ]) {
      const stat = el("span", count ? "task-stat" : "task-stat is-zero");
      stat.append(glyph(symbol), String(count));
      stat.title = count + " " + unit + (count === 1 ? "" : "s");
      description.push(stat.title);
      foot.append(stat);
    }
    open.setAttribute("aria-label", description.filter(Boolean).join(", "));
    open.append(top, el("strong", "", task.title), foot);
    item.append(open);
    if (editable()) {
      const moveButton = action("Mover «" + task.title + "»", "task-move-button", () => openMove(task, moveButton), "move");
      moveButton.id = "task-move-" + task.id;
      moveButton.setAttribute("aria-haspopup", "dialog");
      item.append(moveButton);
      item.draggable = true;
      item.ondragstart = (event) => {
        if (writing) return event.preventDefault();
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", String(task.id));
        drag = task;
        item.classList.add("dragging");
      };
      item.ondragend = endDrag;
    }
    return item;
  }
  function render() {
    pendingRender = false;
    const focus = board.contains(document.activeElement) && document.activeElement;
    const total = data.tasks.filter(matchesFilter).length;
    filters.hidden = false;
    for (const button of $$("button", filters)) button.setAttribute("aria-pressed", button.value === filter);
    $("#task-new").hidden = !editable();
    $("#tasks-readonly").hidden = editable();
    const filterName = filters.querySelector('[aria-pressed="true"]').textContent;
    $("#tasks-progress").textContent = total ? inColumn("hecho").length + " de " + total + " completadas" :
      data.tasks.length ? taskQuery ? "Sin coincidencias" : "Sin tareas en «" + filterName + "»" : "";
    board.replaceChildren();
    for (const col of data.columns) {
      const section = el("section", "task-lane");
      section.dataset.column = col.id;
      const tasks = inColumn(col.id);
      const heading = el("h2", "task-row");
      heading.id = "tasks-" + col.id;
      section.setAttribute("aria-labelledby", heading.id);
      heading.append(el("span", "task-dot"), col.label, el("span", "count", tasks.length));
      if (editable()) {
        const add = action("Nueva tarea en " + col.label, "task-add", () => edit(null, col.id, add), "plus");
        add.id = "task-add-" + col.id;
        add.setAttribute("aria-haspopup", "dialog");
        heading.append(add);
      }
      const list = el("ol");
      list.append(...tasks.map(card));
      section.append(heading, list);
      if (!tasks.length) section.append(el("p", "empty", filter === "all" || !data.tasks.length ? "Sin tareas" : "Sin coincidencias"));
      section.ondragover = (event) => targetDrop(event, section);
      section.ondragleave = (event) => {
        if (section.classList.contains("drop-zone") && !section.contains(event.relatedTarget)) clearTarget();
      };
      section.ondrop = (event) => {
        if (!drag) return;
        const before = targetDrop(event, section), task = drag;
        endDrag();
        move(task, col.id, before);
      };
      board.append(section);
    }
    if (detail.open && current()) {
      detail.opener = $("#task-open-" + selected) || filters.querySelector('[aria-pressed="true"]');
    }
    if (focus) recoverFocus(focus);
  }

  function clearTarget() {
    board.querySelector(".drop-zone")?.classList.remove("drop-zone", "drop-last");
    board.querySelector(".drop-before")?.classList.remove("drop-before");
  }
  function endDrag() {
    clearTarget();
    board.querySelector(".dragging")?.classList.remove("dragging");
    drag = null;
  }
  function targetDrop(event, lane) {
    if (!drag) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    clearTarget();
    const before = $$(".task-card:not(.dragging)", lane).find((node) => {
      const rect = node.getBoundingClientRect();
      return event.clientY < rect.top + rect.height / 2;
    });
    lane.classList.add("drop-zone");
    if (before) before.classList.add("drop-before");
    else lane.classList.add("drop-last");
    return before ? Number(before.dataset.id) : null;
  }
  function openMove(task, opener) {
    if (writing) return;
    const siblings = inColumn(task.column), index = siblings.findIndex((item) => item.id === task.id);
    $("#task-move-name").textContent = task.title;
    function send(column, before = null) {
      mover.close();
      move(task, column, before);
      $("#task-move-" + task.id)?.focus();
    }
    $("#task-destinations").replaceChildren(...data.columns.map((col) => {
      const button = action(col.label, "task-row", () => send(col.id));
      button.dataset.column = col.id;
      button.prepend(el("span", "task-dot"));
      button.disabled = col.id === task.column;
      if (button.disabled) button.append(el("span", "sr-only", " (columna actual)"));
      button.append(glyph(button.disabled ? "check" : "arrow"));
      return button;
    }));
    $("#task-up").disabled = index === 0;
    $("#task-down").disabled = index === siblings.length - 1;
    $("#task-up").onclick = () => send(task.column, siblings[index - 1].id);
    $("#task-down").onclick = () => send(task.column, siblings[index + 2]?.id);
    showDialog(mover, opener);
    $("#task-destinations button:enabled").focus();
  }

  function move(task, column, before) {
    if (writing || !editable()) return;
    const previous = data.tasks, siblings = inColumn(column);
    const ordered = previous.filter((item) => item.id !== task.id);
    const index = ordered.findIndex((item) => item.column === column && item.id === before);
    if (index < 0) before = null;
    if (task.column === column && (siblings[siblings.findIndex((item) => item.id === task.id) + 1]?.id ?? null) === before) return;
    ordered.splice(index < 0 ? ordered.length : index, 0, { ...task, column });
    data.tasks = ordered;
    render();
    write(task.id + "/move", { column, before_id: before }, (saved) => {
      const position = saved.position + 1;
      const status = detail.open ? detailStatus : $("#tasks-moved");
      message(status, "Tarea movida a «" + columnName(column) + "», posición " + position + ".", "moved");
      if (detail.open) status.scrollIntoView({ block: "nearest" });
    }, () => {
      data.tasks = previous;
      $("#task-column").value = task.column;
      render();
      return "Se ha recuperado la posición original de la tarea.";
    });
  }

  // Una escritura invalida las lecturas anteriores. El cambio de servidor invalida
  // también la escritura local, aunque se vuelva enseguida al mismo servidor.
  async function write(path, body, success, rollback) {
    if (!editable() || writing || missingControls) return;
    const token = writing = {};
    viewRequests.tasks++;
    panel.removeAttribute("aria-busy");
    detailRequest++;
    const errorBox = editor.open ? $("#task-editor-error") :
      path.endsWith("/comments") ? $("#task-compose-error") :
      detail.open ? detailStatus : boardError;
    message(errorBox);
    const controls = token.controls = $$(
      "#task-form :is(input,textarea,select,button[type=submit]), #task-images button, #task-compose button, #task-text, " +
      "#task-column, #task-edit, #task-delete, #task-new, .task-assignment button");
    controls.forEach((node) => { node.disabled = true; });
    let saved;
    try {
      saved = await request(serverPath("tasks" + (path ? "/" + path : "")), body, "POST");
      if (token !== writing) return;
    } catch (error) {
      if (token !== writing) return;
      const recovery = rollback?.();
      const target = errorBox.closest("dialog:not([open])") ? (detail.open ? detailStatus : boardError) : errorBox;
      message(target, [error.message, recovery].filter(Boolean).join(" "), "error");
      target.scrollIntoView({ block: "nearest" });
    } finally {
      if (token === writing) {
        writing = null;
        controls.forEach((node) => { node.disabled = false; });
      }
    }
    if (!saved) return;
    lastComments = null;
    success(saved);
    loadView("tasks");
  }

  function options(select, choices, value) {
    select.replaceChildren(...choices.map((choice) => new Option(choice.label, choice.id)));
    select.value = value;
  }
  accounts.onkeydown = (event) => {
    const option = event.target;
    let next;
    switch (event.key) {
      case "ArrowUp": next = option.previousElementSibling; break;
      case "ArrowDown": next = option.nextElementSibling; break;
      case "Home": next = accounts.firstElementChild; break;
      case "End": next = accounts.lastElementChild; break;
      default: return;
    }
    event.preventDefault();
    if (next) {
      option.tabIndex = -1;
      next.tabIndex = 0;
      next.focus();
    }
  };
  function assignment(button, person, choose, original = null) {
    const self = button.nextElementSibling;
    const me = data.assignees?.find((item) => item.steam64 === state.me.steam64);
    const info = assigneeInfo(person);
    button.replaceChildren(info);
    button.setAttribute("aria-label", "Asignada a: " + assigneeName(person) + (info.title ? ", " + info.title : ""));
    button.disabled = !editable() || !!missingControls;
    self.hidden = button.disabled || !me || me.steam64 === person?.steam64;
    if (button.disabled) return;
    button.append(glyph("chevron"));
    self.onclick = () => { button.focus(); choose(me); };
    button.onclick = () => {
      const choices = [null, ...(data.assignees || [])];
      // Al editar se puede volver al valor original aunque la cuenta haya perdido el acceso.
      for (const extra of [original, person]) {
        if (extra && !choices.some((item) => item?.steam64 === extra.steam64)) {
          choices.push({ ...extra, assignable: false });
        }
      }
      accounts.replaceChildren(...choices.map((item) => {
        const active = item?.steam64 === person?.steam64;
        const option = action("", "task-row", () => {
          picker.close();
          choose(item);
        });
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", active);
        option.tabIndex = active ? 0 : -1;
        option.append(assigneeInfo(item));
        if (active) option.append(glyph("check"));
        return option;
      }));
      showDialog(picker, button);
      accounts.querySelector('[aria-selected="true"]').focus();
    };
  }
  function showDraftAssignee(person) {
    // El sondeo actualiza nombre y acceso, pero conserva la cuenta elegida en el borrador.
    draftAssignee = person && (data.assignees?.find((item) => item.steam64 === person.steam64) ||
      { ...person, assignable: false });
    assignment($("#task-form-assignee"), draftAssignee, showDraftAssignee, editing?.assignee);
  }
  async function assign(person) {
    const task = current();
    if (!task || task.assignee?.steam64 === person?.steam64) return;
    await write(task.id + "/assign", { assignee: person?.steam64 || null }, (saved) => {
      data.tasks = data.tasks.map((item) => item.id === saved.id ? saved : item);
      render();
      if (detail.open && selected === saved.id) showTask(saved);
    });
    const focus = document.activeElement;
    if (detail.open && selected === task.id && (focus === document.body || focus === detail.querySelector("[data-close]"))) {
      recoverFocus($("#task-assignee"));
    }
  }
  function edit(task, column, opener) {
    if (writing || !editable()) return;
    editing = task;
    formImages.clear();
    $("#task-editor-title").textContent = task ? "Editar tarea" : "Nueva tarea";
    $("#task-images-label").textContent = task ? "Añadir imágenes" : "Imágenes";
    $("#task-images-note").textContent = task
      ? "Se añaden en un nuevo comentario. Las anteriores se conservan."
      : "Se añaden en un comentario.";
    $("#task-form button[type=submit]").textContent = task ? "Guardar cambios" : "Crear tarea";
    $("#task-name").value = task?.title || "";
    $("#task-description").value = task?.body || "";
    options($("#task-label"), [{ id: "", label: "Sin etiqueta" }, ...data.labels], task?.label || "");
    $("#task-initial").parentElement.hidden = !!task;
    options($("#task-initial"), data.columns, column);
    showDraftAssignee(task?.assignee || null);
    showDialog(editor, opener);
  }
  function newTask(event) {
    edit(null, "pendiente", event.currentTarget);
  }
  $("#task-new").onclick = newTask;
  $("#task-edit").onclick = (event) => edit(current(), current().column, event.currentTarget);
  editor.addEventListener("close", () => {
    if (!editor.open) formImages.clear();
  });
  form.onsubmit = (event) => {
    event.preventDefault();
    if (missingControls) return;
    const title = $("#task-name").value.trim();
    if (!title) {
      message($("#task-editor-error"), "Escribe un título.");
      $("#task-name").focus();
      return;
    }
    const body = { title, body: $("#task-description").value, label: $("#task-label").value || null };
    if (!editing) body.column = $("#task-initial").value;
    if (!editing || draftAssignee?.steam64 !== editing.assignee?.steam64) {
      body.assignee = draftAssignee?.steam64 || null;
    }
    if (!formImages.addTo(body)) return;
    write(editing ? String(editing.id) : "", body, (task) => {
      if (editing) data.tasks = data.tasks.map((item) => item.id === task.id ? task : item);
      else data.tasks.push(task);
      render();
      if (!editing) editor.opener = $("#task-open-" + task.id) || editor.opener;
      editor.close();
      if (!editing && !matchesFilter(task)) toast("Tarea #" + task.id + " creada. El filtro actual la oculta.");
      if (detail.open) {
        showTask(task);
        if (body.attachments) {
          // El POST ya cuenta el nuevo comentario, pero la ficha aún no tiene sus imágenes.
          $("#task-comments > p.muted")?.remove();
          message(detailStatus, "Imágenes guardadas. Actualizando comentarios…");
        }
      } else $("#task-open-" + task.id)?.focus();
    });
  };
  function confirmDelete(opener, title, description, accept) {
    if (writing || !editable()) return;
    $("#task-confirm-title").textContent = $("#task-confirm-delete").textContent = title;
    $("#task-confirm-body").textContent = description;
    $("#task-confirm-delete").onclick = () => {
      confirmation.close();
      accept();
    };
    showDialog(confirmation, opener);
  }
  $("#task-delete").onclick = (event) => {
    const task = current();
    if (!task?.can_delete) return;
    confirmDelete(event.currentTarget, "Borrar tarea", "Se borrará «" + task.title +
      "» con todos sus comentarios y capturas. Esta acción no se puede deshacer.", () => {
      if (!current()?.can_delete) return;
      write(task.id + "/delete", undefined, () => {
        detail.close();
        data.tasks = data.tasks.filter((item) => item.id !== task.id);
        render();
        $("#task-new").focus();
      });
    });
  };
  $("#task-column").onchange = (event) => move(current(), event.target.value, null);

  function stamp(seconds) {
    const date = new Date(seconds * 1000);
    const node = el("time", "meta", date.toLocaleString("es-ES", { dateStyle: "short", timeStyle: "short" }));
    node.dateTime = date.toISOString();
    return node;
  }
  function showTask(task) {
    $("#task-number").textContent = "Tarea #" + task.id;
    $("#task-comment-count").textContent = task.comment_count;
    $("#task-tag").replaceChildren(tag(task.label));
    $("#task-title").textContent = task.title;
    $("#task-by").replaceChildren("Creada por ", authorName(task.created_by), " · ", stamp(task.created_at));
    const assignee = $("#task-assignee"), assigneeName = $("#task-assignee-name");
    assignee.hidden = assignee.labels[0].hidden = !editable();
    assigneeName.hidden = editable();
    if (editable()) {
      assignee.setAttribute("aria-haspopup", "dialog");
      assignment(assignee, task.assignee, assign);
    } else {
      assignee.removeAttribute("aria-haspopup");
      assignee.nextElementSibling.hidden = true;
      assigneeName.replaceChildren("Asignada a", assigneeInfo(task.assignee));
    }
    $("#task-body").textContent = task.body || "Sin descripción.";
    const column = $("#task-column");
    if (!column.length) options(column, data.columns, task.column);
    column.value = task.column;
    column.disabled = column.hidden = column.labels[0].hidden = !editable();
    const name = $("#task-column-name");
    name.hidden = editable();
    name.dataset.column = task.column;
    name.replaceChildren(el("span", "task-dot"), columnName(task.column));
    $("#task-edit").hidden = compose.hidden = !editable();
    $("#task-delete").hidden = !editable() || !task.can_delete;
  }
  function commentNode(comment) {
    const node = el("article", "task-comment");
    node.id = "task-comment-" + comment.id;
    if (comment.mentions?.includes(state.me.steam64)) node.classList.add("mentions-me");
    const header = el("div", "task-row");
    const author = authorName(comment.author);
    header.append(avatar(author, comment.author.avatar_url), el("strong", "", author), stamp(comment.created_at));
    if (editable() && comment.can_delete) {
      const remove = action("Borrar comentario", "task-remove", () => {
        confirmDelete(remove, "Borrar comentario", "Se borrarán este comentario y sus capturas. Esta acción no se puede deshacer.", () => {
          write(selected + "/comments/" + comment.id + "/delete", undefined, () => {
            node.remove();
            text.focus();
          });
        });
      }, "remove");
      remove.setAttribute("aria-haspopup", "dialog");
      remove.id = "task-remove-" + comment.id;
      header.append(remove);
    }
    node.append(header);
    if (comment.text) {
      const copy = el("p", "task-copy");
      const names = Array.isArray(comment.mentions) ? mentionNames.filter(({ id }) => comment.mentions.includes(id)) : mentionNames;
      put(copy, highlightMentions(comment.text, names, "task:" + comment.id, false));
      if (comment.mentions == null && copy.querySelector("mark.mine")) node.classList.add("mentions-me");
      node.append(copy);
    }
    const images = el("div", "task-row task-thumbs");
    for (const [index, attachment] of comment.attachments.entries()) {
      const image = el("img");
      image.alt = "Captura " + (index + 1) + " de " + author;
      image.src = serverPath("tasks/attachments/" + attachment.id);
      const button = action("", "task-thumb", () => {
        $("#task-image-title").textContent = image.alt;
        const enlarged = el("img");
        enlarged.alt = "";
        enlarged.src = image.src;
        $("#task-image img").replaceWith(enlarged);
        showDialog(viewer, button);
      });
      button.id = "task-img-" + attachment.id;
      button.setAttribute("aria-haspopup", "dialog");
      button.append(image);
      images.append(button);
    }
    if (images.childElementCount) node.append(images);
    return node;
  }
  viewer.addEventListener("close", () => {
    if (!viewer.open) $("#task-image img").removeAttribute("src");
  });
  function openDetail(task, opener, commentId) {
    if (writing) return;
    selected = task.id;
    lastComments = null;
    clearDraft();
    showTask(task);
    $("#task-comments").replaceChildren();
    message(detailStatus, "Cargando comentarios…");
    showDialog(detail, opener);
    detailBody.scrollTop = 0;
    loadDetail(commentId);
  }
  detail.addEventListener("close", () => {
    if (detail.open) return;
    detailRequest++;
    selected = null;
    clearDraft();
    $("#task-comments").replaceChildren();
  });
  async function loadDetail(commentId) {
    const sequence = ++detailRequest;
    try {
      const { task, comments } = await request(serverPath("tasks/" + selected));
      if (sequence !== detailRequest || !detail.open) return;
      if (JSON.stringify(current()) !== JSON.stringify(task)) {
        data.tasks = data.tasks.map((item) => item.id === task.id ? task : item).sort((a, b) => a.position - b.position);
        render();
      }
      showTask(task);
      $("#task-comment-count").textContent = comments.length;
      // Conservar la confirmación durante la relectura inmediata tras el POST.
      if (detailStatus.dataset.kind === "moved") delete detailStatus.dataset.kind;
      else message(detailStatus);
      const snapshot = JSON.stringify(comments);
      const changed = lastComments !== snapshot;
      if (changed) {
        const focus = document.activeElement;
        const list = $("#task-comments");
        list.replaceChildren(...comments.map(commentNode));
        if (!comments.length) list.append(el("p", "muted", "Todavía no hay comentarios."));
        lastComments = snapshot;
        if (commentId) document.getElementById("task-comment-" + commentId)?.scrollIntoView({ block: "nearest" });
        if (!focus.isConnected) recoverFocus(focus);
      }
      // Reintentar una lectura fallida aunque no haya que volver a pintar el hilo.
      readTaskMentions(comments, sequence, changed);
    } catch (error) {
      if (sequence !== detailRequest || !detail.open) return;
      if (error.status === 403 || error.status === 404) {
        // Una lista en vuelo no debe restituir datos que la ficha acaba de retirar.
        viewRequests.tasks++;
        panel.removeAttribute("aria-busy");
        if (error.status === 403) {
          reset();
          message(boardError, error.message);
        } else {
          data.tasks = data.tasks.filter((item) => item.id !== selected);
          render();
          taskMissing(error.message);
        }
      } else message(detailStatus, error.message, "error");
    }
  }

  function clearDraft() {
    taskOptions.close();
    missingControls?.forEach((node) => { node.disabled = false; });
    missingControls = null;
    compose.reset();
    commentImages.clear();
  }
  function base64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(",")[1]);
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
  }
  async function prepare(file, node) {
    // Comprobar la firma incluso cuando el portapapeles no indica el tipo.
    const bytes = new Uint8Array(await file.slice(0, 12).arrayBuffer());
    const magic = String.fromCharCode(...bytes);
    if (!magic.startsWith("\x89PNG\r\n\x1a\n") && !magic.startsWith("\xff\xd8\xff") &&
        !(magic.startsWith("RIFF") && magic.slice(8) === "WEBP")) {
      return null;
    }
    const data = await base64(file);
    // La CSP no admite imágenes data: ni blob:. El fichero se dibuja directamente.
    if (!window.createImageBitmap) return data;
    const bitmap = await createImageBitmap(file);
    const canvas = el("canvas");
    canvas.width = 180;
    canvas.height = 120;
    canvas.setAttribute("aria-hidden", "true");
    node.append(canvas);
    const scale = Math.min(canvas.width / bitmap.width, canvas.height / bitmap.height);
    const w = bitmap.width * scale, h = bitmap.height * scale;
    canvas.getContext("2d").drawImage(bitmap, (180 - w) / 2, (120 - h) / 2, w, h);
    bitmap.close();
    return data;
  }
  // El editor puede abrirse sobre un comentario a medio escribir. Cada formulario
  // conserva su propia selección, incluso si termina de leerse un fichero antiguo.
  function setupAttachments(form, warning, zone = form, counter = null) {
    const files = form.querySelector("input[type=file]"), button = form.querySelector("[data-attach]");
    const previews = form.querySelector(".task-pending"), pending = [];
    const max = 4, maxBytes = 4 * 1024 * 1024, preparing = "Espera a que se preparen las imágenes.";
    let batch = null;
    function count() {
      if (counter) counter.textContent = pending.length + " de " + max;
    }
    function clear() {
      batch = null;
      pending.length = 0;
      files.value = "";
      previews.replaceChildren();
      previews.removeAttribute("aria-busy");
      zone.classList.remove("drop-zone");
      message(warning);
      count();
    }
    function warn(reason) {
      message(warning, reason);
      warning.scrollIntoView({ block: "nearest" });
      return false;
    }
    async function attach(images) {
      if (!editable() || writing || missingControls || !images.length) return;
      // Copiar el FileList antes de que termine el evento. Las entradas nuevas
      // se suman en orden y solo ocupan plaza cuando se han podido abrir.
      if (batch) {
        batch.push(...images);
        return;
      }
      const reading = batch = Array.from(images);
      const problems = new Set();
      message(warning);
      previews.setAttribute("aria-busy", "true");
      for (const file of reading) {
        if (pending.length >= max) {
          problems.add("Puedes adjuntar hasta " + max + " imágenes por envío.");
          break;
        }
        if (file.size > 2 * 1024 * 1024) {
          problems.add("Cada imagen puede ocupar como máximo 2 MiB.");
          continue;
        }
        const encoded = pending.reduce((total, item) => total + item.data.length, 0);
        if (encoded + Math.ceil(file.size / 3) * 4 >= maxBytes) {
          problems.add("Se omitieron imágenes porque el envío codificado superaría los 4 MiB.");
          continue;
        }
        const node = el("div", "task-preview");
        let data;
        try {
          data = await prepare(file, node);
          if (!data) problems.add("Usa una imagen PNG, JPEG o WebP.");
        } catch {
          problems.add("No se pudo abrir la imagen.");
        }
        if (batch !== reading) return; // Se cerró o se abrió otro borrador.
        if (missingControls) break;
        if (!data) continue;
        const entry = { data };
        node.setAttribute("role", "listitem");
        const name = file.name || "imagen";
        const label = name + " · " + Math.ceil(file.size / 1024) + " KiB";
        node.title = label;
        node.append(el("small", "", label), action("Quitar " + name, "icon-button", () => {
          pending.splice(pending.indexOf(entry), 1);
          node.remove();
          count();
          message(warning);
          button.focus();
        }, "close"));
        pending.push(entry);
        previews.append(node);
        count();
      }
      batch = null;
      previews.removeAttribute("aria-busy");
      if (missingControls) return;
      if (problems.size) warn([...problems].join(" "));
      else if (warning.textContent === preparing) message(warning);
    }
    button.onclick = () => files.click();
    files.onchange = () => { attach(files.files); files.value = ""; };
    form.onpaste = (event) => {
      if (!event.clipboardData.files.length) return;
      event.preventDefault();
      attach(event.clipboardData.files);
    };
    form.ondragover = (event) => {
      if (!event.dataTransfer.types.includes("Files") || !editable() || writing || missingControls) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      zone.classList.add("drop-zone");
    };
    form.ondragleave = (event) => {
      if (!form.contains(event.relatedTarget)) zone.classList.remove("drop-zone");
    };
    form.ondrop = (event) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      zone.classList.remove("drop-zone");
      attach(event.dataTransfer.files);
    };
    function addTo(body) {
      if (batch) return warn(preparing);
      if (!pending.length) return true;
      body.attachments = pending.map(({ data }) => ({ data }));
      if (new TextEncoder().encode(JSON.stringify(body)).length > maxBytes) {
        return warn("El envío supera los 4 MiB al codificar las imágenes. Quita alguna o reduce su tamaño.");
      }
      return true;
    }
    return { clear, addTo, get hasImages() { return pending.length > 0 || batch !== null; } };
  }
  const commentImages = setupAttachments(compose, $("#task-compose-error"));
  const formImages = setupAttachments(form, $("#task-editor-error"), $("#task-drop"), $("#task-images-count > span"));
  // El fondo del diálogo y el resto de la ficha quedan fuera de los formularios.
  function preventFileNavigation(event) {
    if ((!editor.open && !detail.open) || event.defaultPrevented || !event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    if (event.type === "dragover") event.dataTransfer.dropEffect = "none";
  }
  window.addEventListener("dragover", preventFileNavigation);
  window.addEventListener("drop", preventFileNavigation);
  compose.onsubmit = (event) => {
    event.preventDefault();
    const warning = $("#task-compose-error");
    const body = { text: text.value.trim() };
    if (!body.text && !commentImages.hasImages) return message(warning, "Escribe un comentario o adjunta una captura.");
    if (!commentImages.addTo(body)) return;
    write(selected + "/comments", body, (comment) => {
      if (!detail.open) return;
      clearDraft();
      const list = $("#task-comments");
      list.querySelector("p.muted")?.remove();
      list.append(commentNode(comment));
      $("#task-comment-count").textContent = list.childElementCount;
      text.focus();
      detailBody.scrollTop = detailBody.scrollHeight;
    });
  };

  return { reset, load, schedule, canLoad, prepareSearch, openResult, showMatches, startMentions, checkTaskMentions, renderMentionCount,
    get tasks() { return data?.tasks || []; } };
})();

setup();
