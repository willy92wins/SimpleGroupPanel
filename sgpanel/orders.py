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
El reloj se inyecta (`now`) para que los tests no duerman.
"""

from __future__ import annotations

import time
from typing import Any

from . import audit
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

# Clave de `kv` donde el panel recuerda el último `m_PollSeconds` visto: si el
# mod se cae, el plazo se calcula con el sondeo que tenía, no con el de defecto.
POLL_STATE_KEY = "admin_poll_seconds"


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


def resolve_order(
    cfg: Config,
    order_id: str,
    now: float | None = None,
    capture: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Actualiza la orden y devuelve su fila. None si el id no existe.

    Si se pasa `capture`, guarda en `capture["doc"]` el outbox leído antes de
    consumirlo (la foto de inventario viaja en él).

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
    if profile:
        adminqueue.prune_outbox(profile, now=stamp)  # contrato: el panel limpia > 7 días

    # ¿El mod ya dejó resultado?
    result_doc = adminqueue.read_result(profile, order_id) if profile else None
    if result_doc is not None:
        if capture is not None:
            capture["doc"] = result_doc
        code = str(result_doc.get("m_Result") or "failed")
        detail = str(result_doc.get("m_Detail") or "")
        if code == QUEUED:
            # No final (§1.5): la orden espera al jugador. El outbox se queda.
            return _mark_queued(cfg, row, detail, stamp)
        status = "ok" if code == "ok" else "cancelled" if code == "cancelled" else "error"
        closed = _close(cfg, row, status, code, detail, stamp)
        if closed is not None and profile:
            adminqueue.consume_result(profile, order_id)
        return closed

    if row["status"] == QUEUED:
        # Sin outbox y en cola: no es un plazo vencido, es una orden esperando.
        return row

    channel = adminqueue.channel_status(profile, now=stamp)
    deadline = row["created"] + adminqueue.result_wait_seconds(_poll_seconds(cfg, channel))
    if stamp < deadline:
        return row

    # Plazo vencido: retirar la orden del inbox si sigue ahí.
    if profile and adminqueue.cancel(profile, order_id):
        return _close(
            cfg,
            row,
            "cancelled",
            "cancelled",
            f"sin respuesta del mod en {int(deadline - row['created'])} s: orden retirada del inbox, "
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


def _close(
    cfg: Config,
    row: dict[str, Any],
    status: str,
    result: str,
    detail: str,
    stamp: float,
) -> dict[str, Any] | None:
    """Cierra la orden en `admin_orders` y la audita (una sola vez)."""
    transitioned = audit.update_order(
        cfg.db_path,
        row["id"],
        status=status,
        result=result,
        detail=detail,
        updated=stamp,
        expected=CLOSABLE,
    )
    if not transitioned:  # otro hilo/petición cerró antes: no duplicar auditoría
        return audit.get_order(cfg.db_path, row["id"])
    audit.log(
        cfg.db_path,
        row["action"],
        row["actor"],
        target=_target(row),
        result=result if status != "ok" else "ok",
        detail=f"orden={row['id']} m_Result={result} m_Detail={detail}",
        at=stamp,
    )
    return audit.get_order(cfg.db_path, row["id"])
