"""Configuración del agente: parseo, token y validación fail-closed."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from sgpanel.agent.config import (
    AgentConfig,
    AgentConfigError,
    TOKEN_ENV,
    load_agent_config,
)
from sgpanel.config import ConfigError, load_config

from .conftest import FIXTURES

TOKEN = "T" * 43  # token_urlsafe(32) ronda los 43 caracteres
OTHER_TOKEN = "U" * 43


def _toml(
    tmp_path: Path,
    *,
    agent: dict | None = None,
    role: str = "agent",
    server_extra: str = "",
) -> Path:
    section = agent if agent is not None else {}
    lines = [
        "[role]",
        f'mode = "{role}"',
        "",
        "[server]",
        'data_dir = "./data"',
        server_extra,
        "",
        "[dayz]",
        f'profile_dir = "{FIXTURES.as_posix()}"',
        "",
        "[agent]",
    ]
    for key, value in section.items():
        if value is None:
            continue
        lines.append(f"{key} = {json.dumps(value)}")
    path = tmp_path / "panel.toml"
    path.write_text("\n".join(line for line in lines if line != "") + "\n", encoding="utf-8")
    return path


def _valid_agent(**overrides: object) -> dict:
    data = {
        "id": "machine-a",
        "central_url": "https://central.example.org",
        "server_id": "nexo-1",
        "publish_seconds": 5,
        "token_file": "agent.token",
    }
    data.update(overrides)
    return data


def _token_file(tmp_path: Path, value: str = TOKEN) -> Path:
    path = tmp_path / "agent.token"
    path.write_text(value + "\n", encoding="utf-8")
    return path


def test_valid_section_with_token_file(tmp_path: Path) -> None:
    _token_file(tmp_path)
    cfg = load_config(_toml(tmp_path, agent=_valid_agent()), env={})
    cfg.validate()
    agent = load_agent_config(cfg, env={})

    assert isinstance(agent, AgentConfig)
    assert (agent.id, agent.server_id) == ("machine-a", "nexo-1")
    assert agent.central_url == "https://central.example.org"
    assert agent.publish_seconds == 5
    assert agent.token == TOKEN
    assert agent.token_file == (tmp_path / "agent.token").resolve()
    assert agent.snapshot_url == "https://central.example.org/agent/v1/snapshot"
    assert agent.commands_url == "https://central.example.org/agent/v1/commands"
    assert agent.results_url == "https://central.example.org/agent/v1/results"


def test_a_token_saved_by_an_old_notepad_or_by_powershell(tmp_path: Path) -> None:
    """La marca del Bloc de notas no es parte del token: con ella, el central contestaba 401. Lo de `>` no es UTF-8, y se dice."""
    path = _token_file(tmp_path)
    cfg = load_config(_toml(tmp_path, agent=_valid_agent()), env={})

    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    assert load_agent_config(cfg, env={}).token == TOKEN

    path.write_bytes(TOKEN.encode("utf-16"))
    with pytest.raises(AgentConfigError, match="no está en UTF-8: guárdalo otra vez"):
        load_agent_config(cfg, env={})


def test_agent_defaults_to_loopback_and_needs_no_password(tmp_path: Path) -> None:
    """El agente no tiene usuarios: sin `auth.password_hash` y con bind loopback."""
    _token_file(tmp_path)
    cfg = load_config(_toml(tmp_path, agent=_valid_agent()), env={})

    assert cfg.server.bind == "127.0.0.1"
    cfg.validate()  # no lanza: el modo agente no exige contraseña


def test_agent_refuses_non_loopback_bind(tmp_path: Path) -> None:
    _token_file(tmp_path)
    cfg = load_config(
        _toml(tmp_path, agent=_valid_agent(), server_extra='bind = "0.0.0.0"'), env={}
    )
    with pytest.raises(ConfigError) as excinfo:
        cfg.validate()
    assert "loopback" in str(excinfo.value)


def test_environment_token_wins_over_file(tmp_path: Path) -> None:
    _token_file(tmp_path)
    cfg = load_config(_toml(tmp_path, agent=_valid_agent()), env={})

    agent = load_agent_config(cfg, env={TOKEN_ENV: OTHER_TOKEN})

    assert agent.token == OTHER_TOKEN


def test_missing_token_fails_closed(tmp_path: Path) -> None:
    cfg = load_config(_toml(tmp_path, agent=_valid_agent(token_file="no-existe.token")), env={})
    with pytest.raises(AgentConfigError) as excinfo:
        load_agent_config(cfg, env={})
    assert "token_file no existe" in str(excinfo.value)

    cfg_no_source = load_config(_toml(tmp_path, agent=_valid_agent(token_file="")), env={})
    with pytest.raises(AgentConfigError) as excinfo:
        load_agent_config(cfg_no_source, env={})
    assert TOKEN_ENV in str(excinfo.value)


def test_short_or_blank_token_fails_closed(tmp_path: Path) -> None:
    _token_file(tmp_path, "corto")
    cfg = load_config(_toml(tmp_path, agent=_valid_agent()), env={})
    with pytest.raises(AgentConfigError) as excinfo:
        load_agent_config(cfg, env={})
    assert "demasiado corto" in str(excinfo.value)

    _token_file(tmp_path, "   ")
    cfg = load_config(_toml(tmp_path, agent=_valid_agent()), env={})
    with pytest.raises(AgentConfigError):
        load_agent_config(cfg, env={})


def test_http_only_allowed_for_loopback(tmp_path: Path) -> None:
    _token_file(tmp_path)
    cfg = load_config(
        _toml(tmp_path, agent=_valid_agent(central_url="http://central.example.org")), env={}
    )
    with pytest.raises(AgentConfigError) as excinfo:
        load_agent_config(cfg, env={})
    assert "https" in str(excinfo.value)

    cfg_local = load_config(
        _toml(tmp_path, agent=_valid_agent(central_url="http://127.0.0.1:9000/")), env={}
    )
    agent = load_agent_config(cfg_local, env={})
    assert agent.central_url == "http://127.0.0.1:9000"
    assert agent.snapshot_url == "http://127.0.0.1:9000/agent/v1/snapshot"


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": ""},
        {"server_id": ""},
        {"id": None},
        {"publish_seconds": 0},
        {"publish_seconds": "5"},
        {"central_url": "ftp://central.example.org"},
        {"central_url": "https://central.example.org?x=1"},
    ],
)
def test_bad_section_fails_closed(tmp_path: Path, overrides: dict) -> None:
    _token_file(tmp_path)
    cfg = load_config(_toml(tmp_path, agent=_valid_agent(**overrides)), env={})
    with pytest.raises(AgentConfigError):
        load_agent_config(cfg, env={})


def test_unknown_key_fails_closed(tmp_path: Path) -> None:
    _token_file(tmp_path)
    cfg = load_config(_toml(tmp_path, agent=_valid_agent(name="sobra")), env={})
    with pytest.raises(AgentConfigError) as excinfo:
        load_agent_config(cfg, env={})
    assert "desconocidas" in str(excinfo.value)


def test_missing_section_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "panel.toml"
    path.write_text(
        "[role]\nmode = \"agent\"\n\n[dayz]\n"
        f'profile_dir = "{FIXTURES.as_posix()}"\n',
        encoding="utf-8",
    )
    cfg = load_config(path, env={})
    with pytest.raises(AgentConfigError) as excinfo:
        load_agent_config(cfg, env={})
    assert "[agent]" in str(excinfo.value)


def test_load_agent_config_refuses_other_roles(tmp_path: Path) -> None:
    _token_file(tmp_path)
    cfg = load_config(_toml(tmp_path, agent=_valid_agent(), role="standalone"), env={})
    with pytest.raises(AgentConfigError):
        load_agent_config(cfg, env={})


def test_check_config_validates_the_agent_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sgpanel.__main__ import main

    monkeypatch.delenv(TOKEN_ENV, raising=False)
    _token_file(tmp_path)
    path = _toml(tmp_path, agent=_valid_agent())
    assert main(["check-config", "--config", str(path)]) == 0

    missing = _toml(tmp_path, agent=_valid_agent(token_file="no-existe.token"))
    assert main(["check-config", "--config", str(missing)]) == 2


def test_check_config_json_of_an_agent_has_what_the_central_needs_but_not_the_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sgpanel.__main__ import main

    monkeypatch.delenv(TOKEN_ENV, raising=False)
    token_file = _token_file(tmp_path)
    path = _toml(tmp_path, agent=_valid_agent(), server_extra="port = 8461")

    assert main(["check-config", "--config", str(path), "--json"]) == 0
    out = capsys.readouterr().out
    summary = json.loads(out)
    assert (summary["role"], summary["agent_id"], summary["server_id"]) == ("agent", "machine-a", "nexo-1")
    assert summary["url"] == "http://127.0.0.1:8461"  # /healthz va siempre en claro
    assert summary["token_file"] == str(token_file)
    assert summary["token_sha256"] == hashlib.sha256(TOKEN.encode()).hexdigest()
    assert TOKEN not in out

    # La variable manda sobre el fichero: el hash es el del token que usa el agente.
    monkeypatch.setenv(TOKEN_ENV, OTHER_TOKEN)
    assert main(["check-config", "--config", str(path), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["token_sha256"] == hashlib.sha256(OTHER_TOKEN.encode()).hexdigest()


def test_agent_token_cli_prints_token_and_sha256(capsys: pytest.CaptureFixture[str]) -> None:
    from sgpanel.__main__ import main

    assert main(["agent-token"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    token = lines[0].removeprefix("token: ").strip()
    digest = lines[1].removeprefix("sha256: ").strip()

    assert len(lines) == 2
    assert len(token) >= 43  # 32 bytes en base64url
    assert len(digest) == 64 and all(character in "0123456789abcdef" for character in digest)
    assert hashlib.sha256(token.encode("utf-8")).hexdigest() == digest


def test_agent_in_steam_mode_needs_no_public_url(tmp_path: Path) -> None:
    """Regresión (devstack 2.0): el agente no sirve login; `public_url` no se exige."""
    _token_file(tmp_path)
    path = _toml(tmp_path, agent=_valid_agent())
    text = path.read_text(encoding="utf-8")
    path.write_text(text + '\n[auth]\nmode = "steam"\nowner_steam64 = ["76561190000000001"]\n', encoding="utf-8")
    cfg = load_config(path, env={})
    assert cfg.auth_mode == "steam"
    cfg.validate()
