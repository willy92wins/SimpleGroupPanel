from .app_js import run
from .test_groups_filter_static import GROUPS


def test_online_groups_follow_live_counts_and_combine_with_search_and_tier(tmp_path):
    result = run(tmp_path, """
      state.data = {groups: data, health: {online_source: "slplayers"}};
      const online = $("#groups-online");
      online.checked = true;
      $("#groups-tier").value = "2";
      $("#group-query").value = "Hugo";
      const read = () => {
        renderGroups();
        return [$("#groups-count").innerHTML, $("#groups-body").innerHTML.includes('data-group="norte"'),
                online.disabled, online.checked, $("#groups-clear").disabled];
      };
      data[0].members_online = data[1].members_online = data[2].members_online = 1;
      const match = read();
      data[1].members_online = 0;
      const none = read();
      resetGroupFilters();
      const cleared = read();
      online.checked = true;
      state.data.health = {online_source: "heartbeat"};
      const paused = read();
      const reason = $("#groups-online-note").innerHTML;
      state.data.health = {online_source: "slplayers"};
      return [match, none, cleared, paused, reason, read(), $("#groups-online-note").hidden];
    """, GROUPS)
    assert result == [
        ["1 de 4", True, False, True, False],
        ["0 de 4", False, False, True, False],
        ["4", True, False, False, True],
        ["4", True, True, True, False],
        "Filtro en línea en pausa. Sin datos de conexión de los miembros.",
        ["2 de 4", False, False, True, False],
        True,
    ]


def test_online_filter_alone_works_with_rcon(tmp_path):
    assert run(tmp_path, """
      state.data = {groups: data, health: {rcon: {ok: true}}};
      $("#groups-online").checked = true;
      renderGroups();
      return [$("#groups-count").innerHTML, $("#groups-clear").disabled,
              $("#groups-body").innerHTML.includes("los filtros")];
    """, GROUPS) == ["0 de 4", False, True]
