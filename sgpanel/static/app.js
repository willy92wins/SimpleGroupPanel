"use strict";

const POLL_MS = 15000;
const ORDER_POLL_MS = 2000;
const ORDER_MAX_POLLS = 60;
const ADMIN_OFF = "Canal de admin inactivo: activa m_AdminQueueEnabled en config.json del mod";
const ORDER_STATUS = {
  ok: "aplicada",
  error: "falló",
  cancelled: "cancelada: el mod no la cogió, no se aplicó",
  unknown: "sin confirmar: el mod la cogió pero no respondió, compruébalo en la lista de grupos",
};
const state = { data: null, players: new Map(), filter: "", selected: null, group: null, tab: "players" };

const $ = (selector) => document.querySelector(selector);

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function esc(value) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function csrfToken() {
  const match = document.cookie.match(/(?:^|;\s*)sgp_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

async function request(path, options = {}) {
  const headers = Object.assign({ Accept: "application/json" }, options.headers || {});
  if (options.method && options.method !== "GET") headers["X-CSRF-Token"] = csrfToken();
  const response = await fetch(path, Object.assign({ credentials: "same-origin" }, options, { headers }));
  if (response.status === 401) {
    window.location.href = "/login";
    throw new Error("sesión caducada");
  }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || payload.detail || "HTTP " + response.status);
  return payload;
}

function toast(message, kind) {
  const node = $("#toast");
  node.textContent = message;
  node.className = "toast " + (kind || "");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { node.className = "toast hidden"; }, 4500);
}

function fmtUptime(ms) {
  if (!ms && ms !== 0) return "—";
  const total = Math.floor(ms / 1000);
  const d = Math.floor(total / 86400);
  const h = Math.floor((total % 86400) / 3600);
  const m = Math.floor((total % 3600) / 60);
  if (d > 0) return d + "d " + h + "h";
  if (h > 0) return h + "h " + m + "m";
  return m + "m";
}

function fmtPos(position) {
  if (!position || position.length < 3) return "—";
  return position.map((n) => Number(n).toFixed(0)).join(", ");
}

function eventLabel(event) {
  if (!event) return "—";
  const labels = { connected: "conectado", disconnected: "desconectado", connecting: "conectando" };
  const label = labels[event.kind] || event.text || event.kind;
  const when = event.at ? event.at.replace("T", " ") : "";
  return when + " · " + label;
}

function chip(text, kind, title) {
  const span = document.createElement("span");
  span.className = "chip " + (kind || "");
  span.textContent = text;
  if (title) span.title = title;
  return span;
}

function renderHealth(data) {
  const health = data.health;
  const box = $("#health");
  box.innerHTML = "";

  const groups = health.groups;
  const groupText = {
    ok: "groups.json OK",
    backup: "groups.json: usando .bak",
    unreadable: "groups.json ILEGIBLE",
    missing: "groups.json no encontrado",
  }[groups.status] || groups.status;
  box.appendChild(chip(groupText, groups.red ? "bad" : groups.status === "backup" ? "warn" : "ok", groups.error || ""));
  if (groups.corrupt_marker) box.appendChild(chip("groups.json.corrupt presente: el mod no guardará grupos", "bad"));

  box.appendChild(chip(health.rcon.ok ? "RCon conectado (" + health.rcon.players + " online)" : "RCon sin conexión", health.rcon.ok ? "ok" : "bad", health.rcon.error || ""));

  const adm = health.adm;
  function fmtAge(sec) {
    const s = Math.round(sec);
    if (s < 120) return s + " s";
    if (s < 7200) return Math.round(s / 60) + " min";
    if (s < 172800) return Math.round(s / 3600) + " h";
    return Math.round(s / 86400) + " d";
  }
  const admText = adm.status === "ok" && adm.age_seconds !== null
    ? "último .ADM hace " + fmtAge(adm.age_seconds)
    : "sin .ADM legible";
  box.appendChild(chip(admText, adm.status === "ok" ? "ok" : "warn", adm.file || adm.error || ""));

  box.appendChild(chip(health.identities.text, health.identities.ok === false ? "warn" : health.identities.ok ? "ok" : ""));
  box.appendChild(chip(health.players_db.ok ? "players.db OK (" + health.players_db.rows + ")" : "players.db ilegible", health.players_db.ok ? "ok" : "bad", health.players_db.error || ""));
  box.appendChild(chip("reset: " + health.reset_mode, health.reset_mode === "pending" ? "warn" : "ok"));
  box.appendChild(chip("reloj servidor: " + (health.server_time || "").replace("T", " ")));

  const admin = data.admin_channel || { alive: false, reason: "sin datos del canal de admin" };
  const adminAge = admin.age_seconds === null || admin.age_seconds === undefined ? "" : " (latido hace " + Math.round(admin.age_seconds) + " s)";
  box.appendChild(chip(
    admin.alive ? "Canal admin activo" + adminAge : "Canal admin inactivo",
    admin.alive ? "ok" : "warn",
    admin.reason || ""
  ));
}

function visiblePlayers() {
  if (!state.data) return [];
  const needle = state.filter.trim().toLowerCase();
  if (!needle) return state.data.players;
  return state.data.players.filter((player) =>
    [player.name, player.steam64, player.uid, player.group_name].join(" ").toLowerCase().includes(needle));
}

function renderPlayers() {
  const body = $("#players-body");
  const players = visiblePlayers();
  state.players = new Map(players.map((player) => [player.uid || player.steam64, player]));
  if (!players.length) {
    body.innerHTML = '<tr><td colspan="8" class="empty">Sin jugadores que mostrar</td></tr>';
    return;
  }
  body.innerHTML = players.map((player) => {
    const key = player.uid || player.steam64;
    const selected = state.selected === key ? " selected" : "";
    const alive = player.alive === null ? "—" : (player.alive ? "vivo" : '<span class="muted" title="Alive=0: murió o es un personaje nuevo aún sin guardar">muerto / nuevo</span>');
    const role = player.role === "leader" ? '<span class="role-leader">líder</span>' : player.role === "member" ? "miembro" : "—";
    return '<tr class="clickable' + selected + '" data-key="' + esc(key) + '">' +
      "<td>" + (player.name ? esc(player.name) : '<span class="muted">sin nombre</span>') + "</td>" +
      '<td><span class="dot ' + (player.online ? "on" : "off") + '"></span>' + (player.online ? "sí" : "no") + "</td>" +
      '<td class="mono">' + esc(player.steam64 || "—") + "</td>" +
      "<td>" + esc(player.group_name || "—") + "</td>" +
      "<td>" + role + "</td>" +
      "<td>" + alive + "</td>" +
      '<td class="mono">' + esc(eventLabel(player.last_event)) + "</td>" +
      "<td>" + esc(fmtPos(player.last_event && player.last_event.position)) + "</td>" +
      "</tr>";
  }).join("");
}

function renderGroups() {
  const body = $("#groups-body");
  const groups = state.data ? state.data.groups : [];
  if (!groups.length) {
    body.innerHTML = '<tr><td colspan="9" class="empty">Sin grupos legibles</td></tr>';
  } else {
    body.innerHTML = groups.map((group) => {
      const deploy = (group.deploy_limit === null ? "?" : group.deployed_count + "/" + group.deploy_limit);
      const selected = state.group === group.id ? " selected" : "";
      return '<tr class="clickable' + selected + '" data-group="' + esc(group.id) + '">' +
        "<td>" + esc(group.name) + "</td>" +
        "<td>" + esc(group.leader_name || group.leader_uid) + "</td>" +
        "<td>" + group.member_count + "</td>" +
        "<td>" + esc(group.tier) + "</td>" +
        "<td>" + esc(deploy) + "</td>" +
        "<td>" + esc(group.garden_plot_count) + "</td>" +
        "<td>" + esc(group.vehicles) + "</td>" +
        '<td class="mono">' + esc(fmtPos(group.flag_position)) + "</td>" +
        "<td>" + group.members_online + "/" + group.member_count + "</td>" +
        "</tr>";
    }).join("");
  }

  const config = (state.data && state.data.config) || {};
  $("#config-note").textContent = config.note || "";
  const dl = $("#modconfig");
  const labels = {
    m_MaxGroupSize: "Tamaño máximo de grupo",
    m_BuildRadiusMeters: "Radio de construcción (m)",
    m_TerritoryRadiusMeters: "Radio de territorio (m)",
    m_ValidationTickSeconds: "Tick de validación (s)",
    m_InviteDurationSeconds: "Duración de invitación (s)",
    m_MaxGardenPlotsPerFlag: "Parcelas máx. por bandera",
    m_ConfigVersion: "Versión de config",
  };
  const entries = Object.keys(labels).filter((key) => key in config).map((key) =>
    "<div><dt>" + esc(labels[key]) + "</dt><dd>" + esc(config[key]) + "</dd></div>");
  if (Array.isArray(config.m_TierDeployLimits)) {
    entries.push("<div><dt>Límite desplegables por tier</dt><dd>" + esc(config.m_TierDeployLimits.join(" / ")) + "</dd></div>");
  }
  dl.innerHTML = entries.join("");
}

async function loadAudit() {
  const body = $("#audit-body");
  try {
    const data = await request("/api/audit?limit=200");
    if (!data.entries.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty">Sin entradas de auditoría</td></tr>';
      return;
    }
    body.innerHTML = data.entries.map((entry) =>
      "<tr>" +
      '<td class="mono">' + esc(entry.at_iso.replace("T", " ")) + "</td>" +
      "<td>" + esc(entry.action) + "</td>" +
      '<td class="mono">' + esc(entry.actor) + "</td>" +
      '<td class="mono">' + esc(entry.target) + "</td>" +
      "<td>" + esc(entry.result) + "</td>" +
      "<td>" + esc(entry.detail) + "</td>" +
      "</tr>").join("");
  } catch (error) {
    body.innerHTML = '<tr><td colspan="6" class="empty">' + esc(String(error.message || error)) + "</td></tr>";
  }
}

function renderDetail() {
  const panel = $("#detail");
  if (state.group && state.data) {
    const group = state.data.groups.find((item) => item.id === state.group);
    if (group) {
      renderGroupDetail(group);
      panel.className = "detail";
      return;
    }
    state.group = null; // el grupo desapareció (por ejemplo, tras disolverlo)
  }
  renderPlayerDetail(panel);
}

function groupGate() {
  const channel = (state.data && state.data.admin_channel) || { alive: false };
  return { disabled: channel.alive ? "" : " disabled", title: channel.alive ? "" : ADMIN_OFF };
}

function renderGroupDetail(group) {
  const gate = groupGate();
  const memberRows = group.members.map((member) => {
    const leader = (group.leader_uid && member.steam64 === group.leader_uid) ||
      (group.leader_name && member.name === group.leader_name);
    return '<li><span class="member-name">' +
      '<span class="dot ' + (member.online ? "on" : "off") + '" title="' + (member.online ? "online" : "offline") + '"></span>' +
      esc(member.name || "sin nombre") +
      (leader ? ' <span class="role-leader">líder</span>' : "") +
      ' <span class="muted mono">' + esc(member.steam64 || "") + "</span>" +
      (member.join_uptime_ms ? ' <span class="muted">· alta: ' + esc(fmtUptime(member.join_uptime_ms)) + "</span>" : "") +
      "</span>" +
      '<button class="danger small" data-remove="' + esc(member.steam64) + '"' + gate.disabled +
      ' title="' + esc(gate.title) + '">Sacar del grupo</button></li>';
  }).join("");
  $("#detail-body").innerHTML =
    "<h2>" + esc(group.name) + "</h2>" +
    '<p class="muted mono">' + esc(group.id) + "</p>" +
    '<div class="actions">' +
    '<button id="btn-dissolve" class="danger"' + gate.disabled + ' title="' + esc(gate.title) + '">Disolver grupo</button>' +
    "</div>" +
    (gate.title ? '<p class="hint">' + esc(gate.title) + "</p>" : "") +
    "<dl>" +
    "<dt>Líder</dt><dd>" + esc(group.leader_name || group.leader_uid) + "</dd>" +
    "<dt>Miembros</dt><dd>" + group.member_count + " (" + group.members_online + " online)</dd>" +
    "<dt>Tier</dt><dd>" + esc(group.tier) + "</dd>" +
    "<dt>Desplegables</dt><dd>" + group.deployed_count + "/" + (group.deploy_limit === null ? "?" : group.deploy_limit) + "</dd>" +
    "<dt>Parcelas</dt><dd>" + esc(group.garden_plot_count) + "</dd>" +
    "<dt>Vehículos protegidos</dt><dd>" + esc(group.vehicles) + "</dd>" +
    "<dt>Bandera</dt><dd class=\"mono\">" + esc(fmtPos(group.flag_position)) + "</dd>" +
    "</dl>" +
    "<h3>Miembros</h3>" +
    '<ul class="member-list">' + (memberRows || '<li class="muted">Sin miembros</li>') + "</ul>";

  const dissolve = $("#btn-dissolve");
  if (dissolve) dissolve.addEventListener("click", () => dissolveGroup(group));
  document.querySelectorAll("#detail-body button[data-remove]").forEach((button) => {
    button.addEventListener("click", () => {
      const member = group.members.find((item) => item.steam64 === button.dataset.remove);
      if (member) removeMember(group, member);
    });
  });
}

function renderPlayerDetail(panel) {
  const connection = state.data ? state.data.health.reset_mode : "pending";
  if (!state.selected) {
    panel.className = "detail hidden";
    return;
  }
  if (state.players.size === 0) renderPlayers();
  const player = state.players.get(state.selected) ||
    (state.data ? state.data.players.find((item) => (item.uid || item.steam64) === state.selected) : null);
  if (!player) {
    panel.className = "detail hidden";
    return;
  }
  const pending = connection === "pending";
  const kickDisabled = !player.online || !player.steam64;
  const resetDisabled = pending || !player.steam64 || player.online;
  const resetTitle = pending ? "pendiente de verificación" : (!player.steam64 ? "sin Steam64 conocido" : (player.online ? "el jugador debe estar desconectado" : ""));
  $("#detail-body").innerHTML =
    "<h2>" + esc(player.name || "Sin nombre") + "</h2>" +
    '<p class="muted">' + esc(player.group_name || "sin grupo") +
    (player.role === "leader" ? " · líder" : player.role === "member" ? " · miembro" : "") + "</p>" +
    '<div class="actions">' +
    '<button id="btn-kick" class="danger" ' + (kickDisabled ? "disabled" : "") + ">Echar del servidor</button>" +
    '<button id="btn-reset" class="danger" ' + (resetDisabled ? "disabled" : "") + ' title="' + esc(resetTitle) + '">' +
    (pending ? "Resetear personaje (pendiente de verificación)" : "Resetear personaje") + "</button>" +
    "</div>" +
    "<dl>" +
    "<dt>Online</dt><dd>" + (player.online ? "sí" : "no") + "</dd>" +
    "<dt>Steam64</dt><dd class=\"mono\">" + esc(player.steam64 || "desconocido") + "</dd>" +
    "<dt>UID (players.db)</dt><dd class=\"mono\">" + esc(player.uid || "desconocido") + "</dd>" +
    "<dt>Alive</dt><dd>" + (player.alive === null ? "no está en players.db" : (player.alive ? "1 (vivo)" : "0 (muerto o personaje nuevo sin guardar)")) + "</dd>" +
    "<dt>Grupo</dt><dd>" + esc(player.group_name || "—") + "</dd>" +
    "<dt>Alta en grupo</dt><dd>" + esc(player.join_uptime_ms === null || player.join_uptime_ms === undefined ? "—" : "uptime del servidor al unirse: " + fmtUptime(player.join_uptime_ms)) + "</dd>" +
    "<dt>Último evento ADM</dt><dd>" + esc(eventLabel(player.last_event)) + "</dd>" +
    "<dt>Posición</dt><dd class=\"mono\">" + esc(fmtPos(player.last_event && player.last_event.position)) + "</dd>" +
    "</dl>";
  panel.className = "detail";

  const kick = $("#btn-kick");
  if (kick) kick.addEventListener("click", () => kickPlayer(player));
  const reset = $("#btn-reset");
  if (reset) reset.addEventListener("click", () => resetPlayer(player));
}

async function kickPlayer(player) {
  const reason = window.prompt("Motivo del kick (máx. 80 caracteres):", "Expulsado por un administrador");
  if (reason === null) return;
  if (!window.confirm("¿Echar a " + (player.name || player.steam64) + " del servidor ahora?")) return;
  try {
    const data = await request("/api/players/" + encodeURIComponent(player.steam64) + "/kick", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason }),
    });
    toast("Expulsado " + data.kicked + " (slot RCon " + data.slot + ")", "good");
  } catch (error) {
    toast("Kick fallido: " + error.message, "bad");
  }
  refresh();
}

async function resetPlayer(player) {
  if (!window.confirm("Resetear el personaje de " + (player.name || player.steam64) + "?\n\nSe hará backup de players.db antes de tocar nada.")) return;
  try {
    const data = await request("/api/players/" + encodeURIComponent(player.steam64) + "/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: true }),
    });
    toast("Reset " + data.status + " (backup: " + (data.backup || "cola") + ")", "good");
  } catch (error) {
    toast("Reset fallido: " + error.message, "bad");
  }
  refresh();
}

async function watchOrder(orderId, label) {
  for (let attempt = 0; attempt < ORDER_MAX_POLLS; attempt += 1) {
    await sleep(ORDER_POLL_MS);
    let order;
    try {
      order = await request("/api/orders/" + encodeURIComponent(orderId));
    } catch (error) {
      toast("No se pudo consultar la orden: " + error.message, "bad");
      break;
    }
    if (order.status === "pending") continue;
    const detail = order.detail ? " — " + order.detail : "";
    toast(label + ": " + (ORDER_STATUS[order.status] || order.status) + detail, order.status === "ok" ? "good" : "bad");
    break;
  }
  refresh();
}

async function dissolveGroup(group) {
  const typed = window.prompt("Para disolver un grupo, escribe su nombre exacto:\n\n" + group.name, "");
  if (typed === null) return;
  if (typed !== group.name) {
    toast("El nombre no coincide: no se ha disuelto «" + group.name + "»", "bad");
    return;
  }
  if (!window.confirm("¿Disolver «" + group.name + "» (" + group.member_count + " miembros)?\n\nLa bandera se queda en el mundo, abandonada.")) return;
  let order;
  try {
    order = await request("/api/groups/" + encodeURIComponent(group.id) + "/dissolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm_name: typed }),
    });
  } catch (error) {
    toast("No se pudo disolver: " + error.message, "bad");
    return;
  }
  toast("Orden enviada al mod: disolver «" + group.name + "». Esperando resultado…");
  await watchOrder(order.order_id, "Disolver «" + group.name + "»");
}

async function removeMember(group, member) {
  const name = member.name || member.steam64;
  if (!window.confirm("¿Sacar a " + name + " del grupo «" + group.name + "»?\n\nSe aplica como una salida voluntaria; si era el líder, pasa al miembro más antiguo.")) return;
  let order;
  try {
    order = await request(
      "/api/groups/" + encodeURIComponent(group.id) + "/members/" + encodeURIComponent(member.steam64) + "/remove",
      { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }
    );
  } catch (error) {
    toast("No se pudo sacar del grupo: " + error.message, "bad");
    return;
  }
  toast("Orden enviada al mod: sacar a " + name + ". Esperando resultado…");
  await watchOrder(order.order_id, "Sacar a " + name);
}

function render() {
  if (!state.data) return;
  renderHealth(state.data);
  renderPlayers();
  renderGroups();
  renderDetail();
  $("#clock").textContent = (state.data.health.server_time || "").replace("T", " ");
}

async function refresh() {
  try {
    state.data = await request("/api/state");
    render();
    if (state.tab === "audit") loadAudit();
  } catch (error) {
    toast("Error al actualizar: " + error.message, "bad");
  }
}

function switchTab(name) {
  state.tab = name;
  document.querySelectorAll(".tabs .tab").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === name);
  });
  document.querySelectorAll(".panel-tab").forEach((section) => {
    section.classList.toggle("active", section.id === "tab-" + name);
  });
  if (name === "audit") loadAudit();
}

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".tabs .tab").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });
  $("#search").addEventListener("input", (event) => {
    state.filter = event.target.value;
    renderPlayers();
  });
  $("#players-body").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-key]");
    if (!row) return;
    state.selected = row.dataset.key;
    state.group = null;
    renderPlayers();
    renderGroups();
    renderDetail();
  });
  $("#groups-body").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-group]");
    if (!row || !state.data) return;
    state.group = row.dataset.group;
    state.selected = null;
    renderPlayers();
    renderGroups();
    renderDetail();
  });
  $("#detail-close").addEventListener("click", () => {
    state.selected = null;
    state.group = null;
    renderPlayers();
    renderGroups();
    renderDetail();
  });
  $("#refresh").addEventListener("click", () => refresh());
  $("#logout").addEventListener("click", async () => {
    try {
      const response = await fetch("/logout", {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRF-Token": csrfToken() },
        redirect: "manual",
      });
      window.location.href = "/login";
    } catch (error) {
      window.location.href = "/login";
    }
  });
  refresh();
  setInterval(refresh, POLL_MS);
});
