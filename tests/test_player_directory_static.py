from .app_js import run


PLAYERS = """
  state.me = {perms: ["players.view"]};
  state.data = {health: {online_source:"slplayers", groups:{status:"ok"}}, counts: {players:4}, players:[
    {steam64:"76561190000000001", name:"José", online:true, group_id:"g"},
    {steam64:"76561190000000002", name:"Josefa", online:false, group_id:""},
    {steam64:"76561190000000003", name:"Ana", online:true, group_id:""},
    {uid:"missing", name:"Hugo", online:false, group_id:""},
  ]};
  indexPlayers();
  const checkbox = $("#players-ungrouped");
  const count = () => { renderPlayers(); return $("#players-count").textContent; };
"""


def test_directory_combines_connection_membership_and_search(tmp_path):
    result = run(tmp_path, PLAYERS + """
      function read(filter, text = "", ungrouped = false) {
        resetPlayerFilters(text, filter);
        checkbox.checked = ungrouped;
        return count();
      }
      const counts = [read(""), read("", "jose"), read("online"), read("offline"),
                      read("unknown"), read("", "", true), read("online", "", true),
                      read("online", "jose", true), read("offline", "jose", true),
                      read("unknown", "hugo", true)];
      resetPlayerFilters();
      return [counts, count(), checkbox.checked, $("#players-clear").disabled];
    """)
    assert result == [["4", "2 de 4", "2 de 4", "1 de 4", "1 de 4", "3 de 4", "1 de 4",
                       "0 de 4", "1 de 4", "1 de 4"], "4", False, True]


def test_directory_suspends_only_unavailable_filters(tmp_path):
    result = run(tmp_path, PLAYERS + """
      resetPlayerFilters("", "online");
      checkbox.checked = true;
      state.data.health.online_source = "heartbeat";
      const paused = [count(), $("#show-online").disabled, $("#player-filter-note").hidden];
      state.data.health.online_source = "slplayers";
      state.data.health.groups.status = "unreadable";
      const missing = [count(), checkbox.disabled, checkbox.checked];
      state.data.health.groups.status = "ok";
      const resumed = [count(), $("#player-filter-note").hidden];
      state.data.health.groups.status = "absent";
      return [paused, missing, resumed, count(), $(".players-ungrouped").hidden,
              checkbox.checked, $("#show-groups").disabled];
    """)
    assert result == [["3 de 4", True, False], ["2 de 4", True, True],
                      ["1 de 4", True], "2 de 4", True, False, True]
