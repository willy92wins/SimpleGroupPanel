"""Mod falso del canal de admin (`docs/ADMIN-QUEUE.md` v1 y v2), para tests.

Procesa `inbox/*.json` contra un dict de grupos / jugadores y deja `outbox/` +
`status.json`, con el comportamiento del mod real. Por defecto habla contrato
v2 (`m_Version: 2` + `m_Actions`); `version=1` reproduce un mod antiguo para
probar el 409 de inventario. Las órdenes v1 se siguen aceptando en modo v2,
igual que el mod real.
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
            "path": [{"slot": "Shoulder"}],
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
                            "path": [{"slot": "Shoulder"}, {"cargo": [0, 2]}],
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
                    "path": [{"slot": "Shoulder"}, {"slot": "Mag"}],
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
    ):
        self.profile = profile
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
        self.executed: list[dict] = []
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        adminqueue.inbox_dir(profile).mkdir(parents=True, exist_ok=True)
        adminqueue.outbox_dir(profile).mkdir(parents=True, exist_ok=True)
        self.heartbeat()

    # -- latido -----------------------------------------------------------
    def heartbeat(self, age: float = 0.0) -> Path:
        path = adminqueue.status_path(self.profile)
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
            inbox = adminqueue.inbox_dir(self.profile)
            outbox = adminqueue.outbox_dir(self.profile)
            for path in sorted(inbox.glob("*.json"))[:limit]:
                order_id = path.stem
                if (outbox / f"{order_id}.json").exists():  # idempotencia del contrato
                    path.unlink(missing_ok=True)
                    continue
                code, detail, data = self._execute(path, order_id)
                doc: dict[str, Any] = {
                    "m_Version": self.version,
                    "m_Id": order_id,
                    "m_Result": code,
                    "m_Detail": detail,
                }
                if data is not None:
                    doc["m_Data"] = data
                (outbox / f"{order_id}.json").write_text(json.dumps(doc), encoding="utf-8")
                path.unlink(missing_ok=True)
                done.append((order_id, code))
            return done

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

    def _with_padding(self, data: dict[str, Any]) -> dict[str, Any]:
        if self.padding > 0:
            data["padding"] = "x" * self.padding
        return data
