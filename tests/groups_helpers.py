"""Utilidades de los tests de grupos del central: alerta de conectados e historial."""

from __future__ import annotations

from typing import Any

from .central_helpers import TOKEN_A, TOKEN_B, bearer, snapshot_payload
from .chatty_helpers import Clock

GROUP = "grp_91322_91001_40817_000101"
OTHER_GROUP = "grp_91322_91001_77123_000901"
#: Lo que guarda el mod mientras el líder no le pone nombre al grupo.
TEMP = "#TEMP#0001_1234567_421"


def steam(number: int) -> str:
    return f"7656119000000{number:04d}"


def member(number: int, name: str = "", online: bool = True) -> dict[str, Any]:
    return {
        "steam64": steam(number),
        "name": name or f"Lobo {number}",
        "join_uptime_ms": 0,
        "online": online,
    }


def group_row(
    members: list[dict[str, Any]],
    *,
    group_id: str = GROUP,
    name: str = "Los Lobos",
    leader: int | None = None,
    tier: int = 1,
    expires: float = 0,
) -> dict[str, Any]:
    """Fila de `state.groups[]` con la forma que manda el agente."""
    leader_uid = steam(leader) if leader is not None else members[0]["steam64"]
    return {
        "id": group_id,
        "name": name,
        "leader_uid": leader_uid,
        "leader_name": next((m["name"] for m in members if m["steam64"] == leader_uid), ""),
        "members": members,
        "member_count": len(members),
        "members_online": sum(1 for m in members if m["online"]),
        "tier": tier,
        "deployed_count": 0,
        "flag_position": [4500.0, 300.0, 8200.0],
        "flag_expires_at": int(expires),
    }


class SnapshotBench:
    """App central con reloj de test que recibe fotos por la ruta real del agente."""

    def __init__(self, client, cfg, clock: Clock) -> None:
        self.client, self.cfg, self.clock = client, cfg, clock

    @property
    def central(self):
        return self.client.app.state.central

    def snapshot(
        self,
        *groups: dict[str, Any],
        server_id: str = "nexo-1",
        source: str | None = "slplayers",
        status: str = "ok",
        rcon_ok: bool = True,
        sent_at: float | None = None,
        mod_events: Any = None,
        **payload: Any,
    ) -> dict[str, Any]:
        """Manda una foto y devuelve la respuesta del central."""
        sent = self.clock() if sent_at is None else sent_at
        body = snapshot_payload(server_id, groups=list(groups), sent_at=sent, **payload)
        if mod_events is not None:
            body["mod_events"] = mod_events
        health = body["state"]["health"]
        health["groups"]["status"] = status
        health["rcon"]["ok"] = rcon_ok
        if source is not None:
            health["online_source"] = source
        token = TOKEN_A if server_id == "nexo-1" else TOKEN_B
        response = self.client.post("/agent/v1/snapshot", json=body, headers=bearer(token))
        assert response.status_code == 200, response.text
        return response.json()
