"""Dobles de test del modo agente: panel, central y runner, sin red ni esperas."""

from __future__ import annotations

import copy
import datetime as dt
import json
from types import SimpleNamespace
from typing import Any

from sgpanel.agent.runner import HttpResponse, TransportError
from sgpanel.config import Config
from sgpanel.sources import serverlog as serverlog_source

UTC = dt.timezone.utc


class FakeTailer:
    """`Panel.tailer` mínimo: sin fichero, sin eventos del ADM."""

    def __init__(self) -> None:
        self.latest: dict[str, Any] = {}
        self.polls = 0

    def poll(self, now: float | None = None) -> SimpleNamespace:
        self.polls += 1
        return SimpleNamespace(latest=self.latest)


class FakePanel:
    """Lo que `SnapshotBuilder` y el runner necesitan de un `Panel`."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.serverlog = serverlog_source.ServerLog(zone=UTC)
        self.tailer = FakeTailer()
        self.state: dict[str, Any] = {
            "now": 1_797_014_551.0,
            "health": {
                "groups": {"status": "ok"},
                "server": {"status": "online"},
            },
            "players": [
                {
                    "uid": "uid-1",
                    "steam64": "76561190000000001",
                    "name": "Dev",
                    "dayz_name": "Dev",
                    "steam_name": "DevSteam",
                    "avatar_url": "https://avatars.steamstatic.com/x.jpg",
                    "online": True,
                }
            ],
            "groups": [],
            "incidents": {"open": 1, "seen": 0, "closed": 3},
            "counts": {"players": 1, "groups": 0, "online": 0},
        }
        self.rcon_error = "RCon no disponible en el test"

    def build_state(self) -> dict[str, Any]:
        return copy.deepcopy(self.state)

    def rcon_snapshot(self, force: bool = False) -> tuple[list[Any], str]:
        return [], self.rcon_error

    def online_guids(self) -> set[str] | None:
        """Como `Panel.online_guids`: sin RCon y sin `players.json`, «sin confirmar»."""
        players, error = self.rcon_snapshot()
        return None if error else {player.guid.lower() for player in players}

    def evaluate_incidents(self, now: float | None = None) -> dict[str, Any]:
        return {}


class FakeTransport:
    """Transporte guionizado: responde en orden o lanza lo que se le pida.

    Cada llamada queda en `calls` como `(method, url, body, params)`; `token`
    se guarda aparte en `tokens` para poder comprobar que nunca viaja en el
    cuerpo.
    """

    def __init__(self, responses: list[Any] | None = None) -> None:
        self.responses: list[Any] = list(responses or [])
        self.calls: list[tuple[str, str, Any, Any]] = []
        self.tokens: list[str] = []

    def push(self, *responses: Any) -> None:
        self.responses.extend(responses)

    def request(
        self,
        method: str,
        url: str,
        *,
        token: str,
        body: Any = None,
        params: Any = None,
        timeout: float = 0,
    ) -> HttpResponse:
        self.calls.append((method, url, body, params))
        self.tokens.append(token)
        if not self.responses:
            raise AssertionError(f"FakeTransport sin respuesta para {method} {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(status, json.dumps(payload).encode("utf-8"))


def failing_transport(*, calls: int = 1) -> FakeTransport:
    return FakeTransport([TransportError("sin red") for _ in range(calls)])
