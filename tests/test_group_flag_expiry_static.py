from .app_js import run
from .test_groups_details_static import GROUP


def test_countdown_keeps_timestamp_and_updates_when_open(tmp_path):
    result = run(tmp_path, """
      server = {id:"nexo-1"};
      let now = Date.parse("2026-12-22T10:00:00Z");
      Date.now = () => now;
      const expires = now + 155 * 60000;
      const card = groupDetail({...data, flag_expires_at: expires / 1000});
      const node = $("#detail[open] [data-flag-expiry]");
      node.dataset.flagExpiry = String(expires);
      now = expires - 1000;
      updateFlagExpiry();
      const last = node.textContent;
      now = expires;
      updateFlagExpiry();
      return [card.includes('datetime="2026-12-22T12:35:00.000Z"'), card.includes("Caduca en 2 h 35 min"),
              last, node.textContent, groupDetail({...data, flag_expires_at:0}).includes("Caduca la bandera")];
    """, GROUP)
    assert result == [True, True, "Caduca en menos de 1 min", "Plazo vencido", False]
