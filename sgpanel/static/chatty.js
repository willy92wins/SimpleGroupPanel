"use strict";
/*
 * Vista «Chatty»: canales de Twitch seguidos, cuentas de Twitch, presentes
 * aproximados, feed de chat/eventos y coincidencias (PLAN-FINAL §4.D, paso 10
 * de PLAN-BASE §13).
 *
 * Vive aparte de app.js y solo consume el contrato `/api/chatty/*` (PLAN-BASE
 * §5 y PLAN-FINAL §4.A/§4.B). Los enganches de app.js usan `window.Chatty?.`,
 * así que si este fichero no carga la pestaña no rompe nada.
 *
 * Lo que se dice siempre y no se maquilla: la lista es de cuentas de Twitch con
 * el chat conectado; quien mira sin iniciar sesión o con el chat cerrado no
 * aparece, y una coincidencia de nick no prueba nada.
 *
 * Html: todo lo que viene del servidor va escapado con `esc` (helper de
 * app.js) y se pinta con `put`, nunca escribiendo html a mano.
 */
(function () {
  const VIEW = "#tab-chatty";

  // PLAN-BASE §4: los `kind` de chatty_events, con su etiqueta en castellano.
  const KINDS = [
    ["message", "Mensaje"],
    ["join", "Entrada"],
    ["part", "Salida"],
    ["sub", "Suscripción"],
    ["resub", "Resuscripción"],
    ["subgift", "Regalo de suscripción"],
    ["raid", "Raid"],
    ["ban", "Ban"],
    ["timeout", "Timeout"],
    ["stream_online", "Directo encendido"],
    ["stream_offline", "Directo apagado"],
    ["viewers", "Muestra de espectadores"],
    ["capture_up", "Captura iniciada"],
    ["capture_down", "Captura caída"],
    ["capture_degraded", "Captura degradada"],
  ];
  const KIND_LABEL = Object.fromEntries(KINDS);

  // PLAN-BASE §2: los cuatro modos de captura y cómo se muestran.
  const MODES = {
    helix: ["Completa (moderador, retraso ~1 min)", "good"],
    irc: ["Parcial (IRC, retraso variable)", "warn"],
    chat_only: ["Solo quien escribe", "warn"],
    down: ["Sin conexión", "bad"],
  };
  const ROLES = { broadcaster: "broadcaster del canal", moderator: "moderadora del canal" };
  const SOURCES = {
    steam_current: "Steam actual",
    steam_past: "Steam pasado",
    dayz: "DayZ",
    cftools: "CFTools",
  };
  const FLOW_TERMINAL = { ok: "ok", expired: "expired", denied: "denied", error: "error" };

  const state = {
    enabled: null,
    capabilities: {},
    maxChannels: 0,
    maxFilterChannels: 50,
    channels: [],
    filters: { present: new Set(), feed: new Set(), matches: new Set() },
    openPicker: null,
    accounts: [],
    missingEnv: [],
    accountError: "",
    present: null,
    presentSeq: 0,
    feed: null,
    feedBusy: false,
    feedSeq: 0,
    period: "60",
    matches: [],
    matchesSeq: 0,
    flow: null,
    flowTimer: 0,
    searchTimer: 0,
    seq: 0,
    bound: false,
  };

  const clock = new Intl.DateTimeFormat("es-ES", { dateStyle: "short", timeStyle: "medium" });
  const stampTitle = new Intl.DateTimeFormat("es-ES", { dateStyle: "full", timeStyle: "medium" });

  // -- utilidades ----------------------------------------------------------

  function node(id) {
    return document.getElementById(id);
  }

  // El servidor da los instantes como epoch en segundos; se acepta ISO también
  // por si el contrato cambia, para no romper la vista por eso.
  function toDate(value) {
    if (value == null || value === "") return null;
    if (typeof value === "number") return new Date(value * 1000);
    const parsed = Date.parse(String(value));
    return Number.isFinite(parsed) ? new Date(parsed) : null;
  }

  function stamp(value) {
    const date = toDate(value);
    if (!date) return "—";
    return `<time class="mono" datetime="${date.toISOString()}" title="${esc(stampTitle.format(date))}">${esc(clock.format(date))}</time>`;
  }

  function count(value) {
    return value == null || !Number.isFinite(Number(value)) ? "—" : number.format(Number(value));
  }

  function percent(value) {
    const number_ = Number(value);
    if (value == null || !Number.isFinite(number_)) return null;
    const ratio = number_ <= 1 ? number_ * 100 : number_;
    return number.format(Math.round(ratio * 10) / 10) + " %";
  }

  function modeBadge(mode) {
    const known = MODES[mode];
    return known ? badge(known[0], known[1]) : badge(mode || "Sin datos");
  }

  function liveBadge(live) {
    if (live === true) return badge("En directo", "good");
    if (live === false) return badge("Sin directo");
    return badge("Directo desconocido", "warn");
  }

  function statusBadge(status) {
    if (status === "ok") return badge("Correcta", "good");
    if (status === "invalid") return badge("Caducada", "bad");
    return badge(status || "—");
  }

  function scoreLabel(match) {
    const score = Number(match?.score);
    if (Number.isFinite(score) && score > 0) {
      return score >= 0.999 ? "idéntico" : "parecido al " + number.format(Math.round(score * 100)) + " %";
    }
    return match?.match_rule === "approx" ? "parecido" : "idéntico";
  }

  function channelById(id) {
    return state.channels.find((channel) => String(channel.id) === String(id)) || null;
  }

  function canManage() {
    return typeof has === "function" && has("chatty.manage");
  }

  // ¿Se puede conectar una cuenta? Lo dice `capabilities.accounts` del
  // contrato (hay Client ID **y** clave Fernet válida), no el HTTP 200 de
  // /accounts: con las credenciales a medias el 200 llega igual y el intento
  // de conectar acaba en 503.
  function accountsAvailable() {
    return state.enabled !== false && Boolean(state.capabilities && state.capabilities.accounts === true);
  }

  function missingEnvText() {
    const missing = Array.isArray(state.missingEnv) ? state.missingEnv.filter(Boolean) : [];
    return missing.length ? missing.join(" y ") : "";
  }

  function allowed() {
    return typeof allowedView === "function" && allowedView("chatty");
  }

  // Mismo patrón que `request` de app.js, pero aceptando las respuestas del
  // contrato que no traen `ok:true` (`{channel}`, `{accounts}`, …).
  async function call(path, method = "GET", body) {
    const options = { credentials: "same-origin", headers: { Accept: "application/json" } };
    if (method !== "GET") {
      options.method = method;
      options.headers["Content-Type"] = "application/json";
      // El token CSRF sale del mismo helper que usa el resto de app.js.
      options.headers["X-CSRF-Token"] = csrfToken();
      if (body !== undefined) options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, options);
    } catch {
      throw new Error("No se pudo contactar con el panel.");
    }
    if (response.status === 401) {
      location.replace("/login#sesion-caducada");
      throw Object.assign(new Error("La sesión ha caducado."), { status: 401 });
    }
    const payload = await response.json().catch(() => null);
    if (!response.ok || (payload && payload.ok === false)) {
      const detail = payload?.error || payload?.detail;
      const error = new Error(
        response.status === 403
          ? "No tienes permiso." + (detail ? " " + detail : "")
          : detail || `Respuesta inesperada del panel (HTTP ${response.status}).`
      );
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function showStatus(message, bad = false) {
    const notice = node("chatty-status");
    if (!notice) return;
    notice.className = "notice" + (bad ? " error" : " warn");
    notice.textContent = message || "";
    notice.hidden = !message;
  }

  function showChannelError(message) {
    const notice = node("chatty-channel-error");
    if (!notice) return;
    notice.textContent = message || "";
    notice.hidden = !message;
  }

  // -- canales -------------------------------------------------------------

  function accountOptions(selected) {
    const options = ['<option value="">Sin cuenta: lista parcial por IRC</option>'];
    for (const account of state.accounts) {
      const chosen = String(account.id) === String(selected) ? " selected" : "";
      options.push(`<option value="${esc(account.id)}"${chosen}>${esc(account.login)}</option>`);
    }
    return options.join("");
  }

  function channelCard(channel) {
    const status = channel.status || {};
    const account = channel.account;
    const coverage = percent(status.coverage);
    const watchers = status.viewer_count == null
      ? "—"
      : `${count(status.viewer_count)} espectadores` + (coverage ? " · " + coverage + " de cobertura" : "");
    const accountLine = account
      ? `${esc(account.login)}${account.role ? ' <span class="secondary">' + esc(ROLES[account.role] || account.role) + "</span>" : ""}`
      : '<span class="secondary">Sin cuenta: la lista es parcial (IRC)</span>';
    const facts_ = facts([
      ["Presentes (aprox.)", count(status.present)],
      ["Espectadores", watchers],
      ["Último evento", status.last_event_at ? stamp(status.last_event_at) : null, false, (value) => value],
      ["Cuenta asociada", accountLine, false, (value) => value],
    ]);
    const errorHtml = status.error
      ? `<p class="notice error chatty-channel-error" role="status">${esc(status.error)}</p>`
      : "";
    const changeHtml = canManage()
      ? `<div class="chatty-channel-tools">
          <label class="field"><span class="sr-only">Cuenta de Twitch del canal ${esc(channel.login)}</span>
            <select data-channel-account="${esc(channel.id)}" aria-label="Cuenta de Twitch de ${esc(channel.login)}">${accountOptions(account?.id)}</select></label>
          <button type="button" class="button small" data-channel-patch="${esc(channel.id)}">Cambiar cuenta</button>
          <button type="button" class="button small danger" data-channel-remove="${esc(channel.id)}">Dejar de seguir</button>
        </div>`
      : "";
    return `<article class="chatty-channel" data-channel="${esc(channel.id)}">
      <div class="chatty-channel-head">
        <h3>${esc(channel.display_name || channel.login)}<span class="secondary mono">${esc(channel.login)}</span></h3>
        <div class="chatty-badges">${modeBadge(status.mode)}${liveBadge(status.live)}</div>
      </div>
      ${facts_}
      ${errorHtml}
      ${changeHtml}
    </article>`;
  }

  function renderChannels() {
    const list = node("chatty-channels");
    if (!list) return;
    setCount("#chatty-channels-count", state.channels.length);
    const capabilities = [
      state.capabilities.helix_chatters ? "Helix (moderador)" : "",
      state.capabilities.irc_auth ? "IRC autenticado" : "IRC anónimo",
      state.capabilities.live ? "Directo y espectadores" : "Sin datos de directo",
    ].filter(Boolean).join(" · ");
    const meta = node("chatty-capabilities");
    if (meta) meta.textContent = capabilities;
    put(list, state.channels.map(channelCard).join(""));
    const limited = state.maxChannels ? ` (máximo ${number.format(state.maxChannels)})` : "";
    const hint = node("chatty-channels-empty");
    if (hint) {
      hint.textContent = "Todavía no sigues ningún canal" + limited + ". Añade el canal de un streamer que lo pida: solo se captura lo que el streamer consiente.";
      hint.hidden = state.channels.length > 0;
    }
    const form = node("chatty-channel-form");
    if (form) form.hidden = !canManage();
    const select = node("chatty-channel-account");
    if (select) put(select, accountOptions(select.value));
    renderChannelPickers();
  }

  function renderChannelPickers() {
    const available = new Set(state.channels.map((channel) => String(channel.id)));
    for (const [name, selected] of Object.entries(state.filters)) {
      for (const id of selected) {
        if (available.has(id)) continue;
        selected.delete(id);
        if (name === "feed") state.feed = null;
      }
      const options = node(`chatty-${name}-options`);
      // put conserva los nodos y el foco durante el sondeo si la lista no cambió.
      const search = available.size > 10
        ? '<input type="search" aria-label="Buscar canal" placeholder="Buscar canal" autocomplete="off">'
        : "";
      const labels = state.channels.map((channel) =>
        `<label data-login="${esc(channel.login)}"><input type="checkbox" id="chatty-${name}-option-${esc(channel.id)}" value="${esc(channel.id)}">${esc(channel.display_name || channel.login)}</label>`
      ).join("");
      put(options, `<div class="chatty-options-bar">
          <button type="button" class="button small" data-all>Mostrar todos</button>
          <span class="meta" aria-live="polite"></span>
        </div>
        ${search}<div class="chatty-options-list">${labels}<p class="meta" hidden>Sin resultados.</p></div>`);
      syncChannelPicker(name);
    }
    if (!available.size) showPicker(null);
  }

  function syncChannelPicker(name) {
    const selected = state.filters[name];
    const button = node(`chatty-${name}-channel`);
    const options = node(`chatty-${name}-options`);
    const names = state.channels.filter((c) => selected.has(String(c.id))).map((c) => c.display_name || c.login);
    const summary = names.length > 1 ? count(names.length) + " canales" : names[0] || "Todos";
    button.textContent = "Canales: " + summary;
    button.title = names.join(", ") || "Todos los canales";
    button.disabled = !state.channels.length;
    options.querySelector("[data-all]").disabled = !selected.size;
    const counter = options.querySelector("[aria-live]");
    let text = selected.size === 1 ? "1 marcado" : selected.size + " marcados";
    if (state.channels.length > state.maxFilterChannels) text = `${selected.size} / ${state.maxFilterChannels} marcados`;
    else if (!selected.size) text = "Sin filtro";
    if (counter.textContent !== text) counter.textContent = text;
    for (const input of options.querySelectorAll('input[type="checkbox"]')) {
      input.checked = selected.has(input.value);
      input.disabled = !input.checked && selected.size >= state.maxFilterChannels;
    }
  }

  function positionPicker() {
    const name = state.openPicker;
    if (!name) return;
    const button = node(`chatty-${name}-channel`).getBoundingClientRect();
    const options = node(`chatty-${name}-options`);
    const top = Math.max(0, document.querySelector(".topbar").getBoundingClientRect().bottom);
    const bottom = Math.min(window.innerHeight - (node("mobile-nav")?.offsetHeight || 0), document.querySelector(".statusline").getBoundingClientRect().top);
    if (button.bottom <= top || button.top >= bottom) return showPicker(null);
    const above = button.top - top;
    const below = bottom - button.bottom;
    options.dataset.above = String(above > below);
    // Cuatro píxeles de separación a cada lado, también al mover la página.
    options.style.maxHeight = Math.min(320, Math.max(above, below) - 8) + "px";
  }

  function showPicker(name) {
    if (state.openPicker) {
      node(`chatty-${state.openPicker}-options`).hidden = true;
      node(`chatty-${state.openPicker}-channel`).setAttribute("aria-expanded", "false");
    }
    state.openPicker = name;
    if (name) {
      const button = node(`chatty-${name}-channel`);
      const options = node(`chatty-${name}-options`);
      options.hidden = false;
      button.setAttribute("aria-expanded", "true");
      positionPicker();
    }
  }

  function setupChannelPicker(name, reload) {
    const selected = state.filters[name];
    const button = node(`chatty-${name}-channel`);
    const options = node(`chatty-${name}-options`);
    const seqKey = name + "Seq";
    let timer = 0;
    function changed() {
      syncChannelPicker(name);
      // Invalida ya la respuesta anterior, pero agrupa casillas consecutivas
      // en una sola consulta. Otra carga o stop() también invalidan el timer.
      const seq = ++state[seqKey];
      if (name === "feed") {
        state.feed = null;
        disableDownloads();
        node("chatty-feed-more").disabled = true;
      }
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (seq === state[seqKey]) reload();
      }, 200);
    }
    button.addEventListener("click", () => showPicker(state.openPicker === name ? null : name));
    options.addEventListener("input", (event) => {
      if (event.target.type !== "search") return;
      const q = event.target.value.trim().toLowerCase();
      for (const label of options.querySelectorAll("label")) {
        label.hidden = !label.dataset.login.includes(q) && !label.textContent.toLowerCase().includes(q);
      }
      options.querySelector("p").hidden = !!options.querySelector("label:not([hidden])");
    });
    options.addEventListener("keydown", (event) => {
      if (event.target.type === "search" && event.key === "Enter") event.preventDefault();
    });
    options.addEventListener("change", (event) => {
      const input = event.target;
      if (input.type !== "checkbox") return;
      if (input.checked) selected.add(input.value);
      else selected.delete(input.value);
      changed();
    });
    options.addEventListener("click", (event) => {
      if (!event.target.closest("[data-all]") || !selected.size) return;
      selected.clear();
      button.focus({ preventScroll: true });
      changed();
    });
  }

  function channelParams(name) {
    const params = new URLSearchParams();
    for (const id of state.filters[name]) params.append("channel", id);
    return params;
  }

  async function addChannel(event) {
    event.preventDefault();
    const login = node("chatty-channel-login");
    const steam = node("chatty-channel-steam");
    const account = node("chatty-channel-account");
    showChannelError("");
    if (!login || !login.value.trim()) return;
    const payload = { login: login.value.trim().replace(/^#/, "") };
    const steam64 = (steam?.value || "").trim();
    if (steam64) payload.streamer_steam64 = steam64;
    if (account?.value) payload.account_id = Number(account.value);
    const button = event.target.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    try {
      await call("/api/chatty/channels", "POST", payload);
      if (login) login.value = "";
      if (steam) steam.value = "";
      if (account) account.value = "";
      toast("Canal añadido.");
      await load(true);
    } catch (error) {
      // El 400 de «no es moderadora» se enseña tal cual llega del servidor.
      showChannelError(error.message);
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function removeChannel(id) {
    const channel = channelById(id);
    if (!channel) return;
    if (!confirm("¿Dejar de seguir el canal «" + channel.login + "»?\n\nSe cierran sus presencias y el historial se conserva hasta la retención.")) return;
    showChannelError("");
    try {
      await call("/api/chatty/channels/" + encodeURIComponent(id), "DELETE");
      toast("Canal eliminado.");
      await load(true);
    } catch (error) {
      showChannelError(error.message);
    }
  }

  async function patchChannel(id) {
    const select = document.querySelector(`[data-channel-account="${CSS.escape(String(id))}"]`);
    if (!select) return;
    showChannelError("");
    try {
      await call("/api/chatty/channels/" + encodeURIComponent(id), "PATCH", {
        account_id: select.value ? Number(select.value) : null,
      });
      toast("Cuenta del canal actualizada.");
      await load(true);
    } catch (error) {
      showChannelError(error.message);
    }
  }

  // -- cuentas de Twitch (PLAN-FINAL §4.A) ---------------------------------

  function renderAccounts() {
    const card = node("chatty-accounts-card");
    if (!card) return;
    card.hidden = !canManage();
    if (!canManage()) return;
    const note = node("chatty-accounts-note");
    const connect = node("chatty-connect");
    const disabled = !accountsAvailable();
    if (note) {
      // Solo nombres de variables, nunca valores: lo que falta se dice con
      // `missing_env` del contrato.
      const missing = missingEnvText();
      note.textContent = disabled
        ? (missing
            ? `Faltan ${missing} en el entorno del central, así que las cuentas están desactivadas.`
            : "Las cuentas están desactivadas: falta el Client ID de la app de Twitch o la clave Fernet, o Chatty no está activado.")
          + " Sin ellas, la captura funciona en modo IRC anónimo y la lista de presentes es parcial."
        : "Autoriza una cuenta de Twitch (device flow) para que el panel pueda pedir la lista completa con Helix en los canales donde esa cuenta sea moderadora. Los tokens se guardan cifrados y nunca se muestran.";
      note.hidden = false;
    }
    if (connect) connect.disabled = disabled;
    const body = node("chatty-accounts-body");
    if (!body) return;
    if (!state.accounts.length) {
      put(body, empty(5, disabled ? "Cuentas desactivadas por configuración." : state.accountError ? "No se pudieron leer las cuentas." :
        "Ninguna cuenta conectada: la presencia es parcial (IRC)."));
      return;
    }
    const rows = state.accounts.map((account) => {
      const channels = Array.isArray(account.channel_ids) && account.channel_ids.length
        ? account.channel_ids.map((id) => {
            const channel = channelById(id);
            return esc(channel ? channel.login : "#" + id);
          }).join(", ")
        : '<span class="secondary">Ninguno</span>';
      const scopes = Array.isArray(account.scopes) && account.scopes.length
        ? `<span class="secondary mono">${esc(account.scopes.join(" "))}</span>`
        : "";
      const failure = account.error ? `<span class="secondary error-text">${esc(account.error)}</span>` : "";
      return `<tr>
        <td>${esc(account.display_name || account.login)}<span class="secondary mono">${esc(account.login)}</span>${scopes}</td>
        <td>${statusBadge(account.status)}${failure}</td>
        <td>${channels}</td>
        <td class="mono">${account.validated_at ? stamp(account.validated_at) : "—"}</td>
        <td><button type="button" class="button small danger" data-account-remove="${esc(account.id)}">Quitar</button></td>
      </tr>`;
    }).join("");
    put(body, rows);
  }

  function stopFlow() {
    clearTimeout(state.flowTimer);
    state.flowTimer = 0;
    state.flow = null;
  }

  function finishFlow(message, bad = false) {
    stopFlow();
    const status = node("chatty-device-status");
    if (status) {
      status.textContent = message;
      status.className = "meta" + (bad ? " error-text" : "");
    }
    const connect = node("chatty-connect");
    if (connect) connect.disabled = !accountsAvailable();
  }

  function startFlow(data) {
    stopFlow();
    const interval = Math.max(1, Number(data.interval) || 5);
    state.flow = { id: data.flow_id, interval };
    const box = node("chatty-device");
    const code = node("chatty-device-code");
    const link = node("chatty-device-link");
    const status = node("chatty-device-status");
    if (box) box.hidden = false;
    if (code) code.textContent = data.user_code || "—";
    if (link) {
      link.href = data.verification_uri || "https://www.twitch.tv/activate";
      link.textContent = data.verification_uri || "Abrir Twitch en una pestaña nueva";
    }
    if (status) {
      status.className = "meta";
      status.textContent = `Pega el código en Twitch. Caduca en ${age(data.expires_in || 0)}; se comprueba cada ${interval} s.`;
    }
    state.flowTimer = setTimeout(pollFlow, interval * 1000);
  }

  async function pollFlow() {
    const flow = state.flow;
    if (!flow) return;
    let data;
    try {
      // POST: el sondeo que termina bien canjea el código y guarda la cuenta.
      data = await call("/api/chatty/accounts/device/" + encodeURIComponent(flow.id), "POST");
    } catch (error) {
      if (state.flow === flow) finishFlow(error.message, true);
      return;
    }
    if (state.flow !== flow) return;
    const status = data?.status || "error";
    if (status === "pending") {
      state.flowTimer = setTimeout(pollFlow, flow.interval * 1000);
      return;
    }
    if (FLOW_TERMINAL[status] === "ok") {
      finishFlow("Cuenta conectada. Ya se puede asociar a un canal.");
      toast("Cuenta de Twitch conectada.");
      await load(true);
      return;
    }
    const messages = {
      expired: "El código ha caducado: vuelve a empezar para conectar la cuenta.",
      denied: "Has rechazado la autorización en Twitch.",
      error: data?.error || "Twitch no completó la autorización.",
    };
    finishFlow(messages[status] || "Estado desconocido del flujo de autorización.", true);
  }

  async function connectAccount() {
    const button = node("chatty-connect");
    if (button) button.disabled = true;
    showStatus("");
    try {
      const data = await call("/api/chatty/accounts/device", "POST");
      startFlow(data || {});
    } catch (error) {
      finishFlow(error.message, true);
      if (button) button.disabled = !accountsAvailable();
    }
  }

  async function removeAccount(id) {
    const account = state.accounts.find((item) => String(item.id) === String(id));
    const login = account?.login || "#" + id;
    if (!confirm(`¿Quitar la cuenta «${login}»?\n\nSus canales pasan a la lista parcial (IRC) y el token se revoca.`)) return;
    try {
      await call("/api/chatty/accounts/" + encodeURIComponent(id), "DELETE");
      toast("Cuenta quitada.");
      await load(true);
    } catch (error) {
      showStatus(error.message, true);
    }
  }

  // -- presentes (PLAN-BASE §2) -------------------------------------------

  function presentNote(data, channel) {
    const status = channel?.status || {};
    const parts = [];
    if (data.mode) parts.push(`lista ${data.mode === "helix" ? "completa" : data.mode === "irc" ? "parcial" : data.mode === "chat_only" ? "solo de quien escribe" : "sin conexión"}`);
    if (data.live === true && data.viewer_count != null) parts.push(`${count(data.total)} de ${count(data.viewer_count)} espectadores`);
    else if (data.total != null) parts.push(`${count(data.total)} cuentas`);
    const measured = toDate(data.as_of);
    if (measured) parts.push("medido " + clock.format(measured));
    if (status.error) parts.push(status.error);
    return parts.join(" · ");
  }

  function renderPresent(data) {
    const body = node("chatty-present-body");
    const meta = node("chatty-present-meta");
    const channel = channelById(data.channel_id);
    const viewers = Array.isArray(data.viewers) ? data.viewers : [];
    if (meta) {
      const total = viewers.length < data.total ? count(viewers.length) + " de " + count(data.total) : count(data.total);
      const status = data.channel_id != null ? modeBadge(data.mode || channel?.status?.mode) + " " + liveBadge(data.live ?? channel?.status?.live) : "";
      put(meta, total + (data.total === 1 ? " presencia " : " presencias ") + status);
    }
    const note = node("chatty-present-note");
    if (note) note.textContent = "Lista aproximada: cuentas de Twitch con el chat conectado. Quien mira sin iniciar sesión o con el chat cerrado no aparece. Una coincidencia de nick no prueba nada. Se refresca cada 15 s mientras la vista está abierta.";
    if (!body) return;
    if (!viewers.length) {
      put(body, empty(6, `Sin cuentas con el chat conectado en este momento (${presentNote(data, channel) || "sin datos"}).`));
      return;
    }
    const rows = viewers.map((viewer) => {
      const name = viewer.name && viewer.name !== viewer.login
        ? `<span class="secondary">${esc(viewer.name)}</span>`
        : "";
      const sources = String(viewer.sources || "")
        .split(",")
        .filter(Boolean)
        .map((source) => esc(source.trim()))
        .join(" ");
      return `<tr>
        <td class="mono">${esc(viewer.login)}${name}</td>
        <td class="mono">${esc(viewer.channel_login || channelById(viewer.channel_id)?.login || "—")}</td>
        <td class="mono">${viewer.since ? stamp(viewer.since) : "—"}</td>
        <td class="mono">${viewer.last_seen ? stamp(viewer.last_seen) : "—"}</td>
        <td>${sources || "—"}</td>
        <td>${viewer.suspect ? badge("coincide", "warn") : '<span class="secondary">—</span>'}</td>
      </tr>`;
    }).join("");
    put(body, rows);
  }

  function renderPresentError(message) {
    const body = node("chatty-present-body");
    put(node("chatty-present-meta"), "");
    if (body) put(body, empty(6, message, true));
  }

  async function loadPresent() {
    const seq = ++state.presentSeq;
    if (!state.channels.length) {
      state.present = null;
      put(node("chatty-present-meta"), "");
      const body = node("chatty-present-body");
      if (body) put(body, empty(6, "Sigue un canal para ver quién está en su chat."));
      return;
    }
    try {
      const params = channelParams("present");
      params.set("limit", "500");
      const q = (node("chatty-present-search")?.value || "").trim();
      if (q) params.set("q", q.slice(0, 100));
      const data = await call("/api/chatty/present?" + params);
      if (seq !== state.presentSeq) return;
      state.present = data;
      renderPresent(data || {});
    } catch (error) {
      if (seq !== state.presentSeq) return;
      renderPresentError(error.status === 404 ? "Ese canal ya no se sigue." : error.message);
    }
  }

  // -- feed de chat y eventos (patrón de la vista Eventos) -----------------

  function injectKinds() {
    const fieldset = node("chatty-kinds");
    if (!fieldset || fieldset.dataset.ready === "1") return;
    const legend = document.createElement("legend");
    legend.className = "sr-only";
    legend.textContent = "Tipos de evento y sus totales";
    fieldset.append(legend);
    for (const [kind, label] of KINDS) {
      const wrapper = document.createElement("label");
      wrapper.className = "chatty-kind";
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = kind;
      input.checked = true;
      input.dataset.kind = kind;
      const text = document.createElement("span");
      text.textContent = label;
      const total = document.createElement("span");
      total.className = "count";
      total.id = "chatty-kind-" + kind;
      total.textContent = "—";
      wrapper.append(input, text, total);
      fieldset.append(wrapper);
    }
    fieldset.dataset.ready = "1";
  }

  function checkedKinds() {
    return [...document.querySelectorAll("#chatty-kinds input:checked")].map((input) => input.value);
  }

  function feedParams() {
    const params = channelParams("feed");
    const q = (node("chatty-feed-search")?.value || "").trim();
    if (q) params.set("q", q.slice(0, 100));
    const kinds = checkedKinds();
    if (kinds.length && kinds.length < KINDS.length) params.set("kinds", kinds.join(","));
    const minutes = Number(state.period || 0);
    if (minutes > 0) params.set("since", String(Math.round(Date.now() / 1000 - minutes * 60)));
    if (node("chatty-feed-suspects")?.checked) params.set("suspects", "1");
    return params;
  }

  function disableDownloads() {
    // Sin tipos no hay consulta que descargar: los enlaces quedan desactivados
    // en vez de seguir apuntando a la búsqueda anterior (REVIEW-R2, sonda d).
    for (const link of [node("chatty-download-csv"), node("chatty-download-jsonl")]) {
      if (!link) continue;
      link.removeAttribute("href");
      link.setAttribute("aria-disabled", "true");
    }
  }

  function syncDownloads(query) {
    if (!checkedKinds().length) {
      disableDownloads();
      return;
    }
    // El enlace sale de la **misma** consulta que las filas (la guardada en la
    // página), no del formulario: cambiar el filtro a mitad de carga no puede
    // dejar el feed con una búsqueda y la descarga con otra.
    const params = new URLSearchParams(query);
    for (const format of ["csv", "jsonl"]) {
      const link = node("chatty-download-" + format);
      if (!link) continue;
      params.set("format", format);
      link.removeAttribute("aria-disabled");
      link.href = "/api/chatty/download?" + params;
    }
  }

  function feedRow(entry) {
    const channel = entry.channel?.login || "—";
    const kind = KIND_LABEL[entry.kind] || entry.kind || "—";
    const user = entry.user || {};
    const name = user.name || user.login || "—";
    const login = user.login && user.name && user.login !== user.name
      ? `<span class="secondary mono">${esc(user.login)}</span>`
      : "";
    const text = entry.text ? esc(entry.text) : '<span class="secondary">—</span>';
    return `<tr>
      <td class="mono">${stamp(entry.at)}</td>
      <td>${esc(channel)}</td>
      <td>${esc(kind)}</td>
      <td>${esc(name)}${login}</td>
      <td class="chatty-text">${text}</td>
    </tr>`;
  }

  function renderFeed() {
    const page = state.feed;
    const body = node("chatty-feed-body");
    if (!body || !page) return;
    const total = node("chatty-feed-total");
    if (total) {
      total.textContent = page.loaded
        ? (page.matched === 1 ? "1 evento" : count(page.matched) + " eventos")
        : "Chat y eventos";
    }
    const loaded = node("chatty-feed-loaded");
    if (loaded) {
      loaded.textContent = page.loaded
        ? `Mostrando ${count(page.loaded)} de ${count(page.matched)}` + (page.next == null ? " · Fin del historial" : "")
        : "";
    }
    const more = node("chatty-feed-more");
    if (more) {
      more.hidden = page.next == null;
      more.disabled = state.feedBusy;
      more.textContent = state.feedBusy ? "Cargando…" : "Cargar más";
    }
    const pager = node("chatty-feed-pager");
    if (pager) pager.hidden = !page.loaded && !page.error;
    const error = node("chatty-feed-error");
    if (error) {
      error.textContent = page.error || "";
      error.hidden = !page.error;
    }
    if (!page.rows.length) {
      put(body, page.error ? empty(5, page.error, true) : empty(5, "Sin eventos con estos filtros."));
      return;
    }
    put(body, page.rows.join(""));
  }

  function feedCounts(kinds) {
    const valid = kinds && typeof kinds === "object" && !Array.isArray(kinds);
    for (const [kind] of KINDS) {
      const target = node("chatty-kind-" + kind);
      if (target) target.textContent = valid ? number.format(Number(kinds[kind] || 0)) : "—";
    }
  }

  async function loadFeed(reset = false) {
    if (!checkedKinds().length) {
      // Sin tipos no hay búsqueda: se invalida la que estuviera en vuelo y se
      // desactivan las descargas, para no seguir con los filtros anteriores
      // (REVIEW-R2, sonda d).
      state.feedSeq++;
      state.feedBusy = false;
      state.feed = {
        rows: [],
        next: null,
        loaded: 0,
        matched: 0,
        query: null,
        error: "Selecciona al menos un tipo de evento.",
      };
      disableDownloads();
      renderFeed();
      return;
    }
    // Cada búsqueda lleva su número: si el filtro cambia mientras una carga
    // está en vuelo, esa carga queda invalidada y no pinta nada.
    const seq = ++state.feedSeq;
    // La cadena vacía es la consulta válida «Todo». El cursor y el límite
    // solo se añaden a la petición, nunca a la consulta guardada.
    const page = reset || state.feed?.query == null
      ? { rows: [], next: null, loaded: 0, matched: 0, query: feedParams().toString(), error: "" }
      : state.feed;
    const params = new URLSearchParams(page.query);
    params.set("limit", "200");
    if (page.next) params.set("before", page.next);
    if (reset) disableDownloads();
    state.feed = page;
    state.feedBusy = true;
    page.error = "";
    renderFeed();
    try {
      const data = await call("/api/chatty/events?" + params.toString());
      if (seq !== state.feedSeq) return;
      const events = Array.isArray(data?.events) ? data.events : [];
      page.rows = page.rows.concat(events.map(feedRow));
      page.loaded = page.rows.length;
      page.matched = Number.isFinite(Number(data?.matched)) ? Number(data.matched) : page.loaded;
      page.next = typeof data?.next_before === "string" ? data.next_before : null;
      feedCounts(data?.kinds);
      // Filas, cursor y enlace de descarga salen de la misma consulta.
      syncDownloads(page.query);
    } catch (error) {
      if (seq !== state.feedSeq) return;
      page.error = error.message;
    } finally {
      if (seq === state.feedSeq) {
        state.feedBusy = false;
        renderFeed();
      }
    }
  }

  // -- historial de coincidencias ------------------------------------------

  function matchLabels(match) {
    return { source: SOURCES[match.name_source], mode: MODES[match.presence_mode]?.[0] };
  }

  function matchPlayer(match) {
    const name = esc(match.player_name || "—");
    const links = [];
    function profile(service, url) {
      return `<a href="${url}" target="_blank" rel="noopener noreferrer" aria-label="${service} de ${name} (nueva pestaña)" data-focus="chatty-${esc(match.id)}-${service}">${service}</a>`;
    }
    if (typeof match.steam64 === "string" && /^[0-9]{17}$/.test(match.steam64)) {
      links.push(profile("Steam", "https://steamcommunity.com/profiles/" + match.steam64));
    }
    if (typeof match.cftools_id === "string" && /^[0-9a-f]{24}$/i.test(match.cftools_id)) {
      links.push(profile("CFTools", "https://app.cftools.cloud/profile/" + match.cftools_id));
    }
    return links.length ? `${name}<span class="chatty-profiles">${links.join("")}</span>` : name;
  }

  function renderMatches() {
    const body = node("chatty-matches-body");
    if (!body) return;
    if (!state.matches.length) {
      const filtered = state.filters.matches.size || node("chatty-matches-kind")?.value;
      put(body, empty(9, filtered ? "No hay coincidencias con estos filtros en los últimos 30 días."
        : "Sin coincidencias en los últimos 30 días."));
      return;
    }
    const rows = state.matches.map((match) => {
      const channel = match.channel?.login || match.channel || "—";
      const source = matchLabels(match).source || match.name_source || "—";
      const type = match.kind === "sniping" ? badge("Stream sniping", "warn") : badge("Posible");
      const incident = match.incident_id && allowedView("incidents")
        ? `<button type="button" class="row-link" data-match-incident="${esc(match.incident_id)}" data-server-id="${esc(match.server_id)}"
            data-focus="chatty-incident:${esc(match.incident_id)}:${esc(match.id)}" aria-haspopup="dialog"
            aria-label="Abrir incidencia de ${esc(match.player_name || match.viewer_login)} en ${esc(channel)}">Incidencia</button>`
        : '<span class="secondary">—</span>';
      return `<tr>
        <td>${type}</td>
        <td class="mono">${esc(channel)}</td>
        <td class="mono">${esc(match.viewer_login || "—")}</td>
        <td>${matchPlayer(match)}</td>
        <td>${esc(source)}</td>
        <td>${esc(scoreLabel(match))}</td>
        <td class="mono">${esc(match.server_id || "—")}</td>
        <td class="mono">${match.last_at ? stamp(match.last_at) : "—"}</td>
        <td>${incident}</td>
      </tr>`;
    }).join("");
    put(body, rows);
  }

  async function loadMatches() {
    if (!state.enabled) return;
    const seq = ++state.matchesSeq;
    try {
      const params = channelParams("matches");
      params.set("limit", "1000");
      const kind = node("chatty-matches-kind")?.value;
      if (kind) params.set("kind", kind);
      const data = await call("/api/chatty/matches?" + params);
      if (seq !== state.matchesSeq) return;
      state.matches = Array.isArray(data?.matches) ? data.matches : [];
      renderMatches();
    } catch (error) {
      if (seq !== state.matchesSeq) return;
      const body = node("chatty-matches-body");
      if (body) put(body, empty(9, error.message, true));
    }
  }

  // -- carga y ciclo -------------------------------------------------------

  async function load(force = false) {
    if (!document.querySelector(VIEW) || !allowed()) return;
    const seq = ++state.seq;
    if (force) state.feed = null;
    try {
      const data = await call("/api/chatty/channels");
      if (seq !== state.seq) return;
      state.enabled = data?.enabled !== false;
      const matchKind = node("chatty-matches-kind");
      if (matchKind) matchKind.disabled = !state.enabled;
      state.capabilities = data?.capabilities && typeof data.capabilities === "object" ? data.capabilities : {};
      state.maxChannels = Number(data?.max_channels) || 0;
      state.maxFilterChannels = Number(data?.max_filter_channels) || 50;
      state.channels = Array.isArray(data?.channels) ? data.channels : [];
      const disabledMessage = "Chatty no está activado en panel.toml.";
      if (!state.enabled) {
        showStatus(disabledMessage + " La vista no captura nada hasta que se active.");
        state.matchesSeq++;
        state.matches = [];
        const body = node("chatty-matches-body");
        if (body) put(body, empty(9, disabledMessage));
      } else {
        showStatus("");
      }
      if (canManage()) await loadAccounts(seq);
      if (seq !== state.seq) return;
      renderChannels();
      renderAccounts();
      if (!state.enabled) {
        renderPresentError(disabledMessage);
        state.feed = { rows: [], next: null, loaded: 0, matched: 0, error: disabledMessage };
        injectKinds();
        renderFeed();
        return;
      }
      await Promise.all([loadPresent(), loadMatches()]);
      if (seq !== state.seq) return;
      // Una primera página que ha fallado se vuelve a pedir en la vuelta siguiente.
      if (!state.feed || (state.feed.error && state.feed.query != null && !state.feed.rows.length)) {
        injectKinds();
        await loadFeed(true);
      }
    } catch (error) {
      if (seq !== state.seq) return;
      // Sin back todavía (o con Chatty apagado) la vista lo dice y no rompe.
      showStatus(error.message, error.status !== 503);
      const list = node("chatty-channels");
      if (list) put(list, "");
      renderPresentError(error.message);
    }
  }

  async function loadAccounts(seq) {
    try {
      const data = await call("/api/chatty/accounts");
      if (seq !== state.seq) return;
      state.accounts = Array.isArray(data?.accounts) ? data.accounts : [];
      state.accountError = "";
      // `capabilities` y `missing_env` son los del contrato: el botón de
      // conectar se habilita por `capabilities.accounts`, no por el 200.
      if (data?.capabilities && typeof data.capabilities === "object") {
        state.capabilities = { ...state.capabilities, ...data.capabilities };
      }
      state.missingEnv = Array.isArray(data?.missing_env) ? data.missing_env : [];
    } catch (error) {
      if (seq !== state.seq) return;
      // Se queda la última lista leída: que falle la petición no quiere decir que no haya cuentas.
      state.accountError = error.message;
      if (accountsAvailable()) showStatus("No se pudieron leer las cuentas de Twitch. " + error.message, true);
    }
  }

  function onPresentInput() {
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => loadPresent(), 250);
  }

  function setup() {
    if (!document.querySelector(VIEW) || state.bound) return;
    state.bound = true;
    injectKinds();
    const form = node("chatty-channel-form");
    if (form) form.addEventListener("submit", addChannel);
    const channels = node("chatty-channels");
    if (channels) {
      channels.addEventListener("click", (event) => {
        const remove = event.target.closest("[data-channel-remove]");
        if (remove) return removeChannel(remove.dataset.channelRemove);
        const patch = event.target.closest("[data-channel-patch]");
        if (patch) return patchChannel(patch.dataset.channelPatch);
      });
    }
    const accountsBody = node("chatty-accounts-body");
    if (accountsBody) {
      accountsBody.addEventListener("click", (event) => {
        const button = event.target.closest("[data-account-remove]");
        if (button) removeAccount(button.dataset.accountRemove);
      });
    }
    const connect = node("chatty-connect");
    if (connect) connect.addEventListener("click", connectAccount);
    setupChannelPicker("present", loadPresent);
    setupChannelPicker("feed", () => loadFeed(true));
    setupChannelPicker("matches", loadMatches);
    node("chatty-matches-kind")?.addEventListener("change", loadMatches);
    window.addEventListener("scroll", positionPicker, { passive: true });
    window.addEventListener("resize", positionPicker);
    const closeOutside = (event) => {
      if (!state.openPicker) return;
      const picker = node(`chatty-${state.openPicker}-channel`).parentElement;
      // Pulsar el nombre de un canal pasa el foco a lo que contiene el selector: eso no es salir de él.
      if (!picker.contains(event.target) && !(event.type === "focusin" && event.target.contains(picker))) showPicker(null);
    };
    document.addEventListener("pointerdown", closeOutside); // En iPhone, tocar una zona vacía no genera click.
    document.addEventListener("focusin", closeOutside);
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !state.openPicker) return;
      event.preventDefault();
      const button = node(`chatty-${state.openPicker}-channel`);
      showPicker(null);
      button.focus();
    });
    const presentSearch = node("chatty-present-search");
    if (presentSearch) presentSearch.addEventListener("input", onPresentInput);
    const feedForm = node("chatty-feed-form");
    if (feedForm) {
      feedForm.addEventListener("submit", (event) => {
        event.preventDefault();
        loadFeed(true);
      });
      feedForm.addEventListener("input", (event) => {
        if (event.target.id === "chatty-feed-search") {
          clearTimeout(state.searchTimer);
          state.searchTimer = setTimeout(() => loadFeed(true), 300);
        }
      });
      feedForm.addEventListener("change", (event) => {
        const target = event.target;
        if (target.id === "chatty-feed-suspects" || target.dataset.kind) {
          loadFeed(true);
        }
      });
    }
    const period = node("chatty-period");
    if (period) {
      period.addEventListener("click", (event) => {
        const button = event.target.closest("button[data-minutes]");
        if (!button) return;
        state.period = button.dataset.minutes;
        for (const item of period.querySelectorAll("button")) item.setAttribute("aria-pressed", String(item === button));
        loadFeed(true);
      });
      for (const item of period.querySelectorAll("button")) {
        item.setAttribute("aria-pressed", String(item.dataset.minutes === state.period));
      }
    }
    const more = node("chatty-feed-more");
    if (more) more.addEventListener("click", () => loadFeed(false));
  }

  function stop() {
    showPicker(null);
    clearTimeout(state.searchTimer);
    state.searchTimer = 0;
    state.seq++;
    state.matchesSeq++;
    if (state.feedBusy) state.feed = null;
    state.feedSeq++;
    state.presentSeq++;
    state.feedBusy = false;
    // El sondeo del device flow sigue vivo: el código de un solo uso caduca en
    // Twitch y el usuario puede volver a la vista mientras tanto.
  }

  window.Chatty = { setup, load, stop, matchLabels };
})();
