// Inventario de players.db. Se pinta únicamente la rama abierta del árbol de índices.
(() => {
  "use strict";

  const mounts = new WeakMap();
  const stack = [];
  const iconsReady = loadIcons();
  const svgNS = "http://www.w3.org/2000/svg";
  const numbers = new Intl.NumberFormat("es-ES", { maximumFractionDigits: 2 });
  // SurvivorBase.InventoryEquipment.playerSlots. HND pertenece a MANOS.
  const slots = [
    ["Shoulder", "Hombro izquierdo"], ["Melee", "Hombro derecho"], ["Vest", "Chaleco"],
    ["Body", "Cuerpo"], ["Hips", "Cinturón"], ["Legs", "Piernas"], ["Back", "Espalda"],
    ["Headgear", "Cabeza"], ["Mask", "Cara"], ["Eyewear", "Ojos"], ["Gloves", "Guantes"],
    ["Feet", "Pies"], ["Armband", "Brazalete"],
  ];
  const labels = new Map([...slots, ["HND", "Manos"], ["Chemlight", "Luz química"], ["WalkieTalkie", "Radio"],
    ["GasCooker", "Hornillo"], ["CookingEquipment", "Utensilios"]].map(([key, text]) => [key.toLowerCase(), text]));
  const names = new Map([
    ["HuntingJacket_Autumn", "Chaqueta de caza"], ["SmallProtectorCase", "Funda protectora"],
    ["WaterBottle", "Botella de agua"], ["MountainBag_Green", "Mochila de montaña"],
    ["Pliers", "Alicates"], ["Hammer", "Martillo"], ["Matches", "Cerillas"],
    ["BandageDressing", "Venda"], ["Rag", "Trapos"], ["TShirt_White", "Camiseta blanca"],
  ]);
  const conditions = {
    pristine: ["●", "Prístino"], worn: ["◕", "Desgastado"], damaged: ["◐", "Dañado"],
    badly_damaged: ["◔", "Muy dañado"], ruined: ["×", "Arruinado"], unknown: ["?", "Estado desconocido"],
  };

  // Trazos propios. El módulo y la vista previa no dependen de la inicialización de app.js.
  const paths = {
    headgear: "M3 15v-3a9 9 0 0 1 18 0v3H3Zm0 0-1 2h13l2 3h3l1-5M8 5v5m8-5v5",
    mask: "M3 13V9Q3 1 12 1T21 9V13H19.8V9Q20 2.2 12 2.2T4.2 9V13ZM2 12 6 14 9 11H15L18 14 22 12 20 18 15 23H9L4 18Z",
    eyewear: "M3 10V9Q3 1 12 1T21 9V10H20V9Q20 2 12 2T4 9V10ZM2 10H22L21 15 19 17H15L13 13H11L9 17H5L3 15ZM4 17 10 22H14L20 17 19 20 14 24H10L5 20Z",
    shoulder: "M1 3 2 1 9 7 11 7 18 15 20 14 23 19 20 22 13 15 14 14ZM10 2 12 1 22 15 16 10ZM2 11 4 9 7 11 6 12 16 21 15 22 5 13 3 16 0 15Z",
    body: "m9 3-5 3-2 12 4 1 2-9-1 11h10l-1-11 2 9 4-1-2-12-5-3-3 4Zm3 4v14M8 15h2m4 0h2",
    vest: "M4 3H8L11 7V20L9 22H5L4 19 6 9ZM20 3H16L13 7V20L15 22H19L20 19 18 9ZM8 2Q12 6 16 2L14 5H10Z",
    back: "M9 5V3h6v2M5 9q0-4 4-4h6q4 0 4 4v12H5ZM3 12v7m18-7v7M8 21v-7h8v7M9 10h6",
    armband: "M4 10Q4 6 9 4L21 14Q20 21 15 22L5 14ZM9 4Q13 1 22 10 24 13 21 14L18 13 12 9ZM11 4Q15 4 21 11L20 12ZM1 9 6 7 3 13 0 12Z",
    gloves: "M22 6 21 11 15 10 12 13 8 16 7 15 10 12 4 14 3 13 9 10 2 11 1 10 9 8 1 8 1 7 9 6 3 5 3 4 12 5 10 2 11 1 16 5ZM16 11 21 12 20 15 23 19 22 20 19 18 19 23 18 23 17 18 15 23 14 23 15 18 12 22 11 21 14 16 11 18 10 17Z",
    hips: "M0 9H8V11H6V13H8V15H0ZM24 9H16V11H18V13H16V15H24ZM7 7H17V9H7ZM7 15H17V17H7ZM7 11H17V13H7ZM20 11H22V13H20Z",
    legs: "M6 3h12l2 18h-6l-2-11-2 11H4Zm0 4h12M6 13h3m6 0h3",
    feet: "M5 3h8v9l7 3q2 1 1 5H3v-6Zm-2 14h18M9 7h4m-4 3h4",
    aid: "M4 5h16l2 3v10l-2 2H4l-2-2V8Zm8 4v7m-3.5-3.5h7",
    box: "m3 7 9-4 9 4v10l-9 4-9-4Zm0 0 9 4 9-4m-9 4v10M8 5l9 4v4",
    chemlight: "m4 17 13-13 3 3L7 20zM3 21l2-2M7 4v3M3 8l3 1m11 5v4m1-5 3 2",
    walkietalkie: "M6 8h12l-1 13H7zM8 8V2m6 6V6h2v2M9 12h6m-6 3h6m-6 3h2",
    gascooker: "M6 21v-6l3-3v-2h6v2l3 3v6ZM6 16h12M3 6l3 4h12l3-4m-9 1q-3-1 0-5 3 4 0 5Z",
    cookingequipment: "M4 10h16v6q0 4-4 4H8q-4 0-4-4ZM2 7h20M9 7V4h6v3M2 12h2m16 0h2",
    clock: "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 6v6l4 2",
    alert: "M12 3 1 21h22ZM12 9v5m0 3v.2",
    close: "M5 5l14 14m0-14L5 19",
    arrow: "M10 5 3 12l7 7m-7-7h18",
  };

  // Glifos propios del contenido. Silueta, sombra y detalles en el mismo sistema de coordenadas.
  const artwork = {
    body: [64, 64,
      "M23 3 32 7 41 3 44 8 55 13 59 23 63 50 54 54 47 33 49 59 33 61 15 59 17 33 10 54 1 50 6 22 10 13 20 8Z",
      "M23 3 32 8 41 3 32 21ZM10 15 16 21 14 29 5 51 10 54 17 33 19 29 16 19ZM49 15 45 23 48 36 49 59 42 57 42 41 39 36ZM2 46 11 49 10 54 1 50ZM53 49 62 45 63 50 54 54ZM15 55 33 57 48 55 49 59 33 61 15 59Z",
      "M20 8 23 17 28 16 32 22 36 16 41 17 44 8M32 22V60M19 23H28V35H19ZM36 23H45V35H36ZM19 26H28M36 26H45M18 45 26 41M38 41 46 45M6 27 13 30M51 30 58 27"],
    shirt: [60, 58,
      "M19 3Q30 11 41 3L51 7 59 20 48 26 44 20 46 54Q31 57 14 54L16 20 12 26 1 20 9 7Z",
      "M9 8 16 15 14 21 9 24 2 20ZM41 6 50 9 44 17 46 54 16 54 43 48 40 22Z",
      "M18 5Q30 19 42 5M3 17 13 23M57 17 47 23M16 50Q30 53 44 50"],
    legs: [50, 60,
      "M8 3H42L45 18 47 48 44 57 29 58 25 24 21 58 6 57 3 48 5 19Z",
      "M8 4H42L43 9H7ZM17 14 25 23 21 58 6 57 15 50 10 42 17 39ZM40 13 46 31 44 57 30 57 38 51 35 33Z",
      "M7 9H43M23 3V17H28V9M6 17 13 11M44 17 37 11M5 22H16V34H5ZM34 22H45V34H34ZM5 26H16M34 26H45M5 50 20 52M30 52 45 50"],
    headgear: [62, 38,
      "M2 28 4 14 10 7 24 3 36 6 42 11 46 21 61 29 55 34 39 32 30 29 12 31Z",
      "M2 28 9 13 25 4 18 14 17 30ZM31 26 46 21 61 29 56 34Z",
      "M4 26 17 27 33 23 46 21M25 4 33 12 35 23M7 29 29 27 55 33"],
    feet: [64, 46,
      "M2 11 12 4 24 11 28 5 42 3 45 15 60 24 63 31 60 36 44 37 40 42 15 42 2 35Z",
      "M2 12 12 14 11 28 22 36 41 35 43 30 61 29 60 36 44 37 40 42 15 42 2 35ZM19 13 27 8 29 21 37 26 30 28Z",
      "M3 31 17 38 40 37 44 32 60 32M4 10 14 13 22 10 25 23 38 28 42 36M29 9 36 12 43 8M14 18 24 15M16 22 26 19M19 26 29 23M36 16 44 13M39 20 47 17"],
    can: [44, 58,
      "M2 6C2 0 42 0 42 6V52C42 58 2 58 2 52Z",
      "M3 9Q22 15 41 9V48Q22 54 3 48ZM9 6Q22 1 35 6 22 10 9 6ZM16 23H30V36H16Z",
      "M2 6Q22 15 42 6M2 51Q22 59 42 51M9 18H35M9 41H35"],
    matches: [42, 56,
      "M2 10 28 1 40 7V46L13 55 2 47Z",
      "M2 10 13 16 13 55 2 47ZM17 20 37 13 37 42 17 49Z",
      "M3 10 13 16 40 7M13 16V54M22 39 31 24M22 28 32 36"],
    back: [48, 68,
      "M17 7V3L30 2 32 7 39 10 44 19 43 33 47 37 45 57 38 60 35 65 13 66 8 60 3 58 1 38 5 33 4 21 7 13ZM20 7H29V5H20Z",
      "M7 16 11 23 37 22 42 14 38 25 11 26 8 40 9 58 4 56 2 37 6 34ZM34 9 42 16 39 29 42 33 38 59 32 65 14 65 10 60 31 58 35 44ZM12 32H35L32 39H16ZM39 35 46 38 45 55 40 58Z",
      "M5 32 10 35 11 56 8 59M42 32 38 35 37 57 41 59M13 11 15 31M33 10 32 31M7 17 13 21H34L42 16M14 32 12 52 16 57 32 56 36 52 34 31ZM14 38H34M17 43H31M4 45H9M39 44H45M12 25H18V29H12ZM29 25H35V29H29Z"],
    case: [80, 60,
      "M4 13 11 9 21 8 22 6 30 5 31 7 53 4 54 2 63 1 64 3 71 3 77 9 79 46 74 52 13 59 4 54 1 18Z",
      "M2 14 10 19 13 58 4 54ZM7 11 71 3 75 7 13 16ZM72 11 76 9 79 46 74 52 13 59 16 54 72 47ZM22 21 65 16 67 43 24 48Z",
      "M4 13 12 18 76 10M12 18 15 57M7 12 9 56M17 16 20 54 71 48 69 11M24 50 22 20 64 15 67 45ZM27 20 29 47M61 17 63 44M19 9 21 20 28 19 27 8M56 5 57 16 64 15 63 4M33 12 32 8 49 6 50 10M43 40 58 38 59 42 44 44Z"],
    pliers: [55, 96,
      "M32 1 31 20 34 26 42 21 50 7 53 19 50 30 40 36 38 44 40 53 33 94 26 93 29 57 26 48 21 53 8 85 1 82 13 47 20 38 21 28 19 17 24 7Z",
      "M24 8 26 24 34 28 41 23 40 30 34 35 37 43 33 49 26 45 16 58 5 84 1 82 13 47 20 38 23 25 20 18ZM36 50 40 53 33 94 29 93Z",
      "M31 19 27 24 40 36M20 39 25 44 37 44M13 49 21 53M28 52 39 54M27 33a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0Z"],
    hammer: [44, 80,
      "M1 6 4 2 25 2 35 5 43 11 30 10 25 14 22 16 24 76 21 79 15 79 13 76 15 16 11 13 3 14 1 11Z",
      "M1 10 13 9 22 11 30 7 42 11 30 10 24 15 21 16 24 76 19 79 19 18 14 17 11 13 3 14ZM3 3H8V13H3Z",
      "M9 3V13M14 16H22M15 27H22M14 70H23"],
    flask: [32, 90,
      "M9 2H23V12L21 14V19L29 31 30 37 28 47 30 59 29 84 25 89 17 87 7 89 3 85 2 59 4 47 2 37 3 31 11 19 11 14 9 12Z",
      "M12 15 16 17 7 34 10 49 7 68 10 88 4 85 2 60 4 48 2 37 3 31 11 20ZM22 26 29 33 29 83 23 87 24 63 22 42ZM2 39H30V57H2Z",
      "M9 11H23M10 15H22M3 36H29M3 58H29M4 65H28M4 71H28M4 77H28"],
    roll: [32, 68,
      "M2 8C2 0 30 0 30 8V60C30 68 2 68 2 60Z",
      "M3 9 8 13 9 65 3 62ZM21 13 30 8 30 60 26 64 19 65ZM12 7Q16 4 21 7 17 10 12 7ZM3 23H29V47H3Z",
      "M2 8C2 16 30 16 30 8M2 58C2 66 30 66 30 58M12 7Q16 4 21 7 17 10 12 7ZM16 29V41M10 35H22"],
    cloth: [32, 60,
      "M7 6 19 2 26 7 25 23 31 50 24 53 24 57 15 56 13 59 7 57 8 53 1 50 6 33Z",
      "M7 6 19 2 26 7 13 11 7 50 1 50 6 33ZM20 8 18 55 23 57ZM25 20 31 50 26 51Z",
      "M13 10 13 30 9 52M19 17 16 49M24 29 25 46"],
  };
  async function loadIcons() {
    for (const delay of [0, 30000]) {
      if (delay) await new Promise(resolve => setTimeout(resolve, delay));
      try {
        const response = await fetch("/api/icons", { credentials: "same-origin" });
        if (!response.ok) continue;
        const data = await response.json();
        if (Array.isArray(data?.classes)) return new Set(data.classes);
      } catch {
        // Las siluetas siguen visibles durante el único reintento.
      }
    }
    return new Set();
  }

  function picture(item, { compact = false } = {}) {
    const key = glyph(item);
    if (compact) return silhouette(key, false);
    // Solo gira la silueta. La casilla y el indicador ↻ ya muestran el giro del objeto.
    const art = artwork[key];
    const wide = !art || art[0] > art[1];
    const turn = item.span && item.span[0] !== item.span[1] && (item.span[0] > item.span[1]) !== wide;
    const fallback = silhouette(key, turn);
    const name = item.class.toLowerCase();
    iconsReady.then(classes => {
      if (fallback.isConnected && classes.has(name)) loadPhoto(fallback, name);
    });
    return fallback;
  }

  const failedPhotos = new WeakMap();
  const loadingPhotos = new WeakSet();

  function loadPhoto(fallback, name) {
    if (!fallback.isConnected || loadingPhotos.has(fallback)) return;
    failedPhotos.delete(fallback);
    fallback.removeAttribute?.("data-photo-retry");
    loadingPhotos.add(fallback);
    const image = el("img", "photo");
    image.alt = "";
    image.setAttribute("aria-hidden", "true");
    image.decoding = "async";
    image.draggable = false;
    let settled = false;
    const show = () => {
      if (settled) return;
      settled = true;
      loadingPhotos.delete(fallback);
      if (fallback.isConnected) fallback.replaceWith(image);
    };
    const fail = () => {
      if (settled) return;
      settled = true;
      loadingPhotos.delete(fallback);
      if (fallback.isConnected) {
        failedPhotos.set(fallback, name);
        fallback.setAttribute?.("data-photo-retry", "");
      }
    };
    const canDecode = typeof image.decode === "function";
    if (!canDecode) {
      const removeListeners = () => {
        image.removeEventListener("load", onLoad);
        image.removeEventListener("error", onError);
      };
      const onLoad = () => {
        removeListeners();
        show();
      };
      const onError = () => {
        removeListeners();
        fail();
      };
      image.addEventListener("load", onLoad, { once: true });
      image.addEventListener("error", onError, { once: true });
    }
    image.src = "/api/icons/" + encodeURIComponent(name) + ".png";
    if (canDecode) image.decode().then(show, fail);
  }

  function retryPhotos(root) {
    if (!root?.querySelectorAll) return;
    for (const fallback of root.querySelectorAll("[data-photo-retry]")) {
      const name = failedPhotos.get(fallback);
      if (fallback.isConnected && name) loadPhoto(fallback, name);
    }
  }

  function silhouette(key, turn) {
    const art = artwork[key];
    if (!art) return icon(key);
    const [w, h, face, shade, lines] = art;
    const image = svg("svg", { class: "invdb-art", "aria-hidden": true,
      viewBox: turn ? "0 0 " + h + " " + w : "0 0 " + w + " " + h });
    const ink = svg("g", turn ? { transform: "translate(" + h + " 0) rotate(90)" } : {});
    ink.append(svg("path", { d: face, fill: "currentColor", "fill-rule": "evenodd" }),
      svg("path", { d: shade, class: "invdb-shade" }), svg("path", { d: lines, class: "invdb-ink" }));
    image.append(ink);
    return image;
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = "invdb-" + cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function svg(tag, attributes) {
    const node = document.createElementNS(svgNS, tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    return node;
  }
  function icon(key) {
    if (key === "melee") key = "shoulder";
    const image = svg("svg", { class: "invdb-icon", viewBox: "0 0 24 24", "aria-hidden": true });
    image.append(svg("path", { d: Object.hasOwn(paths, key) ? paths[key] : paths.box }));
    return image;
  }
  function button(cls, label) {
    const node = el("button", cls);
    node.type = "button";
    node.setAttribute("aria-label", label);
    return node;
  }
  function nameOf(item) {
    return item.display_name?.trim() || names.get(item.class) ||
      item.class.replace(/_/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2");
  }
  function slotOf(item) { return item.at.slot?.toLowerCase() || ""; }
  function slotLabel(slot) { return labels.get(slot.toLowerCase()) || slot; }
  function container(item) { return !!(item.grid || item.slots?.length || item.children.length); }
  function glyph(item) {
    const type = item.class;
    if (/bottle|canteen|flask/i.test(type)) return "flask";
    if (/pliers/i.test(type)) return "pliers";
    if (/hammer/i.test(type)) return "hammer";
    if (/case/i.test(type)) return "case";
    if (/matches/i.test(type)) return "matches";
    if (/can$|canned/i.test(type)) return "can";
    if (/tshirt/i.test(type)) return "shirt";
    if (/pants|trousers/i.test(type)) return "legs";
    if (/boots|shoes/i.test(type)) return "feet";
    if (/bandage|tape|rope|roll/i.test(type)) return "roll";
    if (/aid|vitamin|tablet|medical/i.test(type)) return "aid";
    if (/rag|cloth/i.test(type)) return "cloth";
    if (/bag|pack/i.test(type)) return "back";
    if (/jacket|shirt|coat/i.test(type)) return "body";
    if (slotOf(item) !== "hnd" && labels.has(slotOf(item))) return slotOf(item);
    return container(item) ? "case" : "box";
  }
  function level(item) {
    return item.health?.explicit && !item.flags.includes("state_unreadable") ? item.health.level : "unknown";
  }
  function condition(item) {
    if (item.health?.explicit === false) return ["?", "Estado no guardado"];
    if (item.flags.includes("state_unreadable")) return ["?", "Estado ilegible"];
    return conditions[level(item)] || conditions.unknown;
  }
  function quantity(item) {
    const q = item.quantity;
    if (!q) return item.flags.includes("quantity_scale_unknown") ? "Cantidad desconocida" : "";
    return (q.approx ? "≈" : "") + numbers.format(q.value) + (q.max == null ? "" : " / " + numbers.format(q.max));
  }
  function liquid(item) {
    const l = item.liquid;
    if (!l?.code) return "";
    if (l.code === 512) return "Agua";
    if (l.code === 8192) return "Gasolina";
    return l.name || "Líquido " + l.code;
  }
  function size(pair) { return pair ? pair.join("×") : "Tamaño desconocido"; }
  function location(item) {
    const at = item.at;
    return at.kind === "slot" ? "Ranura " + (typeof at.slot === "string" ? slotLabel(at.slot) : at.slot) :
      `Columna ${at.col + 1}, fila ${at.row + 1}` + (at.flip ? ", girado" : "");
  }
  function describe(item, parent) {
    return [nameOf(item), item.class, parent && nameOf(parent), location(item), size(item.span || item.size),
      item.fits === false && "Fuera de rejilla", !item.known && "Clase desconocida", condition(item).join(" "),
      (qty => qty && "Cantidad " + qty)(quantity(item)), liquid(item)].filter(Boolean).join(" · ");
  }
  function itemButton(item, cls, parent) {
    const canOpen = container(item);
    const inStrip = cls === "equipped" && !parent;
    const action = inStrip ? "Mostrar sección de " : "Abrir ";
    const tile = button(cls, (canOpen ? action : "") + describe(item, parent));
    tile.dataset.id = item.id;
    tile.dataset.level = level(item);
    if (!item.known || (cls === "tile" && !item.span)) {
      tile.classList.add("invdb-unknown");
      tile.append(el("b", "question", "?"));
    } else tile.append(picture(item));
    if (level(item) !== "unknown") tile.append(el("span", "dot"));
    if (item.at.flip) tile.append(el("span", "turn", "↻"));
    // El esquema 2 no indica el tipo de contador. Solo normalizar usos reconocibles.
    const q = item.quantity;
    if (q?.max > 0 && (item.liquid?.code || /bottle|canteen|flask|bandage|tape|matches|can$|canned/i.test(item.class))) {
      const meter = el("span", "meter");
      meter.style.setProperty("--invdb-fill", Math.min(1, Math.max(0, q.value / q.max)) * 100 + "%");
      tile.append(meter);
    } else if (q) {
      tile.append(el("span", "units", (q.approx ? "≈" : "") + numbers.format(q.value)));
    }
    if (canOpen) {
      if (!inStrip) tile.setAttribute("aria-haspopup", "dialog");
      const mark = svg("svg", { class: "invdb-chevron", "aria-hidden": true, viewBox: "0 0 16 10" });
      mark.append(svg("path", { d: "M3 3l5 4 5-4", stroke: "currentColor", "stroke-width": 1.5, fill: "none" }));
      tile.append(mark);
    }
    return tile;
  }

  function socket(key, item, partial, parent) {
    const cell = el("div", "socket");
    cell.dataset.slot = key.toLowerCase();
    if (item) {
      cell.append(itemButton(item, "equipped", parent));
    } else {
      const empty = el("span", "vacant");
      empty.tabIndex = 0;
      empty.setAttribute("role", "img");
      empty.setAttribute("aria-label", slotLabel(key) + (partial ? " · Sin confirmar" : " · Vacía"));
      empty.append(icon(key.toLowerCase()));
      cell.append(empty);
    }
    return cell;
  }

  // Los accesorios no declarados y las ranuras de mods conservan su nombre y orden.
  function sockets(keys, items, partial, parent) {
    const remaining = new Set(items);
    const strip = el("div", parent ? "sockets" : "board");
    strip.setAttribute("role", "group");
    strip.setAttribute("aria-label", parent ? "Accesorios de " + nameOf(parent) : "Ranuras de equipo");
    const vacant = [];
    const bySlot = remaining.size !== 0 && keys.length !== 0 ? new Map() : null;
    if (bySlot) {
      for (const item of remaining) {
        const slot = slotOf(item);
        const bucket = bySlot.get(slot);
        if (bucket) bucket.items.push(item);
        else bySlot.set(slot, { items: [item], next: 0 });
      }
    }
    for (const key of keys) {
      const bucket = bySlot ? bySlot.get(key.toLowerCase()) : undefined;
      const item = bucket && bucket.next < bucket.items.length ? bucket.items[bucket.next++] : undefined;
      if (parent && !item) {
        vacant.push(key);
        continue;
      }
      remaining.delete(item);
      strip.append(socket(key, item, partial, parent));
    }
    for (const item of remaining) strip.append(socket(item.at.slot || "Sin ranura", item, partial, parent));
    if (vacant.length) {
      const count = vacant.length;
      const noun = count === 1 ? "hueco" : "huecos";
      const status = partial ? "sin confirmar" : (count === 1 ? "libre" : "libres");
      const label = `${count} ${noun} ${status}`;
      const owner = " en " + nameOf(parent);
      const toggle = button("show-vacant", "+" + label + owner);
      const mark = svg("svg", { class: "invdb-icon", "aria-hidden": true, viewBox: "0 0 18 18" });
      mark.append(svg("path", { d: "M7 4l5 5-5 5" }));
      const text = el("span", null, "+" + label);
      toggle.append(mark, text);
      const group = el("div", "vacancies");
      for (const key of vacant) group.append(socket(key, null, partial, parent));
      fold(group, toggle, true);
      toggle.onclick = () => {
        fold(group, toggle, !group.hidden);
        text.textContent = group.hidden ? "+" + label : label;
        toggle.setAttribute("aria-label", text.textContent + owner);
      };
      strip.append(toggle, group);
    }
    return strip;
  }

  function positive(n) { return Number.isSafeInteger(n) && n > 0; }
  function fits(item, grid) {
    const { col, row } = item.at;
    if (!grid || item.fits === false || !Number.isSafeInteger(col) || !Number.isSafeInteger(row) ||
        col < 0 || row < 0 || col >= grid.w || row >= grid.h) return false;
    if (!item.span) return true; // Ancla conocida, huella desconocida.
    const [w, h] = item.span;
    return positive(w) && positive(h) && col + w <= grid.w && row + h <= grid.h;
  }
  function place(item, pack) {
    const tile = itemButton(item, "tile", pack);
    const { col, row } = item.at;
    // El lector ya intercambió los ejes de size para construir span cuando flip es true.
    const [w, h] = item.span || [1, 1];
    tile.style.gridColumn = (col + 1) + " / span " + w;
    tile.style.gridRow = (row + 1) + " / span " + h;
    if (w === 1 && h === 1) {
      tile.classList.add("invdb-single");
      // En los bordes, extender el área táctil hacia dentro de la rejilla.
      if (!col) tile.classList.add("invdb-first-col");
      else if (col + 1 === pack.grid.w) tile.classList.add("invdb-last-col");
      if (!row) tile.classList.add("invdb-first-row");
      else if (row + 1 === pack.grid.h) tile.classList.add("invdb-last-row");
    }
    return tile;
  }

  // Unión de huellas por franjas. No reserva una matriz del tamaño de una rejilla de mod.
  function capacity(grid, cargo) {
    const boxes = cargo.map(({ at, span }) => {
      const [w, h] = span || [1, 1];
      return { x: at.col, right: at.col + w, y: at.row, bottom: at.row + h };
    }).sort((a, b) => a.x - b.x);
    const edgeSet = new Set();
    for (const box of boxes) {
      edgeSet.add(box.y);
      edgeSet.add(box.bottom);
    }
    const edges = [...edgeSet].sort((a, b) => a - b);
    const bands = edges.length - 1;
    const visits = boxes.length * bands;
    let used = bands >= 128 && Number.isSafeInteger(visits) && visits >= 100000
      ? sweepCapacity(boxes, edges, grid)
      : null;
    if (used === null) {
      used = 0;
      for (let i = 1; i < edges.length; i++) {
        const edge = edges[i];
        const dy = edge - edges[i - 1];
        let right = 0;
        for (const box of boxes) {
          if (box.y >= edge || box.bottom < edge) continue;
          used += Math.max(0, box.right - Math.max(box.x, right)) * dy;
          right = Math.max(right, box.right);
        }
      }
    }
    const prefix = cargo.some(item => !item.span) ? "≥" : "";
    return "(" + prefix + used + "/" + grid.w * grid.h + ")";
  }

  function sweepCapacity(boxes, edges, grid) {
    const width = grid.w;
    const height = grid.h;
    if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) ||
        width <= 0 || height <= 0 || !Number.isSafeInteger(width * height)) {
      return null;
    }
    const bands = edges.length - 1;
    if (bands <= 0) return null;
    for (const box of boxes) {
      if (!Number.isSafeInteger(box.x) || !Number.isSafeInteger(box.right) ||
          !Number.isSafeInteger(box.y) || !Number.isSafeInteger(box.bottom)) {
        return null;
      }
      if (box.x < 0 || box.y < 0 || box.right <= box.x || box.bottom <= box.y ||
          box.right > width || box.bottom > height) {
        return null;
      }
    }
    const index = new Map();
    for (let i = 0; i < edges.length; i++) index.set(edges[i], i);
    const cover = new Int32Array(4 * bands);
    const length = new Float64Array(4 * bands);
    const update = (node, left, right, ql, qr, delta) => {
      if (ql <= left && right <= qr) {
        cover[node] += delta;
      } else {
        const mid = (left + right) >> 1;
        if (ql < mid) update(node * 2, left, mid, ql, qr, delta);
        if (qr > mid) update(node * 2 + 1, mid, right, ql, qr, delta);
      }
      if (cover[node] > 0) {
        length[node] = edges[right] - edges[left];
      } else if (right - left === 1) {
        length[node] = 0;
      } else {
        length[node] = length[node * 2] + length[node * 2 + 1];
      }
    };
    const events = [];
    for (const box of boxes) {
      const y1 = index.get(box.y);
      const y2 = index.get(box.bottom);
      events.push({ x: box.x, y1, y2, delta: 1 }, { x: box.right, y1, y2, delta: -1 });
    }
    events.sort((a, b) => a.x - b.x || a.delta - b.delta);
    let used = 0;
    for (let i = 0; i < events.length;) {
      const x = events[i].x;
      while (i < events.length && events[i].x === x) {
        const event = events[i++];
        update(1, 0, bands, event.y1, event.y2, event.delta);
      }
      if (i >= events.length) break;
      const nextX = events[i].x;
      if (nextX > x) used += length[1] * (nextX - x);
    }
    return used;
  }

  function contents(doc, pack, counter) {
    const body = el("div", "contents");
    const children = pack.children.map(index => doc.nodes[index]);
    const attached = children.filter(item => item.at.kind === "slot");
    if (attached.length || pack.slots?.length) {
      body.append(sockets(pack.slots || [], attached, doc.status === "partial", pack));
    }
    const grid = pack.grid;
    const usable = grid && positive(grid.w) && positive(grid.h);
    const cargo = [], outside = [];
    for (const child of children) {
      if (child.at.kind !== "cargo") continue;
      if (usable && fits(child, grid)) cargo.push(child);
      else outside.push(child);
    }
    counter.textContent = usable ? capacity(grid, cargo) : "";
    if (usable) {
      const board = el("div", "grid");
      board.setAttribute("role", "group");
      board.setAttribute("aria-label", nameOf(pack) + " · " + size([grid.w, grid.h]) + " " + counter.textContent);
      board.style.setProperty("--invdb-cols", grid.w);
      board.style.setProperty("--invdb-rows", grid.h);
      for (const child of cargo) board.append(place(child, pack));
      const scroll = el("div", "scroll");
      scroll.append(board);
      body.append(scroll);
      if (grid.source === "inferred") {
        board.classList.add("invdb-inferred");
        body.append(el("span", "estimate", "Tamaño mínimo estimado"));
      }
    }
    if (pack.flags.includes("cargo_ambiguous")) body.append(el("span", "estimate", "Rejilla ambigua según config"));
    if (outside.length) {
      const tray = el("div", "outside");
      const title = el("strong", "outside-title", "Fuera de rejilla");
      title.prepend(icon("alert"));
      tray.append(title);
      for (const item of outside) tray.append(itemButton(item, "entry", pack));
      body.append(tray);
    }
    return body;
  }
  function packHeading(item, nested = false) {
    const title = el("h4", "pack-title");
    if (nested) title.append(el("span", "crumb", "…"));
    title.append(el("span", "pack-name", nameOf(item)), el("span", "capacity"));
    return title;
  }
  function character(doc, held) {
    const column = el("section", "character");
    const person = svg("svg", { class: "invdb-figure", viewBox: "0 0 180 430", "aria-hidden": true });
    person.append(svg("use", { href: "#loadout-survivor" }));
    const hands = el("div", "hands");
    hands.append(el("h3", "heading", "Manos"));
    if (held) {
      const head = packHeading(held);
      hands.append(head, itemButton(held, "held"));
      if (container(held)) hands.append(contents(doc, held, head.querySelector(".invdb-capacity")));
    } else {
      const empty = el("div", "unheld");
      empty.setAttribute("role", "img");
      empty.setAttribute("aria-label", doc.status === "partial" ? "Manos sin confirmar" : "Manos vacías");
      hands.append(empty);
    }
    const quick = el("div", "quick");
    quick.setAttribute("aria-hidden", "true");
    for (let i = 1; i <= 7; i++) quick.append(el("span", "key", i));
    column.append(person, hands, quick);
    return column;
  }
  function fold(section, control, closed) {
    section.hidden = closed;
    control.setAttribute("aria-expanded", String(!closed));
  }
  function layout(doc, collapsed) {
    const roots = doc.roots.map(i => doc.nodes[i]);
    const held = roots.find(item => slotOf(item) === "hnd");
    const equipment = roots.filter(item => item !== held);
    const keys = slots.map(([key]) => key);
    const rank = new Map(keys.map((key, i) => [key.toLowerCase(), i]));
    const order = item => rank.get(slotOf(item)) ?? keys.length;
    equipment.sort((a, b) => order(a) - order(b));
    const panels = el("div", "layout");
    const cargo = el("section", "cargo");
    const board = sockets(keys, equipment, doc.status === "partial");
    const packs = el("div", "packs");
    const controls = new Map([...board.querySelectorAll("button")].map(b => [b.dataset.id, b]));
    for (const item of equipment.filter(container)) {
      const section = el("section", "pack");
      section.dataset.pack = item.id;
      const head = el("div", "pack-head");
      const title = packHeading(item);
      const dismiss = button("fold", "Plegar " + nameOf(item));
      dismiss.append(icon("close"));
      head.append(picture(item, { compact: true }), title, dismiss);
      section.append(head, contents(doc, item, title.querySelector(".invdb-capacity")));
      const control = controls.get(item.id);
      control.setAttribute("aria-description", "Mostrar esta sección en Equipo. Enter o espacio para ir a su contenido.");
      fold(section, control, collapsed.has(item.id));
      packs.append(section);
    }
    if (!packs.childElementCount) packs.append(el("p", "muted", "Sin contenedores equipados."));
    cargo.append(el("h3", "heading", "Equipo"), board, packs);
    panels.append(character(doc, held), cargo);
    return panels;
  }

  function warnings(doc) {
    const { catalog } = doc;
    const messages = [];
    if (doc.status === "partial") messages.push("Lectura parcial" + (doc.detail ? " · " + doc.detail : ""));
    if (catalog.state !== "ready") messages.push(catalog.state === "building" ? "Catálogo en preparación" : "Error de catálogo");
    if (catalog.mods_source === "none") messages.push("Sin lista de mods, solo vanilla");
    const notice = el("div", "notices");
    function report(entries, single, many) {
      if (!entries.length) return;
      const line = el("span", "warning", entries.length + " " + (entries.length === 1 ? single : many));
      const examples = entries.slice(0, 3).join(", ");
      line.append(el("span", "examples", examples + (entries.length > 3 ? "…" : "")));
      notice.append(line);
    }
    if (messages.length) notice.append(el("span", "warning", messages.join(" · ")));
    report(catalog.unreadable, "PBO ilegible", "PBO ilegibles");
    report(catalog.unknown_classes, "clase desconocida", "clases desconocidas");
    if (notice.childElementCount) notice.prepend(icon("alert"));
    return notice;
  }
  function emptyState(doc) {
    const line = el("div", "empty");
    const titles = { no_row: "Sin inventario guardado", no_data: "Sin datos de inventario",
      catalog_building: "Preparando el catálogo", error: "No se pudo leer el inventario" };
    line.append(icon("back"), el("strong", "empty-title", titles[doc.status] || "Inventario vacío"));
    if (doc.detail && doc.status !== "partial") line.append(el("p", "muted", doc.detail));
    return line;
  }
  function stamp(node, doc) {
    const { saved_at, db_mtime, precision_s } = doc.saved;
    const date = new Date(saved_at || db_mtime || NaN);
    node.hidden = !Number.isFinite(date.getTime()) || ["no_row", "no_data", "error", "catalog_building"].includes(doc.status);
    if (node.hidden) return;
    const clock = date.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
    node.title = (saved_at ? "Guardado" : "Modificación de la base") + " · " + date.toISOString().slice(0, 19).replace("T", " ") + " UTC" +
      (saved_at && precision_s ? " · Precisión " + precision_s + " s" : "");
    const minutes = Math.max(0, Math.floor((Date.now() - date) / 60000));
    node.replaceChildren(icon("clock"), saved_at ? `Guardado hace ${minutes} min` : "Guardado antes de " + clock);
  }

  // Las ventanas son hermanas dentro de la ficha. La jerarquía se deduce de los datos,
  // no del orden de apertura (un estuche también puede abrirse desde la rejilla principal).
  const mobile = matchMedia("(max-width: 640px)");
  function bringForward(win) {
    const index = stack.indexOf(win);
    if (index >= 0) stack.splice(index, 1);
    stack.push(win);
    const isMobile = mobile.matches;
    stack.forEach((entry, i) => {
      const z = String(20 + i);
      if (entry.element.style.zIndex !== z) entry.element.style.zIndex = z;
      const inert = isMobile && entry !== win;
      if (entry.element.inert !== inert) entry.element.inert = inert;
    });
  }
  function position(win, x = win.x, y = win.y) {
    if (mobile.matches) return;
    const rect = win.element.closest("dialog")?.getBoundingClientRect();
    const right = Math.min(innerWidth, rect?.right ?? innerWidth);
    const left = Math.max(0, rect?.left ?? 0);
    const width = win.element.offsetWidth, height = win.element.offsetHeight;
    if (x == null) {
      // Dejar libre la columna de origen y espacio debajo para la ficha del objeto.
      const strip = win.element.closest(".invdb-root").querySelector(".invdb-board").getBoundingClientRect();
      if (strip.left - width - 16 >= left + 8) {
        x = strip.left - width - 16;
        y = Math.max(strip.top, strip.bottom - height / 2);
      }
    }
    win.x = Math.max(left + 8, Math.min(x ?? (left + right - width) / 2, right - width - 8));
    win.y = Math.max(8, Math.min(y ?? (innerHeight - height) / 2, innerHeight - height - 8));
    win.element.style.left = win.x + "px";
    win.element.style.top = win.y + "px";
  }
  function windowShell(win, close) {
    const dialog = win.element;
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "false");
    dialog.tabIndex = -1;
    const bar = el("div", "bar");
    const back = button("back", "Atrás");
    back.append(icon("arrow"), "Atrás");
    const dismiss = button("close", "Cerrar");
    dismiss.append(icon("close"));
    dismiss.title = "Cerrar (Esc)";
    dismiss.onclick = back.onclick = () => close(win);
    win.summary = el("div", "summary");
    bar.append(back, win.summary, dismiss);
    dialog.append(bar, win.panel);
    dialog.addEventListener("focusin", () => bringForward(win));
    dialog.addEventListener("pointerdown", () => bringForward(win));
    dialog.addEventListener("click", event => {
      // Al desplegar los huecos puede crecer tanto el ancho como el alto.
      if (event.target.closest(".invdb-show-vacant")) position(win);
    });
    let offset;
    bar.onpointerdown = event => {
      if (mobile.matches || event.button !== 0 || event.target.closest("button")) return;
      event.preventDefault();
      bar.setPointerCapture(event.pointerId);
      offset = [event.clientX - win.x, event.clientY - win.y];
      dialog.focus({ preventScroll: true });
    };
    bar.onpointermove = event => {
      if (bar.hasPointerCapture(event.pointerId)) position(win, event.clientX - offset[0], event.clientY - offset[1]);
    };
  }
  // Un único tooltip por ficha, también para los objetos de las ventanas.
  function tooltips(wrapper, byId, signal) {
    const tip = el("div", "tip");
    tip.setAttribute("role", "tooltip");
    tip.hidden = true;
    wrapper.append(tip);
    let anchor;
    function hide() {
      anchor = null;
      tip.hidden = true;
    }
    function positionTip() {
      if (!anchor) return;
      const r = anchor.getBoundingClientRect();
      const bounds = anchor.closest(".invdb-packs, .invdb-panel, .invdb-board")?.getBoundingClientRect();
      const hands = anchor.closest(".invdb-hands")?.getBoundingClientRect();
      const clipTop = Math.max(0, bounds?.top ?? 0, hands?.top ?? 0);
      const clipBottom = Math.min(innerHeight, bounds?.bottom ?? innerHeight, hands?.bottom ?? innerHeight);
      if (!anchor.isConnected || !r.width || (hands && clipTop >= clipBottom) ||
          r.bottom <= clipTop || r.top >= clipBottom) return hide();
      const win = anchor.closest(".invdb-window");
      const full = win && mobile.matches;
      const canvas = (full ? win : wrapper.querySelector(".invdb-layout")).getBoundingClientRect();
      const floating = win && !full;
      const host = floating ? win.closest("dialog")?.getBoundingClientRect() : null;
      const left = (floating ? Math.max(0, host?.left ?? 0) : Math.max(0, canvas.left)) + 8;
      const right = (floating ? Math.min(innerWidth, host?.right ?? innerWidth) : Math.min(innerWidth, canvas.right)) - 8;
      const top = Math.max(0, win ? 0 : canvas.top) + 8;
      const bottom = Math.min(innerHeight, win ? innerHeight : canvas.bottom) - 8;
      const grid = anchor.closest(".invdb-grid")?.getBoundingClientRect();
      const side = full && grid && right - grid.right - 8 >= 210;
      tip.style.setProperty("--invdb-tip-limit", (side ? right - grid.right - 8 : right - left) + "px");
      const w = tip.offsetWidth, h = tip.offsetHeight;
      const box = win?.getBoundingClientRect();
      const cargo = anchor.closest(".invdb-cargo")?.getBoundingClientRect();
      const mid = (r.top + r.bottom - h) / 2;
      const choices = [];
      if (side) choices.push([grid.right + 8, grid.top]);
      if (full) choices.push([left, anchor.closest(".invdb-contents").getBoundingClientRect().bottom + 8]);
      else if (box) choices.push([box.right - w, box.bottom + 8], [box.right - w, box.top - h - 8],
        [box.right + 8, mid], [box.left - w - 8, mid]);
      if (cargo) choices.push([cargo.left - w - 8, mid]);
      choices.push([r.right + 8, mid], [r.left - w - 8, mid], [r.left, r.bottom + 8], [r.left, r.top - h - 8]);
      if (cargo) choices.push([r.left, cargo.top - h - 8]);

      // Comprobar la posición ya acotada. Una corrección contra el borde puede tapar la ×.
      const headers = (full ? win : wrapper).querySelectorAll(
        ".invdb-heading, .invdb-pack-head, .invdb-bar, .invdb-contents > .invdb-estimate"
      );
      const avoid = Array.from(headers, el => el.getBoundingClientRect())
        .filter(rect => rect.width && rect.bottom > top && rect.top < bottom);
      // En una sola columna también caben fichas entre dos cabeceras consecutivas.
      if (cargo) {
        for (const rect of avoid) {
          const y = rect.bottom + 4;
          choices.push([r.left, y], [r.right + 8, y], [r.left - w - 8, y]);
        }
      }
      const positions = choices.map(([x, y]) => [
        Math.max(left, Math.min(x, right - w)), Math.max(top, Math.min(y, bottom - h))
      ]);
      const clear = ([x, y], rect) => x + w <= rect.left || x >= rect.right || y + h <= rect.top || y >= rect.bottom;
      const safe = p => avoid.every(rect => clear(p, rect));
      const [x, y] = positions.find(p => clear(p, r) && safe(p)) || positions.find(safe) || positions[0];
      tip.style.left = x + "px";
      tip.style.top = y + "px";
    }
    function show(control) {
      if (!control) return hide();
      if (control === anchor) return;
      anchor = control;
      const item = byId.get(control.dataset.id);
      if (!item) {
        tip.replaceChildren(el("span", "tip-slot", control.getAttribute("aria-label")));
      } else {
        const head = el("div", "tip-head");
        head.dataset.level = level(item);
        const state = level(item) === "worn" ? "Buen estado" : condition(item)[1];
        head.append(el("span", "dot"), el("strong", "name", nameOf(item)), el("span", "condition", state));
        const body = el("div", "tip-body");
        const info = el("div", "info");
        info.append(el("code", "class", item.class));
        const amount = [quantity(item), liquid(item)].filter(Boolean).join(" · ");
        if (amount) info.append(el("span", "amount", amount));
        const place = item.at.kind === "slot" ? slotLabel(item.at.slot) : location(item);
        info.append(el("span", "muted", place + " · " + size(item.span || item.size)));
        if (!item.known) info.append(el("span", "estimate", "Clase desconocida"));
        body.append(picture(item), info);
        tip.replaceChildren(head, body);
      }
      tip.hidden = false;
      positionTip();
    }
    const selector = "button[data-id], .invdb-vacant";
    for (const type of ["focusin", "pointerover"]) {
      wrapper.addEventListener(type, event => show(event.target.closest(selector)), { signal });
    }
    wrapper.addEventListener("pointerleave", hide, { signal });
    wrapper.addEventListener("focusout", hide, { signal });
    window.addEventListener("resize", positionTip, { signal });
    window.addEventListener("scroll", positionTip, { capture: true, signal });
    return { show, hide, tip };
  }

  function mount(node, steam, fetchJson) {
    dispose(node);
    const controller = new AbortController();
    const { signal } = controller;
    const wrapper = el("section", "root");
    wrapper.setAttribute("aria-label", "Inventario");
    const main = el("div", "main");
    const header = el("div", "header");
    const title = el("h2", "title", "Inventario");
    title.tabIndex = -1;
    title.prepend(icon("back"));
    const time = el("span", "stamp");
    const source = el("span", "source", "Tamaños según config");
    const notice = el("div", "notice", "Cargando inventario…");
    notice.setAttribute("role", "status");
    const body = el("div", "body");
    header.append(title, time, source);
    main.append(header, notice, body);
    wrapper.append(main);
    node.replaceChildren(wrapper);
    const windows = new Map(), byId = new Map(), parent = new Map();
    const tips = tooltips(wrapper, byId, signal);
    const collapsed = new Set();
    let doc, loading = false, poll, inlineOrigin;

    function announce(text) {
      notice.textContent = text;
      const top = stack.at(-1);
      if (text && mobile.matches && top && wrapper.contains(top.element)) top.panel.prepend(notice);
      else main.insertBefore(notice, body);
    }
    function pathTo(id) {
      const path = [];
      for (let cursor = id; cursor; cursor = parent.get(cursor)) path.unshift(cursor);
      return path;
    }
    function draw(win) {
      const item = byId.get(win.id);
      const names = pathTo(win.id).map(id => nameOf(byId.get(id)));
      const path = names.join(" › ");
      const head = packHeading(item, names.length > 1);
      win.summary.replaceChildren(picture(item, { compact: true }), head);
      win.element.setAttribute("aria-label", path);
      win.summary.title = path;
      win.panel.replaceChildren(contents(doc, item, head.querySelector(".invdb-capacity")));
      position(win);
    }

    // Restaurar el control de origen aunque cambien los índices del documento.
    function target(control) {
      if (!control || !wrapper.contains(control)) return null;
      const owner = control.closest(".invdb-window");
      return { owner: owner?.dataset.window, id: control.dataset.id, cls: control.classList[0],
        hands: !!control.closest(".invdb-hands"),
        pack: control.closest(".invdb-pack")?.dataset.pack, slot: control.closest(".invdb-socket")?.dataset.slot };
    }
    function restore(ref) {
      if (!ref) return;
      const scope = ref.owner ? windows.get(ref.owner)?.element : main;
      const candidates = scope?.querySelectorAll("." + CSS.escape(ref.cls)) || [];
      let control = [...candidates].find(el => el.dataset.id === ref.id && !!el.closest(".invdb-hands") === ref.hands &&
        el.closest(".invdb-pack")?.dataset.pack === ref.pack && el.closest(".invdb-socket")?.dataset.slot === ref.slot);
      const hiddenGroup = control?.closest(".invdb-vacancies[hidden]");
      if (hiddenGroup) control = hiddenGroup.previousElementSibling;
      if (ref.pack && (!control || control.closest(".invdb-pack[hidden]"))) {
        control = body.querySelector('.invdb-board [data-id="' + CSS.escape(ref.pack) + '"]');
      }
      const top = stack.at(-1);
      const fallback = top && wrapper.contains(top.element) ? top.element : title;
      (control || fallback).focus({ preventScroll: true });
    }
    function remove(win) {
      windows.delete(win.id);
      stack.splice(stack.indexOf(win), 1);
      win.element.remove();
      main.inert = mobile.matches && windows.size > 0;
      if (stack.length) stack.at(-1).element.inert = false;
      if (win.element.contains(notice)) announce(notice.textContent);
    }
    function close(win) {
      tips.hide();
      for (const other of windows.values()) {
        if (pathTo(other.id).includes(win.id)) remove(other);
      }
      restore(win.opener);
    }
    function open(control) {
      const id = control.dataset.id;
      let win = windows.get(id);
      if (!win) {
        const previous = stack.at(-1);
        win = { id, element: el("section", "window"), panel: el("div", "panel") };
        if (previous && !mobile.matches) {
          win.x = previous.x + 24;
          win.y = previous.y + 24;
        }
        windows.set(id, win);
        win.element.dataset.window = id;
        windowShell(win, close);
        wrapper.append(win.element);
        draw(win);
      }
      win.opener = target(control);
      bringForward(win);
      main.inert = mobile.matches;
      const first = win.panel.querySelector(".invdb-tile, .invdb-equipped, .invdb-entry, .invdb-show-vacant");
      (first || win.element).focus({ preventScroll: true });
    }

    function showPack(control, keyboard) {
      const id = control.dataset.id;
      const section = body.querySelector('[data-pack="' + CSS.escape(id) + '"]');
      collapsed.delete(id);
      fold(section, control, false);
      const packs = section.parentElement;
      packs.scrollTop += section.getBoundingClientRect().top - packs.getBoundingClientRect().top;
      section.scrollIntoView({ block: "nearest" });
      inlineOrigin = keyboard ? id : null;
      if (keyboard) {
        const first = section.querySelector("button[data-id], .invdb-show-vacant") || section.querySelector(".invdb-fold");
        first.focus({ preventScroll: true });
        first.scrollIntoView({ block: "nearest" });
      }
    }
    function activate(event) {
      if (event.repeat) return;
      if (event.type === "click" && event.target.closest(".invdb-show-vacant")) {
        tips.hide();
        return;
      }
      const dismiss = event.target.closest(".invdb-fold");
      if (dismiss && event.type === "click") {
        const section = dismiss.closest(".invdb-pack");
        const id = section.dataset.pack;
        const button = body.querySelector('.invdb-board [data-id="' + CSS.escape(id) + '"]');
        collapsed.add(id);
        fold(section, button, true);
        inlineOrigin = null;
        button.focus({ preventScroll: true });
        if (event.detail) tips.hide();
        return;
      }
      const control = event.target.closest("button[data-id]");
      if (!control) return;
      const inStrip = control.hasAttribute("aria-expanded");
      if (event.type === "keydown" && event.key !== "Enter" && !(inStrip && event.key === " ")) return;
      event.preventDefault();
      if (!container(byId.get(control.dataset.id))) {
        tips.show(control);
        return;
      }
      if (inStrip) {
        tips.hide();
        showPack(control, event.type === "keydown" || !event.detail);
        return;
      }
      if (event.type === "click" && event.detail && event.pointerType !== "touch") return;
      tips.hide();
      open(control);
    }
    for (const type of ["click", "dblclick", "keydown"]) wrapper.addEventListener(type, activate, { signal });
    document.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      const win = stack.at(-1);
      if (!win && inlineOrigin && wrapper.contains(event.target) &&
          event.target.closest(".invdb-pack")?.dataset.pack === inlineOrigin) {
        event.preventDefault();
        body.querySelector('.invdb-board [data-id="' + CSS.escape(inlineOrigin) + '"]').focus({ preventScroll: true });
        inlineOrigin = null;
        return;
      }
      if (!win && !tips.tip.hidden && wrapper.contains(event.target)) {
        event.preventDefault();
        tips.hide();
        return;
      }
      const origin = event.target instanceof Element ? event.target : document.activeElement;
      if (!win || !wrapper.contains(win.element) || win.element.closest("dialog") !== origin?.closest("dialog")) return;
      event.preventDefault(); // La ficha puede ser un <dialog> modal del panel.
      close(win);
    }, { signal, capture: true });
    window.addEventListener("resize", () => {
      main.inert = mobile.matches && windows.size > 0;
      for (const win of windows.values()) {
        win.element.inert = mobile.matches && win !== stack.at(-1);
        position(win);
      }
    }, { signal });

    function render(photo) {
      const nextSignature = snapshotSignature(photo);
      const unchanged = Boolean(doc && nextSignature !== null && nextSignature === renderedSignature);
      let focus = unchanged ? null : target(document.activeElement);
      if (!unchanged) renderedSignature = null;
      doc = photo;
      byId.clear();
      parent.clear();
      for (const item of doc.nodes) {
        byId.set(item.id, item);
        for (const index of item.children) parent.set(doc.nodes[index].id, item.id);
      }
      stamp(time, doc);
      source.hidden = !doc.roots.length;
      if (unchanged) {
        if (doc.status === "ok" || doc.status === "partial") {
          retryPhotos(body);
          for (const win of windows.values()) retryPhotos(win.element);
        }
        announce("");
        return;
      }
      const available = doc.status === "ok" || doc.status === "partial";
      tips.hide();
      for (const id of collapsed) if (!byId.has(id) || !container(byId.get(id))) collapsed.delete(id);
      const scroll = body.querySelector(".invdb-packs")?.scrollTop || 0;
      const slotScroll = body.querySelector(".invdb-board")?.scrollTop || 0;
      body.replaceChildren(warnings(doc), available && doc.roots.length ? layout(doc, collapsed) : emptyState(doc));
      if (scroll) body.querySelector(".invdb-packs")?.scrollTo(0, scroll);
      if (slotScroll) body.querySelector(".invdb-board")?.scrollTo(0, slotScroll);
      const removed = [];
      for (const win of [...windows.values()].reverse()) {
        const item = byId.get(win.id);
        const inStrip = item && !parent.has(win.id) && slotOf(item) !== "hnd";
        if (available && item && !inStrip && container(item)) draw(win);
        else {
          removed.push(win.element.querySelector(".invdb-pack-name").textContent);
          if (focus?.owner === win.id) focus = win.opener;
          remove(win);
        }
      }
      const closed = removed.slice(0, 3).join(", ") + (removed.length > 3 ? "…" : "");
      announce(closed ? "Ventanas cerradas al actualizar el inventario · " + closed : "");
      restore(focus);
      renderedSignature = nextSignature;
    }
    let renderedSignature = null;
    function snapshotSignature(photo) {
      if (!photo || typeof photo !== "object" || Array.isArray(photo) || typeof photo.toJSON === "function") return null;
      const saved = photo.saved && typeof photo.saved === "object" && !Array.isArray(photo.saved) ? photo.saved : null;
      const INVALID = {};
      let seenSaved = false;
      try {
        return JSON.stringify(photo, function (key, value) {
          const raw = this[key];
          if (saved && raw === saved) {
            if (seenSaved || this !== photo || key !== "saved") throw INVALID;
            seenSaved = true;
          }
          if (raw && typeof raw === "object") {
            if (typeof raw.toJSON === "function" || Object.getOwnPropertySymbols(raw).length) throw INVALID;
            if (!Array.isArray(raw)) {
              const proto = Object.getPrototypeOf(raw);
              if (proto !== Object.prototype && proto !== null) throw INVALID;
            }
          }
          if (typeof value === "number") {
            if (!Number.isFinite(value) || Object.is(value, -0)) throw INVALID;
          } else if (value === undefined || typeof value === "function" || typeof value === "symbol" || typeof value === "bigint") {
            throw INVALID;
          }
          if ((this === photo && key === "read_at") ||
              (this === saved && (key === "saved_at" || key === "db_mtime" || key === "precision_s"))) {
            if (value !== null && typeof value === "object") throw INVALID;
            return undefined;
          }
          return value;
        });
      } catch {
        return null;
      }
    }
    async function read() {
      if (loading || signal.aborted) return;
      loading = true;
      poll = setTimeout(() => { poll = null; tick(); }, 180000);
      try {
        const data = await fetchJson(signal);
        if (signal.aborted) return;
        if (data.steam64 !== steam || data.photo?.steam64 !== steam || data.photo?.schema !== 2) {
          dispose(node);
          node.textContent = "La respuesta de inventario no corresponde a esta ficha.";
          return;
        }
        if (!data.photo.saved || typeof data.photo.saved !== "object" || Array.isArray(data.photo.saved)) {
          throw new TypeError("Invalid inventory snapshot: saved");
        }
        render(data.photo);
      } catch (error) {
        if (signal.aborted) return;
        if (error.status === 401 || error.status === 403) {
          dispose(node);
          node.hidden = true;
          return;
        }
        announce(doc ? "No se pudo actualizar. Se conserva la última lectura." : "No se pudo consultar el inventario.");
        // Se vuelve a pedir en el próximo repaso, a los 30 s, y no a los tres minutos.
        clearTimeout(poll);
        poll = null;
      } finally {
        loading = false;
      }
    }
    function tick() {
      if (!node.isConnected) { dispose(node); return; }
      if (document.hidden || !node.getClientRects().length) return;
      if (doc) stamp(time, doc);
      if (poll == null) read();
    }
    const timer = setInterval(tick, 30000);
    document.addEventListener("visibilitychange", tick, { signal });
    mounts.set(node, () => {
      controller.abort();
      clearInterval(timer);
      clearTimeout(poll);
      for (const win of windows.values()) remove(win);
      wrapper.remove();
    });
    read();
  }
  function dispose(node) {
    mounts.get(node)?.();
    mounts.delete(node);
  }
  window.SGInventoryDb = { mount, dispose };
})();
