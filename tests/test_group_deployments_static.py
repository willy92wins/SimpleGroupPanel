from .app_js import run
from .test_groups_filter_static import GROUPS


def test_usage_thresholds_and_missing_limits(tmp_path):
    values = run(tmp_path, """
      return data.map(([count, limit]) => groupDeployments({deployed_count: count, deploy_limit: limit}));
    """, [[7, 10], [8, 10], [9, 10], [10, 10], [11, 10], [8, None], [0, 0], [1, -1], [None, 10]])
    assert values[0] == "7 / 10"
    for near in values[1:3]:
        assert "deploy-usage warn" in near and "Cerca del límite" in near
    assert "deploy-usage bad" in values[3] and "Límite alcanzado" in values[3]
    assert "deploy-usage bad" in values[4] and "Límite superado" in values[4]
    assert values[5:] == ["8 / —", "0 / 0", "1 / -1", "—"]


def test_group_list_and_detail_warn_consistently(tmp_path):
    row, card = run(tmp_path, """
      server = {id: "nexo-1"};
      state.data = {groups: [data], health: {}};
      renderGroupRows();
      return [$("#groups-body").innerHTML, groupDetail(data)];
    """, GROUPS[0] | {"deployed_count": 7})
    assert 'title="Cerca del límite"' in row and "7 / 8" in row
    assert '<span class="sr-only"> · Cerca del límite</span>' in row
    assert "7 / 8 · Cerca del límite" in card
