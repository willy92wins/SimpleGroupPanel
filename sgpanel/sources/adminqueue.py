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
import time
import uuid
from pathlib import Path
from typing import Any

CONTRACT_VERSION = 1
STATUS_VERSION = 1

ACTIONS = ("remove_member", "dissolve_group")

# `<32 hex>` minúscula: lo que el mod acepta en el nombre del fichero.
ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
GROUP_ID_PATTERN = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
# m_PlayerUID del mod tal cual está en groups.json: identity.GetPlainId(), el Steam64.
PLAYER_UID_PATTERN = re.compile(r"^7656119[0-9]{10}$")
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


def inbox_dir(profile_dir: str | Path | None) -> Path:
    return admin_dir(profile_dir) / "inbox"


def outbox_dir(profile_dir: str | Path | None) -> Path:
    return admin_dir(profile_dir) / "outbox"


def status_path(profile_dir: str | Path | None) -> Path:
    return admin_dir(profile_dir) / "status.json"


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


def _validate(action: Any, group_id: Any, player_uid: Any) -> tuple[str, str, str]:
    name = "" if action is None else str(action)
    if name not in ACTIONS:
        raise AdminQueueError(f"acción no soportada: {name!r} (usa {', '.join(ACTIONS)})")
    return name, _check_group_id(group_id), _check_player_uid(player_uid, name)


# -- latido ----------------------------------------------------------------


def channel_status(profile_dir: str | Path | None, now: float | None = None) -> dict[str, Any]:
    """Estado del canal según `status.json` (contrato §`status.json`).

    Vivo = el fichero existe, parsea, `m_Version == 1` y su mtime tiene como
    mucho `3 * m_PollSeconds + 5` segundos. Nunca lanza: devuelve el motivo.
    """
    stamp = time.time() if now is None else float(now)
    status: dict[str, Any] = {
        "alive": False,
        "reason": "",
        "poll_seconds": None,
        "age_seconds": None,
    }
    try:
        path = status_path(profile_dir)
    except AdminQueueError as exc:
        status["reason"] = str(exc)
        return status

    try:
        mtime = path.stat().st_mtime
        raw = path.read_bytes()
    except FileNotFoundError:
        if path.parent.is_dir():
            status["reason"] = (
                f"el mod no escribe {path.name}: activa m_AdminQueueEnabled en config.json del mod"
            )
        else:
            status["reason"] = (
                f"no existe {path.parent}: activa m_AdminQueueEnabled en config.json del mod"
            )
        return status
    except OSError as exc:
        status["reason"] = f"no se puede leer {path}: {exc}"
        return status

    age = max(0.0, stamp - mtime)
    status["age_seconds"] = round(age, 3)

    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        status["reason"] = f"status.json ilegible: {exc}"
        return status
    if not isinstance(doc, dict):
        status["reason"] = "status.json no es un objeto JSON"
        return status

    version = doc.get("m_Version")
    if version != STATUS_VERSION:
        status["reason"] = f"status.json con m_Version {version!r}: se espera {STATUS_VERSION} (actualiza panel y mod juntos)"
        return status

    poll = doc.get("m_PollSeconds")
    if isinstance(poll, bool) or not isinstance(poll, int) or not (1 <= poll <= 3600):
        status["reason"] = f"status.json con m_PollSeconds inválido: {poll!r}"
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
    status["reason"] = f"canal activo: el mod sondea cada {poll} s"
    return status


def result_wait_seconds(poll_seconds: int | None) -> float:
    """Plazo de espera de resultado: `3 * m_PollSeconds + 10` (contrato §Plazos)."""
    poll = int(poll_seconds) if isinstance(poll_seconds, int) and poll_seconds > 0 else DEFAULT_POLL_SECONDS
    return 3 * poll + 10


# -- escritura / lectura ---------------------------------------------------


def enqueue(
    profile_dir: str | Path | None,
    action: str,
    group_id: str,
    player_uid: str,
    actor: str,
) -> str:
    """Valida y escribe `inbox/<id>.json` de forma atómica. Devuelve el id."""
    name, group, uid = _validate(action, group_id, player_uid)
    actor_text = _check_actor(actor)

    order_id = uuid.uuid4().hex
    doc = {
        "m_Version": CONTRACT_VERSION,
        "m_Id": order_id,
        "m_Action": name,
        "m_GroupId": group,
        "m_PlayerUid": uid,
        "m_Actor": actor_text,
    }
    payload = json.dumps(doc, ensure_ascii=False).encode("utf-8")

    directory = inbox_dir(profile_dir)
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
        raise AdminQueueError(f"no se pudo encolar la orden: {exc}") from exc
    return order_id


def read_result(profile_dir: str | Path | None, order_id: str) -> dict[str, Any] | None:
    """`outbox/<id>.json` parseado y con `m_Id` correcto, o None (aún no hay)."""
    try:
        path = outbox_dir(profile_dir) / f"{_check_id(order_id)}.json"
    except AdminQueueError:
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict):
        return None
    if doc.get("m_Id") != order_id:
        return None
    if not isinstance(doc.get("m_Result"), str) or not doc.get("m_Result"):
        return None
    return doc


def cancel(profile_dir: str | Path | None, order_id: str) -> bool:
    """Borra `inbox/<id>.json`. True si lo borró (la orden no se aplicó)."""
    try:
        path = inbox_dir(profile_dir) / f"{_check_id(order_id)}.json"
    except AdminQueueError:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def consume_result(profile_dir: str | Path | None, order_id: str) -> bool:
    """Borra `outbox/<id>.json` una vez registrado el resultado."""
    try:
        path = outbox_dir(profile_dir) / f"{_check_id(order_id)}.json"
    except AdminQueueError:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def prune_outbox(profile_dir: str | Path | None, max_age_days: float = 7, now: float | None = None) -> int:
    """Borra los `outbox/*.json` con más de `max_age_days` días (mtime). Devuelve cuántos."""
    stamp = time.time() if now is None else float(now)
    try:
        directory = outbox_dir(profile_dir)
    except AdminQueueError:
        return 0
    with_age_limit = stamp - float(max_age_days) * 86400
    removed = 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.name.endswith(".json") or not entry.is_file():
            continue
        try:
            if entry.stat().st_mtime < with_age_limit:
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed
