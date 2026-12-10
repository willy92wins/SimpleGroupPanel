"""Tests de `[server]`, `[auth]`, `[ratelimit]`, `[conflict]` y `[audit]` de V3 (SPEC-V3 §2).

Steam64 sintéticos (repo público): 7656119000000000x.
Todas las rutas son temporales; no se toca red, reloj ni el `panel.toml` real.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sgpanel.config import ConfigError, load_config

ARGON2 = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA"
STEAM_A = "76561190000000001"
STEAM_B = "76561190000000002"
PUBLIC_URL = "https://panel.example.duckdns.org"


def _write(
    tmp_path: Path,
    *,
    server: str = "",
    auth: str = "",
    ratelimit: str | None = None,
    conflict: str | None = None,
    audit: str | None = None,
) -> Path:
    """panel.toml mínimo con `dayz.profile_dir` existente (validate lo exige)."""
    (tmp_path / "profiles").mkdir(exist_ok=True)
    parts = ["[server]", "port = 8443", 'data_dir = "./data"']
    if server:
        parts.append(server)
    parts += ["", "[auth]"]
    if auth:
        parts.append(auth)
    parts += ["", "[dayz]", 'profile_dir = "profiles"']
    if ratelimit is not None:
        parts += ["", "[ratelimit]", ratelimit]
    if conflict is not None:
        parts += ["", "[conflict]", conflict]
    if audit is not None:
        parts += ["", "[audit]", audit]
    path = tmp_path / "panel.toml"
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return path


def _steam_toml(tmp_path: Path, **overrides: str) -> Path:
    """Config válida de `mode = "steam"` sin `bind`/`tls` explícitos."""
    server = overrides.pop("server", f'public_url = "{PUBLIC_URL}"')
    auth = overrides.pop("auth", f'mode = "steam"\nowner_steam64 = ["{STEAM_A}"]')
    return _write(tmp_path, server=server, auth=auth, **overrides)


def _password_toml(tmp_path: Path, **overrides: str) -> Path:
    """Config V2 tal cual: contraseña y bind por defecto."""
    auth = overrides.pop("auth", f'password_hash = "{ARGON2}"')
    return _write(tmp_path, auth=auth, **overrides)


def _error(tmp_path: Path, **kwargs: str) -> str:
    cfg = load_config(_write(tmp_path, **kwargs))
    with pytest.raises(ConfigError) as exc:
        cfg.validate()
    return str(exc.value)


# -- valores por defecto ---------------------------------------------------


def test_steam_defaults(tmp_path: Path):
    cfg = load_config(_steam_toml(tmp_path))

    assert cfg.auth_mode == "steam"
    # §2/BRIEF: con mode = "steam" el bind por defecto es loopback y TLS va al proxy.
    assert cfg.server.bind == "127.0.0.1"
    assert cfg.server.tls == "proxy"
    assert cfg.server.port == 8443
    assert cfg.server.public_url == PUBLIC_URL
    assert cfg.server.trusted_proxies == ("127.0.0.1/32", "::1/128")
    assert cfg.auth.owner_steam64 == (STEAM_A,)
    assert cfg.auth.idle_minutes == 30
    assert cfg.auth.absolute_hours == 12
    assert cfg.auth.emergency_link is False
    assert cfg.auth.password_hash == ""
    assert cfg.ratelimit.per_ip_per_minute == 120
    assert cfg.ratelimit.login_per_ip_per_minute == 10
    assert cfg.conflict.scope == "privileged"
    assert cfg.conflict.include_owner is True
    assert cfg.conflict.grace_seconds == 60
    assert cfg.conflict.recent_logout_minutes == 0
    assert cfg.audit.retention_days == 180
    cfg.validate()  # en modo steam no se exige password_hash


def test_password_defaults_are_v2(tmp_path: Path):
    cfg = load_config(_password_toml(tmp_path))

    assert cfg.auth_mode == "password"
    # Sin `bind` en el fichero, modo password sigue escuchando en 0.0.0.0 (V2).
    assert cfg.server.bind == "0.0.0.0"
    assert cfg.server.tls == "self"
    assert cfg.server.public_url == ""
    assert cfg.auth.session_hours == 12
    assert cfg.auth.owner_steam64 == ()
    assert cfg.audit.retention_days == 180
    cfg.validate()


def test_password_v2_style_config_unchanged(tmp_path: Path):
    """Un panel.toml de V2 (sin claves V3) arranca igual que antes."""
    cfg = load_config(
        _password_toml(
            tmp_path,
            server='bind = "0.0.0.0"\ntls = "self"',
            auth=f'password_hash = "{ARGON2}"\nsession_hours = 8',
        )
    )
    assert cfg.server.bind == "0.0.0.0"
    assert cfg.auth.session_hours == 8
    cfg.validate()


def test_defaults_without_any_config_keys(tmp_path: Path):
    """Config() pura: los dataclasses nuevos traen los valores de §2."""
    from sgpanel.config import Config

    cfg = Config()
    assert cfg.server.bind == "0.0.0.0"
    assert cfg.server.trusted_proxies == ("127.0.0.1/32", "::1/128")
    assert cfg.auth.idle_minutes == 30
    assert cfg.auth.absolute_hours == 12
    assert cfg.ratelimit.per_ip_per_minute == 120
    assert cfg.conflict.scope == "privileged"
    assert cfg.audit.retention_days == 180


# -- lectura de valores ----------------------------------------------------


def test_explicit_values_are_parsed(tmp_path: Path):
    cfg = load_config(
        _steam_toml(
            tmp_path,
            server=f'bind = "127.0.0.1"\npublic_url = "{PUBLIC_URL}/"\ntls = "proxy"\n'
            'trusted_proxies = ["10.0.0.0/8"]',
            auth=f'mode = "steam"\nowner_steam64 = [" {STEAM_A} ", "{STEAM_B}"]\n'
            "idle_minutes = 15\nabsolute_hours = 6\nemergency_link = true\n"
            'emergency_password = "no-usar"',
            ratelimit="per_ip_per_minute = 30\nlogin_per_ip_per_minute = 3",
            conflict='scope = "all"\ninclude_owner = false\ngrace_seconds = 5\n'
            "recent_logout_minutes = 10",
            audit="retention_days = 30",
        )
    )
    assert cfg.server.public_url == PUBLIC_URL  # barra final normalizada
    assert cfg.server.trusted_proxies == ("10.0.0.0/8",)
    assert cfg.auth.owner_steam64 == (STEAM_A, STEAM_B)
    assert cfg.auth.idle_minutes == 15
    assert cfg.auth.absolute_hours == 6
    assert cfg.auth.emergency_link is True
    assert cfg.auth.emergency_password == "no-usar"
    assert cfg.ratelimit.per_ip_per_minute == 30
    assert cfg.ratelimit.login_per_ip_per_minute == 3
    assert cfg.conflict.scope == "all"
    assert cfg.conflict.include_owner is False
    assert cfg.conflict.grace_seconds == 5
    assert cfg.conflict.recent_logout_minutes == 10
    assert cfg.audit.retention_days == 30
    cfg.validate()


def test_mode_is_case_insensitive(tmp_path: Path):
    cfg = load_config(_write(tmp_path, auth='mode = "Steam"\nowner_steam64 = ["%s"]' % STEAM_A))
    assert cfg.auth_mode == "steam"


def test_trusted_proxies_must_be_list(tmp_path: Path):
    with pytest.raises(ConfigError) as exc:
        load_config(_steam_toml(tmp_path, server=f'public_url = "{PUBLIC_URL}"\ntrusted_proxies = "127.0.0.1"'))
    assert "server.trusted_proxies" in str(exc.value)


def test_owner_steam64_must_be_list(tmp_path: Path):
    with pytest.raises(ConfigError) as exc:
        load_config(_write(tmp_path, auth='mode = "steam"\nowner_steam64 = "76561190000000001"'))
    assert "auth.owner_steam64" in str(exc.value)


def test_emergency_link_must_be_bool(tmp_path: Path):
    with pytest.raises(ConfigError) as exc:
        load_config(_steam_toml(tmp_path, auth='mode = "steam"\nowner_steam64 = ["%s"]\nemergency_link = "yes"' % STEAM_A))
    assert "auth.emergency_link" in str(exc.value)


# -- arranque fail-closed de §2 --------------------------------------------


def test_invalid_auth_mode(tmp_path: Path):
    msg = _error(tmp_path, auth=f'password_hash = "{ARGON2}"\nmode = "openid"')
    assert "auth.mode inválido" in msg
    assert "openid" in msg


def test_steam_requires_public_url(tmp_path: Path):
    msg = _error(tmp_path, auth=f'mode = "steam"\nowner_steam64 = ["{STEAM_A}"]')
    assert "server.public_url" in msg
    assert "steam" in msg


def test_steam_rejects_http_public_url(tmp_path: Path):
    msg = _error(
        tmp_path,
        server='public_url = "http://panel.example.duckdns.org"',
        auth=f'mode = "steam"\nowner_steam64 = ["{STEAM_A}"]',
    )
    assert "server.public_url" in msg
    assert "https" in msg


def test_steam_rejects_public_url_without_host(tmp_path: Path):
    msg = _error(tmp_path, server='public_url = "https://"', auth='mode = "steam"\nowner_steam64 = ["%s"]' % STEAM_A)
    assert "no tiene host" in msg


def test_steam_rejects_public_url_with_query(tmp_path: Path):
    msg = _error(
        tmp_path,
        server='public_url = "https://panel.example.duckdns.org/?x=1"',
        auth='mode = "steam"\nowner_steam64 = ["%s"]' % STEAM_A,
    )
    assert "query" in msg


def test_steam_requires_owner(tmp_path: Path):
    msg = _error(tmp_path, server=f'public_url = "{PUBLIC_URL}"', auth='mode = "steam"')
    assert "auth.owner_steam64" in msg


def test_steam_requires_at_least_one_valid_owner(tmp_path: Path):
    msg = _error(
        tmp_path,
        server=f'public_url = "{PUBLIC_URL}"',
        auth='mode = "steam"\nowner_steam64 = ["123", "steam:ana"]',
    )
    assert "no válidos" in msg
    assert "123" in msg


def test_steam_rejects_mixed_invalid_owner(tmp_path: Path):
    msg = _error(
        tmp_path,
        server=f'public_url = "{PUBLIC_URL}"',
        auth=f'mode = "steam"\nowner_steam64 = ["{STEAM_A}", "7656119000000000X"]',
    )
    assert "7656119000000000X" in msg


def test_password_mode_does_not_check_owners(tmp_path: Path):
    cfg = load_config(_password_toml(tmp_path, auth=f'password_hash = "{ARGON2}"\nowner_steam64 = ["nada"]'))
    cfg.validate()  # los dueños no se usan en esta rama


def test_invalid_tls_value(tmp_path: Path):
    msg = _error(tmp_path, server='tls = "on"', auth=f'password_hash = "{ARGON2}"')
    assert "server.tls inválido" in msg


def test_tls_proxy_requires_loopback_bind(tmp_path: Path):
    msg = _error(
        tmp_path,
        server='bind = "0.0.0.0"\ntls = "proxy"',
        auth=f'password_hash = "{ARGON2}"',
    )
    assert "loopback" in msg
    assert "0.0.0.0" in msg


def test_tls_proxy_accepts_ipv6_loopback(tmp_path: Path):
    cfg = load_config(
        _write(tmp_path, server='bind = "::1"\ntls = "proxy"', auth=f'password_hash = "{ARGON2}"')
    )
    cfg.validate()


def test_tls_proxy_accepts_localhost(tmp_path: Path):
    cfg = load_config(
        _write(tmp_path, server='bind = "localhost"\ntls = "proxy"', auth=f'password_hash = "{ARGON2}"')
    )
    cfg.validate()


def test_tls_self_allows_any_bind(tmp_path: Path):
    cfg = load_config(
        _write(tmp_path, server='bind = "0.0.0.0"\ntls = "self"', auth=f'password_hash = "{ARGON2}"')
    )
    cfg.validate()


def test_steam_with_exposed_bind_fails(tmp_path: Path):
    msg = _error(
        tmp_path,
        server=f'bind = "0.0.0.0"\npublic_url = "{PUBLIC_URL}"',
        auth='mode = "steam"\nowner_steam64 = ["%s"]' % STEAM_A,
    )
    assert "loopback" in msg


def test_effective_bind_is_checked(tmp_path: Path):
    """§2: la comprobación se hace sobre el bind efectivo (después de --host)."""
    cfg = load_config(_steam_toml(tmp_path))
    cfg.validate()  # bind del fichero: loopback
    with pytest.raises(ConfigError) as exc:
        cfg.validate(effective_bind="0.0.0.0")
    assert "loopback" in str(exc.value)


def test_effective_bind_can_make_config_valid(tmp_path: Path):
    cfg = load_config(
        _write(
            tmp_path,
            server=f'bind = "0.0.0.0"\ntls = "proxy"\npublic_url = "{PUBLIC_URL}"',
            auth='mode = "steam"\nowner_steam64 = ["%s"]' % STEAM_A,
        )
    )
    with pytest.raises(ConfigError):
        cfg.validate()
    cfg.validate(effective_bind="127.0.0.1")


def test_empty_bind_is_rejected(tmp_path: Path):
    msg = _error(tmp_path, server='bind = ""', auth=f'password_hash = "{ARGON2}"')
    assert "server.bind" in msg


def test_invalid_trusted_proxy_entry(tmp_path: Path):
    msg = _error(
        tmp_path,
        server='trusted_proxies = ["127.0.0.1/32", "caddy"]',
        auth=f'password_hash = "{ARGON2}"',
    )
    assert "trusted_proxies" in msg
    assert "caddy" in msg


# -- validación de las secciones nuevas ------------------------------------


def test_public_url_is_validated_even_in_password_mode(tmp_path: Path):
    msg = _error(
        tmp_path,
        server='public_url = "https://"',
        auth=f'password_hash = "{ARGON2}"',
    )
    assert "no tiene host" in msg


def test_ratelimit_must_be_positive(tmp_path: Path):
    msg = _error(
        tmp_path,
        auth=f'password_hash = "{ARGON2}"',
        ratelimit="per_ip_per_minute = 0\nlogin_per_ip_per_minute = 0",
    )
    assert "ratelimit.per_ip_per_minute" in msg
    assert "ratelimit.login_per_ip_per_minute" in msg


def test_conflict_scope_is_closed(tmp_path: Path):
    msg = _error(
        tmp_path, auth=f'password_hash = "{ARGON2}"', conflict='scope = "everyone"'
    )
    assert "conflict.scope inválido" in msg


def test_conflict_numbers_are_not_negative(tmp_path: Path):
    msg = _error(
        tmp_path,
        auth=f'password_hash = "{ARGON2}"',
        conflict="grace_seconds = -1\nrecent_logout_minutes = -5",
    )
    assert "conflict.grace_seconds" in msg
    assert "conflict.recent_logout_minutes" in msg


def test_audit_retention_must_be_positive(tmp_path: Path):
    msg = _error(tmp_path, auth=f'password_hash = "{ARGON2}"', audit="retention_days = 0")
    assert "audit.retention_days" in msg


def test_session_timeouts_must_be_positive(tmp_path: Path):
    msg = _error(
        tmp_path,
        auth=f'password_hash = "{ARGON2}"\nidle_minutes = 0\nabsolute_hours = 0',
    )
    assert "auth.idle_minutes" in msg
    assert "auth.absolute_hours" in msg


# -- ramas V2 --------------------------------------------------------------


def test_password_mode_requires_password_hash(tmp_path: Path):
    msg = _error(tmp_path, auth='mode = "password"')
    assert "auth.password_hash está vacío" in msg


def test_password_mode_rejects_non_argon2(tmp_path: Path):
    msg = _error(tmp_path, auth='mode = "password"\npassword_hash = "1234"')
    assert "$argon2" in msg


def test_all_problems_are_reported_together(tmp_path: Path):
    """Fail-closed: un arranque inseguro lista todos los fallos, no solo el primero."""
    msg = _error(
        tmp_path,
        server='bind = "0.0.0.0"',
        auth='mode = "steam"',
        audit="retention_days = 0",
    )
    assert "server.public_url" in msg
    assert "auth.owner_steam64" in msg
    assert "loopback" in msg
    assert "audit.retention_days" in msg
