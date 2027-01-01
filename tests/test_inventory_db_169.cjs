const fs = require("node:fs");
const a = require("node:assert/strict");
const test = require("node:test");

const SOURCE_PATH = process.env.INVENTORY_DB_JS || require("node:path").join(__dirname, "../sgpanel/static/inventory-db.js");
const src = fs.readFileSync(SOURCE_PATH, "utf8");

function extractBlock(start, end) {
  const i = src.indexOf(start);
  const j = src.indexOf(end, i);
  if (i < 0 || j < i) throw new Error("Missing marker block: " + start);
  return src.slice(i, j);
}

const pictureBlock = extractBlock("  function picture(", "  function silhouette(");
const renderBlock = extractBlock("    function render(photo) {", "    async function read()");

class SyntheticNode {
  constructor(tag, className = "") {
    this.tag = tag;
    this.className = className;
    this.parent = null;
    this.children = [];
    this.attrs = new Map();
    this.connectedRoot = false;
    this.scrollTop = 0;
    this.textContent = "";
    this._listeners = new Map();
  }
  get isConnected() {
    let cur = this;
    while (cur) {
      if (cur.connectedRoot) return true;
      cur = cur.parent;
    }
    return false;
  }
  setAttribute(name, value) {
    this.attrs.set(name, String(value));
  }
  getAttribute(name) {
    return this.attrs.has(name) ? this.attrs.get(name) : null;
  }
  removeAttribute(name) {
    this.attrs.delete(name);
  }
  hasAttribute(name) {
    return this.attrs.has(name);
  }
  append(...nodes) {
    for (const node of nodes) {
      if (!node) continue;
      if (node.parent) {
        const idx = node.parent.children.indexOf(node);
        if (idx >= 0) node.parent.children.splice(idx, 1);
      }
      node.parent = this;
      this.children.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.append(...nodes);
  }
  replaceWith(node) {
    if (!this.parent) return;
    const parent = this.parent;
    const idx = parent.children.indexOf(this);
    if (idx < 0) return;
    if (node.parent) {
      const oldIdx = node.parent.children.indexOf(node);
      if (oldIdx >= 0) node.parent.children.splice(oldIdx, 1);
    }
    parent.children[idx] = node;
    node.parent = parent;
    this.parent = null;
  }
  scrollTo(_x, y) {
    this.scrollTop = y;
  }
  addEventListener(type, fn, opts) {
    const list = this._listeners.get(type) || [];
    list.push({ fn, once: Boolean(opts && opts.once) });
    this._listeners.set(type, list);
  }
  removeEventListener(type, fn) {
    const list = this._listeners.get(type);
    if (!list) return;
    this._listeners.set(type, list.filter(item => item.fn !== fn));
  }
  dispatchEvent(type) {
    const list = this._listeners.get(type);
    if (!list) return;
    this._listeners.set(type, list.filter(item => !item.once));
    for (const item of list) item.fn();
  }
  matches(selector) {
    if (selector.startsWith(".")) {
      const cls = selector.slice(1);
      return this.className.split(/\s+/).includes(cls);
    }
    if (selector.startsWith("[") && selector.endsWith("]")) {
      return this.attrs.has(selector.slice(1, -1));
    }
    return false;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = node => {
      for (const child of node.children) {
        if (child.matches(selector)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const waitMs = ms => new Promise(resolve => setTimeout(resolve, ms));

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makePhoto(nodes, roots = [0], readAt = "2027-01-01T00:00:00Z", status = "ok") {
  return {
    schema: 2,
    steam64: "synthetic",
    status,
    detail: "",
    saved: { saved_at: "2027-01-01T00:00:00Z" },
    catalog: { state: "ready" },
    nodes,
    roots,
    read_at: readAt,
  };
}

function createHarness({ icons, onRequest, canDecode = true }) {
  const requestsByName = new Map();
  const stats = { requests: 0, shows: 0 };
  const iconsReady = Promise.resolve(new Set(icons.map(n => n.toLowerCase())));

  function silhouette() {
    const node = new SyntheticNode("svg", "invdb-art");
    const baseReplaceWith = node.replaceWith.bind(node);
    node.replaceWith = replacement => {
      if (node.isConnected) stats.shows++;
      baseReplaceWith(replacement);
    };
    return node;
  }

  function el(tag, cls) {
    const node = new SyntheticNode(tag, cls ? "invdb-" + cls : "");
    if (tag === "img") {
      let currentSrc = "";
      let attempt = 0;
      let iconName = "";
      Object.defineProperty(node, "src", {
        get() { return currentSrc; },
        set(value) {
          currentSrc = String(value);
          const match = /^\/api\/icons\/(.+)\.png$/.exec(currentSrc);
          iconName = match ? decodeURIComponent(match[1]) : currentSrc;
          attempt = (requestsByName.get(iconName) || 0) + 1;
          requestsByName.set(iconName, attempt);
          stats.requests++;
          if (!canDecode) {
            Promise.resolve()
              .then(() => onRequest(iconName, attempt, node))
              .then(
                () => node.dispatchEvent("load"),
                () => node.dispatchEvent("error")
              );
          }
        },
      });
      if (canDecode) {
        node.decode = () => onRequest(iconName, attempt, node);
      }
    }
    return node;
  }

  const moduleFactory = new Function("env", `
    const { iconsReady, glyph, artwork, silhouette, el, slotOf, container } = env;
${pictureBlock}
    return function createMount(mountEnv) {
      const {
        body, windows, collapsed, document, time, source, tips,
        stamp, target, warnings, emptyState, layout, draw, remove, announce, restore,
      } = mountEnv;
      let doc;
      const byId = new Map();
      const parent = new Map();
${renderBlock}
      return { render, picture, getDoc: () => doc };
    };
  `);

  const createMountRaw = moduleFactory({
    iconsReady,
    glyph: () => "box",
    artwork: {},
    silhouette,
    el,
    slotOf: item => item.at?.slot?.toLowerCase() || "",
    container: item => Boolean(item.grid || item.slots?.length || item.children.length),
  });

  function mount({ bodyNodeIds = null, openDrawerIds = [] } = {}) {
    const wrapper = new SyntheticNode("div", "invdb-wrap");
    wrapper.connectedRoot = true;
    const body = new SyntheticNode("div", "invdb-body");
    wrapper.append(body);

    const mountStats = { body: 0, draws: 0, restores: 0 };
    const baseReplaceChildren = body.replaceChildren.bind(body);
    body.replaceChildren = (...nodes) => {
      mountStats.body++;
      baseReplaceChildren(...nodes);
    };

    const windows = new Map();
    for (const id of openDrawerIds) {
      const winEl = new SyntheticNode("div", "invdb-window");
      const titleEl = new SyntheticNode("div", "invdb-pack-name");
      titleEl.textContent = "Drawer " + id;
      const itemsEl = new SyntheticNode("div", "invdb-drawer-items");
      winEl.append(titleEl, itemsEl);
      wrapper.append(winEl);
      windows.set(id, { id, element: winEl, opener: null });
    }

    const collapsed = new Set();
    const document = { activeElement: null };
    let api;

    const layout = d => {
      const root = new SyntheticNode("div", "invdb-layout");
      const packs = new SyntheticNode("div", "invdb-packs");
      const board = new SyntheticNode("div", "invdb-board");
      for (const item of d.nodes) {
        if (bodyNodeIds && !bodyNodeIds.has(item.id)) continue;
        const tile = new SyntheticNode("div", "invdb-tile");
        tile.setAttribute("data-id", item.id);
        tile.append(api.picture(item));
        packs.append(tile);
      }
      root.append(packs, board);
      return root;
    };

    const draw = win => {
      mountStats.draws++;
      const d = api.getDoc();
      const owner = d.nodes.find(n => n.id === win.id);
      const host = win.element.querySelector(".invdb-drawer-items");
      const tiles = [];
      for (const idx of owner.children) {
        const child = d.nodes[idx];
        const tile = new SyntheticNode("div", "invdb-tile");
        tile.setAttribute("data-id", child.id);
        tile.append(api.picture(child));
        tiles.push(tile);
      }
      host.replaceChildren(...tiles);
    };

    const remove = win => {
      windows.delete(win.id);
      if (win.element.parent) {
        const idx = win.element.parent.children.indexOf(win.element);
        if (idx >= 0) win.element.parent.children.splice(idx, 1);
        win.element.parent = null;
      }
    };

    api = createMountRaw({
      body,
      windows,
      collapsed,
      document,
      time: {},
      source: { hidden: false },
      tips: { hide() {} },
      stamp() {},
      target: () => null,
      warnings: () => new SyntheticNode("div", "invdb-warnings"),
      emptyState: () => new SyntheticNode("div", "invdb-empty"),
      layout,
      draw,
      remove,
      announce() {},
      restore() { mountStats.restores++; },
    });

    return {
      wrapper,
      body,
      windows,
      collapsed,
      document,
      stats: mountStats,
      render: api.render,
      dispose() {
        wrapper.connectedRoot = false;
        windows.clear();
      },
    };
  }

  return {
    stats,
    count: name => requestsByName.get(name.toLowerCase()) || 0,
    mount,
  };
}

test("transient failure then success on next equivalent poll preserves focus, scroll, and expanded controls", async () => {
  const h = createHarness({
    icons: ["syntheticbox"],
    onRequest: (_name, attempt) =>
      attempt === 1 ? Promise.reject(new Error("transient")) : Promise.resolve(),
  });
  const m = h.mount();
  const one = makePhoto([{ id: "one", class: "SyntheticBox", at: {}, slots: ["s"], children: [] }], [0], "a");

  m.render(one);
  await flush();
  a.equal(m.stats.body, 1);
  a.equal(h.count("syntheticbox"), 1);
  a.equal(h.stats.shows, 0);
  a.equal(m.body.querySelectorAll("[data-photo-retry]").length, 1);

  // Must not self-schedule retries before next poll
  await waitMs(15);
  a.equal(h.count("syntheticbox"), 1);

  // Mutate live UI state that unchanged polls must preserve
  const packs = m.body.querySelector(".invdb-packs");
  const board = m.body.querySelector(".invdb-board");
  packs.scrollTop = 120;
  board.scrollTop = 45;
  const focusBtn = new SyntheticNode("button", "invdb-control");
  packs.append(focusBtn);
  m.document.activeElement = focusBtn;
  m.collapsed.add("one");

  const two = structuredClone(one);
  two.read_at = "b";
  m.render(two);
  await flush();

  a.equal(m.stats.body, 1);
  a.equal(m.stats.restores, 1);
  a.equal(h.count("syntheticbox"), 2);
  a.equal(h.stats.shows, 1);
  a.equal(m.body.querySelectorAll("[data-photo-retry]").length, 0);
  const imgs = m.body.querySelectorAll(".invdb-photo");
  a.equal(imgs.length, 1);
  a.equal(m.document.activeElement, focusBtn);
  a.equal(m.body.querySelector(".invdb-packs"), packs);
  a.equal(packs.scrollTop, 120);
  a.equal(board.scrollTop, 45);
  a.equal(m.collapsed.has("one"), true);

  // Subsequent equivalent poll must not re-request the now-loaded image
  const three = structuredClone(one);
  three.read_at = "c";
  m.render(three);
  await flush();
  a.equal(h.count("syntheticbox"), 2);
  a.equal(m.body.querySelector(".invdb-photo"), imgs[0]);
});

test("permanent failure remains on fallback with at most one retry per equivalent poll and no tight loop", async () => {
  const h = createHarness({
    icons: ["brokenbox"],
    onRequest: () => Promise.reject(new Error("permanent 500")),
  });
  const m = h.mount();
  const one = makePhoto([{ id: "one", class: "BrokenBox", at: {}, children: [] }], [0], "a");

  m.render(one);
  await flush();
  await waitMs(15);
  a.equal(m.stats.body, 1);
  a.equal(h.count("brokenbox"), 1);
  a.equal(h.stats.shows, 0);
  a.equal(m.body.querySelectorAll(".invdb-art").length, 1);
  a.equal(m.body.querySelectorAll("[data-photo-retry]").length, 1);

  const two = structuredClone(one);
  two.read_at = "b";
  m.render(two);
  await flush();
  await waitMs(15);
  a.equal(m.stats.body, 1);
  a.equal(h.count("brokenbox"), 2);
  a.equal(h.stats.shows, 0);
  a.equal(m.body.querySelectorAll(".invdb-art").length, 1);
  a.equal(m.body.querySelectorAll("[data-photo-retry]").length, 1);

  const three = structuredClone(one);
  three.read_at = "c";
  m.render(three);
  await flush();
  a.equal(m.stats.body, 1);
  a.equal(h.count("brokenbox"), 3);
  a.equal(h.stats.shows, 0);
  a.equal(m.body.querySelectorAll(".invdb-photo").length, 0);
});

test("in-flight duplicate suppression prevents overlapping requests across equivalent polls", async () => {
  const pending = [];
  const h = createHarness({
    icons: ["slowbox"],
    onRequest: () => {
      const d = deferred();
      pending.push(d);
      return d.promise;
    },
  });
  const m = h.mount();
  const one = makePhoto([{ id: "one", class: "SlowBox", at: {}, children: [] }], [0], "a");

  m.render(one);
  await flush();
  a.equal(h.count("slowbox"), 1);
  a.equal(pending.length, 1);

  // Poll arrives while attempt 1 is still in-flight: must not start attempt 2
  const two = structuredClone(one);
  two.read_at = "b";
  m.render(two);
  await flush();
  a.equal(h.count("slowbox"), 1);

  // Attempt 1 fails -> next poll starts attempt 2
  pending[0].reject(new Error("timeout"));
  await flush();
  a.equal(h.stats.shows, 0);

  const three = structuredClone(one);
  three.read_at = "c";
  m.render(three);
  await flush();
  a.equal(h.count("slowbox"), 2);
  a.equal(pending.length, 2);

  // Poll arrives while attempt 2 is still in-flight: must not start attempt 3
  const four = structuredClone(one);
  four.read_at = "d";
  m.render(four);
  await flush();
  a.equal(h.count("slowbox"), 2);

  // Attempt 2 succeeds -> mounted and never requested again
  pending[1].resolve();
  await flush();
  a.equal(h.stats.shows, 1);

  const five = structuredClone(one);
  five.read_at = "e";
  m.render(five);
  await flush();
  a.equal(h.count("slowbox"), 2);
});

test("successful existing image is never re-requested while a failed sibling retries", async () => {
  const h = createHarness({
    icons: ["goodbox", "flakybox"],
    onRequest: (name, attempt) =>
      name === "flakybox" && attempt === 1 ? Promise.reject(new Error("transient")) : Promise.resolve(),
  });
  const m = h.mount();
  const one = makePhoto([
    { id: "good", class: "GoodBox", at: {}, children: [] },
    { id: "flaky", class: "FlakyBox", at: {}, children: [] },
    { id: "noicon", class: "NoIconBox", at: {}, children: [] },
  ], [0, 1, 2], "a");

  m.render(one);
  await flush();
  a.equal(h.count("goodbox"), 1);
  a.equal(h.count("flakybox"), 1);
  a.equal(h.count("noiconbox"), 0);
  const goodTile = m.body.querySelectorAll(".invdb-tile")[0];
  const goodImg = goodTile.querySelector(".invdb-photo");
  a.ok(goodImg);

  const two = structuredClone(one);
  two.read_at = "b";
  m.render(two);
  await flush();
  a.equal(m.stats.body, 1);
  a.equal(h.count("goodbox"), 1);
  a.equal(h.count("flakybox"), 2);
  a.equal(h.count("noiconbox"), 0);
  a.equal(goodTile.querySelector(".invdb-photo"), goodImg);
  a.equal(m.body.querySelectorAll(".invdb-photo").length, 2);

  const three = structuredClone(one);
  three.read_at = "c";
  m.render(three);
  await flush();
  a.equal(h.count("goodbox"), 1);
  a.equal(h.count("flakybox"), 2);
  a.equal(h.count("noiconbox"), 0);
});

test("body and open drawer retry failed thumbnails independently while preserving drawer state", async () => {
  const h = createHarness({
    icons: ["bodygood", "bodyflaky", "drawergood", "drawerflaky"],
    onRequest: (name, attempt) =>
      (name === "bodyflaky" || name === "drawerflaky") && attempt === 1
        ? Promise.reject(new Error("transient"))
        : Promise.resolve(),
  });
  const m = h.mount({
    bodyNodeIds: new Set(["root-body", "body-flaky"]),
    openDrawerIds: ["drawer-box"],
  });
  const one = makePhoto([
    { id: "root-body", class: "BodyGood", at: { slot: "body" }, children: [1, 2] },
    { id: "body-flaky", class: "BodyFlaky", at: {}, children: [] },
    { id: "drawer-box", class: "DrawerGood", at: {}, children: [3, 4] },
    { id: "drawer-good", class: "DrawerGood", at: {}, children: [] },
    { id: "drawer-flaky", class: "DrawerFlaky", at: {}, children: [] },
  ], [0], "a");

  m.render(one);
  await flush();
  a.equal(m.stats.body, 1);
  a.equal(m.stats.draws, 1);
  a.equal(h.count("bodygood"), 1);
  a.equal(h.count("bodyflaky"), 1);
  a.equal(h.count("drawergood"), 1);
  a.equal(h.count("drawerflaky"), 1);

  const win = m.windows.get("drawer-box");
  a.equal(m.body.querySelectorAll("[data-photo-retry]").length, 1);
  a.equal(win.element.querySelectorAll("[data-photo-retry]").length, 1);

  const drawerHost = win.element.querySelector(".invdb-drawer-items");
  drawerHost.scrollTop = 80;
  const drawerBtn = new SyntheticNode("button", "invdb-drawer-btn");
  win.element.append(drawerBtn);
  m.document.activeElement = drawerBtn;

  const two = structuredClone(one);
  two.read_at = "b";
  m.render(two);
  await flush();

  a.equal(m.stats.body, 1);
  a.equal(m.stats.draws, 1);
  a.equal(m.windows.has("drawer-box"), true);
  a.equal(drawerHost.scrollTop, 80);
  a.equal(m.document.activeElement, drawerBtn);
  a.equal(h.count("bodygood"), 1);
  a.equal(h.count("bodyflaky"), 2);
  a.equal(h.count("drawergood"), 1);
  a.equal(h.count("drawerflaky"), 2);
  a.equal(m.body.querySelectorAll(".invdb-photo").length, 2);
  a.equal(win.element.querySelectorAll(".invdb-photo").length, 2);

  const three = structuredClone(one);
  three.read_at = "c";
  m.render(three);
  await flush();
  a.equal(h.count("bodygood"), 1);
  a.equal(h.count("bodyflaky"), 2);
  a.equal(h.count("drawergood"), 1);
  a.equal(h.count("drawerflaky"), 2);
});

test("mount isolation and disposal do not leak or retry detached fallbacks", async () => {
  const pendingC = deferred();
  const h = createHarness({
    icons: ["alphaflaky", "betagood", "gammapending"],
    onRequest: (name, attempt) => {
      if (name === "alphaflaky" && attempt === 1) return Promise.reject(new Error("transient"));
      if (name === "gammapending") return pendingC.promise;
      return Promise.resolve();
    },
  });

  const mountA = h.mount();
  const mountB = h.mount();
  const photoA = makePhoto([{ id: "a1", class: "AlphaFlaky", at: {}, children: [] }], [0], "a");
  const photoB = makePhoto([{ id: "b1", class: "BetaGood", at: {}, children: [] }], [0], "a");

  mountA.render(photoA);
  mountB.render(photoB);
  await flush();
  a.equal(h.count("alphaflaky"), 1);
  a.equal(h.count("betagood"), 1);

  // Equivalent poll on mountB must not touch mountA's failed fallback
  const photoB2 = structuredClone(photoB);
  photoB2.read_at = "b";
  mountB.render(photoB2);
  await flush();
  a.equal(h.count("alphaflaky"), 1);
  a.equal(h.count("betagood"), 1);

  // Disposing mountA disconnects its subtree; a subsequent poll must not retry detached fallbacks
  mountA.dispose();
  const photoA2 = structuredClone(photoA);
  photoA2.read_at = "b";
  mountA.render(photoA2);
  await flush();
  a.equal(h.count("alphaflaky"), 1);

  // In-flight rejection after disposal must not mark detached fallback or retry
  const mountC = h.mount();
  const photoC = makePhoto([{ id: "c1", class: "GammaPending", at: {}, children: [] }], [0], "a");
  mountC.render(photoC);
  await flush();
  a.equal(h.count("gammapending"), 1);
  const fallbackC = mountC.body.querySelector(".invdb-art");
  mountC.dispose();
  pendingC.reject(new Error("after-dispose"));
  await flush();
  a.equal(fallbackC.hasAttribute("data-photo-retry"), false);
  const photoC2 = structuredClone(photoC);
  photoC2.read_at = "b";
  mountC.render(photoC2);
  await flush();
  a.equal(h.count("gammapending"), 1);
});

test("non-decode load/error fallback path retries failed thumbnail on next equivalent poll", async () => {
  const h = createHarness({
    icons: ["legacybox"],
    canDecode: false,
    onRequest: (_name, attempt) =>
      attempt === 1 ? Promise.reject(new Error("img-error")) : Promise.resolve(),
  });
  const m = h.mount();
  const one = makePhoto([{ id: "one", class: "LegacyBox", at: {}, children: [] }], [0], "a");

  m.render(one);
  await flush();
  a.equal(h.count("legacybox"), 1);
  a.equal(h.stats.shows, 0);
  a.equal(m.body.querySelectorAll("[data-photo-retry]").length, 1);

  const two = structuredClone(one);
  two.read_at = "b";
  m.render(two);
  await flush();
  a.equal(m.stats.body, 1);
  a.equal(h.count("legacybox"), 2);
  a.equal(h.stats.shows, 1);
  a.equal(m.body.querySelectorAll(".invdb-photo").length, 1);

  const three = structuredClone(one);
  three.read_at = "c";
  m.render(three);
  await flush();
  a.equal(h.count("legacybox"), 2);
});

test("legacy thumbnail terminal events detach both listeners", async () => {
  const images=[];
  const h=createHarness({icons:["legacybox"],canDecode:false,onRequest:(_name,attempt,node)=>{
    images.push(node);
    return attempt===1 ? Promise.reject(new Error("img-error")) : Promise.resolve();
  }});
  const m=h.mount();
  const one=makePhoto([{id:"one",class:"LegacyBox",at:{},children:[]}],[0],"a");
  m.render(one); await flush();
  const two=structuredClone(one); two.read_at="b"; m.render(two); await flush();
  a.equal(h.stats.shows,1);a.equal(images.length,2);
  for (const image of images) {
    a.equal((image._listeners.get("load")||[]).length,0,"unused load listener retained");
    a.equal((image._listeners.get("error")||[]).length,0,"unused error listener retained");
  }
});
