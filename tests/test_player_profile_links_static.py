"""Enlaces a fichas de jugadores en el panel central y el local."""

from pathlib import Path

from .app_js import run


def test_profile_link_uses_only_the_player_and_current_server(tmp_path: Path) -> None:
    result = run(tmp_path, """
      location.origin = "https://panel.test";
      location.search = "?other=private";
      location.hash = "#tab=events&q=other";
      const steam = "76561190000000001";
      const local = playerProfileUrl(steam);
      server = {id: "nexo-2"};
      const central = playerProfileUrl(steam);
      state.me = {perms: ["players.view"]};
      const row = profileSteam(steam, "abc");
      if (row.includes("data-share-player") || !row.includes(">Copiar Steam64<")) throw Error(row);
      const button = () => profileShare(steam, "abc").includes("data-share-player");
      const allowed = button();
      state.me.perms = [];
      return [local, central, allowed, button()];
    """)
    local = "https://panel.test/#tab=players&steam64=76561190000000001"
    assert result == [local, local + "&server=nexo-2", True, False]


def test_profile_link_never_falls_back_to_another_server(tmp_path: Path) -> None:
    result = run(tmp_path, """
      panelHistory.setLink = () => { location.hash = ""; };
      panelHistory.playerBase = () => {};
      const opened = [];
      servers = [{id: "a"}, {id: "b"}];
      server = servers[0];
      state.me = {perms: ["players.view"]};
      state.tab = "players";
      selectServer = id => { server = servers.find(s => s.id === id); };
      openDetail = (kind, id) => opened.push([kind, id, server?.id]);
      toast = () => {};
      function visit(hash) {
        location.hash = hash;
        restorePlayerLink();
        restorePlayerLink();
      }
      const local = "#tab=players&steam64=76561190000000001";
      visit(local);
      visit(local + "&server=missing");
      visit("#tab=players&steam64=bad&server=b");
      visit(local + "&server=b");
      state.me.perms = [];
      visit(local + "&server=a");
      state.me.perms = ["players.view"];
      server = null;
      visit(local + "&server=b");
      visit(local);
      return opened;
    """)
    assert result == [["player", "76561190000000001", "b"], ["player", "76561190000000001", None]]
