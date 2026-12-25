from .app_js import run


def test_local_search_filters_both_lists_without_changing_bans(tmp_path):
    result = run(tmp_path, """
      const bans = {guid_bans: [
        {name:"López", guid:"ABC123", steam64:"76561190000000001", minutes_left:null, reason:"Spam"},
        {name:null, guid:"FED321", minutes_left:50, reason:"Insultos"}],
        ip_bans:[{ip:"192.0.2.1", minutes_left:null, reason:"Spam"}]};
      const before = JSON.stringify(bans);
      const counts = ["  lopez ", "abc123", "76561190000000001", "192.0.2", "spam", "nadie", ""].map(term => {
        $("#be-search").value = term;
        renderBattleyeRows(bans);
        return [$("#guid-count").textContent, $("#ip-count").textContent];
      });
      renderBattleyeRows(null, Error());
      return [counts, JSON.stringify(bans) === before, $("#guid-body").innerHTML.includes("no disponible")];
    """)
    assert result == [[["1 de 2", "0 de 1"]] * 3 + [
        ["0 de 2", "1 de 1"], ["1 de 2", "1 de 1"], ["0 de 2", "0 de 1"], ["2", "1"]
    ], True, True]
