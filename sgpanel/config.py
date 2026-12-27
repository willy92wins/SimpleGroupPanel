"""Carga y validación de `panel.toml` (SPEC §2).

Fail-closed: si `auth.password_hash` está vacío o falta `dayz.profile_dir`,
`Config.validate()` lanza `ConfigError` y el proceso no arranca.
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import loottiers

try:  # Python >= 3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]


RESET_MODES = ("delete", "pending", "alive0", "update", "queued")
# V3 §2: dos modos de acceso. «password» es la rama de compatibilidad V2.
AUTH_MODES = ("steam", "password")
# V3 §2: «proxy» = Caddy termina TLS y el panel escucha en loopback; «self» = V2.
TLS_MODES = ("proxy", "self")
CONFLICT_SCOPES = ("privileged", "all")
# V3 §2 y §3: Steam64 sintáctico (sin la parte de cuenta individual de Steam).
# `\A…\Z` y no `^…$`: `$` acepta un `\n` final (`…%0A`), que colaba un Steam64
# con salto de línea por todas las rutas (revisión de Neon, P1 #4).
STEAM64_RE = re.compile(r"\A7656119[0-9]{10}\Z")


#: Papeles del panel 2.0 (SPEC-F1).
ROLES = ("standalone", "agent", "central")

#: Nada de esto forma parte de una carpeta de mod en `[dayz] mods`.
MOD_FORBIDDEN_CHARS = (";", "~", "\x00", "\r", "\n")


def _mod_segments(text: str) -> list[str]:
    return [part for part in re.split(r"[\\/]+", text) if part]


def mod_entry_problem(entry: Any, server_dir: str | Path | None) -> str | None:
    """Motivo por el que `[dayz] mods` rechaza esta entrada, o `None` si vale.

    Fail-closed (revisión de Neon, P1 #6). Una entrada es una carpeta de mod:
    relativa a `dayz.server_dir` o una ruta absoluta local. Se rechazan las
    entradas vacías, `;`, `~`, los caracteres de control, los segmentos `.`/`..`,
    las rutas UNC o de dispositivo (`\\\\host\\share`, `//host/share`) y todo lo
    que al resolverlo se salga de `server_dir` (incluidos `/Windows`, `\\Windows`
    y `D:foo`, que `Path.is_absolute()` no considera absolutos en Windows).

    Se usa desde `Config.validate()` y desde el agente (`resolve_mods`): una
    `Config` construida sin `validate()` tampoco se cuela por el otro lado.
    """
    text = str(entry).strip() if isinstance(entry, str) else ""
    if not text:
        return "entrada vacía"
    for bad in MOD_FORBIDDEN_CHARS:
        if bad in text:
            return f"no se admite {bad!r}"
    if text.startswith(("\\\\", "//")):
        return "no se admiten rutas UNC"
    if any(segment in (".", "..") for segment in _mod_segments(text)):
        return "no se admiten segmentos «.» ni «..»"
    path = Path(text)
    # En Windows una ruta UNC acaba en `drive`, no en `root`.
    if path.drive.startswith(("\\\\", "//")):
        return "no se admiten rutas UNC"
    if path.is_absolute():
        if path.drive and not path.root:
            return "ruta absoluta sin raíz"
        return None
    # Relativa: con unidad (`D:foo`) o con raíz (`/Windows`, `\Windows`) se
    # descartaría `server_dir` al unirla, así que no es una carpeta de mod.
    if path.drive or path.root:
        return "ruta relativa con unidad o raíz"
    if server_dir is None or str(server_dir).strip() == "":
        return "una ruta relativa exige dayz.server_dir"
    root = Path(server_dir)
    try:
        resolved_root = root.resolve()
        resolved = (root / path).resolve()
    except (OSError, RuntimeError):
        return "ruta no resoluble"
    if resolved == resolved_root:
        return "apunta a dayz.server_dir, no a un mod"
    if not resolved.is_relative_to(resolved_root):
        return "se sale de dayz.server_dir"
    return None


def resolve_mod_entry(entry: Any, server_dir: str | Path | None) -> Path | None:
    """Carpeta del mod ya unida a `server_dir`, o `None` si no es segura."""
    if mod_entry_problem(entry, server_dir) is not None:
        return None
    path = Path(str(entry).strip())
    if path.is_absolute():
        return path
    if server_dir is None:
        return None
    return Path(server_dir) / path


class ConfigError(Exception):
    """Configuración ausente, mal formada o insegura para arrancar."""


@dataclass
class ServerConfig:
    bind: str = "0.0.0.0"
    port: int = 8443
    data_dir: Path = Path("data")
    # V3 §2: obligatoria con `mode = "steam"`; base de `openid.return_to`/`realm`.
    public_url: str = ""
    # V3 §2/§11: solo de estos peers se cree `X-Forwarded-For`.
    trusted_proxies: tuple[str, ...] = ("127.0.0.1/32", "::1/128")
    # V3 §2: «proxy» (Caddy termina TLS) | «self» (V2, certificado propio).
    tls: str = "self"


# V3 §5: la sesión web dura 30 días por defecto, sin actividad y en total, para
# no tener que volver a entrar cada día. `panel.toml` puede acortarla.
DEFAULT_IDLE_MINUTES = 30 * 24 * 60
DEFAULT_ABSOLUTE_HOURS = 30 * 24


@dataclass
class AuthConfig:
    password_hash: str = ""
    max_failures: int = 5
    lockout_minutes: int = 15
    session_hours: int = 12
    # V3 §2: «steam» (V3) | «password» (V2, compatibilidad).
    mode: str = "password"
    # V3 §2/§4: dueños irrevocables. Vacío por defecto: en V2 no hay dueños.
    owner_steam64: tuple[str, ...] = ()
    # V3 §5: vencimiento de sesión por inactividad y en absoluto.
    idle_minutes: int = DEFAULT_IDLE_MINUTES
    absolute_hours: int = DEFAULT_ABSOLUTE_HOURS
    # V3 §12: permite `python -m sgpanel emergency-link`.
    emergency_link: bool = False


@dataclass
class RateLimitConfig:
    """V3 §11: límites por IP (y por Steam64, que aplica la capa web)."""

    per_ip_per_minute: int = 120
    login_per_ip_per_minute: int = 10


@dataclass
class ConflictConfig:
    """V3 §10: alerta «conectado al panel y jugando»."""

    # «privileged» = cuentas con algún permiso; «all» = todos.
    scope: str = "privileged"
    include_owner: bool = True
    grace_seconds: int = 60
    # >0 activa el aviso menor «salió del panel y entró al juego».
    recent_logout_minutes: int = 0


@dataclass
class AuditConfig:
    """V3 §6: retención de la auditoría (purga diaria)."""

    retention_days: int = 180


#: Tabla por defecto de `[storage.categories]` (BRIEF H7): patrones con `*`,
#: primera coincidencia gana y lo que no casa va a «Otros» (implícito).
DEFAULT_STORAGE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Bidones": ("Barrel_*",),
    "Cajas": ("WoodenCrate", "*Crate*"),
    "Cofres": ("SeaChest", "*Chest*"),
}
STORAGE_OTHERS = "Otros"


@dataclass
class StorageConfig:
    """Agrupación de classnames del recuento de almacenes de SimpleGroup."""

    categories: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(DEFAULT_STORAGE_CATEGORIES)
    )


@dataclass
class DayzConfig:
    profile_dir: Path | None = None
    players_db: Path | None = None
    # BRIEF v2.1 §1: carpeta del servidor DayZ, raíz de las órdenes `fs_*` del agente.
    server_dir: Path | None = None
    adm_glob: str = "*.ADM"
    # V2b §8.3: `types.xml` de la misión (ruta o glob) para el buscador de clases.
    types_xml: Path | None = None
    # BRIEF h4-admtime: zona en la que DayZ escribe la hora del `.ADM`.
    # "local" = la máquina del panel (que es la del servidor: lee sus ficheros);
    # o un nombre IANA ("Europe/Madrid") vía `zoneinfo`.
    adm_timezone: str = "local"
    # B3 §3 (PLAN §2): lista de mods de reserva cuando no se puede leer la línea
    # de comandos del `DayZServer_x64.exe`. Rutas relativas a `server_dir` o
    # absolutas; **nunca** se recorren todos los `@*`.
    mods: tuple[str, ...] = ()


@dataclass
class RconConfig:
    host: str = "127.0.0.1"
    port: int = 2306
    password: str = ""
    # No está en la spec: margen de espera por paquete UDP. Configurable para tests.
    timeout: float = 2.5


@dataclass
class ResetConfig:
    # Verificado en DayZ: "delete" es el modo por defecto (ver actions.reset_character).
    mode: str = "delete"


@dataclass
class IncidentsConfig:
    """Umbrales de las reglas de la bandeja de incidencias (SPEC-V2 §4)."""

    build_blocked_per_day: int = 20
    # Soltar en sitio prohibido pasa jugando normal (el cliente no lo impide): umbral aparte.
    drop_blocked_per_day: int = 60
    flag_expiry_hours: float = 24.0
    # Alerta «máximo de jugadores por grupo» (0 apaga la regla).
    group_online_max: int = 4
    group_online_minutes: float = 5.0
    # Sondeo del motor de reglas (lifespan). Configurable para tests.
    interval_seconds: float = 30.0


@dataclass
class MapConfig:
    # §2 V1.6: tamaño del mundo en metros (Chernarus = 15360).
    world_size: int = 15360
    #: `True` si el `panel.toml` fija `[map] world_size`: entonces manda la
    #: config. Si no, se toma el del mundo del latido (BRIEF §3).
    world_size_set: bool = False
    # Imagen del mapa (PNG/JPG/WebP) que cubre el mundo entero; None = solo rejilla.
    image: Path | None = None
    loot_tiers: loottiers.LootTiers | None = None


@dataclass
class Config:
    path: Path = Path("panel.toml")
    server: ServerConfig = field(default_factory=ServerConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    dayz: DayzConfig = field(default_factory=DayzConfig)
    rcon: RconConfig = field(default_factory=RconConfig)
    reset: ResetConfig = field(default_factory=ResetConfig)
    map: MapConfig = field(default_factory=MapConfig)
    incidents: IncidentsConfig = field(default_factory=IncidentsConfig)
    ratelimit: RateLimitConfig = field(default_factory=RateLimitConfig)
    conflict: ConflictConfig = field(default_factory=ConflictConfig)
    audit: AuditConfig = field(default_factory=AuditConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    #: Panel 2.0 (SPEC-F1): standalone | agent | central. `standalone` es el panel 1.x.
    role: str = "standalone"
    #: Documento TOML completo: `[agent]`, `[central]`, `[[servers]]` y `[[agents]]` los
    #: parsean y validan sus propios paquetes (`sgpanel.agent`, `sgpanel.central`).
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def auth_mode(self) -> str:
        """Modo de acceso normalizado (`steam` | `password`)."""
        return (self.auth.mode or "").strip().lower()

    # -- rutas derivadas -------------------------------------------------
    @property
    def data_dir(self) -> Path:
        return self.server.data_dir

    @property
    def db_path(self) -> Path:
        return self.data_dir / "panel.db"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def world_data_dir(self) -> Path | None:
        """El guardado se decide por la ruta configurada, incluso antes de crear los ficheros.

        Los despliegues antiguos sin players.db en storage_N conservan su perfil.
        """
        db = self.dayz.players_db
        if db is not None and Path(db).parent.name.lower().startswith("storage_"):
            return Path(db).parent / "SimpleGroup"
        return None

    @property
    def groups_path(self) -> Path:
        directory = self.world_data_dir
        if directory is not None:
            return directory / "groups.json"
        return self._mod_file("groups.json")

    @property
    def vehicles_path(self) -> Path:
        directory = self.world_data_dir
        if directory is not None:
            return directory / "vehicles.json"
        return self._mod_file("vehicles.json")

    @property
    def mod_config_path(self) -> Path:
        return self._mod_file("config.json")

    def _mod_file(self, name: str) -> Path:
        """Ruta de un fichero de datos del mod.

        Layout real del mod: `<profile_dir>/SimpleGroup/<name>`. Si ese fichero
        no existe se acepta `<profile_dir>/<name>` (fixtures y despliegues planos).
        """
        if self.dayz.profile_dir is None:
            raise ConfigError("dayz.profile_dir no está configurado")
        nested = Path(self.dayz.profile_dir) / "SimpleGroup" / name
        if nested.exists():
            return nested
        return Path(self.dayz.profile_dir) / name

    # -- preparación -----------------------------------------------------
    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    def validate(self, *, effective_bind: str | None = None) -> None:
        """Fail-closed (SPEC-V2 §2 + SPEC-V3 §2).

        `effective_bind` permite comprobar el bind realmente usado cuando
        `__main__.py` aplica `--host` después de cargar el fichero; sin él se
        valida `server.bind`.
        """
        problems: list[str] = []
        mode = self.auth_mode
        is_agent = self.role == "agent"
        if self.role not in ROLES:
            problems.append(f"role.mode debe ser uno de {', '.join(ROLES)} (es {self.role!r})")

        if mode not in AUTH_MODES:
            problems.append(
                f'auth.mode inválido: {self.auth.mode!r} (usa uno de {", ".join(AUTH_MODES)})'
            )

        password_hash = (self.auth.password_hash or "").strip()
        if mode == "password" and not is_agent:
            # Rama V2, sin cambios: el panel no arranca sin contraseña. El
            # agente 2.0 no tiene interfaz ni usuarios: no hay contraseña que
            # exigir (`docs/AGENT-PROTOCOL.md` §Agent behaviour).
            if not password_hash:
                problems.append(
                    "auth.password_hash está vacío: genera uno con "
                    "`python -m sgpanel set-password` (nunca se sirve sin auth)"
                )
            elif not password_hash.startswith("$argon2"):
                problems.append(
                    "auth.password_hash no parece un hash argon2 (debe empezar por $argon2)"
                )

        if self.role == "central":
            pass  # el central no lee ficheros de DayZ (SPEC-F1)
        elif self.dayz.profile_dir is None or str(self.dayz.profile_dir).strip() == "":
            problems.append("falta dayz.profile_dir (carpeta -profiles= del servidor)")
        elif not Path(self.dayz.profile_dir).is_dir():
            problems.append(f"dayz.profile_dir no es un directorio: {self.dayz.profile_dir}")

        # BRIEF v2.1 §1: si está puesta, la raíz de las órdenes `fs_*` tiene que existir.
        if self.dayz.server_dir is not None and str(self.dayz.server_dir).strip() != "":
            if not Path(self.dayz.server_dir).is_dir():
                problems.append(
                    f"dayz.server_dir no es un directorio: {self.dayz.server_dir}"
                )

        # B3 §3: `[dayz] mods` es una lista de carpetas de mod, no una línea de
        # comandos. Fail-closed: una entrada vacía, con `;`, con `~`, con `..`,
        # una ruta UNC o una que se salga de `server_dir` no arranca el proceso
        # (revisión de Neon, P1 #6).
        for entry in self.dayz.mods:
            problem = mod_entry_problem(entry, self.dayz.server_dir)
            if problem is not None:
                problems.append(
                    f"dayz.mods tiene una entrada inválida: {entry!r} ({problem})"
                )

        # BRIEF h4-admtime: la hora del ADM se lee en esta zona.
        adm_timezone = (self.dayz.adm_timezone or "").strip() or "local"
        if adm_timezone.lower() != "local":
            try:
                ZoneInfo(adm_timezone)
            except (ZoneInfoNotFoundError, ValueError):
                problems.append(
                    f"dayz.adm_timezone desconocida: {self.dayz.adm_timezone!r} "
                    '(usa "local" o un nombre IANA como "Europe/Madrid"; en Windows '
                    "los nombres IANA necesitan el paquete tzdata)"
                )

        if not (0 < int(self.server.port) < 65536):
            problems.append(f"server.port fuera de rango: {self.server.port}")

        # -- V3 §2: bind efectivo y TLS ---------------------------------------
        tls = (self.server.tls or "").strip().lower()
        if tls not in TLS_MODES:
            problems.append(
                f'server.tls inválido: {self.server.tls!r} (usa uno de {", ".join(TLS_MODES)})'
            )

        bind = (effective_bind if effective_bind is not None else self.server.bind) or ""
        bind = bind.strip()
        if not bind:
            problems.append("server.bind está vacío: indica una dirección (p. ej. 127.0.0.1)")
        elif tls == "proxy" and not _is_loopback(bind):
            problems.append(
                f'server.tls = "proxy" exige server.bind en loopback (efectivo {bind!r}): '
                "Caddy termina TLS y el panel no debe ser alcanzable directamente"
            )
        if is_agent and bind and not _is_loopback(bind):
            problems.append(
                f'role.mode = "agent" exige server.bind en loopback (efectivo {bind!r}): '
                "el agente no escucha en la red, solo sirve /healthz en loopback"
            )

        public_url = (self.server.public_url or "").strip()
        if public_url:
            problem = _public_url_problem(public_url)
            if problem:
                problems.append(f"server.public_url {problem}: {public_url!r}")
        elif mode == "steam" and not is_agent:
            # El agente no sirve login ni interfaz: no necesita URL pública.
            problems.append(
                'auth.mode = "steam" exige server.public_url '
                '(p. ej. "https://panel.example.duckdns.org")'
            )

        for entry in self.server.trusted_proxies:
            if not _is_ip_or_cidr(entry):
                problems.append(
                    f"server.trusted_proxies tiene una entrada que no es IP/CIDR: {entry!r}"
                )

        # -- V3 §2: dueños (solo en modo steam, §4 dueños irrevocables) -------
        if mode == "steam":
            owners = [o.strip() for o in self.auth.owner_steam64 if o.strip()]
            if not owners:
                problems.append(
                    'auth.mode = "steam" exige al menos un auth.owner_steam64 '
                    "(Steam64 de los dueños irrevocables)"
                )
            invalid = [o for o in owners if not STEAM64_RE.fullmatch(o)]
            if invalid:
                problems.append(
                    "auth.owner_steam64 contiene Steam64 no válidos "
                    f"(17 cifras, \\A7656119[0-9]{{10}}\\Z): {', '.join(invalid)}"
                )

        if self.auth.max_failures < 1:
            problems.append("auth.max_failures debe ser >= 1")
        if self.auth.lockout_minutes < 1:
            problems.append("auth.lockout_minutes debe ser >= 1")
        if self.auth.session_hours < 1:
            problems.append("auth.session_hours debe ser >= 1")
        if self.auth.idle_minutes < 1:
            problems.append("auth.idle_minutes debe ser >= 1")
        if self.auth.absolute_hours < 1:
            problems.append("auth.absolute_hours debe ser >= 1")

        if self.reset.mode not in RESET_MODES:
            problems.append(
                f"reset.mode inválido: {self.reset.mode!r} (usa uno de {', '.join(RESET_MODES)})"
            )

        if self.map.world_size <= 0:
            problems.append(f"map.world_size debe ser > 0: {self.map.world_size}")
        if self.map.image is not None and not Path(self.map.image).is_file():
            problems.append(f"map.image no existe o no es un fichero: {self.map.image}")

        if self.incidents.drop_blocked_per_day < 1:
            problems.append(
                f"incidents.drop_blocked_per_day debe ser >= 1: {self.incidents.drop_blocked_per_day}"
            )
        if self.incidents.build_blocked_per_day < 1:
            problems.append(
                f"incidents.build_blocked_per_day debe ser >= 1: {self.incidents.build_blocked_per_day}"
            )
        if not self.incidents.flag_expiry_hours > 0:
            problems.append(
                f"incidents.flag_expiry_hours debe ser > 0: {self.incidents.flag_expiry_hours}"
            )
        if not self.incidents.interval_seconds > 0:
            problems.append(
                f"incidents.interval_seconds debe ser > 0: {self.incidents.interval_seconds}"
            )
        if self.incidents.group_online_max < 0:
            problems.append(
                f"incidents.group_online_max debe ser >= 0: {self.incidents.group_online_max}"
            )
        if not self.incidents.group_online_minutes > 0:
            problems.append(
                "incidents.group_online_minutes debe ser > 0: "
                f"{self.incidents.group_online_minutes}"
            )

        # -- V3 §2: secciones nuevas ------------------------------------------
        if self.ratelimit.per_ip_per_minute < 1:
            problems.append(
                f"ratelimit.per_ip_per_minute debe ser >= 1: {self.ratelimit.per_ip_per_minute}"
            )
        if self.ratelimit.login_per_ip_per_minute < 1:
            problems.append(
                "ratelimit.login_per_ip_per_minute debe ser >= 1: "
                f"{self.ratelimit.login_per_ip_per_minute}"
            )

        if self.conflict.scope not in CONFLICT_SCOPES:
            problems.append(
                f"conflict.scope inválido: {self.conflict.scope!r} "
                f"(usa uno de {', '.join(CONFLICT_SCOPES)})"
            )
        if self.conflict.grace_seconds < 0:
            problems.append(
                f"conflict.grace_seconds debe ser >= 0: {self.conflict.grace_seconds}"
            )
        if self.conflict.recent_logout_minutes < 0:
            problems.append(
                "conflict.recent_logout_minutes debe ser >= 0: "
                f"{self.conflict.recent_logout_minutes}"
            )

        if self.audit.retention_days < 1:
            problems.append(f"audit.retention_days debe ser >= 1: {self.audit.retention_days}")

        # -- H7: agrupación del recuento de almacenes ------------------------
        for name, patterns in self.storage.categories.items():
            if not isinstance(name, str) or not name.strip():
                problems.append("storage.categories tiene una categoría sin nombre")
                continue
            if name.strip().lower() == STORAGE_OTHERS.lower():
                problems.append(
                    f"storage.categories no puede declarar «{STORAGE_OTHERS}»: "
                    "es el cajón de lo que no casa con ninguna categoría"
                )
            if (
                not isinstance(patterns, (list, tuple))
                or not patterns
                or any(not isinstance(p, str) or not p.strip() for p in patterns)
            ):
                problems.append(
                    f"storage.categories.{name.strip()} debe ser una lista de "
                    "patrones (*) no vacíos"
                )

        if problems:
            raise ConfigError("\n".join(problems))


def _section(doc: dict[str, Any], name: str) -> dict[str, Any]:
    table = doc.get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(f"[{name}] debe ser una tabla TOML")
    return table


def _as_str(value: Any, where: str, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ConfigError(f"{where} debe ser texto")
    return value


def _as_int(value: Any, where: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where} debe ser un entero")
    return value


def _as_float(value: Any, where: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where} debe ser un número")
    return float(value)


def _as_bool(value: Any, where: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConfigError(f"{where} debe ser true o false")
    return value


def _as_str_list(value: Any, where: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Lista TOML de textos → tupla sin espacios y sin elementos vacíos."""
    if value is None:
        return default
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{where} debe ser una lista de textos")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ConfigError(f"{where} debe ser una lista de textos (hay un {type(item).__name__})")
        item = item.strip()
        if item:
            out.append(item)
    return tuple(out)


def _as_category_table(value: Any, where: str) -> dict[str, tuple[str, ...]]:
    """`[storage.categories]`: nombre → lista de patrones con `*`.

    Ausente = tabla por defecto. Presente y mal formada = `ConfigError` (el
    panel no arranca): una tabla a medias agruparía el recuento en silencio.
    """
    if value is None:
        return dict(DEFAULT_STORAGE_CATEGORIES)
    if not isinstance(value, dict):
        raise ConfigError(f"{where} debe ser una tabla TOML (nombre = [\"patrón\", ...])")

    out: dict[str, tuple[str, ...]] = {}
    for raw_name, raw_patterns in value.items():
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            raise ConfigError(f"{where} tiene una categoría con el nombre vacío")
        if name.lower() == STORAGE_OTHERS.lower():
            raise ConfigError(
                f"{where} no puede declarar «{STORAGE_OTHERS}»: "
                "es el cajón de lo que no casa con ninguna categoría"
            )
        if name in out:
            raise ConfigError(f"{where} repite la categoría {name!r}")
        if not isinstance(raw_patterns, (list, tuple)) or not raw_patterns:
            raise ConfigError(
                f"{where}.{name} debe ser una lista de patrones con al menos uno"
            )
        patterns: list[str] = []
        for item in raw_patterns:
            if not isinstance(item, str):
                raise ConfigError(
                    f"{where}.{name} debe ser una lista de textos "
                    f"(hay un {type(item).__name__})"
                )
            pattern = item.strip()
            if not pattern:
                raise ConfigError(f"{where}.{name} tiene un patrón vacío")
            patterns.append(pattern)
        out[name] = tuple(patterns)
    return out


def _is_loopback(bind: str) -> bool:
    """`127.0.0.0/8`, `::1` y `localhost` cuentan como loopback."""
    value = (bind or "").strip()
    if value.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _is_ip_or_cidr(entry: str) -> bool:
    try:
        ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return False
    return True


def _public_url_problem(url: str) -> str | None:
    """Describe por qué `url` no sirve como `[server] public_url` (o None)."""
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        scheme = parts.scheme or "sin esquema"
        return f'debe ser una URL https:// (es {scheme})'
    if not parts.netloc:
        return "no tiene host"
    if parts.query or parts.fragment:
        return "no debe llevar query ni fragmento"
    return None


def _resolve(value: Any, where: str, base: Path, default: str | None = None) -> Path | None:
    raw = _as_str(value, where, default if default is not None else "")
    if raw.strip() == "":
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def load_loot_tiers(value: Any, where: str, base: Path) -> loottiers.LootTiers | None:
    manifest = _resolve(value, where, base)
    if manifest is None:
        return None
    try:
        return loottiers.load(manifest)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{where}: {manifest}: {exc}") from exc


def load_config(path: str | Path, env: dict[str, str] | None = None) -> Config:
    """Carga `panel.toml`. No valida (ver `Config.validate`)."""
    env_map: Mapping[str, str] = os.environ if env is None else env
    cfg_path = Path(path).expanduser()
    if not cfg_path.is_file():
        raise ConfigError(f"no existe el fichero de configuración: {cfg_path}")
    try:
        # Hasta Windows Server 2019, el Bloc de notas pone una marca al principio de lo que guarda en UTF-8.
        text = cfg_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError(f"no se puede leer {cfg_path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{cfg_path} no está en UTF-8: guárdalo otra vez eligiendo esa codificación") from exc
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"TOML inválido en {cfg_path}: {exc}") from exc

    base = cfg_path.resolve().parent
    server = _section(doc, "server")
    auth = _section(doc, "auth")
    dayz = _section(doc, "dayz")
    rcon = _section(doc, "rcon")
    reset = _section(doc, "reset")
    map_section = _section(doc, "map")
    incidents = _section(doc, "incidents")
    ratelimit = _section(doc, "ratelimit")
    conflict = _section(doc, "conflict")
    audit = _section(doc, "audit")
    storage = _section(doc, "storage")

    # §2: el modo se lee antes que `[server]` porque cambia sus valores por
    # defecto. `password` reproduce V2 tal cual (0.0.0.0, TLS propio); `steam`
    # asume Caddy delante (loopback, TLS en el proxy). El agente 2.0 no escucha
    # en la red: su bind por defecto también es loopback (SPEC-F1).
    mode = (_as_str(auth.get("mode"), "auth.mode", "password") or "password").strip().lower()
    role = (
        (_as_str(_section(doc, "role").get("mode"), "role.mode", "standalone") or "standalone")
        .strip()
        .lower()
    )
    default_bind = "127.0.0.1" if mode == "steam" or role == "agent" else "0.0.0.0"
    default_tls = "proxy" if mode == "steam" else "self"

    cfg = Config(path=cfg_path)
    cfg.raw = doc
    cfg.role = role
    cfg.server = ServerConfig(
        bind=_as_str(server.get("bind"), "server.bind", default_bind).strip(),
        port=_as_int(server.get("port"), "server.port", 8443),
        data_dir=_resolve(server.get("data_dir"), "server.data_dir", base, "data") or (base / "data"),
        public_url=_as_str(server.get("public_url"), "server.public_url", "").strip().rstrip("/"),
        trusted_proxies=_as_str_list(
            server.get("trusted_proxies"),
            "server.trusted_proxies",
            ("127.0.0.1/32", "::1/128"),
        ),
        tls=(_as_str(server.get("tls"), "server.tls", default_tls) or default_tls).strip().lower(),
    )
    cfg.auth = AuthConfig(
        password_hash=_as_str(auth.get("password_hash"), "auth.password_hash", "").strip(),
        max_failures=_as_int(auth.get("max_failures"), "auth.max_failures", 5),
        lockout_minutes=_as_int(auth.get("lockout_minutes"), "auth.lockout_minutes", 15),
        session_hours=_as_int(auth.get("session_hours"), "auth.session_hours", 12),
        mode=mode,
        owner_steam64=_as_str_list(auth.get("owner_steam64"), "auth.owner_steam64", ()),
        idle_minutes=_as_int(
            auth.get("idle_minutes"), "auth.idle_minutes", DEFAULT_IDLE_MINUTES
        ),
        absolute_hours=_as_int(
            auth.get("absolute_hours"), "auth.absolute_hours", DEFAULT_ABSOLUTE_HOURS
        ),
        emergency_link=_as_bool(auth.get("emergency_link"), "auth.emergency_link", False),
    )
    cfg.dayz = DayzConfig(
        profile_dir=_resolve(dayz.get("profile_dir"), "dayz.profile_dir", base),
        players_db=_resolve(dayz.get("players_db"), "dayz.players_db", base),
        server_dir=_resolve(dayz.get("server_dir"), "dayz.server_dir", base),
        adm_glob=_as_str(dayz.get("adm_glob"), "dayz.adm_glob", "*.ADM") or "*.ADM",
        types_xml=_resolve(dayz.get("types_xml"), "dayz.types_xml", base),
        adm_timezone=_as_str(dayz.get("adm_timezone"), "dayz.adm_timezone", "local").strip()
        or "local",
        mods=_as_str_list(dayz.get("mods"), "dayz.mods", ()),
    )
    cfg.rcon = RconConfig(
        host=_as_str(rcon.get("host"), "rcon.host", "127.0.0.1"),
        port=_as_int(rcon.get("port"), "rcon.port", 2306),
        password=_as_str(rcon.get("password"), "rcon.password", ""),
        timeout=float(rcon.get("timeout", 2.5) or 2.5),
    )
    cfg.reset = ResetConfig(mode=(_as_str(reset.get("mode"), "reset.mode", "delete") or "delete").strip().lower())
    cfg.map = MapConfig(
        world_size=_as_int(map_section.get("world_size"), "map.world_size", 15360),
        world_size_set=map_section.get("world_size") is not None,
        image=_resolve(map_section.get("image"), "map.image", base),
        loot_tiers=load_loot_tiers(map_section.get("loot_tiers"), "map.loot_tiers", base),
    )
    cfg.incidents = IncidentsConfig(
        build_blocked_per_day=_as_int(
            incidents.get("build_blocked_per_day"), "incidents.build_blocked_per_day", 20
        ),
        drop_blocked_per_day=_as_int(
            incidents.get("drop_blocked_per_day"), "incidents.drop_blocked_per_day", 60
        ),
        flag_expiry_hours=_as_float(
            incidents.get("flag_expiry_hours"), "incidents.flag_expiry_hours", 24.0
        ),
        group_online_max=_as_int(
            incidents.get("group_online_max"), "incidents.group_online_max", 4
        ),
        group_online_minutes=_as_float(
            incidents.get("group_online_minutes"), "incidents.group_online_minutes", 5.0
        ),
        interval_seconds=_as_float(
            incidents.get("interval_seconds"), "incidents.interval_seconds", 30.0
        ),
    )
    cfg.ratelimit = RateLimitConfig(
        per_ip_per_minute=_as_int(
            ratelimit.get("per_ip_per_minute"), "ratelimit.per_ip_per_minute", 120
        ),
        login_per_ip_per_minute=_as_int(
            ratelimit.get("login_per_ip_per_minute"), "ratelimit.login_per_ip_per_minute", 10
        ),
    )
    cfg.conflict = ConflictConfig(
        scope=(_as_str(conflict.get("scope"), "conflict.scope", "privileged") or "privileged")
        .strip()
        .lower(),
        include_owner=_as_bool(conflict.get("include_owner"), "conflict.include_owner", True),
        grace_seconds=_as_int(conflict.get("grace_seconds"), "conflict.grace_seconds", 60),
        recent_logout_minutes=_as_int(
            conflict.get("recent_logout_minutes"), "conflict.recent_logout_minutes", 0
        ),
    )
    cfg.audit = AuditConfig(
        retention_days=_as_int(audit.get("retention_days"), "audit.retention_days", 180)
    )
    cfg.storage = StorageConfig(
        categories=_as_category_table(
            storage.get("categories"), "storage.categories"
        )
    )

    # El env gana sobre el fichero (SPEC §2).
    env_password = env_map.get("SGPANEL_RCON_PASSWORD")
    if env_password:
        cfg.rcon.password = env_password

    return cfg
