"""Parser de `groups.json` v2 con verificación de integridad (SPEC §4.1).

Formato según `refs/LFPG_GroupsStorage.c`:
  envelope v2 {m_Version:2, m_ExpectedGroups, m_Digest:"adler32:<b>:<a>",
               m_PayloadBytes, m_PayloadParts[]}
  payload = concatenación de partes = JSON v1 {m_Version:1, m_Groups:[...]}

Integridad = longitud UTF-8 del payload + Adler-32 (orden b:a) + número de grupos.
Nunca se escribe en estos ficheros.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Config

FILE_VERSION = 2
MAX_BYTES = 100_000_000

#: Estados de la fuente (BRIEF §B). `absent` = SimpleGroup no está instalado:
#: no hay carpeta `SimpleGroup/` ni `groups.json`, así que no es una incidencia.
STATUS_OK = "ok"
STATUS_BACKUP = "backup"
STATUS_UNREADABLE = "unreadable"
STATUS_MISSING = "missing"
STATUS_ABSENT = "absent"

#: `error`/nota del estado `absent`.
ABSENT_ERROR = "SimpleGroup no está instalado"

#: Nombre provisional del mod hasta que el líder le pone uno al grupo, y ya no lo cambia.
TEMP_NAME = "#TEMP#"
#: Cómo se lee un grupo que sigue con el provisional.
NAMELESS = "Grupo sin nombre"


def visible_name(name: str) -> str:
    """El nombre de un grupo tal como se lee en una frase (`groupName` en `app.js`).

    Los datos llevan siempre el guardado: la interfaz traduce a partir de él y
    `confirm_name` se compara con él.
    """
    return NAMELESS if name.startswith(TEMP_NAME) else name


class IntegrityError(Exception):
    """El fichero no verifica: bytes, digest, versión o número de grupos."""


@dataclass
class Member:
    uid: str
    name: str
    join_timestamp_ms: int = 0  # ms desde el arranque del servidor, NO epoch


@dataclass
class Group:
    id: str
    name: str
    leader_uid: str
    members: list[Member] = field(default_factory=list)
    tier: int = 1
    deployed_count: int = 0
    garden_plot_count: int = 0
    flag_position: list[float] | None = None
    # V2c (SPEC-V2 §4, corrección 2026-12-10): segundos Unix UTC en que la
    # bandera desaparece si nadie la refresca. 0 = sin bandera o desconocido.
    # `flag_expires_at_set` distingue «el mod no manda el campo» (regla no
    # disponible) de «manda 0» (sin bandera).
    flag_expires_at: int = 0
    flag_expires_at_set: bool = False
    deployed_item_names: list[str] = field(default_factory=list)
    garden_item_names: list[str] = field(default_factory=list)

    def member(self, uid: str) -> Member | None:
        for member in self.members:
            if member.uid == uid:
                return member
        return None

    def role(self, uid: str) -> str:
        if uid and uid == self.leader_uid:
            return "leader"
        return "member" if self.member(uid) else ""


@dataclass
class GroupsState:
    status: str  # ok | backup | unreadable | missing | absent
    groups: list[Group] = field(default_factory=list)
    source: str = ""
    error: str = ""
    corrupt_marker: bool = False  # existe groups.json.corrupt junto al fichero

    @property
    def readable(self) -> bool:
        return self.status in (STATUS_OK, STATUS_BACKUP)

    @property
    def absent(self) -> bool:
        """SimpleGroup no está instalado en este servidor (BRIEF §B)."""
        return self.status == STATUS_ABSENT

    @property
    def red(self) -> bool:
        """Banner rojo / incidencia de la fuente de grupos.

        Con `absent` nunca es rojo (un servidor sin SimpleGroup es válido),
        **salvo** que el mod haya dejado su marcador de corrupción: entonces
        el mod está instalado y el fichero está roto (P1-R2-1).
        """
        if self.corrupt_marker:
            return True
        if self.status == STATUS_ABSENT:
            return False
        return self.status in (STATUS_UNREADABLE, STATUS_MISSING)


def adler32_digest(data: bytes) -> str:
    """Réplica de `LFPG_GroupsStorage.Digest`: "adler32:<b>:<a>"."""
    a = 1
    b = 0
    for octet in data:
        a = (a + octet) % 65521
        b = (b + a) % 65521
    return f"adler32:{b}:{a}"


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _flag_position(value: Any) -> list[float] | None:
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        return [_num(value[0]), _num(value[1]), _num(value[2])]
    if isinstance(value, dict) and {"x", "y", "z"} <= set(value):
        return [_num(value["x"]), _num(value["y"]), _num(value["z"])]
    return None


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value if isinstance(item, str)]


def _flag_expires_at(value: Any) -> int:
    """`m_FlagExpiresAt`: entero de segundos Unix UTC; cualquier otra cosa = 0."""
    if isinstance(value, bool):
        return 0
    try:
        stamp = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, stamp)


def _build_group(raw: Any) -> Group:
    if not isinstance(raw, dict):
        raise IntegrityError("elemento de m_Groups no es un objeto")
    members_raw = raw.get("m_Members") or []
    if not isinstance(members_raw, list):
        raise IntegrityError("m_Members no es una lista")
    members = []
    for item in members_raw:
        if not isinstance(item, dict):
            raise IntegrityError("miembro no es un objeto")
        members.append(
            Member(
                uid=str(item.get("m_PlayerUID", "")),
                name=str(item.get("m_PlayerName", "")),
                join_timestamp_ms=int(item.get("m_JoinTimestamp", 0) or 0),
            )
        )
    return Group(
        id=str(raw.get("m_GroupID", "")),
        name=str(raw.get("m_GroupName", "")),
        leader_uid=str(raw.get("m_LeaderUID", "")),
        members=members,
        tier=int(raw.get("m_Tier", 1) or 1),
        deployed_count=int(raw.get("m_DeployedCount", 0) or 0),
        garden_plot_count=int(raw.get("m_GardenPlotCount", 0) or 0),
        flag_position=_flag_position(raw.get("m_FlagPosition")),
        flag_expires_at=_flag_expires_at(raw.get("m_FlagExpiresAt")),
        flag_expires_at_set=raw.get("m_FlagExpiresAt") is not None,
        deployed_item_names=_str_list(raw.get("m_DeployedItemNames")),
        garden_item_names=_str_list(raw.get("m_GardenItemNames")),
    )


def parse_groups_bytes(raw: bytes) -> list[Group]:
    """Valida el envelope y devuelve los grupos. Lanza IntegrityError si no verifica."""
    if len(raw) == 0:
        raise IntegrityError("fichero vacío")
    if len(raw) >= MAX_BYTES:
        raise IntegrityError("fichero fuera del límite del mod")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise IntegrityError(f"no es UTF-8: {exc}") from exc
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IntegrityError(f"JSON inválido: {exc}") from exc
    if not isinstance(doc, dict):
        raise IntegrityError("la raíz no es un objeto JSON")

    version = doc.get("m_Version")
    if version == 1:
        payload_doc = _require_payload(doc)
        return _groups_from_doc(payload_doc, expected=None)

    if version != FILE_VERSION:
        raise IntegrityError(f"versión de fichero no soportada: {version!r}")

    expected = doc.get("m_ExpectedGroups")
    if not isinstance(expected, int) or expected < 0:
        raise IntegrityError("m_ExpectedGroups inválido")

    parts = doc.get("m_PayloadParts")
    if not isinstance(parts, list) or not parts:
        raise IntegrityError("m_PayloadParts vacío o inválido")
    for part in parts:
        if not isinstance(part, str) or part == "":
            raise IntegrityError("parte de payload vacía o no textual")

    payload = "".join(parts)
    payload_bytes = payload.encode("utf-8")
    declared_bytes = doc.get("m_PayloadBytes")
    if not isinstance(declared_bytes, int):
        raise IntegrityError("m_PayloadBytes ausente")
    if declared_bytes != len(payload_bytes):
        raise IntegrityError(
            f"m_PayloadBytes {declared_bytes} != bytes UTF-8 reales {len(payload_bytes)}"
        )
    digest = doc.get("m_Digest")
    calculated = adler32_digest(payload_bytes)
    if digest != calculated:
        raise IntegrityError(f"digest no coincide: fichero {digest!r}, calculado {calculated!r}")

    try:
        payload_doc = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise IntegrityError(f"payload no es JSON: {exc}") from exc
    return _groups_from_doc(payload_doc, expected=expected)


def _require_payload(doc: dict[str, Any]) -> dict[str, Any]:
    if doc.get("m_Version") != 1:
        raise IntegrityError("payload sin m_Version=1")
    if "m_Groups" not in doc:
        raise IntegrityError("falta m_Groups")
    return doc


def _groups_from_doc(doc: dict[str, Any], expected: int | None) -> list[Group]:
    payload_doc = _require_payload(doc)
    groups_raw = payload_doc.get("m_Groups")
    if not isinstance(groups_raw, list):
        raise IntegrityError("m_Groups no es una lista")
    if expected is not None and len(groups_raw) != expected:
        raise IntegrityError(f"m_ExpectedGroups={expected} pero hay {len(groups_raw)} grupos")
    return [_build_group(item) for item in groups_raw]


def _read_bytes_with_retry(path: Path, attempts: int = 3, delay: float = 0.05) -> bytes:
    """Lee un fichero que puede estar a medio escribir; reintenta estable."""
    last: bytes = b""
    for attempt in range(attempts):
        try:
            before = path.stat()
            data = path.read_bytes()
            after = path.stat()
        except OSError:
            raise
        last = data
        stable = before.st_size == after.st_size == len(data) and before.st_mtime_ns == after.st_mtime_ns
        if stable or attempt == attempts - 1:
            return data
        time.sleep(delay)
    return last


def load_groups_file(path: str | Path) -> list[Group]:
    """Lee y valida un fichero concreto (sin fallback). Lanza IntegrityError."""
    path = Path(path)
    try:
        raw = _read_bytes_with_retry(path)
    except OSError as exc:
        raise IntegrityError(f"no se puede leer {path}: {exc}") from exc
    return parse_groups_bytes(raw)


def _mod_traces(base: Path) -> bool:
    """¿Hay algún rastro de SimpleGroup bajo `profile_dir`? (P1-R2-1)

    Se miran el layout anidado (`SimpleGroup/`) y el plano, con los mismos
    ficheros que lee el panel en esa disposición (`config.py:_mod_file` y
    `events.events_dir`). Sin ninguno de ellos el mod no está instalado.
    """
    nested = base / "SimpleGroup"
    if nested.is_dir():
        return True
    for directory in (nested, base):
        if (directory / "events").is_dir():
            return True
        for name in (
            "groups.json",
            "groups.json.bak",
            "groups.json.corrupt",
            "config.json",
            "vehicles.json",
        ):
            if (directory / name).exists():
                return True
    return False


def read_server_groups(cfg: Config) -> GroupsState:
    """Usa exclusivamente el mundo de players.db si hay un storage configurado."""
    directory = cfg.world_data_dir
    if directory is None:
        return read_groups(cfg.dayz.profile_dir)
    if (directory / "migration.pending").exists():
        return GroupsState(status=STATUS_UNREADABLE, error="Migración de SimpleGroup incompleta")
    return _read_directory(directory, directory.parent)


def read_groups(profile_dir: str | Path | None) -> GroupsState:
    """Estado completo para la UI: principal, `.bak`, ilegible o no instalado.

    `absent` (BRIEF §B) es «SimpleGroup no está activo»: bajo `profile_dir` no
    existe ni la carpeta `SimpleGroup/` ni ningún fichero o carpeta del mod,
    o no hay `profile_dir`. No es un fallo: no abre incidencia ni pinta en
    rojo. `missing` sigue siendo el caso serio: el mod está instalado (hay
    `SimpleGroup/` o alguno de sus artefactos) pero falta `groups.json`.
    """
    if profile_dir is None:
        return GroupsState(status=STATUS_ABSENT, error=ABSENT_ERROR)
    base = Path(profile_dir)
    nested = base / "SimpleGroup"
    nested_installed = nested.is_dir()
    directory = nested if nested_installed else base
    return _read_directory(directory, base)


def _read_directory(directory: Path, base: Path) -> GroupsState:
    path = directory / "groups.json"
    corrupt_marker = (directory / "groups.json.corrupt").exists()

    if not path.exists():
        # Mismo orden que BackupPathsNewestFirst del servidor.
        backups = [directory / "groups.json.bak", directory / "groups.json.bak2"]
        try:
            if (directory / "groups.json.bakslot").read_bytes().strip() == b"2":
                backups.reverse()
        except OSError:
            pass
        for backup in backups:
            if not backup.exists():
                continue
            try:
                groups = load_groups_file(backup)
            except IntegrityError:
                continue
            return GroupsState(
                status=STATUS_BACKUP,
                groups=groups,
                source=str(backup),
                error=f"groups.json ausente; usando {backup.name}",
                corrupt_marker=corrupt_marker,
            )
        if not _mod_traces(base):
            # Sin carpeta del mod y sin ningún artefacto: no está instalado.
            return GroupsState(
                status=STATUS_ABSENT, error=ABSENT_ERROR, corrupt_marker=corrupt_marker
            )
        return GroupsState(
            status=STATUS_MISSING,
            error=f"no existe {path}",
            corrupt_marker=corrupt_marker,
        )

    try:
        groups = load_groups_file(path)
        return GroupsState(status=STATUS_OK, groups=groups, source=str(path), corrupt_marker=corrupt_marker)
    except IntegrityError as exc:
        error = str(exc)

    backup = path.with_name("groups.json.bak")
    if backup.exists():
        try:
            groups = load_groups_file(backup)
        except IntegrityError as backup_error:
            return GroupsState(
                status=STATUS_UNREADABLE,
                error=f"{error}; groups.json.bak tampoco verifica: {backup_error}",
                corrupt_marker=corrupt_marker,
            )
        return GroupsState(
            status=STATUS_BACKUP,
            groups=groups,
            source=str(backup),
            error=f"groups.json ilegible ({error}); usando groups.json.bak",
            corrupt_marker=corrupt_marker,
        )

    return GroupsState(status=STATUS_UNREADABLE, error=error, corrupt_marker=corrupt_marker)
