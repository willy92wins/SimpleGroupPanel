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
