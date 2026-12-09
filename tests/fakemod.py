"""Mod falso del canal de admin (docs/ADMIN-QUEUE.md), compartido por tests.

Procesa `inbox/*.json` contra un dict de grupos y deja `outbox/` + `status.json`,
con el mismo comportamiento que `FakeMod` tenía en `tests/test_adminqueue.py`.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from sgpanel.sources import adminqueue

GROUP_ID = "grp_167104_167104_96732_000001"
GROUP_NAME = "Nexo"
PLAYER_UID = "76561190000000001"  # m_PlayerUID del mod = identity.GetPlainId() = Steam64


class FakeMod:
    """Procesa `inbox/*.json` contra un dict de grupos, como el mod real."""

    def __init__(self, profile: Path, groups: dict[str, dict] | None = None, poll: int = 5):
        self.profile = profile
        self.groups = (
            {GROUP_ID: {"name": GROUP_NAME, "members": [PLAYER_UID]}} if groups is None else groups
        )
        self.poll_seconds = poll
        self.executed: list[dict] = []
        adminqueue.inbox_dir(profile).mkdir(parents=True, exist_ok=True)
        adminqueue.outbox_dir(profile).mkdir(parents=True, exist_ok=True)
        self.heartbeat()

    def heartbeat(self, age: float = 0.0) -> Path:
        path = adminqueue.status_path(self.profile)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"m_Version": 1, "m_PollSeconds": self.poll_seconds}), encoding="utf-8")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def poll_once(self, limit: int = 10) -> list[tuple[str, str]]:
        self.heartbeat()
        done: list[tuple[str, str]] = []
        inbox = adminqueue.inbox_dir(self.profile)
        outbox = adminqueue.outbox_dir(self.profile)
        for path in sorted(inbox.glob("*.json"))[:limit]:
            order_id = path.stem
            if (outbox / f"{order_id}.json").exists():  # idempotencia del contrato
                path.unlink(missing_ok=True)
                continue
            code, detail = self._execute(path, order_id)
            (outbox / f"{order_id}.json").write_text(
                json.dumps({"m_Version": 1, "m_Id": order_id, "m_Result": code, "m_Detail": detail}),
                encoding="utf-8",
            )
            path.unlink(missing_ok=True)
            done.append((order_id, code))
        return done

    def _execute(self, path: Path, order_id: str) -> tuple[str, str]:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "bad_request", "no parsea"
        if not isinstance(doc, dict) or doc.get("m_Version") != 1:
            return "bad_request", "m_Version"
        if doc.get("m_Id") != order_id:
            return "bad_request", "m_Id no casa con el nombre"
        action = doc.get("m_Action")
        group_id = doc.get("m_GroupId")
        uid = doc.get("m_PlayerUid")
        if action not in adminqueue.ACTIONS or not isinstance(group_id, str) or not isinstance(uid, str):
            return "bad_request", "faltan campos"
        group = self.groups.get(group_id)
        if group is None:
            return "unknown_group", f"no existe {group_id}"
        if action == "dissolve_group":
            del self.groups[group_id]
            self.executed.append(doc)
            return "ok", "grupo disuelto; bandera abandonada"
        if uid not in group["members"]:
            return "not_member", f"{uid} no es miembro"
        group["members"].remove(uid)
        self.executed.append(doc)
        return "ok", "miembro fuera del grupo"
