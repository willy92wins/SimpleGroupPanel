"""Contrato estático de Chatty e Incidencias y acciones del JS real con respuestas controladas."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "sgpanel" / "static"


def test_historial_tiene_nueve_columnas_y_filtro_de_tipo():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    history = html.split('id="chatty-matches-title"', 1)[1].split("</article>", 1)[0]
    assert "30 días" in history
    assert re.findall(r'<option value="(.*?)">([^<]+)</option>', history) == [
        ("", "Todos"), ("sniping", "Stream sniping"), ("possible", "Posible"),
    ]
    headers = re.findall(r'<th scope="col">([^<]+)</th>', history)
    assert len(headers) == 9 and headers[0] == "Tipo" and headers[-1] == "Incidencia"
    assert 'colspan="9"' in history
    js = (STATIC / "chatty.js").read_text(encoding="utf-8")
    matches = js.split("function renderMatches()", 1)[1].split("async function load(force", 1)[0]
    assert 'badge("Stream sniping", "warn")' in matches and 'badge("Posible")' in matches
    assert 'params.set("kind", kind)' in matches and 'params.set("limit", "1000")' in matches
    assert matches.count("empty(9,") == 2


def test_silenciosas_fuera_del_contador_y_acciones_protegidas():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert '<option value="info">Silenciosa</option>' in html
    assert 'id="incident-ignore" class="button" title="Cierra al instante con la nota «Ignorada a mano»"' in html
    assert 'aria-haspopup="dialog">Cerrar con nota…</button>' in html
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    counts = js.split("function renderIncidentCounts()", 1)[1].split("\n}", 1)[0]
    assert "counts.open_critical + counts.open_warning" in counts and "open_info" not in counts
    assert 'severity === "info") return badge("Silenciosa")' in js
    assert 'item.source !== "agent"' in js and '(!server || item.source === "central")' in js
    assert '$("#incident-actions").hidden = !canManageIncident(item)' in js
    assert 'note: "Ignorada a mano"' in js and 'data-incident-ignore' in js


# Registramos los manejadores reales de setup() sin arrancar el mapa ni el sondeo.
PROBE = r"""
const assert = require("node:assert/strict"), vm = require("node:vm");
const source = require("node:fs").readFileSync(process.argv[2], "utf8");
const nodes = new Map(), pending = [];
function element(id) {
  if (!nodes.has(id)) nodes.set(id, {
    id, value: "", innerHTML: "", dataset: {}, classList: {toggle() {}}, listeners: {}, isConnected: true,
    contains: () => false, matches: () => false, querySelector: element, querySelectorAll: () => [],
    setAttribute(k,v) { this[k] = v; }, removeAttribute() {}, before() {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    getClientRects() { return this.hidden || !this.isConnected ? [] : [{}]; },
    focus() { if (!this.disabled && this.getClientRects().length) ctx.document.activeElement = this; },
    showModal() { this.open = true; element("#incident-dismiss").focus(); },
    close() { this.open = false; ctx.document.activeElement = ctx.document.body; this.listeners.close(); },
  });
  return nodes.get(id);
}
function query(selector) {
  if (selector === "dialog[open]") return null;
  if (selector.startsWith("[data-focus=")) return [...nodes.values()].find(el =>
    el.isConnected && selector === '[data-focus="' + el.dataset.focus + '"]');
  return element(selector);
}
class Observer { observe() {} disconnect() {} takeRecords() { return []; } }
const ctx = vm.createContext({
  assert, pending, URLSearchParams, AbortController, performance, setTimeout() {}, clearTimeout() {},
  CSS: {escape:s => s}, setInterval() {},
  window: { addEventListener() {} }, matchMedia: () => ({matches:false, addEventListener() {}}),
  ResizeObserver: Observer, IntersectionObserver: Observer, MutationObserver: Observer,
  history: { state: null, length: 1, pushState() {}, replaceState() {}, back() {}, go() {} },
  document: {
    cookie: "sgp_csrf=prueba", querySelector: query, addEventListener() {},
    body: element("body"), documentElement: element("html"), activeElement: element("body"),
    querySelectorAll: s => s === "dialog" ? [element("#incident-detail")] : s === "#incident-actions button" ?
      ["#incident-seen", "#incident-ignore", "#incident-close"].map(element) : [],
  },
  fetch: (url, opts) => new Promise(resolve => pending.push({
    url, ...opts, reply: (body, status=200) => resolve({status, ok:status===200, json:async () => body}),
  })),
});
vm.runInContext(source.replace(/\nsetup\(\);\s*$/, ""), ctx);
vm.runInContext(require("node:fs").readFileSync(process.argv[3], "utf8"), ctx);
vm.runInContext('setupMap = refresh = () => {}; setup();', ctx);
vm.runInContext("(" + test.toString() + ")()", ctx).then(() => console.log("ok")).catch(e => {
  console.error(e); process.exitCode = 1;
});
"""


def _run_case(case: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("Se necesita Node para ejecutar app.js")
    result = subprocess.run(
        [node, "-", str(STATIC / "app.js"), str(STATIC / "chatty.js")],
        input=PROBE + case, capture_output=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr or result.stdout


def test_acciones_distinguen_origen_y_conservan_contexto():
    _run_case(r"""
async function test() {
  state.me = {perms:["incidents.view", "incidents.manage"]};
  servers = [server = {id:"a"}, {id:"b", name:"Servidor <B>"}];
  inbox.counts = {open_critical:0, open_warning:2, open_info:91};
  renderIncidentCounts();
  assert.equal($("#header-incidents-count").textContent, "2 abiertas");
  assert.equal($("#nav-incidents-count").textContent, "2");
  assert.ok($("#header-critical").hidden);

  const body = $("#incidents-body"), actions = $("#incident-actions"), ignore = $("#incident-ignore");
  $("#incident-states input:checked").value = "open";
  body.rows = [$("#row0"), $("#row1")];
  const evidence = {reason:"other_server", streamer_server_id:"b", player_name:"Ana",
    name_source:"dayz", match_rule:"approx", presence_mode:"down"};
  const item = {id:7, severity:"info", rule:"stream_sniping_possible", title:'Caso "Ana"',
    entity:{kind:"player"}, state:"open", evidence};
  const [agent, central] = incidentRows({incidents:[
    {id:7, source:"agent", server_id:"a", kind:"read_only", severity:"critical", details:{}},
    {...item, source:"central", server_id:"a", evidence:JSON.stringify(evidence)},
  ]});
  renderIncidentRows([agent, central]);
  assert.equal(body.innerHTML.match(/data-incident-ignore/g).length, 1);
  assert.match(body.innerHTML, /<td class="incident-row-actions"><\/td>/);
  assert.match(body.innerHTML, /<td class="incident-row-actions"><div class="actions"><button/);
  assert.match(body.innerHTML, /title="Cierra al instante con la nota «Ignorada a mano»"/);
  assert.match(body.innerHTML, /aria-label="Ignorar Caso &quot;Ana&quot;"/);
  assert.match($("#incidents-list-note").innerHTML, /91 silenciosas.*fuera del aviso de cabecera/);
  inbox.counts.open_info = 1;
  renderIncidentRows([central]);
  assert.match($("#incidents-list-note").innerHTML, /1 silenciosa\b/);
  $("#incident-states input:checked").value = "closed";
  renderIncidentRows([]);
  assert.doesNotMatch($("#incidents-list-note").innerHTML, /silenciosa/);
  $("#incident-states input:checked").value = "open";
  renderIncidentRows([agent, central]);
  renderIncidentDetail(agent);
  assert.ok(actions.hidden);
  await quickIncidentAction(agent, true);
  await quickIncidentAction(agent);
  closeIncident();
  assert.equal(action, null);
  assert.equal(pending.length, 0);
  renderIncidentDetail(central);
  assert.ok(!actions.hidden);
  assert.match($("#incident-facts").innerHTML, />Ana</);
  assert.match($("#incident-evidence").innerHTML, /en otro servidor.*Servidor &lt;B&gt;/);
  assert.match($("#incident-evidence").innerHTML, /Servidor del jugador<\/dt><dd>a</);
  const future = incidentEvidence({...central, evidence:{server_id:"b", reason:"nuevo<motivo>"}});
  assert.match(future, /Servidor del jugador<\/dt><dd>Servidor &lt;B&gt;/);
  assert.match(future, /Motivo<\/dt><dd>nuevo&lt;motivo&gt;/);
  assert.match($("#incident-evidence").innerHTML, /DayZ.*Coincidencia aproximada.*Sin conexión/);
  for (const [reason, text] of [["streamer_offline","no estaba conectado"], ["no_streamer_steam64","no tiene Steam64"]]) {
    assert.ok(incidentEvidence({...item, evidence:{reason}}).includes(text));
  }

  const seen = quickIncidentAction(central);
  assert.equal(pending[0].url, "/api/incidents/7/seen");
  assert.ok(ignore.disabled && ignore["aria-busy"] === "true");
  pending.shift().reply({ok:true, incident:{...item, state:"seen"}});
  await seen;
  assert.equal(inbox.detail.source, "central");
  assert.equal(inbox.detail.server_id, "a");
  assert.equal(inbox.rows[0], agent);
  assert.equal(inbox.rows[1].state, "seen");
  assert.ok(!ignore.disabled && !actions.hidden);

  const denied = quickIncidentAction(inbox.detail, true);
  pending.shift().reply({error:"Acceso denegado"}, 403);
  await denied;
  assert.match($("#toast").innerHTML, /No tienes permiso/);
  assert.ok(!ignore.disabled && inbox.rows.length === 2);
  const closing = quickIncidentAction(inbox.detail, true);
  await quickIncidentAction(inbox.detail, true);
  assert.equal(pending.length, 1);
  const req = pending.shift();
  assert.equal(req.method, "POST");
  assert.equal(req.url, "/api/incidents/7/close");
  assert.equal(req.headers["X-CSRF-Token"], "prueba");
  assert.deepEqual(JSON.parse(req.body), {note:"Ignorada a mano"});
  assert.match(body.innerHTML, /aria-busy="true" disabled>Ignorar/);
  renderIncidentDetail(agent);
  assert.equal(ignore["aria-busy"], "false");
  req.reply({ok:true, incident:{...item, state:"closed"}});
  await closing;
  assert.equal(inbox.detail, agent);
  assert.equal(inbox.rows.length, 1);
  assert.equal(inbox.rows[0], agent);
  assert.equal($("#toast").innerHTML, "Incidencia ignorada.");

  assert.ok(!canManageIncident({...central, state:"closed"}));
  assert.ok(!canManageIncident(item));
  server = null;
  assert.ok(canManageIncident(item));
  state.me.perms = ["incidents.view"];
  renderIncidentRows([item]);
  renderIncidentDetail(item);
  assert.ok(actions.hidden && !body.innerHTML.includes("data-incident-ignore"));
  await quickIncidentAction(item, true);
  assert.equal(pending.length, 0);
}
""")


def test_ignorar_aisla_la_celda_y_recupera_el_foco_tras_error_y_cierre():
    _run_case(r"""
async function test() {
  state.tab = "incidents";
  state.me = {perms:["incidents.view", "incidents.manage"]};
  const body = $("#incidents-body"), dialog = $("#incident-detail"), row = $("#row");
  const filter = $("#incident-states input:checked"), title = $("#title"), cell = $("#cell");
  filter.value = "open";
  const item = {id:7, state:"open", rule:"save_failed", entity:{kind:"mod"}};
  body.rows = [row];
  row.dataset = {incident:"7", source:""};
  row.querySelector = () => title;
  renderIncidentRows([item]);
  const click = target => body.listeners.click({target});
  cell.closest = sel => sel === "tr[data-incident]" ? row : sel === ".incident-row-actions" ? cell : null;
  await click(cell);
  assert.ok(!dialog.open && !pending.length, "el relleno de Acciones no abre el detalle");
  function press(button) {
    button.id = "";
    button.dataset.focus = "ignore:local:7";
    button.closest = sel => sel === "[data-incident-ignore]" ? button : cell.closest(sel);
    button.focus();
    const saving = click(button);
    assert.notEqual(document.activeElement, title);
    button.isConnected = false;
    document.activeElement = document.body; // Al repintar la fila, Ignorar queda deshabilitado.
    return saving;
  }
  const denied = press($("#original"));
  await click(cell);
  assert.ok(!dialog.open && pending.length === 1, "el segundo clic no abre el cajón ni repite el POST");
  document.activeElement = $("#workspace"); // Chromium enfoca el antecesor con tabindex al hacer doble clic.
  const retry = $("#retry");
  retry.dataset.focus = "ignore:local:7";
  pending.shift().reply({error:"denegado"}, 403);
  await denied;
  assert.equal(document.activeElement, retry);
  const saving = press(retry);
  pending.shift().reply({ok:true, incident:{...item, state:"closed"}});
  await saving;
  assert.equal(document.activeElement, filter);
  renderIncidentRows([item]);
  title.closest = sel => sel === "tr[data-incident]" ? row : null;
  await click(title);
  assert.ok(dialog.open, "el título sigue abriendo el detalle");
}
""")


def test_incidencia_de_chatty_sobrevive_al_repintado_y_descarta_respuestas_obsoletas():
    _run_case(r"""
async function test() {
  state.tab = "chatty";
  state.me = {perms:["incidents.view"]};
  server = {id:"a"};
  const original = $("#original"), replacement = $("#replacement"), dialog = $("#incident-detail");
  original.id = replacement.id = "";
  original.dataset = replacement.dataset = {focus:"chatty-incident:7:2", matchIncident:"7", serverId:"b"};
  const data = {incidents:[{id:7, source:"central", server_id:"b", rule:"stream_sniping_possible",
    severity:"info", state:"open", entity:{kind:"mod"}, evidence:{reason:"other_server"}}]};
  const loading = openMatchIncident(original);
  assert.equal(pending[0].url, "/api/servers/b/incidents?state=all&limit=1000");
  original.isConnected = false;
  pending.shift().reply(data);
  await loading;
  assert.ok(dialog.open && inbox.detail.id === 7);
  dialog.close();
  assert.equal(document.activeElement, replacement);
  const failed = openMatchIncident(replacement);
  replacement.isConnected = false;
  document.activeElement = document.body;
  const latest = $("#latest");
  latest.dataset = replacement.dataset;
  pending.shift().reply({error:"sin acceso"}, 403);
  await failed;
  assert.match($("#toast").innerHTML, /No tienes permiso/);
  assert.equal(document.activeElement, latest);
  const other = $("#other");
  other.dataset = {matchIncident:"8", serverId:"b"};
  const old = openMatchIncident(latest), newer = openMatchIncident(other);
  pending.shift().reply(data);
  await old;
  assert.ok(!dialog.open, "solo debe abrir el último clic");
  state.tab = "incidents";
  pending.shift().reply({incidents:[{...data.incidents[0], id:8}]});
  await newer;
  assert.ok(!dialog.open, "cambiar de pestaña cancela la apertura");
}
""")


def test_cerrar_sin_origen_recupera_la_pestana_o_el_filtro_visible():
    _run_case(r"""
async function test() {
  const dialog = $("#incident-detail"), filter = $("#incident-states input:checked");
  const missing = $("#missing");
  missing.id = "";
  missing.dataset.focus = "chatty-incident:7:2";
  missing.isConnected = false;
  state.tab = "chatty";
  filter.hidden = true;
  showDialog(dialog, missing);
  dialog.close();
  assert.equal(document.activeElement, $("#nav-chatty"));
  state.tab = "incidents";
  filter.hidden = false;
  showDialog(dialog, missing);
  dialog.close();
  assert.equal(document.activeElement, filter);
}
""")


def test_un_sondeo_oculta_la_accion_del_detalle_mientras_falla_el_envio():
    _run_case(r"""
async function test() {
  state.me = {perms:["incidents.view", "incidents.manage"]};
  const item = {id:7, state:"open", rule:"save_failed", entity:{kind:"mod"}};
  const dismiss = $("#incident-dismiss"), ignore = $("#incident-ignore");
  ignore.getClientRects = () => $("#incident-actions").hidden ? [] : [{}];
  for (const [button, next] of [[$("#incident-seen"), "seen"], [ignore, "closed"]]) {
    openIncident(item, $("#title"));
    button.focus();
    const saving = button.listeners.click();
    renderIncidentDetail({...item, state:next});
    document.activeElement = document.body;
    pending.shift().reply({error:"Ya se ha actualizado"}, 409);
    await saving;
    assert.equal(document.activeElement, dismiss);
    $("#incident-detail").close();
  }
}
""")
