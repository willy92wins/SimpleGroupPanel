"""Fuente del inventario del agente: StorageLogger primero, SimpleGroup después.

El agente puede tener cargados los dos mods y cada uno escribe su foto y su
canal de admin en su propia carpeta del perfil. Este módulo decide de dónde se
lee cada cosa, con la prioridad del BRIEF v2.1 §1:

- **Foto guardada** (`inventory_photo`): la de `StorageLogger/admin/snapshots/`
  si hay una válida; si no, la de `SimpleGroup/admin/snapshots/` (el layout de
  1.x, `adminqueue.admin_dir`). La foto lleva su fecha, así que la interfaz
  puede decir cuál está viendo.
- **Canal para pedir una foto nueva** (`inventory_snapshot`): StorageLogger
  solo si su `status.json` anuncia `inventory_snapshot`; si no, SimpleGroup si
  su canal está vivo; si no, no hay canal.

Todo lo que se toca del perfil sale de `dayz.profile_dir`, que es local: el
central nunca manda rutas. El Steam64 se valida con el patrón del contrato y va
en el nombre del fichero, así que no hay traversal.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from .. import inventory
from . import adminqueue, snapshots

#: Nombres que viajan en `source_mod` (los dos canales de inventario).
MOD_STORAGELOGGER = "storagelogger"
MOD_SIMPLEGROUP = "simplegroup"

#: Carpeta del mod StorageLogger dentro del perfil (`$profile:StorageLogger`).
STORAGELOGGER_FOLDER = "StorageLogger"

#: Tope de la foto: el mismo que `snapshots.read_saved` (262144 bytes).
MAX_PHOTO_BYTES = 262144

#: Actor que se escribe en la orden del mod (el panel la pide por el agente).
ORDER_ACTOR = "panel"

#: Sondeo del `outbox` mientras se espera la foto pedida.
WAIT_INTERVAL_SECONDS = 0.25

#: Prefijo del `detail` del agente cuando no hay canal (el central lo hace 409).
CHANNEL_DETAIL_PREFIX = "no_channel"


def _profile_path(profile_dir: str | Path | None) -> Path | None:
    """Perfil configurado, o None (el agente no tiene `[dayz] profile_dir`)."""
    if profile_dir is None or str(profile_dir).strip() == "":
        return None
    try:
        return Path(profile_dir)
    except TypeError:
        return None


def storagelogger_admin_dir(profile_dir: str | Path | None) -> Path | None:
    """`<profile>/StorageLogger/admin` si existe (la carpeta manda, como el mod)."""
    profile = _profile_path(profile_dir)
    if profile is None:
        return None
    folder = profile / STORAGELOGGER_FOLDER / "admin"
    return folder if folder.is_dir() else None


def simplegroup_admin_dir(profile_dir: str | Path | None) -> Path | None:
    """Carpeta de admin de SimpleGroup (`adminqueue.admin_dir`) si existe."""
    try:
        folder = adminqueue.admin_dir(profile_dir)
    except adminqueue.AdminQueueError:
        return None
    return folder if folder.is_dir() else None


def admin_sources(profile_dir: str | Path | None) -> list[tuple[str, Path]]:
    """`(mod, carpeta admin)` de los canales presentes, en orden de prioridad."""
    sources: list[tuple[str, Path]] = []
    storagelogger = storagelogger_admin_dir(profile_dir)
    if storagelogger is not None:
        sources.append((MOD_STORAGELOGGER, storagelogger))
    simplegroup = simplegroup_admin_dir(profile_dir)
    if simplegroup is not None:
        sources.append((MOD_SIMPLEGROUP, simplegroup))
    return sources


def read_photo(
    profile_dir: str | Path | None,
    steam64: str,
    max_bytes: int = MAX_PHOTO_BYTES,
) -> tuple[dict[str, Any] | None, str | None]:
    """Foto guardada y su mod de origen, o `(None, None)`.

    Se prueban las carpetas en orden de prioridad: la primera foto **válida**
    gana. Una foto corrupta, enorme o de otro jugador en StorageLogger no
    impide servir la de SimpleGroup (va fechada en `taken_at`).
    """
    for mod, base in admin_sources(profile_dir):
        photo = snapshots.read_saved(profile_dir, steam64, max_bytes, base=base)
        if photo is not None:
            # `_count` es la anotación interna del lector, no parte de `m_Data`.
            photo = {key: value for key, value in photo.items() if key != snapshots.COUNT_KEY}
            return photo, mod
    return None, None


def snapshot_channel(
    profile_dir: str | Path | None,
    now: float | None = None,
) -> tuple[str, Path, dict[str, Any]] | None:
    """Canal que puede pedir una foto nueva: `(mod, base, status)` o None.

    StorageLogger solo cuenta si anuncia `inventory_snapshot` en su
    `status.json` (el canal viene apagado por defecto); después, SimpleGroup
    con la misma condición de siempre.
    """
    for mod, base in admin_sources(profile_dir):
        status = adminqueue.channel_status(profile_dir, now=now, base=base)
        if adminqueue.supports(status, adminqueue.SNAPSHOT_ACTION):
            return mod, base, status
    return None


def channel_reason(profile_dir: str | Path | None, now: float | None = None) -> str:
    """Por qué no hay canal, en castellano (detalle del 409 del central)."""
    sources = admin_sources(profile_dir)
    if not sources:
        return (
            "no hay canal de inventario: no existe ni "
            f"{STORAGELOGGER_FOLDER}/admin ni la carpeta admin de SimpleGroup "
            "en el perfil del servidor"
        )
    reasons: list[str] = []
    for mod, base in sources:
        status = adminqueue.channel_status(profile_dir, now=now, base=base)
        if status.get("alive"):
            reasons.append(f"{mod}: el mod no anuncia {adminqueue.SNAPSHOT_ACTION}")
        else:
            reasons.append(f"{mod}: {status.get('reason') or 'canal inactivo'}")
    return "no hay canal de inventario (" + "; ".join(reasons) + ")"


def photo_taken_at(photo: dict[str, Any] | None) -> str | float | None:
    """Fecha que declara la foto (`taken_at` ISO del mod), o None."""
    if not isinstance(photo, dict):
        return None
    value = photo.get("taken_at")
    if isinstance(value, str) and value:
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _photo_payload(photo: dict[str, Any], mod: str) -> dict[str, Any]:
    return {
        "photo": photo,
        "source_mod": mod,
        "taken_at": photo_taken_at(photo),
        "pending": False,
    }


def request_snapshot(
    profile_dir: str | Path | None,
    steam64: str,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    interval: float = WAIT_INTERVAL_SECONDS,
) -> tuple[bool, str, dict[str, Any]]:
    """Encola `inventory_snapshot` y espera el `outbox` del mod.

    Devuelve `(ok, detail, data)`, la forma que espera `CommandExecutor`:

    - sin canal (409 en el central): `ok=False`, `detail` empieza por
      ``no_channel:``;
    - con foto: `ok=True`, `data` con `photo`, `source_mod`, `taken_at`,
      `order_id` y `pending: False`;
    - sin foto dentro del plazo del contrato (§Plazos: `3 * m_PollSeconds + 10`):
      `ok=True` con `photo: None` y `pending: True`. La foto queda en el
      `outbox`; un `inventory_photo` posterior no la verá (el mod no escribe el
      `snapshots/` de una foto en vivo), así que la interfaz debe reintentar el
      refresco si le importa.
    - mod que responde un error (`not_online`, `not_alive`…): `ok=False` con
      `detail` ``mod: <código>[: detalle]``.

    Se usa el plazo del contrato y se consume el `outbox` como el flujo 1.x
    (`inventory.await_result`): la foto nueva llega **por el resultado de la
    orden**, no por la carpeta de fotos.
    """
    channel = snapshot_channel(profile_dir)
    if channel is None:
        return False, f"{CHANNEL_DETAIL_PREFIX}: {channel_reason(profile_dir)}", {}
    mod, base, status = channel

    try:
        order_id = adminqueue.enqueue(
            profile_dir,
            adminqueue.SNAPSHOT_ACTION,
            "",
            steam64,
            ORDER_ACTOR,
            args={},
            base=base,
        )
    except adminqueue.AdminQueueError as exc:
        # El canal existe pero la escritura del `inbox` falló: no es un 409.
        # El texto no puede llevar la ruta local del servidor (P2 3).
        return (
            False,
            f"enqueue_failed: no se pudo encolar en {mod}: {exc}",
            {},
        )

    empty = {"order_id": order_id, "mod": mod, "source_mod": mod}
    deadline = float(clock()) + adminqueue.result_wait_seconds(status.get("poll_seconds"))
    doc: dict[str, Any] | None = None
    while True:
        doc = adminqueue.read_result(profile_dir, order_id, base=base)
        if doc is not None:
            break
        if float(clock()) >= deadline:
            break
        sleep(interval)

    if doc is None:
        return True, "pending", {**empty, "photo": None, "taken_at": None, "pending": True}

    code = str(doc.get("m_Result") or "failed")
    detail = str(doc.get("m_Detail") or "")
    if code == adminqueue.QUEUED_RESULT:
        # §1.5: `queued` no es un resultado final. La orden espera al jugador y
        # el `outbox` es donde llegará su desenlace, así que no se consume.
        return False, f"mod: {code}", dict(empty)
    # Cualquier otro desenlace es final: se consume el `outbox` para no dejar
    # ficheros huérfanos (revisión de Neon, P1 #3). Antes solo se consumía el
    # `ok`, y cada `not_online`/`not_alive` dejaba el suyo para siempre.
    adminqueue.consume_result(profile_dir, order_id, base=base)
    if code != "ok":
        suffix = f": {detail}" if detail else ""
        return False, f"mod: {code}{suffix}", dict(empty)
    data = doc.get("m_Data")
    try:
        inventory.validate_snapshot(data)
        if not isinstance(data, dict):
            raise inventory.SnapshotDataError("m_Data inválido: debe ser un objeto JSON")
        player = data.get("player")
        reported = str(player.get("steam64")) if isinstance(player, dict) else ""
        if reported != steam64:
            raise inventory.SnapshotDataError(
                f"la foto es de {reported or '?'} y se pidió {steam64}"
            )
    except inventory.SnapshotDataError as exc:
        return False, f"bad_data: {exc}", dict(empty)

    return True, "", {**empty, **_photo_payload(data, mod)}
