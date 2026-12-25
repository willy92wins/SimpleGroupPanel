"""Cola de órdenes del central (Panel 2.0, F1).

Una cola por servidor, en memoria: las órdenes son de corta vida
(`command_ttl_seconds`) y su resultado lo devuelve el agente por
`POST /agent/v1/results`. El contrato fija:

- `kind` y `args` de lista cerrada (un `kind` o unos `args` que no encajen no se
  encolan);
- entrega por long-poll: el agente recibe la orden en cuanto existe;
- una orden se entrega hasta que llega su resultado;
- resultados idempotentes: para un id ya terminado, el segundo se ignora;
- pasado `expires_at`, la orden deja de entregarse y su estado es `expired`.

Los avisos entre la ruta de la interfaz y la del agente usan
`threading.Condition` (no un bucle de eventos): las rutas `async` esperan en
hilos aparte (`turns.wait_apart`), así que el long-poll no bloquea el bucle de
Uvicorn y la cola sirve igual con varios bucles/procesos de test.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .. import inventory
from ..config import STEAM64_RE
from .config import COMMAND_WAIT_MAX, CentralSpec

#: Lista cerrada de `kind` y de sus `args` (contrato, «Allowed kind values»).
COMMAND_ARGS: dict[str, frozenset[str]] = {
    "kick": frozenset({"steam64", "reason"}),
    "ban": frozenset({"steam64", "minutes", "reason"}),
    "unban": frozenset({"guid"}),
    "bans_list": frozenset(),
    # BRIEF v2.1 §1: lectura de ficheros del agente. Solo las encola NexoBot.
    "fs_list": frozenset({"path"}),
    "fs_search": frozenset({"path", "text", "glob"}),
    "fs_read": frozenset({"path", "offset", "limit"}),
    # BRIEF v2.1 §2: inventario del jugador (el agente lee su propio perfil).
    "inventory_photo": frozenset({"steam64"}),
    "inventory_snapshot": frozenset({"steam64"}),
}

#: Args opcionales de las órdenes de lectura: valor por defecto si no llegan.
COMMAND_OPTIONAL_ARGS: dict[str, dict[str, Any]] = {
    "fs_search": {"glob": "*"},
    "fs_read": {"offset": 0, "limit": 65536},
}

#: Tope de `fs_read` en el central (el mismo que impone el agente).
MAX_FS_READ_BYTES = 65536
#: Órdenes que **nunca** se piden desde la API de usuarios (BRIEF §1).
BOT_ONLY_KINDS: frozenset[str] = frozenset({"fs_list", "fs_search", "fs_read"})
#: Órdenes cuya `data` lleva una foto de inventario (profundidad acotada).
INVENTORY_KINDS: frozenset[str] = frozenset({"inventory_photo", "inventory_snapshot"})

#: Permiso del panel que hace falta para consultar/emitir cada tipo de orden.
COMMAND_PERMS: dict[str, str] = {
    "kick": "players.kick",
    "ban": "players.ban",
    "unban": "players.ban",
    "bans_list": "players.ban",
    # El estado de una orden `fs_*` solo interesa a quien usa el chat.
    "fs_list": "chat.use",
    "fs_search": "chat.use",
    "fs_read": "chat.use",
    # Inventario: leer el estado de una orden pide lo mismo que pedirla.
    "inventory_photo": "inventory.view",
    "inventory_snapshot": "inventory.view",
}

MAX_BAN_MINUTES = 5_256_000

#: Antigüedad con la que se purga de memoria una orden terminada o caducada.
PURGE_AFTER_SECONDS = 600.0

STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_EXPIRED = "expired"


class InvalidCommand(ValueError):
    """El `kind` o los `args` no encajan con la lista cerrada del contrato."""


def iso_utc(epoch: float) -> str:
    """ISO 8601 UTC con `Z` (el formato de `issued_at`/`expires_at`)."""
    return dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


@dataclass
class Command:
    """Una orden en la cola. `created`/`expires` son epoch; el JSON usa ISO."""

    id: str
    server_id: str
    kind: str
    args: dict[str, Any]
    issued_by: str
    created: float
    expires: float
    status: str = STATUS_PENDING
    result: dict[str, Any] | None = None
    #: Instante en que la orden terminó (o venció); `None` mientras está pendiente.
    settled: float | None = None

    def public(self) -> dict[str, Any]:
        """Forma que recibe el agente (`tests/fixtures/agent/commands.json`)."""
        return {
            "id": self.id,
            "kind": self.kind,
            "args": dict(self.args),
            "issued_by": self.issued_by,
            "issued_at": iso_utc(self.created),
            "expires_at": iso_utc(self.expires),
        }

    def state(self) -> dict[str, Any]:
        """Forma que da `GET /api/servers/{id}/commands/{cid}`."""
        item = self.public()
        item.update(
            {
                "server_id": self.server_id,
                "status": self.status,
                "result": None if self.result is None else dict(self.result),
            }
        )
        return item


def validate_args(kind: str, args: dict[str, Any] | None) -> dict[str, Any]:
    """Comprueba `kind` y `args` contra la lista cerrada; devuelve una copia.

    La identidad (`steam64`) se valida aquí porque es lo que el agente no puede
    resolver si llega mal; `reason` y `minutes` los vuelve a revisar el agente.
    """
    if kind not in COMMAND_ARGS:
        raise InvalidCommand(f"kind desconocido: {kind!r}")
    expected = COMMAND_ARGS[kind]
    provided = set((args or {}).keys())
    missing = sorted(expected - provided - set(COMMAND_OPTIONAL_ARGS.get(kind, {})))
    extra = sorted(provided - expected)
    if missing or extra:
        raise InvalidCommand(
            f"args de {kind!r} inválidos (faltan {missing or '-'}, sobran {extra or '-'})"
        )
    clean = dict(args or {})
    for name, default in COMMAND_OPTIONAL_ARGS.get(kind, {}).items():
        clean.setdefault(name, default)
    if "steam64" in expected:
        text = str(clean["steam64"] if clean.get("steam64") is not None else "").strip()
        if not STEAM64_RE.fullmatch(text):
            raise InvalidCommand(f"steam64 inválido: {clean.get('steam64')!r}")
        clean["steam64"] = text
    if "guid" in expected:
        text = str(clean["guid"] or "").strip().lower()
        if len(text) != 32 or any(char not in "0123456789abcdef" for char in text):
            raise InvalidCommand(f"guid inválido (32 hex): {clean['guid']!r}")
        clean["guid"] = text
    if "minutes" in expected:
        value = clean["minutes"]
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            value = int(value.strip())
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int):
            raise InvalidCommand("minutes debe ser un entero entre 0 y 5256000")
        if value < 0 or value > MAX_BAN_MINUTES:
            raise InvalidCommand(f"minutes fuera de rango [0, {MAX_BAN_MINUTES}]: {value}")
        clean["minutes"] = value
    if "reason" in expected:
        value = clean.get("reason")
        clean["reason"] = "" if value is None else str(value)
    if kind in BOT_ONLY_KINDS:
        _check_fs_args(kind, clean)
    return clean


def _check_fs_args(kind: str, args: dict[str, Any]) -> None:
    """Validación de los args de lectura (§1) en el central, antes de encolar.

    El agente los vuelve a revisar; aquí solo se rechaza lo que no tiene forma
    para no meter basura en la cola (y para que un fallo de NexoBot no llegue
    al agente como una orden rara).
    """
    path = args.get("path")
    if not isinstance(path, str) or len(path) > 4096 or "\x00" in path:
        raise InvalidCommand(f"path inválido en {kind!r}")
    if kind == "fs_search":
        text = args.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise InvalidCommand("text de fs_search inválido (1–500 caracteres)")
        glob = args.get("glob")
        if not isinstance(glob, str) or not glob.strip() or len(glob) > 200:
            raise InvalidCommand("glob de fs_search inválido")
    if kind == "fs_read":
        offset = args.get("offset")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise InvalidCommand("offset de fs_read inválido (entero >= 0)")
        limit = args.get("limit")
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
            or limit > MAX_FS_READ_BYTES
        ):
            raise InvalidCommand(f"limit de fs_read inválido (1–{MAX_FS_READ_BYTES})")


def _checked_inventory_data(data: Any) -> tuple[dict[str, Any], str]:
    """`data` de una orden de inventario, con la profundidad de la foto acotada.

    El `outbox` lo escribe el mod y el agente lo reenvía tal cual: un documento
    de 900 niveles tumbaba `scrub_positions` y el `json.dumps` de la respuesta
    con un 500. Aquí se descarta como `bad_data` antes de guardarlo en la cola
    (revisión de Neon, P1 #6). Las claves extra del mod se conservan mientras
    la profundidad quepa, así que un vehículo nuevo sigue llegando a la ficha.
    """
    if not isinstance(data, dict):
        return {}, ""
    photo = data.get("photo")
    if photo is None:
        return data, ""
    try:
        inventory.check_json_depth(photo)
    except inventory.SnapshotDataError as exc:
        return {}, str(exc)
    return data, ""


class CommandQueue:
    """Órdenes por servidor con long-poll, TTL y resultados idempotentes."""

    def __init__(self, spec: CentralSpec, clock=time.time) -> None:
        self.spec = spec
        self._clock = clock
        self._cond = threading.Condition()
        self._commands: dict[str, Command] = {}
        self._pending: dict[str, list[str]] = {server.id: [] for server in spec.servers}

    # -- emisión ----------------------------------------------------------
    def submit(
        self,
        server_id: str,
        kind: str,
        args: dict[str, Any] | None,
        issued_by: str = "",
    ) -> Command:
        """Encola una orden. Lanza `InvalidCommand` si no encaja con el contrato."""
        clean = validate_args(kind, args)
        now = float(self._clock())
        command = Command(
            id="c_" + uuid.uuid4().hex,
            server_id=server_id,
            kind=kind,
            args=clean,
            issued_by=str(issued_by or ""),
            created=now,
            expires=now + float(self.spec.command_ttl_seconds),
        )
        with self._cond:
            self._commands[command.id] = command
            self._pending.setdefault(server_id, []).append(command.id)
            self._cond.notify_all()
        return command

    # -- entrega al agente -------------------------------------------------
    def wait_commands(self, server_id: str, wait: float) -> list[dict[str, Any]]:
        """Long-poll: órdenes pendientes de ese servidor, o [] al vencer `wait`."""
        try:
            remaining = max(0.0, min(float(wait), COMMAND_WAIT_MAX))
        except (TypeError, ValueError):
            remaining = 0.0
        deadline = time.monotonic() + remaining
        with self._cond:
            while True:
                self._expire_locked()
                pending = [
                    self._commands[cid].public()
                    for cid in self._pending.get(server_id, [])
                    if self._commands[cid].status == STATUS_PENDING
                ]
                if pending:
                    return pending
                left = deadline - time.monotonic()
                if left <= 0:
                    return []
                self._cond.wait(left)

    # -- resultados --------------------------------------------------------
    def record_results(self, server_id: str, results: list[Any]) -> int:
        """Guarda resultados. Ignora ids desconocidos o ya terminados (idempotente)."""
        stored = 0
        with self._cond:
            self._expire_locked()
            now = float(self._clock())
            for item in results:
                if not isinstance(item, dict):
                    continue
                cid = str(item.get("id") or "")
                command = self._commands.get(cid)
                if command is None or command.server_id != server_id:
                    continue
                if command.result is not None:
                    continue
                data = item.get("data")
                ok = bool(item.get("ok"))
                detail = str(item.get("detail") or "")
                if ok and command.kind in INVENTORY_KINDS:
                    data, problem = _checked_inventory_data(data)
                    if problem:
                        ok, detail, data = False, f"bad_data: {problem}", {}
                command.result = {
                    "ok": ok,
                    "detail": detail,
                    "data": data if isinstance(data, dict) else {},
                }
                command.status = STATUS_DONE
                command.settled = now
                stored += 1
            if stored:
                self._cond.notify_all()
        return stored

    # -- consulta ----------------------------------------------------------
    def wait_result(self, command_id: str, timeout: float) -> dict[str, Any] | None:
        """Espera el resultado hasta `timeout` segundos; None si no llega."""
        try:
            remaining = max(0.0, float(timeout))
        except (TypeError, ValueError):
            remaining = 0.0
        deadline = time.monotonic() + remaining
        with self._cond:
            while True:
                self._expire_locked()
                command = self._commands.get(command_id)
                if command is None:
                    return None
                if command.result is not None:
                    return command.state()
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)

    def get(self, command_id: str) -> dict[str, Any] | None:
        with self._cond:
            self._expire_locked()
            command = self._commands.get(command_id)
            return None if command is None else command.state()

    # -- vencimiento y purga -----------------------------------------------
    def _expire_locked(self) -> None:
        """Marca `expired` las órdenes cuya hora ya pasó (sin resultado) y purga
        las terminadas o caducadas hace más de `PURGE_AFTER_SECONDS`.

        Sin la purga, cada `fs_read` de 64 KiB se queda en RAM para siempre y
        se recorre en cada `wait_commands`/`wait_result` (BRIEF §A10).
        """
        now = float(self._clock())
        changed = False
        for command in self._commands.values():
            if command.status != STATUS_PENDING or now < command.expires:
                continue
            command.status = STATUS_EXPIRED
            # Cuenta desde que venció, no desde que alguien se dio cuenta.
            command.settled = min(now, float(command.expires))
            command.result = {"ok": False, "detail": "expired", "data": {}}
            changed = True
        if self._purge_locked(now):
            changed = True
        if changed:
            self._cond.notify_all()

    def _purge_locked(self, now: float) -> bool:
        """Quita de `_commands`/`_pending` lo terminado hace >10 minutos."""
        stale = [
            cid
            for cid, command in self._commands.items()
            if command.settled is not None and now - float(command.settled) > PURGE_AFTER_SECONDS
        ]
        if not stale:
            return False
        dropped = set(stale)
        for cid in stale:
            self._commands.pop(cid, None)
        for server_id, ids in list(self._pending.items()):
            kept = [cid for cid in ids if cid not in dropped]
            if len(kept) != len(ids):
                self._pending[server_id] = kept
        return True


def command_perm(kind: str) -> str:
    """Permiso que exige el `kind` (p. ej. `players.kick`)."""
    return COMMAND_PERMS.get(kind, "players.ban")
