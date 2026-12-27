"""Contrato de la sección de baneos de Jugadores y su marca en el directorio."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "sgpanel" / "static"


def test_server_bans_section_starts_hidden_and_refresh_does_not_wait():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    players = html.split('id="tab-players"', 1)[1].split('id="tab-groups"', 1)[0]
    assert re.search(r'<article id="server-bans"[^>]*\bhidden\b', players)
    assert 'aria-labelledby' not in re.search(r'<article id="server-bans"[^>]*>', players)[0]
    assert 'id="server-bans-title"' in players and "Baneos en CFTools" in players
    assert re.search(r'id="server-bans-status"[^>]*role="status"', players)
    assert 'id="server-bans-checked"' in players and 'id="server-bans-body"' in players
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    refresh = js.split("async function refresh(", 1)[1].split("\n}", 1)[0]
    assert re.search(r"^\s*loadServerBans\(\);", refresh, re.M)


# Igual que en test_chatty_fix2_static, ejecutamos el JS real con un DOM mínimo.
# Solo se omite setup() para controlar el reloj y cuándo contesta cada servidor.
PROBE = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("node:fs").readFileSync(process.argv[2], "utf8");
const nodes = new Map(), pending = [];
function element(id) {
  if (!nodes.has(id)) nodes.set(id, {
    hidden: true, innerHTML: "", classList: { toggle() {} },
    contains: () => false, matches: () => false, closest: element,
    querySelector: element, querySelectorAll: () => [],
    addEventListener() {}, before() {}, setAttribute() {}, removeAttribute() {},
  });
  return nodes.get(id);
}
class Observer { observe() {} disconnect() {} takeRecords() { return []; } }
const ctx = vm.createContext({
  assert, pending, AbortController, FormData: class {}, window: { scrollTo() {}, addEventListener() {} },
  tick: () => new Promise(resolve => setImmediate(resolve)),
  document: { querySelector: element, querySelectorAll: () => [], addEventListener() {}, cookie:"" },
  matchMedia: () => ({matches:false, addEventListener() {}}),
  ResizeObserver: Observer, IntersectionObserver: Observer, MutationObserver: Observer,
  performance: { time: 0, now() { return this.time; } },
  // Puede contestar incluso después del abort. La respuesta vieja nunca debe publicarse.
  fetch: (url, options) => new Promise(resolve => pending.push({url, ...options, reply(data, status=200) {
    resolve({ok: status === 200, status, json: async () => data, headers: {get: () => null}});
  }})),
});
vm.runInContext(source.replace(/\nsetup\(\);\s*$/, ""), ctx);
vm.runInContext('(' + test.toString() + ')()', ctx).then(() => console.log("ok")).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
async function test() {
  const panel = $("#server-bans"), body = $("#server-bans-body"), status = $("#server-bans-status");
  const directory = $("#players-body"), steam = "76561190000000001", other = "76561190000000002";
  taskBoard.schedule = taskBoard.reset = syncEventLink = renderHealth = renderGameClock = () => {};
  state.tab = "players";
  state.me = {perms:["players.view"]};
  server = {id:"a"};
  await loadServerBans();
  assert.equal(pending.length, 0);
  assert.ok(panel.hidden);
  state.me.perms.push("players.ban");
  state.tab = "chat";
  for (const id of ["a", "b", "c"]) {
    server = {id};
    await loadServerBans();
  }
  assert.equal(pending.length, 0, "ninguna consulta fuera de Jugadores");
  server = {id:"a"};
  state.data = {health:{rcon:{ok:false}}, counts:{players:2},
    players:[{steam64:steam, name:"Dev", online:true}, {steam64:other, name:"Luna", online:false}]};
  indexPlayers();
  renderPlayers();
  switchTab("players");
  assert.equal(pending.length, 1, "consulta al entrar sin esperar al próximo refresco");
  await loadServerBans();
  assert.equal(pending.length, 1);
  assert.equal(pending[0].url, "/api/servers/a/cftools/bans-online");
  const empty = {configured:true, checked_at:1800000000, detail:null, players:[], clean:5, unknown:2};
  const expired = {id:"old", active:false, reason:"Antiguo", expires_at:"2020-03-01T10:00:00Z"};
  const active = {id:"new", active:true, reason:"<em>Trampas</em>", expires_at:null};
  pending[0].reply({...empty, players:[
    {steam64:other, name:"Luna", online:false, bans:[expired]},
    {steam64:steam, name:"Dev", online:true, cftools_id:"abc123".repeat(4), bans:[expired,active,{...active,id:"two"}]},
  ]});
  await tick();
  assert.match(status.innerHTML, /2 con baneo \(1 activo\).*5 sin baneos.*2 sin identificar en CFTools/);
  assert.match($("#server-bans-checked").innerHTML, /2027-01-15T08:00:00/);
  assert.match(body.innerHTML, /Activo.*Activo.*Expirado.*Expirado/s);
  assert.equal(body.innerHTML.match(/class="ban-inactive"/g).length, 2);
  assert.equal(body.innerHTML.match(/Sin confirmar/g).length, 4);
  assert.doesNotMatch(body.innerHTML, /Desconectado|En línea/);
  assert.match(directory.innerHTML, /Sin confirmar/);
  state.data.health.online_source = "slplayers";
  await loadServerBans();
  assert.match(body.innerHTML, /En línea.*Desconectado/s);
  state.data.players[0].online = false;
  await loadServerBans();
  assert.doesNotMatch(body.innerHTML, /En línea/);
  state.data.health.online_source = "heartbeat";
  state.data.health.rcon.ok = true;
  await loadServerBans();
  assert.match(body.innerHTML, /Sin confirmar/);
  assert.match(body.innerHTML, /&lt;em&gt;Trampas&lt;\/em&gt;/);
  assert.match(body.innerHTML, /Permanente/);
  assert.ok(body.innerHTML.includes('data-card="' + steam + '"'));
  assert.ok(body.innerHTML.includes('href="https://app.cftools.cloud/profile/' + "abc123".repeat(4) + '"'));
  assert.equal(directory.innerHTML.match(/Ban CFTools/g).length, 1);
  assert.match(directory.innerHTML, /Dev<\/button>[^<]*<span[^>]*>Ban CFTools/);
  performance.time = 59999;
  await loadServerBans();
  assert.equal(pending.length, 1);
  performance.time = 60000;
  const retry = loadServerBans();
  pending[1].reply({detail:"CFTools pide esperar"}, 503);
  await retry;
  assert.match(status.innerHTML, /límite/);
  assert.equal(body.innerHTML, "");
  assert.doesNotMatch(directory.innerHTML, /Ban CFTools/);
  await loadServerBans();
  assert.equal(pending.length, 2);
  performance.time += 60000;
  const slow = loadServerBans();
  server = {id:"b"};
  resetServerViews();
  assert.ok(pending[2].signal.aborted);
  const second = loadServerBans();
  assert.equal(pending[3].url, "/api/servers/b/cftools/bans-online");
  pending[3].reply(empty);
  await second;
  pending[2].reply({...empty, detail:"Fallo <em>remoto</em>"});
  await slow;
  assert.match(status.innerHTML, /Ningún jugador del servidor tiene baneos/);
  server = {id:"a"};
  resetServerViews();
  const back = loadServerBans();
  assert.equal(pending.length, 5, "la lectura cancelada no queda cacheada");
  pending[4].reply({...empty, detail:"Fallo <em>remoto</em>"});
  await back;
  assert.match(status.innerHTML, /Fallo &lt;em&gt;remoto&lt;\/em&gt;/);
  assert.doesNotMatch(status.innerHTML, /Ningún jugador/);

  // Cambios confirmados en CFTools: refresco inmediato, también si había una lectura pendiente.
  performance.time += 5000;
  const submit = {preventDefault() {}, currentTarget:{querySelectorAll: () => []}};
  refresh = receipt = () => {};
  $("#action-submit").hidden = false;
  action = {banSteam:steam, server, run:async () => ({ok:true,via:"cftools"})};
  await submitAction(submit);
  assert.equal(pending.length, 6);
  assert.equal(serverBanChecks.has("b"), false, "la lista afecta a todos los servidores");
  const banned = {...empty, players:[{steam64:steam, name:"Dev", bans:[active]}]};
  pending[5].reply(banned);
  await tick();
  assert.match(directory.innerHTML, /Ban CFTools/);
  assert.match(body.innerHTML, /Activo/);
  performance.time += 60000;
  const prior = loadServerBans();
  openAction = spec => { action = spec; };
  state.selected = {id:steam};
  revokeBan({dataset:{revoke:"new"},closest:selector => selector === "#cf-banlist" ? null :
    {querySelector: () => ({textContent:"Motivo"})}});
  const revoked = submitAction(submit);
  assert.equal(pending[7].method, "DELETE");
  pending[7].reply(null, 204);
  await revoked;
  assert.ok(pending[6].signal.aborted);
  assert.doesNotMatch(directory.innerHTML, /Ban CFTools/);
  pending[8].reply({...banned, players:[{steam64:steam, name:"Dev", bans:[{...active, active:false}]}]});
  await tick();
  pending[6].reply(banned);
  await prior;
  assert.match(body.innerHTML, /Inactivo/);
  assert.doesNotMatch(body.innerHTML, /Activo|Expirado|Permanente/);
  assert.doesNotMatch(directory.innerHTML, /Ban CFTools/);
  await loadServerBans();
  assert.equal(pending.length, 9);

  performance.time += 60000;
  const partial = loadServerBans();
  pending[9].reply({...empty, players:[], truncated:true, clean:0, unchecked:3});
  await partial;
  assert.match(status.innerHTML, /Lista incompleta/);
  assert.match(status.innerHTML, /3 sin comprobar/);
  assert.doesNotMatch(status.innerHTML, /Ningún jugador|sin baneos/);
  performance.time += 60000;
  const leaving = loadServerBans();
  switchTab("groups");
  assert.ok(pending[10].signal.aborted);
  pending[10].reply(banned);
  await leaving;
  assert.doesNotMatch(directory.innerHTML, /Ban CFTools/);
}
"""


def test_server_bans_polling_rows_and_directory():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node no está instalado")
    result = subprocess.run(
        [node, "-", str(STATIC / "app.js")],
        input=PROBE, capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert result.stdout.strip() == "ok", "La prueba terminó con una consulta sin resolver"
