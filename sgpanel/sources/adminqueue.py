"""Canal de órdenes de admin panel -> mod (V1.5, contrato en `docs/ADMIN-QUEUE.md`).

El panel solo escribe `inbox/<id>.json` y lee/borra `outbox/<id>.json`; el mod
es el único que escribe `outbox/` y `status.json`. Rutas, bajo
`<profile_dir>/SimpleGroup/admin/` (o plano si el despliegue no usa el
subdirectorio `SimpleGroup`, igual que hace `Config._mod_file`):

    inbox/<id>.json    panel escribe, mod procesa, panel cancela
    outbox/<id>.json   mod escribe, panel lee y borra
    status.json        latido del mod (m_Version, m_PollSeconds)

Todo aquí es fail-closed: cualquier duda (fichero ausente, corrupto, versión
desconocida, latido viejo) deja el canal como NO vivo y el panel no encola.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
import uuid
from pathlib import Path
from typing import Any

CONTRACT_VERSION = 1
STATUS_VERSION = 1
STATUS_VERSION_V2 = 2

ACTIONS = ("remove_member", "dissolve_group")

#: Canal del inventario en la V2.1: el mod StorageLogger escribe su foto y su
#: canal de admin en `$profile:StorageLogger/admin/`, con el mismo formato y las
#: mismas acciones que SimpleGroup. El panel local enruta el inventario al canal
#: que anuncia la acción (StorageLogger primero) y los grupos siempre al de
#: SimpleGroup.
MOD_STORAGELOGGER = "storagelogger"
MOD_SIMPLEGROUP = "simplegroup"
#: Carpeta del mod StorageLogger dentro del perfil (`$profile:StorageLogger`).
STORAGELOGGER_FOLDER = "StorageLogger"
#: Canales de admin con carpeta propia, en orden de prioridad del inventario.
CHANNEL_MODS = (MOD_STORAGELOGGER, MOD_SIMPLEGROUP)

# Contrato v2 (docs/SPEC-V2.md §1): el mod v2 acepta órdenes v1 y v2 y anuncia
# en `status.json` lo que sabe hacer. V2a: `inventory_snapshot`; V2b: edición
# (`inventory_remove`, `inventory_add`) y cancelación de una pendiente.
SNAPSHOT_ACTION = "inventory_snapshot"
REMOVE_ACTION = "inventory_remove"
ADD_ACTION = "inventory_add"
CANCEL_ACTION = "inventory_cancel"
V2_ACTIONS = (
    "remove_member",
    "dissolve_group",
    "inventory_snapshot",
    "inventory_remove",
    "inventory_add",
    "inventory_cancel",
)
ENQUEUE_ACTIONS = ACTIONS + (SNAPSHOT_ACTION, REMOVE_ACTION, ADD_ACTION, CANCEL_ACTION)
# Acciones v2 cuyo jugador va en `m_PlayerUid` y el grupo vacío.
PLAYER_ONLY_ACTIONS = (SNAPSHOT_ACTION, REMOVE_ACTION, ADD_ACTION, CANCEL_ACTION)

# Contrato v2: `outbox/<id>.json` de más de 256 KB se trata como fallo.
MAX_RESULT_BYTES = 256 * 1024
# `m_Args` es un objeto pequeño de parámetros, no un blob.
MAX_ARGS_BYTES = 16 * 1024
# `status.json` es un latido de cuatro claves: se lee con tope (sospecha 1 de
# la revisión de Neon) para que un fichero gigante no agote la memoria.
MAX_STATUS_BYTES = 64 * 1024
# §`m_AdminQueuePollSeconds`: el mod lo deja en [2, 60]; el panel no acepta más.
POLL_SECONDS_MIN = 1
POLL_SECONDS_MAX = 60

# §1.5: resultado NO final. La orden espera en `pending/<steam64>/`.
QUEUED_RESULT = "queued"

# `<32 hex>` minúscula: lo que el mod acepta en el nombre del fichero.
# Todos estos patrones van con `\A…\Z`: `$` aceptaría un `\n` final (P1 #4).
ID_PATTERN = re.compile(r"\A[0-9a-f]{32}\Z")
GROUP_ID_PATTERN = re.compile(r"\A[A-Za-z0-9_\-]{1,64}\Z")
# m_PlayerUID del mod tal cual está en groups.json: identity.GetPlainId(), el Steam64.
PLAYER_UID_PATTERN = re.compile(r"\A7656119[0-9]{10}\Z")
ACTOR_MAX = 64

DEFAULT_POLL_SECONDS = 5


class AdminQueueError(ValueError):
    """Orden inválida o canal no disponible: nunca se escribe nada."""


# -- rutas -----------------------------------------------------------------


def admin_dir(profile_dir: str | Path | None) -> Path:
    """`<profile_dir>/SimpleGroup/admin`, o `<profile_dir>/admin` en despliegues planos.

    Mismo criterio que `Config._mod_file`: manda el layout real del mod
    (`SimpleGroup/`); si esa carpeta no existe se usa la raíz del perfil.
    """
    if profile_dir is None or str(profile_dir).strip() == "":
        raise AdminQueueError("dayz.profile_dir no configurado")
    profile = Path(profile_dir)
    nested = profile / "SimpleGroup"
    base = nested if nested.is_dir() else profile
    return base / "admin"


def base_dir(profile_dir: str | Path | None, base: str | Path | None = None) -> Path:
    """Carpeta `admin/` del canal: la explícita de otro mod o la de `admin_dir`.

    El agente puede tener dos canales en el mismo perfil (StorageLogger y
    SimpleGroup); `base` dice cuál. Las rutas salen del perfil local, nunca del
    central.
    """
    if base is not None:
        return Path(base)
    return admin_dir(profile_dir)


def channel_base(profile_dir: str | Path | None, mod: str | None = None) -> Path | None:
    """Carpeta `admin/` del canal `mod`, exista o no; None sin `profile_dir`.

    `storagelogger` es `$profile:StorageLogger/admin`; cualquier otro valor
    —incluidas las órdenes antiguas, que no guardaban canal— es SimpleGroup
    (`admin_dir`). No comprueba que la carpeta exista: las lecturas del canal ya
    son fail-closed (`channel_status`, `read_result`).
    """
    name = str("" if mod is None else mod)
    if name == MOD_STORAGELOGGER:
        if profile_dir is None or str(profile_dir).strip() == "":
            return None
        return Path(profile_dir) / STORAGELOGGER_FOLDER / "admin"
    try:
        return admin_dir(profile_dir)
    except AdminQueueError:
        return None


def channel_bases(profile_dir: str | Path | None) -> list[tuple[str, Path]]:
    """`(mod, carpeta admin)` de los canales del perfil que existen en disco."""
    found: list[tuple[str, Path]] = []
    for mod in CHANNEL_MODS:
        base = channel_base(profile_dir, mod)
        if base is not None and base.is_dir():
            found.append((mod, base))
    return found


def inbox_dir(profile_dir: str | Path | None, base: str | Path | None = None) -> Path:
    return base_dir(profile_dir, base) / "inbox"


def outbox_dir(profile_dir: str | Path | None, base: str | Path | None = None) -> Path:
    return base_dir(profile_dir, base) / "outbox"


def pending_dir(profile_dir: str | Path | None, base: str | Path | None = None) -> Path:
    """`admin/pending/<steam64>/<id>.json`: cola del mod (§1.5). El panel solo lee."""
    return base_dir(profile_dir, base) / "pending"


def status_path(profile_dir: str | Path | None, base: str | Path | None = None) -> Path:
    return base_dir(profile_dir, base) / "status.json"


def _is_reparse(info: os.stat_result) -> bool:
    """¿El `lstat` es de un enlace simbólico, junction o punto de reanálisis?"""
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attributes & reparse)


def confined_path(base: str | Path | None, *parts: str) -> Path | None:
    """`base/parts…` si sigue dentro de la carpeta del mod, o None.

    La foto y el canal no se leen a través de un junction o symlink que salga
    de la carpeta del mod (revisión de Neon, P1 #7). Se resuelve cada tramo
    —la propia `admin/` incluida— y el destino tiene que quedar dentro de la
    carpeta del mod (`base.parent`: `StorageLogger/`, `SimpleGroup/`). Un
    enlace, aunque apunte dentro, tampoco se sigue. Nunca lanza.
    """
    if base is None:
        return None
    try:
        root = Path(base).parent.resolve(strict=True)
        base = Path(base)
        if _is_reparse(os.lstat(base)):
            return None
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    current = base
    for part in parts:
        if not isinstance(part, str) or part in ("", ".", "..") or "/" in part or "\\" in part:
            return None
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return None
        if _is_reparse(info):
            return None
        try:
            real = current.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if real != root and root not in real.parents:
            return None
    return current


# -- validación ------------------------------------------------------------


def valid_id(value: Any) -> bool:
    """True si `value` es un id de orden bien formado (`uuid4().hex`)."""
    return bool(ID_PATTERN.match(str("" if value is None else value)))


def _check_id(order_id: Any) -> str:
    text = "" if order_id is None else str(order_id)
    if not ID_PATTERN.match(text):
        raise AdminQueueError(f"id de orden inválido: {text!r}")
    return text


def _check_group_id(group_id: Any) -> str:
    text = "" if group_id is None else str(group_id)
    if not GROUP_ID_PATTERN.match(text):
        raise AdminQueueError(f"group_id inválido: {text!r}")
    return text


def _check_player_uid(value: Any, action: str) -> str:
    text = "" if value is None else str(value)
    if action == "dissolve_group":
        if text:
            raise AdminQueueError("dissolve_group no lleva m_PlayerUid")
        return ""
    if not PLAYER_UID_PATTERN.match(text):
        raise AdminQueueError(f"player_uid inválido (se espera el Steam64 de groups.json, 17 cifras): {text!r}")
    return text


def _check_actor(actor: Any) -> str:
    return str("" if actor is None else actor).replace("\x00", "")[:ACTOR_MAX]


def _check_args(args: Any, action: str) -> dict[str, Any]:
    """`m_Args` es un objeto JSON pequeño; las órdenes v1 no lo llevan."""
    if action in ACTIONS:
        if args is not None:
            raise AdminQueueError("las órdenes v1 no llevan m_Args")
        return {}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise AdminQueueError(f"m_Args debe ser un objeto JSON, no {type(args).__name__}")
    if any(not isinstance(key, str) for key in args):
        raise AdminQueueError("m_Args solo admite claves de texto")
    try:
        encoded = json.dumps(args, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise AdminQueueError(f"m_Args no se puede serializar: {exc}") from exc
    if len(encoded) > MAX_ARGS_BYTES:
        raise AdminQueueError(f"m_Args demasiado grande ({len(encoded)} bytes, límite {MAX_ARGS_BYTES})")
    return args


def _validate(action: Any, group_id: Any, player_uid: Any, args: Any = None) -> tuple[str, str, str, dict[str, Any]]:
    name = "" if action is None else str(action)
    if name not in ENQUEUE_ACTIONS:
        raise AdminQueueError(f"acción no soportada: {name!r} (usa {', '.join(ENQUEUE_ACTIONS)})")
    if name in PLAYER_ONLY_ACTIONS:
        # El jugador va en m_PlayerUid (Steam64) y el grupo queda vacío.
        if str("" if group_id is None else group_id) != "":
            raise AdminQueueError(f"{name} no lleva m_GroupId")
        return name, "", _check_player_uid(player_uid, name), _check_args(args, name)
    return name, _check_group_id(group_id), _check_player_uid(player_uid, name), _check_args(args, name)


# -- latido ----------------------------------------------------------------


def channel_status(
    profile_dir: str | Path | None,
    now: float | None = None,
    *,
    base: str | Path | None = None,
) -> dict[str, Any]:
    """Estado del canal según `status.json` (contrato §`status.json`, v1 y v2).

    Vivo = el fichero existe, parsea, `m_Version` es 1 o 2 y su mtime tiene como
    mucho `3 * m_PollSeconds + 5` segundos. En v1 las acciones son las dos de
    siempre; en v2 el mod anuncia `m_Actions` y es obligatorio. `base` elige la
    carpeta `admin/` de otro mod (StorageLogger) en vez de la de SimpleGroup.
    La lectura va acotada (`MAX_STATUS_BYTES`), el sondeo aceptado es el del
    mod ([1, 60]) y un junction que salga de la carpeta del mod no se sigue.
    Nunca lanza y el motivo nunca lleva rutas locales.
    """
    stamp = time.time() if now is None else float(now)
    status: dict[str, Any] = {
        "alive": False,
        "reason": "",
        "poll_seconds": None,
        "age_seconds": None,
        "version": None,
        "actions": [],
    }
    try:
        path = status_path(profile_dir, base)
    except AdminQueueError as exc:
        status["reason"] = str(exc)
        return status

    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        if path.parent.is_dir():
            status["reason"] = (
                "el mod no escribe status.json: activa m_AdminQueueEnabled en config.json del mod"
            )
        else:
            status["reason"] = (
                "no existe la carpeta admin del mod: activa m_AdminQueueEnabled en config.json del mod"
            )
        return status
    except OSError as exc:
        # Sin rutas locales en el motivo (P2 3): viaja al detalle del 409.
        status["reason"] = f"no se puede leer status.json: {exc.__class__.__name__}"
        return status

    target = confined_path(path.parent, path.name)
    if target is None:
        status["reason"] = "el canal de admin sale de la carpeta del mod (enlace o junction)"
        return status

    try:
        with target.open("rb") as handle:
            raw = handle.read(MAX_STATUS_BYTES + 1)
    except OSError as exc:
        status["reason"] = f"no se puede leer status.json: {exc.__class__.__name__}"
        return status
    if len(raw) > MAX_STATUS_BYTES:
        status["reason"] = f"status.json demasiado grande (más de {MAX_STATUS_BYTES} bytes)"
        return status

    age = max(0.0, stamp - mtime)
    status["age_seconds"] = round(age, 3)

    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        # JSONDecodeError es ValueError; RecursionError, un JSON muy anidado;
        # ValueError, un entero de más de 4300 dígitos (P1 #5).
        status["reason"] = f"status.json ilegible: {type(exc).__name__}"
        return status
    if not isinstance(doc, dict):
        status["reason"] = "status.json no es un objeto JSON"
        return status

    version = doc.get("m_Version")
    if isinstance(version, bool) or not isinstance(version, int) or version not in (STATUS_VERSION, STATUS_VERSION_V2):
        status["reason"] = (
            f"status.json con m_Version {version!r}: se espera {STATUS_VERSION} o {STATUS_VERSION_V2} "
            "(actualiza panel y mod juntos)"
        )
        return status

    if version == STATUS_VERSION:
        actions = list(ACTIONS)
    else:
        raw_actions = doc.get("m_Actions")
        if (
            not isinstance(raw_actions, list)
            or not raw_actions
            or any(not isinstance(item, str) or not item for item in raw_actions)
        ):
            status["reason"] = (
                "status.json con m_Version 2 sin m_Actions válido (lista de acciones): actualiza el mod"
            )
            return status
        actions = list(dict.fromkeys(raw_actions))

    status["version"] = version
    status["actions"] = actions

    poll = doc.get("m_PollSeconds")
    if (
        isinstance(poll, bool)
        or not isinstance(poll, int)
        or not (POLL_SECONDS_MIN <= poll <= POLL_SECONDS_MAX)
    ):
        status["reason"] = (
            f"status.json con m_PollSeconds inválido: {poll!r} "
            f"(se espera un entero entre {POLL_SECONDS_MIN} y {POLL_SECONDS_MAX})"
        )
        return status
    status["poll_seconds"] = poll

    limit = 3 * poll + 5
    if age > limit:
        status["reason"] = (
            f"sin latido del mod desde hace {age:.0f} s (límite {limit} s con sondeo cada {poll} s): "
            "el servidor está parado o el canal desactivado"
        )
        return status

    status["alive"] = True
    if version == STATUS_VERSION_V2:
        status["reason"] = f"canal v2 activo: el mod sondea cada {poll} s y anuncia {len(actions)} acciones"
    else:
        status["reason"] = f"canal activo: el mod sondea cada {poll} s"
    return status


def supports(status: dict[str, Any] | None, action: str) -> bool:
    """True si el canal está vivo y el mod anuncia `action` en `m_Actions`."""
    if not status or status.get("alive") is not True:
        return False
    actions = status.get("actions")
    return isinstance(actions, list) and action in actions


def result_wait_seconds(poll_seconds: int | None) -> float:
    """Plazo de espera de resultado: `3 * m_PollSeconds + 10` (contrato §Plazos).

    El sondeo se acota a `[POLL_SECONDS_MIN, POLL_SECONDS_MAX]`: un
    `m_PollSeconds` disparatado no puede congelar el bucle del agente durante
    horas (P1 #5; el máximo son 190 s y `channel_status` ya lo rechaza).
    """
    poll = poll_seconds if isinstance(poll_seconds, int) and not isinstance(poll_seconds, bool) else None
    if poll is None or poll <= 0:
        poll = DEFAULT_POLL_SECONDS
    poll = max(POLL_SECONDS_MIN, min(poll, POLL_SECONDS_MAX))
    return 3 * poll + 10


# -- escritura / lectura ---------------------------------------------------


def enqueue(
    profile_dir: str | Path | None,
    action: str,
    group_id: str,
    player_uid: str,
    actor: str,
    args: dict[str, Any] | None = None,
    *,
    base: str | Path | None = None,
) -> str:
    """Valida y escribe `inbox/<id>.json` de forma atómica. Devuelve el id.

    Las acciones v1 escriben el mismo JSON de siempre (sin `m_Args`, con
    `m_Version: 1`); `inventory_snapshot` escribe `m_Version: 2` y `m_Args`.
    `base` elige la carpeta `admin/` de otro mod (StorageLogger).
    """
    name, group, uid, parsed_args = _validate(action, group_id, player_uid, args)
    actor_text = _check_actor(actor)

    order_id = uuid.uuid4().hex
    is_v2 = name not in ACTIONS
    doc: dict[str, Any] = {
        "m_Version": 2 if is_v2 else CONTRACT_VERSION,
        "m_Id": order_id,
        "m_Action": name,
        "m_GroupId": group,
        "m_PlayerUid": uid,
        "m_Actor": actor_text,
    }
    if is_v2:
        doc["m_Args"] = parsed_args
    payload = json.dumps(doc, ensure_ascii=False).encode("utf-8")

    directory = inbox_dir(profile_dir, base)
    directory.mkdir(parents=True, exist_ok=True)  # el mod crearía también outbox/ al activarse
    target = directory / f"{order_id}.json"
    temporary = directory / f"{order_id}.tmp"
    try:
        temporary.write_bytes(payload)
        os.replace(temporary, target)
    except OSError as exc:
        try:
            temporary.unlink()
        except OSError:
            pass
        # El mensaje viaja al 409 del central: sin la ruta local (P2 3).
        reason = exc.strerror or exc.__class__.__name__
        raise AdminQueueError(f"no se pudo encolar la orden: {reason}") from exc
    return order_id


def read_result(
    profile_dir: str | Path | None,
    order_id: str,
    *,
    base: str | Path | None = None,
) -> dict[str, Any] | None:
    """`outbox/<id>.json` parseado y con `m_Id` correcto, o None (aún no hay).

    Devuelve el documento entero, incluido `m_Data` cuando el mod lo escribe.
    Un fichero de más de 256 KB (contrato v2) se rechaza como `failed` sin
    cargarlo en memoria, para que el panel no se coma un blob desmedido. La
    lectura va acotada (`read(MAX_RESULT_BYTES + 1)`) y nunca sigue un enlace
    que salga de la carpeta del mod (P1 #5, #7).
    """
    try:
        admin = base_dir(profile_dir, base)
        name = f"{_check_id(order_id)}.json"
    except AdminQueueError:
        return None
    # Se confina desde `admin/`: así también se rechaza un junction en la
    # propia `admin/` (revisión de Neon, ronda 2, P1 #1).
    target = confined_path(admin, "outbox", name)
    if target is None:
        return None
    try:
        with target.open("rb") as handle:
            raw = handle.read(MAX_RESULT_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_RESULT_BYTES:
        return {
            "m_Id": order_id,
            "m_Result": "failed",
            "m_Detail": "snapshot too large",
        }
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        # JSONDecodeError es ValueError; el anidamiento da RecursionError.
        return None
    if not isinstance(doc, dict):
        return None
    if doc.get("m_Id") != order_id:
        return None
    if not isinstance(doc.get("m_Result"), str) or not doc.get("m_Result"):
        return None
    return doc


def cancel(profile_dir: str | Path | None, order_id: str, *, base: str | Path | None = None) -> bool:
    """Borra `inbox/<id>.json`. True si lo borró (la orden no se aplicó).

    `base` elige la carpeta `admin/` del canal de la orden. Se confina desde
    `admin/` como el resto de lecturas: un junction en `inbox/` no se sigue.
    """
    try:
        admin = base_dir(profile_dir, base)
        name = f"{_check_id(order_id)}.json"
    except AdminQueueError:
        return False
    target = confined_path(admin, "inbox", name)
    if target is None:
        return False
    try:
        target.unlink()
    except OSError:
        return False
    return True


def consume_result(
    profile_dir: str | Path | None,
    order_id: str,
    *,
    base: str | Path | None = None,
) -> bool:
    """Borra `outbox/<id>.json` una vez registrado el resultado."""
    try:
        admin = base_dir(profile_dir, base)
        name = f"{_check_id(order_id)}.json"
    except AdminQueueError:
        return False
    target = confined_path(admin, "outbox", name)
    if target is None:
        return False
    try:
        target.unlink()
    except OSError:
        return False
    return True


def prune_outbox(profile_dir: str | Path | None, max_age_days: float = 7, now: float | None = None) -> int:
    """Borra los `outbox/*.json` con más de `max_age_days` días (mtime). Devuelve cuántos.

    Limpia el `outbox` de **los dos canales** del perfil (StorageLogger y
    SimpleGroup). No borra los que digan `m_Result = "queued"`: esa orden sigue
    esperando al jugador (§1.5) y su outbox es el único sitio donde llegará el
    resultado final.
    """
    stamp = time.time() if now is None else float(now)
    removed = 0
    for _mod, admin in channel_bases(profile_dir):
        removed += _prune_outbox_base(admin, max_age_days, stamp)
    return removed


def _prune_outbox_base(admin: Path, max_age_days: float, stamp: float) -> int:
    """Borra los `outbox/*.json` viejos de un canal (`admin/` ya resuelto)."""
    # Ni `admin/` ni `outbox/` pueden ser un enlace que salga del mod: si lo
    # son, no se borra nada (revisión de Neon, ronda 2, P1 #1).
    directory = confined_path(admin, "outbox")
    if directory is None:
        return 0
    with_age_limit = stamp - float(max_age_days) * 86400
    removed = 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.name.endswith(".json"):
            continue
        target = confined_path(admin, "outbox", entry.name)
        if target is None or not target.is_file():
            continue
        try:
            if target.stat().st_mtime >= with_age_limit:
                continue
            if _is_queued_result(admin, entry.name):
                continue
            target.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def _is_queued_result(admin: Path, name: str) -> bool:
    """True si `outbox/<name>` contiene el resultado no final `queued`.

    Ante la duda (enlace, ilegible) responde True: quien lo llama no borra.
    """
    target = confined_path(admin, "outbox", name)
    if target is None:
        return True
    try:
        with target.open("rb") as handle:
            raw = handle.read(MAX_RESULT_BYTES + 1)
    except OSError:
        return False
    if len(raw) > MAX_RESULT_BYTES:
        return False
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return False
    return isinstance(doc, dict) and doc.get("m_Result") == QUEUED_RESULT
