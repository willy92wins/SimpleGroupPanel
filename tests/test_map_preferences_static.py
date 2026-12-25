from .app_js import run


def test_layers_and_tiers_are_scoped_to_server(tmp_path):
    result = run(tmp_path, """
      const cache = new Map();
      localStorage.getItem = key => cache.get(key);
      localStorage.setItem = (key, value) => cache.set(key, value);
      const input = { checked: true, dataset: { lootTier: "tier3" } };
      document.querySelectorAll = selector => selector.startsWith("#loot-tier-layers input") ? [input] : [];
      server = {id: "a"};
      layers.online = false;
      hiddenTiers.add(2);
      saveMapLayers();
      function read(id) {
        server = {id};
        restoreMapLayers();
        return [layers.online, [...hiddenTiers], readMapPreferences().loot];
      }
      const other = read("b"), original = read("a");
      localStorage.getItem = () => { throw Error(); };
      localStorage.setItem = localStorage.getItem;
      saveMapLayers();
      return [other, original, read("a")];
    """)
    assert result == [[True, [], None], [False, [2], ["tier3"]], [True, [], None]]
