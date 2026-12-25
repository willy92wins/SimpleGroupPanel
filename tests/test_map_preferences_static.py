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


def test_a_layer_touched_before_the_loot_tiers_load_keeps_them(tmp_path):
    kept = run(tmp_path, """
      let saved = JSON.stringify({ loot: ["tier3"] });
      localStorage.getItem = () => saved;
      localStorage.setItem = (_key, value) => { saved = value; };
      document.querySelectorAll = () => [];
      saveMapLayers();
      return JSON.parse(saved).loot;
    """)
    assert kept == ["tier3"]
