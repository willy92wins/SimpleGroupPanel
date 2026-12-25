from .app_js import run
from .test_groups_details_static import GROUP


def test_group_copy_values_are_escaped_and_match_the_map(tmp_path):
    result = run(tmp_path, """
      server = {id:"nexo-1"};
      const card = groupDetail(data);
      const coords = flagPosition(data.flag_position);
      const missing = groupDetail({...data, flag_position:null});
      return [card.includes('data-copy-id="1, 3, 2"'), parseMapCoordinates(coords),
              card.includes('data-copy-id="grp_1_1_1_000001"'),
              missing.includes("Copiar coordenadas"), groupIdentifier('a"<b>').includes('a&quot;&lt;b&gt;')];
    """, GROUP)
    assert result == [True, [1, 3], True, False, True]
