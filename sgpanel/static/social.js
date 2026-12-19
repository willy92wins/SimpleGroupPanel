"use strict";

// Nexo comparte sesión, CSRF, diálogos y ciclo de refresco con el panel.
(function () {
  const root = $("#tab-social"), list = $("#social-list"), status = $("#social-status");
  const more = $("#social-more"), dialog = $("#social-dialog"), viewer = $("#social-viewer");
  const compose = $("#social-compose"), body = $("#social-body"), files = $("#social-files");
  const publish = $("#social-publish"), add = $("#social-add"), previews = $("#social-previews");
  const MAX_PHOTOS = 6;
  const moderate = () => has("social.moderate");
  const mine = (author) => author.steam64 === me.steam64;
  let active = false, me = null, profile = null, feed = "following", handle = "", queue = "";
  let posts = [], reports = [], cursor = null, paged = false, loaded = false, reading = false;
  let missingProfile = false;
  let seq = 0, meSeq = 0, countSeq = 0, writing = 0, revision = 0;
  let preparing = false, uploading = false;
  const photos = [];
  const pendingLikes = new Set();

  // request() también exige un recibo válido en las escrituras sin {ok: true}.
  function validReceipt(path, method, data) {
    const route = path.slice("/api/social/".length);
    if (method === "DELETE" && /^posts\/\d+$/.test(route)) return data.ok === true;
    if (/^posts\/\d+\/like$/.test(route)) {
      return typeof data.liked === "boolean" && Number.isInteger(data.like_count);
    }
    if (route.startsWith("follow/")) {
      return typeof data.following === "boolean" && Number.isInteger(data.followers);
    }
    if (route === "me" || route.startsWith("mute/")) {
      return !!data.handle && !!data.steam64 && (route !== "me" || typeof data.can_participate === "boolean");
    }
    if (!Number.isInteger(data.id)) return false;
    if (/^reports(?:\/\d+\/resolve)?$/.test(route)) return Number.isInteger(data.post_id);
    return method !== "DELETE" && /^posts(?:\/\d+(?:\/(?:hide|unhide))?)?$/.test(route) &&
      !!data.author && typeof data.body === "string" && Array.isArray(data.media);
  }

  async function write(path, data, method = "POST") {
    const result = await request(path, data, method);
    revision++;
    return result;
  }

  function showError(error, inDialog = false) {
    const detail = error.receipt?.detail || error.message;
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
    return `<time datetime="${new Date(epoch * 1000).toISOString()}" title="${esc(absolute(epoch))}">${esc(label)}</time>`;
  }

  function mediaUrl(url) {
    return /^\/api\/social\/media\/\d+$/.test(url) ? url : "";
  }
  function avatar(person) {
    const steam = person.steam_avatar_url;
    const fallback = /^https:\/\/(?:[a-z0-9-]+\.)+steamstatic\.com\/[^\s\\"'<>]+$/i.test(steam) ? steam : "";
    const src = mediaUrl(person.avatar_url) || fallback;
    const letter = Array.from(person.display_name || person.handle || "?")[0].toUpperCase();
    const image = src ? `<img alt="" src="${esc(src)}" data-fallback="${esc(fallback)}" referrerpolicy="no-referrer" loading="lazy">` : "";
    return `<span class="social-face" aria-hidden="true">${esc(letter)}${image}</span>`;
  }
  document.addEventListener("error", (event) => {
    const img = event.target;
    if (!img.matches?.(".social-face img")) return;
    if (img.dataset.fallback && img.getAttribute("src") !== img.dataset.fallback) img.src = img.dataset.fallback;
    else img.remove();
  }, true);

  function saveLink(push = false) {
    const link = new URL(location.href);
    const params = new URLSearchParams({ tab: "social", feed });
    if (handle) params.set("profile", handle);
    if (queue) params.set("reports", queue);
    link.hash = params;
    if (push) history.pushState({ nexoBack: true }, "", link);
    else history.replaceState(history.state, "", link);
  }
  function readLink() {
    const params = new URLSearchParams(socialLink() ? location.hash.slice(1) : "");
    feed = params.get("feed") === "recent" ? "recent" : "following";
    handle = params.get("profile") || "";
    queue = !handle && moderate() && ["open", "resolved"].includes(params.get("reports")) ? params.get("reports") : "";
  }
  function showSections() {
    const home = !handle && !queue;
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
    if (!me) return;
    const reason = $("#social-reason");
    reason.hidden = me.can_participate || !!queue;
    reason.textContent = me.participate_reason;
    compose.hidden = !me.can_participate;
    put($("#social-avatar"), avatar(me));
  }

  function resetPage() {
    seq++;
    missingProfile = loaded = paged = reading = false;
    profile = cursor = null;
    posts = [];
    reports = [];
    more.hidden = true;
    list.removeAttribute("aria-busy");
    put(list, "");
    put(status, "Cargando…");
    showSections();
  }
  function navigate(next, push = false) {
    feed = next.feed || feed;
    handle = next.profile || "";
    queue = next.reports || "";
    saveLink(push);
    resetPage();
    if (push) {
      root.querySelector("h1").focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
    return me ? readPage() : load(true);
  }
  $("#social-mine").onclick = () => navigate({ profile: me.handle }, true);
  $("#social-reports").onclick = () => navigate({ reports: "open" }, !queue);
  $("#social-back").onclick = () => {
    if (history.state?.nexoBack) history.back();
    else navigate({});
  };
  window.addEventListener("popstate", () => {
    if (!socialLink() || !allowedView("social")) return;
    if (!active) return switchTab("social");
    dialog.close();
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
    if (missingProfile || (!force && (document.hidden || dialog.open || viewer.open || reading || writing))) return;
    const ticket = ++meSeq, before = seq;
    try {
      const account = await request("/api/social/me");
      if (ticket !== meSeq || !active) return;
      const changed = me && (account.can_participate !== me.can_participate ||
        account.participate_reason !== me.participate_reason);
      me = account;
      showSections();
      if (changed && loaded) renderPage();
      if (before !== seq || (writing && loaded)) return;
      // No perder páginas, el foco de una tarjeta ni un menú abierto por el sondeo.
      const refresh = force || !loaded || (!paged && !list.contains(document.activeElement) &&
        !root.querySelector("details[open]") && !dialog.open && !viewer.open && window.scrollY < 120);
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
    dialog.close();
    viewer.close();
    if (socialLink()) history.replaceState(null, "", location.pathname + location.search);
  }

  async function readPage(append = false) {
    const ticket = ++seq, snapshot = revision;
    const path = queue ? "/api/social/reports?state=" + queue :
      handle ? "/api/social/profiles/" + encodeURIComponent(handle) : "/api/social/feed?tab=" + feed;
    const suffix = append ? (handle ? "?" : "&") + "cursor=" + encodeURIComponent(cursor) : "";
    reading = true;
    list.setAttribute("aria-busy", "true");
    more.disabled = true;
    if (queue === "open") countSeq++;
    try {
      const page = await request(path + suffix);
      if (ticket !== seq) return;
      // Un sondeo anterior a una escritura no puede deshacerla. Si aún
      // falta la primera página o la siguiente, pedirla de nuevo ya al día.
      if (loaded && !append && (writing || snapshot !== revision)) return;
      if (snapshot !== revision) return readPage(append);
      const firstNew = append ? posts.length : 0;
      if (queue) {
        reports = page.reports;
        if (queue === "open") showCount(reports.length);
      } else {
        if (handle && !append) profile = page;
        posts = append ? posts.concat(page.posts) : page.posts;
        cursor = page.next_cursor;
      }
      paged = append;
      loaded = true;
      renderPage();
      if (append) list.children[firstNew]?.focus();
    } catch (error) {
      if (ticket !== seq) return;
      if (handle && error.status === 404) {
        resetPage();
        missingProfile = true;
      }
      showLoadError(error);
    } finally {
      if (ticket === seq) {
        reading = false;
        list.removeAttribute("aria-busy");
        more.disabled = false;
      }
    }
  }
  more.onclick = () => readPage(true);

  function renderPage() {
    showSections();
    if (profile) put($("#social-profile"), profileCard(profile));
    put(list, queue ? reports.map(reportCard).join("") : posts.map(postCard).join(""));
    more.hidden = !cursor;
    let empty = "";
    if (!list.childElementCount) {
      if (queue) empty = queue === "open" ? "No hay denuncias abiertas." : "Aún no hay denuncias resueltas.";
      else if (profile) empty = "Todavía no hay publicaciones.";
      else if (feed === "following") empty = `<p>${me.following ? "Todavía no hay publicaciones de las personas que sigues." :
        "Sigue a otros jugadores para ver aquí sus publicaciones."}</p><button class="button" data-feed="recent">Ver Recientes</button>`;
      else empty = "Aún no hay publicaciones en Nexo.";
    }
    put(status, empty);
  }

  function participantAttrs() {
    return me.can_participate ? "" : `disabled title="${esc(me.participate_reason)}"`;
  }
  function authorLink(author) {
    return `<button type="button" class="social-author" data-profile="${esc(author.handle)}">
      ${avatar(author)}<span><strong>${esc(author.display_name)}</strong><span class="social-handle">@${esc(author.handle)}</span></span>
    </button>`;
  }
  function photoSize({ width, height }) {
    if (!Number.isInteger(width) || width <= 0 || !Number.isInteger(height) || height <= 0) return "";
    return ` width="${width}" height="${height}"`;
  }
  function postCard(post) {
    const { author, media } = post;
    const pictures = media.map((photo, i) => `<button class="social-photo" data-photo="${i}"
      aria-label="Ampliar foto ${i + 1}${photo.alt ? ": " + esc(photo.alt) : ""}">
      <img src="${esc(mediaUrl(photo.url))}"${photoSize(photo)} loading="lazy" alt="${esc(photo.alt)}"></button>`).join("");
    return `<article class="card social-post${post.hidden ? " social-hidden" : ""}" data-post="${esc(post.id)}" tabindex="-1">
      <div class="social-row">
        ${authorLink(author)}
        <span class="social-time">${dateTag(post.created_at)}${post.edited_at ? " · editado" : ""}</span>
        <details class="social-menu" name="social-menu">
          <summary aria-label="Más opciones">${icon("move")}</summary>
          <div>
            ${mine(author) ? '<button data-action="edit">Editar</button>' : ""}
            ${post.can_moderate && moderate() ? `<button data-action="hide">${post.hidden ? "Mostrar" : "Ocultar"}</button>` : ""}
            ${!mine(author) ? `<button data-action="report" ${participantAttrs()}>Denunciar</button>` : ""}
            ${post.can_delete ? '<button data-action="delete">Borrar</button>' : ""}
          </div>
        </details>
      </div>
      ${post.hidden ? '<p class="social-label">Oculto por moderación</p>' : ""}
      ${post.body ? `<p class="social-text" dir="auto">${esc(post.body)}</p>` : ""}
      ${pictures ? `<div class="social-photos social-grid-${media.length}">${pictures}</div>` : ""}
      <button class="social-like" data-action="like" aria-label="Me gusta, ${esc(post.like_count)}"
              aria-pressed="${!!post.liked_by_me}" ${pendingLikes.has(post.id) ? "disabled" : participantAttrs()}>${icon("heart")}<span>${esc(post.like_count)}</span></button>
    </article>`;
  }

  function profileCard(person) {
    const muted = person.muted_until * 1000 > Date.now();
    const actions = mine(person) ? '<button class="button" data-action="profile">Editar mi perfil</button>' :
      `<button class="button${person.followed_by_me ? "" : " accent"}" data-action="follow"
          aria-pressed="${!!person.followed_by_me}" ${participantAttrs()}>${person.followed_by_me ? "Siguiendo" : "Seguir"}</button>
       ${moderate() ? `<button class="button" data-action="${muted ? "unmute" : "mute"}">${muted ? "Quitar silencio" : "Silenciar"}</button>` : ""}`;
    return `<article class="card social-person">
      <div class="social-row">${avatar(person)}
        <div><h2>${esc(person.display_name)}</h2><span class="social-handle">@${esc(person.handle)}</span></div>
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
    const post = report.post;
    return `<article class="card social-report" data-report="${esc(report.id)}" tabindex="-1">
      <div class="social-row">${authorLink(post.author)}<span class="social-time">${dateTag(post.created_at)}</span></div>
      ${post.deleted ? '<p class="social-label">Publicación borrada</p>' : post.hidden ? '<p class="social-label">Oculto por moderación</p>' : ""}
      <p class="social-text" dir="auto">${esc(post.body) || "Publicación sin texto"}</p>
      ${post.deleted ? "" : '<button class="button" data-action="view">Ver publicación</button>'}
      <div class="social-reason">
        <p class="meta">Denuncia de ${linkedPlayers(report.reporter, "reporter:" + report.id)} · ${dateTag(report.created_at)}</p>
        <p class="social-text" dir="auto">${esc(report.reason)}</p>
        ${report.resolved_at ? `<p class="meta">Resuelta por ${linkedPlayers(report.resolved_by, "resolver:" + report.id)} · ${dateTag(report.resolved_at)}</p>
          <p class="social-text" dir="auto">${esc(report.resolution)}</p>` : ""}
      </div>
      ${queue === "open" ? `<div class="social-tools">
        ${post.deleted ? "" : `<button class="button" data-action="hide">${post.hidden ? "Mostrar post" : "Ocultar post"}</button>
          <button class="button danger" data-action="delete">Borrar post</button>`}
        ${mine(post.author) ? "" : '<button class="button" data-action="mute">Silenciar autor</button>'}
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
  function viewPhotos(media, index, opener) {
    const image = viewer.querySelector("img");
    const caption = $("#social-caption"), controls = viewer.querySelector(".social-tools");
    const [prev, next] = $$("button", controls);
    const counter = controls.querySelector("[role=status]");
    controls.hidden = media.length < 2;
    const change = (step) => {
      index = (index + step + media.length) % media.length;
      image.alt = media[index].alt || "";
      image.src = mediaUrl(media[index].url);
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

  function updateComposer() {
    const counter = $("#social-length");
    counter.textContent = body.value.length + "/2000";
    counter.classList.toggle("warn", body.value.length >= 1800);
    $("#social-total").textContent = photos.length + "/" + MAX_PHOTOS;
    add.disabled = preparing || uploading || photos.length >= MAX_PHOTOS;
    publish.disabled = preparing || uploading || (!body.value.trim() && !photos.length);
    publish.textContent = uploading ? "Publicando…" : preparing ? "Preparando…" : "Publicar";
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
      catch (error) { showError(error); }
    }
    preparing = false;
    updateComposer();
  }
  body.oninput = updateComposer;
  body.onkeydown = (event) => {
    if (event.isComposing || event.defaultPrevented || event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) return;
    event.preventDefault();
    if (!event.repeat && !publish.disabled) compose.requestSubmit();
  };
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
    if (publish.disabled || !me?.can_participate) return;
    uploading = true;
    writing++;
    updateComposer();
    try {
      const media = photos.map((photo) => ({ data: photo.data, alt: photo.alt.value }));
      const post = await write("/api/social/posts", { body: body.value, media });
      body.value = "";
      photos.length = 0;
      previews.replaceChildren();
      if (active && !handle && !queue) {
        posts = [post, ...posts.filter((item) => item.id !== post.id)];
        renderPage();
        list.firstElementChild.focus();
      }
      toast("Publicación enviada.");
    } catch (error) {
      showError(error);
    } finally {
      writing--;
      uploading = false;
      updateComposer();
    }
  };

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
    const submit = openForm("Editar mi perfil", `
      <div class="social-tools">
        <span id="social-preview-avatar">${avatar(me)}</span>
        <input type="file" id="social-avatar-file" accept="image/*" hidden>
        <button type="button" class="button" id="social-new-avatar">Cambiar foto</button>
        <button type="button" class="button" id="social-steam">Usar la de Steam</button>
      </div>
      <label class="field">Nombre visible
        <input name="display_name" required minlength="1" maxlength="40" value="${esc(me.display_name)}">
      </label>
      <label class="field">Usuario (@)
        <input name="handle" required minlength="3" maxlength="20" pattern="[a-z0-9_]{3,20}" autocapitalize="none"
          title="De 3 a 20 caracteres. Solo minúsculas, números y guion bajo."
          spellcheck="false" value="${esc(me.handle)}" aria-describedby="social-handle-note">
        <small id="social-handle-note">De 3 a 20 caracteres. Solo minúsculas, números y guion bajo.
          Puedes cambiarlo una vez cada 30 días.${next * 1000 > Date.now() ? " Próximo cambio a partir del " + esc(absolute(next)) + "." : ""}</small>
      </label>
      <label class="field">Biografía<textarea name="bio" maxlength="300" rows="3">${esc(me.bio)}</textarea></label>`,
    "Guardar", opener, async (data) => {
      data.display_name = data.display_name.trim();
      if (!data.display_name) throw new Error("Escribe un nombre visible.");
      if (data.handle === me.handle) delete data.handle;
      if (clear) data.avatar_clear = true;
      else if (photo) data.avatar = photo.data;
      const updated = await write("/api/social/me", data, "PATCH");
      meSeq++;
      me = updated;
      if (profile && mine(profile)) {
        handle = updated.handle;
        saveLink();
        profile = updated;
        for (const post of posts) post.author = updated;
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
        profile = updated;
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

  async function like(post) {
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
      button.setAttribute("aria-label", "Me gusta, " + total);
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
      pendingLikes.delete(post.id);
      paint(liked, count);
    }
  }

  function updatePost(post, changes) {
    const current = posts.find((item) => item.id === post.id);
    if (current) {
      // profile_stats solo cuenta publicaciones visibles, incluso para el moderador.
      const hidden = changes.deleted || (changes.hidden ?? current.hidden);
      if (profile && hidden !== current.hidden) {
        profile.posts_count = Math.max(0, profile.posts_count + (hidden ? -1 : 1));
      }
      if (changes.deleted) {
        posts = posts.filter((item) => item !== current);
      } else Object.assign(current, changes);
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
    if (action === "like") return like(post);
    const opener = card.querySelector("summary") || button;
    const index = [...list.children].indexOf(card);
    const path = "/api/social/posts/" + post.id;
    if (action === "view") {
      button.disabled = true;
      try {
        const fullPost = await request(path);
        if (!active || !button.isConnected || dialog.open || viewer.open) return;
        if (fullPost.media.length) viewPhotos(fullPost.media, 0, button);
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
          await write(path, undefined, "DELETE");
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
      openForm("Denunciar publicación",
        '<label class="field">Motivo<textarea name="reason" maxlength="500" required></textarea></label>',
        "Denunciar", opener, async ({ reason }) => {
          await write("/api/social/reports", { post_id: post.id, reason: reason.trim() });
          toast("Denuncia enviada.");
          refreshCount();
        });
    } else if (action === "mute") {
      muteDialog(post.author, opener);
    } else if (action === "resolve") {
      const replies = ["Post ocultado", "Post borrado", "Autor silenciado", "Sin infracción"];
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

  function closeMenus(event) {
    for (const menu of $$(".social-menu[open]", root)) {
      if (!menu.contains(event.target)) menu.open = false;
    }
  }
  document.addEventListener("click", closeMenus);
  document.addEventListener("focusin", closeMenus);
  root.addEventListener("keydown", (event) => {
    const menu = event.target.closest(".social-menu[open]");
    if (event.key === "Escape" && menu) {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  });
  root.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    const menu = button.closest(".social-menu");
    if (menu) {
      menu.open = false;
      menu.querySelector("summary").focus({ preventScroll: true });
    }
    const { feed, queue, profile, photo, action, retry } = button.dataset;
    if (button.hasAttribute("data-home")) return navigate({});
    if (retry !== undefined) return load(true);
    if (feed) return navigate({ feed });
    if (queue) return navigate({ reports: queue });
    if (profile) return navigate({ profile }, true);
    if (button.closest("#social-profile")) return profileAction(button, action);
    const card = button.closest("[data-post], [data-report]");
    if (!card) return;
    if (photo !== undefined) {
      const post = posts.find((item) => item.id === Number(card.dataset.post));
      return viewPhotos(post.media, Number(photo), button);
    }
    if (action) postAction(button, action, card);
  });

  window.Social = { load, stop, validReceipt };
  // El arranque de app.js puede haber elegido Nexo antes de descargar este módulo.
  if (state.tab === "social") load(true);
})();
