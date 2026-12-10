"use strict";

const POLL_MS = 15000;
const $ = (selector) => document.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const state = { data: null, error: "", tab: "players", filter: "", selected: null, bans: null, bansRcon: null, map: null };
const icons = {
  users: '<circle cx="9" cy="8" r="3"/><path d="M3 20v-2a6 6 0 0 1 12 0v2m1-15a3 3 0 0 1 0 6m2 3a5 5 0 0 1 3 5"/>',
  backpack: '<rect x="5" y="6" width="14" height="15" rx="4"/><path d="M9 6V5a3 3 0 0 1 6 0v1M8 13h8v5H8zM9 10h6"/>',
  layers: '<path d="m3 8 9-5 9 5-9 5zm0 5 9 5 9-5m-18 5 9 5 9-5"/>',
  map: '<path d="m3 5 6-2 6 3 6-2v15l-6 2-6-3-6 2zm6-2v15m6-12v15"/>',
  ban: '<circle cx="12" cy="12" r="9"/><path d="m6 6 12 12"/>',
  alert: '<path d="M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3zM12 9v4m0 3v.5"/>',
  chevron: '<path d="m6 9 6 6 6-6"/>',
  inbox: '<path d="M3 15 6 5h12l3 10v4H3zm0 0h5l2 3h4l2-3h5"/>',
  log: '<path d="M6 3h9l3 3v15H6zm3 5h4m-4 4h6m-6 4h6"/>',
  pulse: '<path d="M2 12h5l3-8 4 16 3-8h5"/>',
  logout: '<path d="M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5"/>',
  server: '<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h2m-2 11h2"/>',
  refresh: '<path d="M20 5v5h-5M4 19v-5h5"/><path d="M5 8a8 8 0 0 1 13-3l2 3M4 16l2 3a8 8 0 0 0 13-3"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  sliders: '<path d="M4 7h8m4 0h4M4 17h3m4 0h9"/><circle cx="14" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  minus: '<path d="M5 12h14"/>', plus: '<path d="M5 12h14m-7-7v14"/>',
  fit: '<path d="M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5"/>',
  flag: '<path d="M5 22V3h14l-3 5 3 5H7v9z"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
};
function icon(name) {
  return `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name]}</svg>`;
}
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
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
  node.renderedHTML = html;
  recoverFocus(focused);
}
function notice(node, message) {
  node.textContent = message;
  node.hidden = !message;
}
function toast(message, bad = false) {
  const node = $("#toast");
  node.classList.toggle("bad", bad);
  node.textContent = message;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { node.textContent = ""; }, 6500);
}
function csrfToken() {
  const match = document.cookie.match(/(?:^|;\s*)sgp_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}
async function request(path, body) {
  const options = { credentials: "same-origin", headers: { Accept: "application/json" } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.headers["X-CSRF-Token"] = csrfToken();
    options.body = JSON.stringify(body);
  }
  let response;
  try { response = await fetch(path, options); }
  catch { throw new Error("No se pudo contactar con el panel."); }
  if (response.status === 401) {
    location.assign("/login");
    throw new Error("La sesión ha caducado.");
  }
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload || payload.ok === false || (body !== undefined && payload.ok !== true)) {
    const error = new Error(payload?.error || payload?.detail || `Respuesta inesperada del panel (HTTP ${response.status}).`);
    error.status = response.status;
    error.result = payload?.result;
    throw error;
  }
  return payload;
}

const number = new Intl.NumberFormat("es-ES", { maximumFractionDigits: 2 });
const eventNames = { connected: "Conexión", disconnected: "Desconexión", connecting: "Conectando", action: "Acción", other: "Otro evento" };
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
function connection(online) { return online == null ? badge("Sin confirmar", "warn") : online ? badge("En línea", "good") : badge("Desconectado"); }
function onlineOf(player) { return state.data?.health.rcon.ok && player.steam64 ? player.online : null; }
function empty(columns, message, error = false) { return `<tr><td class="empty${error ? " error-text" : ""}" colspan="${columns}">${esc(message)}</td></tr>`; }
function facts(items) {
  return '<dl class="facts">' + items.map(([label, value, mono]) =>
    `<div><dt>${esc(label)}</dt><dd${mono ? ' class="mono"' : ""}>${esc(value ?? "—")}</dd></div>`).join("") + "</dl>";
}
function setCount(id, count) { $(id).textContent = count == null ? "—" : number.format(count); }
function showDialog(dialog, opener) {
  if (dialog.open) return;
  dialog.opener = opener || document.activeElement;
  dialog.showModal();
}
function renderHealth() {
  const health = state.data?.health;
  const online = state.tab === "bans" && state.bansRcon !== null ? state.bansRcon : health?.rcon.ok;
  const node = $("#rcon-status");
  node.className = "badge" + (online == null ? "" : online ? " good" : " bad");
  node.textContent = online == null ? "RCon sin datos" : online ? "RCon conectado" : "RCon sin conexión";
  const dot = $("#health-dot");
  dot.className = "signal";
  if (!health) {
    $("#open-health").title = "Estado sin actualizar";
    put($("#health"), '<p class="notice error">Estado del servidor sin actualizar.</p>');
    $("#clock").textContent = "—";
    return;
  }
  const channel = state.data.admin_channel;
  const groups = health.groups, rcon = health.rcon, db = health.players_db, adm = health.adm;
  const resetModes = { pending: "Pendiente de verificar", queued: "En cola", delete: "Borrado con copia", alive0: "Alive = 0 con copia" };
  const rows = [
    ["RCon", online ? (rcon.ok ? rcon.players + " en línea" : "Conectado") : "Sin conexión", online ? "good" : "bad", online ? "" : rcon.error],
    ["Grupos", groupStatusNames[groups.status] || groups.status, groups.red ? "bad" : groups.status === "backup" ? "warn" : "good", groups.corrupt_marker ? "El mod ha marcado groups.json como corrupto y ha suspendido el guardado." : groups.error],
    ["Vehículos", groupStatusNames[health.vehicles.status] || health.vehicles.status, health.vehicles.status === "ok" ? "good" : "warn", health.vehicles.error],
    ["Registro ADM", adm.status === "ok" ? "Último evento hace " + age(adm.age_seconds) : "Sin registro legible", adm.status === "ok" ? "good" : "warn", adm.error || adm.file],
    ["Identidades BE", online ? health.identities.text : "Cruce pendiente de RCon", !online || health.identities.ok === false ? "warn" : health.identities.ok ? "good" : "", ""],
    ["Base de jugadores", db.ok ? db.rows + " registros" : "Ilegible", db.ok ? "good" : "bad", db.error],
    ["Reset de personaje", resetModes[health.reset_mode] || health.reset_mode, health.reset_mode === "pending" ? "warn" : "", ""],
    ["Canal de admin", channel.alive ? "Activo" : "Inactivo", channel.alive ? "good" : "warn", channel.alive ? "Latido hace " + age(channel.age_seconds) : channel.reason],
    ["Hora del servidor", dateTime(health.server_time), "", ""],
  ];
  const overall = rows.some((row) => row[2] === "bad") ? "bad" : rows.some((row) => row[2] === "warn") ? "warn" : "good";
  dot.classList.add(overall);
  $("#open-health").title = { bad: "Hay fuentes con errores", warn: "Hay avisos", good: "Fuentes operativas" }[overall];
  $("#clock").textContent = dateTime(health.server_time);
  put($("#health"), "<dl>" + rows.map(([name, value, tone, note]) =>
    `<div class="health-row"><dt>${esc(name)}</dt><dd>${badge(value, tone)}${note ? '<span class="secondary">' + esc(note) + "</span>" : ""}</dd></div>`).join("") + "</dl>");
}

function playerKey(player) { return player.uid || player.steam64; }
function renderPlayers() {
  const data = state.data;
  setCount("#metric-online", data?.health.rcon.ok ? data.counts.online : null);
  setCount("#metric-players", data?.counts.players);
  setCount("#metric-groups", data?.counts.groups);
  const needle = state.filter.trim().toLocaleLowerCase("es");
  const players = data?.players.filter((p) => !needle || [p.name, p.uid, p.steam64, p.group_name].join(" ").toLocaleLowerCase("es").includes(needle));
  setCount("#players-count", players?.length);
  const rows = players?.map((p) => {
    const key = esc(playerKey(p)), event = p.last_event;
    return `<tr data-player="${key}">
      <td class="identity"><button class="row-link" data-focus="player:${key}">${esc(p.name || "Sin nombre")}</button><span class="secondary mono">${esc(p.steam64 || "Steam64 desconocido")}</span></td>
      <td>${connection(onlineOf(p))}</td><td>${esc(p.group_name || "—")}<span class="secondary">${esc(roleNames[p.role])}</span></td>
      <td>${p.alive == null ? "—" : p.alive ? "Vivo" : "Muerto / nuevo"}</td>
      <td>${esc(event ? eventNames[event.kind] || event.kind : "—")}${event ? '<span class="secondary mono">' + timeTag(event.at) + "</span>" : ""}</td>
      <td class="mono">${esc(position(event?.position))}</td></tr>`;
  }).join("");
  put($("#players-body"), rows || empty(6, state.error ? "No se pudo cargar el directorio." : !data ? "Cargando jugadores…" : needle ? "Ningún jugador coincide con la búsqueda." : "Sin jugadores registrados.", !!state.error));
}
const configLabels = {
  m_MaxGroupSize: "Miembros por grupo", m_BuildRadiusMeters: "Radio de construcción (m)",
  m_TerritoryRadiusMeters: "Radio de territorio (m)", m_ValidationTickSeconds: "Intervalo de validación (s)",
  m_InviteDurationSeconds: "Duración de la invitación (s)", m_MaxGardenPlotsPerFlag: "Parcelas por bandera",
  m_ConfigVersion: "Versión de configuración", m_TierDeployLimits: "Desplegables por nivel",
};
function renderGroups() {
  const groups = state.data?.groups;
  setCount("#groups-count", groups?.length);
  const rows = groups?.map((g) => `<tr data-group="${esc(g.id)}">
    <td><button class="row-link" data-focus="group:${esc(g.id)}">${esc(g.name || g.id)}</button><span class="secondary">${esc(g.leader_name || g.leader_uid || "Sin líder")}</span></td>
    <td class="num">${esc(g.member_count)}</td><td class="num">${state.data.health.rcon.ok ? esc(g.members_online) : "—"}</td>
    <td class="num">${esc(g.tier)}</td><td class="num">${esc(g.deployed_count)} / ${esc(g.deploy_limit ?? "—")}</td>
    <td class="num">${esc(g.garden_plot_count)}</td><td class="num">${esc(g.vehicles)}</td><td class="mono">${esc(position(g.flag_position))}</td></tr>`).join("");
  const groupState = state.data?.health.groups;
  const unreadable = groupState && ["unreadable", "missing"].includes(groupState.status);
  put($("#groups-body"), rows || empty(8, state.error || unreadable ? "No se pudieron leer los grupos." : groups ? "Sin grupos registrados." : "Cargando grupos…", !!state.error || unreadable));
  const cfg = state.data?.config;
  put($("#modconfig"), cfg?.available ? Object.entries(configLabels).filter(([key]) => key in cfg).map(([key, label]) =>
    `<div><dt>${label}</dt><dd>${esc(Array.isArray(cfg[key]) ? cfg[key].join(" / ") : cfg[key])}</dd></div>`).join("") : "");
  $("#config-note").textContent = cfg?.available ? "Los cambios en config.json se aplican al reiniciar el servidor." : cfg?.error || (state.error ? "Configuración sin actualizar." : "Cargando configuración…");
}
const incidentRules = {
  mod_read_only: "Mod en solo lectura", save_failed: "Fallo de guardado",
  build_blocked_daily: "Construcciones bloqueadas", flag_expiring: "Bandera próxima a caducar",
};
const incidentStates = { open: "Abierta", seen: "Vista", closed: "Cerrada" };
const inbox = { rows: [], detail: null, marking: new Set(), actionError: "" };
function incidentDate(iso) { return dateTime(iso).replace(/(?:Z|\+00:00)$/, " UTC"); }
function incidentSeverity(severity) {
  return severity === "critical" ? badge("Crítica", "bad") : severity === "warning" ? badge("Aviso", "warn") : badge(severity);
}
function renderIncidentCounts() {
  const counts = state.data?.incidents;
  const total = counts ? counts.open_critical + counts.open_warning : null;
  const open = total == null ? "— abiertas" : number.format(total) + (total === 1 ? " abierta" : " abiertas");
  const critical = counts?.open_critical || 0;
  const breakdown = critical ? number.format(critical) + (critical === 1 ? " crítica" : " críticas") : "";
  const label = counts ? `Incidencias, ${open}${breakdown ? ", " + breakdown : ""}` : "Incidencias, recuento no disponible";
  setCount("#nav-incidents-count", total);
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
    const player = state.data?.players.find((p) => p.steam64 === entity.steam64);
    return { type: "Jugador", name: player?.name || entity.steam64, id: entity.steam64, key: player && playerKey(player) };
  }
  if (entity.kind === "group") {
    const group = state.data?.groups.find((g) => g.id === entity.id);
    return { type: "Grupo", name: group?.name || item.evidence.group_name || entity.id, id: entity.id, key: group?.id };
  }
  return { type: "Mod", name: "SimpleGroup" };
}
function incidentFilter() { return $("#incident-states input:checked").value; }
function incidentsPath(filter, severity, limit = 200) {
  const params = new URLSearchParams({ state: filter, limit });
  if (severity) params.set("severity", severity);
  return "/api/incidents?" + params;
}
function renderIncidentRows(incidents) {
  inbox.rows = incidents;
  const filter = incidentFilter();
  const rows = inbox.rows.map((item) => {
    const entity = incidentEntity(item);
    const count = item.rule === "save_failed" ? item.evidence.count : item.rule === "build_blocked_daily" ? item.evidence.total : null;
    return `<tr data-incident="${esc(item.id)}"><td>${incidentSeverity(item.severity)}</td>
      <td><button class="row-link" aria-haspopup="dialog" data-focus="incident:${esc(item.id)}">${esc(incidentRules[item.rule] || item.rule)}<span class="sr-only"> · ${esc(item.title)}</span></button><span class="secondary">${esc(item.title)}</span></td>
      <td>${esc(entity.name)}<span class="secondary">${esc(entity.type)}</span></td>
      <td class="mono">${timeTag(item.opened_iso, true)}</td><td class="mono">${timeTag(item.updated_iso, true)}</td>
      <td class="num">${count == null ? "—" : number.format(count)}</td><td>${badge(incidentStates[item.state] || item.state)}</td></tr>`;
  }).join("");
  const stateLabel = { open: "abiertas", seen: "vistas", closed: "cerradas" }[filter];
  const emptyLabel = "Sin incidencias " + stateLabel + ($("#incident-severity").value ? " de esta severidad" : "");
  put($("#incidents-body"), rows || `<tr><td class="empty incident-empty" colspan="7">${icon("inbox")}<strong>${emptyLabel}</strong></td></tr>`);
  const count = incidents.length;
  const summary = count === 200 ? "Últimas 200 incidencias" : `${number.format(count)} ${count === 1 ? "incidencia" : "incidencias"}`;
  put($("#incidents-list-note"), summary + (filter === "open" ? " · Incluye las marcadas como vistas" : "") + " · Horas en UTC");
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
    case "mod_read_only": {
      const health = e.health || {};
      fields = [["Archivo de grupos", groupStatusNames[health.status] || health.status], ["Origen", health.source],
        ["Marca de corrupción", health.corrupt_marker == null ? null : health.corrupt_marker ? "Presente" : "Ausente"],
        ["Error de lectura", health.error], ["Arranque en solo lectura", e.event && incidentDate(e.event.at_iso || e.event.t)]];
      break;
    }
    case "save_failed":
      fields = [["Fallos registrados", e.count], ["Primer fallo", incidentDate(e.first_iso)], ["Último fallo", incidentDate(e.last_iso)],
        ["Último mensaje del mod", e.last_detail || e.detail]];
      break;
    case "build_blocked_daily":
      fields = [["Día (UTC)", e.date], ["Construcciones bloqueadas", e.total], ["Umbral diario", e.threshold], ["Último bloqueo", incidentDate(e.last_iso)]];
      break;
    case "flag_expiring":
      fields = [["Caducidad", incidentDate(e.expires_iso)], ["Tiempo restante al evaluar", e.hours_left == null ? null : number.format(e.hours_left) + " h"],
        ["Miembros del grupo", e.members], ["Miembros en línea", e.members_online], ["Comprobación", incidentDate(e.checked_iso)]];
      break;
  }
  const known = fields.filter(([, value]) => value != null && value !== "" && value !== "—");
  return known.length ? facts(known) : '<p class="secondary">Sin evidencia detallada para esta regla.</p>';
}
const auditActions = { kick: "Expulsión", ban: "Ban", unban: "Retirada de ban", reset: "Reset de personaje", login: "Acceso", logout: "Salida", dissolve_group: "Disolver grupo", remove_member: "Sacar miembro" };
const auditResults = { ok: ["Correcto", "good"], error: ["Error", "bad"], fail: ["Fallido", "bad"], locked: ["Bloqueado", "bad"], csrf: ["CSRF inválido", "bad"], pending: ["Pendiente", "warn"], queued: ["En cola", "warn"], cancelled: ["Cancelada", "warn"], unknown: ["Sin confirmar", "warn"] };
function renderAudit(entries) {
  put($("#audit-body"), entries.map((e) => {
    const result = auditResults[e.result] || [e.result, ""];
    return `<tr><td class="mono">${timeTag(e.at_iso)}</td><td>${esc(auditActions[e.action] || e.action)}</td>
      <td class="mono">${esc(e.actor)}</td><td class="mono">${esc(e.target || "—")}</td><td>${badge(...result)}</td><td>${esc(e.detail || "—")}</td></tr>`;
  }).join("") || empty(6, "Sin entradas de auditoría."));
}
function renderBans(data, error) {
  state.bans = data;
  state.bansRcon = data ? true : error?.status === 503 ? false : null;
  renderHealth();
  notice($("#bans-status"), error ? (error.status === 503 ? "RCon sin conexión. No se puede consultar la lista de bans." : "No se pudo cargar la lista de bans. " + error.message) : "");
  setCount("#guid-count", data?.guid_bans.length);
  setCount("#ip-count", data?.ip_bans.length);
  const remaining = (ban) => `<td class="nowrap">${ban.minutes_left === null ? badge("permanente", "warn") : esc(duration(ban.minutes_left))}</td>`;
  const guidRows = data?.guid_bans.map((b) => `<tr><td>${esc(b.name || "Sin identificar")}<span class="secondary mono">${esc(b.steam64 || "—")}</span></td>
    <td class="mono">${esc(b.guid)}</td>${remaining(b)}<td>${esc(b.reason || "—")}</td>
    <td><button class="button small danger nowrap" data-unban="${esc(b.guid)}" data-focus="unban:${esc(b.guid)}">Quitar ban</button></td></tr>`).join("");
  const ipRows = data?.ip_bans.map((b) => `<tr><td class="mono">${esc(b.ip)}</td>${remaining(b)}<td>${esc(b.reason || "—")}</td></tr>`).join("");
  put($("#guid-body"), guidRows || empty(5, error ? "Lista por GUID no disponible." : "Sin bans por GUID.", !!error));
  put($("#ip-body"), ipRows || empty(3, error ? "Lista por IP no disponible." : "Sin bans por IP.", !!error));
}
function actionButton(action, label, key, blocked = "") {
  return `<button type="button" class="button small danger" data-action="${action}" data-id="${esc(key)}" data-focus="${esc(action + ":" + key)}"${blocked ? ' disabled title="' + esc(blocked) + '"' : ""}>${esc(label)}</button>`;
}
function rconGate(steam) {
  if (!steam) return "Steam64 desconocido";
  if (!state.data?.health.rcon.ok) return "RCon sin conexión confirmada";
  return "";
}
const channelOff = "Canal de admin inactivo. Activa m_AdminQueueEnabled en config.json del mod.";
function groupDetail(g) {
  const gate = state.data.admin_channel.alive ? "" : channelOff;
  const members = g.members.map((m) => {
    const leader = m.steam64 === g.leader_uid;
    return `<li><span class="member-name">${esc(m.name || "Sin nombre")}</span> ${connection(onlineOf(m))}
      <span class="secondary mono">${esc(m.steam64 || "Steam64 desconocido")}</span>
      <span class="secondary">${leader ? "Líder" : "Miembro"} · Alta: ${esc(whenJoined(m.join_uptime_ms))}</span>
      <div class="actions">${actionButton("ban", "Banear", m.steam64, rconGate(m.steam64))}
      ${actionButton("remove", "Sacar del grupo", m.steam64, gate || (!m.steam64 && "Steam64 desconocido"))}</div></li>`;
  }).join("");
  return `<h2 id="detail-title">${esc(g.name)}</h2><p class="secondary mono">${esc(g.id)}</p>` +
    facts([["Líder", g.leader_name || g.leader_uid], ["Miembros", g.member_count], ["En línea", state.data.health.rcon.ok ? g.members_online : "Sin confirmar"],
      ["Nivel", g.tier], ["Desplegables", g.deployed_count + " / " + (g.deploy_limit ?? "—")], ["Parcelas", g.garden_plot_count],
      ["Vehículos protegidos", g.vehicles], ["Bandera (X, altura, Z)", position(g.flag_position), true]]) +
    `<h3>Miembros del grupo</h3><ul class="member-list">${members || '<li class="muted">Sin miembros.</li>'}</ul>
      <h3>Administración del grupo</h3><div class="actions">${actionButton("dissolve", "Disolver grupo", g.id, gate)}</div>
      ${gate ? '<p class="secondary">' + esc(gate) + "</p>" : ""}`;
}
function playerDetail(p, mapped) {
  const full = !!p;
  const player = p || mapped;
  const steam = player.steam64;
  const online = full ? onlineOf(p) : mapped.online;
  const rcon = rconGate(steam);
  const resetMode = state.data?.health.reset_mode;
  const needsOffline = online === true ? "El jugador debe estar desconectado" : "";
  const evt = p?.last_event;
  const resetGate = rcon || (resetMode === "pending" && "Pendiente de verificación") || needsOffline ||
    (!p?.in_players_db && "Se requiere un personaje en players.db") ||
    (evt?.kind !== "disconnected" && "Se requiere una última desconexión confirmada en el ADM");
  const eventKind = evt?.kind || mapped?.event;
  const fields = [
    ["Steam64", steam || "Desconocido", true], ["UID de DayZ", player.uid || "Desconocido", true],
    ["Personaje", p?.alive == null ? "Sin datos en players.db" : p.alive ? "Vivo" : "Muerto o nuevo sin guardar"],
    ["Grupo", p?.group_name || mapped?.group_id || "—"], ["Rol", roleNames[p?.role]], ["Alta en el grupo", whenJoined(p?.join_uptime_ms)],
    ["Último evento ADM", eventKind ? (eventNames[eventKind] || eventKind) + (evt?.at ? " · " + dateTime(evt.at) : "") : "—"],
    ["Posición ADM (X, Z, altura)", position(evt?.position), true],
  ];
  if (evt?.text && !["connected", "disconnected", "connecting"].includes(evt.kind)) fields.push(["Detalle del evento", evt.text]);
  if (mapped) fields.push(["Última posición del mapa", `X ${Math.round(mapped.x)} · Z ${Math.round(mapped.z)} · hace ${age(mapped.age_seconds)}`, true]);
  const kickGate = rcon || (!online && "Se requiere un jugador en línea");
  return `${facts(fields)}
    <h3>Acciones del jugador</h3><div class="actions">${actionButton("ban", "Banear", steam, rcon)}
    ${actionButton("kick", "Echar del servidor", steam, kickGate)}
    ${actionButton("reset", "Resetear personaje", steam, resetGate)}</div>
    ${rcon || resetGate ? '<p class="secondary">' + esc(rcon || "Reset de personaje · " + resetGate) + ".</p>" : ""}`;
}
function renderDetail() {
  const selected = state.selected;
  if (!selected) return;
  const { kind, id } = selected;
  $("#detail-kind").textContent = kind === "group" ? "Ficha de grupo" : "Ficha de jugador";
  let html, player;
  if (kind === "group") {
    const g = state.data?.groups.find((item) => item.id === id);
    if (g) html = groupDetail(g);
    else if (!state.data) {
      const flag = state.map?.flags.find((item) => item.group_id === id);
      if (flag) html = `<h2 id="detail-title">${esc(flag.name)}</h2>` + facts([["Nivel", flag.tier], ["Miembros", flag.members], ["Bandera", `X ${Math.round(flag.x)} · Z ${Math.round(flag.z)}`]]) + '<p class="secondary">Ficha completa pendiente del estado del servidor.</p>';
    }
  } else {
    const p = state.data?.players.find((item) => playerKey(item) === id);
    const mapped = state.map?.players.find((item) => item.uid === id);
    player = p || mapped;
    if (player) {
      html = `<h2 id="detail-title">${esc(p?.name || mapped?.name || "Sin nombre")}</h2>${connection(p ? onlineOf(p) : mapped.online)}`;
      put($("#player-summary"), playerDetail(p, mapped));
    }
  }
  if (!player && selected.inventory && state.error) {
    updateInventoryControls(selected.inventory);
    return;
  }
  put($("#detail-overview"), html || '<h2 id="detail-title">Ficha no disponible</h2><p class="secondary">La entidad ya no figura en los datos actuales.</p>');
  $("#player-sections").hidden = !player;
  if (!player) {
    selected.inventory = null;
    $("#detail").classList.remove("inventory-open");
    return;
  }
  if (!selected.inventory || selected.inventory.steam !== player.steam64) {
    selected.inventory = { steam: player.steam64, name: player.name || player.steam64, pending: false, message: "" };
    $("#inventory-layout").hidden = true;
    $("#inventory-truncated").hidden = true;
    for (const id of ["#inventory-tree", "#inventory-object", "#inventory-cargo", "#inventory-pending-list", "#inventory-order-results"]) put($(id), "");
    $("#inventory-orders-summary").textContent = "";
    $("#inventory-orders-jump").hidden = true;
    notice($("#inventory-orders-error"), "");
    switchPlayerTab($("#player-tab-summary"));
  }
  updateInventoryControls(selected.inventory);
}
function openDetail(kind, id, opener) {
  state.selected = { kind, id };
  renderDetail();
  showDialog($("#detail"), opener);
}

function renderIncidentDetail(item, problem = "") {
  inbox.detail = item;
  const entity = incidentEntity(item);
  const closed = item.state === "closed";
  const focused = document.activeElement;
  $("#incident-reference").textContent = "Incidencia #" + item.id;
  put($("#incident-badges"), incidentSeverity(item.severity) + " " + badge(incidentStates[item.state] || item.state));
  $("#incident-title").textContent = incidentRules[item.rule] || item.rule;
  $("#incident-description").textContent = item.title;
  const summary = [[entity.type, entity.name]];
  if (entity.id && entity.name !== entity.id) summary.push([item.entity.kind === "player" ? "Steam64" : "ID de grupo", entity.id, true]);
  summary.push(["Primera vez", incidentDate(item.opened_iso)], ["Última vez", incidentDate(item.updated_iso)]);
  put($("#incident-facts"), facts(summary));
  const profile = $("#incident-profile");
  profile.hidden = !entity.key;
  profile.textContent = "Abrir ficha de " + entity.type.toLowerCase();
  notice($("#incident-profile-note"), entity.id && !entity.key ? (state.data ? "La entidad ya no figura en el directorio." : "Directorio sin actualizar.") : "");
  put($("#incident-evidence"), incidentEvidence(item));
  $("#incident-raw").textContent = JSON.stringify(item.evidence, null, 2);
  $("#incident-resolution").hidden = !closed;
  if (closed) put($("#incident-closure"), facts([
    ["Quién la cerró", item.closed_by === "system" ? "Se resolvió sola" : item.closed_by || "Sin identificar"],
    ["Fecha de cierre", incidentDate(item.closed_iso)], ["Nota", item.note || "Sin nota registrada"],
  ]));
  notice($("#incident-message"), problem || (closed ? "" : inbox.actionError));
  $("#incident-actions").hidden = closed;
  $("#incident-seen").hidden = item.state !== "open";
  $("#incident-seen").disabled = !!problem;
  $("#incident-seen").setAttribute("aria-busy", String(inbox.marking.has(item.id)));
  $("#incident-close").disabled = !!problem || inbox.marking.has(item.id);
  if (focused === $("#incident-seen") && item.state === "seen" && !$("#incident-close").disabled) $("#incident-close").focus();
  if (closed && $("#incident-actions").contains(focused)) $("#incident-dismiss").focus();
  if (closed && action?.incidentId === item.id && !sending && $("#action-dialog").open && !$("#action-submit").hidden) {
    $("#action-dialog").opener = $("#incident-dismiss");
    receipt(action, item.closed_by === "system" ? "La incidencia se resolvió sola mientras estaba abierto el diálogo." : "La incidencia ya se ha cerrado.", "warn");
  }
}
async function syncIncidentDetail(sequence) {
  const selected = inbox.detail;
  if (!selected) return;
  const row = inbox.rows.find((item) => item.id === selected.id);
  if (row || selected.state === "closed") {
    renderIncidentDetail(row || selected);
    return;
  }
  // Puede haber pasado al historial entre dos sondeos de la bandeja.
  try {
    const data = await request(incidentsPath("all", selected.severity, 1000));
    if (sequence !== viewRequests.incidents || inbox.detail !== selected) return;
    const current = data.incidents.find((item) => item.id === selected.id);
    renderIncidentDetail(current || selected, current ? "" : "La incidencia ya no figura entre los resultados recientes.");
  } catch (error) {
    if (sequence === viewRequests.incidents && inbox.detail === selected) renderIncidentDetail(selected, "Detalle sin actualizar. " + error.message);
  }
}
function openIncident(row) {
  const item = inbox.rows.find((entry) => entry.id === Number(row.dataset.incident));
  if (!item) return;
  inbox.actionError = "";
  $(".incident-raw").open = false;
  renderIncidentDetail(item);
  showDialog($("#incident-detail"), row.querySelector("button"));
  $("#incident-detail").scrollTop = 0;
}
function applyIncidentResult(item) {
  // Una lectura iniciada antes del POST ya no representa el estado confirmado.
  viewRequests.incidents++;
  if (inbox.rows.some((row) => row.id === item.id)) {
    const filter = incidentFilter();
    const belongs = filter === "open" ? item.state !== "closed" : filter === item.state;
    const updated = belongs ? inbox.rows.map((row) => row.id === item.id ? item : row) : inbox.rows.filter((row) => row.id !== item.id);
    renderIncidentRows(updated);
  }
  if (inbox.detail?.id === item.id) renderIncidentDetail(item);
}
async function markIncidentSeen() {
  const item = inbox.detail;
  if (!item || item.state !== "open" || inbox.marking.has(item.id)) return;
  inbox.marking.add(item.id);
  inbox.actionError = "";
  renderIncidentDetail(item);
  let updated, errorMessage;
  try {
    const data = await request("/api/incidents/" + item.id + "/seen", {});
    updated = data.incident;
  } catch (error) { errorMessage = error.message; }
  inbox.marking.delete(item.id);
  if (updated) {
    applyIncidentResult(updated);
    toast("Incidencia marcada como vista.");
  } else {
    if (inbox.detail?.id === item.id) {
      inbox.actionError = errorMessage;
      renderIncidentDetail(inbox.detail);
    }
    toast(errorMessage, true);
  }
  refresh();
}
function closeIncident(opener) {
  const item = inbox.detail;
  if (!item || item.state === "closed") return;
  openAction({
    incidentId: item.id, title: "Cerrar incidencia", description: `#${item.id} · ${item.title}`, submit: "Confirmar cierre",
    fields: '<label class="field">Nota de cierre<textarea name="note" required rows="3" aria-describedby="incident-note-help" placeholder="Indica cómo se resolvió"></textarea><small id="incident-note-help">Obligatoria · <span id="incident-note-count">0</span> / 500 caracteres</small></label>',
    validate: (form, values) => {
      const note = values.get("note").trim();
      if (!note) return invalid(form.elements.note, "Escribe una nota de cierre.");
      return [...note].length <= 500 || invalid(form.elements.note, "La nota admite hasta 500 caracteres.");
    },
    run: async (values) => {
      const data = await request("/api/incidents/" + item.id + "/close", { note: values.get("note").trim() });
      applyIncidentResult(data.incident);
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
function inventorySlot(item) {
  const slot = item.slot || item.path?.at(-1)?.slot;
  if (!slot) return "Ranura sin especificar";
  const key = slot.toLowerCase();
  return Object.hasOwn(inventorySlots, key) ? inventorySlots[key] : slot;
}
function switchPlayerTab(tab) {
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
function inventoryGate(view, verb) {
  const channel = state.data?.admin_channel;
  if (!view.steam) return "Se necesita el Steam64 del jugador para consultar su inventario.";
  if (!channel) return "Aún no se conoce el estado del canal del mod.";
  if (!channel.alive) return inventoryChannelDown;
  if (channel.actions?.includes(verb)) return "";
  return verb === "inventory_snapshot" ? inventoryUnsupported : `Esta versión del mod no permite ${inventoryVerbs[verb]}.`;
}
function updateInventoryControls(view) {
  const gate = inventoryGate(view, "inventory_snapshot");
  const addGate = inventoryGate(view, "inventory_add"), removeGate = inventoryGate(view, "inventory_remove");
  const busy = view.pending || !!view.editing;
  const button = $("#inventory-load");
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
  $("#inventory-orders").hidden = !view.steam;
  if (!view.photo) {
    const caption = view.pending ? "La respuesta puede tardar unos segundos." : view.message ? "Sin foto disponible" : "Sin consultar";
    put($("#inventory-origin"), `<span class="meta">${caption}</span>`);
  }
  const channelNotice = gate || (addGate && removeGate ? "Esta versión del mod solo permite consultar el inventario." : addGate || removeGate);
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
    if (photo.result === "ok" && photo.data) renderInventoryPhoto(view, photo);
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
  return badge(source, offline || stale ? "warn" : "good") + ` <span aria-hidden="true">·</span> <span>${stale ? "Última foto: " : ""}${when}</span>`;
}
function markInventoryStale(view) {
  if (view.photo) put($("#inventory-origin"), inventoryOrigin(view.photo, true));
}
function inventoryHealth(item) {
  return item.health01 == null ? null : number.format(item.health01 * 100) + " %";
}
function inventoryQuantity(item) {
  if (item.quantity_max != null) return (item.quantity ?? "—") + "/" + item.quantity_max;
  return item.quantity == null ? null : String(item.quantity);
}
function cargoPosition(place) { return `Fila ${place.row + 1}, col. ${place.col + 1}`; }
function renderInventoryPhoto(view, photo) {
  const { hands, attachments, truncated } = photo.data;
  const previous = view.entries?.[view.index]?.item;
  const sameSource = view.photo?.source === photo.source;
  view.photo = photo;
  view.message = "";
  view.error = false;
  view.entries = [];
  function branch(item, slot, parent = null, place = null, cargoNumber = null) {
    const index = view.entries.length;
    view.entries.push({ item, slot, parent, place, cargoNumber });
    const location = place ? "Carga · " + cargoPosition(place) : parent !== null ? "Adjunto · " + slot : slot;
    const health = inventoryHealth(item), quantity = inventoryQuantity(item);
    const metrics = [health && "Salud " + health, quantity && "Cantidad " + quantity].filter(Boolean).join(" · ");
    const children = (item.attachments || []).map((child) => branch(child, inventorySlot(child), index))
      .concat((item.cargo?.items || []).map((cell, n) => branch(cell.item, "Carga", index, cell, n + 1)));
    const reference = place ? `<span class="inventory-ref"><span class="sr-only">Objeto </span>${cargoNumber}</span> ` : "";
    const hideSlot = parent === null && item === hands;
    return `<li><button type="button" class="inventory-item" data-inventory-item="${index}" aria-pressed="false">
      <span class="${hideSlot ? "sr-only" : "inventory-location"}">${reference}${esc(location)}</span><strong>${esc(item.type)}</strong>
      ${metrics ? '<span class="inventory-metrics">' + esc(metrics) + "</span>" : ""}</button>
      ${children.length ? '<ul>' + children.join("") + "</ul>" : ""}</li>`;
  }
  const handsList = hands ? branch(hands, "Manos") : "";
  const equipment = attachments.map((item) => branch(item, inventorySlot(item))).join("");
  function section(title, rows, emptyLabel) {
    return `<section><h3>${title}</h3>${rows ? "<ul>" + rows + "</ul>" : '<p class="meta">' + emptyLabel + "</p>"}</section>`;
  }
  put($("#inventory-tree"), section("Manos", handsList, "Manos vacías.") + section("Equipo", equipment, "Sin equipo en las ranuras."));
  put($("#inventory-origin"), inventoryOrigin(photo));
  $("#inventory-truncated").hidden = !truncated;
  $("#inventory-inspector").hidden = !view.entries.length;
  $("#inventory-layout").hidden = false;
  const key = photo.source === "disconnect" ? "path" : "net";
  const selected = sameSource && previous?.[key] ? view.entries.findIndex(({ item }) =>
    item.type === previous.type && JSON.stringify(item[key]) === JSON.stringify(previous[key])) : -1;
  view.index = Math.max(0, selected);
  if (view.entries.length) selectInventoryItem(view.index);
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
function selectInventoryItem(index, opener) {
  const view = state.selected?.inventory, entry = view?.entries?.[index];
  if (!entry) return;
  view.index = index;
  const { item, slot, parent, place } = entry;
  const fields = [["Ranura", slot], ["Salud", inventoryHealth(item)], ["Cantidad", inventoryQuantity(item)], ["Net", item.net.join(", "), true]];
  if (parent !== null) fields.push(["Contenedor", view.entries[parent].item.type, true]);
  if (place) fields.push(["Posición", `${cargoPosition(place)} · ${place.w} × ${place.h}`]);
  put($("#inventory-object"), `<h4 class="inventory-class"><span class="sr-only">Clase </span>${esc(item.type)}</h4>${facts(fields)}`);
  renderInventoryCargo(view, item.cargo ? index : place ? parent : null);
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
function inventoryEditFailure(error, verb) {
  if (error.status === 503) return inventoryChannelDown;
  if (error.status === 409) return `Esta versión del mod no permite ${inventoryVerbs[verb]}. Actualiza el mod.`;
  if (error.status === 400) return "El panel rechazó los datos de la orden (400). " + error.message;
  if (error.status === 404 && verb === "inventory_cancel") return "La orden ya no está pendiente. Consulta su resultado en la ficha.";
  if (error.status === 502) return "El mod devolvió una foto no válida. Vuelve a consultar el inventario antes de repetir la orden.";
  return error.result ? inventoryResult(error.result, error.message).message : error.message;
}
function renderInventoryOrders(view) {
  if (!view?.steam || state.selected?.inventory !== view) return;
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
  notice($("#inventory-orders-error"), orders.error || (pending && !inventoryGate(view, "inventory_snapshot") ? cancelGate : ""));
  const focused = document.activeElement?.closest("[data-inventory-cancel]");
  const body = rows.map((row) => {
    const disabled = row.cancelling || cancelGate;
    const label = row.cancelling ? "Cancelación solicitada" : "Cancelar";
    const control = row.checking ? '<span class="meta">Comprobando resultado…</span>' :
      `<button type="button" class="button small" aria-haspopup="dialog" data-inventory-cancel="${esc(row.id)}" data-focus="cancel-${esc(row.id)}"
        aria-label="${esc(label + ' · ' + inventoryActionNames[row.action] + ' ' + row.type)}"${disabled ? " disabled" : ""}>${label}</button>`;
    return `<tr><td>${timeTag(row.created_iso)}</td><td>${esc(inventoryActionNames[row.action])}</td><td class="mono">${esc(row.type)}</td><td>${control}</td></tr>`;
  }).join("");
  put($("#inventory-pending-list"), body ? `<div class="table-wrap"><table aria-label="Órdenes pendientes del jugador">
    <thead><tr><th>Fecha y hora</th><th>Acción</th><th>Objeto</th><th><span class="sr-only">Gestión de la orden</span></th></tr></thead><tbody>${body}</tbody></table></div>` : "");
  const results = orders.results.map((row) =>
    `<li><strong>${esc(inventoryActionNames[row.action])} <span class="mono">${esc(row.type)}</span></strong>
     <span class="order-outcome ${row.tone}">${esc(row.message)}</span></li>`).join("");
  put($("#inventory-order-results"), results ? `<h4>Resultados recientes</h4><ul>${results}</ul>` : "");
  if (focused && document.activeElement === document.body) $("#inventory-orders-title").focus();
}
async function refreshInventoryOrders() {
  const view = state.selected?.inventory;
  if (!view?.steam || $("#player-inventory").hidden) return;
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
      // Solo después de que /pending confirme el cierre. El sondeo del servidor conserva así la foto de auditoría.
      row.checking = true;
      try {
        const order = await request("/api/orders/" + encodeURIComponent(id));
        if (version !== orders.version) return;
        if (!["ok", "error", "cancelled"].includes(order.status)) continue;
        const result = inventoryResult(order.result, order.detail);
        orders.pending.delete(id);
        orders.results.unshift({ ...row, ...result });
        if (state.selected?.inventory === view && (result.consult || order.result === "ok")) markInventoryStale(view);
        if (action?.queueId === id && action.view.steam === view.steam) receipt(action, result.message, result.tone, result.consult);
      } catch {
        if (version !== orders.version) return;
        orders.error = "No se pudo leer un resultado. Se volverá a consultar en la próxima actualización.";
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
    const response = await request(playerPath(view.steam, "inventory/" + verb.slice("inventory_".length)), { ...payload, confirm: true });
    if (response.result === "queued") {
      const orders = playerOrders(view.steam);
      spec.queueId = response.order_id;
      const closed = orders.results.find((row) => row.id === spec.queueId);
      if (closed) return closed;
      orders.version++;
      if (!orders.pending.has(spec.queueId)) orders.pending.set(spec.queueId, { id: spec.queueId, action: verb, type: payload.type });
      renderInventoryOrders(view);
      return { message: "Se aplicará cuando el jugador vuelva a conectarse.", tone: "warn" };
    }
    const result = inventoryResult(response.result, response.detail);
    if (response.result === "ok") {
      if (!response.data) throw new Error("Falta la foto actualizada. Vuelve a consultar el inventario.");
      if (state.selected?.inventory === view) renderInventoryPhoto(view, response);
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
    } catch {
      if (input.isConnected && sequence === version) hint.textContent = "No se pudo cargar el catálogo. Puedes escribir la clase exacta.";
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
function openAction(spec, opener) {
  if (sending) { toast("Hay una orden en curso."); return; }
  action = spec;
  $("#action-dialog").classList.toggle("inventory-action", !!spec.verb);
  $("#action-title").textContent = spec.title;
  $("#action-description").textContent = spec.description;
  $("#action-fields").innerHTML = spec.fields || "";
  $("#action-fields").hidden = false;
  $("#action-cancel").textContent = spec.dismiss || "Cancelar";
  $("#action-consult").hidden = true;
  const submit = $("#action-submit");
  submit.className = "button " + (spec.verb === "inventory_add" ? "accent" : "danger-primary");
  submit.textContent = spec.submit;
  submit.hidden = false;
  submit.disabled = false;
  notice($("#action-status"), "");
  showDialog($("#action-dialog"), opener);
  ($("#action-fields").querySelector("input:not(:disabled), textarea") || $("#action-cancel")).focus();
}
function receipt(spec, message, tone, consult = false) {
  if (action !== spec || !$("#action-dialog").open) { toast(message, tone === "error"); return; }
  const status = $("#action-status");
  status.className = "notice " + tone;
  notice(status, message);
  $("#action-fields").hidden = true;
  $("#action-submit").hidden = true;
  $("#action-consult").hidden = !consult || !!inventoryGate(spec.view, "inventory_snapshot");
  if (spec.verb === "inventory_cancel") $("#action-dialog").opener = $("#inventory-orders-title");
  if (spec.verb === "inventory_remove") $("#action-dialog").opener = $("#inventory-load");
  $("#action-cancel").textContent = "Cerrar";
  $("#action-cancel").focus();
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
  notice($("#action-status"), "Enviando la orden…");
  try {
    const result = await spec.run(values);
    receipt(spec, result.message, result.tone || (result.order ? "" : "success"), result.consult);
    if (result.order) watchOrder(spec, result.order);
  } catch (error) {
    if (spec.incidentId && spec === action && $("#action-dialog").open && ![404, 409].includes(error.status)) {
      $("#action-status").className = "notice error";
      notice($("#action-status"), error.message);
      form.elements.note.disabled = false;
      $("#action-submit").disabled = false;
      form.elements.note.focus();
    } else {
      receipt(spec, spec.verb ? inventoryEditFailure(error, spec.verb) : error.message, "error");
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
function banPlayer(target, opener) {
  const presets = [["60", "1 h"], ["1440", "1 día"], ["10080", "7 días"], ["43200", "30 días"], ["0", "Permanente"], ["custom", "A medida"]];
  const durationFields = '<fieldset class="presets"><legend>Duración</legend>' + presets.map(([value, name], i) =>
    `<label class="preset"><input class="sr-only" type="radio" name="duration" value="${value}"${i === 0 ? " checked" : ""}><span>${name}</span></label>`).join("") + "</fieldset>" +
    '<label id="custom-duration" class="field" hidden>Minutos<input type="number" name="minutes" min="0" max="5256000" step="1" inputmode="numeric" required disabled><small>De 0 a 5 256 000 minutos. Cero indica un ban permanente.</small></label>';
  openAction({
    title: "Banear jugador", description: `${target.name || "Sin nombre"} · Steam64 ${target.steam64}`, submit: "Aplicar ban",
    fields: '<p class="guid-note">El GUID de BattlEye es calculado a partir del Steam64. Comprueba la identidad antes de aplicar el ban.</p>' + durationFields + reasonField(120),
    validate: validateReason,
    run: async (values) => {
      const minutes = Number(values.get("duration") === "custom" ? values.get("minutes") : values.get("duration"));
      const data = await request(playerPath(target.steam64, "ban"), { minutes, reason: cleanReason(values) });
      return { message: `Ban confirmado · ${data.mode === "online" ? "Jugador en línea (online)" : "Jugador desconectado (offline)"}. Duración: ${duration(data.minutes || null)}. GUID: ${data.guid}.` };
    },
  }, opener);
}
function playerPath(steam, verb) { return "/api/players/" + encodeURIComponent(steam) + "/" + verb; }
function kickPlayer(target, opener) {
  openAction({
    title: "Echar del servidor", description: `Se expulsará a ${target.name || target.steam64} de la sesión actual.`, submit: "Echar jugador",
    fields: reasonField(80, "Expulsado por un administrador"), validate: validateReason,
    run: async (v) => {
      const data = await request(playerPath(target.steam64, "kick"), { reason: cleanReason(v) });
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
    title: "Quitar ban", description: `Se retirará el ban de ${ban.name ? ban.name + " · " : ""}${guid}. El jugador podrá volver a entrar.`,
    submit: "Quitar ban", run: async () => {
      await request("/api/bans/guid/" + encodeURIComponent(guid) + "/remove", {});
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
  const labels = { ok: "Orden aplicada", error: "La orden falló", cancelled: "Orden cancelada antes de aplicarse", unknown: "Resultado sin confirmar. Comprueba la lista de grupos" };
  try {
    for (let i = 0; i < 60; i++) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      const data = await request("/api/orders/" + encodeURIComponent(id));
      if (data.status === "pending") continue;
      receipt(spec, spec.title + " · " + (labels[data.status] || data.status) + (data.detail ? ". " + data.detail : ""), data.status === "ok" ? "success" : "error");
      refresh();
      return;
    }
    receipt(spec, "Resultado pendiente de confirmación. Consulta el registro de auditoría.", "");
  } catch (error) { receipt(spec, "No se pudo consultar la orden. " + error.message, "error"); }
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
  const target = member || state.data?.players.find((p) => p.steam64 === id) || state.map?.players.find((p) => p.steam64 === id);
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
const clamp = (n, min, max) => Math.min(max, Math.max(min, n));
function tierColor(tier) {
  const palette = ["#f1bc72", "#8ccdea", "#c5a5ed", "#f29d9a", "#b8d487", "#f1abcb"];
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
    "Para añadir el fondo, configura [map].image en panel.toml o abre el panel con el cliente portable y DayZ instalado." : "";
  notice($("#map-image-note"), note);
}
async function readBitmap(path) {
  const response = await fetch(path, { credentials: "same-origin", mode: "same-origin", cache: path.startsWith("/__client/") ? "no-store" : "default" });
  if (response.status === 401 && path === "/api/map/image") location.assign("/login");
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
      const result = await readBitmap("/api/map/image");
      if (result.bitmap) { useBitmap(result.bitmap, "server", version); return; }
    } catch { /* El cliente portable es el siguiente origen. */ }
  }
  await portableImage(version);
}
function drawGrid(ctx, view) {
  const { w, h, left, top, scale } = view;
  const size = camera.size, side = size * scale;
  ctx.fillStyle = "#1e3033";
  ctx.fillRect(left, top, side, side);
  if (background.bitmap) ctx.drawImage(background.bitmap, left, top, side, side);
  ctx.strokeStyle = "#65797b";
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
  ctx.font = "11px Consolas, monospace";
  const label = (value, x, y) => {
    ctx.strokeStyle = "#172326"; ctx.lineWidth = 3;
    ctx.strokeText(value, x, y);
    ctx.fillStyle = "#cedbd8"; ctx.fillText(value, x, y);
  };
  function ticks(low, high, draw) {
    const first = Math.max(0, Math.ceil(low / step)), last = Math.floor(Math.min(size, high) / step);
    for (let i = first; i <= last; i++) draw(i * step, i % labelsEvery === 0);
  }
  function line(x1, y1, x2, y2, major) {
    ctx.beginPath();
    ctx.strokeStyle = background.bitmap ? (major ? "rgba(227,242,241,.34)" : "rgba(227,242,241,.16)") : (major ? "#455d60" : "#334b4e");
    ctx.lineWidth = 1; ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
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
    node.style.opacity = node.layer === "offline" ? String(.58 + .42 * Math.exp(-item.age_seconds / 86400)) : "1";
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
  state.map = data;
  mapError = error ? "No se pudo cargar el mapa. " + error.message : "";
  $("#world-size").textContent = data ? "Mundo de " + number.format(data.world_size / 1000) + " km por lado" : "";
  if (data) {
    if (camera.size !== data.world_size) { camera.size = data.world_size; fitMap(); }
    syncMarkers(data);
    if (state.tab === "map") prepareImage(data.has_image, retryImage);
  } else {
    syncMarkers({ flags: [], players: [] });
  }
  renderImageStatus();
  renderTierLayers();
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
  if (state.map) {
    const view = mapView();
    drawGrid(ctx, view);
    for (const node of markers.values()) {
      const item = node.item;
      const visible = layers[node.layer] && (node.layer !== "flags" || !hiddenTiers.has(item.tier));
      if (visible) enabled++;
      const pt = project(view, item.x, item.z);
      node.hidden = !visible || pt.x < 0 || pt.x > view.w || pt.y < 0 || pt.y > view.h;
      if (!node.hidden) { node.style.left = pt.x + "px"; node.style.top = pt.y + "px"; }
    }
  }
  const status = mapError || (!state.map ? "Cargando posiciones…" : !markers.size ? "Sin posiciones registradas." : !enabled ? "Sin marcadores en las capas visibles." : "");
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
    if (node) openDetail(node.layer === "flags" ? "group" : "player", node.dataset.id, node);
  });
}
const viewRequests = { audit: 0, map: 0, bans: 0, incidents: 0 };
async function loadView(name, retryImage = false) {
  if (!Object.hasOwn(viewRequests, name)) return;
  const sequence = ++viewRequests[name];
  const panel = $("#tab-" + name);
  panel.setAttribute("aria-busy", "true");
  try {
    let path = name === "audit" ? "/api/audit?limit=200" : "/api/" + name;
    if (name === "incidents") path = incidentsPath(incidentFilter(), $("#incident-severity").value);
    const data = await request(path);
    if (sequence !== viewRequests[name]) return;
    if (name === "audit") renderAudit(data.entries);
    if (name === "bans") renderBans(data);
    if (name === "map") updateMap(data, null, retryImage);
    if (name === "incidents") {
      renderIncidentRows(data.incidents);
      renderIncidentSources(data);
      await syncIncidentDetail(sequence);
    }
  } catch (error) {
    if (sequence !== viewRequests[name]) return;
    if (name === "audit") put($("#audit-body"), empty(6, "No se pudo cargar la auditoría. " + error.message, true));
    if (name === "bans") renderBans(null, error);
    if (name === "map") updateMap(null, error, false);
    if (name === "incidents") {
      inbox.rows = [];
      put($("#incidents-body"), empty(7, "No se pudo cargar la bandeja. " + error.message, true));
      put($("#incidents-list-note"), "Bandeja sin actualizar");
      $("#incidents-evaluated").textContent = "";
      $("#incident-sources-status").textContent = "Sin actualizar";
      put($("#incident-sources-body"), '<p class="meta">No se pudo consultar el estado de las reglas y la ingesta.</p>');
      if (inbox.detail) renderIncidentDetail(inbox.detail, "Detalle sin actualizar. " + error.message);
    }
  } finally {
    if (sequence === viewRequests[name]) panel.removeAttribute("aria-busy");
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
      try {
        state.data = await request("/api/state");
        state.error = "";
      } catch (error) { state.data = null; state.error = error.message; }
      notice($("#state-error"), state.error ? "No se pudo actualizar el estado del servidor. " + state.error : "");
      renderHealth(); renderIncidentCounts(); renderPlayers(); renderGroups(); renderDetail();
      await refreshInventoryOrders();
      await loadView(state.tab, retryMissingImage);
    } while (refreshAgain);
  } finally {
    refreshing = false;
    $("#refresh").removeAttribute("aria-busy");
  }
}
function switchTab(name) {
  state.tab = name;
  renderHealth();
  for (const button of $$(".tab")) {
    const active = button.dataset.tab === name;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    $("#" + button.getAttribute("aria-controls")).hidden = !active;
    if (active) document.title = $("#tab-" + name + " h1").textContent + " · SimpleGroup Panel";
  }
  activeTip = null;
  if (name === "map") scheduleMap();
  loadView(name, true);
}
function bindTabs(tabs, activate) {
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => activate(tab));
    tab.addEventListener("keydown", (event) => {
      let next;
      switch (event.key) {
        case "ArrowUp": case "ArrowLeft": next = (index - 1 + tabs.length) % tabs.length; break;
        case "ArrowDown": case "ArrowRight": next = (index + 1) % tabs.length; break;
        case "Home": next = 0; break;
        case "End": next = tabs.length - 1; break;
        default: return;
      }
      event.preventDefault();
      tabs[next].focus();
      activate(tabs[next]);
    });
  });
}
function setup() {
  $$("[data-icon]").forEach((el) => { el.innerHTML = icon(el.dataset.icon); });
  bindTabs($$(".tab"), (tab) => switchTab(tab.dataset.tab));
  const resetIncidentRows = () => {
    inbox.rows = [];
    put($("#incidents-body"), empty(7, "Cargando incidencias…"));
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
  $("#incidents-body").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-incident]");
    if (row) openIncident(row);
  });
  $("#incident-seen").addEventListener("click", markIncidentSeen);
  $("#incident-close").addEventListener("click", (event) => closeIncident(event.currentTarget));
  $("#incident-profile").addEventListener("click", (event) => {
    if (!inbox.detail) return;
    const entity = incidentEntity(inbox.detail);
    if (entity.key) openDetail(inbox.detail.entity.kind, entity.key, event.currentTarget);
  });
  bindTabs($$("#player-tabs [role=tab]"), switchPlayerTab);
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
    const item = event.target.closest("button[data-inventory-item]");
    if (item) selectInventoryItem(Number(item.dataset.inventoryItem), item);
  });
  const narrow = matchMedia("(max-width: 850px)");
  const orientTabs = () => $(".tabs").setAttribute("aria-orientation", narrow.matches ? "horizontal" : "vertical");
  orientTabs();
  narrow.addEventListener("change", orientTabs);
  $("#search").addEventListener("input", (event) => { state.filter = event.target.value; renderPlayers(); });
  for (const [body, key] of [["#players-body", "player"], ["#groups-body", "group"]]) {
    $(body).addEventListener("click", (event) => {
      const row = event.target.closest("tr[data-" + key + "]");
      if (row) openDetail(key, row.dataset[key], row.querySelector("button"));
    });
  }
  $("#guid-body").addEventListener("click", (event) => {
    const button = event.target.closest("[data-unban]");
    if (button) unban(button.dataset.unban, button);
  });
  $("#detail-body").addEventListener("click", detailAction);
  $("#open-health").addEventListener("click", () => showDialog($("#health-dialog"), $("#open-health")));
  for (const dialog of $$("dialog")) {
    $$("[data-close]", dialog).forEach((b) => b.addEventListener("click", () => dialog.close()));
    dialog.addEventListener("keydown", (event) => {
      if (event.key !== "Tab") return;
      const controls = $$("button:enabled, input:enabled, textarea:enabled, select:enabled, summary", dialog).filter((el) => el.tabIndex >= 0 && el.getClientRects().length);
      const first = controls[0], last = controls.at(-1);
      const boundary = event.shiftKey ? first : last;
      if (boundary && document.activeElement === boundary) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    });
    dialog.addEventListener("close", () => {
      if (dialog.open) return; // Un cierre anterior puede llegar después de reabrir la ficha.
      if (dialog === $("#detail")) state.selected = null;
      if (dialog === $("#incident-detail")) inbox.detail = null;
      if (dialog === $("#action-dialog")) action = null;
      recoverFocus(dialog.opener);
      if (document.activeElement === document.body) {
        const parent = $("dialog[open]");
        const filter = dialog === $("#incident-detail") && $("#incident-states input:checked");
        (parent?.querySelector("[data-close]") || filter || $("#nav-" + state.tab)).focus({ preventScroll: true });
      }
    });
  }
  const form = $("#action-form");
  form.addEventListener("submit", submitAction);
  form.addEventListener("input", (event) => {
    const field = event.target;
    field.setCustomValidity("");
    if (action?.incidentId && field.name === "note") {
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
  $("#refresh").addEventListener("click", () => refresh(true));
  $("#logout").addEventListener("click", async () => {
    try {
      const response = await fetch("/logout", { method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": csrfToken() } });
      if (!response.ok && response.status !== 401) throw new Error();
      location.assign("/login");
    } catch { toast("No se pudo cerrar la sesión. Vuelve a intentarlo.", true); }
  });
  setupMap();
  refresh();
  setInterval(refresh, POLL_MS);
  setInterval(updateInventoryAge, 1000);
}
setup();
