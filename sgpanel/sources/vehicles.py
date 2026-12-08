"""`vehicles.json`: vehículos protegidos por grupo (SPEC §4.2)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class VehiclesState:
    status: str  # ok | missing | unreadable
    counts: dict[str, int] = field(default_factory=dict)
    error: str = ""

    @property
    def readable(self) -> bool:
        return self.status == "ok"


def parse_vehicles(doc: Any) -> dict[str, int]:
    if not isinstance(doc, dict):
        raise ValueError("la raíz no es un objeto JSON")
    queues = doc.get("m_Queues") or []
    if not isinstance(queues, list):
        raise ValueError("m_Queues no es una lista")
    counts: dict[str, int] = {}
    for queue in queues:
        if not isinstance(queue, dict):
            continue
        group_id = str(queue.get("m_GroupID", ""))
        vehicles = queue.get("m_Vehicles") or []
        if not group_id or not isinstance(vehicles, list):
            continue
        counts[group_id] = len([v for v in vehicles if isinstance(v, str) and v])
    return counts


def read_vehicles(path: str | Path | None) -> VehiclesState:
    if path is None:
        return VehiclesState(status="missing", error="ruta no configurada")
    path = Path(path)
    if not path.exists():
        return VehiclesState(status="missing", error=f"no existe {path}")
    last_error = ""
    for attempt in range(3):
        try:
            raw = path.read_bytes()
            return VehiclesState(status="ok", counts=parse_vehicles(json.loads(raw.decode("utf-8-sig"))))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            if attempt < 2:
                time.sleep(0.05)
    return VehiclesState(status="unreadable", error=last_error)
