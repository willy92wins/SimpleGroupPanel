// test_inventory_db_165.mjs
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const filePath = process.env.INVENTORY_DB_JS || "inventory-db.js";
const src = fs.readFileSync(filePath, "utf8");

function sliceBlock(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  assert.ok(start >= 0, `Missing marker: ${startMarker}`);
  const end = source.indexOf(endMarker, start);
  assert.ok(end > start, `Missing end marker: ${endMarker}`);
  return source.slice(start, end);
}

const photoSource = sliceBlock(src, "  function picture(", "  function silhouette(");

const renderSource = sliceBlock(
  src,
  "    function render(photo) {",
  "    async function read()"
);

function makePhoto(overrides = {}) {
  return {
    schema: 2,
    source: "players.db",
    steam64: "synthetic",
    status: "ok",
    detail: "",
    saved: { saved_at: "2027-01-01T00:00:00Z", db_mtime: "2027-01-01T06:59:00Z", precision_s: 5 },
    catalog: { state: "ready", mods_source: "config", unreadable: [], unknown_classes: [] },
    roots: [0],
    nodes: [
      { id: "one", at: { slot: "Body" }, children: [1] },
      { id: "two", at: { slot: "Cargo", x: 0, y: 0 }, children: [] },
    ],
    read_at: "2027-01-01T07:00:00Z",
    ...overrides,
  };
}

function createHarness(options = {}) {
  const counters = {
    body: 0,
    layout: 0,
    emptyState: 0,
    warnings: 0,
    stamp: 0,
    restore: 0,
    hide: 0,
    target: 0,
    draw: 0,
    remove: 0,
    announce: 0,
  };
  const notices = [];
  const stampedDocs = [];
  let failNextLayout = false;
  let packsScroll = { scrollTop: 140, scrollTo(x, y) { this.scrollTop = y; } };
  let boardScroll = { scrollTop: 80, scrollTo(x, y) { this.scrollTop = y; } };

  const activeEl = { id: "focused-slot" };
  const byId = new Map();
  const parent = new Map();
  const windows = new Map();
  const collapsed = new Set(["one"]);
  const time = {};
  const source = {};
  const document = { activeElement: activeEl };
  const tips = { hide() { counters.hide++; } };
  const body = {
    last: null,
    expandedVacancyPreserved: false,
    querySelector(sel) {
      if (sel === ".invdb-packs") return packsScroll;
      if (sel === ".invdb-board") return boardScroll;
      return null;
    },
    replaceChildren(...args) {
      counters.body++;
      this.last = args;
      this.expandedVacancyPreserved = false;
    },
  };

  let doc;
  const target = (el) => { counters.target++; return { el }; };
  const stamp = (_time, d) => { counters.stamp++; stampedDocs.push(d); };
  const container = () => true;
  const slotOf = (item) => item.at?.slot || "";
  const warnings = (d) => { counters.warnings++; return { kind: "warnings", status: d.status }; };
  const layout = (d) => {
    counters.layout++;
    if (failNextLayout) {
      failNextLayout = false;
      throw new Error("simulated layout failure");
    }
    return { kind: "layout", roots: d.roots.length };
  };
  const emptyState = (d) => { counters.emptyState++; return { kind: "empty", status: d.status }; };
  const draw = () => { counters.draw++; };
  const remove = (w) => { counters.remove++; windows.delete(w.id); };
  const announce = (text) => { counters.announce++; notices.push(text); };
  const restore = () => { counters.restore++; };

  if (options.openDrawer) {
    windows.set("two", {
      id: "two",
      opener: { el: activeEl },
      element: { querySelector: () => ({ textContent: "Pouch" }) },
    });
  }

  const factory = new Function(
    "state",
    `
      let { doc } = state;
      const {
        byId, parent, windows, collapsed, target, document, time, source, tips, body,
        stamp, container, slotOf, warnings, layout, emptyState, draw, remove, announce, restore
      } = state;
      ${photoSource}
      ${renderSource}
      return {
        render(photo) {
          try {
            return render(photo);
          } finally {
            state.doc = doc;
          }
        }
      };
    `
  );

  const state = {
    doc,
    byId,
    parent,
    windows,
    collapsed,
    target,
    document,
    time,
    source,
    tips,
    body,
    stamp,
    container,
    slotOf,
    warnings,
    layout,
    emptyState,
    draw,
    remove,
    announce,
    restore,
  };
  const { render } = factory(state);
  return {
    render,
    state,
    counters,
    notices,
    stampedDocs,
    setFailNextLayout(v) { failNextLayout = v; },
    getPacksScroll: () => packsScroll,
    getBoardScroll: () => boardScroll,
  };
}

test("no-op refresh when only read_at differs preserves DOM, focus, scroll, drawers, collapsed, vacancies and updates stamp/doc/indexes", () => {
  const h = createHarness({ openDrawer: true });
  const a = makePhoto();
  const b = structuredClone(a);
  b.read_at = "2027-01-01T07:03:00Z";

  h.render(a);
  const firstChildren = h.state.body.last;
  h.state.body.expandedVacancyPreserved = true;

  h.render(b);

  assert.strictEqual(h.state.body.last, firstChildren);
  assert.equal(h.state.body.expandedVacancyPreserved, true);
  assert.equal(h.counters.body, 1);
  assert.equal(h.counters.layout, 1);
  assert.equal(h.counters.warnings, 1);
  assert.equal(h.counters.hide, 1);
  assert.equal(h.counters.restore, 1);
  assert.equal(h.counters.target, 1);
  assert.equal(h.counters.draw, 1);
  assert.equal(h.counters.remove, 0);
  assert.equal(h.counters.stamp, 2);
  assert.strictEqual(h.state.doc, b);
  assert.strictEqual(h.stampedDocs.at(-1), b);
  assert.strictEqual(h.state.byId.get("one"), b.nodes[0]);
  assert.strictEqual(h.state.byId.get("two"), b.nodes[1]);
  assert.equal(h.state.parent.get("two"), "one");
  assert.ok(h.state.collapsed.has("one"));
  assert.ok(h.state.windows.has("two"));
  assert.equal(h.getPacksScroll().scrollTop, 140);
  assert.equal(h.getBoardScroll().scrollTop, 80);
});

test("saved stamp-only metadata change updates stamp/doc without DOM replacement", () => {
  const h = createHarness();
  const a = makePhoto();
  const b = structuredClone(a);
  b.read_at = "2027-01-01T07:03:00Z";
  b.saved.saved_at = "2027-01-01T07:02:00Z";
  b.saved.db_mtime = "2027-01-01T07:02:30Z";
  b.saved.precision_s = 10;

  h.render(a);
  h.render(b);

  assert.equal(h.counters.body, 1);
  assert.equal(h.counters.stamp, 2);
  assert.strictEqual(h.state.doc, b);
  assert.strictEqual(h.stampedDocs.at(-1).saved.saved_at, "2027-01-01T07:02:00Z");
});

test("recovery after failed refresh clears error notice even on no-op refresh", () => {
  const h = createHarness();
  const a = makePhoto();
  const b = structuredClone(a);
  b.read_at = "2027-01-01T07:03:00Z";

  h.render(a);
  assert.equal(h.notices.at(-1), "");

  // Simulate read() catch path showing error notice without calling render()
  h.state.announce("No se pudo actualizar. Se conserva la última lectura.");
  assert.equal(h.notices.at(-1), "No se pudo actualizar. Se conserva la última lectura.");

  // Successful retry returns equivalent snapshot
  h.render(b);
  assert.equal(h.counters.body, 1);
  assert.equal(h.notices.at(-1), "");
});

test("rebuilds on status, detail, catalog, root, node, key/extra metadata changes", () => {
  const mutations = [
    ["status partial", (p) => { p.status = "partial"; }],
    ["status no_row", (p) => { p.status = "no_row"; p.roots = []; p.nodes = []; }],
    ["detail change", (p) => { p.status = "partial"; p.detail = "timeout"; }],
    ["catalog.state", (p) => { p.catalog.state = "building"; }],
    ["catalog.mods_source", (p) => { p.catalog.mods_source = "none"; }],
    ["catalog.unreadable", (p) => { p.catalog.unreadable.push("bad.pbo"); }],
    ["catalog.unknown_classes", (p) => { p.catalog.unknown_classes.push("ModItem"); }],
    ["roots change", (p) => { p.roots = [0, 1]; }],
    ["node property change", (p) => { p.nodes[1].at.x = 1; }],
    ["node array reorder", (p) => { p.nodes.reverse(); }],
    ["unknown top-level field", (p) => { p.extra_flag = true; }],
    ["unknown saved field", (p) => { p.saved.extra = "changed"; }],
  ];

  for (const [label, mutate] of mutations) {
    const h = createHarness();
    const a = makePhoto();
    const b = structuredClone(a);
    b.read_at = "2027-01-01T07:03:00Z";
    mutate(b);

    h.render(a);
    h.render(b);
    assert.equal(h.counters.body, 2, `Expected rebuild for: ${label}`);
    assert.equal(h.counters.warnings, 2, `Expected warnings rebuild for: ${label}`);
    assert.equal(h.counters.hide, 2, `Expected tooltip hide for: ${label}`);
    assert.equal(h.counters.restore, 2, `Expected focus restore for: ${label}`);
  }
});

test("reordered object keys conservatively rebuild", () => {
  const h = createHarness();
  const a = makePhoto({
    catalog: { state: "ready", mods_source: "config", unreadable: [], unknown_classes: [] },
  });
  const b = makePhoto({
    read_at: "2027-01-01T07:03:00Z",
    catalog: { unknown_classes: [], unreadable: [], mods_source: "config", state: "ready" },
  });

  h.render(a);
  h.render(b);
  assert.equal(h.counters.body, 2);
});

test("conservative bailout on non-JSON values, in-place mutation, and post-error render", () => {
  // 1. NaN vs null must not falsely compare equal
  {
    const h = createHarness();
    const a = makePhoto();
    a.nodes[0].health = NaN;
    const b = makePhoto({ read_at: "2027-01-01T07:03:00Z" });
    b.nodes[0].health = null;
    h.render(a);
    h.render(b);
    assert.equal(h.counters.body, 2);
  }

  // 2. Undefined / Infinity / -0 vs 0 / Map never falsely skip rebuild
  {
    const h = createHarness();
    const a = makePhoto();
    a.nodes[0].qty = -0;
    const b = makePhoto({ read_at: "2027-01-01T07:03:00Z" });
    b.nodes[0].qty = 0;
    h.render(a);
    h.render(b);
    assert.equal(h.counters.body, 2);
  }

  // 3. Circular reference does not throw and conservatively rebuilds
  {
    const h = createHarness();
    const a = makePhoto();
    a.nodes[0].self = a.nodes[0];
    h.render(a);
    h.render(a);
    assert.equal(h.counters.body, 2);
  }

  // 4. In-place mutation of previously rendered object triggers rebuild
  {
    const h = createHarness();
    const a = makePhoto();
    h.render(a);
    a.detail = "mutated-in-place";
    h.render(a);
    assert.equal(h.counters.body, 2);
  }

  // 5. Failed full render clears signature so next render with old snapshot rebuilds cleanly
  {
    const h = createHarness();
    const a = makePhoto();
    const b = makePhoto({ status: "partial", read_at: "2027-01-01T07:03:00Z" });
    h.render(a);
    h.setFailNextLayout(true);
    assert.throws(() => h.render(b), /simulated layout failure/);
    h.render(a);
    assert.equal(h.counters.body, 2);
  }
});

test("nested names matching stamp fields still trigger a full rebuild",()=>{
  for(const mutate of [p=>{p.nodes[0].read_at='changed'},p=>{p.nodes[0].saved.saved_at='changed'},p=>{p.nodes[0].saved.db_mtime='changed'},p=>{p.nodes[0].saved.precision_s=12}]){
    const h=createHarness();
    const a=makePhoto();
    a.nodes[0].read_at="2027-01-01T07:00:00Z";
    a.nodes[0].saved={saved_at:"2027-01-01T00:00:00Z",db_mtime:"2027-01-01T06:59:00Z",precision_s:5};
    const b=structuredClone(a);
    mutate(b);
    h.render(a);h.render(b);assert.equal(h.counters.body,2);
  }
});

test("unsupported JSON shapes conservatively rebuild",()=>{
  for(const value of [new Date(0),new Map(),{toJSON(){return 'same';}},undefined,Infinity,-0,[,1],{[Symbol('x')]:1}]){
    const h=createHarness();const a=makePhoto();a.nodes[0].extra=value;h.render(a);h.render(a);assert.equal(h.counters.body,2);
  }
});

test("aliased or malformed omitted fields conservatively rebuild", () => {
  for (const mutate of [
    p => { p.nodes[0].saved = p.saved; },
    p => { p.saved.saved_at = NaN; },
    p => { p.saved.saved_at = new Date(0); },
    p => { p.saved.saved_at = {}; },
    p => { p.read_at = {}; },
    p => { p.saved = p; },
  ]) {
    const h = createHarness(); const a = makePhoto(); mutate(a);
    h.render(a); h.render(a); assert.equal(h.counters.body, 2);
  }
});
