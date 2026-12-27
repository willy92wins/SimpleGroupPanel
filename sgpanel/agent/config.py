"""Configuración del agente (`[agent]` de `panel.toml`).

`Config` ya trae `role` y el documento TOML crudo (`Config.raw`); este módulo
lee su propia sección sin tocar `sgpanel/config.py` más de lo necesario.

Fail-closed: cualquier clave ausente, de tipo equivocado o insegura lanza
`AgentConfigError` (subclase de `ConfigError`) y el agente no arranca. El token
sale de `SGPANEL_AGENT_TOKEN` o de `token_file`, **nunca** del TOML, y no se
escribe en ningún log ni en el `repr` de la configuración.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from ..config import Config, ConfigError

#: Claves admitidas en `[agent]` (lista cerrada del contrato).
AGENT_KEYS: tuple[str, ...] = (
    "id",
    "central_url",
    "server_id",
    "publish_seconds",
    "token_file",
)

DEFAULT_PUBLISH_SECONDS = 5
#: Longitud mínima del token: el contrato pide 32+ bytes aleatorios.
MIN_TOKEN_LENGTH = 32

TOKEN_ENV = "SGPANEL_AGENT_TOKEN"


class AgentConfigError(ConfigError):
    """Configuración de agente inválida: el proceso no arranca."""


@dataclass(frozen=True)
class AgentConfig:
    """`[agent]` validado. El token nunca aparece en el `repr`."""

    id: str
    central_url: str
    server_id: str
    publish_seconds: int = DEFAULT_PUBLISH_SECONDS
    token: str = field(default="", repr=False)
    token_file: Path | None = None

    @property
    def api_base(self) -> str:
        """Prefijo del contrato: `<central_url>/agent/v1`."""
        return f"{self.central_url.rstrip('/')}/agent/v1"

    @property
    def snapshot_url(self) -> str:
        return f"{self.api_base}/snapshot"

    @property
    def commands_url(self) -> str:
        return f"{self.api_base}/commands"

    @property
    def results_url(self) -> str:
        return f"{self.api_base}/results"


def _is_loopback(host: str) -> bool:
    """`localhost`, `127.0.0.0/8` y `::1` (mismo criterio que `config._is_loopback`)."""
    value = (host or "").strip().lower()
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _text(section: Mapping[str, Any], key: str, *, where: str) -> str:
    value = section.get(key)
    if not isinstance(value, str):
        raise AgentConfigError(f"{where}.{key} es obligatorio y debe ser texto")
    value = value.strip()
    if not value:
        raise AgentConfigError(f"{where}.{key} no puede estar vacío")
    return value


def _central_url(section: Mapping[str, Any], *, where: str) -> str:
    raw = _text(section, "central_url", where=where).rstrip("/")
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http"):
        raise AgentConfigError(
            f"{where}.central_url debe ser una URL http(s) (es {parts.scheme or 'sin esquema'!r}): {raw!r}"
        )
    if not parts.netloc or not parts.hostname:
        raise AgentConfigError(f"{where}.central_url no tiene host: {raw!r}")
    if parts.query or parts.fragment:
        raise AgentConfigError(
            f"{where}.central_url no debe llevar query ni fragmento: {raw!r}"
        )
    if scheme == "http" and not _is_loopback(parts.hostname):
        raise AgentConfigError(
            f"{where}.central_url usa http:// fuera de loopback: {raw!r} "
            '(exige https; http:// solo se admite con un host de loopback para pruebas)'
        )
    return raw


def _publish_seconds(section: Mapping[str, Any], *, where: str) -> int:
    value = section.get("publish_seconds")
    if value is None:
        return DEFAULT_PUBLISH_SECONDS
    if isinstance(value, bool) or not isinstance(value, int):
        raise AgentConfigError(f"{where}.publish_seconds debe ser un entero (segundos)")
    if value < 1:
        raise AgentConfigError(f"{where}.publish_seconds debe ser >= 1: {value}")
    return value


def _token_file(section: Mapping[str, Any], *, base: Path, where: str) -> Path | None:
    value = section.get("token_file")
    if value is None:
        return None
    if not isinstance(value, str):
        raise AgentConfigError(f"{where}.token_file debe ser texto (ruta de un fichero)")
    text = value.strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _clean_token(raw: str, *, origin: str) -> str:
    token = raw.strip()
    if not token:
        raise AgentConfigError(f"el token del agente está vacío (origen: {origin})")
    if any(character.isspace() for character in token):
        raise AgentConfigError(
            f"el token del agente tiene espacios o saltos de línea (origen: {origin})"
        )
    if len(token) < MIN_TOKEN_LENGTH:
        raise AgentConfigError(
            f"el token del agente es demasiado corto ({len(token)} caracteres; "
            f"mínimo {MIN_TOKEN_LENGTH}, ~32 bytes aleatorios) (origen: {origin})"
        )
    return token


def _read_token_file(path: Path) -> str:
    if not path.is_file():
        raise AgentConfigError(f"[agent] token_file no existe: {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")  # la marca que pone el Bloc de notas no es parte del token
    except OSError as exc:
        raise AgentConfigError(f"no se puede leer token_file {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise AgentConfigError(f"token_file {path} no está en UTF-8: guárdalo otra vez eligiendo esa codificación") from exc
    return _clean_token(text, origin=str(path))


def load_agent_config(cfg: Config, env: Mapping[str, str] | None = None) -> AgentConfig:
    """Valida `[agent]` de `cfg.raw` y resuelve el token.

    `SGPANEL_AGENT_TOKEN` gana sobre `token_file` (mismo criterio que
    `SGPANEL_RCON_PASSWORD` en `[rcon]`). Sin ninguna de las dos fuentes, error.
    """
    if cfg.role != "agent":
        raise AgentConfigError(
            f'[role] mode debe ser "agent" para leer [agent] (es {cfg.role!r})'
        )
    where = "agent"
    section = cfg.raw.get("agent")
    if not isinstance(section, dict):
        raise AgentConfigError(
            "falta la sección [agent] de panel.toml "
            '(id, central_url, server_id, publish_seconds y token_file)'
        )
    unknown = sorted(str(key) for key in section if key not in AGENT_KEYS)
    if unknown:
        raise AgentConfigError(
            f"[agent] tiene claves desconocidas: {', '.join(unknown)} "
            f"(solo se admiten {', '.join(AGENT_KEYS)})"
        )

    agent_id = _text(section, "id", where=where)
    server_id = _text(section, "server_id", where=where)
    central_url = _central_url(section, where=where)
    publish_seconds = _publish_seconds(section, where=where)
    token_file = _token_file(section, base=Path(cfg.path).expanduser().resolve().parent, where=where)

    env_map: Mapping[str, str] = os.environ if env is None else env
    env_token = env_map.get(TOKEN_ENV)
    if env_token is not None and env_token.strip():
        token = _clean_token(env_token, origin=f"variable {TOKEN_ENV}")
    elif token_file is not None:
        token = _read_token_file(token_file)
    else:
        raise AgentConfigError(
            f"falta el token del agente: define {TOKEN_ENV} o [agent] token_file "
            "(el token nunca va en panel.toml)"
        )

    return AgentConfig(
        id=agent_id,
        central_url=central_url,
        server_id=server_id,
        publish_seconds=publish_seconds,
        token=token,
        token_file=token_file,
    )
