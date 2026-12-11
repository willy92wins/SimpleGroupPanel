"""Cableado V3 en el Panel: ADM persistido (§9) y alerta panel_while_playing (§10) de punta a punta."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from sgpanel import audit, identity, sessions
from sgpanel.app import Panel

from tests.test_authcore import NOW, open_steam_session, seed_user, steam_config

PLAYER = "76561190000000002"


def _adm(profile: Path, lines: list[str]) -> None:
    profile.mkdir(parents=True, exist_ok=True)
    path = profile / "server.ADM"
    body = "AdminLog started on 2026-12-15 at 18:00:00\n" + "\n".join(lines) + "\n"
    path.write_text(body, encoding="utf-8")
    os.utime(path, (NOW, NOW))


def _connected(steam64: str) -> str:
    uid = identity.steam64_to_uid(steam64)
    return f'18:05:00 | Player "Dev" (id={uid} pos=<1.0, 2.0, 3.0>) is connected'


def _panel(tmp_path: Path, adm_lines: list[str]) -> Panel:
    cfg = steam_config(tmp_path)
    profile = tmp_path / "profile"
    _adm(profile, adm_lines)
    cfg.dayz.profile_dir = profile
    audit.init_db(cfg.db_path)
    sessions.init(cfg.db_path)
    seed_user(cfg.db_path, PLAYER, "Dev", grants=("players.view",))
    open_steam_session(cfg.db_path, PLAYER, now=NOW)
    return Panel(cfg)


def _open_conflicts(db: Path) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            "SELECT * FROM incidents WHERE rule = 'panel_while_playing' AND closed_at IS NULL"
        ).fetchall()
    finally:
        conn.close()


def test_admin_in_panel_and_in_game_opens_one_alert_after_grace(tmp_path: Path):
    panel = _panel(tmp_path, [_connected(PLAYER)])
    db = panel.cfg.db_path

    panel.incidents.evaluate(NOW)
    assert panel.adm_health["status"] in ("ok", "stale")
    assert _open_conflicts(db) == []  # dentro de la gracia

    panel.incidents.evaluate(NOW + panel.cfg.conflict.grace_seconds + 1)
    rows = _open_conflicts(db)
    assert len(rows) == 1
    assert PLAYER in rows[0]["entity_key"]


def test_not_in_game_no_alert(tmp_path: Path):
    panel = _panel(tmp_path, [])
    panel.incidents.evaluate(NOW)
    panel.incidents.evaluate(NOW + panel.cfg.conflict.grace_seconds + 1)
    assert _open_conflicts(panel.cfg.db_path) == []


def test_password_mode_has_no_v3_tailer(tmp_path: Path):
    cfg = steam_config(tmp_path)
    cfg.auth.mode = "password"
    panel = Panel(cfg)
    assert panel.v3_tailer is None


def test_proxy_mode_serves_plain_http_and_self_mode_keeps_tls(tmp_path: Path):
    from sgpanel.__main__ import _ssl_args

    cfg = steam_config(tmp_path)  # tls = "proxy"
    assert _ssl_args(cfg) == {}
    cfg.server.tls = "self"
    args = _ssl_args(cfg)
    assert set(args) == {"ssl_certfile", "ssl_keyfile"}
    assert Path(args["ssl_certfile"]).is_file()
