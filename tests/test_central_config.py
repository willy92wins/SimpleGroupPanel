"""Configuración del central (Panel 2.0, F1): fail-closed en cada caso del contrato."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from sgpanel.central import config as central_config
from sgpanel.config import Config, ConfigError

from .central_helpers import HASH_A, HASH_B, make_central_config


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cfg(tmp_path: Path, **kwargs) -> Config:
    return make_central_config(tmp_path, **kwargs)


def _error(cfg: Config) -> str:
    with pytest.raises(ConfigError) as exc:
        central_config.load(cfg)
    return str(exc.value)


def test_valid_config_and_optional_map(tmp_path: Path):
    spec = central_config.load(_cfg(tmp_path))
    assert [item.id for item in spec.servers] == ["nexo-1", "nexo-2"]
    assert spec.servers[0].name == "Nexo Chernarus"
    assert spec.servers[0].map == "chernarusplus"
    assert [item.id for item in spec.agents] == ["machine-a", "machine-b"]
    owner = spec.owner_of("nexo-1")
    assert owner is not None and owner.id == "machine-a"
    assert spec.command_wait_seconds == 15.0
    assert spec.command_ttl_seconds == 60.0
    assert spec.agent_stale_seconds == 30.0
    assert spec.events_retention_days == 14.0

    # `map` es opcional: el servidor sin mapa también es válido.
    cfg = _cfg(
        tmp_path,
        servers=[{"id": "nexo-1", "name": "Nexo"}],
        agents=[{"id": "machine-a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
    )
    spec = central_config.load(cfg)
    assert spec.servers[0].map == ""


def test_duplicate_server_id(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}, {"id": "nexo-1"}],
            agents=[{"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
        )
    )
    assert "repite el id" in message


def test_duplicate_agent_id(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}],
            agents=[
                {"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1"]},
                {"id": "a", "token_sha256": HASH_B, "servers": []},
            ],
        )
    )
    assert "repite el id" in message


def test_server_without_agent(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}, {"id": "nexo-2"}],
            agents=[{"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
        )
    )
    assert "nexo-2" in message and "no tiene agente" in message


def test_server_with_two_agents(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}],
            agents=[
                {"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1"]},
                {"id": "b", "token_sha256": HASH_B, "servers": ["nexo-1"]},
            ],
        )
    )
    assert "tiene 2 agentes" in message


def test_agent_with_unknown_server(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}],
            agents=[{"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1", "ghost"]}],
        )
    )
    assert "desconocidos" in message and "ghost" in message


def test_agent_without_servers(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}],
            agents=[{"id": "a", "token_sha256": HASH_A, "servers": []}],
        )
    )
    assert "no posee ningún servidor" in message


@pytest.mark.parametrize(
    "bad_hash",
    ["", "abc", "z" * 64, HASH_A.upper(), HASH_A[:-1]],
)
def test_token_hash_must_be_lowercase_hex_64(tmp_path: Path, bad_hash: str):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}],
            agents=[{"id": "a", "token_sha256": bad_hash, "servers": ["nexo-1"]}],
        )
    )
    assert "token_sha256" in message


def test_duplicate_token_hash(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1"}, {"id": "nexo-2"}],
            agents=[
                {"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1"]},
                {"id": "b", "token_sha256": HASH_A, "servers": ["nexo-2"]},
            ],
        )
    )
    assert "repite el token_sha256" in message


def test_missing_servers_and_agents(tmp_path: Path):
    message = _error(_cfg(tmp_path, servers=[], agents=[]))
    assert "no hay [[servers]]" in message
    assert "no hay [[agents]]" in message


@pytest.mark.parametrize(
    "central,field",
    [
        ({"agent_stale_seconds": 0}, "agent_stale_seconds"),
        ({"command_wait_seconds": -1}, "command_wait_seconds"),
        ({"command_ttl_seconds": 0}, "command_ttl_seconds"),
        ({"events_retention_days": 0}, "events_retention_days"),
        ({"command_wait_seconds": 26}, "command_wait_seconds"),
        ({"agent_stale_seconds": float("inf")}, "agent_stale_seconds"),
    ],
)
def test_central_limits_are_validated(tmp_path: Path, central: dict, field: str):
    message = _error(_cfg(tmp_path, central=central))
    assert field in message


def test_central_values_must_be_numbers(tmp_path: Path):
    message = _error(_cfg(tmp_path, central={"agent_stale_seconds": "30"}))
    assert "debe ser un número" in message


def test_servers_must_be_a_list_of_tables(tmp_path: Path):
    cfg = _cfg(tmp_path)
    cfg.raw["servers"] = {"id": "nexo-1"}
    assert "lista de tablas" in _error(cfg)


def test_map_image_must_exist(tmp_path: Path):
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1", "map": "chernarusplus"}],
            agents=[{"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
            central={"maps": {"chernarusplus": "no-existe.png"}},
        )
    )
    assert "central.maps.chernarusplus" in message


def test_map_image_resolves_relative_to_the_config(tmp_path: Path):
    image = tmp_path / "maps" / "chernarus.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    spec = central_config.load(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1", "map": "chernarusplus"}],
            agents=[{"id": "a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
            central={"maps": {"chernarusplus": "maps/chernarus.png"}},
        )
    )
    target = spec.map_image("chernarusplus")
    assert target is not None
    path, media_type = target
    assert path == image.resolve()
    assert media_type == "image/png"
    assert spec.map_image("livonia") is None


def test_hash_helper_matches_contract_hash():
    # El helper de tests usa exactamente sha256 hex minúsculas, como el central.
    assert len(_hash("tok")) == 64 and _hash("tok") == _hash("tok").lower()


def test_cftools_defaults_are_off(tmp_path: Path):
    """`[central.cftools]` es opcional y por defecto está apagado (BRIEF v2.1 §2)."""
    spec = central_config.load(_cfg(tmp_path))
    assert spec.cftools.enabled is False
    assert spec.cftools.application_id_env == "SGPANEL_CFTOOLS_APPLICATIONID"
    assert spec.cftools.secret_env == "SGPANEL_CFTOOLS_SECRET"


def test_cftools_reads_the_three_keys(tmp_path: Path):
    spec = central_config.load(
        _cfg(
            tmp_path,
            central={
                "cftools": {
                    "enabled": True,
                    "application_id_env": "MI_APP_ID",
                    "secret_env": "MI_SECRET",
                }
            },
        )
    )
    assert spec.cftools.enabled is True
    assert spec.cftools.application_id_env == "MI_APP_ID"
    assert spec.cftools.secret_env == "MI_SECRET"


def test_cftools_has_closed_keys_and_does_not_echo_values(tmp_path: Path):
    """Un secreto pegado por error en el TOML no aparece en el mensaje."""
    message = _error(_cfg(tmp_path, central={"cftools": {"secret": "no-debe-salir"}}))
    assert "claves desconocidas" in message
    assert "secret" in message
    assert "no-debe-salir" not in message


def test_cftools_enabled_must_be_a_bool(tmp_path: Path):
    message = _error(_cfg(tmp_path, central={"cftools": {"enabled": "sí"}}))
    assert "central.cftools.enabled debe ser true o false" in message


def test_cftools_empty_env_names_fall_back_to_the_defaults(tmp_path: Path):
    spec = central_config.load(
        _cfg(tmp_path, central={"cftools": {"application_id_env": "", "secret_env": "  "}})
    )
    assert spec.cftools.application_id_env == "SGPANEL_CFTOOLS_APPLICATIONID"
    assert spec.cftools.secret_env == "SGPANEL_CFTOOLS_SECRET"


# -- CFTools del servidor (BRIEF v2.1 §5) -----------------------------------


def test_cftools_banlist_id_is_optional_and_validated(tmp_path: Path):
    """`banlist_id` es un UUID opcional; sin él no hay baneos por CFTools."""
    spec = central_config.load(_cfg(tmp_path, central={"cftools": {"enabled": True}}))
    assert spec.cftools.banlist_id == ""
    spec = central_config.load(
        _cfg(
            tmp_path,
            central={
                "cftools": {
                    "enabled": True,
                    "banlist_id": "00000000-0000-4000-8000-0000000000B1",
                }
            },
        )
    )
    assert spec.cftools.banlist_id == "00000000-0000-4000-8000-0000000000b1"
    message = _error(_cfg(tmp_path, central={"cftools": {"banlist_id": "no-es-un-uuid"}}))
    assert "central.cftools.banlist_id debe ser un UUID" in message


def test_server_cftools_id_is_optional_and_validated(tmp_path: Path):
    """`cftools_server_api_id` es un UUID opcional en cada `[[servers]]`."""
    spec = central_config.load(_cfg(tmp_path))
    assert [item.cftools_server_api_id for item in spec.servers] == ["", ""]
    spec = central_config.load(
        _cfg(
            tmp_path,
            servers=[
                {
                    "id": "nexo-1",
                    "cftools_server_api_id": "00000000-0000-4000-8000-000000000001",
                }
            ],
            agents=[{"id": "machine-a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
        )
    )
    assert spec.servers[0].cftools_server_api_id == "00000000-0000-4000-8000-000000000001"
    message = _error(
        _cfg(
            tmp_path,
            servers=[{"id": "nexo-1", "cftools_server_api_id": "1234"}],
            agents=[{"id": "machine-a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
        )
    )
    assert "servers[1].cftools_server_api_id debe ser un UUID" in message


def test_check_config_validates_the_central_section(tmp_path):
    """`check-config` avisa de lo mismo que impediría arrancar al central."""
    from sgpanel.__main__ import main

    good = "a" * 64
    base = (
        '[role]\nmode = "central"\n[server]\nbind = "127.0.0.1"\ndata_dir = "./data"\n'
        'public_url = "https://panel.example.org"\ntls = "proxy"\n'
        '[auth]\nmode = "steam"\nowner_steam64 = ["76561190000000001"]\n'
        '[[servers]]\nid = "nexo-1"\nname = "Nexo"\nmap = "chernarusplus"\n'
        '[[agents]]\nid = "m-a"\ntoken_sha256 = "{h}"\nservers = ["nexo-1"]\n'
    )
    ok = tmp_path / "ok.toml"
    ok.write_text(base.replace("{h}", good), encoding="utf-8")
    assert main(["check-config", "--config", str(ok)]) == 0
    bad = tmp_path / "bad.toml"
    bad.write_text(base.replace("{h}", "corto"), encoding="utf-8")
    assert main(["check-config", "--config", str(bad)]) == 2
