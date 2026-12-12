"""Resolución de órdenes panel -> mod: plazos y estado final (V1.5).

Contrato: `docs/ADMIN-QUEUE.md` §Plazos del panel; resultado no final `queued`
en `docs/SPEC-V2.md` §1.5.

- Espera de resultado: `3 * m_PollSeconds + 10` s.
- Al vencer, el panel intenta borrar `inbox/<id>.json`:
    * lo borra      -> `cancelled` (la orden no se aplicó)
    * ya no estaba  -> el mod la cogió; 30 s más de cortesía al `outbox`
                       y, si no llega, `unknown`.
- `m_Result = "queued"` NO es final: la orden pasa a `queued`, su `outbox` no se
  consume (el mod lo reescribe con el resultado final al reconectar) y no se le
  aplican los plazos de arriba.
- Carrera del «plazo vencido» (V2q): el mod ejecuta la orden, escribe el
  `outbox` y DESPUÉS borra el `inbox` (`LFPG_AdminQueue.c`, paso 5). Si el panel
  borra el `inbox` justo en medio, la orden sí se aplicó. Por eso:
    * tras cancelar por plazo, una última lectura del `outbox` en la misma
      llamada (`resolve_order`);
    * `reconcile_late` recoge los `outbox` que aparezcan después y pasa la
      orden al resultado real auditando `order_reconciled`.
El reloj se inyecta (`now`) para que los tests no duerman.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import audit
from .auditmodel import Actor, AuditEntry
from .config import Config
from .sources import adminqueue

TERMINAL = ("ok", "error", "cancelled")
OPEN = ("pending", "unknown")
# §1.5: estado no terminal de una orden que espera al jugador desconectado.
QUEUED = adminqueue.QUEUED_RESULT
# Estados desde los que se puede cerrar una orden (incluye `queued`).
CLOSABLE = OPEN + (QUEUED,)

# Cortesía extra cuando el mod ya cogió la orden del inbox (contrato).
EXTRA_GRACE_SECONDS = 30.0

# Prefijo del detalle con el que el propio panel cierra una orden por plazo
# vencido (rama «Plazo vencido»). Es lo que distingue ese cierre del que hace el
# mod con `m_Result = cancelled`, y lo que `reconcile_late` busca.
DEADLINE_CANCEL_PREFIX = "sin respuesta del mod en"
# Acción de auditoría al conciliar un resultado que llegó tarde (V2q).
RECONCILED_ACTION = "order_reconciled"

# Clave de `kv` donde el panel recuerda el último `m_PollSeconds` visto: si el
# mod se cae, el plazo se calcula con el sondeo que tenía, no con el de defecto.
POLL_STATE_KEY = "admin_poll_seconds"

# Claves del texto de auditoría de una orden (V2: `ip=... session=... steam=...`).
ACTOR_FIELD = re.compile(r"(?:^|\s)(ip|session|steam|name)=(\S*)")


def operator_label(actor_text: str) -> str:
    """Etiqueta de operador de un `actor` de orden, sin datos de sesión.

    El texto de la V2 es `ip=... session=... [steam=...]`. La API devuelve el
    Steam64 (o el nombre si el texto lo trae) y, en modo password —sin Steam64—,
    «panel»: nunca la IP ni el id de sesión (`BRIEF` 8).
    """
    fields = {key: value for key, value in ACTOR_FIELD.findall(str(actor_text or ""))}
    return fields.get("name") or fields.get("steam") or "panel"


def remember_poll_seconds(cfg: Config, poll_seconds: int | None) -> None:
    """Guarda el sondeo del mod para calcular plazos aunque el canal se caiga."""
    if isinstance(poll_seconds, int) and poll_seconds > 0:
        audit.set_state(cfg.db_path, POLL_STATE_KEY, str(poll_seconds))


def poll_seconds(cfg: Config, channel: dict[str, Any]) -> int:
    """Sondeo del mod para calcular plazos (el del canal o el último recordado)."""
    poll = channel.get("poll_seconds")
    if isinstance(poll, int) and poll > 0:
        return poll
    try:
        remembered = int(audit.get_state(cfg.db_path, POLL_STATE_KEY, "0") or 0)
    except (TypeError, ValueError):
        remembered = 0
    return remembered if remembered > 0 else adminqueue.DEFAULT_POLL_SECONDS


# Compatibilidad con el nombre privado que usaba `resolve_order`.
_poll_seconds = poll_seconds


def order_base(
    profile_dir: str | Path | None,
    row: dict[str, Any] | None,
) -> Path | None:
    """Carpeta `admin/` del canal en el que se encoló la orden (`row["channel"]`).

    Las órdenes antiguas no guardaban canal: se tratan como de SimpleGroup
    (`adminqueue.channel_base` ya hace ese reparto).
    """
    return adminqueue.channel_base(profile_dir, str((row or {}).get("channel") or ""))


def resolve_order(
    cfg: Config,
    order_id: str,
    now: float | None = None,
    capture: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Actualiza la orden y devuelve su fila. None si el id no existe.

    Si se pasa `capture`, guarda en `capture["doc"]` el outbox leído antes de
    consumirlo (la foto de inventario viaja en él).

    Cada orden recuerda su canal (`row["channel"]`): su `inbox`/`outbox` se
    miran en la carpeta de ese mod, no siempre en la de SimpleGroup.

    Idempotente: un estado terminal no vuelve a auditarse ni a tocar el canal.
    Una orden `queued` solo se cierra cuando el mod deja un resultado final en
    su mismo `outbox`; mientras tanto no se consume ni caduca por plazo.
    """
    stamp = time.time() if now is None else float(now)
    row = audit.get_order(cfg.db_path, order_id)
    if row is None:
        return None
    if row["status"] in TERMINAL:
        return row

    profile = cfg.dayz.profile_dir
    base = order_base(profile, row)
    if profile:
        adminqueue.prune_outbox(profile, now=stamp)  # contrato: el panel limpia > 7 días

    # ¿El mod ya dejó resultado?
    result_doc = adminqueue.read_result(profile, order_id, base=base) if profile else None
    if result_doc is not None:
        if capture is not None:
            capture["doc"] = result_doc
        return _close_from_doc(cfg, row, result_doc, stamp, profile, base)

    if row["status"] == QUEUED:
        # Sin outbox y en cola: no es un plazo vencido, es una orden esperando.
        return row

    channel = adminqueue.channel_status(profile, now=stamp, base=base)
    deadline = row["created"] + adminqueue.result_wait_seconds(_poll_seconds(cfg, channel))
    if stamp < deadline:
        return row

    # Plazo vencido: retirar la orden del inbox si sigue ahí.
    if profile and adminqueue.cancel(profile, order_id, base=base):
        # V2q: el mod escribe el outbox ANTES de borrar el inbox, así que pudo
        # ejecutar la orden justo antes de que la retiráramos. Una última
        # mirada; si ya está, vale ese resultado y no el `cancelled`.
        late_doc = adminqueue.read_result(profile, order_id, base=base)
        if late_doc is not None:
            if capture is not None:
                capture["doc"] = late_doc
            return _close_from_doc(cfg, row, late_doc, stamp, profile, base)
        return _close(
            cfg,
            row,
            "cancelled",
            "cancelled",
            f"{DEADLINE_CANCEL_PREFIX} {int(deadline - row['created'])} s: orden retirada del inbox, "
            "no se aplicó",
            stamp,
        )

    # El mod la cogió (o el perfil desapareció): 30 s más.
    if stamp < deadline + EXTRA_GRACE_SECONDS:
        return row
    return _close(
        cfg,
        row,
        "unknown",
        "unknown",
        "el mod cogió la orden pero no dejó resultado en 30 s: comprueba la lista de grupos",
        stamp,
    )


def _target(row: dict[str, Any]) -> str:
    if row["player_uid"] and not row["group_id"]:
        return row["player_uid"]  # órdenes de inventario: no hay grupo
    if row["player_uid"]:
        return f"{row['group_id']}/{row['player_uid']}"
    return row["group_id"]


def _mark_queued(
    cfg: Config,
    row: dict[str, Any],
    detail: str,
    stamp: float,
) -> dict[str, Any]:
    """Pasa la orden a `queued` (§1.5) sin tocar su `outbox`."""
    if row["status"] == QUEUED:
        return row
    transitioned = audit.update_order(
        cfg.db_path,
        row["id"],
        status=QUEUED,
        result=QUEUED,
        detail=detail,
        updated=stamp,
        expected=OPEN,
    )
    if not transitioned:  # otro hilo/petición la movió antes
        return audit.get_order(cfg.db_path, row["id"]) or row
    audit.log(
        cfg.db_path,
        row["action"],
        row["actor"],
        target=_target(row),
        result=QUEUED,
        detail=f"orden={row['id']} en cola del mod: el jugador no está conectado (§1.5)",
        at=stamp,
    )
    return audit.get_order(cfg.db_path, row["id"]) or row


def _persistence(
    row: dict[str, Any], doc: dict[str, Any] | None, result: str, detail: str
) -> dict[str, Any]:
    """Lo que `inventory` quiere guardar con el resultado (import perezoso).

    `inventory` importa `orders`; el import va dentro de la función para no
    cerrar el ciclo. Para órdenes que no son de inventario devuelve `{}`.
    """
    from . import inventory

    return inventory.result_persistence(row, doc, result, detail)


def _commit_result(
    cfg: Config,
    row: dict[str, Any],
    doc: dict[str, Any] | None,
    stamp: float,
    *,
    status: str,
    result: str,
    detail: str,
    expected: tuple[str, ...],
    entry_action: str,
    entry_detail: str,
) -> dict[str, Any] | None:
    """Finalizador único (SPEC-V3 §6): estado, foto, cierre y auditoría juntos.

    Devuelve la fila nueva, o None si otro hilo/proceso cerró la orden antes (en
    ese caso no se escribe nada: ni foto, ni cierre, ni auditoría).
    """
    entry = AuditEntry(
        action=entry_action,
        # El texto V2 (`ip=... session=...`) se conserva en la columna `actor`.
        actor=Actor(steam64="", session_id="", ip="", label=str(row.get("actor") or "")),
        target=_target(row),
        result=result if status != "ok" else "ok",
        detail=entry_detail,
        at=stamp,
    )
    committed = audit.commit_order_result(
        cfg.db_path,
        row["id"],
        status=status,
        result=result,
        detail=detail,
        updated=stamp,
        expected=expected,
        entry=entry,
        **_persistence(row, doc, result, detail),
    )
    if not committed:
        return None
    return audit.get_order(cfg.db_path, row["id"])


def _close(
    cfg: Config,
    row: dict[str, Any],
    status: str,
    result: str,
    detail: str,
    stamp: float,
) -> dict[str, Any] | None:
    """Cierra la orden en `admin_orders` y la audita (una sola vez)."""
    closed = _commit_result(
        cfg,
        row,
        None,
        stamp,
        status=status,
        result=result,
        detail=detail,
        expected=CLOSABLE,
        entry_action=row["action"],
        entry_detail=f"orden={row['id']} m_Result={result} m_Detail={detail}",
    )
    if closed is None:  # otro hilo/petición cerró antes: no duplicar auditoría
        return audit.get_order(cfg.db_path, row["id"])
    return closed


def _status_for(code: str) -> str:
    """Estado de la orden para un `m_Result` final (mismo criterio que antes)."""
    return "ok" if code == "ok" else "cancelled" if code == "cancelled" else "error"


def _close_from_doc(
    cfg: Config,
    row: dict[str, Any],
    doc: dict[str, Any],
    stamp: float,
    profile: str | Path | None,
    base: str | Path | None = None,
) -> dict[str, Any] | None:
    """Cierra la orden con el documento del `outbox` y lo consume si es final.

    El estado, la foto, el cierre de `inventory_ops` y la auditoría se confirman
    en una transacción (`_commit_result`); el fichero solo se borra después, del
    `outbox` del canal en el que se encoló la orden (`base`).
    """
    code = str(doc.get("m_Result") or "failed")
    detail = str(doc.get("m_Detail") or "")
    if code == QUEUED:
        # No final (§1.5): la orden espera al jugador. El outbox se queda.
        return _mark_queued(cfg, row, detail, stamp)
    closed = _commit_result(
        cfg,
        row,
        doc,
        stamp,
        status=_status_for(code),
        result=code,
        detail=detail,
        expected=CLOSABLE,
        entry_action=row["action"],
        entry_detail=f"orden={row['id']} m_Result={code} m_Detail={detail}",
    )
    if closed is None:  # otro hilo/petición cerró antes
        return audit.get_order(cfg.db_path, row["id"])
    if profile:  # solo después de confirmar estado + foto + cierre + auditoría
        adminqueue.consume_result(profile, row["id"], base=base)
    return closed


def _cancelled_by_deadline(row: dict[str, Any]) -> bool:
    """True si la orden la cerró el panel por plazo vencido (no el mod).

    El detalle lo escribe `resolve_order`; un `cancelled` del mod lleva su
    propio `m_Detail` en `detail` (`docs/SPEC-V2.md` §1.4).
    """
    return (
        row.get("status") == "cancelled"
        and str(row.get("result") or "") == "cancelled"
        and str(row.get("detail") or "").startswith(DEADLINE_CANCEL_PREFIX)
    )


def _outbox_ids(profile_dir: str | Path | None) -> list[str]:
    """Ids bien formados que tienen `outbox/<id>.json` en cualquiera de los canales."""
    ids: list[str] = []
    for _mod, base in adminqueue.channel_bases(profile_dir):
        try:
            entries = list(adminqueue.outbox_dir(profile_dir, base).iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.name.endswith(".json"):
                continue
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue
            if adminqueue.valid_id(entry.stem) and entry.stem not in ids:
                ids.append(entry.stem)
    return ids


def reconcile_late(cfg: Config, now: float | None = None) -> list[dict[str, Any]]:
    """Concilia resultados que llegan después de cancelar por plazo (V2q).

    El panel ya no mira el `outbox` de una orden terminal, así que un resultado
    que aparezca tras el `cancelled` por plazo se perdía: la orden decía
    «cancelada» y el objeto se había quitado o añadido. Aquí se recorre
    `outbox/` y, por cada resultado cuyo id sea de una orden cerrada así, la
    orden pasa al resultado real y se audita `order_reconciled` con el estado
    anterior (`cancelled`) y el nuevo. El documento se devuelve para que el
    llamante haga lo mismo que con un resultado normal (foto «de después»).

    Idempotente: tras conciliar, la orden ya no está `cancelled` y su `outbox`
    se consume, así que una segunda pasada no hace nada.

    Se miran los `outbox/` de **los dos canales** y cada orden se lee y se
    consume en el canal que guarda su fila (`channel`); las antiguas, en
    SimpleGroup.

    Devuelve `[{"order_id", "row", "doc"}]` de las conciliadas en esta pasada.
    """
    stamp = time.time() if now is None else float(now)
    profile = cfg.dayz.profile_dir
    if not profile:
        return []
    reconciled: list[dict[str, Any]] = []
    for order_id in _outbox_ids(profile):
        row = audit.get_order(cfg.db_path, order_id)
        if row is None or not _cancelled_by_deadline(row):
            continue
        base = order_base(profile, row)
        doc = adminqueue.read_result(profile, order_id, base=base)
        if doc is None:  # corrupto o de otro id: no se toca nada
            continue
        code = str(doc.get("m_Result") or "failed")
        detail = str(doc.get("m_Detail") or "")
        status = QUEUED if code == QUEUED else _status_for(code)
        previous_detail = str(row.get("detail") or "")
        # Finalizador único: estado, foto, cierre de `inventory_ops` y auditoría
        # en una transacción; el `outbox` se consume después (SPEC-V3 §6).
        committed = _commit_result(
            cfg,
            row,
            doc,
            stamp,
            status=status,
            result=code,
            detail=detail,
            expected=("cancelled",),
            entry_action=RECONCILED_ACTION,
            entry_detail=(
                f"orden={order_id} conciliada: {row['result']} (por plazo) -> {code}, "
                f"m_Detail={detail or '-'}; antes: {previous_detail}"
            ),
        )
        if committed is None:  # otro hilo/petición la movió: no duplicar
            continue
        if code != QUEUED:  # una cola sigue esperando al jugador (§1.5)
            adminqueue.consume_result(profile, order_id, base=base)
        reconciled.append({"order_id": order_id, "row": committed, "doc": doc})
    return reconciled
