"""Carga y validación de `panel.toml` (SPEC §2).

Fail-closed: si `auth.password_hash` está vacío o falta `dayz.profile_dir`,
`Config.validate()` lanza `ConfigError` y el proceso no arranca.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

try:  # Python >= 3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]


RESET_MODES = ("delete", "pending", "alive0", "update", "queued")


class ConfigError(Exception):
    """Configuración ausente, mal formada o insegura para arrancar."""


@dataclass
class ServerConfig:
    bind: str = "0.0.0.0"
    port: int = 8443
    data_dir: Path = Path("data")


@dataclass
class AuthConfig:
    password_hash: str = ""
    max_failures: int = 5
    lockout_minutes: int = 15
    session_hours: int = 12


@dataclass
class DayzConfig:
    profile_dir: Path | None = None
    players_db: Path | None = None
    adm_glob: str = "*.ADM"
    # V2b §8.3: `types.xml` de la misión (ruta o glob) para el buscador de clases.
    types_xml: Path | None = None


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
    # Sondeo del motor de reglas (lifespan). Configurable para tests.
    interval_seconds: float = 30.0


@dataclass
class MapConfig:
    # §2 V1.6: tamaño del mundo en metros (Chernarus = 15360).
    world_size: int = 15360
    # Imagen del mapa (PNG/JPG/WebP) que cubre el mundo entero; None = solo rejilla.
    image: Path | None = None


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
    def groups_path(self) -> Path:
        return self._mod_file("groups.json")

    @property
    def vehicles_path(self) -> Path:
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

    def validate(self) -> None:
        problems: list[str] = []

        password_hash = (self.auth.password_hash or "").strip()
        if not password_hash:
            problems.append(
                "auth.password_hash está vacío: genera uno con "
                "`python -m sgpanel set-password` (nunca se sirve sin auth)"
            )
        elif not password_hash.startswith("$argon2"):
            problems.append("auth.password_hash no parece un hash argon2 (debe empezar por $argon2)")

        if self.dayz.profile_dir is None or str(self.dayz.profile_dir).strip() == "":
            problems.append("falta dayz.profile_dir (carpeta -profiles= del servidor)")
        elif not Path(self.dayz.profile_dir).is_dir():
            problems.append(f"dayz.profile_dir no es un directorio: {self.dayz.profile_dir}")

        if not (0 < int(self.server.port) < 65536):
            problems.append(f"server.port fuera de rango: {self.server.port}")

        if self.auth.max_failures < 1:
            problems.append("auth.max_failures debe ser >= 1")
        if self.auth.lockout_minutes < 1:
            problems.append("auth.lockout_minutes debe ser >= 1")
        if self.auth.session_hours < 1:
            problems.append("auth.session_hours debe ser >= 1")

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


def _resolve(value: Any, where: str, base: Path, default: str | None = None) -> Path | None:
    raw = _as_str(value, where, default if default is not None else "")
    if raw.strip() == "":
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def load_config(path: str | Path, env: dict[str, str] | None = None) -> Config:
    """Carga `panel.toml`. No valida (ver `Config.validate`)."""
    env_map: Mapping[str, str] = os.environ if env is None else env
    cfg_path = Path(path).expanduser()
    if not cfg_path.is_file():
        raise ConfigError(f"no existe el fichero de configuración: {cfg_path}")
    try:
        text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"no se puede leer {cfg_path}: {exc}") from exc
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

    cfg = Config(path=cfg_path)
    cfg.server = ServerConfig(
        bind=_as_str(server.get("bind"), "server.bind", "0.0.0.0"),
        port=_as_int(server.get("port"), "server.port", 8443),
        data_dir=_resolve(server.get("data_dir"), "server.data_dir", base, "data") or (base / "data"),
    )
    cfg.auth = AuthConfig(
        password_hash=_as_str(auth.get("password_hash"), "auth.password_hash", "").strip(),
        max_failures=_as_int(auth.get("max_failures"), "auth.max_failures", 5),
        lockout_minutes=_as_int(auth.get("lockout_minutes"), "auth.lockout_minutes", 15),
        session_hours=_as_int(auth.get("session_hours"), "auth.session_hours", 12),
    )
    cfg.dayz = DayzConfig(
        profile_dir=_resolve(dayz.get("profile_dir"), "dayz.profile_dir", base),
        players_db=_resolve(dayz.get("players_db"), "dayz.players_db", base),
        adm_glob=_as_str(dayz.get("adm_glob"), "dayz.adm_glob", "*.ADM") or "*.ADM",
        types_xml=_resolve(dayz.get("types_xml"), "dayz.types_xml", base),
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
        image=_resolve(map_section.get("image"), "map.image", base),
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
        interval_seconds=_as_float(
            incidents.get("interval_seconds"), "incidents.interval_seconds", 30.0
        ),
    )

    # El env gana sobre el fichero (SPEC §2).
    env_password = env_map.get("SGPANEL_RCON_PASSWORD")
    if env_password:
        cfg.rcon.password = env_password

    return cfg
