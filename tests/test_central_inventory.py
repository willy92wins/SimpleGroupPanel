"""Inventario del jugador en el central (BRIEF v2.1 §2).

Congela el contrato de las dos rutas nuevas:

- `GET  /api/servers/{id}/players/{steam64}/inventory` → 200 siempre (foto o
  `null`), 503 si el agente no responde;
- `POST …/inventory/snapshot` → 202 con `order_id`, 409 sin canal, 429 dentro
  de los 30 s;
- política `self` (cuenta propia y alternativas declaradas) sin
  `inventory.view`, `inventory.view` para el resto, 403 fail-closed;
- la foto de una orden de refresco terminada manda sobre la guardada, y
  `pending` dice lo que hay en curso.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from sgpanel import audit, users
from sgpanel.auditmodel import Actor

from .central_helpers import (
    IP,
    OTHER,
    PLAYER,
    T0,
    bearer,
    central_client,
    make_central_config,
    principal,
    post,
)
from .fakemod import realistic_inventory

INVENTORY = "/api/servers/nexo-1/players/{steam64}/inventory"
SNAPSHOT = INVENTORY + "/snapshot"
PHOTO = realistic_inventory(PLAYER)


def _agent(
    ui: TestClient,
    answer,
    *,
    server_id: str = "nexo-1",
    token: str = "tok-machine-a",
) -> threading.Thread:
    """Hilo que hace de agente: recibe órdenes y contesta con `answer`."""
    app = ui.app

    def loop() -> None:
        with TestClient(app, base_url="https://testserver") as agent:
            received = agent.get(
                "/agent/v1/commands",
                params={"server_id": server_id, "wait": 5},
                headers=bearer(token),
            )
            commands = received.json().get("commands") or []
            results = answer(commands) if commands else []
            if results:
                agent.post(
                    "/agent/v1/results",
                    json={"server_id": server_id, "results": results},
                    headers=bearer(token),
                )

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread


def _by_kind(commands: list[dict[str, Any]], by_kind: dict[str, tuple[bool, str, dict]]) -> list[dict]:
    results = []
    for command in commands:
        payload = by_kind.get(str(command.get("kind") or ""))
        if payload is None:
            continue
        ok, detail, data = payload
        results.append({"id": command["id"], "ok": ok, "detail": detail, "data": data})
    return results


def _photo_answer(photo: dict | None = PHOTO, *, source_mod: str | None = "storagelogger", can_refresh: bool = True, taken_at: str | None = "2026-12-12T18:00:00Z"):
    def answer(commands: list[dict[str, Any]]) -> list[dict]:
        return _by_kind(
            commands,
            {
                "inventory_photo": (
                    True,
                    "",
                    {
                        "photo": photo,
                        "source_mod": source_mod,
                        "taken_at": taken_at,
                        "can_refresh": can_refresh,
                    },
                )
            },
        )

    return answer


def _snapshot_answer(ok: bool = True, detail: str = "", photo: dict | None = None):
    def answer(commands: list[dict[str, Any]]) -> list[dict]:
        data: dict[str, Any] = {"photo": photo, "source_mod": "simplegroup", "taken_at": None}
        return _by_kind(
            commands, {"inventory_snapshot": (ok, detail, data if ok else {})}
        )

    return answer


def _send_photo(client, steam64: str = PLAYER) -> Any:
    return client.get(INVENTORY.format(steam64=steam64))


def _declare_alt(cfg, owner: str, alt: str) -> None:
    audit.init_db(cfg.db_path)
    users.init(cfg.db_path)
    users.add_alt(
        cfg.db_path,
        owner,
        alt,
        Actor(steam64=owner, session_id="sess-central", ip=IP),
        T0,
        audit.writer,
    )


# -- GET: lectura -----------------------------------------------------------


def test_own_inventory_without_inventory_view(tmp_path: Path):
    """Política `self`: la cuenta propia lee su inventario sin permisos."""
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    photo = realistic_inventory(PLAYER)
    photo["player"]["pos"] = [6712.5, 142.3, 2510.7]
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _agent(ui, _photo_answer(photo))
        response = _send_photo(ui)
        thread.join(10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "steam64",
        "photo",
        "source_mod",
        "taken_at",
        "can_refresh",
        "pending",
    }
    assert body["steam64"] == PLAYER
    assert body["source_mod"] == "storagelogger"
    assert body["taken_at"] == "2026-12-12T18:00:00Z"
    assert body["can_refresh"] is True
    assert body["pending"] is None
    assert body["photo"]["hands"]["type"] == "AKM"
    assert [item["slot"] for item in body["photo"]["attachments"]] == [
        "Body",
        "Vest",
        "Back",
        "Legs",
        "Feet",
        "Headgear",
    ]
    # La posición propia viaja sin `map.view` (como la ficha propia de 1.x).
    assert body["photo"]["player"]["pos"] == [6712.5, 142.3, 2510.7]


def test_no_photo_is_a_200_with_null(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _agent(ui, _photo_answer(None, source_mod=None, can_refresh=False, taken_at=None))
        response = _send_photo(ui)
        thread.join(10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["photo"] is None
    assert body["source_mod"] is None
    assert body["taken_at"] is None
    assert body["can_refresh"] is False


def test_a_declared_alt_needs_inventory_view(tmp_path: Path):
    """`POST /api/me/alts` es una declaración: no da acceso al inventario.

    Decisión del dueño de producto tras la revisión de Neon (P0): solo el
    Steam64 de la sesión es «propio»; una alternativa pide `inventory.view`,
    como cualquier tercero.
    """
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    _declare_alt(cfg, PLAYER, OTHER)
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        denied = _send_photo(ui, OTHER)

    assert denied.status_code == 403
    assert denied.json() == {"detail": "permiso requerido: inventory.view"}

    cfg = make_central_config(tmp_path / "con-permiso", central={"command_wait_seconds": 5})
    _declare_alt(cfg, PLAYER, OTHER)
    with central_client(cfg, principal("inventory.view", steam64=PLAYER)) as ui:
        thread = _agent(ui, _photo_answer(realistic_inventory(OTHER)))
        response = _send_photo(ui, OTHER)
        thread.join(10)

    assert response.status_code == 200, response.text
    assert response.json()["steam64"] == OTHER


def test_the_alt_position_is_scrubbed_without_map_view(tmp_path: Path):
    """La alternativa es otra cuenta de juego: su `pos` es de un tercero (§8)."""
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    _declare_alt(cfg, PLAYER, OTHER)
    with central_client(cfg, principal("inventory.view", steam64=PLAYER)) as ui:
        thread = _agent(ui, _photo_answer(realistic_inventory(OTHER)))
        response = _send_photo(ui, OTHER)
        thread.join(10)

    assert "pos" not in response.json()["photo"]["player"]

    with central_client(cfg, principal("inventory.view", "map.view", steam64=PLAYER)) as ui:
        thread = _agent(ui, _photo_answer(realistic_inventory(OTHER)))
        with_map = _send_photo(ui, OTHER)
        thread.join(10)
    assert with_map.json()["photo"]["player"]["pos"] == [6712.5, 142.3, 2510.7]


def test_a_third_party_needs_inventory_view(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        response = _send_photo(client, OTHER)

    assert response.status_code == 403
    assert response.json() == {"detail": "permiso requerido: inventory.view"}


def test_a_third_party_with_inventory_view_reads_it(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal("inventory.view", steam64=PLAYER)) as ui:
        thread = _agent(ui, _photo_answer(realistic_inventory(OTHER)))
        response = _send_photo(ui, OTHER)
        thread.join(10)

    assert response.status_code == 200, response.text
    assert response.json()["photo"]["player"]["steam64"] == OTHER


def test_a_session_without_perms_is_403(tmp_path: Path):
    """Fail-closed: sin cuenta propia y sin `inventory.view`, 403."""
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64="")) as client:
        response = _send_photo(client, PLAYER)

    assert response.status_code == 403
    assert response.json() == {"detail": "permiso requerido: inventory.view"}


def test_agent_down_is_503(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        response = _send_photo(client)

    assert response.status_code == 503
    assert response.json() == {"detail": "el agente del servidor no responde"}


def test_agent_failure_is_502(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _agent(
            ui,
            lambda commands: _by_kind(
                commands, {"inventory_photo": (False, "inventario: perfil ilegible", {})}
            ),
        )
        response = _send_photo(ui)
        thread.join(10)

    assert response.status_code == 502
    assert "perfil ilegible" in response.json()["detail"]


def test_unknown_steam64_is_400(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        bad = client.get(INVENTORY.format(steam64="1234"))
        bad_post = post(client, SNAPSHOT.format(steam64="1234"))

    assert bad.status_code == 400
    assert bad.json() == {"detail": "Steam64 inválido"}
    assert bad_post.status_code == 400


def test_unknown_server_is_404(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        response = client.get("/api/servers/nope/players/{}/inventory".format(PLAYER))

    assert response.status_code == 404
    assert response.json() == {"detail": "servidor desconocido"}


# -- POST: pedir una foto nueva ---------------------------------------------


def test_refresh_returns_202_and_is_audited(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _agent(ui, _snapshot_answer(photo=realistic_inventory(PLAYER)))
        response = post(ui, SNAPSHOT.format(steam64=PLAYER))
        thread.join(10)

    assert response.status_code == 202, response.text
    order_id = response.json()["order_id"]
    assert order_id.startswith("c_")

    rows = audit.query(cfg.db_path, action="inventory_snapshot")
    assert len(rows) == 1
    row = rows[0]
    assert row["server_id"] == "nexo-1"
    assert row["target"] == PLAYER
    assert row["steam64"] == PLAYER
    assert row["result"] == "queued"
    assert order_id in row["detail"]


def test_refresh_without_a_channel_is_409(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    detail = "no_channel: no hay canal de inventario (simplegroup: canal inactivo)"
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _agent(ui, _snapshot_answer(ok=False, detail=detail))
        response = post(ui, SNAPSHOT.format(steam64=PLAYER))
        thread.join(10)
        no_audit = audit.query(cfg.db_path, action="inventory_snapshot")

        # Un 409 no consume el turno de 30 s: nada llegó a pedirse.
        retry_thread = _agent(ui, _snapshot_answer(photo=PHOTO))
        retry = post(ui, SNAPSHOT.format(steam64=PLAYER))
        retry_thread.join(10)

    assert response.status_code == 409
    assert response.json() == {
        "detail": "no hay canal de inventario (simplegroup: canal inactivo)"
    }
    assert no_audit == []
    # El 409 gasta el turno de 30 s: un bucle de POST no puede sondear el canal
    # a coste cero (revisión de Neon, P1 #3).
    assert retry.status_code == 429, retry.text
    assert audit.query(cfg.db_path, action="inventory_snapshot") == []


def test_refresh_twice_within_30_seconds_is_429(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        first_thread = _agent(ui, _snapshot_answer(photo=PHOTO))
        first = post(ui, SNAPSHOT.format(steam64=PLAYER))
        first_thread.join(10)
        second = post(ui, SNAPSHOT.format(steam64=PLAYER))

    assert first.status_code == 202, first.text
    assert second.status_code == 429
    assert "30 s" in second.json()["detail"]
    # Una sola orden emitida: el límite corta antes de encolar.
    assert len(audit.query(cfg.db_path, action="inventory_snapshot")) == 1


def test_refresh_requires_csrf(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        response = client.post(SNAPSHOT.format(steam64=PLAYER), json={})

    assert response.status_code == 403
    assert response.json() == {"detail": "token CSRF inválido o ausente"}
    assert audit.query(cfg.db_path, action="inventory_snapshot") == []


def test_a_third_party_cannot_refresh_without_inventory_view(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        response = post(client, SNAPSHOT.format(steam64=OTHER))

    assert response.status_code == 403
    assert audit.query(cfg.db_path, action="inventory_snapshot") == []


# -- pending y foto de la orden ---------------------------------------------


def test_a_pending_refresh_is_reported_and_its_photo_wins(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    stored = realistic_inventory(PLAYER, taken_at="2026-12-12T10:00:00Z")
    fresh = realistic_inventory(PLAYER, name="Recién", taken_at="2026-12-12T18:00:00Z")
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        # Sin agente: la orden de refresco se queda en la cola.
        accepted = post(ui, SNAPSHOT.format(steam64=PLAYER))
        order_id = accepted.json()["order_id"]

        thread = _agent(ui, _photo_answer(stored))
        while_pending = _send_photo(ui)
        thread.join(10)

        assert while_pending.json()["pending"] == {
            "order_id": order_id,
            "status": "pending",
        }
        assert while_pending.json()["photo"] == stored

        # Llega la foto del mod: la orden termina y esa foto manda.
        from starlette.testclient import TestClient

        with TestClient(ui.app, base_url="https://testserver") as agent:
            reply = agent.post(
                "/agent/v1/results",
                json={
                    "server_id": "nexo-1",
                    "results": [
                        {
                            "id": order_id,
                            "ok": True,
                            "detail": "",
                            "data": {
                                "photo": fresh,
                                "source_mod": "storagelogger",
                                "taken_at": "2026-12-12T18:00:00Z",
                            },
                        }
                    ],
                },
                headers=bearer("tok-machine-a"),
            )
            assert reply.status_code == 200

        thread = _agent(ui, _photo_answer(stored))
        after = _send_photo(ui)
        thread.join(10)

    body = after.json()
    assert body["pending"] is None
    assert body["photo"]["player"]["name"] == "Recién"
    assert body["taken_at"] == "2026-12-12T18:00:00Z"


def test_the_author_reads_their_own_refresh_command_without_inventory_view(tmp_path: Path):
    """El `order_id` del POST se puede consultar con la misma política `self`."""
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        accepted = post(ui, SNAPSHOT.format(steam64=PLAYER))
        order_id = accepted.json()["order_id"]

        mine = ui.get(f"/api/servers/nexo-1/commands/{order_id}")

        # Una orden sobre otra cuenta sin `inventory.view`: 403.
        other = ui.app.state.central.commands.submit(
            "nexo-1", "inventory_snapshot", {"steam64": OTHER}, issued_by="x"
        )
        ajeno = ui.get(f"/api/servers/nexo-1/commands/{other.id}")

    assert mine.status_code == 200, mine.text
    assert mine.json()["command"]["kind"] == "inventory_snapshot"
    assert mine.json()["command"]["args"]["steam64"] == PLAYER
    assert ajeno.status_code == 403
