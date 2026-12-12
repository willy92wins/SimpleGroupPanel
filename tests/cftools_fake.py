"""Servidor HTTP falso de CFTools para los tests (BRIEF v2.1 §4).

Ningún test habla con la API real: este servidor escucha en `127.0.0.1` y sus
respuestas se construyen **desde `CFTOOLS-SHAPES.json`** (la forma medida de
la API), con valores y cuentas sintéticas. Añade lo que el JSON no mide:

- `GET /v1/banlist/{id}/bans` responde **500 `unexpected-error`** por defecto,
  igual que hoy en producción; los tests que necesitan la forma de un ban lo
  activan a mano (`bans_broken = False`).
- fallos inyectables por ruta (`fail_once`), token vencido
  (`403 expired-token`) y 429 con `Retry-After`.

No guarda nada en disco ni abre conexiones hacia fuera.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
SHAPES_PATH = ROOT / "tests" / "fixtures" / "cftools-shapes.json"


def load_shapes() -> dict[str, Any]:
    """`CFTOOLS-SHAPES.json` tal cual; `{}` si no está (no rompe la suite)."""
    try:
        loaded = json.loads(SHAPES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


SHAPES = load_shapes()


def shape(key: str) -> Any:
    return SHAPES.get(key)


def first_item(node: Any) -> Any:
    """Primer elemento real de una lista de la forma (salta las marcas `len=N`)."""
    if isinstance(node, list):
        for item in node:
            if isinstance(item, str) and item.startswith("len="):
                continue
            return item
        return None
    return node


def materialize(node: Any) -> Any:
    """Convierte una forma (`"int"`, `"str"`, `"len=N"`…) en un valor concreto."""
    if isinstance(node, dict):
        return {
            str(key): materialize(value)
            for key, value in node.items()
            if not str(key).startswith("len=")
        }
    if isinstance(node, list):
        template = first_item(node)
        return [] if template is None else [materialize(template)]
    if node == "str":
        return "texto"
    if node == "int":
        return 1
    if node == "float":
        return 1.5
    if node == "bool":
        return True
    if node == "{...}":
        return {}
    return node


def _non_empty_leaderboard_shape() -> Any:
    """La primera forma de ranking con filas (sin nombrar servidores reales)."""
    for key, value in SHAPES.items():
        if not str(key).startswith("leaderboard") or not isinstance(value, dict):
            continue
        rows = value.get("leaderboard")
        if isinstance(rows, list) and first_item(rows) is not None:
            return first_item(rows)
    return {}


#: `cftools_id` sintéticos (24 hex, como los de CFTools).
CID = "0123456789abcdef01234567"
CID_OTHER = "fedcba9876543210fedcba98"
CID_ABSENT = "aaaaaaaaaaaaaaaaaaaaaaaa"

#: Fechas sintéticas, siempre en el futuro para los tests.
LATER = "2031-06-01T10:00:00Z"
CREATED = "2029-01-02T03:04:05Z"


def whitelist_entry(
    cftools_id: str,
    *,
    comment: str = "nota interna",
    expires_at: str | None = None,
    from_api: bool = True,
) -> dict[str, Any]:
    """Entrada de whitelist/cola con la forma medida (desde el JSON)."""
    entry = materialize(first_item((shape("whitelist") or {}).get("entries")) or {})
    entry["user"] = {"cftools_id": cftools_id}
    entry["creator"] = {"cftools_id": CID_OTHER}
    entry["created_at"] = CREATED
    entry["updated_at"] = CREATED
    entry["meta"] = {
        "comment": comment,
        "expiration": expires_at,
        "from_api": from_api,
    }
    entry["uuid"] = f"uuid-{cftools_id}"
    return entry


def ban_entry(
    ban_id: str,
    identifier: str,
    *,
    reason: str = "baneo de prueba",
    expires_at: str | None = LATER,
    created_at: str = CREATED,
) -> dict[str, Any]:
    """Ban con la forma del SDK (no medida: el lector es tolerante)."""
    return {
        "ban_id": ban_id,
        "identifier": identifier,
        "reason": reason,
        "expires_at": expires_at,
        "created_at": created_at,
    }


def player_payload(cftools_id: str) -> dict[str, Any]:
    """`player_v2` de la forma medida, con números y armas de prueba."""
    node = materialize(
        first_item((shape("player_v2") or {}).get("<cftools_id>")) or {}
    )
    node.setdefault("game", {}).setdefault("dayz", {})
    dayz = node["game"]["dayz"]
    node["created_at"] = CREATED
    node["updated_at"] = LATER
    node["omega"] = {"name_history": ["Alfa", "Beta"], "playtime": 7200, "sessions": 11}
    dayz["deaths"] = 5
    dayz["environment_deaths"] = 2
    dayz["explosion_deaths"] = 1
    dayz["infected_deaths"] = 4
    dayz["suicides"] = 3
    dayz["kdratio"] = 1.4
    dayz["longest_kill"] = 120.5
    dayz["longest_shot"] = 340.0
    dayz["distance_traveled"] = 12345.6
    dayz["kills"] = {"players": 7, "infected": 3, "animals": 1, "ai": 2}
    dayz["shots"] = {
        "fired": 40,
        "hit": 12,
        "hit_players": 9,
        "hit_infected": 2,
        "hit_animals": 1,
        "hit_vehicles": 0,
    }
    dayz["weapons"] = {
        "aks74u": {
            "kills": 4,
            "hits": 8,
            "damage": 210.5,
            "longest_kill": 40.0,
            "zones": {"head": 1, "torso": 3},
        },
        "ak74": {
            "kills": 9,
            "hits": 22,
            "damage": 400.0,
            "longest_kill": 120.5,
            "zones": {"head": 2, "torso": 5},
        },
        "cz75": {
            "kills": 4,
            "hits": 11,
            "damage": 99.0,
            "longest_kill": 12.0,
            "zones": {"head": 1, "leftarm": 2},
        },
    }
    dayz["zones"] = {"head": 9, "torso": 9, "leftarm": 9}
    return {
        cftools_id: node,
        "identities": {
            "battleye": {"guid": "0" * 32},
            "bohemiainteractive": {"uid": "uid-sintetico"},
            "steam": {"steam64": "76561190000000002"},
        },
        "status": True,
    }


def board_row(index: int, *, name: str, kills: int) -> dict[str, Any]:
    """Fila de ranking desde la forma medida del leaderboard."""
    row = materialize(_non_empty_leaderboard_shape())
    row.update(
        {
            "rank": index,
            "latest_name": name,
            "cftools_id": f"{index:024x}",
            "kills": kills,
            "deaths": 3,
            "kdratio": round(kills / 3, 2),
            "playtime": 3600 * index,
            "longest_kill": 100.0 + index,
            "longest_shot": 200.0 + index,
            "suicides": index,
        }
    )
    return row


class FakeCftools:
    """Estado y despacho del servidor falso (una instancia por test)."""

    def __init__(self) -> None:
        self.token = "tok-cftools-fake"
        self.known: dict[str, str] = {"76561190000000002": CID, "76561190000000003": CID_OTHER}
        self.whitelist: list[dict[str, Any]] = [whitelist_entry(CID, comment="beta")]
        self.priority: list[dict[str, Any]] = []
        self.bans: list[dict[str, Any]] = []
        self.bans_broken = True
        self.board: list[dict[str, Any]] = [
            board_row(1, name="Alfa", kills=9),
            board_row(2, name="Beta", kills=4),
        ]
        self.info = {
            "uptime": 3600,
            "gametime": "12:34:56",
            "restart_schedule": {"next": {"utc": "2031-06-02T04:00:00Z"}},
        }
        #: si se fija, `player_v2` devuelve esto tal cual (pruebas de forma).
        self.player_body: dict[str, Any] | None = None
        #: fallos inyectables: `fail_once("whitelist_get", 500, {...})`.
        self.failures: dict[str, list[tuple[int, dict[str, Any], dict[str, str]]]] = {}
        #: peticiones recibidas: método, ruta, consulta, cuerpo y token.
        self.calls: list[dict[str, Any]] = []
        #: responde `403 expired-token` a las próximas N peticiones con Bearer.
        self.expired_once = 0
        self._lock = threading.Lock()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.owner = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    # -- ciclo de vida ----------------------------------------------------
    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> "FakeCftools":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- utilidades de test ------------------------------------------------
    def fail_once(
        self, key: str, status: int, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> None:
        with self._lock:
            self.failures.setdefault(key, []).append((status, body or {}, headers or {}))

    def _fail(self, key: str) -> tuple[int, dict[str, Any], dict[str, str]] | None:
        with self._lock:
            queue = self.failures.get(key) or []
            return queue.pop(0) if queue else None

    def calls_to(self, method: str, prefix: str) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == method and call["path"].startswith(prefix)]

    # -- despacho ----------------------------------------------------------
    def dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        body: dict[str, Any],
        token: str,
        user_agent: str = "",
    ) -> tuple[int, Any, dict[str, str]]:
        with self._lock:
            self.calls.append(
                {
                    "method": method,
                    "path": path,
                    "query": dict(query),
                    "body": dict(body),
                    "token": token,
                    # La API real exige `User-Agent: <application_id>`.
                    "user_agent": user_agent,
                }
            )
        if path == "/v1/auth/register" and method == "POST":
            failure = self._fail("register")
            if failure:
                return failure
            if not body.get("application_id") or not body.get("secret"):
                return 403, {"error": "no-grant", "status": False}, {}
            return 200, {"token": self.token}, {}

        if token != self.token:
            return 403, {"error": "no-grant", "status": False}, {}
        if self.expired_once > 0:
            with self._lock:
                if self.expired_once > 0:
                    self.expired_once -= 1
            return 403, {"error": "expired-token", "status": False}, {}

        if method == "GET" and path == "/v1/users/lookup":
            failure = self._fail("lookup")
            if failure:
                return failure
            cftools_id = self.known.get(str(query.get("identifier") or ""))
            if cftools_id is None:
                return 404, {"error": "not-found", "status": False}, {}
            return 200, {"cftools_id": cftools_id}, {}

        matched = re.fullmatch(r"/v2/server/([0-9a-fA-F-]+)/player", path)
        if method == "GET" and matched:
            failure = self._fail("player")
            if failure:
                return failure
            if self.player_body is not None:
                return 200, self.player_body, {}
            cftools_id = str(query.get("cftools_id") or "")
            return 200, player_payload(cftools_id), {}

        matched = re.fullmatch(r"/v1/server/([0-9a-fA-F-]+)/leaderboard", path)
        if method == "GET" and matched:
            failure = self._fail("leaderboard")
            if failure:
                return failure
            limit = max(1, min(int(query.get("limit") or 25), 100))
            return 200, {"leaderboard": self.board[:limit], "status": True}, {}

        matched = re.fullmatch(r"/v1/server/([0-9a-fA-F-]+)/info", path)
        if method == "GET" and matched:
            failure = self._fail("info")
            if failure:
                return failure
            return (
                200,
                {"server": {"gameserver": {"runtime": dict(self.info)}}, "status": True},
                {},
            )

        matched = re.fullmatch(r"/v1/server/([0-9a-fA-F-]+)/(whitelist|queuepriority)", path)
        if matched:
            kind = matched.group(2)
            listing = self.whitelist if kind == "whitelist" else self.priority
            if method == "GET":
                failure = self._fail(f"{'whitelist' if kind == 'whitelist' else 'priority'}_get")
                if failure:
                    return failure
                return 200, {"entries": listing, "status": True}, {}
            failure = self._fail(f"{'whitelist' if kind == 'whitelist' else 'priority'}_write")
            if failure:
                return failure
            if method == "POST":
                cftools_id = str(body.get("cftools_id") or "")
                if not cftools_id:
                    return 400, {"error": "bad-request", "status": False}, {}
                listing.append(
                    whitelist_entry(
                        cftools_id,
                        comment=str(body.get("comment") or ""),
                        expires_at=body.get("expires_at"),
                        from_api=False,
                    )
                )
                return 204, None, {}
            if method == "DELETE":
                cftools_id = str(query.get("cftools_id") or "")
                listing[:] = [
                    item
                    for item in listing
                    if str((item.get("user") or {}).get("cftools_id") or "") != cftools_id
                ]
                return 204, None, {}

        matched = re.fullmatch(r"/v1/banlist/([0-9a-fA-F-]+)/bans", path)
        if matched:
            if method == "GET":
                failure = self._fail("bans_get")
                if failure:
                    return failure
                if self.bans_broken:
                    return 500, {"error": "unexpected-error", "status": False}, {}
                return 200, {"bans": list(self.bans), "status": True}, {}
            if method == "POST":
                failure = self._fail("bans_write")
                if failure:
                    return failure
                if not body.get("identifier") or body.get("format") != "cftools_id":
                    return 400, {"error": "bad-request", "status": False}, {}
                self.bans.append(
                    ban_entry(
                        f"ban{len(self.bans) + 1}",
                        str(body.get("identifier")),
                        reason=str(body.get("reason") or ""),
                        expires_at=body.get("expires_at"),
                    )
                )
                return 204, None, {}
            if method == "DELETE":
                failure = self._fail("bans_delete")
                if failure:
                    return failure
                ban_id = str(query.get("ban_id") or "")
                self.bans[:] = [item for item in self.bans if item.get("ban_id") != ban_id]
                return 204, None, {}

        return 404, {"error": "not-found", "status": False}, {}


class _Handler(BaseHTTPRequestHandler):
    """Handler mínimo: JSON y 204 sin cuerpo, silencio en la salida de pytest."""

    def do_GET(self) -> None:  # noqa: N802 - nombre del protocolo
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def _handle(self, method: str) -> None:
        owner: FakeCftools = self.server.owner  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        query = {key: values[0] for key, values in parse_qs(parsed.query).items() if values}
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        body: dict[str, Any] = {}
        if raw:
            try:
                loaded = json.loads(raw.decode("utf-8"))
                body = loaded if isinstance(loaded, dict) else {}
            except (ValueError, UnicodeDecodeError):
                body = {}
        header = str(self.headers.get("Authorization") or "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        user_agent = str(self.headers.get("User-Agent") or "")
        status, payload, headers = owner.dispatch(
            method, parsed.path, query, body, token, user_agent
        )

        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        if payload is None:
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        encoded = json.dumps(payload).encode("utf-8")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - firma del protocolo
        pass


@contextlib.contextmanager
def fake_cftools() -> Iterator[FakeCftools]:
    server = FakeCftools()
    try:
        yield server
    finally:
        server.close()
