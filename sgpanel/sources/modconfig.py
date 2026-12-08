"""`config.json` del mod en solo lectura (SPEC §4.2)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Campos relevantes para la consola. El mod no relee el fichero en caliente.
FIELDS = (
    "m_ConfigVersion",
    "m_MaxGroupSize",
    "m_TierDeployLimits",
    "m_BuildRadiusMeters",
    "m_TerritoryRadiusMeters",
    "m_InviteDurationSeconds",
    "m_MaxGardenPlotsPerFlag",
    "m_ValidationTickSeconds",
    "m_RecalibrationIntervalSeconds",
    "m_GroupNameMaxLength",
)

NOTE = "El mod carga config.json al arrancar; no hay hot reload: los cambios requieren reiniciar el servidor."


def parse_mod_config(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError("la raíz no es un objeto JSON")
    result: dict[str, Any] = {key: doc[key] for key in FIELDS if key in doc}
    result["hot_reload"] = False
    result["note"] = NOTE
    return result


def read_mod_config(path: str | Path | None) -> dict[str, Any]:
    if path is None:
        return {"available": False, "error": "ruta no configurada", "hot_reload": False, "note": NOTE}
    path = Path(path)
    if not path.exists():
        return {"available": False, "error": f"no existe {path}", "hot_reload": False, "note": NOTE}
    try:
        doc = json.loads(path.read_bytes().decode("utf-8-sig"))
        config = parse_mod_config(doc)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {"available": False, "error": str(exc), "hot_reload": False, "note": NOTE}
    config["available"] = True
    return config
