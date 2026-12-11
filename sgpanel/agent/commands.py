"""Órdenes del central: validación, ejecución y memoria de resultados.

Lista cerrada del contrato (`docs/AGENT-PROTOCOL.md` §commands):

- `kick`  -> `{steam64, reason}`
- `ban`   -> `{steam64, minutes, reason}` (0 = permanente)
- `unban` -> `{guid}`
- `bans_list` -> `{}`

Se rechazan (sin ejecutar) las caducadas (`expired`), las de tipo desconocido
(`unknown_kind`), las que no cuadran con la lista cerrada de args (`bad_args`)
y las que no tienen forma de comando. Los `id` repetidos reutilizan el
resultado guardado (últimos `REMEMBERED_IDS`) y **no** vuelven a ejecutar: el
central reentrega una orden hasta que recibe su resultado.
"""

from __future__ import annotations

import copy
import datetime as dt
import re
import time
from collections import OrderedDict
from typing import Any, Callable

from .. import actions
from ..config import STEAM64_RE
from ..sources import groups as groups_source

#: Tipos admitidos (orden del contrato).
ALLOWED_KINDS: tuple[str, ...] = ("kick", "ban", "unban", "bans_list")

#: Últimos ids recordados: el central puede reentregar mientras no reciba el resultado.
REMEMBERED_IDS = 1000

_GUID_RE = re.compile(r"^[0-9a-fA-F]{32}$")

#: `detail` de los rechazos del contrato.
DETAIL_EXPIRED = "expired"
DETAIL_UNKNOWN_KIND = "unknown_kind"
DETAIL_BAD_ARGS = "bad_args"
#: Prefijo de los fallos de ejecución (RCon/estado del servidor).
DETAIL_RCON_ERROR = "rcon_error"


def parse_iso(text: object) -> float | None:
    """ISO-8601 del contrato (`…Z` o con offset) -> epoch UTC, o None."""
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        moment = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.timestamp()


def _bad() -> ValueError:
    return ValueError("arg inválido")


def _arg_steam64(value: object) -> str:
    if not isinstance(value, str) or not STEAM64_RE.match(value.strip()):
        raise _bad()
    return value.strip()


def _arg_text(value: object) -> str:
    if not isinstance(value, str):
        raise _bad()
    return value


def _arg_minutes(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad()
    if value < 0 or value > actions.MAX_BAN_MINUTES:
        raise _bad()
    return value


def _arg_guid(value: object) -> str:
    if not isinstance(value, str) or not _GUID_RE.match(value.strip()):
        raise _bad()
    return value.strip().lower()


#: Cada `kind` con sus args exactos: ni sobra ni falta ninguno.
ARG_SPECS: dict[str, dict[str, Callable[[object], Any]]] = {
    "kick": {"steam64": _arg_steam64, "reason": _arg_text},
    "ban": {"steam64": _arg_steam64, "minutes": _arg_minutes, "reason": _arg_text},
    "unban": {"guid": _arg_guid},
    "bans_list": {},
}


def command_id(command: object) -> str:
    """`id` del comando como texto ("" si no lo trae)."""
    if not isinstance(command, dict):
        return ""
    value = command.get("id")
    return value.strip() if isinstance(value, str) else ""


def validate_command(command: object, *, now: float) -> str | None:
    """Devuelve el `detail` del rechazo, o None si la orden es válida.

    Orden de comprobaciones: forma del sobre, `kind` conocido, caducidad y
    args. Un comando caducado no se ejecuta aunque además tenga args raros.
    """
    if not isinstance(command, dict):
        return DETAIL_BAD_ARGS
    if not command_id(command):
        return DETAIL_BAD_ARGS
    kind = command.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        return DETAIL_BAD_ARGS
    kind = kind.strip()
    if kind not in ALLOWED_KINDS:
        return DETAIL_UNKNOWN_KIND

    issued_by = command.get("issued_by")
    if not isinstance(issued_by, str) or not issued_by.strip():
        return DETAIL_BAD_ARGS
    if parse_iso(command.get("issued_at")) is None:
        return DETAIL_BAD_ARGS
    expires_at = parse_iso(command.get("expires_at"))
    if expires_at is None:
        return DETAIL_BAD_ARGS
    if float(now) >= expires_at:
        return DETAIL_EXPIRED

    args = command.get("args")
    if not isinstance(args, dict):
        return DETAIL_BAD_ARGS
    spec = ARG_SPECS[kind]
    if set(args) != set(spec):
        return DETAIL_BAD_ARGS
    for name, checker in spec.items():
        try:
            checker(args[name])
        except (ValueError, TypeError):
            return DETAIL_BAD_ARGS
    return None


class CommandExecutor:
    """Ejecuta órdenes con las acciones de 1.x y recuerda sus resultados por id."""

    def __init__(
        self,
        cfg,
        *,
        clock: Callable[[], float] | None = None,
        groups_reader: Callable[[], Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self._clock = clock if clock is not None else time.time
        self._groups_reader = groups_reader or (
            lambda: groups_source.read_groups(cfg.dayz.profile_dir)
        )
        self._results: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._results)

    def remembered(self, command: object) -> dict[str, Any] | None:
        """Resultado guardado de ese id (sin ejecutar), si lo hay."""
        cid = command_id(command)
        if not cid:
            return None
        stored = self._results.get(cid)
        if stored is not None:
            self._results.move_to_end(cid)
            return copy.deepcopy(stored)
        return None

    def handle(self, command: object) -> dict[str, Any]:
        """Valida y ejecuta una orden; devuelve el resultado del contrato."""
        cached = self.remembered(command)
        if cached is not None:
            return cached
        cid = command_id(command)
        result = self._execute(command, cid)
        if cid:
            self._results[cid] = copy.deepcopy(result)
            self._results.move_to_end(cid)
            while len(self._results) > REMEMBERED_IDS:
                self._results.popitem(last=False)
        return result

    # -- ejecución --------------------------------------------------------
    def _execute(self, command: object, cid: str) -> dict[str, Any]:
        problem = validate_command(command, now=self._clock())
        if problem is not None:
            return _result(cid, ok=False, detail=problem)
        assert isinstance(command, dict)  # validate_command lo garantiza
        kind = str(command["kind"]).strip()
        args = command["args"]
        actor = str(command["issued_by"]).strip()
        try:
            if kind == "kick":
                data = actions.kick_player(
                    self.cfg,
                    self._groups_reader(),
                    _arg_steam64(args["steam64"]),
                    _arg_text(args["reason"]),
                    actor,
                )
                detail = "kicked"
            elif kind == "ban":
                data = actions.ban_player(
                    self.cfg,
                    self._groups_reader(),
                    _arg_steam64(args["steam64"]),
                    _arg_minutes(args["minutes"]),
                    _arg_text(args["reason"]),
                    actor,
                )
                detail = "banned"
            elif kind == "unban":
                data = actions.unban_guid(self.cfg, _arg_guid(args["guid"]), actor)
                detail = "unbanned"
            else:  # bans_list
                listed = actions.list_bans(self.cfg, self._groups_reader())
                # Contrato v1: `data` es lo que devuelve `actions.list_bans`
                # (`guid_bans` e `ip_bans`), el mismo cuerpo que `GET /api/bans`.
                data = {"guid_bans": listed.get("guid_bans") or [], "ip_bans": listed.get("ip_bans") or []}
                detail = ""
        except actions.ActionError as exc:
            # Única familia de `detail` de error que define el contrato.
            return _result(cid, ok=False, detail=f"{DETAIL_RCON_ERROR}: {exc.detail}")
        return _result(cid, ok=True, detail=detail, data=data)


def _result(cid: str, *, ok: bool, detail: str, data: Any = None) -> dict[str, Any]:
    return {"id": cid, "ok": bool(ok), "detail": detail, "data": data if data is not None else {}}
