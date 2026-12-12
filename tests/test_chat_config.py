"""Configuración de `[central.nexobot]` (BRIEF v2.1 §4).

- la tabla es opcional y, sin ella, NexoBot está desactivado;
- activado exige `url` http(s) y `model`;
- el fichero de agente es relativo a `data_dir`;
- los topes numéricos se validan;
- el token **no** se lee del TOML y ningún `ConfigError` lo refleja (ni el valor
  de una clave pegada por error, ni el de la variable de entorno);
- `check-config` avisa de lo mismo que impediría arrancar al central.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sgpanel.central import config as central_config
from sgpanel.config import Config, ConfigError

from .central_helpers import make_central_config


def _cfg(tmp_path: Path, nexobot: dict) -> Config:
    return make_central_config(tmp_path, central={"nexobot": nexobot})


def _error(cfg) -> str:
    with pytest.raises(ConfigError) as caught:
        central_config.load(cfg)
    return str(caught.value)


def test_nexobot_is_disabled_by_default(tmp_path: Path) -> None:
    spec = central_config.load(make_central_config(tmp_path))
    bot = spec.nexobot
    assert bot.enabled is False
    assert bot.url == "" and bot.model == ""
    assert bot.token_env == "SGPANEL_NEXOBOT_TOKEN"
    assert bot.agent_file == (tmp_path / "data" / "nexobot.md").resolve()
    assert bot.max_tool_rounds == 8
    assert bot.timeout_seconds == 120.0
    assert bot.context_messages == 30


def test_enabled_requires_url_and_model(tmp_path: Path) -> None:
    message = _error(_cfg(tmp_path, {"enabled": True}))
    assert "central.nexobot.url" in message
    assert "central.nexobot.model" in message


def test_url_must_be_http_or_https(tmp_path: Path) -> None:
    message = _error(
        _cfg(
            tmp_path,
            {"enabled": True, "url": "ftp://modelo/v1/chat/completions", "model": "m"},
        )
    )
    assert "central.nexobot.url" in message and "http(s)" in message


def test_full_table_is_parsed(tmp_path: Path) -> None:
    spec = central_config.load(
        _cfg(
            tmp_path,
            {
                "enabled": True,
                "url": "https://modelo.example/v1/chat/completions",
                "model": "deepseek-test",
                "token_env": "OTRA_VARIABLE",
                "agent_file": "bots/agente.md",
                "max_tool_rounds": 3,
                "timeout_seconds": 45,
                "context_messages": 12,
            },
        )
    )
    bot = spec.nexobot
    assert bot.enabled is True
    assert bot.url == "https://modelo.example/v1/chat/completions"
    assert bot.model == "deepseek-test"
    assert bot.token_env == "OTRA_VARIABLE"
    assert bot.agent_file == (tmp_path / "data" / "bots" / "agente.md").resolve()
    assert (bot.max_tool_rounds, bot.timeout_seconds, bot.context_messages) == (3, 45.0, 12)


def test_numeric_limits_are_validated(tmp_path: Path) -> None:
    message = _error(
        _cfg(
            tmp_path,
            {
                "enabled": True,
                "url": "http://127.0.0.1:9/v1",
                "model": "m",
                "max_tool_rounds": 0,
                "timeout_seconds": 0,
                "context_messages": 500,
            },
        )
    )
    assert "max_tool_rounds" in message
    assert "timeout_seconds" in message
    assert "context_messages" in message


def test_token_is_never_echoed_in_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "tok-super-secreto-que-no-debe-salir"
    monkeypatch.setenv("SGPANEL_NEXOBOT_TOKEN", secret)
    message = _error(
        _cfg(
            tmp_path,
            {
                "enabled": True,
                "url": "ftp://modelo/v1",
                "model": "m",
                "token": secret,  # clavado por error en el TOML
            },
        )
    )
    assert "claves desconocidas" in message and "token" in message
    assert secret not in message
    assert "panel.toml" in message


def test_check_config_validates_the_nexobot_table(tmp_path: Path) -> None:
    from sgpanel.__main__ import main

    good = "a" * 64
    base = (
        '[role]\nmode = "central"\n[server]\nbind = "127.0.0.1"\ndata_dir = "./data"\n'
        'public_url = "https://panel.example.org"\ntls = "proxy"\n'
        '[auth]\nmode = "steam"\nowner_steam64 = ["76561190000000001"]\n'
        '[[servers]]\nid = "nexo-1"\nname = "Nexo"\nmap = "chernarusplus"\n'
        f'[[agents]]\nid = "m-a"\ntoken_sha256 = "{good}"\nservers = ["nexo-1"]\n'
        '[central.nexobot]\nenabled = true\n'
    )
    path = tmp_path / "panel.toml"
    path.write_text(
        base + 'url = "https://modelo.example/v1/chat/completions"\nmodel = "m"\n',
        encoding="utf-8",
    )
    assert main(["check-config", "--config", str(path)]) == 0

    path.write_text(base, encoding="utf-8")
    assert main(["check-config", "--config", str(path)]) == 2
