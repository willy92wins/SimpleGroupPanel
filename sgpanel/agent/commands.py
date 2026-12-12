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
import json
import logging
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from .. import actions, audit
from ..config import STEAM64_RE
from ..sources import groups as groups_source
from ..sources import inventorysource
from . import fsops

logger = logging.getLogger("sgpanel.agent")

#: Tipos admitidos (orden del contrato).
ALLOWED_KINDS: tuple[str, ...] = (
    "kick",
    "ban",
    "unban",
    "bans_list",
    # BRIEF v2.1 §1: lectura de ficheros del servidor (solo lectura).
    "fs_list",
    "fs_search",
    "fs_read",
    # BRIEF v2.1 §2: inventario del jugador (StorageLogger > SimpleGroup).
    "inventory_photo",
    "inventory_snapshot",
)

#: Órdenes sin efectos: se recuerdan en memoria (dedup) pero **no** se persisten
#: en `agent_command_results` (un resultado de 64 KiB no engorda `panel.db`).
NO_PERSIST_KINDS: frozenset[str] = frozenset({"fs_list", "fs_search", "fs_read"})

#: Órdenes de inventario: su resultado puede llevar una foto de 256 KB, así que
#: también se quedan en la memoria del proceso (la ventana de `REMEMBERED_IDS`).
INVENTORY_KINDS: frozenset[str] = frozenset({"inventory_photo", "inventory_snapshot"})

#: Últimos ids recordados: el central puede reentregar mientras no reciba el resultado.
REMEMBERED_IDS = 1000

#: Tabla local del agente con los resultados ya ejecutados (P1-4). Persistirla
#: en `panel.db` evita reejecutar una orden si el agente se reinicia antes de
#: que `POST /agent/v1/results` llegue al central.
RESULTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_command_results (
    command_id  TEXT PRIMARY KEY,
    result_json TEXT NOT NULL,
    recorded_at REAL NOT NULL
);
"""

#: Última memoria del proceso cuando no hay `panel.db` (una config de pruebas
#: sin `db_path`): cubre recrear el `CommandExecutor` dentro del mismo proceso.
_PROCESS_RESULTS: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_PROCESS_LOCK = threading.Lock()

_GUID_RE = re.compile(r"\A[0-9a-fA-F]{32}\Z")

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
    if not isinstance(value, str) or not STEAM64_RE.fullmatch(value.strip()):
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


#: BRIEF v2.1 §1: límites de las órdenes de lectura.
MAX_REL_PATH_CHARS = 4096
MAX_QUERY_CHARS = 500
MAX_GLOB_CHARS = 200
MAX_OFFSET = 1 << 62


def _arg_path(value: object) -> str:
    """Ruta relativa a `server_dir` (la resuelve y confina `fsops`)."""
    if not isinstance(value, str) or len(value) > MAX_REL_PATH_CHARS:
        raise _bad()
    if "\x00" in value:
        raise _bad()
    return value


def _arg_query(value: object) -> str:
    if not isinstance(value, str):
        raise _bad()
    text = value.strip()
    if not text or len(text) > MAX_QUERY_CHARS:
        raise _bad()
    return text


def _arg_glob(value: object) -> str:
    if not isinstance(value, str):
        raise _bad()
    pattern = value.strip() or "*"
    if len(pattern) > MAX_GLOB_CHARS:
        raise _bad()
    return pattern


def _arg_offset(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad()
    if value < 0 or value > MAX_OFFSET:
        raise _bad()
    return int(value)


def _arg_read_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad()
    if value < 1 or value > fsops.MAX_READ_BYTES:
        raise _bad()
    return int(value)


#: Cada `kind` con sus args exactos: ni sobra ni falta ninguno.
ARG_SPECS: dict[str, dict[str, Callable[[object], Any]]] = {
    "kick": {"steam64": _arg_steam64, "reason": _arg_text},
    "ban": {"steam64": _arg_steam64, "minutes": _arg_minutes, "reason": _arg_text},
    "unban": {"guid": _arg_guid},
    "bans_list": {},
    "fs_list": {"path": _arg_path},
    "fs_search": {"path": _arg_path, "text": _arg_query, "glob": _arg_glob},
    "fs_read": {"path": _arg_path, "offset": _arg_offset, "limit": _arg_read_limit},
    # BRIEF v2.1 §2: el jugador, y nada más. El perfil sale de la config local.
    "inventory_photo": {"steam64": _arg_steam64},
    "inventory_snapshot": {"steam64": _arg_steam64},
}

#: Args opcionales (contrato de §1): si no llegan, se usan estos valores.
ARG_OPTIONAL: dict[str, dict[str, Any]] = {
    "fs_search": {"glob": "*"},
    "fs_read": {"offset": 0, "limit": fsops.MAX_READ_BYTES},
}


def _normalise_args(kind: str, args: dict[str, Any]) -> dict[str, Any]:
    """`args` completos: lo que llegó más los opcionales con su valor por defecto."""
    clean = {name: checker(args[name]) for name, checker in ARG_SPECS[kind].items() if name in args}
    for name, default in ARG_OPTIONAL.get(kind, {}).items():
        clean.setdefault(name, default)
    return clean


def command_id(command: object) -> str:
    """`id` del comando como texto ("" si no lo trae)."""
    if not isinstance(command, dict):
        return ""
    value = command.get("id")
    return value.strip() if isinstance(value, str) else ""


def _kind_of(command: object) -> str:
    """`kind` normalizado de una orden ("" si no lo trae)."""
    if not isinstance(command, dict):
        return ""
    value = command.get("kind")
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
    optional = ARG_OPTIONAL.get(kind, {})
    provided = set(args)
    if not provided <= set(spec):
        return DETAIL_BAD_ARGS
    if set(spec) - provided - set(optional):
        return DETAIL_BAD_ARGS
    for name, checker in spec.items():
        if name not in provided:
            continue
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
        db_path: str | Path | None = None,
    ) -> None:
        self.cfg = cfg
        self._clock = clock if clock is not None else time.time
        self._groups_reader = groups_reader or (
            lambda: groups_source.read_groups(cfg.dayz.profile_dir)
        )
        self._db_path = self._resolve_db_path(cfg, db_path)
        self._results: OrderedDict[str, dict[str, Any]] = self._load_results()

    def __len__(self) -> int:
        return len(self._results)

    # -- memoria persistida (P1-4) ---------------------------------------
    @staticmethod
    def _resolve_db_path(cfg, db_path: str | Path | None) -> Path | None:
        """Ruta de `panel.db`: la explícita, la de la config o None (sin BD)."""
        candidate = db_path if db_path is not None else getattr(cfg, "db_path", None)
        if candidate is None:
            return None
        try:
            return Path(candidate)
        except TypeError:  # una config de pruebas sin ruta utilizable
            return None

    def _load_results(self) -> OrderedDict[str, dict[str, Any]]:
        """Carga los últimos `REMEMBERED_IDS` resultados guardados."""
        stored: OrderedDict[str, dict[str, Any]] = OrderedDict()
        if self._db_path is None:
            with _PROCESS_LOCK:
                for cid, result in _PROCESS_RESULTS.items():
                    stored[cid] = copy.deepcopy(result)
            return stored
        try:
            conn = audit.connect(self._db_path)
            try:
                conn.executescript(RESULTS_SCHEMA)
                rows = conn.execute(
                    "SELECT command_id, result_json FROM agent_command_results "
                    "ORDER BY recorded_at DESC, rowid DESC LIMIT ?",
                    (REMEMBERED_IDS,),
                ).fetchall()
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            # Sin BD no se pierde la ventana en RAM: se avisa y se sigue.
            logger.warning(
                "no se pudo cargar la memoria de órdenes de %s: %s", self._db_path, exc
            )
            self._db_path = None
            return stored
        for row in reversed(rows):
            try:
                value = json.loads(row["result_json"])
            except (TypeError, ValueError):
                continue
            cid = str(row["command_id"])
            if cid and isinstance(value, dict):
                stored[cid] = value
        return stored

    def _remember(self, cid: str, result: dict[str, Any], *, persist: bool = True) -> None:
        """Recuerda el resultado (RAM y disco): la ventana de `REMEMBERED_IDS`."""
        self._results[cid] = copy.deepcopy(result)
        self._results.move_to_end(cid)
        while len(self._results) > REMEMBERED_IDS:
            self._results.popitem(last=False)
        if persist:
            self._persist(cid, result)

    def _persist(self, cid: str, result: dict[str, Any]) -> None:
        """Guarda `(command_id, result_json, recorded_at)` en la `panel.db` local."""
        if self._db_path is None:
            with _PROCESS_LOCK:
                _PROCESS_RESULTS[cid] = copy.deepcopy(result)
                _PROCESS_RESULTS.move_to_end(cid)
                while len(_PROCESS_RESULTS) > REMEMBERED_IDS:
                    _PROCESS_RESULTS.popitem(last=False)
            return
        try:
            conn = audit.connect(self._db_path)
            try:
                conn.executescript(RESULTS_SCHEMA)
                conn.execute(
                    "INSERT OR REPLACE INTO agent_command_results "
                    "(command_id, result_json, recorded_at) VALUES (?, ?, ?)",
                    (
                        cid,
                        json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                        float(self._clock()),
                    ),
                )
                conn.execute(
                    "DELETE FROM agent_command_results WHERE command_id IN ("
                    "SELECT command_id FROM agent_command_results "
                    "ORDER BY recorded_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
                    (REMEMBERED_IDS,),
                )
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            # Igual que al cargar: la orden ya se ejecutó; no se rompe el bucle.
            logger.warning("no se pudo persistir el resultado de %s: %s", cid, exc)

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
            # BRIEF v2.1 §1: las órdenes `fs_*` no dejan rastro en la BD del agente;
            # las de inventario tampoco (pueden llevar una foto de 256 KB).
            kind = _kind_of(command)
            self._remember(
                cid,
                result,
                persist=kind not in NO_PERSIST_KINDS and kind not in INVENTORY_KINDS,
            )
        return result

    # -- ejecución --------------------------------------------------------
    def _execute(self, command: object, cid: str) -> dict[str, Any]:
        problem = validate_command(command, now=self._clock())
        if problem is not None:
            return _result(cid, ok=False, detail=problem)
        assert isinstance(command, dict)  # validate_command lo garantiza
        kind = str(command["kind"]).strip()
        args = _normalise_args(kind, command["args"])
        actor = str(command["issued_by"]).strip()
        if kind in INVENTORY_KINDS:
            # El perfil sale de `[dayz] profile_dir`; el central solo manda el Steam64.
            return self._execute_inventory(kind, args, cid)
        if kind in NO_PERSIST_KINDS:
            return self._execute_fs(kind, args, cid)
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

    def _execute_inventory(self, kind: str, args: dict[str, Any], cid: str) -> dict[str, Any]:
        """Inventario de §2: la foto guardada o una foto nueva por el canal.

        `inventory_photo` lee (no escribe) el perfil. `inventory_snapshot` encola
        `inventory_snapshot` en el canal elegido y espera el `outbox` del mod con
        el plazo del contrato; ver `inventorysource.request_snapshot`. Nunca lanza:
        un perfil raro (`status.json` u `outbox` manipulados, JSON anidado) vuelve
        como `ok:false` con su `detail` en castellano y el bucle de órdenes sigue
        vivo (revisión de Neon, P1 #5).
        """
        profile = getattr(getattr(self.cfg, "dayz", None), "profile_dir", None)
        try:
            steam64 = _arg_steam64(args["steam64"])
            if kind == "inventory_photo":
                photo, mod = inventorysource.read_photo(profile, steam64)
                channel = inventorysource.snapshot_channel(profile)
                data = {
                    "photo": photo,
                    "source_mod": mod,
                    "taken_at": inventorysource.photo_taken_at(photo),
                    "can_refresh": channel is not None,
                }
                return _result(cid, ok=True, detail="", data=data)
            ok, detail, data = inventorysource.request_snapshot(profile, steam64)
        except (OSError, ValueError, RecursionError) as exc:
            # Blindaje: nada tumba el bucle (RecursionError es un RuntimeError).
            return _result(cid, ok=False, detail=f"inventario: {type(exc).__name__}")
        return _result(cid, ok=ok, detail=detail, data=data)

    def _execute_fs(self, kind: str, args: dict[str, Any], cid: str) -> dict[str, Any]:
        """Órdenes de lectura de §1: sin efectos, así que sin RCon ni acciones.

        La raíz sale de `[dayz] server_dir`; `fsops` confina la ruta, rechaza
        enlaces y bloquea los secretos. Cualquier rechazo vuelve como
        `ok:false` con su `detail`, sin rutas absolutas.
        """
        reader = fsops.FsReader(getattr(self.cfg.dayz, "server_dir", None))
        try:
            if kind == "fs_list":
                data = reader.list_dir(args["path"])
            elif kind == "fs_search":
                data = reader.search(args["path"], args["text"], args["glob"])
            else:  # fs_read
                data = reader.read(args["path"], args["offset"], args["limit"])
        except fsops.FsError as exc:
            return _result(cid, ok=False, detail=str(exc))
        return _result(cid, ok=True, detail="", data=data)


def _result(cid: str, *, ok: bool, detail: str, data: Any = None) -> dict[str, Any]:
    return {"id": cid, "ok": bool(ok), "detail": detail, "data": data if data is not None else {}}
