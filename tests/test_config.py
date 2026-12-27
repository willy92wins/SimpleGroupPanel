"""`config.py`: carga y validación de `panel.toml` (SPEC §2 y BRIEF h4-admtime).

Solo lo que no cubre `tests/test_config_v3.py`: los valores por defecto del
panel y la opción nueva `[dayz] adm_timezone`, que decide en qué zona se lee la
hora del `.ADM`. Sin red y sin depender del huso de la máquina de tests: las
zonas se nombran con nombres IANA.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sgpanel.config import Config, ConfigError, DayzConfig, load_config

PASSWORD_HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGRlaGFzaA"


def _write(tmp_path: Path, dayz_extra: str = "") -> Path:
    profile = tmp_path / "profile"
    profile.mkdir(exist_ok=True)
    path = tmp_path / "panel.toml"
    path.write_text(
        "\n".join(
            [
                "[server]",
                'bind = "127.0.0.1"',
                "port = 8443",
                "",
                "[auth]",
                f'password_hash = "{PASSWORD_HASH}"',
                "",
                "[dayz]",
                f'profile_dir = "{profile.as_posix()}"',
                dayz_extra,
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


# -- lo que guarda el Bloc de notas -------------------------------------------


def test_a_file_saved_by_an_old_notepad_is_read(tmp_path: Path):
    """Hasta Windows Server 2019 pone una marca al principio del UTF-8, y el panel decía «Invalid statement (at line 1)»."""
    path = _write(tmp_path)
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())

    assert load_config(path).server.port == 8443


def test_a_file_in_another_encoding_says_what_to_do(tmp_path: Path):
    path = _write(tmp_path)
    path.write_bytes("# España\n".encode("cp1252") + path.read_bytes())

    with pytest.raises(ConfigError, match="no está en UTF-8: guárdalo otra vez"):
        load_config(path)


# -- valores por defecto ------------------------------------------------------


def test_dayz_defaults_keep_adm_timezone_local():
    cfg = Config()
    assert cfg.dayz.adm_timezone == "local"
    assert DayzConfig().adm_timezone == "local"


def test_load_without_adm_timezone_uses_local(tmp_path: Path):
    cfg = load_config(_write(tmp_path))
    assert cfg.dayz.adm_timezone == "local"
    cfg.validate()  # "local" siempre es válido


# -- [dayz] adm_timezone ------------------------------------------------------


def test_load_reads_an_iana_adm_timezone(tmp_path: Path):
    cfg = load_config(_write(tmp_path, 'adm_timezone = "Europe/Madrid"'))
    assert cfg.dayz.adm_timezone == "Europe/Madrid"
    cfg.validate()


def test_load_normalizes_an_empty_adm_timezone_to_local(tmp_path: Path):
    cfg = load_config(_write(tmp_path, 'adm_timezone = "   "'))
    assert cfg.dayz.adm_timezone == "local"


def test_adm_timezone_must_be_text(tmp_path: Path):
    with pytest.raises(ConfigError) as error:
        load_config(_write(tmp_path, "adm_timezone = 2"))
    assert "dayz.adm_timezone" in str(error.value)


def test_unknown_adm_timezone_fails_to_start_with_a_clear_message(tmp_path: Path):
    cfg = load_config(_write(tmp_path, 'adm_timezone = "Europa/Madriz"'))
    with pytest.raises(ConfigError) as error:
        cfg.validate()
    message = str(error.value)
    assert "dayz.adm_timezone desconocida" in message
    assert "Europa/Madriz" in message
    # La pista incluye las dos salidas: "local" o un nombre IANA.
    assert "local" in message and "Europe/Madrid" in message


def test_local_in_any_case_is_the_local_zone(tmp_path: Path):
    cfg = load_config(_write(tmp_path, 'adm_timezone = "Local"'))
    cfg.validate()  # no es un nombre IANA, pero la comparación no distingue mayúsculas


# -- [storage.categories] (BRIEF H7) -----------------------------------------


def _write_storage(tmp_path: Path, extra: str) -> Path:
    profile = tmp_path / "profile"
    profile.mkdir(exist_ok=True)
    path = tmp_path / "panel.toml"
    path.write_text(
        "\n".join(
            [
                "[server]",
                'bind = "127.0.0.1"',
                "port = 8443",
                "",
                "[auth]",
                f'password_hash = "{PASSWORD_HASH}"',
                "",
                "[dayz]",
                f'profile_dir = "{profile.as_posix()}"',
                "",
                extra,
            ]
        ),
        encoding="utf-8",
    )
    return path


def test_storage_categories_default_without_the_section(tmp_path: Path):
    from sgpanel.config import DEFAULT_STORAGE_CATEGORIES

    cfg = load_config(_write_storage(tmp_path, ""))
    assert cfg.storage.categories == DEFAULT_STORAGE_CATEGORIES
    cfg.validate()


def test_storage_categories_are_read_in_declaration_order(tmp_path: Path):
    cfg = load_config(
        _write_storage(
            tmp_path,
            '[storage.categories]\n"Cofres" = ["*Chest*"]\n"Bidones" = ["Barrel_*"]',
        )
    )
    assert list(cfg.storage.categories) == ["Cofres", "Bidones"]
    assert cfg.storage.categories["Cofres"] == ("*Chest*",)
    cfg.validate()


def test_storage_categories_must_be_a_table(tmp_path: Path):
    with pytest.raises(ConfigError) as error:
        load_config(_write_storage(tmp_path, "[storage]\ncategories = 5"))
    assert "storage.categories" in str(error.value)


def test_storage_category_without_patterns_is_rejected(tmp_path: Path):
    with pytest.raises(ConfigError) as error:
        load_config(_write_storage(tmp_path, '[storage.categories]\n"Cajas" = []'))
    assert "storage.categories.Cajas" in str(error.value)


def test_storage_category_pattern_must_be_text(tmp_path: Path):
    with pytest.raises(ConfigError) as error:
        load_config(_write_storage(tmp_path, '[storage.categories]\n"Cajas" = [3]'))
    assert "storage.categories.Cajas" in str(error.value)


def test_otros_is_reserved(tmp_path: Path):
    with pytest.raises(ConfigError) as error:
        load_config(_write_storage(tmp_path, '[storage.categories]\n"Otros" = ["*"]'))
    assert "Otros" in str(error.value)


def test_validate_catches_a_programmatic_bad_category(tmp_path: Path):
    from sgpanel.config import StorageConfig

    cfg = load_config(_write_storage(tmp_path, ""))
    cfg.storage = StorageConfig(categories={"Cajas": ()})
    with pytest.raises(ConfigError) as error:
        cfg.validate()
    assert "storage.categories.Cajas" in str(error.value)


def test_role_defaults_to_standalone_and_keeps_raw(tmp_path):
    # Panel 2.0 (SPEC-F1): sin [role] es el panel 1.x; el TOML crudo queda para los paquetes agent/central.
    import sgpanel.config as config_mod

    profile = tmp_path / "profile"
    profile.mkdir()
    toml = tmp_path / "panel.toml"
    toml.write_text(
        '[auth]\nmode = "steam"\nowner_steam64 = ["76561190000000001"]\n'
        f'[dayz]\nprofile_dir = "{profile.as_posix()}"\n[agent]\ncentral_url = "https://central.example"\n',
        encoding="utf-8",
    )
    cfg = config_mod.load_config(toml)
    assert cfg.role == "standalone"
    assert cfg.raw["agent"]["central_url"] == "https://central.example"


def test_central_role_needs_no_profile_and_bad_role_fails(tmp_path):
    import pytest
    import sgpanel.config as config_mod

    toml = tmp_path / "panel.toml"
    toml.write_text('[role]\nmode = "central"\n[auth]\nmode = "steam"\nowner_steam64 = ["76561190000000001"]\n', encoding="utf-8")
    cfg = config_mod.load_config(toml)
    problems_central = _problems(cfg)
    assert not any("profile_dir" in p for p in problems_central)

    toml.write_text('[role]\nmode = "satellite"\n[auth]\nmode = "steam"\nowner_steam64 = ["76561190000000001"]\n', encoding="utf-8")
    cfg = config_mod.load_config(toml)
    assert any("role.mode" in p for p in _problems(cfg))


def _problems(cfg):
    import sgpanel.config as config_mod

    try:
        cfg.validate()
    except config_mod.ConfigError as exc:
        return str(exc).splitlines()
    return []
