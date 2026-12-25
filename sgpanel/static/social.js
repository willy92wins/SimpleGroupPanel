"use strict";

// Nexo comparte sesión, CSRF, diálogos y ciclo de refresco con el panel.
(function () {
  const root = $("#tab-social"), list = $("#social-list"), status = $("#social-status");
  const more = $("#social-more"), dialog = $("#social-dialog"), viewer = $("#social-viewer");
  let compose = $("#social-compose");
  const quoteDialog = $("#social-quote"), accounts = $("#social-accounts");
  const thread = $("#social-thread"), commentList = $("#social-comments");
  const commentForm = $("#social-comment-form"), commentBody = $("#social-comment");
  const mentionsDialog = $("#task-mentions"), unreadList = $("#social-mentions-list");
  const MAX_PHOTOS = 6;
  const MAX_PAGES_WITHOUT_NEW = 5;
  const moderate = () => has("social.moderate");
  const mine = (author) => author.steam64 === me.steam64;
  let active = false, me = null, profile = null, feed = "foryou", handle = "", queue = "";
  let personal = null, officialAuthor = null, usingOfficial = false, actorSeq = 0;
  const staleActor = new Error("Ha cambiado la cuenta.");
  let posts = [], reports = [], cursor = null, paged = false, loaded = false, reading = false;
  let postId = 0, tag = "", alertsView = false, comments = [], alerts = [];
  let targetComment = 0, focusComposer = false, returnAlert = 0, returnCard = 0;
  let missingProfile = false;
  let seq = 0, meSeq = 0, countSeq = 0, writing = 0, revision = 0;
  const pendingLikes = new Set(), pendingReposts = new Set();
  const publishedHere = new Set();
  const homeView = () => !handle && !queue && !postId && !tag && !alertsView;
  const reportThread = () => postId && history.state?.reportPost === postId;
  const officialView = () => usingOfficial && !queue && !reportThread();
  const validCount = (n) => Number.isSafeInteger(n) && n >= 0;
  const validId = (id) => Number.isSafeInteger(id) && id > 0;

  // La barra puede ocupar dos filas, o dejar de ser fija en pantallas pequeñas.
  const topbar = $(".topbar"), banner = $("#social-official-banner");
  const measureBars = new ResizeObserver(() => {
    const top = getComputedStyle(topbar).position === "sticky" ? topbar.getBoundingClientRect().height : 0;
    root.style.setProperty("--social-top", top + "px");
    root.style.setProperty("--social-banner-height", banner.offsetHeight + "px");
  });
  measureBars.observe(topbar);
  measureBars.observe(banner);

  // request() también exige un recibo válido en las escrituras sin {ok: true}.
  function validReceipt(path, method, data, sent) {
    if (!data || data.ok === false) return false;
    const route = path.slice("/api/social/".length).split("?")[0];
    if (method === "DELETE" && /^(posts|comments)\/\d+$/.test(route)) return data.ok === true;
    if (route === "alerts/read") return method === "POST" && validCount(data.unread);
    if (route === "mention-profiles") {
      return method === "POST" && typeof data.created === "boolean" && data.profile?.has_profile === true &&
        data.profile.steam64 === sent?.steam64 && typeof data.profile.handle === "string" &&
        /^[a-z0-9_]{3,20}$/.test(data.profile.handle);
    }
    if (/^posts\/\d+\/repost$/.test(route)) {
      return ["POST", "DELETE"].includes(method) && data.reposted === (method === "POST") && validCount(data.repost_count);
    }
    const create = /^posts\/(\d+)\/comments$/.exec(route);
    const change = /^comments\/(\d+)\/(hide|unhide)$/.exec(route);
    if (create || change) {
      return method === "POST" && validId(data.id) && validId(data.post_id) && typeof data.body === "string" &&
        !!data.author?.handle && (create ? data.post_id === Number(create[1]) :
          data.id === Number(change[1]) && data.hidden === (change[2] === "hide"));
    }
    if (/^posts\/\d+\/like$/.test(route)) {
      return typeof data.liked === "boolean" && Number.isInteger(data.like_count);
    }
    if (route.startsWith("follow/")) {
      return typeof data.following === "boolean" && Number.isInteger(data.followers);
    }
    if (route === "me" || route.startsWith("mute/")) {
      return !!data.handle && !!data.steam64 && (route !== "me" || typeof data.can_participate === "boolean");
    }
    if (!validId(data.id)) return false;
    if (/^reports(?:\/\d+\/resolve)?$/.test(route)) {
      if (method !== "POST" || !validId(data.post_id)) return false;
      if (sent?.comment_id != null || data.kind === "comment" || data.comment_id != null) {
        return validId(data.comment_id) && (!sent?.comment_id || sent.comment_id === data.comment_id) && !sent?.post_id;
      }
      return !sent?.post_id || data.post_id === sent.post_id;
    }
    return method !== "DELETE" && /^posts(?:\/\d+(?:\/(?:hide|unhide))?)?$/.test(route) &&
      !!data.author && typeof data.body === "string" && Array.isArray(data.media);
  }

  function actorPath(path, official = usingOfficial) {
    return official ? path + (path.includes("?") ? "&" : "?") + "as=nexo" : path;
  }
  function officialDenied(error) {
    return error.status === 403 && error.receipt?.detail === "no puedes usar la cuenta oficial";
  }
  async function actorRequest(path, data, method, official = usingOfficial) {
    // Las denuncias y la moderación siempre se hacen con la cuenta personal.
    if (/^\/api\/social\/(?:reports\b|mute\/|(?:posts|comments)\/\d+\/(?:hide|unhide)$)/.test(path)) official = false;
    const ticket = actorSeq;
    try {
      const result = await request(actorPath(path, official), data, method);
      if (ticket !== actorSeq) throw staleActor;
      return result;
    } catch (error) {
      if (ticket !== actorSeq) throw staleActor;
      if (official && officialDenied(error)) {
        losePermission();
        throw staleActor;
      }
      throw error;
    }
  }
  async function write(path, data, method = "POST", official = usingOfficial) {
    const result = await actorRequest(path, data, method, official);
    revision++;
    return result;
  }

  function localNotice(text) {
    return String(text ?? "").replace(/\b\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:[Zz]|[+-]\d\d:?\d\d)\b/g,
      (iso) => Number.isFinite(timestamp(iso)) ? localStamp(iso).slice(0, 16) : iso);
  }
  function showError(error, inDialog = false) {
    if (error === staleActor) return "";
    const detail = localNotice(error.receipt?.detail || error.message);
    let message = detail;
    if (error.status === 429) {
      message = detail === "solo puedes cambiar el usuario una vez cada 30 días" ?
        "Solo puedes cambiar tu nombre de usuario una vez cada 30 días." : "Vas demasiado rápido: " + detail;
    }
    toast(message, true);
    if (inDialog && dialog.open) {
      const alert = dialog.querySelector("[role=alert]");
      alert.textContent = message;
      alert.hidden = false;
    }
    return message;
  }

  function showLoadError(error) {
    const message = showError(error);
    if (loaded) return;
    const action = missingProfile ? '<button class="button" data-home>Volver a Nexo</button>' :
      '<button class="button" data-retry>Reintentar</button>';
    put(status, `<p class="notice error">${esc(message)}</p>${action}`);
  }

  const absolute = (epoch) => new Date(epoch * 1000).toLocaleString("es-ES");
  const relative = new Intl.RelativeTimeFormat("es", { numeric: "auto", style: "short" });
  function dateTag(epoch) {
    const seconds = Math.max(0, Date.now() / 1000 - epoch);
    const [unit, scale] = seconds < 60 ? ["second", 1] : seconds < 3600 ? ["minute", 60] :
      seconds < 86400 ? ["hour", 3600] : ["day", 86400];
    const label = seconds < 10 ? "ahora" : relative.format(-Math.floor(seconds / scale), unit);
    return `<time datetime="${esc(new Date(epoch * 1000).toISOString())}" title="${esc(absolute(epoch))}">${esc(label)}</time>`;
  }

  function mediaUrl(url, official = officialView()) {
    return /^\/api\/social\/media\/\d+$/.test(url) ? actorPath(url, official) : "";
  }
  function avatar(person, official = officialView()) {
    const steam = person.steam_avatar_url;
    const fallback = /^https:\/\/(?:[a-z0-9-]+\.)+steamstatic\.com\/[^\s\\"'<>]+$/i.test(steam) ? steam :
      person.official === true ? "/static/favicon.svg" : "";
    const src = mediaUrl(person.avatar_url, official) || fallback;
    const letter = Array.from(person.display_name || person.handle || "?")[0].toUpperCase();
    const image = src ? `<img alt="" src="${esc(src)}" data-fallback="${esc(fallback)}" referrerpolicy="no-referrer" loading="lazy">` : "";
    return `<span class="social-face" aria-hidden="true">${esc(letter)}${image}</span>`;
  }
  document.addEventListener("error", (event) => {
    const img = event.target;
    if (usingOfficial && img.isConnected && img.matches?.('img[src^="/api/social/media/"][src$="?as=nexo"]')) {
      // <img> no expone el JSON. Confirmar el motivo antes de retirar la cuenta.
      const code = performance.getEntriesByName(img.src, "resource").at(-1)?.responseStatus;
      if (code === 403 || !code) {
        actorRequest(new URL(img.src).pathname).catch((error) => {
          if (error.status === 403) showError(error);
        });
      }
    }
    if (!img.matches?.(".social-face img")) return;
    if (img.dataset.fallback && img.getAttribute("src") !== img.dataset.fallback) img.src = img.dataset.fallback;
    else img.remove();
  }, true);

  function saveLink(push = false, fromReport = false) {
    const link = new URL(location.href);
    const params = new URLSearchParams({ tab: "social", feed });
    if (handle) params.set("profile", handle);
    if (queue) params.set("reports", queue);
    if (postId) params.set("post", postId);
    if (tag) params.set("tag", tag);
    if (alertsView) params.set("alerts", "1");
    link.hash = params;
    if (push) history.pushState({ nexoBack: true, reportPost: fromReport ? postId : null }, "", link);
    else history.replaceState(history.state, "", link);
  }
  function readLink() {
    const params = new URLSearchParams(socialLink() ? location.hash.slice(1) : "");
    const tab = params.get("feed");
    feed = ["following", "recent"].includes(tab) ? tab : "foryou";
    postId = validId(Number(params.get("post"))) ? Number(params.get("post")) : 0;
    tag = !postId && params.get("tag") || "";
    alertsView = !tag && !postId && params.get("alerts") === "1";
    handle = !postId && !tag && !alertsView && params.get("profile") || "";
    targetComment = 0;
    focusComposer = false;
    returnAlert = alertsView ? history.state?.alertId || 0 : 0;
    returnCard = Number(history.state?.cardId) || 0;
    queue = !postId && !tag && !alertsView && !handle && moderate() && ["open", "resolved"].includes(params.get("reports")) ? params.get("reports") : "";
  }
  function marks(author) {
    return (author.official === true ? ' <span class="social-mark social-verified">Oficial</span>' : "") +
      (author.admin === true ? ' <span class="social-mark social-admin">Admin</span>' : "");
  }
  function identity(person) {
    return `${avatar(person)}<span><strong>${esc(person.display_name)}</strong>${marks(person)}</span>`;
  }
  function showAccounts() {
    const opening = accounts.hidden && !!officialAuthor;
    accounts.hidden = !officialAuthor;
    banner.hidden = !usingOfficial;
    if (!officialAuthor) return;
    $("#social-personal").setAttribute("aria-pressed", String(!usingOfficial));
    $("#social-official").setAttribute("aria-pressed", String(usingOfficial));
    put($("#social-personal .social-identity"), identity(personal));
    put($("#social-official .social-identity"), identity(officialAuthor));
    if (opening) checkOfficialCount();
  }
  const asActor = (label) => usingOfficial ? label + " como Nexo" : label;
  const editProfileLabel = () => usingOfficial ? "Editar perfil de Nexo" : "Editar mi perfil";
  const alertsLabel = () => usingOfficial ? "Avisos de Nexo" : "Avisos";
  function showSections() {
    const home = homeView();
    $("#social-heading").hidden = !tag && !alertsView && !postId;
    $("#social-heading h2").textContent = tag ? "#" + tag : alertsView ? alertsLabel() : "Publicación";
    $("#social-alerts-label").textContent = alertsLabel();
    $("#social-mine-label").textContent = usingOfficial ? "Perfil de Nexo" : "Mi perfil";
    $("#social-read-all").hidden = !alertsView;
    $("#social-alerts").setAttribute("aria-pressed", String(alertsView));
    thread.hidden = !postId || !posts.length;
    $("#social-back").hidden = home;
    $("#social-feed").hidden = !home;
    $("#social-queue").hidden = !queue;
    $("#social-profile").hidden = !profile;
    $("#social-mine").disabled = !me;
    $("#social-mine").hidden = !!profile && mine(profile);
    $("#social-reports").hidden = !moderate();
    $("#social-reports").setAttribute("aria-pressed", String(!!queue));
    for (const tab of $$("[data-feed]", root)) tab.setAttribute("aria-pressed", String(tab.dataset.feed === feed));
    for (const tab of $$("[data-queue]", root)) tab.setAttribute("aria-pressed", String(tab.dataset.queue === queue));
    showAccounts();
    if (!me) {
      compose.hidden = $("#social-reason").hidden = true;
      return;
    }
    const reason = $("#social-reason");
    reason.hidden = me.can_participate || !!queue || !thread.hidden;
    reason.textContent = me.participate_reason;
    compose.hidden = !me.can_participate;
    const commentReason = $("#social-comment-reason");
    commentReason.hidden = me.can_participate;
    commentReason.textContent = me.can_participate ? "" : me.participate_reason;
    updateCommentForm();
    put($("#social-avatar"), usingOfficial ? identity(me) : avatar(me));
    $("#social-comment-author").hidden = !usingOfficial;
    put($("#social-comment-author"), usingOfficial ? identity(me) : "");
    commentSubmit.textContent = usingOfficial ? "Comentar como Nexo" : "Comentar";
  }

  // En /me, official es el Author de Nexo. En perfiles y tarjetas es un booleano.
  function setAccount(account) {
    const hadSelector = !!officialAuthor;
    officialAuthor = account.can_act_as_official ? account.official : null;
    if (usingOfficial && (!officialAuthor || !account.acting_as_official)) {
      losePermission();
      return false;
    }
    me = { ...account, official: account.acting_as_official === true, participate_reason: localNotice(account.participate_reason) };
    if (!usingOfficial) personal = me;
    if (!officialAuthor && hadSelector) losePermission();
    return true;
  }
  function rememberAccount() {
    try {
      if (usingOfficial) sessionStorage.setItem("nexo-account", personal.steam64);
      else sessionStorage.removeItem("nexo-account");
    } catch { /* La selección sigue funcionando si el navegador bloquea el almacenamiento. */ }
  }
  function switchAccount(official, reload = true) {
    if (official === usingOfficial || (official && !officialAuthor)) return;
    usingOfficial = official;
    rememberAccount();
    actorSeq++;
    meSeq++;
    countSeq++;
    me = null;
    pendingLikes.clear();
    pendingReposts.clear();
    dialog.close();
    viewer.close();
    quoteDialog.close();
    const next = official ? officialComposer : personalComposer;
    compose.replaceWith(next);
    compose = next;
    targetComment = returnAlert = returnCard = 0;
    focusComposer = false;
    resetPage();
    renderAlertCount();
    if (active && reload) {
      root.querySelector("h1").focus();
      window.scrollTo(0, 0);
      load(true);
    }
  }
  function losePermission() {
    officialAuthor = officialUnread = null;
    officialCountSeq++;
    switchAccount(false);
    showAccounts();
    toast("Ya no puedes usar la cuenta oficial. Estás en tu cuenta.", true);
  }
  $("#social-personal").onclick = $("#social-return").onclick = () => switchAccount(false);
  $("#social-official").onclick = () => switchAccount(true);

  function resetPage() {
    seq++;
    publishedHere.clear();
    missingProfile = loaded = paged = reading = false;
    profile = cursor = null;
    posts = [];
    reports = [];
    comments = [];
    alerts = [];
    commentBody.value = "";
    commentForm.querySelector("[role=alert]").hidden = true;
    commentList.removeAttribute("aria-busy");
    put(commentList, "");
    more.hidden = true;
    list.removeAttribute("aria-busy");
    put(list, "");
    put(status, "Cargando…");
    showSections();
  }
  function navigate(next, push = false) {
    if (!active) {
      switchTab("social", false);
      active = true;
      // Desde otra pestaña del panel, «Volver» lleva al historial de avisos.
      if (push) {
        readLink();
        alertsView = true;
        saveLink();
      }
    }
    if (push) {
      const card = document.activeElement?.closest("[data-post], [data-report]");
      const cardId = Number(card?.dataset.post || card?.dataset.report) || 0;
      history.replaceState({ ...history.state, cardId, alertId: next.fromAlert || 0 }, "");
    }
    const fromReport = !!queue && !!next.post;
    postId = next.post || 0;
    tag = next.tag || "";
    alertsView = !!next.alerts;
    targetComment = next.comment || 0;
    focusComposer = !!next.compose;
    returnAlert = returnCard = 0;
    feed = next.feed || feed;
    handle = next.profile || "";
    queue = next.reports || "";
    saveLink(push, fromReport);
    resetPage();
    if (push) {
      root.querySelector("h1").focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
    return me ? readPage() : load(true);
  }
  $("#social-alerts").onclick = () => navigate({ alerts: true }, !alertsView);
  $("#social-mine").onclick = () => navigate({ profile: me.handle }, true);
  $("#social-reports").onclick = () => navigate({ reports: "open" }, !queue);
  $("#social-back").onclick = () => {
    if (history.state?.nexoBack) history.back();
    else { navigate({}); root.querySelector("h1").focus(); }
  };
  window.addEventListener("popstate", () => {
    if (!socialLink() || !allowedView("social")) return;
    if (!active) return switchTab("social");
    dialog.close();
    quoteDialog.close();
    viewer.close();
    readLink();
    resetPage();
    if (me) readPage();
    else load(true);
    root.querySelector("h1").focus({ preventScroll: true });
  });

  function showCount(count) {
    const badge = $("#social-count");
    badge.textContent = count;
    badge.classList.toggle("warn", count > 0);
    $("#social-reports .sr-only").textContent = count === 1 ? " abierta" : " abiertas";
  }
  async function refreshCount() {
    if (!moderate()) return;
    const ticket = ++countSeq;
    try {
      const page = await request("/api/social/reports?state=open");
      if (ticket === countSeq) showCount(page.reports.length);
    } catch (error) {
      if (ticket === countSeq) { showCount("—"); showError(error); }
    }
  }

  async function load(force = false) {
    if (!active) {
      active = true;
      readLink();
      saveLink();
      resetPage();
    }
    if (missingProfile || (!force && (document.hidden || $("dialog[open]") || reading || writing))) return;
    const ticket = ++meSeq, before = seq;
    try {
      const account = await actorRequest("/api/social/me");
      if (ticket !== meSeq || !active) return;
      const first = !personal;
      const previous = me;
      if (!setAccount(account)) return;
      const changed = previous && (previous.can_participate !== me.can_participate ||
        previous.participate_reason !== me.participate_reason);
      if (first) {
        let restore = false;
        try { restore = sessionStorage.getItem("nexo-account") === personal.steam64; } catch {}
        if (restore && officialAuthor) return switchAccount(true);
        if (restore) { rememberAccount(); losePermission(); }
      }
      showSections();
      if (changed && loaded) renderPage();
      if (before !== seq || (writing && loaded)) return;
      // No perder páginas, el foco de una tarjeta ni un menú abierto por el sondeo.
      const refresh = force || !loaded || (!paged && !list.contains(document.activeElement) &&
        !thread.contains(document.activeElement) && !root.querySelector('details[open], [aria-expanded="true"]') &&
        !$("dialog[open]") && window.scrollY < 120);
      if (queue !== "open" || !refresh) refreshCount();
      if (refresh) await readPage();
    } catch (error) {
      if (ticket !== meSeq) return;
      showLoadError(error);
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && active && !loaded && !reading) load(true);
  });

  function stop() {
    if (!active) return;
    active = false;
    seq++;
    countSeq++;
    meSeq++;
    officialCountSeq++;
    accounts.hidden = true;
    dialog.close();
    quoteDialog.close();
    viewer.close();
    // Un vídeo en marcha seguiría sonando en la sección escondida. Al volver, la página se hace de nuevo.
    for (const frame of root.querySelectorAll(".web-video iframe")) frame.remove();
    if (socialLink()) history.replaceState(null, "", location.pathname + location.search);
  }

  function pageUrl(path, after) {
    if (!after && !path.startsWith("/api/social/feed?")) return path;
    return path + (path.includes("?") ? "&" : "?") + "cursor=" + encodeURIComponent(after || "");
  }

  async function readPage(append = false, nextFeed = "") {
    const ticket = ++seq, snapshot = revision, version = alertVersion;
    const path = queue ? "/api/social/reports?state=" + queue :
      handle ? "/api/social/profiles/" + encodeURIComponent(handle) :
      postId ? "/api/social/posts/" + postId : tag ? "/api/social/tags/" + encodeURIComponent(tag) :
      alertsView ? "/api/social/alerts" : "/api/social/feed?tab=" + (nextFeed || feed);
    reading = true;
    const items = postId ? commentList : list;
    items.setAttribute("aria-busy", "true");
    list.setAttribute("aria-busy", "true");
    more.disabled = true;
    if (queue === "open") countSeq++;
    try {
      const after = append ? cursor : null;
      const read = (url) => actorRequest(url, undefined, "GET", officialView());
      const [page, detail] = postId ? await Promise.all([
        read(pageUrl(path + "/comments", after)), append ? null : read(path),
      ]) : [await read(pageUrl(path, after))];
      if (ticket !== seq) return;
      // Buscar el comentario de un aviso o denuncia, o el aviso al volver al historial.
      let multiplePages = append;
      const target = postId ? targetComment : returnAlert;
      const previous = append ? (postId ? comments : alertsView ? alerts : posts) :
        nextFeed ? [] : posts.filter((item) => publishedHere.has(item.id));
      const seen = new Set(previous.map((item) => item.id));
      const rows = [];
      const visited = new Set([after]);
      let batch = page, withoutNew = 0;
      while (!queue) {
        const before = rows.length;
        for (const row of postId ? batch.comments : alertsView ? batch.items : batch.posts) {
          if (seen.has(row.id)) continue;
          seen.add(row.id);
          rows.push(row);
        }
        withoutNew = rows.length === before ? withoutNew + 1 : 0;
        if (!batch.next_cursor || withoutNew >= MAX_PAGES_WITHOUT_NEW || (target ? seen.has(target) : rows.length)) break;
        if (visited.has(batch.next_cursor)) throw new Error("No se pudo avanzar a la siguiente página.");
        visited.add(batch.next_cursor);
        batch = await read(pageUrl(postId ? path + "/comments" : path, batch.next_cursor));
        if (ticket !== seq) return;
        multiplePages = true;
      }
      // Un sondeo anterior a una escritura no puede deshacerla.
      if (loaded && !append && !nextFeed && (writing || snapshot !== revision)) return;
      if (snapshot !== revision) return readPage(append, nextFeed);
      const firstNew = append ? items.childElementCount : 0;
      const firstComment = append && postId && rows[0];
      if (queue) {
        reports = page.reports;
        if (queue === "open") showCount(reports.length);
      } else if (postId) {
        if (detail) posts = [detail];
        // Un comentario recién enviado puede haber llegado antes que su página.
        comments = append ? comments.concat(rows).sort((a, b) => a.created_at - b.created_at || a.id - b.id) : rows;
      } else if (alertsView) {
        alerts = append ? alerts.concat(rows) : rows;
        if (version === alertVersion) setUnread(page.unread, usingOfficial);
      } else {
        // Al cambiar de pestaña con un reproductor activo, conservar la lista
        // hasta recibir la nueva. Si falla la lectura, la vista sigue siendo válida.
        if (nextFeed) {
          feed = nextFeed;
          publishedHere.clear();
          saveLink();
        }
        if (handle && !append) profile = page;
        if (tag && page.tag !== tag) { tag = page.tag; saveLink(); }
        posts = previous.concat(rows);
      }
      cursor = batch.next_cursor;
      paged = multiplePages;
      loaded = true;
      renderPage();
      if (firstComment) commentList.querySelector(`[data-comment="${firstComment.id}"]`)?.focus();
      else if (append && !rows.length && cursor) {
        more.disabled = false;
        more.focus();
      } else if (append) (items.children[firstNew] || items.lastElementChild)?.focus();
      else if (focusComposer) focusComments();
      else if (target) {
        const node = items.querySelector(postId ? `[data-comment="${target}"]` : `[data-alert="${target}"]`);
        (node || $("#social-heading h2")).focus();
        node?.scrollIntoView({ block: "center" });
        if (!node && postId && !cursor) toast("Ese comentario ya no está disponible.");
      } else if (returnCard) {
        const key = queue ? "report" : "post";
        list.querySelector(`[data-${key}="${returnCard}"]`)?.focus();
      }
      focusComposer = false;
      targetComment = returnAlert = returnCard = 0;
    } catch (error) {
      if (ticket !== seq) return;
      if ((handle || postId) && error.status === 404) {
        resetPage();
        missingProfile = true;
      }
      showLoadError(error);
    } finally {
      if (ticket === seq) {
        reading = false;
        list.removeAttribute("aria-busy");
        items.removeAttribute("aria-busy");
        more.disabled = false;
      }
    }
  }
  more.onclick = () => readPage(true);

  function cardFocus(container) {
    const active = document.activeElement;
    const card = container.contains(active) && active.closest("article");
    if (!card) return;
    // Los controles no tienen id y una tarjeta puede repetir el mismo enlace.
    const attr = ["data-action", "data-detail", "data-photo", "data-profile", "data-tag", "data-video", "href"]
      .find((name) => active.hasAttribute(name));
    const selector = attr ? `${active.localName}[${attr}="${CSS.escape(active.getAttribute(attr))}"]` : active.localName;
    const index = [...card.querySelectorAll(selector)].indexOf(active);
    return { active, card, selector, index };
  }

  // Sacar un iframe del documento lo reinicia. Si hay vídeo en marcha, renovar
  // alrededor de su caja y conservarla solo para el mismo id y el mismo texto.
  function renderCards(container, html) {
    if (container.renderedHTML === html) return;
    if (!container.querySelector(".web-video iframe")) return put(container, html);
    const focus = cardFocus(container);
    const template = document.createElement("template");
    put(template, html);
    const key = (card) => card.dataset.post || card.dataset.comment;
    const playing = new Map([...container.children].filter((card) => card.querySelector(".web-video iframe"))
      .map((card) => [key(card), card]));
    const rows = [...template.content.children].map((fresh) => {
      const current = playing.get(key(fresh));
      const videos = fresh.querySelector(":scope > .web-videos");
      if (!current || !videos || current.querySelector(".social-text").textContent !==
          fresh.querySelector(".social-text").textContent) return fresh;
      const keep = current.querySelector(":scope > .web-videos");
      current.className = fresh.className;
      for (const child of [...current.childNodes]) if (child !== keep) child.remove();
      let before = keep;
      for (const child of [...fresh.childNodes]) {
        if (child === videos) before = null;
        else current.insertBefore(child, before);
      }
      return current;
    });
    const retained = new Set(rows);
    for (const child of [...container.childNodes]) if (!retained.has(child)) child.remove();
    rows.forEach((card, index) => {
      const at = container.children[index] || null;
      if (card === at) return;
      if (card.isConnected && container.moveBefore) container.moveBefore(card, at);
      else container.insertBefore(card, at);
    });
    container.renderedHTML = html;
    if (focus && !focus.active.isConnected) {
      const card = rows.find((row) => key(row) === key(focus.card));
      const target = card?.querySelectorAll(focus.selector)[focus.index];
      recoverFocus(target?.getClientRects().length && !target.disabled ? target : card);
    }
  }
  function renderPage() {
    showSections();
    if (profile) put($("#social-profile"), profileCard(profile));
    renderCards(list, queue ? reports.map(reportCard).join("") : alertsView ? alerts.map((item) => alertCard(item)).join("") : posts.map(postCard).join(""));
    if (postId) renderCards(commentList, comments.map(commentCard).join(""));
    more.hidden = !cursor;
    let empty = "";
    if (postId && posts.length && !comments.length) empty = "Aún no hay comentarios.";
    if (!list.childElementCount) {
      if (queue) empty = queue === "open" ? "No hay denuncias abiertas." : "Aún no hay denuncias resueltas.";
      else if (alertsView) empty = usingOfficial ? "Nexo aún no tiene avisos." : "Aún no tienes avisos.";
      else if (postId) empty = "Esta publicación ya no está disponible.";
      else if (tag) empty = "Todavía no hay publicaciones con esta etiqueta.";
      else if (profile) empty = "Todavía no hay publicaciones.";
      else if (feed === "foryou") empty = '<p>Aún no hay publicaciones para ti.</p><button class="button" data-feed="recent">Ver Recientes</button>';
      else if (feed === "following") empty = `<p>${me.following ? "Todavía no hay publicaciones de las personas que sigues." :
        "Sigue a otros jugadores para ver aquí sus publicaciones."}</p><button class="button" data-feed="recent">Ver Recientes</button>`;
      else empty = "Aún no hay publicaciones en Nexo.";
    }
    put(status, cursor ? "" : empty);
  }

  function participantAttrs(account = me) {
    return account.can_participate ? "" : `disabled title="${esc(account.participate_reason)}"`;
  }
  function reportOption(author) {
    if (mine(author) || author.steam64 === personal.steam64) return "";
    return `<button data-action="report" ${participantAttrs(personal)}>Denunciar</button>`;
  }
  function authorLink(author) {
    return `<button type="button" class="social-author" data-profile="${esc(author.handle)}">
      ${avatar(author)}<span><strong>${esc(author.display_name)}</strong>${marks(author)} <span class="social-handle">@${esc(author.handle)}</span></span>
    </button>`;
  }
  function photoSize({ width, height }) {
    if (!Number.isInteger(width) || width <= 0 || !Number.isInteger(height) || height <= 0) return "";
    return ` width="${esc(width)}" height="${esc(height)}"`;
  }
  function linkedText({ body, mentions = [] }, tags = false) {
    const videos = new Map();
    const handles = new Map(mentions.map((m) => [m.handle, m.current_handle]));
    const html = webLinks(body, (part) => socialTokens(part, handles, tags), videos);
    return `<p class="social-text" dir="auto">${html}</p>${videoCards(videos)}`;
  }
  function socialTokens(body, handles, tags) {
    const tokens = /(?<![\p{L}\p{N}_])@([A-Za-z0-9_]{3,20})(?![\p{L}\p{N}_])|(?<![\p{L}\p{N}_#])#([\p{L}\p{N}_]{1,50})(?![\p{L}\p{N}_])/gu;
    let html = "", start = 0;
    for (const match of body.matchAll(tokens)) {
      html += esc(body.slice(start, match.index));
      const [word, written, hashtag] = match;
      const profile = written && handles.get(written.toLowerCase());
      if (profile) html += textLink("profile", profile, word);
      else if (tags && hashtag && /\p{L}/u.test(hashtag)) html += textLink("tag", hashtag, word);
      else html += esc(word);
      start = match.index + word.length;
    }
    return html + esc(body.slice(start));
  }
  function textLink(key, value, label) {
    const hash = new URLSearchParams({ tab: "social", feed, [key]: value });
    return `<a href="#${esc(hash)}" data-${key}="${esc(value)}">${esc(label)}</a>`;
  }
  function photosHtml(media) {
    if (!media.length) return "";
    const pictures = media.map((photo, i) => `<button type="button" class="social-photo" data-photo="${i}"
      aria-label="Ampliar foto ${i + 1}${photo.alt ? ": " + esc(photo.alt) : ""}">
      <img src="${esc(mediaUrl(photo.url))}"${photoSize(photo)} loading="lazy" alt="${esc(photo.alt)}"></button>`).join("");
    return `<div class="social-photos social-grid-${esc(media.length)}">${pictures}</div>`;
  }
  function quoteCard(quote, preview = false) {
    if (!quote) return "";
    if (quote.unavailable) return '<p class="social-quote muted">Esta publicación ya no está disponible.</p>';
    const { author } = quote;
    return `<div class="social-quote">
      <div class="social-row">${avatar(author)}<span><strong>${esc(author.display_name)}</strong>${marks(author)}
        <span class="social-handle">@${esc(author.handle)}</span></span>
        <span class="social-time">${dateTag(quote.created_at)}</span></div>
      ${quote.body ? `<p class="social-text" dir="auto">${webLinks(quote.body)}</p>` : ""}
      ${preview ? "" : `<button class="social-quote-open" data-detail="${esc(quote.id)}" aria-label="Ver publicación de @${esc(author.handle)}"></button>`}
      ${photosHtml(quote.media)}
    </div>`;
  }
  function optionsMenu(item, comment = false) {
    const { author } = item;
    const options = [
      !comment && mine(author) ? `<button data-action="edit" ${participantAttrs()}>Editar</button>` : "",
      item.can_moderate && moderate() ? `<button data-action="hide">${item.hidden ? "Mostrar" : "Ocultar"}</button>` : "",
      reportOption(author),
      item.can_delete ? '<button data-action="delete">Borrar</button>' : "",
    ].join("");
    if (!options) return "";
    return `<details class="social-menu" name="social-menu">
      <summary aria-label="${comment ? "Opciones del comentario" : "Más opciones"}">${icon("move")}</summary>
      <div>${options}</div>
    </details>`;
  }
  function postCard(post) {
    const { author, media, reposted_by: sharer, comment_count: replies = 0, repost_count: shares = 0 } = post;
    return `<article class="card social-post${post.hidden ? " social-hidden" : ""}" data-post="${esc(post.id)}" tabindex="-1">
      ${post.pinned ? `<div class="social-shared social-pinned">${icon("flag")}<span>Fijado${marks(author)}</span></div>` :
        sharer ? `<div class="social-shared">${icon("repost")}<span>${textLink("profile", sharer.handle, sharer.display_name)}${marks(sharer)} ha compartido</span>${dateTag(post.reposted_at)}</div>` : ""}
      <div class="social-row">
        ${authorLink(author)}
        <button class="social-time" data-detail="${esc(post.id)}" title="Ver publicación"
          aria-label="Ver publicación del ${esc(absolute(post.created_at))}${post.edited_at ? ", editada" : ""}">${dateTag(post.created_at)}${post.edited_at ? " · editado" : ""}</button>
        ${optionsMenu(post)}
      </div>
      ${post.hidden ? '<p class="social-label">Oculto por moderación</p>' : ""}
      ${post.body ? linkedText(post, true) : ""}
      ${photosHtml(media)}${quoteCard(post.quote)}
      <div class="social-actions">
        <button data-action="comment" aria-label="${asActor("Comentar")}, ${esc(replies)}">${icon("chat")}${esc(replies)}</button>
        ${usingOfficial && reportThread() ? '<button class="button" data-action="open-official">Abrir como Nexo</button>' : `
        <div class="social-share">
          <button data-action="share" aria-haspopup="true" aria-expanded="false" aria-pressed="${!!post.reposted_by_me}"
              aria-label="${asActor("Compartir")}, ${esc(shares)}" ${pendingReposts.has(post.id) ? "disabled" : participantAttrs()}>${icon("repost")}<span>${esc(shares)}</span></button>
          <div class="social-share-options" role="menu" aria-label="${asActor("Compartir")}" hidden>
            <button role="menuitem" data-action="repost" ${participantAttrs()}>${asActor(post.reposted_by_me ? "Dejar de compartir" : "Compartir")}</button>
            <button role="menuitem" data-action="quote" ${participantAttrs()}>${asActor("Citar")}</button>
          </div>
        </div>
        <button class="social-like" data-action="like" aria-label="${asActor("Me gusta")}, ${esc(post.like_count)}"
              aria-pressed="${!!post.liked_by_me}" ${pendingLikes.has(post.id) ? "disabled" : participantAttrs()}>${icon("heart")}<span>${esc(post.like_count)}</span></button>`}
        ${post.quote_count ? `<span class="meta">${esc(post.quote_count)} ${post.quote_count === 1 ? "cita" : "citas"}</span>` : ""}
      </div>
    </article>`;
  }

  function profileCard(person) {
    const muted = person.muted_until * 1000 > Date.now();
    const actions = mine(person) ? `<button class="button" data-action="profile">${editProfileLabel()}</button>` :
      `<button class="button${person.followed_by_me ? "" : " accent"}" data-action="follow"
          aria-pressed="${!!person.followed_by_me}" ${participantAttrs()}>${asActor(person.followed_by_me ? "Siguiendo" : "Seguir")}</button>
       ${moderate() && !person.official && person.steam64 !== personal.steam64 ? `<button class="button" data-action="${muted ? "unmute" : "mute"}">${muted ? "Quitar silencio" : "Silenciar"}</button>` : ""}`;
    return `<article class="card social-person">
      <div class="social-row">${avatar(person)}
        <div><h2>${esc(person.display_name)}${marks(person)}</h2><span class="social-handle">@${esc(person.handle)}</span></div>
        <div class="social-tools">${actions}</div>
      </div>
      ${person.bio ? `<p class="social-text" dir="auto">${esc(person.bio)}</p>` : ""}
      ${muted && (mine(person) || moderate()) ? `<p class="social-label">Silencio hasta el ${esc(absolute(person.muted_until))}</p>` : ""}
      <dl><div><dt>Publicaciones</dt><dd>${esc(person.posts_count)}</dd></div>
        <div><dt>Seguidores</dt><dd>${esc(person.followers)}</dd></div>
        <div><dt>Siguiendo</dt><dd>${esc(person.following)}</dd></div></dl>
    </article>`;
  }

  function reportCard(report) {
    const comment = report.kind === "comment", post = comment ? report.comment : report.post;
    const label = comment ? "comentario" : "publicación";
    const parent = report.post;
    const context = parent.hidden ? "Publicación oculta" : parent.body || "Publicación sin texto";
    return `<article class="card social-report" data-report="${esc(report.id)}" tabindex="-1">
      <span class="badge build">${comment ? "Comentario" : "Publicación"}</span>
      <div class="social-row">${authorLink(post.author)}<span class="social-time">${dateTag(post.created_at)}</span></div>
      ${post.deleted ? `<p class="social-label">${comment ? "Comentario borrado" : "Publicación borrada"}</p>` : post.hidden ? '<p class="social-label">Oculto por moderación</p>' : ""}
      <p class="social-text" dir="auto">${esc(post.body) || "Publicación sin texto"}</p>
      ${comment ? (report.post.deleted ? '<p class="meta">Publicación borrada</p>' :
        `<p class="meta social-report-context">En la publicación de @${esc(parent.author.handle)}${marks(parent.author)} · ${esc(context)}</p>
        <button class="button" data-detail="${esc(report.post_id)}"${post.deleted ? "" : ` data-comment="${esc(report.comment_id)}"`}>Ver publicación</button>`) :
        post.deleted ? "" : '<button class="button" data-action="view">Ver publicación</button>'}
      <div class="social-reason">
        <p class="meta">Denuncia de ${linkedPlayers(report.reporter, "reporter:" + report.id)} · ${dateTag(report.created_at)}</p>
        <p class="social-text" dir="auto">${esc(report.reason)}</p>
        ${report.resolved_at ? `<p class="meta">Resuelta por ${linkedPlayers(report.resolved_by, "resolver:" + report.id)} · ${dateTag(report.resolved_at)}</p>
          <p class="social-text" dir="auto">${esc(report.resolution)}</p>` : ""}
      </div>
      ${queue === "open" ? `<div class="social-tools">
        ${post.deleted || report.post.deleted ? "" : `<button class="button" data-action="hide">${post.hidden ? "Mostrar" : "Ocultar"} ${label}</button>
          <button class="button danger" data-action="delete">Borrar ${label}</button>`}
        ${post.author.official || post.author.steam64 === personal.steam64 ? "" : '<button class="button" data-action="mute">Silenciar autor</button>'}
        <button class="button accent" data-action="resolve">Resolver</button>
      </div>` : ""}
    </article>`;
  }

  viewer.addEventListener("close", () => {
    if (!viewer.open) viewer.querySelector("img").removeAttribute("src");
  });
  viewer.addEventListener("click", (event) => {
    if (event.target === viewer) viewer.close();
  });
  function viewPhotos(media, index, opener, official = officialView()) {
    const image = viewer.querySelector("img");
    const caption = $("#social-caption"), controls = viewer.querySelector(".social-tools");
    const [prev, next] = $$("button", controls);
    const counter = controls.querySelector("[role=status]");
    controls.hidden = media.length < 2;
    const change = (step) => {
      index = (index + step + media.length) % media.length;
      image.alt = media[index].alt || "";
      image.src = mediaUrl(media[index].url, official);
      caption.textContent = image.alt;
      caption.hidden = !image.alt;
      counter.textContent = controls.hidden ? "" : (index + 1) + " de " + media.length;
    };
    prev.onclick = () => change(-1);
    next.onclick = () => change(1);
    viewer.onkeydown = (event) => {
      if (controls.hidden || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      change(event.key === "ArrowRight" ? 1 : -1);
    };
    change(0);
    showDialog(viewer, opener);
  }

  // La CSP del panel admite fotos del propio panel y Steam. Las miniaturas
  // locales se dibujan en canvas, sin pedir excepciones para data: o blob:.
  async function reducePhoto(file, maxSide, maxMiB) {
    let bitmap;
    try {
      bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    } catch {
      throw new Error("No se pudo leer la imagen. Prueba con un archivo JPG, PNG o WebP.");
    }
    const canvas = document.createElement("canvas");
    try {
      const ratio = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
      canvas.width = Math.max(1, Math.round(bitmap.width * ratio));
      canvas.height = Math.max(1, Math.round(bitmap.height * ratio));
      const ctx = canvas.getContext("2d");
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    } finally {
      bitmap.close();
    }
    const thumb = document.createElement("canvas");
    thumb.width = thumb.height = 144;
    thumb.setAttribute("aria-hidden", "true");
    const edge = Math.min(canvas.width, canvas.height);
    thumb.getContext("2d").drawImage(canvas, (canvas.width - edge) / 2, (canvas.height - edge) / 2, edge, edge, 0, 0, 144, 144);
    const encode = (type, quality) => new Promise((resolve) => canvas.toBlob(resolve, type, quality));
    let type = "image/webp";
    for (const quality of [0.85, 0.75, 0.65, 0.55, 0.45]) {
      let blob = await encode(type, quality);
      // Si el navegador sustituye WebP por PNG, continuar la reducción en JPEG.
      if (type === "image/webp" && blob?.type !== "image/webp") {
        type = "image/jpeg";
        blob = await encode(type, quality);
      }
      if (blob?.type !== type || !blob.size) throw new Error("No se pudo guardar la foto en WebP ni en JPEG.");
      if (blob.size > maxMiB * 1024 * 1024) continue;
      const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = () => reject(new Error("No se ha podido preparar la foto."));
        reader.readAsDataURL(blob);
      });
      return { data, thumb };
    }
    throw new Error(`La foto sigue superando los ${maxMiB} MiB. Prueba con una imagen más pequeña.`);
  }

  function setupHandles(input, update) {
    const options = document.createElement("div");
    options.className = "mention-options social-options";
    options.id = input.id + "-options";
    options.setAttribute("role", "listbox");
    options.setAttribute("aria-label", "Personas");
    options.hidden = true;
    input.after(options);
    const progress = document.createElement("div");
    progress.className = "social-mention-status";
    progress.setAttribute("role", "status");
    input.closest("form").querySelector(".social-tools").before(progress);
    input.setAttribute("aria-controls", options.id);
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    setupMentionOptions(input, options, async (query) => {
      const result = await actorRequest("/api/social/handles?q=" + encodeURIComponent(query)).catch((error) => {
        if (error.status === 403) showError(error);
        throw error;
      });
      return result.items.slice(0, 8).map((person) => ({ ...person, name: person.handle }));
    }, {
      remote: true, onChoose: update,
      async resolveName(person, room) {
        if (person.has_profile !== false) return;
        input.setAttribute("aria-busy", "true");
        progress.textContent = "Preparando la mención…";
        update();
        try {
          const { profile } = await actorRequest("/api/social/mention-profiles", { steam64: person.steam64 }, "POST");
          if (profile.handle.length > room) throw new Error("No queda espacio para la mención.");
          return profile.handle;
        } catch (error) {
          const message = showError(error);
          if (message && quoteDialog.open && quoteDialog.contains(input)) {
            const alert = quoteDialog.querySelector("[role=alert]");
            alert.textContent = message;
            alert.hidden = false;
          }
        } finally {
          input.removeAttribute("aria-busy");
          progress.textContent = "";
          update();
        }
      },
      renderOption(person) {
        const node = document.createElement("span");
        node.className = "social-row";
        const detail = person.has_profile === false ?
          `${person.matched_name ? ` <span class="social-handle">· antes «${esc(person.matched_name)}»</span>` : ""} <span class="secondary">Aún no ha entrado en Nexo</span>` :
          ` <span class="social-handle">@${esc(person.handle)}</span>`;
        put(node, `${avatar(person)}<span><strong>${esc(person.display_name)}</strong>${marks(person)}${detail}</span>`);
        return node;
      },
    });
  }

  // Partir de la misma plantilla vacía, sin compartir el borrador ni las fotos.
  const composerTemplate = compose.cloneNode(true);
  function openQuote(post, opener) {
    const form = composerTemplate.cloneNode(true);
    form.id = "quote-compose";
    for (const field of $$("[id]", form)) field.id = field.id.replace("social-", "quote-");
    form.querySelector("textarea").setAttribute("aria-describedby", "quote-length");
    form.hidden = false;
    const source = $("#social-source");
    put(source, quoteCard(post, true));
    source.onclick = (event) => {
      const photo = event.target.closest("[data-photo]");
      if (photo) viewPhotos(post.media, Number(photo.dataset.photo), photo);
    };
    quoteDialog.querySelector("[role=alert]").hidden = true;
    source.after(form);
    put($("#quote-avatar"), usingOfficial ? identity(me) : avatar(me));
    setupComposer(form, post);
    quoteDialog.addEventListener("close", () => { form.remove(); source.onclick = null; }, { once: true });
    showDialog(quoteDialog, opener);
    form.querySelector("textarea").focus();
  }
  function submitShortcut(form, button) {
    return (event) => {
      if (event.isComposing || event.defaultPrevented || event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) return;
      event.preventDefault();
      if (!event.repeat && !button.disabled) form.requestSubmit();
    };
  }
  function setupComposer(compose, quote = null, official = usingOfficial) {
    const field = (name) => compose.querySelector("#" + (quote ? "quote-" : "social-") + name);
    const body = field("body"), files = field("files"), publish = field("publish");
    const add = field("add"), previews = field("previews"), photos = [];
    let preparing = false, uploading = false;
    function composerError(error) {
      const message = showError(error);
      if (quote && compose.isConnected) {
        const alert = quoteDialog.querySelector("[role=alert]");
        alert.hidden = false;
        alert.textContent = message;
      }
    }
    function updateComposer() {
      const counter = field("length");
      counter.textContent = body.value.length + "/2000";
      counter.classList.toggle("warn", body.value.length >= 1800);
      field("total").textContent = photos.length + "/" + MAX_PHOTOS;
      add.disabled = preparing || uploading || photos.length >= MAX_PHOTOS;
      publish.disabled = preparing || uploading || body.hasAttribute("aria-busy") || (!body.value.trim() && !photos.length);
      publish.textContent = uploading ? "Publicando…" : preparing ? "Preparando…" :
        official ? (quote ? "Citar como Nexo" : "Publicar como Nexo") : "Publicar";
      compose.querySelector("fieldset").disabled = uploading;
      compose.setAttribute("aria-busy", String(preparing || uploading));
      publish.setAttribute("aria-busy", String(uploading));
    }
    function addPreview(photo) {
      const row = document.createElement("div");
      const label = document.createElement("label");
      label.className = "field";
      const prompt = document.createElement("span");
      prompt.className = "sr-only";
      prompt.textContent = "Texto alternativo (opcional)";
      const alt = document.createElement("input");
      alt.maxLength = 300;
      alt.placeholder = prompt.textContent;
      label.append(prompt, alt);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "icon-button";
      remove.setAttribute("aria-label", "Quitar foto");
      put(remove, icon("close"));
      remove.onclick = () => {
        photos.splice(photos.indexOf(photo), 1);
        row.remove();
        updateComposer();
        add.focus();
      };
      photo.alt = alt;
      photos.push(photo);
      row.append(photo.thumb, label, remove);
      previews.append(row);
    }
    async function addPhotos(selection) {
      if (!selection.length) return;
      if (uploading || preparing) return toast("Espera a que se preparen las fotos.", true);
      const room = MAX_PHOTOS - photos.length;
      if (selection.length > room) toast("Puedes añadir hasta 6 fotos por publicación.", true);
      preparing = true;
      updateComposer();
      // Una decodificación a la vez, también si se arrastran seis fotos grandes.
      for (const file of selection.slice(0, room)) {
        try { addPreview(await reducePhoto(file, 2048, 4)); }
        catch (error) { composerError(error); }
      }
      preparing = false;
      updateComposer();
    }
    setupHandles(body, updateComposer);
    body.oninput = updateComposer;
    body.onkeydown = submitShortcut(compose, publish);
    add.onclick = () => files.click();
    files.onchange = () => {
      addPhotos([...files.files]);
      files.value = "";
    };
    compose.ondragover = (event) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      compose.classList.add("social-dropping");
    };
    compose.ondragleave = (event) => {
      if (!compose.contains(event.relatedTarget)) compose.classList.remove("social-dropping");
    };
    compose.ondrop = (event) => {
      event.preventDefault();
      compose.classList.remove("social-dropping");
      addPhotos([...event.dataTransfer.files]);
    };
    compose.onpaste = (event) => {
      const images = [...event.clipboardData.files].filter((file) => file.type.startsWith("image/"));
      if (!images.length) return;
      event.preventDefault();
      addPhotos(images);
    };
    compose.onsubmit = async (event) => {
      event.preventDefault();
      if (publish.disabled || !me?.can_participate || !compose.isConnected || official !== usingOfficial) return;
      const origin = feed;
      uploading = true;
      writing++;
      updateComposer();
      try {
        const media = photos.map((photo) => ({ data: photo.data, alt: photo.alt.value }));
        const data = { body: body.value, media };
        if (quote) data.quote_of = quote.id;
        const post = await write("/api/social/posts", data);
        body.value = "";
        photos.length = 0;
        previews.replaceChildren();
        const here = quote && compose.isConnected && quoteDialog.open;
        const original = quote && posts.find((p) => p.id === quote.id);
        if (original) original.quote_count = (original.quote_count || 0) + 1;
        if (active && homeView() && feed === origin) {
          if (feed === "foryou") publishedHere.add(post.id);
          posts = [post, ...posts.filter((item) => item.id !== post.id)];
          renderPage();
          if (here) quoteDialog.opener = list.firstElementChild;
          else if (!quote) list.firstElementChild.focus();
        } else if (active && original) {
          renderPage();
          if (here) quoteDialog.opener = list.querySelector(`[data-post="${original.id}"] [data-action=share]`);
        }
        if (here) quoteDialog.close();
        toast("Publicación enviada.");
      } catch (error) {
        composerError(error);
      } finally {
        writing--;
        uploading = false;
        updateComposer();
      }
    };
    updateComposer();
  }
  // Mantener separados los borradores y las fotos de las dos cuentas.
  const personalComposer = compose, officialComposer = composerTemplate.cloneNode(true);
  setupComposer(compose);
  setupComposer(officialComposer, null, true);

  // Cada envío conserva los campos y el error del servidor si hay que corregirlo.
  function openForm(title, html, label, opener, save, danger = false) {
    const form = dialog.querySelector("form"), fields = $("#social-fields");
    const submit = form.querySelector("[type=submit]");
    $("#social-title").textContent = title;
    dialog.querySelector("[role=alert]").hidden = true;
    put(fields, "");
    put(fields, html);
    fields.disabled = submit.disabled = false;
    submit.className = danger ? "button danger-primary" : "button accent";
    submit.textContent = label;
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      const data = Object.fromEntries(new FormData(form));
      const current = form.onsubmit;
      fields.disabled = submit.disabled = true;
      writing++;
      try {
        await save(data);
        if (form.onsubmit === current) dialog.close();
      } catch (error) {
        showError(error, form.onsubmit === current);
      } finally {
        writing--;
        if (form.onsubmit === current) fields.disabled = submit.disabled = false;
      }
    };
    showDialog(dialog, opener);
    (fields.querySelector("input:not([type=file]), textarea") || form.querySelector(".dialog-foot [data-close]")).focus();
    return submit;
  }

  function editProfile(opener) {
    const next = me.handle_changed_at && me.handle_changed_at + 30 * 86400;
    let photo = null, clear = false, avatarError = "";
    const submit = openForm(editProfileLabel(), `
      <div class="social-tools">
        <span id="social-preview-avatar">${avatar(me)}</span>
        <input type="file" id="social-avatar-file" accept="image/*" hidden>
        <button type="button" class="button" id="social-new-avatar">Cambiar foto</button>
        <button type="button" class="button" id="social-steam">${usingOfficial ? "Usar el logo de Nexo" : "Usar la de Steam"}</button>
      </div>
      <label class="field">Nombre visible
        <input name="display_name" required minlength="1" maxlength="40" value="${esc(me.display_name)}">
      </label>
      <label class="field">Usuario (@)
        ${usingOfficial ? `<input name="handle" readonly value="${esc(me.handle)}" aria-describedby="social-handle-note">
        <small id="social-handle-note">El usuario oficial (@nexo) no se puede cambiar.</small>` : `
        <input name="handle" required minlength="3" maxlength="20" pattern="[a-z0-9_]{3,20}" autocapitalize="none"
          title="De 3 a 20 caracteres. Solo minúsculas, números y guion bajo."
          spellcheck="false" value="${esc(me.handle)}" aria-describedby="social-handle-note">
        <small id="social-handle-note">De 3 a 20 caracteres. Solo minúsculas, números y guion bajo.
          Puedes cambiarlo una vez cada 30 días.${next * 1000 > Date.now() ? " Próximo cambio a partir del " + esc(absolute(next)) + "." : ""}</small>`}
      </label>
      <label class="field">Biografía<textarea name="bio" maxlength="300" rows="3">${esc(me.bio)}</textarea></label>`,
    "Guardar", opener, async (data) => {
      data.display_name = data.display_name.trim();
      if (!data.display_name) throw new Error("Escribe un nombre visible.");
      if (usingOfficial || data.handle === me.handle) delete data.handle;
      if (clear) data.avatar_clear = true;
      else if (photo) data.avatar = photo.data;
      const updated = await write("/api/social/me", data, "PATCH");
      meSeq++;
      if (!setAccount(updated)) return;
      if (profile && mine(profile)) {
        handle = updated.handle;
        saveLink();
        profile = me;
        for (const post of posts) {
          if (mine(post.author)) post.author = me;
          if (post.reposted_by && mine(post.reposted_by)) post.reposted_by = me;
          if (post.quote?.author && mine(post.quote.author)) post.quote.author = me;
        }
        renderPage();
        dialog.opener = $("#social-profile [data-action=profile]");
      }
      toast("Perfil actualizado.");
    });
    const input = $("#social-avatar-file"), preview = $("#social-preview-avatar");
    const change = $("#social-new-avatar"), steam = $("#social-steam");
    const alert = dialog.querySelector("[role=alert]");
    function clearAvatarError() {
      if (!avatarError) return;
      if (alert.textContent === avatarError) alert.hidden = true;
      if ($("#toast").textContent === avatarError) put($("#toast"), "");
      avatarError = "";
    }
    change.onclick = () => input.click();
    steam.onclick = () => {
      clearAvatarError();
      clear = true;
      photo = null;
      preview.replaceChildren();
      const backup = document.createElement("span");
      put(backup, avatar({ ...me, avatar_url: null }));
      preview.append(backup);
    };
    input.onchange = async () => {
      if (!input.files.length) return;
      submit.disabled = steam.disabled = change.disabled = true;
      try {
        photo = await reducePhoto(input.files[0], 512, 2);
        if (!input.isConnected) return;
        clearAvatarError();
        clear = false;
        preview.replaceChildren(photo.thumb);
      } catch (error) {
        avatarError = showError(error, input.isConnected);
      } finally {
        input.value = "";
        if (input.isConnected) submit.disabled = steam.disabled = change.disabled = false;
      }
    };
  }

  function muteDialog(author, opener) {
    openForm("Silenciar a @" + author.handle, `
      <label class="field">Horas<input name="hours" type="number" min="0.01" step="any" max="8760" value="24" required></label>
      <label class="field">Motivo<textarea name="reason" maxlength="300" required></textarea></label>`,
    "Silenciar", opener, async (data) => {
      const updated = await write("/api/social/mute/" + encodeURIComponent(author.handle),
        { hours: Number(data.hours), reason: data.reason.trim() });
      if (profile?.steam64 === author.steam64) {
        profile.muted_until = updated.muted_until;
        renderPage();
        dialog.opener = $("#social-profile [data-action=unmute]");
      }
      toast("Cuenta silenciada hasta el " + absolute(updated.muted_until) + ".");
    });
  }

  async function profileAction(button, action) {
    const person = profile;
    if (action === "profile") return editProfile(button);
    if (action === "mute") return muteDialog(person, button);
    const target = encodeURIComponent(person.handle);
    button.disabled = true;
    writing++;
    try {
      if (action === "follow") {
        const result = await write("/api/social/follow/" + target, undefined, person.followed_by_me ? "DELETE" : "POST");
        if (result.following !== person.followed_by_me) me.following = Math.max(0, me.following + (result.following ? 1 : -1));
        person.followers = result.followers;
        person.followed_by_me = result.following;
      } else if (action === "unmute") {
        const result = await write("/api/social/mute/" + target, undefined, "DELETE");
        person.muted_until = result.muted_until;
        toast("Silencio retirado.");
      }
      if (profile === person) {
        renderPage();
        $("#social-profile [data-action=" + (action === "unmute" ? "mute" : action) + "]")?.focus({ preventScroll: true });
      }
    } catch (error) { showError(error); }
    finally { writing--; button.disabled = false; }
  }

  function commentCard(comment) {
    const { author } = comment;
    return `<article class="card social-comment${comment.hidden ? " social-hidden" : ""}" data-comment="${esc(comment.id)}" tabindex="-1">
      <div class="social-row">
        ${authorLink(author)}<span class="social-time">${dateTag(comment.created_at)}</span>
        ${optionsMenu(comment, true)}
      </div>
      ${comment.hidden ? '<p class="social-label">Oculto por moderación</p>' : ""}
      ${linkedText(comment)}
    </article>`;
  }
  function focusComments() {
    (commentBody.disabled ? $("#social-comments-title") : commentBody).focus();
  }
  const commentSubmit = commentForm.querySelector("[type=submit]");
  function updateCommentForm() {
    const counter = $("#social-comment-length");
    counter.textContent = commentBody.value.length + "/1000";
    counter.classList.toggle("warn", commentBody.value.length >= 900);
    commentBody.disabled = !me?.can_participate || commentForm.hasAttribute("aria-busy");
    commentSubmit.disabled = commentBody.disabled || commentBody.hasAttribute("aria-busy") || !commentBody.value.trim();
  }
  setupHandles(commentBody, updateCommentForm);
  commentBody.oninput = updateCommentForm;
  commentBody.onkeydown = submitShortcut(commentForm, commentSubmit);
  function adjustComments(delta) {
    const post = posts[0];
    post.comment_count = Math.max(0, post.comment_count + delta);
    renderPage();
  }
  commentForm.onsubmit = async (event) => {
    event.preventDefault();
    if (!postId || commentSubmit.disabled) return;
    const id = postId, alert = commentForm.querySelector("[role=alert]");
    alert.hidden = true;
    writing++;
    commentForm.setAttribute("aria-busy", "true");
    updateCommentForm();
    try {
      const comment = await write("/api/social/posts/" + id + "/comments", { body: commentBody.value });
      if (!active || id !== postId || !posts.length) return;
      commentBody.value = "";
      if (!comments.some((item) => item.id === comment.id)) {
        comments.push(comment);
        adjustComments(1);
      }
      if (cursor) paged = true;
      commentList.lastElementChild?.focus();
    } catch (error) {
      if (error === staleActor || !active || id !== postId) return;
      alert.textContent = showError(error);
      alert.hidden = false;
    } finally {
      writing--;
      commentForm.removeAttribute("aria-busy");
      updateCommentForm();
      if (!alert.hidden) commentBody.focus();
    }
  };

  function reportDialog(target, opener, comment = false) {
    openForm(comment ? "Denunciar comentario" : "Denunciar publicación",
      '<label class="field">Motivo<textarea name="reason" maxlength="500" required></textarea></label>',
      "Denunciar", opener, async ({ reason }) => {
        const data = comment ? { comment_id: target.id } : { post_id: target.id };
        await write("/api/social/reports", { ...data, reason: reason.trim() });
        toast("Denuncia enviada.");
        refreshCount();
      });
  }
  function commentAction(button, action, card, comment) {
    const opener = card.querySelector("summary") || button;
    if (action === "report") return reportDialog(comment, opener, true);
    if (action === "mute") return muteDialog(comment.author, opener);
    const path = "/api/social/comments/" + comment.id;
    const container = card.parentElement, index = [...container.children].indexOf(card);
    function apply(changes) {
      const current = comments.find((item) => item.id === comment.id);
      if (current) {
        const delta = Number(!!current.hidden) - Number(!!(changes.deleted || changes.hidden));
        if (changes.deleted) comments = comments.filter((item) => item !== current);
        else Object.assign(current, changes);
        adjustComments(delta);
      }
      if (queue) {
        for (const report of reports) {
          if (report.comment_id === comment.id) Object.assign(report.comment, changes);
        }
        renderPage();
      }
      return container.children[index] || container.lastElementChild || $("#social-comments-title");
    }
    if (action === "delete") {
      openForm("Borrar comentario", "<p>Se borrará el comentario. ¿Quieres continuar?</p>", "Borrar", opener, async () => {
        await write(path, undefined, "DELETE", usingOfficial && mine(comment.author));
        dialog.opener = apply({ deleted: true });
        toast("Comentario borrado.");
      }, true);
    } else if (action === "hide") {
      writing++;
      button.disabled = true;
      write(path + (comment.hidden ? "/unhide" : "/hide"), {}).then((updated) => {
        const here = card.isConnected;
        const next = apply(updated);
        if (here) next.focus({ preventScroll: true });
        toast(updated.hidden ? "Comentario ocultado." : "Comentario visible de nuevo.");
      }).catch((error) => showError(error)).finally(() => { writing--; button.disabled = false; });
    }
  }

  async function repost(post) {
    const before = seq, actor = actorSeq;
    let removedAt = -1;
    let shared = post.reposted_by_me, count = post.repost_count;
    const paint = (pressed, total) => {
      const current = posts.find((item) => item.id === post.id);
      const button = list.querySelector(`[data-post="${post.id}"] [data-action=share]`);
      if (!current || !button) return;
      current.reposted_by_me = pressed;
      current.repost_count = total;
      list.renderedHTML = null;
      button.disabled = pendingReposts.has(post.id) || !me.can_participate;
      button.setAttribute("aria-pressed", String(pressed));
      button.setAttribute("aria-label", asActor("Compartir") + ", " + total);
      button.querySelector("span").textContent = total;
      button.nextElementSibling.querySelector("[data-action=repost]").textContent = asActor(pressed ? "Dejar de compartir" : "Compartir");
      return button;
    };
    writing++;
    pendingReposts.add(post.id);
    paint(!shared, count + (shared ? -1 : 1));
    try {
      const result = await write("/api/social/posts/" + post.id + "/repost", undefined, shared ? "DELETE" : "POST");
      shared = result.reposted;
      count = result.repost_count;
      if (!shared && post.reposted_by && mine(post.reposted_by) && posts.includes(post)) {
        post.reposted_by = null;
        if (profile && mine(profile) && !mine(post.author)) {
          removedAt = posts.indexOf(post);
          posts.splice(removedAt, 1);
        }
        renderPage();
      }
    } catch (error) { showError(error); }
    finally {
      writing--;
      if (actor === actorSeq) {
        pendingReposts.delete(post.id);
        const button = paint(shared, count);
        // No robar el foco si el usuario ha seguido navegando durante la escritura.
        if (before === seq && document.activeElement === document.body) {
          if (removedAt >= 0) focusAfter(removedAt).focus();
          else button?.focus({ preventScroll: true });
        }
      }
    }
  }

  async function like(post) {
    const actor = actorSeq;
    let liked = post.liked_by_me, count = post.like_count;
    // Al cargar más se reconstruyen las tarjetas. Resolver sobre el botón actual.
    const paint = (pressed, total) => {
      const current = posts.find((item) => item.id === post.id);
      const button = list.querySelector(`[data-post="${post.id}"] .social-like`);
      if (!current || !button) return;
      current.liked_by_me = pressed;
      current.like_count = total;
      list.renderedHTML = null; // El estado del botón ya no coincide con la caché de put().
      button.disabled = pendingLikes.has(post.id) || !me.can_participate;
      button.setAttribute("aria-pressed", String(pressed));
      button.setAttribute("aria-label", asActor("Me gusta") + ", " + total);
      button.querySelector("span").textContent = total;
    };
    writing++;
    pendingLikes.add(post.id);
    paint(!liked, count + (liked ? -1 : 1));
    try {
      const result = await write("/api/social/posts/" + post.id + "/like", undefined, liked ? "DELETE" : "POST");
      liked = result.liked;
      count = result.like_count;
    } catch (error) {
      showError(error);
    } finally {
      writing--;
      if (actor === actorSeq) {
        pendingLikes.delete(post.id);
        paint(liked, count);
      }
    }
  }

  function updatePost(post, changes) {
    const current = posts.find((item) => item.id === post.id);
    if (current) {
      // profile_stats solo cuenta publicaciones visibles, incluso para el moderador.
      const hidden = changes.deleted || (changes.hidden ?? current.hidden);
      if (profile?.steam64 === current.author.steam64 && hidden !== current.hidden) {
        profile.posts_count = Math.max(0, profile.posts_count + (hidden ? -1 : 1));
      }
      if (changes.deleted) {
        posts = posts.filter((item) => item !== current);
        if (postId === post.id) {
          cursor = null;
          comments = [];
        }
      } else Object.assign(current, changes);
      for (const item of posts) {
        if (item.quote?.id !== post.id) continue;
        if (changes.deleted) item.quote = { id: post.id, unavailable: true };
        else if (changes.body !== undefined) item.quote.body = changes.body;
      }
    }
    // Varias personas pueden denunciar la misma publicación.
    for (const report of reports) {
      if (report.post_id === post.id) Object.assign(report.post, changes);
    }
    renderPage();
  }
  function focusAfter(index) {
    return list.children[index] || list.lastElementChild || (more.hidden ? status : more);
  }

  async function postAction(button, action, card) {
    const report = reports.find((r) => r.id === Number(card.dataset.report));
    const post = report?.post || posts.find((p) => p.id === Number(card.dataset.post));
    if (!post) return;
    if (report?.kind === "comment" && action !== "resolve") return commentAction(button, action, card, report.comment);
    // Los estados de «Me gusta» y «Compartir» del hilo de moderación son personales.
    if (action === "open-official") return navigate({ post: post.id }, true);
    if (action === "comment") {
      if (postId) return focusComments();
      return navigate({ post: post.id, compose: true }, true);
    }
    if (action === "share") return toggleShare(button, button.nextElementSibling.hidden);
    if (action === "quote" || action === "repost") {
      const share = card.querySelector("[data-action=share]");
      toggleShare(share, false);
      share.focus({ preventScroll: true });
      if (action === "quote") return openQuote(post, share);
      return repost(post);
    }
    if (action === "like") return like(post);
    const opener = card.querySelector("summary") || button;
    const index = [...list.children].indexOf(card);
    const path = "/api/social/posts/" + post.id;
    if (action === "view") {
      button.disabled = true;
      try {
        const fullPost = await actorRequest(path, undefined, "GET", false);
        if (!active || !button.isConnected || dialog.open || viewer.open) return;
        if (fullPost.media.length) viewPhotos(fullPost.media, 0, button, false);
        else toast("Esta publicación no tiene fotos.");
      } catch (error) {
        if (active && button.isConnected) showError(error);
      } finally {
        button.disabled = false;
      }
    } else if (action === "edit") {
      openForm("Editar publicación", `<label class="field">Texto
        <textarea name="body" maxlength="2000" rows="6" ${post.media.length ? "" : "required"}>${esc(post.body)}</textarea></label>`,
      "Guardar", opener, async ({ body }) => {
        const edited = await write(path, { body }, "PATCH");
        updatePost(post, edited);
        dialog.opener = focusAfter(index);
      });
    } else if (action === "delete") {
      openForm("Borrar publicación", "<p>Se borrará la publicación y dejará de verse en Nexo. ¿Quieres continuar?</p>",
        "Borrar", opener, async () => {
          await write(path, undefined, "DELETE", usingOfficial && mine(post.author));
          updatePost(post, { deleted: true });
          dialog.opener = focusAfter(index);
          toast("Publicación borrada.");
        }, true);
    } else if (action === "hide") {
      button.disabled = true;
      writing++;
      write(path + (post.hidden ? "/unhide" : "/hide"), {}).then((updated) => {
        const here = card.isConnected;
        updatePost(post, { hidden: updated.hidden });
        toast(updated.hidden ? "Publicación ocultada." : "Publicación visible de nuevo.");
        if (here) focusAfter(index).focus({ preventScroll: true });
      }).catch((error) => showError(error)).finally(() => { writing--; button.disabled = false; });
    } else if (action === "report") {
      reportDialog(post, opener);
    } else if (action === "mute") {
      muteDialog(post.author, opener);
    } else if (action === "resolve") {
      const replies = report.kind === "comment" ? ["Comentario ocultado", "Comentario borrado"] :
        ["Publicación ocultada", "Publicación borrada"];
      replies.push("Autor silenciado", "Sin infracción");
      openForm("Resolver denuncia", `
        <fieldset class="presets"><legend>Respuestas rápidas</legend>
          ${replies.map((reply) => `<button type="button" class="button small" data-reply>${esc(reply)}</button>`).join("")}
        </fieldset>
        <label class="field">Resolución<textarea name="resolution" maxlength="300" required></textarea></label>`,
        "Resolver", opener, async ({ resolution }) => {
          if (!resolution.trim()) throw new Error("Escribe una resolución.");
          await write("/api/social/reports/" + report.id + "/resolve", { resolution: resolution.trim() });
          if (queue !== "open" || !reports.includes(report)) return refreshCount();
          reports = reports.filter((item) => item.id !== report.id);
          countSeq++;
          showCount(reports.length);
          renderPage();
          dialog.opener = focusAfter(index);
          toast("Denuncia resuelta.");
        });
      const resolution = dialog.querySelector("[name=resolution]");
      for (const reply of $$("[data-reply]", dialog)) {
        reply.onclick = () => {
          resolution.value = reply.textContent;
          resolution.focus();
        };
      }
    }
  }

  // La cabecera del panel siempre muestra la cuenta personal, incluso fuera de Nexo.
  const MAX_UNREAD_PAGES = 3;
  let unread = null, baseline = null, alertVersion = 0, pollSeq = 0, groupSeq = 0;
  let officialUnread = null, officialCountSeq = 0;
  let polling = false, marking = false, groupItems = [], pendingToast = null;
  function renderAlertCount() {
    updateHeaderCount("social", unread);
    const nav = $("#nav-social");
    if (nav) {
      nav.title = unread ? `Nexo, ${unread} ${unread === 1 ? "aviso" : "avisos"} sin leer` : "Nexo";
      nav.setAttribute("aria-label", nav.title);
    }
    const current = usingOfficial ? officialUnread : unread;
    const pending = !current ? "" : usingOfficial ?
      `, ${current} ${current === 1 ? "aviso" : "avisos"} sin leer` : ` ${current} sin leer`;
    $("#social-alerts").setAttribute("aria-label", alertsLabel() + pending);
    const description = $("#social-official .sr-only");
    description.hidden = !officialUnread;
    description.textContent = officialUnread === 1 ? " aviso sin leer" : " avisos sin leer";
    for (const [id, value] of [["#nav-social-count", unread], ["#social-unread", current], ["#social-official-count", officialUnread]]) {
      if (!$(id)) continue;
      setCount(id, value);
      $(id).hidden = !value;
    }
    $("#social-read-all").disabled = marking || !current;
    $("#social-read-group").hidden = !unread;
    $("#social-read-group").disabled = marking;
  }
  function setUnread(value, official = false) {
    if (!validCount(value)) return;
    if (official) officialUnread = value;
    else {
      unread = value;
      if (!unread) pendingToast = null;
    }
    renderAlertCount();
  }
  function alertPhrase(item) {
    if (item.kind === "mention") return "te ha mencionado";
    return {
      comment: "ha comentado tu publicación", repost: "ha compartido tu publicación",
      quote: "ha citado tu publicación", follow: "ha empezado a seguirte",
    }[item.kind];
  }
  function alertCard(item, official = usingOfficial) {
    const { actor } = item;
    const where = item.kind !== "mention" ? "" : item.comment_id ? " en un comentario" : " en una publicación";
    return `<button type="button" class="social-alert card${item.read ? "" : " social-new"}" data-alert="${esc(item.id)}">
      ${avatar(actor, official)}<span class="social-alert-body">
        ${item.read ? "" : '<span class="sr-only">Sin leer. </span>'}
        <span><strong>${esc(actor.display_name)}</strong>${marks(actor)} ${esc(alertPhrase(item))}${where}</span>
        ${item.excerpt ? `<span dir="auto" class="muted">${esc(item.excerpt)}</span>` : ""}
        ${dateTag(item.created_at)}
      </span></button>`;
  }
  function renderGroup(error = "") {
    const focused = unreadList.contains(document.activeElement) && document.activeElement.dataset.alert;
    put(unreadList, groupItems.map((item) => `<li>${alertCard(item, false)}</li>`).join(""));
    const incomplete = groupItems.length < unread;
    $("#social-see-all").hidden = !incomplete && !error;
    $("#social-mentions-status").textContent = error || (incomplete ? "Hay más avisos sin leer en el historial." :
      groupItems.length ? "" : "No tienes avisos sin leer.");
    if (focused) (unreadList.querySelector(`[data-alert="${focused}"]`) || mentionsDialog.querySelector("[data-close]")).focus();
  }
  async function showUnread() {
    if (!allowedView("social") || marking) return;
    const ticket = ++groupSeq, version = alertVersion;
    const found = [];
    unreadList.setAttribute("aria-busy", "true");
    $("#social-mentions-status").textContent = "Cargando avisos…";
    try {
      // El servidor mezcla leídos y sin leer. Reservar la búsqueda larga para el historial.
      let after = null;
      for (let i = 0; i < MAX_UNREAD_PAGES; i++) {
        const page = await request(pageUrl("/api/social/alerts", after));
        if (ticket !== groupSeq || version !== alertVersion || !mentionsDialog.open) return;
        setUnread(page.unread);
        found.push(...page.items.filter((item) => !item.read));
        after = page.next_cursor;
        if (!after || found.length >= unread) break;
      }
      groupItems = found;
      renderGroup();
    } catch (error) {
      if (ticket !== groupSeq || version !== alertVersion || !mentionsDialog.open) return;
      groupItems = found;
      renderGroup(localNotice(error.receipt?.detail || error.message));
    } finally {
      if (ticket === groupSeq) unreadList.removeAttribute("aria-busy");
    }
  }
  async function markRead(item, official = usingOfficial) {
    if (marking || !allowedView("social")) return false;
    marking = true;
    writing++;
    if (official) officialCountSeq++;
    else pollSeq++;
    alertVersion++;
    renderAlertCount();
    try {
      const result = await write("/api/social/alerts/read", item ? { ids: [item.id] } : { all: true }, "POST", official);
      if (!official) {
        baseline = result.unread;
        if (!item || pendingToast?.latest.id === item.id) pendingToast = null;
        else if (pendingToast) {
          pendingToast.count = Math.min(pendingToast.count - 1, result.unread);
          if (pendingToast.count <= 0) pendingToast = null;
        }
        groupItems = item ? groupItems.filter((row) => row.id !== item.id) : [];
      }
      setUnread(result.unread, official);
      if (!official && mentionsDialog.open) renderGroup();
      if (official === usingOfficial && active && alertsView && loaded) {
        for (const row of alerts) {
          if (!item || row.id === item.id) row.read = true;
        }
        renderPage();
      }
      return true;
    } catch (error) {
      const message = showError(error);
      if (mentionsDialog.open) $("#social-mentions-status").textContent = message;
      return false;
    } finally {
      alertVersion++;
      writing--;
      marking = false;
      renderAlertCount();
    }
  }
  function personalAlerts() {
    if (usingOfficial) switchAccount(false, false);
    if (!personal) rememberAccount();
    navigate({ alerts: true }, active && !alertsView);
  }
  async function openAlert(item, fromDialog = false, official = usingOfficial) {
    if (!item || !allowedView("social")) return;
    const before = seq, tab = state.tab;
    if (!item.read && !(await markRead(item, official))) return;
    if (before !== seq || tab !== state.tab) return;
    if (fromDialog) {
      if (!mentionsDialog.open) return;
      mentionsDialog.opener = null;
      mentionsDialog.close();
    }
    if (!official && usingOfficial) switchAccount(false, false);
    if (!personal) rememberAccount();
    const destination = item.kind === "follow" ? { profile: item.actor.handle } :
      { post: item.post_id, comment: item.comment_id };
    navigate({ ...destination, fromAlert: item.id }, true);
  }
  $("#social-read-all").onclick = async () => {
    if (await markRead()) $("#social-heading h2").focus();
  };
  $("#social-see-all").onclick = () => {
    mentionsDialog.opener = null;
    mentionsDialog.close();
    personalAlerts();
  };
  $("#social-read-group").onclick = async () => {
    if (await markRead(null, false)) mentionsDialog.querySelector("[data-close]").focus();
  };
  unreadList.onclick = (event) => {
    const button = event.target.closest("[data-alert]");
    if (button) openAlert(groupItems.find((item) => item.id === Number(button.dataset.alert)), true, false);
  };
  function announceAlerts() {
    if (!pendingToast || document.hidden || $("dialog[open]") || !allowedView("social")) return;
    const { latest, count } = pendingToast;
    pendingToast = null;
    const single = count === 1;
    toast(single ? `@${latest.actor.handle} ${alertPhrase(latest)}` : `Tienes ${count} avisos nuevos en Nexo`, false, {
      label: single ? "Ver" : "Ver avisos",
      run() {
        put($("#toast"), "");
        if (single) openAlert(latest, false, false);
        else personalAlerts();
      },
    });
  }
  async function checkOfficialCount() {
    if (!active || accounts.hidden || document.hidden || marking) return;
    const ticket = ++officialCountSeq;
    try {
      // Este contador pertenece al selector, independientemente de la cuenta activa.
      const result = await request(actorPath("/api/social/alerts/count", true));
      if (ticket === officialCountSeq && !document.hidden) setUnread(result.unread, true);
    } catch (error) {
      if (ticket !== officialCountSeq) return;
      if (officialDenied(error)) losePermission();
      else if (error.status === 403) showError(error);
      // El siguiente sondeo reintenta los fallos transitorios.
    }
  }
  async function checkAlerts() {
    if (!allowedView("social") || document.hidden || marking) return;
    checkOfficialCount();
    const ticket = ++pollSeq;
    try {
      const result = await request("/api/social/alerts/count");
      if (ticket !== pollSeq || !validCount(result.unread) || document.hidden) return;
      const changed = result.unread !== unread;
      setUnread(result.unread);
      if (baseline !== null && unread > baseline) {
        const page = await request("/api/social/alerts");
        if (ticket !== pollSeq || document.hidden) return;
        const latest = page.items.find((item) => !item.read);
        if (latest && page.unread > baseline) {
          pendingToast = { latest, count: (pendingToast?.count || 0) + page.unread - baseline };
        }
        setUnread(page.unread);
      }
      baseline = unread;
      if (changed && mentionsDialog.open) showUnread();
      announceAlerts();
    } catch (error) {
      if (ticket === pollSeq && error.status === 403) showError(error);
      // Conservar el último total si falla el sondeo. Se reintenta en el próximo ciclo.
    }
  }
  function startAlerts() {
    if (polling || !allowedView("social")) return;
    polling = true;
    setInterval(checkAlerts, TASK_POLL_MS);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) checkAlerts(); });
    document.addEventListener("close", announceAlerts, true);
    checkAlerts();
  }

  function toggleShare(button, open) {
    button.setAttribute("aria-expanded", String(open));
    const options = button.nextElementSibling;
    options.hidden = !open;
    if (open) {
      if (usingOfficial && options.getBoundingClientRect().top < banner.getBoundingClientRect().bottom) {
        options.scrollIntoView({ block: "center" });
      }
      options.querySelector("button").focus({ preventScroll: true });
    }
  }
  root.addEventListener("toggle", (event) => {
    const menu = event.target;
    if (!menu.matches(".social-menu[open]")) return;
    const { top, bottom } = menu.getBoundingClientRect();
    const limit = Math.min(innerHeight - ($("#mobile-nav")?.offsetHeight || 0), $(".statusline").getBoundingClientRect().top,
      $("#toast:not(:empty)")?.getBoundingClientRect().top ?? innerHeight);
    const height = menu.querySelector("div").offsetHeight;
    menu.classList.toggle("up", bottom + height > limit && top >= height);
  }, true);
  function closeMenus(event) {
    // Pulsar algo que no recibe el foco (en Safari, un botón) lo pasa a lo que lo contiene: eso no es salir del menú.
    const outside = (menu) => !menu.contains(event.target) && !(event.type === "focusin" && event.target.contains(menu));
    for (const share of $$('[data-action=share][aria-expanded="true"]', root)) {
      if (outside(share.parentElement)) toggleShare(share, false);
    }
    for (const menu of $$(".social-menu[open]", root)) {
      if (outside(menu)) menu.open = false;
    }
  }
  document.addEventListener("pointerdown", closeMenus); // En iPhone, tocar una zona vacía no genera click.
  document.addEventListener("focusin", closeMenus);
  root.addEventListener("keydown", (event) => {
    const share = event.target.closest(".social-share")?.querySelector('[aria-expanded="true"]');
    if (share && ["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const options = share.nextElementSibling;
      const first = event.key === "Home" || (event.key !== "End" && event.target === options.lastElementChild);
      (first ? options.firstElementChild : options.lastElementChild).focus();
    }
    if (event.key === "Escape" && share) {
      toggleShare(share, false);
      share.focus();
    }
    const menu = event.target.closest(".social-menu[open]");
    if (event.key === "Escape" && menu) {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  });
  root.addEventListener("click", (event) => {
    const button = event.target.closest("button, a[data-profile], a[data-tag]");
    if (button?.matches("a")) {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
    }
    if (!button || button.disabled) return;
    const menu = button.closest(".social-menu");
    if (menu) {
      menu.open = false;
      menu.querySelector("summary").focus({ preventScroll: true });
    }
    const { feed, queue, profile, photo, action, retry } = button.dataset;
    if (button.hasAttribute("data-home")) return navigate({});
    if (retry !== undefined) return load(true);
    if (feed && homeView() && list.querySelector(".web-video iframe")) return readPage(false, feed);
    if (feed) return navigate({ feed });
    if (queue) return navigate({ reports: queue });
    if (profile) return navigate({ profile }, true);
    if (button.dataset.tag) return navigate({ tag: button.dataset.tag }, true);
    if (button.dataset.alert) return openAlert(alerts.find((item) => item.id === Number(button.dataset.alert)));
    if (button.dataset.detail) {
      const id = Number(button.dataset.detail);
      if (postId === id) return list.firstElementChild.focus();
      return navigate({ post: id, comment: Number(button.dataset.comment) || 0 }, true);
    }
    const comment = button.closest("[data-comment]");
    if (comment && action) return commentAction(button, action, comment, comments.find((item) => item.id === Number(comment.dataset.comment)));
    if (button.closest("#social-profile")) return profileAction(button, action);
    const card = button.closest("[data-post], [data-report]");
    if (!card) return;
    if (photo !== undefined) {
      const post = posts.find((item) => item.id === Number(card.dataset.post));
      return viewPhotos(button.closest(".social-quote") ? post.quote.media : post.media, Number(photo), button);
    }
    if (action) postAction(button, action, card);
  });

  window.Social = { load, stop, validReceipt, startAlerts, checkAlerts, renderAlertCount, showUnread };
  if (allowedView("social")) startAlerts();
  // El arranque de app.js puede haber elegido Nexo antes de descargar este módulo.
  if (state.tab === "social") load(true);
})();
