"""Configuración del central (Panel 2.0, F1): `[central]`, `[[servers]]` y `[[agents]]`.

El documento TOML completo ya lo carga `sgpanel.config` (queda en `Config.raw`);
aquí se parsea y se valida la parte del central según `docs/AGENT-PROTOCOL.md`.
Fail-closed: cualquier cosa que impida saber qué servidor es de quién, o qué
token puede hablar por él, es un `ConfigError` y el central no arranca.

Reglas (contrato, § Config):

- ids de servidor y de agente únicos;
- cada servidor con **exactamente un** agente;
- `token_sha256` es sha256 del token en hex **minúsculas**, 64 caracteres;
- `[[servers]] map` es opcional (el nombre del mapa es informativo);
- la tabla opcional `[central.maps]` asocia el nombre de mapa de un servidor con
  la imagen que sirve `GET /api/servers/{id}/map/image`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from ..config import Config, ConfigError
from ..sources.mapdata import IMAGE_TYPES

#: sha256 en hex minúsculas (el formato en que el central guarda el token).
TOKEN_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

#: UUID canónico (BRIEF v2.1: `banlist_id` y `cftools_server_api_id`). Se acepta
#: en mayúsculas y se guarda en minúsculas: CFTools los usa en minúsculas.
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

DEFAULT_AGENT_STALE_SECONDS = 30.0
DEFAULT_COMMAND_WAIT_SECONDS = 15.0
DEFAULT_COMMAND_TTL_SECONDS = 60.0
DEFAULT_EVENTS_RETENTION_DAYS = 14.0

#: `wait` de un long-poll no puede pasar de aquí (contrato, commands).
COMMAND_WAIT_MAX = 25.0

#: NexoBot (BRIEF v2.1 §4).
DEFAULT_NEXOBOT_TOKEN_ENV = "SGPANEL_NEXOBOT_TOKEN"
#: CFTools (BRIEF v2.1 §2): solo los **nombres** de las dos variables.
DEFAULT_CFTOOLS_APPLICATION_ID_ENV = "SGPANEL_CFTOOLS_APPLICATIONID"
DEFAULT_CFTOOLS_SECRET_ENV = "SGPANEL_CFTOOLS_SECRET"
DEFAULT_NEXOBOT_AGENT_FILE = "nexobot.md"
DEFAULT_NEXOBOT_MAX_TOOL_ROUNDS = 8
DEFAULT_NEXOBOT_TIMEOUT_SECONDS = 120.0
DEFAULT_NEXOBOT_CONTEXT_MESSAGES = 30
MAX_NEXOBOT_TOOL_ROUNDS = 50
MAX_NEXOBOT_TIMEOUT_SECONDS = 600.0
MAX_NEXOBOT_CONTEXT_MESSAGES = 200


@dataclass(frozen=True)
class ServerSpec:
    """Un servidor del central: id opaco, nombre visible y mapa opcional."""

    id: str
    name: str = ""
    map: str = ""
    #: `[[servers]] cftools_server_api_id` (BRIEF v2.1): UUID opcional de CFTools.
    #: Vacío = ese servidor no tiene nada de CFTools y sus rutas dan `configured: false`.
    cftools_server_api_id: str = ""

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "map": self.map}


@dataclass(frozen=True)
class AgentSpec:
    """Un agente: su id, el sha256 de su token y los servidores que puede tocar."""

    id: str
    token_sha256: str
    servers: tuple[str, ...] = ()

    def owns(self, server_id: str) -> bool:
        return server_id in self.servers


@dataclass(frozen=True)
class NexoBotConfig:
    """`[central.nexobot]` validado (BRIEF v2.1 §4). El token no está aquí."""

    enabled: bool = False
    url: str = ""
    model: str = ""
    token_env: str = DEFAULT_NEXOBOT_TOKEN_ENV
    agent_file: Path | None = None
    max_tool_rounds: int = DEFAULT_NEXOBOT_MAX_TOOL_ROUNDS
    timeout_seconds: float = DEFAULT_NEXOBOT_TIMEOUT_SECONDS
    context_messages: int = DEFAULT_NEXOBOT_CONTEXT_MESSAGES


@dataclass(frozen=True)
class CftoolsConfig:
    """`[central.cftools]` validado (BRIEF v2.1 §2).

    La `application_id` y el `secret` **no** están aquí: solo el nombre de las
    variables de entorno que los tienen.
    """

    enabled: bool = False
    application_id_env: str = DEFAULT_CFTOOLS_APPLICATION_ID_ENV
    secret_env: str = DEFAULT_CFTOOLS_SECRET_ENV
    #: `banlist_id` (UUID opcional). Sin él no hay baneos por CFTools.
    banlist_id: str = ""


@dataclass(frozen=True)
class CentralSpec:
    """Configuración validada del modo central."""

    agent_stale_seconds: float = DEFAULT_AGENT_STALE_SECONDS
    command_wait_seconds: float = DEFAULT_COMMAND_WAIT_SECONDS
    command_ttl_seconds: float = DEFAULT_COMMAND_TTL_SECONDS
    events_retention_days: float = DEFAULT_EVENTS_RETENTION_DAYS
    servers: tuple[ServerSpec, ...] = ()
    agents: tuple[AgentSpec, ...] = ()
    maps: Mapping[str, Path] = field(default_factory=dict)
    nexobot: NexoBotConfig = field(default_factory=NexoBotConfig)
    cftools: CftoolsConfig = field(default_factory=CftoolsConfig)

    def server(self, server_id: str) -> ServerSpec | None:
        """El servidor con ese id, o None."""
        for item in self.servers:
            if item.id == server_id:
                return item
        return None

    def agent(self, agent_id: str) -> AgentSpec | None:
        for item in self.agents:
            if item.id == agent_id:
                return item
        return None

    def owner_of(self, server_id: str) -> AgentSpec | None:
        """Agente dueño del servidor (la validación garantiza que hay uno)."""
        for item in self.agents:
            if item.owns(server_id):
                return item
        return None

    def map_image(self, map_name: str) -> tuple[Path, str] | None:
        """(ruta, content-type) de la imagen de ese mapa, o None si no hay."""
        raw = self.maps.get((map_name or "").strip())
        if raw is None:
            return None
        path = Path(raw)
        media_type = IMAGE_TYPES.get(path.suffix.lower())
        if media_type is None or not path.is_file():
            return None
        return path, media_type


# -- helpers de parseo -------------------------------------------------------


def _table(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where} debe ser una tabla TOML")
    return value


def _text(value: Any, where: str, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ConfigError(f"{where} debe ser texto")
    return value.strip()


def _number(value: Any, where: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where} debe ser un número")
    return float(value)


def _text_list(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{where} debe ser una lista de textos")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{where} debe ser una lista de textos no vacíos")
        out.append(item.strip())
    return tuple(out)


def _entries(raw: Any, where: str) -> list[dict[str, Any]]:
    """`[[servers]]`/`[[agents]]`: lista de tablas TOML."""
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        raise ConfigError(f"{where} debe ser una lista de tablas TOML ([[{where}]])")
    return raw


def _resolve_image(value: Any, where: str, base: Path) -> Path:
    text = _text(value, where)
    if not text:
        raise ConfigError(f"{where} no puede estar vacío")
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _uuid(value: Any, where: str) -> str:
    """UUID opcional (vacío = no configurado), guardado en minúsculas."""
    text = _text(value, where)
    if not text:
        return ""
    if not UUID_RE.match(text):
        raise ConfigError(f"{where} debe ser un UUID (8-4-4-4-12)")
    return text.lower()


def _parse_servers(raw: Any) -> tuple[ServerSpec, ...]:
    servers: list[ServerSpec] = []
    seen: set[str] = set()
    #: `cftools_server_api_id -> servers[i]`: dos servidores con el mismo UUID
    #: compartirían caché y escrituras en silencio (revisión de Neon, P2).
    seen_cftools: dict[str, str] = {}
    for index, item in enumerate(_entries(raw, "servers"), start=1):
        where = f"servers[{index}]"
        server_id = _text(item.get("id"), f"{where}.id")
        if not server_id:
            raise ConfigError(f"{where}.id está vacío")
        if server_id in seen:
            raise ConfigError(f"servers repite el id {server_id!r}")
        seen.add(server_id)
        name = _text(item.get("name"), f"{where}.name", server_id) or server_id
        map_name = _text(item.get("map"), f"{where}.map")
        # BRIEF v2.1: UUID del servidor en CFTools, opcional (sin él, ese
        # servidor no tiene nada de CFTools).
        cftools_id = _uuid(
            item.get("cftools_server_api_id"), f"{where}.cftools_server_api_id"
        )
        if cftools_id:
            twin = seen_cftools.get(cftools_id)
            if twin is not None:
                raise ConfigError(
                    f"{where}.cftools_server_api_id repite el de {twin}"
                )
            seen_cftools[cftools_id] = where
        servers.append(
            ServerSpec(
                id=server_id,
                name=name,
                map=map_name,
                cftools_server_api_id=cftools_id,
            )
        )
    if not servers:
        raise ConfigError("no hay [[servers]]: el central no tendría a quién servir")
    return tuple(servers)


def _parse_agents(raw: Any, server_ids: set[str]) -> tuple[AgentSpec, ...]:
    agents: list[AgentSpec] = []
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    for index, item in enumerate(_entries(raw, "agents"), start=1):
        where = f"agents[{index}]"
        agent_id = _text(item.get("id"), f"{where}.id")
        if not agent_id:
            raise ConfigError(f"{where}.id está vacío")
        if agent_id in seen_ids:
            raise ConfigError(f"agents repite el id {agent_id!r}")
        seen_ids.add(agent_id)

        token_hash = _text(item.get("token_sha256"), f"{where}.token_sha256")
        if not TOKEN_HASH_RE.match(token_hash):
            # El valor rechazado nunca se refleja: puede ser el token en claro
            # pegado por error (P1-5). Solo metadatos inocuos.
            raise ConfigError(
                f"{where}.token_sha256 debe ser sha256 en hex minúsculas "
                f"(64 caracteres); el valor recibido tiene longitud={len(token_hash)}"
            )
        if token_hash in seen_hashes:
            raise ConfigError(f"agents repite el token_sha256 de {agent_id!r}")
        seen_hashes.add(token_hash)

        servers = _text_list(item.get("servers"), f"{where}.servers")
        if not servers:
            raise ConfigError(f"{where}.servers está vacío: ese agente no posee ningún servidor")
        if len(set(servers)) != len(servers):
            raise ConfigError(f"{where}.servers repite un id")
        unknown = [server_id for server_id in servers if server_id not in server_ids]
        if unknown:
            raise ConfigError(
                f"{where}.servers nombra servidores desconocidos: {', '.join(unknown)}"
            )
        agents.append(AgentSpec(id=agent_id, token_sha256=token_hash, servers=servers))
    if not agents:
        raise ConfigError("no hay [[agents]]: nadie podría publicar fotos ni recibir órdenes")
    return tuple(agents)


def _check_ownership(servers: tuple[ServerSpec, ...], agents: tuple[AgentSpec, ...]) -> None:
    owners: dict[str, list[str]] = {item.id: [] for item in servers}
    for agent in agents:
        for server_id in agent.servers:
            owners[server_id].append(agent.id)
    problems: list[str] = []
    for server in servers:
        found = owners[server.id]
        if not found:
            problems.append(f"el servidor {server.id!r} no tiene agente")
        elif len(found) > 1:
            problems.append(
                f"el servidor {server.id!r} tiene {len(found)} agentes: {', '.join(found)}"
            )
    if problems:
        raise ConfigError("\n".join(problems))


def _int(value: Any, where: str, default: int, *, minimum: int, maximum: int) -> int:
    """Entero de una tabla, con rango cerrado (fail-closed)."""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where} debe ser un entero")
    if value < minimum or value > maximum:
        raise ConfigError(f"{where} fuera de rango [{minimum}, {maximum}]: {value}")
    return value


def _parse_nexobot(raw: Any, cfg: Config) -> NexoBotConfig:
    """`[central.nexobot]` (BRIEF v2.1 §4).

    El token **no** se lee aquí: solo el nombre de la variable de entorno que lo
    tendrá, así que ningún `ConfigError` puede contenerlo. Con `enabled = false`
    el resto de la tabla es opcional.
    """
    table = _table(raw, "[central.nexobot]")
    unknown = sorted(
        str(key)
        for key in table
        if key
        not in {
            "enabled",
            "url",
            "model",
            "token_env",
            "agent_file",
            "max_tool_rounds",
            "timeout_seconds",
            "context_messages",
        }
    )
    if unknown:
        # Solo los nombres: el valor de una clave pegada por error puede ser el token.
        raise ConfigError(
            "[central.nexobot] tiene claves desconocidas: "
            f"{', '.join(unknown)} (el token va en la variable de entorno `token_env`, "
            "nunca en panel.toml)"
        )
    enabled_raw = table.get("enabled", False)
    if enabled_raw is None:
        enabled_raw = False
    if not isinstance(enabled_raw, bool):
        raise ConfigError("central.nexobot.enabled debe ser true o false")

    url = _text(table.get("url"), "central.nexobot.url")
    model = _text(table.get("model"), "central.nexobot.model")
    token_env = (
        _text(table.get("token_env"), "central.nexobot.token_env", DEFAULT_NEXOBOT_TOKEN_ENV)
        or DEFAULT_NEXOBOT_TOKEN_ENV
    )

    problems: list[str] = []
    if enabled_raw:
        if not url:
            problems.append(
                "central.nexobot.url es obligatorio si está activado "
                "(endpoint OpenAI-compatible …/v1/chat/completions)"
            )
        else:
            parts = urlsplit(url)
            scheme = parts.scheme.lower()
            if scheme not in ("https", "http"):
                problems.append(
                    "central.nexobot.url debe ser http(s) "
                    f"(es {parts.scheme or 'sin esquema'!r})"
                )
            elif not parts.netloc or not parts.hostname:
                problems.append("central.nexobot.url no tiene host")
        if not model:
            problems.append("central.nexobot.model es obligatorio si está activado")

    agent_text = _text(
        table.get("agent_file"), "central.nexobot.agent_file", DEFAULT_NEXOBOT_AGENT_FILE
    ) or DEFAULT_NEXOBOT_AGENT_FILE
    agent_file = Path(agent_text).expanduser()
    if not agent_file.is_absolute():
        agent_file = Path(cfg.data_dir) / agent_file
    agent_file = Path(agent_file).resolve()

    try:
        max_rounds = _int(
            table.get("max_tool_rounds"),
            "central.nexobot.max_tool_rounds",
            DEFAULT_NEXOBOT_MAX_TOOL_ROUNDS,
            minimum=1,
            maximum=MAX_NEXOBOT_TOOL_ROUNDS,
        )
    except ConfigError as exc:
        problems.extend(str(exc).splitlines())
        max_rounds = DEFAULT_NEXOBOT_MAX_TOOL_ROUNDS
    try:
        context_messages = _int(
            table.get("context_messages"),
            "central.nexobot.context_messages",
            DEFAULT_NEXOBOT_CONTEXT_MESSAGES,
            minimum=1,
            maximum=MAX_NEXOBOT_CONTEXT_MESSAGES,
        )
    except ConfigError as exc:
        problems.extend(str(exc).splitlines())
        context_messages = DEFAULT_NEXOBOT_CONTEXT_MESSAGES

    timeout = DEFAULT_NEXOBOT_TIMEOUT_SECONDS
    if table.get("timeout_seconds") is not None:
        raw_timeout = table.get("timeout_seconds")
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            problems.append("central.nexobot.timeout_seconds debe ser un número")
        else:
            timeout = float(raw_timeout)
            if not math.isfinite(timeout) or not 0 < timeout <= MAX_NEXOBOT_TIMEOUT_SECONDS:
                problems.append(
                    f"central.nexobot.timeout_seconds debe estar en (0, "
                    f"{MAX_NEXOBOT_TIMEOUT_SECONDS:g}]: {timeout:g}"
                )

    if problems:
        raise ConfigError("\n".join(problems))

    return NexoBotConfig(
        enabled=enabled_raw,
        url=url,
        model=model,
        token_env=token_env,
        agent_file=agent_file,
        max_tool_rounds=max_rounds,
        timeout_seconds=timeout,
        context_messages=context_messages,
    )


def _parse_cftools(raw: Any) -> CftoolsConfig:
    """`[central.cftools]` (BRIEF v2.1 §2): claves cerradas y sin eco de valores.

    Las credenciales salen **solo** de las variables de entorno que nombran
    `application_id_env` y `secret_env`; el TOML nunca las contiene y ningún
    `ConfigError` puede filtrarlas (solo se nombran claves).
    """
    table = _table(raw, "[central.cftools]")
    unknown = sorted(
        str(key)
        for key in table
        if key not in {"enabled", "application_id_env", "secret_env", "banlist_id"}
    )
    if unknown:
        raise ConfigError(
            "[central.cftools] tiene claves desconocidas: "
            f"{', '.join(unknown)} (la `application_id` y el `secret` van en las variables de "
            "entorno que nombran `application_id_env` y `secret_env`, nunca en panel.toml)"
        )
    enabled_raw = table.get("enabled", False)
    if enabled_raw is None:
        enabled_raw = False
    if not isinstance(enabled_raw, bool):
        raise ConfigError("central.cftools.enabled debe ser true o false")
    application_id_env = (
        _text(
            table.get("application_id_env"),
            "central.cftools.application_id_env",
            DEFAULT_CFTOOLS_APPLICATION_ID_ENV,
        )
        or DEFAULT_CFTOOLS_APPLICATION_ID_ENV
    )
    secret_env = (
        _text(
            table.get("secret_env"),
            "central.cftools.secret_env",
            DEFAULT_CFTOOLS_SECRET_ENV,
        )
        or DEFAULT_CFTOOLS_SECRET_ENV
    )
    # `banlist_id` (BRIEF v2.1 §5): sin él no hay baneos por CFTools.
    banlist_id = _uuid(table.get("banlist_id"), "central.cftools.banlist_id")
    return CftoolsConfig(
        enabled=enabled_raw,
        application_id_env=application_id_env,
        secret_env=secret_env,
        banlist_id=banlist_id,
    )


def _parse_maps(raw: Any, base: Path) -> dict[str, Path]:
    table = _table(raw, "[central.maps]")
    maps: dict[str, Path] = {}
    for name, value in table.items():
        key = str(name).strip()
        if not key:
            raise ConfigError("[central.maps] tiene un nombre de mapa vacío")
        path = _resolve_image(value, f"central.maps.{key}", base)
        if not path.is_file():
            raise ConfigError(f"central.maps.{key} no existe o no es un fichero: {path}")
        maps[key] = path
    return maps


def load(cfg: Config) -> CentralSpec:
    """Parsea y valida `[central]`, `[[servers]]`, `[[agents]]` y `[central.maps]`.

    Lanza `ConfigError` con todos los problemas encontrados (fail-closed).
    """
    raw = cfg.raw if isinstance(cfg.raw, dict) else {}
    central = _table(raw.get("central"), "[central]")

    problems: list[str] = []
    agent_stale = _number(
        central.get("agent_stale_seconds"), "central.agent_stale_seconds", DEFAULT_AGENT_STALE_SECONDS
    )
    command_wait = _number(
        central.get("command_wait_seconds"), "central.command_wait_seconds", DEFAULT_COMMAND_WAIT_SECONDS
    )
    command_ttl = _number(
        central.get("command_ttl_seconds"), "central.command_ttl_seconds", DEFAULT_COMMAND_TTL_SECONDS
    )
    retention = _number(
        central.get("events_retention_days"),
        "central.events_retention_days",
        DEFAULT_EVENTS_RETENTION_DAYS,
    )
    for name, value in (
        ("agent_stale_seconds", agent_stale),
        ("command_wait_seconds", command_wait),
        ("command_ttl_seconds", command_ttl),
        ("events_retention_days", retention),
    ):
        if not math.isfinite(value) or not value > 0:
            problems.append(f"central.{name} debe ser > 0 (es {value})")
    if command_wait > COMMAND_WAIT_MAX:
        problems.append(
            f"central.command_wait_seconds no puede pasar de {COMMAND_WAIT_MAX:g} (es {command_wait:g})"
        )

    servers: tuple[ServerSpec, ...] = ()
    agents: tuple[AgentSpec, ...] = ()
    try:
        servers = _parse_servers(raw.get("servers"))
    except ConfigError as exc:
        problems.extend(str(exc).splitlines())
    try:
        agents = _parse_agents(raw.get("agents"), {item.id for item in servers})
        if servers:
            _check_ownership(servers, agents)
    except ConfigError as exc:
        problems.extend(str(exc).splitlines())

    base = Path(cfg.path).expanduser()
    base = base.resolve().parent if base.is_absolute() else (Path.cwd() / base).resolve().parent
    try:
        maps = _parse_maps(central.get("maps"), base)
    except ConfigError as exc:
        problems.extend(str(exc).splitlines())

    nexobot = NexoBotConfig()
    try:
        nexobot = _parse_nexobot(central.get("nexobot"), cfg)
    except ConfigError as exc:
        problems.extend(str(exc).splitlines())

    cftools = CftoolsConfig()
    try:
        cftools = _parse_cftools(central.get("cftools"))
    except ConfigError as exc:
        problems.extend(str(exc).splitlines())

    if problems:
        raise ConfigError("\n".join(problems))

    return CentralSpec(
        agent_stale_seconds=agent_stale,
        command_wait_seconds=command_wait,
        command_ttl_seconds=command_ttl,
        events_retention_days=retention,
        servers=servers,
        agents=agents,
        maps=maps,
        nexobot=nexobot,
        cftools=cftools,
    )
