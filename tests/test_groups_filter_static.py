"""Vista Grupos: la búsqueda y el nivel filtran juntos la tabla, el contador dice cuántos se ven y «Limpiar filtros» los
quita todos, también el tipo de cambio del historial."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from .app_js import run


def group(gid: str, name: str, tier: Any, leader: tuple[str, str], *members: tuple[str, str]) -> dict[str, Any]:
    return {
        "id": gid,
        "name": name,
        "tier": tier,
        "leader_uid": leader[0],
        "leader_name": leader[1],
        "members": [{"steam64": steam, "name": who, "online": False} for steam, who in members],
        "member_count": len(members),
        "members_online": 0,
        "deployed_count": 0,
        "deploy_limit": 8,
        "garden_plot_count": 0,
        "vehicles": 0,
        "flag_position": [1, 2, 3],
    }


ANA, BERTO, FARO = ("76561190000000001", "Ana Águila"), ("76561190000000002", "Berto"), ("76561190000000003", "Faro")
HUGO, SIN_NOMBRE = ("76561190000000004", "Hugo"), ("76561190000000005", "")
GROUPS = [
    group("aguilas", "Los Águilas", 3, ANA, ANA, HUGO),
    group("norte", "Los del Norte", 2, BERTO, BERTO, HUGO),
    group("sur", "Sur <b>Extremo</b>", 2, BERTO, SIN_NOMBRE),
    # El líder no figura entre los miembros.
    group("fuego", "Fuego Lento", 1, FARO, HUGO),
]

BODY = """
  state.data = { groups: data.groups, health: {} };
  $("#group-query").value = data.text;
  $("#groups-tier").value = data.tier;
  $("#groups-history .group-kind").value = data.kind;
  renderGroups();
  const html = $("#groups-body").innerHTML;
  return {
    ids: [...html.matchAll(/<tr data-group="([^"]+)"/g)].map((m) => m[1]),
    matches: [...html.matchAll(/Coincide con ([^<]+)</g)].map((m) => m[1]),
    html, count: $("#groups-count").innerHTML, clear: !$("#groups-clear").disabled,
    tiers: [...$("#groups-tier").innerHTML.matchAll(/value="([^"]*)"/g)].map((m) => m[1]), tier: $("#groups-tier").value,
  };
"""


def table(tmp_path: Path, text: str = "", tier: str = "", groups: list[dict[str, Any]] | None = GROUPS, kind: str = "") -> dict[str, Any]:
    return run(tmp_path, BODY, {"groups": groups, "text": text, "tier": tier, "kind": kind})


def test_without_filters_every_group_shows(tmp_path: Path) -> None:
    out = table(tmp_path)
    assert out["ids"] == ["aguilas", "norte", "sur", "fuego"]
    assert (out["count"], out["clear"], out["matches"]) == ("4", False, [])
    assert out["tiers"] == ["", "1", "2", "3"], "los niveles que hay, en orden"
    assert "Sur &lt;b&gt;Extremo&lt;/b&gt;" in out["html"]


@pytest.mark.parametrize(
    ("text", "tier", "ids", "matches"),
    [
        ("", "2", ["norte", "sur"], []),
        ("hugo", "", ["aguilas", "norte", "fuego"], ["Hugo"] * 3),
        ("hugo", "2", ["norte"], ["Hugo"]),
        ("  AGUILA ", "", ["aguilas"], []),
        # Un miembro sin nombre se encuentra por su Steam64.
        (SIN_NOMBRE[0], "", ["sur"], [SIN_NOMBRE[0]]),
        # El líder se busca aunque no esté entre los miembros; su nombre ya sale en la fila.
        ("faro", "", ["fuego"], []),
        (FARO[0], "1", ["fuego"], []),
    ],
)
def test_text_and_tier_filter_together(tmp_path: Path, text: str, tier: str, ids: list[str], matches: list[str]) -> None:
    out = table(tmp_path, text, tier)
    assert out["ids"] == ids and out["matches"] == matches
    assert out["count"] == f"{len(ids)} de 4" and out["clear"]


def test_nothing_left_says_what_to_change(tmp_path: Path) -> None:
    only_text, both = table(tmp_path, "nadie"), table(tmp_path, "faro", "3")
    assert only_text["count"] == both["count"] == "0 de 4"
    assert "Ningún grupo coincide con la búsqueda." in only_text["html"]
    assert "Ningún grupo coincide con los filtros." in both["html"]
    # Sin grupos no se echa la culpa al filtro.
    assert "Sin grupos registrados." in table(tmp_path, "faro", "3", [])["html"]
    assert "Cargando grupos…" in table(tmp_path, "faro", "3", None)["html"]


def test_the_chosen_tier_survives_when_no_group_has_it(tmp_path: Path) -> None:
    out = table(tmp_path, "", "3", [item for item in GROUPS if item["tier"] != 3])
    assert (out["tier"], out["tiers"], out["ids"], out["count"]) == ("3", ["", "1", "2", "3"], [], "0 de 3")


def test_a_group_without_a_tier_does_not_break_the_list(tmp_path: Path) -> None:
    groups = [*GROUPS, group("raro", "Raro", None, ANA, ANA)]
    assert table(tmp_path, groups=groups)["tiers"] == ["", "1", "2", "3"]
    assert "raro" not in table(tmp_path, "", "1", groups)["ids"]


def test_the_kind_of_change_counts_as_a_filter_but_leaves_the_table_alone(tmp_path: Path) -> None:
    out = table(tmp_path, kind="members")
    assert out["clear"], "con solo el tipo puesto, «Limpiar filtros» tiene que poder pulsarse"
    assert (out["count"], len(out["ids"])) == ("4", 4), "la tabla no se filtra por el tipo de cambio"
    assert table(tmp_path, "hugo", "2", kind="flag")["ids"] == ["norte"]


CONTROLS = """
  const on = {}, kind = $("#groups-history .group-kind"), filters = [$("#group-query"), $("#groups-tier"), kind];
  for (const selector of ["#groups-clear", "#groups-history .group-kind", "#group-history .group-kind"]) {
    $(selector).addEventListener = (type, handler) => { on[selector + " " + type] = handler; };
  }
  for (const id of ["groups-history", "group-history"]) $("#" + id).id = id;
  document.querySelectorAll = (selector) => selector === ".group-log" ? [$("#groups-history"), $("#group-history")] : [];
  refresh = () => {};
  setup();
  state.data = { groups: data.groups, health: { groups: { status: "ok" } } };
  const off = () => $("#groups-clear").disabled, out = {};
  renderGroups();
  out.rest = off();
  $("#group-history .group-kind").value = "flag";
  on["#group-history .group-kind change"]();
  out.card = off();
  kind.value = "flag";
  on["#groups-history .group-kind change"]();
  out.kind = off();
  $("#group-query").value = "hugo";
  $("#groups-tier").value = "2";
  on["#groups-clear click"]();
  return { ...out, cleared: filters.map((item) => item.value), after: off(), left: $("#group-history .group-kind").value };
"""


def test_the_button_follows_the_kind_and_takes_it_away(tmp_path: Path) -> None:
    out = run(tmp_path, CONTROLS, {"groups": GROUPS})
    assert out["rest"] is True and out["card"] is True, "el tipo de la ficha de un grupo no es un filtro de la vista"
    assert out["kind"] is False, "el botón se enciende al elegir el tipo, sin esperar a la siguiente actualización"
    assert (out["cleared"], out["after"]) == (["", "", ""], True)
    assert out["left"] == "flag", "«Limpiar filtros» no toca la ficha de un grupo"


SWITCH = """
  servers = [{ id: "nexo-1", name: "Uno" }, { id: "nexo-2", name: "Dos" }];
  server = servers[0];
  const filters = [$("#group-query"), $("#groups-tier"), $("#groups-history .group-kind")];
  for (const filter of filters) filter.value = "1";
  selectServer("nexo-2");
  return [server.id, ...filters.map((filter) => filter.value)];
"""


def test_another_server_starts_without_filters(tmp_path: Path) -> None:
    assert run(tmp_path, SWITCH) == ["nexo-2", "", "", ""]


HISTORY = """
  $("#group-query").value = data.text;
  const node = $(data.card ? "#group-history" : "#groups-history");
  node.querySelector(".group-kind").value = data.kind;
  const joined = { id: 1, at: "2026-12-22T09:00:00Z", kind: "joined", group_id: "norte", group_name: "Los del Norte",
    steam64: data.who, name: "Berto", data: {} };
  renderGroupEvents({ node, id: data.card ? "norte" : "", items: [joined], before: data.more });
  return node.querySelector(".group-events").innerHTML;
"""


@pytest.mark.parametrize(
    ("text", "kind", "card", "says"),
    [("zzz", "", False, "la búsqueda"), ("", "flag", False, "los filtros"), ("zzz", "flag", False, "los filtros"), ("zzz", "members", False, "los filtros"),
     # En la ficha de un grupo no hay búsqueda: aunque la de la vista tenga texto, ahí no cuenta.
     ("", "flag", True, "los filtros"), ("zzz", "flag", True, "los filtros")],
)
def test_without_matches_the_history_blames_the_right_filter(tmp_path: Path, text: str, kind: str, card: bool, says: str) -> None:
    more, all_loaded = (run(tmp_path, HISTORY, {"text": text, "kind": kind, "card": card, "who": BERTO[0], "more": before}) for before in (9, None))
    assert f"Ningún cambio coincide con {says}." in more and "Solo se ha buscado en lo cargado." in more
    assert f"Ningún cambio coincide con {says}." in all_loaded and "lo cargado" not in all_loaded


def test_changes_that_match_are_shown(tmp_path: Path) -> None:
    for text, kind, card in [("berto", "", False), ("", "members", False), ("zzz", "", True)]:
        html = run(tmp_path, HISTORY, {"text": text, "kind": kind, "card": card, "who": BERTO[0], "more": None})
        assert 'data-event-id="1"' in html and "Ningún cambio" not in html


def test_sort_group_columns_and_restore_snapshot_order(tmp_path: Path) -> None:
    body = r"""
      const buttons = data.keys.map(key => ({
        dataset: {groupSort: key},
        parentElement: {
          setAttribute(name, value) { this[name] = value; },
          removeAttribute(name) { delete this[name]; }
        },
        addEventListener(type, handler) { this[type] = handler; }
      }));
      document.querySelectorAll = selector => selector === "[data-group-sort]" ? buttons : [];
      refresh = () => {};
      setup();
      state.data = {groups: data.groups, health: {online_source: "slplayers"}};
      const read = () => ({
        order: [...$("#groups-body").innerHTML.matchAll(/<tr data-group="([^"]+)"/g)].map(m => m[1]),
        sort: buttons.map(b => b.parentElement["aria-sort"]).filter(Boolean)
      });
      const cycles = buttons.map(button => {
        const key = button.dataset.groupSort;
        state.data.groups.forEach((g, i) => { g[key] = [2, null, 10, 2][i]; });
        return [1, 2, 3].map(() => { button.click(); return read(); });
      });
      const online = buttons.find(b => b.dataset.groupSort === "members_online");
      online.click();
      $("#group-query").value = "hugo";
      renderGroups();
      const filtered = read();
      state.data.health = {};
      renderGroups();
      return {cycles, filtered, offline: read(), disabled: online.disabled};
    """
    keys = ["member_count", "members_online", "tier", "deployed_count", "garden_plot_count", "vehicles"]
    result = run(tmp_path, body, {"groups": GROUPS, "keys": keys})
    assert result["cycles"] == [[
        {"order": ["sur", "aguilas", "fuego", "norte"], "sort": ["descending"]},
        {"order": ["aguilas", "fuego", "sur", "norte"], "sort": ["ascending"]},
        {"order": ["aguilas", "norte", "sur", "fuego"], "sort": []},
    ]] * len(keys)
    assert result["filtered"] == {"order": ["aguilas", "fuego", "norte"], "sort": ["descending"]}
    assert result["disabled"] and result["offline"] == {"order": ["aguilas", "norte", "fuego"], "sort": []}
