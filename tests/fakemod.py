"""Mod falso del canal de admin (`docs/ADMIN-QUEUE.md` v1, `docs/SPEC-V2.md` v2).

Procesa `inbox/*.json` contra un dict de grupos / jugadores y deja `outbox/` +
`status.json`, con el comportamiento del mod real. Por defecto habla contrato
v2 (`m_Version: 2` + `m_Actions`); `version=1` reproduce un mod antiguo para
probar el 409 de inventario. Las órdenes v1 se siguen aceptando en modo v2,
igual que el mod real.

V2b: `inventory_remove`, `inventory_add` e `inventory_cancel` sobre el
inventario falso del jugador. Si el jugador no está conectado, la orden se
mueve a `pending/<steam64>/<id>.json` y el `outbox` queda en `queued`
(resultado NO final, §1.5); `reconnect` las aplica en orden y reescribe cada
`outbox` con el resultado final.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from sgpanel.sources import adminqueue

GROUP_ID = "grp_167104_167104_96732_000001"
GROUP_NAME = "Nexo"
PLAYER_UID = "76561190000000001"  # m_PlayerUID del mod = identity.GetPlainId() = Steam64

SNAPSHOT_ACTION = adminqueue.SNAPSHOT_ACTION
REMOVE_ACTION = adminqueue.REMOVE_ACTION
ADD_ACTION = adminqueue.ADD_ACTION
CANCEL_ACTION = adminqueue.CANCEL_ACTION
EDIT_ACTIONS = (REMOVE_ACTION, ADD_ACTION)

# §1.5: una pendiente de más de 30 días caduca (`expired`).
PENDING_MAX_AGE_SECONDS = 30 * 86400

# Clases que el mod falso considera inventariables (§1.3). Configurable por
# instancia con `classes=`, como el `CfgVehicles` real.
DEFAULT_CLASSES = (
    "AKM",
    "Ammo_762x39",
    "BandageDressing",
    "Mag_STANAG_30Rnd",
    "PSO1Optic",
    "Rag",
    "WaterBottle",
)


def sample_inventory(steam64: str, name: str = "Dev", source: str | None = None) -> dict[str, Any]:
    """`m_Data` de ejemplo de §1.1: manos con carga y adjunto, y un rifle a la espalda."""
    data: dict[str, Any] = {
        "player": {
            "steam64": steam64,
            "name": name,
            "type": "SurvivorM_Mirek",
            "pos": [6712.5, 142.3, 2510.7],
            "alive": True,
        },
        "taken_at_tick": 123456,
        "hands": {
            "net": [11, 0],
            "path": [{"hands": True}],
            "type": "Mag_STANAG_30Rnd",
            "health01": 0.72,
            "quantity": 22,
            "quantity_max": 30,
            "cargo": {
                "w": 6,
                "h": 8,
                "items": [
                    {
                        "row": 0,
                        "col": 2,
                        "w": 1,
                        "h": 2,
                        "item": {
                            "net": [12, 0],
                            "path": [{"hands": True}, {"cargo": [0, 2]}],
                            "type": "BandageDressing",
                            "quantity": 1,
                            "quantity_max": 1,
                        },
                    }
                ],
            },
            "attachments": [
                {
                    "net": [13, 0],
                    "path": [{"hands": True}, {"slot": "Mag"}],
                    "type": "Mag_STANAG_30Rnd",
                    "slot": "Mag",
                    "health01": 1.0,
                }
            ],
        },
        "attachments": [
            {
                "net": [21, 0],
                "path": [{"slot": "Back"}],
                "type": "AKM",
                "slot": "Back",
                "health01": 0.55,
                "cargo": {
                    "w": 10,
                    "h": 3,
                    "items": [
                        {
                            "row": 0,
                            "col": 0,
                            "w": 2,
                            "h": 2,
                            "item": {
                                "net": [22, 0],
                                "path": [{"slot": "Back"}, {"cargo": [0, 0]}],
                                "type": "Ammo_762x39",
                                "quantity": 60,
                                "quantity_max": 60,
                            },
                        }
                    ],
                },
                "attachments": [
                    {
                        "net": [23, 0],
                        "path": [{"slot": "Back"}, {"slot": "Optic"}],
                        "type": "PSO1Optic",
                        "slot": "Optic",
                    }
                ],
            }
        ],
    }
    if source:
        data["source"] = source
    return data


def photo_inventory(steam64: str, taken_at: float | None = None) -> dict[str, Any]:
    """Foto de §1.5: mismo formato que `m_Data`, marcada como `disconnect`."""
    data = sample_inventory(steam64, source="disconnect")
    if taken_at is not None:
        data["taken_at"] = taken_at
    return data


def realistic_inventory(
    steam64: str,
    name: str = "Dev",
    taken_at: str = "2026-12-12T18:00:00Z",
) -> dict[str, Any]:
    """Foto realista de §1.1, la que ven la ficha y «Mi personaje» del 2.0.

    Manos con un arma y su cargador; ranuras Body, Vest, Back, Legs, Feet y
    Headgear; una mochila con carga 6×7 y objetos de varios tamaños; una lata
    dentro de la chaqueta. `taken_at` es ISO, como lo escribe el mod.
    """
    knife = {
        "net": [131, 0],
        "path": [{"slot": "Back"}, {"cargo": [2, 3]}],
        "type": "KitchenKnife",
        "health01": 0.4,
    }
    return {
        "source": "disconnect",
        "taken_at": taken_at,
        "taken_at_tick": 987654,
        "player": {
            "steam64": steam64,
            "name": name,
            "type": "SurvivorM_Mirek",
            "pos": [6712.5, 142.3, 2510.7],
            "alive": True,
        },
        "hands": {
            "net": [101, 0],
            "path": [{"hands": True}],
            "type": "AKM",
            "health01": 0.83,
            "attachments": [
                {
                    "net": [102, 0],
                    "path": [{"hands": True}, {"slot": "Mag"}],
                    "type": "Mag_AKM_30Rnd",
                    "slot": "Mag",
                    "health01": 1.0,
                    "quantity": 30,
                    "quantity_max": 30,
                }
            ],
        },
        "attachments": [
            {
                "net": [111, 0],
                "path": [{"slot": "Body"}],
                "type": "Jacket_ColorBlack",
                "slot": "Body",
                "health01": 0.9,
                "cargo": {
                    "w": 6,
                    "h": 6,
                    "items": [
                        {
                            "row": 1,
                            "col": 2,
                            "w": 1,
                            "h": 2,
                            "item": {
                                "net": [112, 0],
                                "path": [{"slot": "Body"}, {"cargo": [1, 2]}],
                                "type": "BakedBeansCan",
                                "health01": 1.0,
                                "quantity": 1,
                                "quantity_max": 1,
                            },
                        }
                    ],
                },
            },
            {
                "net": [121, 0],
                "path": [{"slot": "Vest"}],
                "type": "PlateCarrierVest",
                "slot": "Vest",
                "health01": 0.7,
            },
            {
                "net": [122, 0],
                "path": [{"slot": "Back"}],
                "type": "TortillaBag",
                "slot": "Back",
                "health01": 0.65,
                "cargo": {
                    "w": 6,
                    "h": 7,
                    "items": [
                        {
                            "row": 0,
                            "col": 0,
                            "w": 2,
                            "h": 2,
                            "item": {
                                "net": [123, 0],
                                "path": [{"slot": "Back"}, {"cargo": [0, 0]}],
                                "type": "Ammo_762x39",
                                "quantity": 60,
                                "quantity_max": 60,
                            },
                        },
                        {
                            "row": 0,
                            "col": 2,
                            "w": 1,
                            "h": 1,
                            "item": {
                                "net": [124, 0],
                                "path": [{"slot": "Back"}, {"cargo": [0, 2]}],
                                "type": "Rag",
                                "quantity": 3,
                                "quantity_max": 3,
                            },
                        },
                        {
                            "row": 0,
                            "col": 3,
                            "w": 1,
                            "h": 2,
                            "item": {
                                "net": [125, 0],
                                "path": [{"slot": "Back"}, {"cargo": [0, 3]}],
                                "type": "BandageDressing",
                                "health01": 1.0,
                                "quantity": 1,
                                "quantity_max": 1,
                            },
                        },
                        {
                            "row": 2,
                            "col": 0,
                            "w": 3,
                            "h": 2,
                            "item": {
                                "net": [126, 0],
                                "path": [{"slot": "Back"}, {"cargo": [2, 0]}],
                                "type": "FirstAidKit",
                                "health01": 1.0,
                            },
                        },
                        # Segundo objeto en la misma fila que el anterior: 1×3 junto a la caja.
                        {
                            "row": 2,
                            "col": 3,
                            "w": 1,
                            "h": 3,
                            "item": knife,
                        },
                    ],
                },
            },
            {
                "net": [141, 0],
                "path": [{"slot": "Legs"}],
                "type": "CombatPants_Black",
                "slot": "Legs",
                "health01": 0.55,
            },
            {
                "net": [151, 0],
                "path": [{"slot": "Feet"}],
                "type": "CombatBoots_Black",
                "slot": "Feet",
                "health01": 0.45,
            },
            {
                "net": [161, 0],
                "path": [{"slot": "Headgear"}],
                "type": "MotoHelmet_Black",
                "slot": "Headgear",
                "health01": 0.6,
            },
        ],
        "truncated": False,
    }


# -- recorrido del inventario ----------------------------------------------


def iter_items(data: dict[str, Any]):
    """Recorre el inventario y devuelve `(item, parent)` de cada objeto.

    `parent` permite borrarlo: `("hands", data, item)`,
    `("attachments", lista, item)` o `("cargo", celdas, celda)`.
    """

    def visit(item: dict[str, Any], parent: tuple[str, Any, Any]):
        yield item, parent
        cargo = item.get("cargo")
        entries = cargo.get("items") if isinstance(cargo, dict) else None
        if isinstance(entries, list):
            for entry in list(entries):
                child = entry.get("item") if isinstance(entry, dict) else None
                if isinstance(child, dict):
                    yield from visit(child, ("cargo", entries, entry))
        attachments = item.get("attachments")
        if isinstance(attachments, list):
            for child in list(attachments):
                if isinstance(child, dict):
                    yield from visit(child, ("attachments", attachments, child))

    hands = data.get("hands")
    if isinstance(hands, dict):
        yield from visit(hands, ("hands", data, hands))
    attachments = data.get("attachments")
    if isinstance(attachments, list):
        for item in list(attachments):
            if isinstance(item, dict):
                yield from visit(item, ("attachments", attachments, item))


def find_item(
    data: dict[str, Any],
    *,
    net: Any = None,
    path: Any = None,
) -> tuple[dict[str, Any] | None, tuple[str, Any, Any] | None]:
    """Objeto por `net` o por `path` (== estructural) dentro del inventario."""
    for item, parent in iter_items(data):
        if net is not None and item.get("net") == net:
            return item, parent
        if path is not None and item.get("path") == path:
            return item, parent
    return None, None


def remove_item(parent: tuple[str, Any, Any]) -> None:
    kind, holder, node = parent
    if kind == "hands":
        holder["hands"] = None
    elif kind in ("attachments", "cargo"):
        holder.remove(node)


def free_slot(data: dict[str, Any]) -> str:
    used = {item.get("slot") for item in data.get("attachments") or [] if isinstance(item, dict)}
    if "Body" not in used:
        return "Body"
    index = 2
    while f"Body{index}" in used:
        index += 1
    return f"Body{index}"


def free_cell(cargo: dict[str, Any], count: int) -> tuple[int, int] | None:
    width = int(cargo.get("w") or 0)
    height = int(cargo.get("h") or 0)
    if width < 1 or height < 1:
        return None
    col = count % width
    row = count // width
    if row >= height:
        return None
    return row, col


class FakeMod:
    """Procesa `inbox/*.json` contra grupos y jugadores, como el mod real."""

    def __init__(
        self,
        profile: Path,
        groups: dict[str, dict] | None = None,
        poll: int = 5,
        version: int = 2,
        players: dict[str, dict] | None = None,
        actions: list[str] | None = None,
        padding: int = 0,
        classes: list[str] | None = None,
        capacity: int | None = None,
        base: Path | None = None,
    ):
        self.profile = profile
        # `base` = carpeta `admin/` de otro mod del mismo perfil (StorageLogger).
        self.base = base
        self.groups = (
            {GROUP_ID: {"name": GROUP_NAME, "members": [PLAYER_UID]}} if groups is None else groups
        )
        self.poll_seconds = poll
        self.version = version
        # uid -> {"state": "online"|"offline"|"dead", "name": str,
        #         "inventory": dict | None, "photo": dict | None}
        self.players = {} if players is None else players
        self.actions = list(adminqueue.V2_ACTIONS if actions is None else actions)
        self.padding = padding
        # §1.3: clases inventariables y capacidad del contenedor (None = sin tope).
        self.classes = list(DEFAULT_CLASSES if classes is None else classes)
        self.capacity = capacity
        self.executed: list[dict] = []
        self._tick = 123456
        self._next_net = 1000
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        adminqueue.inbox_dir(profile, base).mkdir(parents=True, exist_ok=True)
        adminqueue.outbox_dir(profile, base).mkdir(parents=True, exist_ok=True)
        adminqueue.pending_dir(profile, base).mkdir(parents=True, exist_ok=True)
        self.heartbeat()

    # -- latido -----------------------------------------------------------
    def heartbeat(self, age: float = 0.0) -> Path:
        path = adminqueue.status_path(self.profile, self.base)
        path.parent.mkdir(parents=True, exist_ok=True)
        doc: dict[str, Any] = {"m_Version": self.version, "m_PollSeconds": self.poll_seconds}
        if self.version >= 2:
            doc["m_Actions"] = list(self.actions)
        path.write_text(json.dumps(doc), encoding="utf-8")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    # -- sondeo -----------------------------------------------------------
    def poll_once(self, limit: int = 10) -> list[tuple[str, str]]:
        with self._lock:
            self.heartbeat()
            done: list[tuple[str, str]] = []
            inbox = adminqueue.inbox_dir(self.profile, self.base)
            outbox = adminqueue.outbox_dir(self.profile, self.base)
            for path in sorted(inbox.glob("*.json"))[:limit]:
                order_id = path.stem
                if (outbox / f"{order_id}.json").exists():  # idempotencia del contrato
                    path.unlink(missing_ok=True)
                    continue
                code, detail, data = self._execute(path, order_id)
                self._write_outbox(order_id, code, detail, data)
                path.unlink(missing_ok=True)
                done.append((order_id, code))
            return done

    def _write_outbox(
        self,
        order_id: str,
        code: str,
        detail: str,
        data: dict[str, Any] | None = None,
    ) -> Path:
        """Escribe `outbox/<id>.json` (tmp + rename, como el mod real)."""
        outbox = adminqueue.outbox_dir(self.profile, self.base)
        outbox.mkdir(parents=True, exist_ok=True)
        doc: dict[str, Any] = {
            "m_Version": self.version,
            "m_Id": order_id,
            "m_Result": code,
            "m_Detail": detail,
        }
        if data is not None:
            doc["m_Data"] = data
        target = outbox / f"{order_id}.json"
        temporary = outbox / f"{order_id}.tmp"
        temporary.write_text(json.dumps(doc), encoding="utf-8")
        os.replace(temporary, target)
        return target

    # -- hilo de sondeo (para probar el endpoint que espera) --------------
    def start(self, interval: float = 0.02) -> "FakeMod":
        self.stop()
        stop = threading.Event()
        self._stop = stop

        def run() -> None:
            while not stop.wait(interval):
                try:
                    self.poll_once()
                except OSError:
                    continue

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._stop = None
        self._thread = None

    def __enter__(self) -> "FakeMod":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    # -- ejecución --------------------------------------------------------
    def _execute(self, path: Path, order_id: str) -> tuple[str, str, dict[str, Any] | None]:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "bad_request", "no parsea", None
        if not isinstance(doc, dict):
            return "bad_request", "no es un objeto", None
        if doc.get("m_Id") != order_id:
            return "bad_request", "m_Id no casa con el nombre", None
        action = doc.get("m_Action")
        version = doc.get("m_Version")
        if action in adminqueue.ACTIONS:
            if version != 1:
                return "bad_request", "m_Version", None
            return self._execute_v1(doc)
        if action == SNAPSHOT_ACTION:
            if version != 2:
                return "bad_request", "m_Version", None
            return self._execute_snapshot(doc)
        if action in EDIT_ACTIONS:
            if version != 2:
                return "bad_request", "m_Version", None
            return self._execute_edit(doc)
        if action == CANCEL_ACTION:
            if version != 2:
                return "bad_request", "m_Version", None
            return self._execute_cancel(doc)
        return "bad_request", "acción desconocida", None

    def _execute_v1(self, doc: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        action = doc.get("m_Action")
        group_id = doc.get("m_GroupId")
        uid = doc.get("m_PlayerUid")
        if not isinstance(group_id, str) or not isinstance(uid, str):
            return "bad_request", "faltan campos", None
        group = self.groups.get(group_id)
        if group is None:
            return "unknown_group", f"no existe {group_id}", None
        if action == "dissolve_group":
            del self.groups[group_id]
            self.executed.append(doc)
            return "ok", "grupo disuelto; bandera abandonada", None
        if uid not in group["members"]:
            return "not_member", f"{uid} no es miembro", None
        group["members"].remove(uid)
        self.executed.append(doc)
        return "ok", "miembro fuera del grupo", None

    def _execute_snapshot(self, doc: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        uid = doc.get("m_PlayerUid")
        args = doc.get("m_Args")
        if not isinstance(uid, str) or not isinstance(args, dict):
            return "bad_request", "faltan campos", None
        if not adminqueue.PLAYER_UID_PATTERN.match(uid):
            return "bad_request", "m_PlayerUid inválido", None

        player = self.players.get(uid)
        if player is None:
            return "not_online", "el jugador no está conectado", None
        state = player.get("state", "online")
        if state == "dead":
            return "not_alive", "el jugador está muerto", None
        if state == "offline":
            photo = player.get("photo")
            if not isinstance(photo, dict):
                return "not_online", "sin foto al desconectar", None
            self.executed.append(doc)
            return "ok", "foto al desconectar", self._with_padding(copy.deepcopy(photo))

        inventory = player.get("inventory")
        if inventory is None:
            inventory = sample_inventory(uid, player.get("name", "Dev"))
        elif not isinstance(inventory, dict):
            return "failed", "inventario malformado", None
        self.executed.append(doc)
        return "ok", "inventario en vivo", self._with_padding(copy.deepcopy(inventory))

    # -- edición (§1.2, §1.3, §1.5) ---------------------------------------
    def _execute_edit(self, doc: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        uid = doc.get("m_PlayerUid")
        args = doc.get("m_Args")
        if not isinstance(uid, str) or not isinstance(args, dict):
            return "bad_request", "faltan campos", None
        if not adminqueue.PLAYER_UID_PATTERN.match(uid):
            return "bad_request", "m_PlayerUid inválido", None

        player = self.players.get(uid)
        state = player.get("state", "online") if isinstance(player, dict) else "offline"
        if player is None or state == "offline":
            return self._queue(doc)
        if state == "dead":
            return "not_alive", "el jugador está muerto", None

        data = self._inventory_for(uid)
        if doc.get("m_Action") == REMOVE_ACTION:
            return self._apply_remove(doc, data, args)
        return self._apply_add(doc, data, args)

    def _apply_pending(self, doc: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        """Aplica una orden de la cola sobre un jugador ya reconectado."""
        uid = doc.get("m_PlayerUid")
        args = doc.get("m_Args")
        if not isinstance(uid, str) or not isinstance(args, dict):
            return "bad_request", "faltan campos", None
        data = self._inventory_for(uid)
        if doc.get("m_Action") == REMOVE_ACTION:
            return self._apply_remove(doc, data, args)
        return self._apply_add(doc, data, args)

    def _apply_remove(
        self,
        doc: dict[str, Any],
        data: dict[str, Any],
        args: dict[str, Any],
    ) -> tuple[str, str, dict[str, Any] | None]:
        item_type = args.get("type")
        net = args.get("net")
        path = args.get("path")
        if net is None and path is None:
            return "bad_request", "falta 'net' o 'path'", None
        if net is not None and not (isinstance(net, list) and len(net) == 2):
            return "bad_request", "'net' inválido", None
        item, parent = find_item(data, net=net, path=path)
        if item is None or parent is None:
            return "not_found", "el objeto no está en el inventario del jugador", None
        if item.get("type") != item_type:
            return (
                "type_mismatch",
                f"el objeto es {item.get('type')!r} y se pidió {item_type!r}",
                None,
            )
        remove_item(parent)
        self.executed.append(doc)
        return "ok", "objeto borrado con su contenido", self._snapshot(data)

    def _apply_add(
        self,
        doc: dict[str, Any],
        data: dict[str, Any],
        args: dict[str, Any],
    ) -> tuple[str, str, dict[str, Any] | None]:
        item_type = args.get("type")
        if item_type not in self.classes:
            return "bad_class", f"clase desconocida o no inventariable: {item_type!r}", None
        parent_net = args.get("parent_net")
        parent_path = args.get("parent_path")
        if parent_net is not None and parent_path is not None:
            return "bad_request", "parent_net y parent_path juntos", None

        container: dict[str, Any] | None = None
        if parent_net is not None or parent_path is not None:
            container, _parent = find_item(
                data,
                net=parent_net if parent_net is not None else None,
                path=parent_path if parent_path is not None else None,
            )
            if container is None:
                return "not_found", "el contenedor no está en el inventario del jugador", None
            cargo = container.get("cargo")
            entries = cargo.get("items") if isinstance(cargo, dict) else None
            if not isinstance(entries, list):
                return "no_space", "el contenedor no admite carga", None
            target: list[Any] = entries
        else:
            target = data.setdefault("attachments", [])
            if not isinstance(target, list):
                return "failed", "inventario malformado", None

        if self.capacity is not None and len(target) >= self.capacity:
            return "no_space", f"no cabe: el contenedor admite {self.capacity} objetos", None

        self._next_net += 1
        item: dict[str, Any] = {"net": [self._next_net, 0], "type": item_type}
        quantity = args.get("quantity")
        if isinstance(quantity, int) and quantity > 0:
            item["quantity"] = quantity
            item["quantity_max"] = quantity

        if container is None:
            slot = free_slot(data)
            item["slot"] = slot
            item["path"] = [{"slot": slot}]
            target.append(item)
        else:
            cargo = container["cargo"]
            cell = free_cell(cargo, len(target))
            if cell is None:
                return "no_space", "no queda hueco en la rejilla del contenedor", None
            row, col = cell
            raw_base = container.get("path")
            base: list[Any] = raw_base if isinstance(raw_base, list) else []
            item["path"] = base + [{"cargo": [row, col]}]
            target.append({"row": row, "col": col, "w": 1, "h": 2, "item": item})

        self.executed.append(doc)
        return "ok", "objeto añadido", self._snapshot(data)

    def _execute_cancel(self, doc: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        uid = doc.get("m_PlayerUid")
        args = doc.get("m_Args")
        if not isinstance(uid, str) or not isinstance(args, dict):
            return "bad_request", "faltan campos", None
        target = args.get("id")
        if not adminqueue.valid_id(target):
            return "bad_request", "id de pendiente inválido", None
        pending = adminqueue.pending_dir(self.profile, self.base) / uid / f"{target}.json"
        if not pending.is_file():
            return "not_found", "no existe esa orden pendiente", None
        pending.unlink()
        # El resultado final lo escribe el mod en el outbox de la pendiente.
        self._write_outbox(str(target), "cancelled", "cancelada desde el panel", None)
        self.executed.append(doc)
        return "ok", "orden pendiente cancelada", None

    # -- cola al reconectar (§1.5) ----------------------------------------
    def _queue(self, doc: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        uid = str(doc.get("m_PlayerUid"))
        directory = adminqueue.pending_dir(self.profile, self.base) / uid
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{doc['m_Id']}.json").write_text(json.dumps(doc), encoding="utf-8")
        return "queued", "jugador desconectado: orden en cola", None

    def pending_files(self, uid: str) -> list[Path]:
        """Órdenes que esperan al jugador (para asertos de test)."""
        return sorted((adminqueue.pending_dir(self.profile, self.base) / uid).glob("*.json"))

    def reconnect(
        self,
        uid: str,
        same_character: bool = True,
        now: float | None = None,
    ) -> list[tuple[str, str]]:
        """Reconecta al jugador y aplica sus pendientes en orden (§1.5).

        Por cada pendiente reescribe su `outbox` con el resultado final:
        `expired` si tiene más de 30 días, `not_found` + «character changed» si
        el personaje es nuevo, o el resultado de aplicarla.
        """
        player = self.players.setdefault(uid, {"state": "online", "name": "Dev"})
        player["state"] = "online"
        player.setdefault("inventory", None)
        if not same_character:
            # Personaje nuevo: el inventario anterior ya no existe.
            player["inventory"] = None
        stamp = time.time() if now is None else float(now)
        directory = adminqueue.pending_dir(self.profile, self.base) / uid
        try:
            paths = sorted(directory.glob("*.json"))
        except OSError:
            return []
        results: list[tuple[str, str]] = []
        for path in paths:
            order_id = path.stem
            try:
                age = stamp - path.stat().st_mtime
            except OSError:
                age = 0.0
            if age > PENDING_MAX_AGE_SECONDS:
                code, detail, data = "expired", "pendiente de más de 30 días", None
            elif not same_character:
                code, detail, data = "not_found", "character changed", None
            else:
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    code, detail, data = "bad_request", "no parsea", None
                else:
                    code, detail, data = self._apply_pending(doc)
            self._write_outbox(order_id, code, detail, data)
            path.unlink(missing_ok=True)
            results.append((order_id, code))
        return results

    # -- utilidades --------------------------------------------------------
    def _inventory_for(self, uid: str) -> dict[str, Any]:
        player = self.players.setdefault(uid, {"state": "online", "name": "Dev"})
        inventory = player.get("inventory")
        if not isinstance(inventory, dict):
            inventory = sample_inventory(uid, player.get("name", "Dev"))
            player["inventory"] = inventory
        return inventory

    def _snapshot(self, data: dict[str, Any]) -> dict[str, Any]:
        self._tick += 1
        data["taken_at_tick"] = self._tick
        return self._with_padding(copy.deepcopy(data))

    def _with_padding(self, data: dict[str, Any]) -> dict[str, Any]:
        if self.padding > 0:
            data["padding"] = "x" * self.padding
        return data
