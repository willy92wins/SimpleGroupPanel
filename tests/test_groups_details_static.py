"""Grupos: el nombre provisional del mod no se enseña, y en el historial los avisos van aparte de los botones."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from .app_js import STATIC, run

# Mientras el líder no pone nombre, el mod guarda este. El panel dice «Grupo sin nombre».
TEMP, NAMELESS = "#TEMP#0001_1234567_421", "Grupo sin nombre"
ANA = "76561190000000001"
GROUP = {
    "id": "grp_1_1_1_000001",
    "name": TEMP,
    "tier": 1,
    "leader_uid": ANA,
    "leader_name": "Ana",
    "members": [{"steam64": ANA, "name": "Ana", "online": True}],
    "member_count": 1,
    "members_online": 1,
    "deployed_count": 0,
    "deploy_limit": 8,
    "garden_plot_count": 0,
    "vehicles": 0,
    "flag_position": [1, 2, 3],
}

SETUP = """
  const { group } = data, lost = "grp_1_1_1_000009", central = { id: "nexo-1", name: "Nexo" };
  state.me = { steam64: data.ana, perms: ["players.view", "map.view", "incidents.view", "groups.manage"], session: {} };
  const player = { uid: "uid-ana", steam64: data.ana, name: "Ana", group_id: group.id, group_name: group.name, role: "leader", alive: 1 };
  state.data = { groups: [group], players: [player], counts: { players: 1, groups: 1 },
    health: { groups: { status: "ok" }, rcon: { ok: true } }, admin_channel: { alive: true } };
  state.map = { flags: [{ group_id: lost, name: group.name, tier: 1, members: 1 }], players: [] };
  switchTab = switchMapSide = () => {};
  indexPlayers();
  const table = (text) => { $("#group-query").value = text; renderGroups(); return $("#groups-body").innerHTML; };
  const everywhere = (text) => {
    $("#global-search").value = text;
    $("#search-popup").hidden = false;
    globalSearch.refresh();
    return $("#search-results").innerHTML;
  };
  const onMap = (id) => {
    showMapGroup({ dataset: { mapGroup: id, groupName: groupMapButton(id, group.name).match(/data-group-name="([^"]*)"/)[1] } });
    return $("#map-player-query").value;
  };
  const opened = (id, name) => { state.selected = { kind: "group", id, name }; renderDetail(); return $("#detail-overview").innerHTML; };
"""

NAMES = SETUP + """
  const out = {}, say = {
    tabla: () => table(""),
    "búsqueda de grupos": () => table(data.shown),
    "buscador general": () => everywhere(data.shown),
    jugadores: () => { renderPlayers(); return $("#players-body").innerHTML; },
    ficha: () => groupDetail(group),
    "ficha de un jugador": () => snapshotProfile(player),
    "ficha local": () => characterSummary({ steam64: data.ana, actions: [], group: { id: group.id, name: group.name, role: "leader", tier: 1 } }),
    bandera: () => markerLabel("flag", { name: group.name, tier: 1, x: 1, z: 2, members: 1, online_members: 1 }),
    mapa: () => mapGroupName({ group_id: lost, group_name: group.name }),
    "historia de un jugador": () => historyLinks({ group: { id: group.id, name: group.name } }, 0),
    incidencia: () => incidentEntity({ rule: "group_online_limit", entity: { kind: "group", id: lost }, evidence: { group_name: group.name } }).name,
    "incidencia de un grupo de la lista": () => incidentEntity({ rule: "group_online_limit", entity: { kind: "group", id: group.id }, evidence: {} }).name,
    "búsqueda de jugadores": () => playerSearch.get(player),
    "ver en el mapa": () => onMap(group.id),
    "ver en el mapa un grupo que ya no está": () => onMap(lost),
  };
  const only = { central: { "grupo disuelto": () => opened(lost, group.name) }, local: { "grupo del que solo hay bandera": () => opened(lost) } };
  for (const [where, value] of [["central", central], ["local", null]]) {
    server = value;
    for (const [name, text] of Object.entries({ ...say, ...only[where] })) out[name + ", " + where] = String(text());
  }
  return out;
"""


def test_the_provisional_name_is_never_shown(tmp_path: Path) -> None:
    said = run(tmp_path, NAMES, {"group": GROUP, "ana": ANA, "shown": NAMELESS})
    assert len(said) == 32
    wrong = {}
    for where, html in said.items():
        read = re.sub(r' data-[\w-]+="[^"]*"', "", html)  # Lo que guarda la página para sí no se lee.
        if NAMELESS.lower() not in read.lower() or "#temp#" in read.lower():
            wrong[where] = read[:200]
    assert not wrong


def test_a_group_with_a_name_keeps_it(tmp_path: Path) -> None:
    said = run(tmp_path, NAMES, {"group": {**GROUP, "name": "Los Águilas"}, "ana": ANA, "shown": "Los Águilas"})
    assert [where for where, html in said.items() if not re.search("los [áa]guilas", html.lower()) or NAMELESS.lower() in html.lower()] == []


SEARCHES = SETUP + """
  server = central;
  return data.texts.map((text) => [table(text).includes(group.id), everywhere(text).includes(group.id), playerSearch.get(player).includes(searchText(text))]);
"""


def test_searching_goes_by_what_is_read(tmp_path: Path) -> None:
    by_name, by_stored = run(tmp_path, SEARCHES, {"group": GROUP, "ana": ANA, "texts": ["sin nombre", "#temp#"]})
    assert by_name == [True] * 3 and by_stored == [False] * 3


DISSOLVE = SETUP + """
  let spec;
  const sent = [], fails = [];
  openAction = (value) => { spec = value; };
  request = async (path, body) => { sent.push([path, body]); return { order_id: "1" }; };
  groupAction(group, null, null);
  const form = { elements: { groupName: { setCustomValidity: (text) => fails.push(text), reportValidity() {} } } };
  const typed = (text) => ({ get: (name) => name === "groupName" ? text : null }), accepts = (text) => Boolean(spec.validate(form, typed(text)));
  const out = { read: spec.description + spec.fields, accepted: data.typed.filter(accepts), fails: fails.length };
  spec.run(typed(data.typed[0]));
  groupAction(group, group.members[0], null);
  return { ...out, sent, remove: spec.description };
"""


@pytest.mark.parametrize(("name", "shown"), [(TEMP, NAMELESS), ("Los Águilas", "Los Águilas")])
def test_dissolving_asks_for_what_it_shows_and_sends_the_stored_name(tmp_path: Path, name: str, shown: str) -> None:
    others = [text for text in (TEMP, NAMELESS, "grupo sin nombre", "") if text != shown]
    out = run(tmp_path, DISSOLVE, {"group": {**GROUP, "name": name}, "ana": ANA, "typed": [shown, *others]})
    whose = ", de Ana" if name == TEMP else ""
    assert f"Se disolverá «{shown}»{whose} (1 miembro)." in out["read"] and f"<small>{shown}</small>" in out["read"]
    assert f"de «{shown}»" in out["remove"]
    assert "#TEMP#" not in out["read"] + out["remove"]
    # Solo vale lo que se lee, y el servidor recibe el nombre guardado, que es con el que compara.
    assert out["accepted"] == [shown] and out["fails"] == len(others)
    assert out["sent"] == [["/api/groups/" + GROUP["id"] + "/dissolve", {"confirm_name": name}]]


def test_a_nameless_group_is_told_apart_by_its_leader(tmp_path: Path) -> None:
    """Todos se leen «Grupo sin nombre» y disolver no tiene vuelta atrás."""
    who = [("Ana <b>", ANA, ", de Ana <b>"), ("", ANA, ", de " + ANA), ("", "", "")]
    for leader, uid, whose in who:
        group = {**GROUP, "leader_name": leader, "leader_uid": uid, "member_count": 3}
        out = run(tmp_path, DISSOLVE, {"group": group, "ana": ANA, "typed": [NAMELESS]})
        assert out["read"].startswith(f"Se disolverá «{NAMELESS}»{whose} (3 miembros). ")


def test_the_flag_label_counts_one_member(tmp_path: Path) -> None:
    label = """return [1, 2].map((members) => markerLabel("flag", { name: data, tier: 1, x: 1, z: 2, members, online_members: 1 }));"""
    one, two = run(tmp_path, label, "Los Águilas")
    assert "\n1 miembro · " in one and "\n2 miembros · " in two


def test_each_history_has_one_live_region_and_the_buttons_are_outside() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    blocks = re.findall(r'<(article|section) id="(groups?-history)" class="[^"]*\bgroup-log\b[^"]*"(.*?)</\1>', html, re.S)
    assert [name for _, name, _ in blocks] == ["groups-history", "group-history"]
    for _, name, block in blocks:
        live = re.findall(r'<\w+[^>]*(?:role="(?:status|alert|log)"|aria-live=)[^>]*>', block)
        assert len(live) == 1, name
        # Está desde el principio, vacía y a la vista: si apareciera con su primer aviso, no se oiría.
        assert re.search(re.escape(live[0]) + r"\s*</", block), name
        assert re.search(r'class="[^"]*\bgroup-status\b', live[0]) and not re.search(r"\bhidden\b", live[0]), name
        assert len(re.findall(r'<\w+[^>]*class="[^"]*\bgroup-paging\b', block)) == 1, name


PAGING = """
  server = { id: "nexo-1", name: "Nexo" };
  const node = $("#groups-history"), item = { id: 1 };
  node.id = "groups-history";
  const say = (log) => {
    renderGroupPaging({ node, id: "", items: [], before: null, error: null, loading: null, ...log });
    return [$("#groups-history .group-status").innerHTML, $("#groups-history .group-paging").innerHTML];
  };
  const failed = { error: { status: 500, before: null } };
  return { loading: say({ loading: "refresh" }), failed: say(failed), again: say({ ...failed, loading: "refresh" }), missing: say({ error: { status: 404, before: null } }),
    none: say({ started: "2026-12-22T09:00:00Z" }), more: say({ items: [item], before: 1 }), all: say({ items: [item] }) };
"""


def test_status_and_buttons_are_written_apart(tmp_path: Path) -> None:
    out: dict[str, Any] = run(tmp_path, PAGING)
    status = {state: re.sub(r"<[^>]+>", "", texts[0]).strip() for state, texts in out.items()}
    assert not [state for state, (live, _) in out.items() if re.search("<(button|a|input|select|summary)", live)]
    assert status["loading"] == status["again"] == "Cargando historial…", "al reintentar, el aviso cambia: si vuelve a fallar, se oye"
    assert status["failed"] == "No se pudo cargar el historial."
    assert status["missing"] == "Este servidor no ofrece historial de grupos."
    assert re.fullmatch(r"No hay cambios registrados desde .+\.", status["none"])
    assert status["more"] == status["all"] == ""
    buttons = {state: re.findall(r'id="([^"]+)"', texts[1]) for state, texts in out.items()}
    assert buttons.pop("failed") == buttons.pop("again") == ["groups-history-retry"] and buttons.pop("more") == ["groups-history-more"]
    assert not any(buttons.values())


RETRY = """
  server = { id: "nexo-1", name: "Nexo" };
  state.me = { perms: data.perms, session: {} };
  let asked = 0;
  request = () => { asked++; return new Promise(() => {}); }; // La respuesta no llega.
  const node = $("#groups-history"), [status, controls] = [".group-status", ".group-paging"].map((zone) => node.querySelector(zone));
  node.id = "groups-history";
  return data.logs.map(([ids, before, failed]) => {
    const log = node.groupLog = { node, id: "", server: server.id, items: ids.map((id) => ({ id })), before, error: failed ? { status: 500, before } : null, loading: null };
    renderGroupPaging(log);
    const [said, had] = [status.innerHTML, controls.innerHTML];
    loadGroupHistory(log, before);
    return { said, now: status.innerHTML, same: controls.innerHTML === had, button: controls.innerHTML.match(/id="([^"]+)"/)?.[1] ?? null };
  }).concat(asked);
"""


def test_asking_again_after_a_failure_is_told(tmp_path: Path) -> None:
    """Sin esto, un segundo fallo no cambia nada: ni se ve ni lo oye un lector de pantalla."""
    logs = [([], None, True), ([2, 3], 2, True), ([2, 3], 2, False)]
    first, more, fine, asked = run(tmp_path, RETRY, {"logs": logs, "perms": ["groups.view", "groups.manage", "players.view"]})
    assert asked == len(logs)
    for retry in (first, more):
        assert retry == {"said": "No se pudo cargar el historial.", "now": "Cargando historial…", "same": True, "button": "groups-history-retry"}
    assert fine == {"said": "", "now": "", "same": True, "button": "groups-history-more"}, "sin fallo previo, «Ver más cambios» sigue en su sitio mientras llegan"
