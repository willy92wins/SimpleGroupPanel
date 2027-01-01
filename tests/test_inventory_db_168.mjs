import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { fileURLToPath } from "node:url";

const SOURCE_PATH = process.env.INVENTORY_DB_JS || fileURLToPath(new URL("../sgpanel/static/inventory-db.js", import.meta.url));
const SOURCE_TEXT = fs.readFileSync(SOURCE_PATH, "utf8");
function block(startMarker, endMarker) {
  const start = SOURCE_TEXT.indexOf(startMarker);
  const end = SOURCE_TEXT.indexOf(endMarker, start + startMarker.length);
  assert.ok(start >= 0 && end > start, `Missing source markers: ${startMarker} / ${endMarker}`);
  return SOURCE_TEXT.slice(start, end);
}
const EXTRACTED = {
  stampSrc: block("  function stamp(node, doc) {", "  // Las ventanas"),
  photoSrc: block("  function picture(", "  function silhouette("),
  mountSrc: block("    function render(photo) {", "    const timer = setInterval"),
};

function createElement() {
  return {
    hidden: false,
    title: "",
    textContent: "",
    isConnected: true,
    children: [],
    replaceChildrenCalls: 0,
    replaceChildren(...items) {
      this.replaceChildrenCalls += 1;
      this.children = items;
    },
    querySelector() {
      return null;
    },
    getClientRects() {
      return [{}];
    },
  };
}

function makeResponse({
  steam = "76561198000000001",
  outerSteam,
  photoSteam,
  schema = 2,
  status = "ok",
  readAt = "2026-06-15T10:35:00.000Z",
  saved = { saved_at: "2026-06-15T10:30:00.000Z", db_mtime: "2026-06-15T10:30:00.000Z", precision_s: 30 },
  omitSaved = false,
  roots = [0],
  nodes = [
    { id: "pack-1", children: [1] },
    { id: "apple-1", children: [] },
  ],
} = {}) {
  const photo = {
    steam64: photoSteam ?? steam,
    schema,
    status,
    read_at: readAt,
    roots,
    nodes,
  };
  if (!omitSaved) photo.saved = saved;
  return {
    steam64: outerSteam ?? steam,
    photo,
  };
}

function createHarness({ responses = [], steam = "76561198000000001" } = {}) {
  const queue = [...responses];
  const announcements = [];
  const timers = new Map();
  let nextTimerId = 1;
  let fetchCalls = 0;
  let disposeCalls = 0;
  let layoutCalls = 0;
  let emptyStateCalls = 0;

  const node = createElement();
  const time = createElement();
  const sourceEl = createElement();
  const body = createElement();
  const docObj = { hidden: false, activeElement: null };
  const signal = { aborted: false };

  const env = {
    steam,
    node,
    time,
    source: sourceEl,
    body,
    document: docObj,
    signal,
    byId: new Map(),
    parent: new Map(),
    collapsed: new Set(),
    windows: new Map(),
    tips: { hide() {} },
    icon(name) {
      return `[icon:${name}]`;
    },
    target() {
      return null;
    },
    restore() {},
    container(item) {
      return Array.isArray(item?.children) && item.children.length > 0;
    },
    slotOf(item) {
      return item?.slot ?? "";
    },
    draw() {},
    remove() {},
    warnings(d) {
      return { kind: "warnings", status: d.status };
    },
    layout(d) {
      layoutCalls += 1;
      return { kind: "layout", roots: [...d.roots], nodeIds: d.nodes.map((n) => n.id) };
    },
    emptyState(d) {
      emptyStateCalls += 1;
      return { kind: "empty", status: d.status };
    },
    announce(msg) {
      announcements.push(msg);
    },
    dispose() {
      disposeCalls += 1;
    },
    setTimeout(fn, ms) {
      const id = nextTimerId++;
      timers.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    async fetchJson(sig) {
      fetchCalls += 1;
      if (sig?.aborted) throw new Error("Aborted");
      assert.ok(queue.length > 0, `Unexpected fetchJson call #${fetchCalls} with empty response queue`);
      const next = queue.shift();
      if (typeof next === "function") return await next(sig);
      if (next instanceof Error) throw next;
      return next;
    },
  };

  const factory = new Function(
    "env",
    `
      const {
        steam, node, time, source, body, document, signal,
        byId, parent, collapsed, windows, tips,
        icon, target, restore, container, slotOf, draw, remove,
        warnings, layout, emptyState, announce, dispose,
        setTimeout, clearTimeout, fetchJson
      } = env;
      let doc = null;
      let loading = false;
      let poll = null;
      ${EXTRACTED.photoSrc}
      ${EXTRACTED.stampSrc}
      ${EXTRACTED.mountSrc}
      return {
        read,
        tick,
        stamp,
        getState: () => ({ doc, loading, poll, renderedSignature }),
      };
    `,
  );

  const runtime = factory(env);

  async function flushReads() {
    for (let i = 0; i < 50; i += 1) {
      await Promise.resolve();
      if (!runtime.getState().loading) return;
    }
    throw new Error("Timed out waiting for read() to settle");
  }

  function firePoll() {
    const id = runtime.getState().poll;
    assert.notEqual(id, null, "Expected an active poll timer");
    const entry = timers.get(id);
    assert.ok(entry, "Expected poll timer callback to be registered");
    timers.delete(id);
    entry.fn();
  }

  return {
    read: runtime.read,
    tick: runtime.tick,
    stamp: runtime.stamp,
    flushReads,
    firePoll,
    enqueue(...items) {
      queue.push(...items);
    },
    getState() {
      return {
        ...runtime.getState(),
        byId: env.byId,
        parent: env.parent,
        collapsed: env.collapsed,
        node,
        time,
        source: sourceEl,
        body,
        document: docObj,
        signal,
        announcements,
        timers,
        fetchCalls,
        disposeCalls,
        layoutCalls,
        emptyStateCalls,
      };
    },
  };
}

test("valid -> malformed (saved: null) -> next tick valid preserves last UI/state and recovers", async () => {
  const v1 = makeResponse({
    saved: { saved_at: "2026-06-15T10:30:00.000Z", db_mtime: "2026-06-15T10:30:00.000Z", precision_s: 30 },
    nodes: [
      { id: "pack-1", children: [1] },
      { id: "apple-1", children: [] },
    ],
  });
  const malformed = makeResponse({
    saved: null,
    roots: [],
    nodes: [],
  });
  const v2 = makeResponse({
    readAt: "2026-06-15T10:50:00.000Z",
    saved: { saved_at: "2026-06-15T10:45:00.000Z", db_mtime: "2026-06-15T10:45:00.000Z", precision_s: 15 },
    nodes: [
      { id: "pack-2", children: [1] },
      { id: "medkit-2", children: [] },
    ],
  });

  const harness = createHarness({ responses: [v1, malformed, v2] });

  // 1. Initial valid read populates UI, indexes, signature, and timestamp.
  await harness.read();
  let state = harness.getState();
  state.collapsed.add("pack-1");
  const v1Signature = state.renderedSignature;
  const v1Body = state.body.children;
  const v1Title = state.time.title;

  assert.strictEqual(state.doc, v1.photo);
  assert.deepEqual([...state.byId.keys()], ["pack-1", "apple-1"]);
  assert.equal(state.parent.get("apple-1"), "pack-1");
  assert.ok(typeof v1Signature === "string" && v1Signature.length > 0);
  assert.equal(state.time.hidden, false);
  assert.match(v1Title, /Guardado · 2026-06-15 10:30:00 UTC · Precisión 30 s/);
  assert.equal(state.source.hidden, false);
  assert.notEqual(state.poll, null);
  assert.equal(state.timers.get(state.poll)?.ms, 180000);

  // 2. Scheduled poll fires and receives malformed saved: null.
  harness.firePoll();
  await harness.flushReads();
  state = harness.getState();

  assert.equal(state.fetchCalls, 2);
  assert.strictEqual(state.doc, v1.photo);
  assert.deepEqual([...state.byId.keys()], ["pack-1", "apple-1"]);
  assert.equal(state.parent.get("apple-1"), "pack-1");
  assert.equal(state.collapsed.has("pack-1"), true);
  assert.equal(state.renderedSignature, v1Signature);
  assert.strictEqual(state.body.children, v1Body);
  assert.equal(state.time.hidden, false);
  assert.equal(state.time.title, v1Title);
  assert.equal(state.source.hidden, false);
  assert.equal(state.disposeCalls, 0);
  assert.equal(state.node.hidden, false);
  assert.equal(state.announcements.at(-1), "No se pudo actualizar. Se conserva la última lectura.");
  assert.equal(state.poll, null);
  assert.equal(state.timers.size, 0);
  assert.equal(state.loading, false);

  // 3. Next tick calls actual stamp(time, doc) without throwing and recovers with v2.
  const stampsBeforeTick = state.time.replaceChildrenCalls;
  assert.doesNotThrow(() => harness.tick());
  assert.equal(harness.getState().time.replaceChildrenCalls, stampsBeforeTick + 1);

  await harness.flushReads();
  state = harness.getState();

  assert.equal(state.fetchCalls, 3);
  assert.strictEqual(state.doc, v2.photo);
  assert.deepEqual([...state.byId.keys()], ["pack-2", "medkit-2"]);
  assert.equal(state.parent.get("medkit-2"), "pack-2");
  assert.equal(state.time.hidden, false);
  assert.match(state.time.title, /Guardado · 2026-06-15 10:45:00 UTC · Precisión 15 s/);
  assert.deepEqual(state.body.children[1].nodeIds, ["pack-2", "medkit-2"]);
  assert.equal(state.announcements.at(-1), "");
  assert.notEqual(state.poll, null);
});

test("non-object, array, and missing saved shapes are rejected without mutating previous snapshot", async () => {
  const v1 = makeResponse();
  const malformedCases = [
    makeResponse({ omitSaved: true, roots: [], nodes: [] }),
    makeResponse({ saved: [], roots: [], nodes: [] }),
    makeResponse({ saved: "2026-06-15T10:30:00.000Z", roots: [], nodes: [] }),
    makeResponse({ saved: 123, roots: [], nodes: [] }),
    makeResponse({ saved: true, roots: [], nodes: [] }),
  ];

  const harness = createHarness({ responses: [v1] });
  await harness.read();
  const prevBody = harness.getState().body.children;
  const prevSig = harness.getState().renderedSignature;

  for (const bad of malformedCases) {
    harness.enqueue(bad);
    harness.firePoll();
    await harness.flushReads();
    const state = harness.getState();
    assert.strictEqual(state.doc, v1.photo);
    assert.strictEqual(state.body.children, prevBody);
    assert.equal(state.renderedSignature, prevSig);
    assert.equal(state.poll, null);
    assert.equal(state.announcements.at(-1), "No se pudo actualizar. Se conserva la última lectura.");
    // Next tick still executes stamp cleanly and retries.
    const recovery = makeResponse({ readAt: "2026-06-15T10:36:00.000Z" });
    harness.enqueue(recovery);
    assert.doesNotThrow(() => harness.tick());
    await harness.flushReads();
    assert.notEqual(harness.getState().poll, null);
    // Re-anchor v1 reference check for next iteration
    v1.photo = harness.getState().doc;
  }
});

test("initial malformed response leaves doc null, announces initial error, and recovers on next tick", async () => {
  const malformed = makeResponse({ saved: null });
  const valid = makeResponse({
    saved: { saved_at: "2026-06-15T10:40:00.000Z", db_mtime: "2026-06-15T10:40:00.000Z", precision_s: 60 },
    nodes: [{ id: "crate-1", children: [] }],
  });

  const harness = createHarness({ responses: [malformed, valid] });
  await harness.read();
  let state = harness.getState();

  assert.equal(state.doc, null);
  assert.equal(state.byId.size, 0);
  assert.equal(state.parent.size, 0);
  assert.equal(state.body.children.length, 0);
  assert.equal(state.announcements.at(-1), "No se pudo consultar el inventario.");
  assert.equal(state.disposeCalls, 0);
  assert.equal(state.poll, null);
  assert.equal(state.loading, false);

  assert.doesNotThrow(() => harness.tick());
  await harness.flushReads();
  state = harness.getState();

  assert.equal(state.fetchCalls, 2);
  assert.strictEqual(state.doc, valid.photo);
  assert.deepEqual([...state.byId.keys()], ["crate-1"]);
  assert.equal(state.time.hidden, false);
  assert.match(state.time.title, /Guardado · 2026-06-15 10:40:00 UTC · Precisión 60 s/);
  assert.notEqual(state.poll, null);
});

test("valid saved objects with null timestamp values are accepted", async () => {
  const mtimeOnly = makeResponse({
    saved: { saved_at: null, db_mtime: "2026-06-15T09:15:00.000Z", precision_s: null },
  });
  const allNull = makeResponse({
    status: "no_row",
    saved: { saved_at: null, db_mtime: null, precision_s: null },
    roots: [],
    nodes: [],
  });

  const harness = createHarness({ responses: [mtimeOnly, allNull] });
  await harness.read();
  let state = harness.getState();

  assert.strictEqual(state.doc, mtimeOnly.photo);
  assert.equal(state.time.hidden, false);
  assert.match(state.time.title, /Modificación de la base · 2026-06-15 09:15:00 UTC/);
  assert.ok(state.time.children[1].startsWith("Guardado antes de "));
  assert.notEqual(state.poll, null);
  assert.doesNotThrow(() => harness.tick());

  await harness.read();
  state = harness.getState();

  assert.strictEqual(state.doc, allNull.photo);
  assert.equal(state.time.hidden, true);
  assert.equal(state.source.hidden, true);
  assert.equal(state.body.children[1].kind, "empty");
  assert.notEqual(state.poll, null);
  assert.doesNotThrow(() => harness.tick());
});

test("ordinary read, unchanged snapshot fast path, and actual stamp dereference", async () => {
  const first = makeResponse({
    readAt: "2026-06-15T10:35:00.000Z",
    saved: { saved_at: "2026-06-15T10:30:00.000Z", db_mtime: "2026-06-15T10:30:00.000Z", precision_s: 30 },
  });
  const sameInventoryNewerSaved = makeResponse({
    readAt: "2026-06-15T10:38:00.000Z",
    saved: { saved_at: "2026-06-15T10:37:00.000Z", db_mtime: "2026-06-15T10:37:00.000Z", precision_s: 10 },
  });

  const harness = createHarness({ responses: [first, sameInventoryNewerSaved] });

  // Confirm the harness runs the real unmodified stamp() destructuring.
  assert.throws(() => harness.stamp(createElement(), { status: "ok", saved: null }), TypeError);

  await harness.read();
  let state = harness.getState();
  assert.equal(state.layoutCalls, 1);
  assert.equal(state.body.replaceChildrenCalls, 1);
  assert.equal(state.time.replaceChildrenCalls, 1);

  // Tick while poll is active refreshes timestamp without issuing a new fetch.
  harness.tick();
  state = harness.getState();
  assert.equal(state.fetchCalls, 1);
  assert.equal(state.time.replaceChildrenCalls, 2);

  // Structurally identical inventory takes unchanged path without re-rendering body.
  harness.firePoll();
  await harness.flushReads();
  state = harness.getState();
  assert.equal(state.fetchCalls, 2);
  assert.equal(state.layoutCalls, 1);
  assert.equal(state.body.replaceChildrenCalls, 1);
  assert.match(state.time.title, /Guardado · 2026-06-15 10:37:00 UTC · Precisión 10 s/);
  assert.equal(state.announcements.at(-1), "");
});

test("existing identity mismatch and 401/403 auth handling remain unchanged", async () => {
  const wrongOuter = makeResponse({ outerSteam: "76561198000000002", saved: null });
  const h1 = createHarness({ responses: [wrongOuter] });
  await h1.read();
  assert.equal(h1.getState().disposeCalls, 1);
  assert.equal(h1.getState().node.textContent, "La respuesta de inventario no corresponde a esta ficha.");
  assert.equal(h1.getState().doc, null);
  assert.equal(h1.getState().announcements.length, 0);

  const wrongSchema = makeResponse({ schema: 1, saved: null });
  const h2 = createHarness({ responses: [wrongSchema] });
  await h2.read();
  assert.equal(h2.getState().disposeCalls, 1);
  assert.equal(h2.getState().node.textContent, "La respuesta de inventario no corresponde a esta ficha.");
  assert.equal(h2.getState().doc, null);

  for (const status of [401, 403]) {
    const authError = Object.assign(new Error(`HTTP ${status}`), { status });
    const hAuth = createHarness({ responses: [authError] });
    await hAuth.read();
    assert.equal(hAuth.getState().disposeCalls, 1);
    assert.equal(hAuth.getState().node.hidden, true);
    assert.equal(hAuth.getState().announcements.length, 0);
  }
});

test("inner photo identity mismatch wins over malformed saved handling", async () => {
  const wrongInner = makeResponse({ photoSteam: "synthetic-other", saved: null });
  const h = createHarness({ responses: [wrongInner] });
  await h.read();
  assert.equal(h.getState().disposeCalls, 1);
  assert.equal(h.getState().node.textContent, "La respuesta de inventario no corresponde a esta ficha.");
  assert.equal(h.getState().doc, null);
  assert.equal(h.getState().announcements.length, 0);
});

test("inner mismatch after valid read preserves previous snapshot", async () => {
  const valid = makeResponse();
  const wrongInner = makeResponse({ photoSteam: "synthetic-other", saved: null });
  const h = createHarness({ responses: [valid, wrongInner] });
  await h.read();
  const prev = h.getState();
  const doc = prev.doc;
  const body = prev.body.children;
  const signature = prev.renderedSignature;
  const announcements = prev.announcements.length;
  h.firePoll();
  await h.flushReads();
  const next = h.getState();
  assert.equal(next.disposeCalls, 1);
  assert.equal(next.node.textContent, "La respuesta de inventario no corresponde a esta ficha.");
  assert.strictEqual(next.doc, doc);
  assert.strictEqual(next.body.children, body);
  assert.equal(next.renderedSignature, signature);
  assert.equal(next.announcements.length, announcements);
});
