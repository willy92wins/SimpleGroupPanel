"use strict";

window.HeatMap = (() => {
  const views = {
    zones: { ink: "#9b5000", name: "Zonas", title: "Zonas más pisadas", modes: ["Más pisadas", "Sin pisar"],
      colors: ["#2b1503", "#6e3206", "#b8600d", "#f59a2e", "#ffcb6e", "#fff1cf"] },
    paths: { ink: "#1464a0", name: "Rutas", title: "Viajes más repetidos", modes: ["Caminos", "Viajes"],
      colors: ["#0a2038", "#134c7e", "#2279c2", "#5fb0f5", "#a6d4ff", "#eef7ff"] },
    fights: { ink: "#b12b3c", name: "Combates", title: "Sitios con más muertes", modes: ["Dónde se pelea", "Quién mata a quién"],
      colors: ["#2e0910", "#731423", "#bb2a3c", "#f25c62", "#ffa19e", "#ffe5e1"] },
    loot: { ink: "#076f50", name: "Saqueo", title: "Dónde se recoge más botín",
      colors: ["#06241b", "#0c5540", "#16906a", "#43d29c", "#97e9c8", "#e8fbf2"] },
    spawns: { ink: "#6b40b2", name: "Al aparecer", title: "La primera media hora",
      colors: ["#1c1033", "#46297d", "#7550c6", "#a987f0", "#cdb9fb", "#f4eeff"] },
  };
  const accent = v => `var(--light, ${v.ink}) var(--dark, ${v.colors[3]})`;
  const integer = new Intl.NumberFormat("es-ES", { maximumFractionDigits: 0, useGrouping: "always" }).format;
  const decimal = new Intl.NumberFormat("es-ES", { maximumFractionDigits: 1 }).format;
  const count = (n, one, many = one + "s") => integer(n) + " " + (n === 1 ? one : many);
  const players = (n, distinct = false) => n == null ? "" : count(n, "jugador", "jugadores") + (distinct && n !== 1 ? " distintos" : "");
  const duration = s => s > 0 && s < 60 ? "menos de 1 min" : s < 3600 ? integer(s / 60) + " min" :
    (s < 36000 ? decimal : integer)(s / 3600) + " h";
  const timed = view => view === "zones" || view === "spawns";
  const amount = (view, n) => timed(view) ? duration(n) : view === "fights" ?
    (n === 1 ? "1 golpe o muerte" : integer(n) + " golpes y muertes") : count(n, "vez", "veces");
  const inRange = (h, start, end) => start < end ? h >= start && h < end : h >= start || h < end;
  const shortDate = new Intl.DateTimeFormat("es-ES", { day: "numeric", month: "short" });
  const coords = (x, z) => integer(x) + " · " + integer(z);
  // En las vistas que las quitan, lo que se cuenta no es la base, sino lo que hay a su lado.
  const where = (p, { view, bases }) => !p.base ? coords(p.x, p.z) :
    (bases || view === "paths" || view === "fights" ? "Base de " : "Junto a la base de ") + groupName(p.base.name);
  const hour = h => String(h).padStart(2, "0") + ":00";
  const panel = $("#tab-map"), stage = $("#map-stage"), layer = $("#heat-layer"), marks = $("#heat-marks");
  const list = $("#heat-list"), tip = $("#heat-tip"), status = $("#heat-status"), retry = $("#heat-retry");
  const compare = $("#heat-compare"), play = $("#heat-play"), hours = $("#heat-hours");
  const shortScreen = matchMedia("(max-width: 850px) and (max-height: 700px)");
  const preferences = new Map();
  let active = false, bound = false, currentServer, visible = false, opt;
  let controller, timer, delay, saved, shown, movie, points = [], inspected;
  const basesAllowed = () => !["paths", "fights"].includes(opt.view);
  const canCompare = () => !opt.mode && opt.view !== "paths";
  const incomplete = data => data?.progress?.done < data?.progress?.of;
  const selected = () => movie ? null : opt.item;
  const empty = data => !data.world_size ? "Este servidor aún no ha mandado su mapa." :
    data.first == null ? "Aún no hay nada que contar en este servidor." : "";

  function setup() {
    if (bound || !server || !has("map.view")) return;
    bound = true;
    $("#map-heading").hidden = true;
    $("#map-tabs").hidden = false;
    bindTabs($$("#map-tabs button"), button => toggle(button.id === "map-tab-heat"));
    document.addEventListener("visibilitychange", sync);
    sync();
  }
  function toggle(on) {
    if (!bound || active === on) return;
    if (on) {
      closePlayerMenu();
      exitHistory(false);
      if (measurement) setMeasurement(null);
      activeTip = null;
      displayTip();
    }
    active = on;
    $("#map-measure").hidden = on;
    panel.classList.toggle("in-heat", on);
    for (const tab of $$("#map-tabs button")) {
      const chosen = on === (tab.id === "map-tab-heat");
      tab.setAttribute("aria-selected", chosen);
      tab.tabIndex = chosen ? 0 : -1;
    }
    for (const el of [layer, marks, $("#heat-controls"), $("#heat-clock"), $("#heat-side"), $("#heat-feedback")]) el.hidden = !on;
    sync();
    if (on && mobileScreen.matches) window.scrollTo(0, 0);
    if (!on) {
      $("#heat-legend").hidden = true;
      renderImageStatus();
    }
    scheduleMap();
  }
  function sync() {
    if (!bound) return;
    const changed = currentServer !== server.id;
    const next = active && server !== panelBoard && state.tab === "map" && !document.hidden && has("map.view");
    if (changed || (visible && !next)) {
      visible = false;
      stop();
      cancel();
      hideTip();
    }
    if (changed) {
      currentServer = server.id;
      if (!preferences.has(currentServer)) preferences.set(currentServer,
        { view: "zones", mode: 0, days: 7, bases: false, compare: false, start: 0, end: 24, item: null });
      opt = preferences.get(currentServer);
      shown = saved = null;
      retry.hidden = true;
      status.textContent = "";
      panel.style.removeProperty("--terrain-tone");
      points = [];
      for (const b of hours.children) {
        b.style.removeProperty("--height");
        b.removeAttribute("title");
        b.setAttribute("aria-label", hour(b.dataset.heatHour));
      }
      put(marks, "");
      put(list, "");
      for (const id of ["heat-title", "heat-note", "heat-progress", "heat-glance", "heat-legend"]) put($("#" + id), "");
      $("#heat-legend").hidden = true;
      if (active) layer.width = 0;
    }
    const entering = next && (changed || !visible);
    visible = next;
    if (entering) {
      if (!hours.childElementCount) bind();
      controls();
      if (saved) present(saved);
      else source();
      load();
    }
  }
  function controls() {
    const { view, mode, days, bases } = opt;
    const modes = views[view].modes;
    put($("#heat-modes"), (modes || []).map((name, i) => `<button data-heat-mode="${i}">${name}</button>`).join(""));
    $("#heat-modes").hidden = !modes;
    for (const [key, value] of [["view", view], ["mode", mode], ["days", days]]) {
      for (const b of $$("#heat-controls [data-heat-" + key + "]")) b.setAttribute("aria-pressed", b.getAttribute("data-heat-" + key) === String(value));
    }
    $("#heat-base-label").hidden = !basesAllowed();
    $("#heat-bases").checked = bases;
    const data = saved?.data;
    compare.hidden = !canCompare();
    compare.disabled = data?.days === days && data.comparable === false;
    compare.setAttribute("aria-pressed", opt.compare && canCompare() && !movie);
    const available = data?.first + 2 * days * 86400;
    put(compare, compare.disabled && data.first != null ?
      (available <= data.until ? "Contando los días de antes…" : "Comparar desde el " + localTime(available, eventDay.format)) :
      days === 1 ? "Comparar con ayer" : `Comparar con los ${days} días de antes`);
    showHours(opt.start, opt.end);
    syncResult();
    playLabel();
  }
  function change(values, fetchData = true) {
    stop();
    const different = Object.keys(values).some(key => opt[key] !== values[key]);
    if (different) {
      Object.assign(opt, values);
      if (!canCompare()) opt.compare = false;
      opt.item = null;
    }
    controls();
    if (!different) return;
    if (fetchData) load();
    else if (saved && saved.data.view === opt.view) present(saved);
  }
  function cancel() {
    clearTimeout(timer);
    clearTimeout(delay);
    controller?.abort();
    controller = null;
    panel.classList.remove("heat-wait");
    if (retry.hidden) status.textContent = "";
  }
  function stale() {
    if (!shown || movie) return false;
    const d = shown.data;
    return d.view !== opt.view || d.days !== opt.days || d.from !== opt.start || d.to !== opt.end ||
      d.bases !== (opt.bases && basesAllowed()) || !!shown.old !== opt.compare;
  }
  function syncResult() {
    const outdated = stale();
    panel.classList.toggle("heat-wait", (!!controller && !movie?.frames) || outdated);
    // Al parar se restaura esta consulta. Las 24 imágenes no resuelven un cambio pendiente.
    play.disabled = !movie && (!shown || !!empty(shown.data) || outdated);
  }
  function poll() {
    clearTimeout(timer);
    if (visible && !movie) timer = setTimeout(() => load(), incomplete(saved?.data) ? 15000 : 300000);
  }
  async function load(frames = false) {
    if (!visible || document.hidden || !has("map.view")) return;
    cancel();
    hideTip();
    const { view, days, start, end } = opt;
    const query = new URLSearchParams({ view, days, start, end, tz: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
      bases: +(opt.bases && basesAllowed()), compare: +(!frames && opt.compare && canCompare()), frames: +frames });
    const pending = controller = new AbortController();
    syncResult();
    delay = setTimeout(() => { if (retry.hidden) status.textContent = "Contando…"; }, 300);
    try {
      const signal = anySignal(pending.signal, AbortSignal.timeout(60000));
      const data = await request(serverPath("heat?" + query), undefined, "GET", signal);
      if (pending !== controller) return;
      if (frames) {
        if (data.frames?.length !== 24) throw new Error();
        await startMovie(data.frames, pending);
      } else {
        if (!data.comparable || !data.picture?.before) opt.compare = false;
        const next = prepare(data);
        if (opt.item != null) {
          next.keep = opt.key;
          opt.item = null;
        }
        saved = next;
        controls();
        present(next);
      }
      if (pending === controller) retry.hidden = true;
    } catch (error) {
      if (pending !== controller) return;
      if (frames) stop();
      status.textContent = frames ? "No se pudo reproducir el día." : "No se pudo cargar el mapa de calor.";
      retry.hidden = false;
      retry.onclick = () => frames ? playback() : load();
    } finally {
      if (pending === controller) {
        clearTimeout(delay);
        controller = null;
        syncResult();
        if (retry.hidden) status.textContent = shown ? empty(shown.data) : "";
        poll();
      }
    }
  }

  function decode({ cols, unit, cells }) {
    const values = new Float32Array(cols * cols);
    let at = 0;
    for (let k = 0; k < cells.length; k += 2) {
      at += cells[k];
      values[at++] = cells[k + 1] * unit;
    }
    return values;
  }
  // Tres pasadas de media móvil aproximan una campana sin depender de filtros del navegador.
  function smooth(values, n, radius) {
    const tmp = new Float32Array(values.length);
    for (let pass = 0; pass < 6; pass++) {
      const input = pass % 2 ? tmp : values, out = pass % 2 ? values : tmp;
      const step = pass % 2 ? n : 1, row = pass % 2 ? 1 : n;
      for (let j = 0; j < n; j++) {
        const first = j * row;
        let sum = 0;
        for (let i = 0; i <= radius && i < n; i++) sum += input[first + i * step];
        for (let i = 0, pos = first; i < n; i++, pos += step) {
          out[pos] = sum / (2 * radius + 1);
          if (i >= radius) sum -= input[pos - radius * step];
          if (i + radius + 1 < n) sum += input[pos + (radius + 1) * step];
        }
      }
    }
  }
  function prepare(data) {
    if (empty(data)) return { data };
    const { grid, before, stops = [] } = data.picture;
    const raw = decode(grid), old = data.comparable && data.compare && before ? decode(before) : null;
    const values = raw.slice();
    let total = "";
    if (old) {
      let now = 0, then = 0;
      for (let i = 0; i < values.length; i++) {
        now += raw[i];
        then += old[i];
        values[i] -= old[i];
      }
      const percent = then ? (now < then ? "−" : now > then ? "+" : "") + integer(100 * Math.abs(now - then) / then) + " %" :
        now ? "nuevo" : "sin cambios";
      total = ` En total, ${amount(data.view, now)} ahora y ${amount(data.view, then)} antes (${percent}).`;
    }
    if (data.view !== "paths") smooth(values, grid.cols, data.view === "fights" ? 3 : 2);
    return { data, raw, old, values, total, stops: new Map(stops.map(p => [p.n, p])) };
  }
  // Al reproducir se usa el mismo blanco para todo el día, incluso en las horas más tranquilas.
  function colorScale() {
    const bins = new Uint32Array(1024);
    let total = 0, white = 0;
    function add({ data, values, old }) {
      if (!values) return;
      if (data.view !== "paths") {
        const { grid: { size, cols }, places, changes } = data.picture;
        const sites = old ? changes : places;
        const at = p => Math.abs(values[Math.floor(p.z / size) * cols + Math.floor(p.x / size)]);
        const first = sites?.length && at(sites[0]);
        if (first) {
          const last = at(sites[Math.min(7, sites.length - 1)]);
          white = Math.max(white, Math.min(first, 4 * last || first));
        } else {
          for (let i = 0; i < values.length; i++) white = Math.max(white, Math.abs(values[i]));
        }
        return;
      }
      // En Caminos no hay sitios. Un histograma logarítmico evita ordenar toda la rejilla.
      for (let i = 0; i < values.length; i++) {
        const v = values[i];
        if (v > 0) {
          bins[Math.min(1023, Math.floor(16 * Math.log2(v) + 300))]++;
          total++;
        }
      }
    }
    function quantile(q) {
      let skip = Math.floor(total * (1 - q));
      for (let i = bins.length - 1; i >= 0; i--) {
        skip -= bins[i];
        if (skip < 0) return 2 ** ((i - 299) / 16);
      }
      return 1;
    }
    const scale = () => white || Math.min(quantile(.996), 48 * quantile(.42));
    return { add, scale };
  }
  function palette(colors) {
    const stops = colors.map(color => [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16)));
    const bytes = new Uint8ClampedArray(256 * 4);
    for (let i = 1; i < 256; i++) {
      const at = i / 256 * (colors.length - 1), a = Math.floor(at);
      for (let k = 0; k < 3; k++) bytes[i * 4 + k] = stops[a][k] + (stops[a + 1][k] - stops[a][k]) * (at - a);
      bytes[i * 4 + 3] = Math.min(240, i * 2.8);
    }
    return new Uint32Array(bytes.buffer);
  }
  const warm = ["#452407", "#c46b0f", "#ffae46", "#ffda8f"];
  const cold = ["#0b2338", "#1f6fb4", "#6cb9ff", "#aedbff"];
  function raster(values, n, scale, colors, negative) {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = n;
    const ctx = canvas.getContext("2d"), image = ctx.createImageData(n, n), pixels = new Uint32Array(image.data.buffer);
    const hot = palette(colors), cool = negative ? palette(cold) : hot;
    for (let y = 0; y < n; y++) {
      const row = (n - 1 - y) * n;
      for (let x = 0; x < n; x++) {
        const v = values[y * n + x];
        if (!v) continue;
        const level = Math.min(255, Math.floor(255 * Math.sqrt(Math.abs(v) / scale)));
        pixels[row + x] = (v < 0 ? cool : hot)[level];
      }
    }
    ctx.putImageData(image, 0, 0);
    return canvas;
  }
  function surface(frame) {
    const { data, values, old } = frame;
    const { grid } = data.picture;
    if (frame.holes) {
      const gaps = frame.gaps;
      if (!gaps.image) {
        gaps.image = raster(gaps.values, data.summary.walked.cols, frame.gapScale || gaps.max, cold);
        gaps.values = null;
      }
      return;
    }
    if (!frame.image) {
      const colors = old ? warm : views[data.view].colors;
      if (!frame.scale) {
        const levels = colorScale();
        levels.add(frame);
        frame.scale = levels.scale();
      }
      frame.image = raster(values, grid.cols, frame.scale, colors, old);
      frame.values = null;
    }
  }

  function draw(view, dpi) {
    const w = view ? Math.round(view.w * dpi) : 0, h = view ? Math.round(view.h * dpi) : 0;
    if (layer.width !== w || layer.height !== h) { layer.width = w; layer.height = h; }
    const ctx = layer.getContext("2d");
    ctx.setTransform(dpi, 0, 0, dpi, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (!view || !shown?.raw) return;
    const { data, mode, holes } = shown;
    const grid = holes ? data.summary.walked : data.picture.grid;
    const side = grid.cols * grid.size * view.scale, size = camera.size * view.scale;
    ctx.save();
    ctx.beginPath();
    ctx.rect(view.left, view.top, size, size);
    ctx.clip();
    ctx.globalAlpha = mode && !holes ? .32 : 1;
    if (holes) ctx.imageSmoothingEnabled = false;
    ctx.drawImage(holes ? shown.gaps.image : shown.image, view.left, view.top + size - side, side, side);
    ctx.globalAlpha = 1;
    details(ctx, view);
    ctx.restore();
    for (const [node, point] of points) {
      const { x, y } = project(view, point.x, point.z);
      const outside = x < 0 || y < 0 || x > view.w || y > view.h;
      if (node.hidden !== outside) node.hidden = outside;
      if (!outside) node.style.transform = `translate3d(${x}px, ${y}px, 0) translate(-50%, -50%)`;
    }
    if (inspected) inspect(project(view, inspected.x, inspected.z), view);
  }

  function describe(frame) {
    const { data: { view, picture, bases }, holes, mode } = frame;
    const base = bases ? "incluidas las bases" : "sin contar las bases";
    const area = "en 450 m a la redonda";
    if (holes) return "Cada círculo muestra cuánta tierra queda libre hasta la huella, la costa o el borde más cercano.";
    if (view === "paths") return "Cada jugador cuenta una vez por hora en cada tramo. Los viajes unen paradas de al menos 3 min en 200 m a la redonda.";
    if (view === "fights") return `Solo se cuentan golpes y muertes entre jugadores ${area}.` + (mode ? " El punto marca la muerte." : "");
    if (view === "loot") return `Veces que se recoge algo del suelo ${area}, una por jugador y hora, ${base}.`;
    if (view === "spawns") {
      const arrows = !frame.old && picture.links.length ? " Las flechas unen el lugar de aparición con el destino a los 30 min." : "";
      return `Tiempo jugado ${area}, ${base}. ${integer(picture.births)} ${picture.births === 1 ? "aparece" : "aparecen"} y ${integer(picture.died)} ${picture.died === 1 ? "muere" : "mueren"} en la primera media hora.` + arrows;
    }
    return `Tiempo jugado ${area} de cada sitio, ${base}.`;
  }
  function row(p, frame) {
    const { old, holes, data: { view } } = frame;
    if (holes) return [integer(p.radius) + " m", "sin nadie a la redonda", p.radius];
    if (old) {
      const { now, before } = p, diff = now - before;
      const label = !before ? "nuevo" : now > 3 * before ? "×" + integer(now / before) :
        (diff < 0 ? "−" : "+") + integer(Math.abs(diff) * 100 / before) + " %";
      return [label, amount(view, before) + " antes · " + (timed(view) ? duration(now) : integer(now)) + " ahora", Math.abs(diff)];
    }
    if (view === "paths") return [count(p.times, "viaje"), [players(p.players), integer(p.seconds / 60) + " min de media"].filter(Boolean).join(" · "), p.times];
    if (view === "loot") return [count(p.visits, "vez", "veces"), [count(p.objects, "objeto"), players(p.players)].filter(Boolean).join(" · "), p.visits];
    if (view === "fights") {
      const rate = p.kills * 360000 / p.seconds;
      const risk = p.seconds >= 3600 ? ` · ${decimal(rate)} ${rate === 1 ? "muerte" : "muertes"} por cada 100 h jugadas ahí` : "";
      return [count(p.kills, "muerte"), count(p.hits, "golpe") + risk, p.kills];
    }
    return [duration(p.seconds), players(p.players, true), p.seconds];
  }
  function legend(frame) {
    const el = $("#heat-legend"), { data: { view }, old, holes, mode } = frame;
    const colors = old ? [...cold].reverse().concat(warm) : holes ? cold : views[view].colors;
    const more = old ? " que antes" : "";
    const key = mode && view === "paths" ? "Más grosor, más viajes" :
      holes ? "Distancia a la huella más cercana" : view === "spawns" && !old ? "Flechas hasta los 30 min" : "";
    const detail = mode && view === "fights" ? '<span class="shots"><b>Hasta 300 m</b><b>Más de 300 m</b></span>' :
      key ? "<span>" + esc(key) + "</span>" : "";
    put(el, `Menos${more}<i></i>Más${more}${detail}`);
    el.querySelector("i").style.background = `linear-gradient(90deg, ${colors.join(",")})`;
    el.hidden = false;
  }
  function side(frame) {
    const { data, old, holes } = frame;
    const { view, picture } = data, paths = view === "paths";
    const places = holes ? frame.gaps.items : old ? picture.changes : paths ? picture.links : picture.places;
    const items = frame.items = places || [];
    if (frame.keep != null) {
      const match = items.findIndex((_, i) => itemKey(frame, i) === frame.keep);
      opt.item = match < 0 ? null : match;
      frame.keep = null;
    }
    list.classList.toggle("journeys", paths);
    const hue = views[holes ? "paths" : view];
    panel.style.setProperty("--heat", accent(hue));
    put($("#heat-title"), holes ? "Huecos más grandes" : old ? "Lo que más ha cambiado" : views[view].title);
    put($("#heat-note"), esc(describe(frame) + frame.total));
    const rows = items.map(p => row(p, frame));
    const tint = p => old ? views[p.now < p.before ? "paths" : "zones"] : hue;
    put(list, items.map((p, i) => {
      const [value, sub] = rows[i];
      const label = paths ? p.a + " → " + p.b : i + 1;
      let name = paths ? decimal(p.meters / 1000) + " km" : where(p, data);
      if (paths) for (const n of [p.a, p.b]) {
        const stop = frame.stops.get(n);
        if (stop?.base) name += ` · ${n} (${where(stop, data)})`;
      }
      return `<li><button data-heat-item="${i}" data-focus="heat-row-${esc(itemKey(frame, i))}"><b>${esc(label)}</b><span title="${esc(name)}">${esc(name)}</span><strong>${esc(value)}</strong><small>${esc(sub)}</small><i></i></button></li>`;
    }).join("") || "<li>No hay " + (paths ? "viajes" : holes ? "huecos" : old ? "cambios" : "sitios") + " en este periodo.</li>");
    $$("button", list).forEach((b, i) => {
      b.style.setProperty("--heat", accent(tint(items[i])));
      b.style.setProperty("--share", Math.min(100, 100 * rows[i][2] / (rows[0][2] || 1)) + "%");
    });
    const locations = paths ? picture.stops : items;
    put(marks, locations.map((p, i) => paths ? `<span class="heat-mark" data-heat-stop="${esc(p.n)}">${esc(p.n)}</span>` :
      `<button class="heat-mark" data-heat-item="${i}" data-focus="heat-mark-${esc(itemKey(frame, i))}" aria-label="${i + 1}. ${esc(where(p, data))}">${i + 1}</button>`).join(""));
    points = $$(".heat-mark", marks).map((node, i) => {
      node.style.setProperty("--heat", tint(locations[i]).colors[3]);
      return [node, locations[i]];
    });
    if (!movie && !items[opt.item]) opt.item = null;
    highlight();
  }
  function itemKey(frame, i) {
    const item = frame.items[i];
    if (!item) return null;
    const point = p => [p.x, p.z].join(",");
    return frame.data.view === "paths" ? [item.a, item.b].map(n => point(frame.stops.get(n))).join("/") : point(item);
  }
  function highlight() {
    const index = selected();
    for (const b of $$("[data-heat-item]", panel)) b.setAttribute("aria-pressed", Number(b.dataset.heatItem) === index);
    for (const [b, p] of points) {
      if (!b.hasAttribute("data-heat-stop")) continue;
      const link = shown.items[index];
      b.classList.toggle("on-route", !!link && (p.n === link.a || p.n === link.b));
    }
    scheduleMap();
  }
  function choose(event) {
    const button = event.target.closest("[data-heat-item]");
    if (!button || (controller && !movie) || stale()) return;
    if (movie) { stop(); return; }
    if (!marks.contains(button)) hideTip();
    const index = Number(button.dataset.heatItem);
    opt.item = opt.item === index ? null : index;
    highlight();
    if (opt.item == null) return;
    opt.key = itemKey(shown, index);
    const p = shown.items[index], view = mapView();
    if (shown.data.view === "paths") {
      const a = shown.stops.get(p.a), b = shown.stops.get(p.b);
      // En un teléfono bajo el zoom queda a la derecha, en uno alto queda abajo.
      const width = view.w - (shortScreen.matches ? 144 : 76);
      const height = view.h - (mobileScreen.matches && !shortScreen.matches ? 132 : 100);
      const fit = Math.min(width / Math.max(1, Math.abs(a.x - b.x)), height / Math.max(1, Math.abs(a.z - b.z)));
      camera.x = (a.x + b.x) / 2;
      camera.z = (a.z + b.z) / 2;
      camera.zoom = clamp(fit / view.scale * camera.zoom, 1, 16);
    } else {
      const at = project(view, p.x, p.z);
      if (camera.zoom < 3 || at.x < 32 || at.x > view.w - 32 || at.y < 32 || at.y > view.h - 60) {
        camera.x = p.x;
        camera.z = p.z;
        camera.zoom = p.radius ? clamp(camera.size / (p.radius * 3), 1, 6) : Math.max(4, camera.zoom);
      }
    }
    if (marks.contains(button)) {
      const row = list.querySelector('[aria-pressed="true"]');
      if (row && list.scrollHeight > list.clientHeight) list.scrollTop = row.offsetTop - list.clientHeight / 2;
    } else if (mobileScreen.matches) stage.scrollIntoView({ block: "center" });
  }
  function source() {
    const d = shown?.data, notes = [];
    if (d?.counted_at) notes.push("Contado hasta " + localTime(d.counted_at));
    if (d?.first > d?.since) notes.push("Con datos desde el " + localTime(d.first, shortDate.format));
    $("#map-source").innerHTML = notes.join(" · ");
  }
  function imageChanged() {
    if (visible && shown?.raw && shown.bitmap !== background.bitmap) present(shown);
  }
  function terrainData(frame, holes) {
    const { summary, world_size } = frame.data;
    if (!frame.land || frame.bitmap !== background.bitmap) {
      frame.bitmap = background.bitmap;
      frame.gaps = null;
      frame.land = landOf(summary.walked, world_size);
    }
    if (holes) frame.gaps ??= gaps(summary.walked, frame.land);
  }
  function present(frame) {
    // Los modos secundarios usan el periodo actual incluso si se pidió también el anterior.
    if (frame.old && !opt.compare) {
      frame.normal ??= prepare({ ...frame.data, compare: false });
      frame.normal.keep = frame.keep;
      frame.keep = null;
      frame = frame.normal;
    }
    shown = frame;
    const { data } = frame, progress = data.progress;
    frame.mode = opt.view === data.view ? opt.mode : 0;
    frame.holes = data.view === "zones" && frame.mode === 1;
    source();
    hideTip();
    if (retry.hidden && !controller) status.textContent = empty(data);
    syncResult();
    if (!state.map && data.world_size && camera.size !== data.world_size) {
      camera.size = data.world_size;
      fitMap();
    }
    put($("#heat-progress"), incomplete(data) ? `Contando los días anteriores: ${integer(progress.done)} de ${integer(progress.of)} horas` : "");
    if (!frame.raw) {
      points = [];
      for (const node of [marks, list, $("#heat-title"), $("#heat-note"), $("#heat-glance")]) put(node, "");
      $("#heat-legend").hidden = true;
    } else {
      terrainData(frame, frame.holes);
      const map = frame.land.map;
      panel.style.setProperty("--terrain-tone", map ? `grayscale(.9) brightness(${map.brightness}) contrast(${map.contrast})` : "none");
      surface(frame);
      legend(frame);
      side(frame);
      glance(frame);
    }
    showHours(movie ? data.from : opt.start, movie ? data.to : opt.end, data.hours);
    scheduleMap();
  }

  function arrow(ctx, view, link, on, alpha) {
    const a = shown.stops.get(link.a), b = shown.stops.get(link.b);
    if (!a || !b) return;
    const start = project(view, a.x, a.z), end = project(view, b.x, b.z);
    const dx = end.x - start.x, dy = end.y - start.y;
    const length = Math.hypot(dx, dy);
    if (length < 3) return;
    const bend = Math.min(.2, 95 / length);
    const midX = start.x + dx / 2 - dy * bend, midY = start.y + dy / 2 + dx * bend;
    const angle = Math.atan2(end.y - midY, end.x - midX);
    const spawning = shown.data.view === "spawns";
    const padding = Math.min(mobileScreen.matches ? 10 : 13, length * .4);
    const x = end.x - Math.cos(angle) * padding, y = end.y - Math.sin(angle) * padding;
    const width = 1.4 + 5.5 * link.times / shown.data.picture.links[0].times;
    ctx.save();
    ctx.fillStyle = on ? "#fff" : views[shown.data.view].colors[4];
    ctx.lineJoin = "round";
    ctx.globalAlpha = alpha;
    ctx.beginPath();
    ctx.moveTo(start.x, start.y);
    ctx.quadraticCurveTo(midX, midY, x, y);
    if (spawning) {
      ctx.lineWidth = width + 3;
      ctx.strokeStyle = "#160e23";
      ctx.stroke();
    }
    ctx.strokeStyle = ctx.fillStyle;
    ctx.lineWidth = width;
    ctx.stroke();
    ctx.translate(x, y);
    ctx.rotate(angle);
    const head = Math.min(8 + width, length * .32);
    ctx.beginPath();
    ctx.moveTo(2, 0);
    ctx.lineTo(-head, head * .56);
    ctx.lineTo(-head, -head * .56);
    ctx.closePath();
    if (spawning) {
      ctx.strokeStyle = "#160e23";
      ctx.lineWidth = 2.5;
      ctx.stroke();
    }
    ctx.fill();
    ctx.restore();
  }
  function details(ctx, view) {
    const { data: { view: kind, picture }, holes, mode, old } = shown;
    const index = selected();
    if (holes) {
      ctx.setLineDash([5, 4]);
      shown.items.forEach((p, i) => {
        const { x, y } = project(view, p.x, p.z);
        ctx.strokeStyle = index === i ? "#fff" : "#cfe8ff";
        ctx.lineWidth = index === i ? 2.5 : 1.4;
        ctx.beginPath();
        ctx.arc(x, y, p.radius * view.scale, 0, Math.PI * 2);
        ctx.stroke();
      });
    } else if (old && !mode) return;
    else if (kind === "paths" || kind === "spawns") {
      const chosen = kind === "paths" ? index : null;
      if (mode || kind === "spawns") {
        for (let i = picture.links.length - 1; i >= 0; i--) {
          if (i !== chosen) arrow(ctx, view, picture.links[i], false, chosen == null ? .85 : .21);
        }
      }
      if (chosen != null) arrow(ctx, view, picture.links[chosen], true, 1);
    } else if (kind === "fights" && mode) {
      for (const k of picture.kills) {
        const end = project(view, k.x, k.z);
        const start = k.from ? project(view, ...k.from) : end;
        if (Math.max(start.x, end.x) < -4 || Math.min(start.x, end.x) > view.w + 4 ||
            Math.max(start.y, end.y) < -4 || Math.min(start.y, end.y) > view.h + 4) continue;
        const far = k.meters > 300;
        ctx.fillStyle = far ? "#8bdcff" : "#ff858a";
        if (k.from) {
          ctx.strokeStyle = ctx.fillStyle;
          ctx.lineWidth = 2;
          if (far) ctx.setLineDash([6, 4]);
          ctx.beginPath();
          ctx.moveTo(start.x, start.y);
          ctx.lineTo(end.x, end.y);
          ctx.stroke();
          if (far) ctx.setLineDash([]);
        }
        ctx.beginPath();
        if (far) ctx.rect(end.x - 4, end.y - 4, 8, 8);
        else ctx.arc(end.x, end.y, 4, 0, Math.PI * 2);
        ctx.strokeStyle = "#101419";
        ctx.lineWidth = 3;
        ctx.stroke();
        ctx.fill();
      }
    }
  }

  const terrains = new WeakMap();
  function terrain(bitmap, n) {
    if (!bitmap) return null;
    const cached = terrains.get(bitmap);
    if (cached?.n === n) return cached;
    const canvas = document.createElement("canvas"), side = 3 * n;
    canvas.width = canvas.height = side;
    const ctx = canvas.getContext("2d");
    ctx.translate(0, side);
    ctx.scale(1, -1);
    ctx.drawImage(bitmap, 0, 0, side, side);
    const pixels = ctx.getImageData(0, 0, side, side).data;
    const length = n * n, colors = new Float32Array(length * 3), smooth = new Uint8Array(length);
    let sum = 0, squares = 0;
    for (let i = 0; i < length; i++) {
      const first = 12 * (Math.floor(i / n) * side + i % n);
      let texture = 0;
      for (let c = 0; c < 3; c++) {
        let total = 0, squared = 0;
        for (let row = first + c; row < first + c + 12 * side; row += 4 * side) {
          for (let p = row; p < row + 12; p += 4) {
            total += pixels[p];
            squared += pixels[p] ** 2;
          }
        }
        colors[i * 3 + c] = total / 9;
        texture += Math.sqrt(Math.max(0, squared / 9 - (total / 9) ** 2));
      }
      smooth[i] = texture < 5;
      const light = .2126 * colors[i * 3] + .7152 * colors[i * 3 + 1] + .0722 * colors[i * 3 + 2];
      sum += light;
      squares += light * light;
    }
    // El contraste de CSS gira alrededor del gris medio. Compensarlo mantiene la media cerca de 57.
    const mean = Math.max(1, sum / length), deviation = Math.sqrt(Math.max(0, squares / length - mean * mean));
    const contrast = clamp(19 * mean / (57 * deviation || 1), 1, 1.55);
    const brightness = (127.5 - 70.5 / contrast) / mean;
    const result = { n, brightness, contrast, ...seaMask(n, colors, smooth) };
    terrains.set(bitmap, result);
    return result;
  }

  function seaMask(n, colors, smooth) {
    const length = n * n, sea = new Uint8Array(length), queue = new Int32Array(length);
    const seen = new Uint8Array(length);
    let regions = 0, tail, border, adjacent;
    function visit(i, from, water) {
      if (!water && sea[i]) { adjacent = sea[i]; return; }
      if (seen[i]) return;
      if (water) {
        if (!smooth[i]) return;
        const a = i * 3, b = from * 3;
        if (Math.abs(colors[a] - colors[b]) + Math.abs(colors[a + 1] - colors[b + 1]) +
            Math.abs(colors[a + 2] - colors[b + 2]) > 12) return;
      }
      seen[i] = 1;
      queue[tail++] = i;
    }
    function flood(start, water) {
      if (seen[start]) return;
      tail = adjacent = 0;
      border = false;
      visit(start, start, water);
      for (let k = 0; k < tail; k++) {
        const i = queue[k], x = i % n;
        if (!x || x === n - 1 || i < n || i >= length - n) border = true;
        if (x) visit(i - 1, i, water);
        if (x + 1 < n) visit(i + 1, i, water);
        if (i >= n) visit(i - n, i, water);
        if (i + n < length) visit(i + n, i, water);
      }
      if (water ? tail < length * .01 : border || tail >= 12) return;
      const region = water ? ++regions : adjacent;
      for (let k = 0; k < tail; k++) sea[queue[k]] = region;
    }
    for (let k = 0; k < n; k++) {
      flood(k, true);
      flood(length - n + k, true);
      flood(k * n, true);
      flood(k * n + n - 1, true);
    }
    if (regions) {
      seen.set(sea);
      for (let i = 0; i < length; i++) if (!seen[i]) flood(i, false);
    }
    return { sea, regions };
  }
  function landOf({ cells, cols: n, size }, world) {
    const map = terrain(background.bitmap, n), walked = new Uint8Array(n * n);
    const visits = new Uint32Array((map?.regions || 0) + 1);
    let at = 0, footprints = 0;
    for (let i = 0; i < cells.length; i += 2) {
      at += cells[i];
      const end = at + cells[i + 1];
      footprints += cells[i + 1];
      walked.fill(1, at, end);
      if (map) for (let j = at; j < end; j++) visits[map.sea[j]]++;
      at = end;
    }
    // La foto se comparte entre periodos, pero las huellas que desmienten el mar son de esta consulta.
    const sea = map && new Uint8Array(n * n), free = new Uint8Array(n * n);
    let land = 0, clear = 0;
    for (let i = 0; i < free.length; i++) {
      if (i % n * size >= world || Math.floor(i / n) * size >= world) continue;
      free[i] = 1 - walked[i];
      if (free[i] && map?.sea[i] && visits[map.sea[i]] * 10 <= footprints) sea[i] = 1;
      else { land++; clear += free[i]; }
    }
    return { free, sea, walked, percent: sea && land ? 100 * clear / land : null, map };
  }

  // Distancia euclídea al obstáculo más próximo. Primero por filas, después se busca
  // el mínimo de las parábolas de cada columna, sin recorrer el mapa por cada huella.
  function distances(free, n, bounded) {
    const dist = new Float32Array(free.length), edge = bounded ? 0 : n * 2;
    for (let row = 0; row < free.length; row += n) {
      let d = edge;
      for (let x = 0; x < n; x++) dist[row + x] = d = free[row + x] ? d + 1 : 0;
      d = edge;
      for (let x = n - 1; x >= 0; x--) {
        d = Math.min(d + 1, dist[row + x]);
        dist[row + x] = d * d;
      }
    }
    const sites = new Int32Array(n), cuts = new Float64Array(n), cost = new Float64Array(n);
    for (let x = 0; x < n; x++) {
      let k = 0;
      for (let y = 0; y < n; y++) {
        cost[y] = dist[y * n + x] + y * y;
        let cut = -Infinity;
        while (k) {
          const prev = sites[k - 1];
          cut = (cost[y] - cost[prev]) / (2 * (y - prev));
          if (cut > cuts[k - 1]) break;
          k--;
        }
        cuts[k] = cut;
        sites[k++] = y;
      }
      let j = 0;
      for (let y = 0; y < n; y++) {
        while (j + 1 < k && cuts[j + 1] < y) j++;
        const d = Math.sqrt(cost[sites[j]] + y * (y - 2 * sites[j]));
        dist[y * n + x] = bounded ? Math.min(y + 1, n - y, d) : Math.min(n * Math.SQRT2, d);
      }
    }
    return dist;
  }
  function gaps({ cols: n, size }, { free, sea }) {
    // La costa y el borde limitan los círculos, pero no son huellas y no deben alterar el azul.
    const shade = distances(free, n, false);
    const values = distances(sea ? free.map((v, i) => v && !sea[i]) : free, n, true);
    const candidates = [];
    let max = 1;
    for (let i = 0; i < values.length; i++) {
      const d = values[i];
      if (!d) { shade[i] = 0; continue; }
      max = Math.max(max, shade[i]);
      if (values[i - 1] > d || values[i + 1] > d || values[i - n] > d || values[i + n] > d) continue;
      if (values[i - n - 1] > d || values[i - n + 1] > d || values[i + n - 1] > d || values[i + n + 1] > d) continue;
      candidates.push(i);
    }
    candidates.sort((a, b) => values[b] - values[a]);
    const items = [];
    for (const i of candidates) {
      const x = (i % n + .5) * size, z = (Math.floor(i / n) + .5) * size;
      const radius = Math.max(.5, values[i] - .5) * size;
      if (items.some(p => Math.hypot(p.x - x, p.z - z) < radius + p.radius + size / 2)) continue;
      items.push({ x, z, radius });
      if (items.length === 8) break;
    }
    return { items, values: shade, max };
  }
  function glance({ data: { summary, hours, from, to }, land }) {
    let h = from;
    for (let i = 0; i < hours.length; i++) if (inRange(i, from, to) && hours[i] > hours[h]) h = i;
    const stat = (value, label) => `<div><b>${esc(value)}</b>${esc(label)}</div>`;
    const deaths = summary.deaths === 1 ? "muerte" : "muertes";
    let detail = "";
    if (summary.killed) {
      detail = " · " + integer(summary.killed) + " entre jugadores";
      if (summary.meters != null) detail += (summary.killed === 1 ? ", a " : ", la mitad a menos de ") + integer(summary.meters) + " m";
    }
    put($("#heat-glance"),
      (land.percent == null ? "" : stat(integer(land.percent) + " %", "de la tierra sin pisar")) +
      stat(hours[h] ? hour(h) : "—", "hora con más gente") +
      stat(summary.players == null ? "—" : integer(summary.players), summary.players === 1 ? "jugador distinto" : "jugadores distintos") +
      stat(integer(summary.deaths), deaths + detail));
  }

  function nearby({ size, cols }, x, z, values, maximum) {
    const lo = m => Math.max(0, Math.floor((m - 250) / size)), hi = m => Math.min(cols - 1, Math.floor((m + 250) / size));
    let result = 0;
    for (let j = lo(z); j <= hi(z); j++) {
      for (let i = lo(x); i <= hi(x); i++) {
        if (((i + .5) * size - x) ** 2 + ((j + .5) * size - z) ** 2 > 250 ** 2) continue;
        const value = values[j * cols + i];
        result = maximum ? Math.max(result, value) : result + value;
      }
    }
    return result;
  }
  function inspect(point, view = mapView()) {
    if (!shown?.raw || !mapReady() || controller || stale()) return hideTip();
    const { x, z } = worldAt(view, point.x, point.y);
    if (!withinMap(x, z) || point.x < 0 || point.x > view.w || point.y < 0 || point.y > view.h) return hideTip();
    inspected = { x, z };
    const { data, raw, old, land } = shown, { view: kind, picture: { grid } } = data;
    // Quien coge cosas en tres celdas de al lado cuenta en las tres: su suma diría más veces que la lista. Lo mismo quien pasa.
    const busiest = kind === "paths" || kind === "loot", now = nearby(grid, x, z, raw, busiest);
    let label;
    if (old) {
      const before = nearby(grid, x, z, old, busiest);
      label = amount(kind, before) + " antes · " + amount(kind, now) + " ahora";
    } else if (now) {
      label = amount(kind, now);
      if (busiest) label = (kind === "paths" ? "Han pasado " + label + " por" : "Han cogido algo " + label + " en") + " un mismo punto";
      if (timed(kind) && now >= 60) {
        const one = label === "1 min" || label === "1 h";
        label += now < 3600 ? " jugado" : " jugada";
        if (!one) label += "s";
      }
    } else if (!nearby(data.summary.walked, x, z, land.walked, true)) label = "Nadie ha pasado por aquí";
    else if (kind === "fights") label = "No ha habido combates entre jugadores";
    else if (kind === "loot") label = "No se ha recogido nada";
    else if (kind === "spawns") label = "Sin actividad en la primera media hora";
    else label = data.bases ? "Solo han estado de paso" : "Solo de paso o en una base";
    put(tip, `<b>${coords(x, z)}</b> · 250 m<br>${esc(label)}`);
    tip.hidden = false;
    const left = mobileScreen.matches ? point.x - tip.offsetWidth / 2 : point.x + 14;
    const inset = shortScreen.matches ? 56 : 4;
    tip.style.left = clamp(left, 4, view.w - tip.offsetWidth - inset) + "px";
    const gap = mobileScreen.matches ? 22 : 12;
    tip.style.top = (point.y > tip.offsetHeight + gap + 4 ? point.y - tip.offsetHeight - gap : point.y + gap) + "px";
  }

  function showHours(start, end, bars) {
    const all = !start && end === 24;
    $("#heat-all-day").disabled = all;
    $("#heat-hours-text").textContent = all ? "Todo el día" : hour(start) + " a " + hour(end);
    const peak = bars && Math.max(1, ...bars);
    for (const [h, b] of Array.from(hours.children).entries()) {
      const on = inRange(h, start, end);
      b.setAttribute("aria-pressed", on);
      if (bars) {
        b.style.setProperty("--height", 2 + 26 * bars[h] / peak + "px");
        b.title = hour(h) + " · " + decimal(bars[h]) + " de media";
        b.setAttribute("aria-label", b.title);
      }
    }
  }
  function bindClock() {
    put(hours, Array.from({ length: 24 }, (_, i) =>
      `<button data-heat-hour="${i}" tabindex="${i ? -1 : 0}" aria-label="${hour(i)}"><i></i>${i % 6 ? "" : "<span>" + hour(i) + "</span>"}</button>`).join(""));
    let drag, anchor;
    function focusHour(h) {
      for (const button of hours.children) button.tabIndex = -1;
      hours.children[h].tabIndex = 0;
      hours.children[h].focus({ preventScroll: true });
    }
    function range(a, b) { return { start: Math.min(a, b), end: Math.max(a, b) + 1 }; }
    hours.onpointerdown = e => {
      const b = e.target.closest("button");
      if (!b || e.button !== 0 || drag) return;
      stop();
      hours.setPointerCapture(e.pointerId);
      anchor = Number(b.dataset.heatHour);
      const { left, width } = hours.getBoundingClientRect();
      drag = { id: e.pointerId, left, width };
      focusHour(anchor);
      showHours(anchor, anchor + 1);
    };
    const under = e => clamp(Math.floor((e.clientX - drag.left) * 24 / drag.width), 0, 23);
    hours.onpointermove = e => {
      if (drag?.id !== e.pointerId) return;
      const { start, end } = range(anchor, under(e));
      showHours(start, end);
    };
    hours.onpointerup = e => {
      if (drag?.id !== e.pointerId) return;
      const last = under(e);
      drag = null;
      change(range(anchor, last));
    };
    hours.onlostpointercapture = hours.onpointercancel = () => {
      if (drag) showHours(opt.start, opt.end);
      drag = null;
    };
    hours.onclick = e => {
      if (e.detail || !e.target.closest("button")) return;
      anchor = Number(e.target.closest("button").dataset.heatHour);
      change(range(anchor, anchor));
    };
    hours.onkeydown = e => {
      const h = Number(e.target.dataset.heatHour);
      const next = { ArrowRight: h + 1, ArrowLeft: h - 1, ArrowUp: h + 1, ArrowDown: h - 1, Home: 0, End: 23 }[e.key];
      if (next == null) return;
      e.preventDefault();
      stop();
      if (anchor == null || !e.shiftKey) anchor = h;
      const k = clamp(next, 0, 23);
      focusHour(k);
      if (e.shiftKey) change(range(anchor, k));
      else anchor = k;
    };
    $("#heat-all-day").onclick = () => change({ start: 0, end: 24 });
    play.onclick = playback;
  }
  function playLabel() {
    const label = !movie ? "Reproducir el día" : !movie.frames ? "Cancelar" : movie.paused ? "Seguir" : "Pausar";
    play.title = label;
    play.setAttribute("aria-label", label);
    play.setAttribute("aria-pressed", !!movie && !movie.paused);
    play.textContent = !movie || movie.paused ? "▶" : movie.frames ? "Ⅱ" : "×";
  }
  function stop() {
    if (!movie) return;
    clearTimeout(movie.timer);
    movie = null;
    cancel();
    if (visible) {
      controls();
      if (saved) present(saved);
      poll();
    }
  }
  function advance() {
    if (movie.next >= 24) return stop();
    present(movie.frames[movie.next++]);
    movie.timer = setTimeout(advance, 650);
  }
  async function startMovie(data, pending) {
    const frames = [], levels = colorScale();
    const holes = opt.view === "zones" && opt.mode === 1;
    let last = performance.now(), farthest = 1;
    for (const body of data) {
      const frame = prepare(body);
      if (holes && frame.raw) {
        terrainData(frame, true);
        farthest = Math.max(farthest, frame.gaps.max);
        frame.values = null;
      } else levels.add(frame);
      frames.push(frame);
      if (performance.now() - last > 16) {
        await new Promise(resolve => setTimeout(resolve, 0));
        if (controller !== pending) return;
        last = performance.now();
      }
    }
    const scale = levels.scale();
    for (const frame of frames) {
      frame.scale = scale;
      frame.gapScale = farthest;
    }
    movie.frames = frames;
    playLabel();
    advance();
  }
  function playback() {
    if (!movie) {
      movie = { next: 0 };
      controls();
      load(true);
    } else if (!movie.frames) stop();
    else {
      movie.paused = !movie.paused;
      clearTimeout(movie.timer);
      if (!movie.paused) movie.timer = setTimeout(advance, 650);
      playLabel();
    }
  }

  function bind() {
    put($("#heat-views"), Object.entries(views).map(([id, v]) => `<button data-heat-view="${id}">${v.name}</button>`).join(""));
    for (const button of $$("#heat-views button")) {
      const view = button.dataset.heatView;
      button.style.setProperty("--heat", accent(views[view]));
      button.onclick = () => {
        if (view === opt.view) return stop();
        change({ view, mode: 0, compare: false });
      };
    }
    $("#heat-modes").onclick = e => {
      if (e.target.dataset.heatMode != null) change({ mode: Number(e.target.dataset.heatMode) }, false);
    };
    for (const b of $$("#heat-days button")) b.onclick = () => change({ days: Number(b.dataset.heatDays) });
    $("#heat-bases").onchange = e => change({ bases: e.target.checked });
    compare.onclick = () => change({ compare: !opt.compare });
    list.onclick = marks.onclick = choose;
    bindClock();
    stage.addEventListener("pointermove", e => {
      if (visible && e.pointerType === "mouse" && !e.buttons) inspect(stagePoint(e));
    });
    stage.addEventListener("pointerleave", e => { if (visible && e.pointerType === "mouse") hideTip(); });
    stage.addEventListener("pointerdown", e => {
      if (!visible) return;
      if (movie && !e.target.closest("button")) stop();
      hideTip();
    });
    $(".map-toolbar").addEventListener("click", e => {
      if (!visible) return;
      if (movie) stop();
      if (e.target.closest(".zoom-tools, #fit-map")) hideTip();
    }, true);
    stage.addEventListener("wheel", () => { if (movie) stop(); }, { passive: true });
    stage.addEventListener("keydown", e => {
      if (!visible || e.target !== stage) return;
      if (movie) stop();
      if (e.key === "Escape") hideTip();
      if (e.key === "Enter") inspect({ x: stage.clientWidth / 2, y: stage.clientHeight / 2 });
    });
  }
  function locate([x, z]) {
    stop();
    camera.x = x;
    camera.z = z;
    camera.zoom = Math.max(6, camera.zoom);
    opt.item = null;
    highlight();
    inspect({ x: stage.clientWidth / 2, y: stage.clientHeight / 2 });
    if (mobileScreen.matches) stage.scrollIntoView({ block: "center" });
  }
  function hideTip() {
    inspected = null;
    tip.hidden = true;
  }
  function refresh() {
    if (!visible) return;
    stop();
    load();
  }
  if (state.me) setup();
  return { setup, sync, refresh, draw, inspect, imageChanged, locate, terrain: () => toggle(false), get active() { return active; } };
})();
