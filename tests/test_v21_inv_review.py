"""Arreglos de la revisión de Neon (ronda 1) del inventario del jugador.

Un bloque por hallazgo de `_neon/REVIEW.md`:

- P0: una alternativa declarada no da acceso a datos de juego;
- #2: `GET …/commands/{cid}` solo para quien podría haberlo creado o tiene el
  permiso del tipo, y sin `pos` de terceros sin `map.view`;
- #3: un fallo del mod gasta el turno de 30 s y deja fila `failed`; el 409
  también gasta el turno; el agente consume el `outbox` respondido;
- #4: el Steam64 no acepta `\\n` (regex anclada);
- #5: `status.json` y `outbox` manipulados no tumban ni bloquean al agente;
- #6: la foto no puede anidarse sin límite (`validate_snapshot`, `deepcopy`,
  `scrub_positions`);
- #7: ni la foto ni el canal se leen a través de un junction que salga de la
  carpeta del mod;
- sospecha 1: `status.json` con tope de tamaño;
- sospecha 2: `POST /agent/v1/results` responde 400 y no 500;
- P2: nada de rutas locales en el 409, y una foto vieja no pisa una más nueva.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sgpanel import audit, inventory, users
from sgpanel.agent.commands import CommandExecutor
from sgpanel.auditmodel import Actor
from sgpanel.card import scrub_positions
from sgpanel.config import STEAM64_RE
from sgpanel.sources import adminqueue, inventorysource, snapshots

from .central_helpers import (
    IP,
    OTHER,
    PLAYER,
    T0,
    bearer,
    central_client,
    make_central_config,
    online_player,
    principal,
    post,
    snapshot_payload,
)
from .fakemod import realistic_inventory

INVENTORY = "/api/servers/nexo-1/players/{steam64}/inventory"
SNAPSHOT = INVENTORY + "/snapshot"
CARD = "/api/servers/nexo-1/me/card"

ALT = "76561190000000066"


# -- utilidades -------------------------------------------------------------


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


def _by_kind(commands: list[dict[str, Any]], payloads: dict[str, tuple[bool, str, dict]]) -> list[dict]:
    results = []
    for command in commands:
        payload = payloads.get(str(command.get("kind") or ""))
        if payload is None:
            continue
        ok, detail, data = payload
        results.append({"id": command["id"], "ok": ok, "detail": detail, "data": data})
    return results


def _answer_in_thread(ui, payloads, *, wait: float = 5.0):
    """Hilo que hace de agente: recibe una orden y contesta `payloads`."""
    import threading

    from starlette.testclient import TestClient

    def loop() -> None:
        with TestClient(ui.app, base_url="https://testserver") as agent:
            response = agent.get(
                "/agent/v1/commands",
                params={"server_id": "nexo-1", "wait": wait},
                headers=bearer("tok-machine-a"),
            )
            commands = response.json().get("commands") or []
            results = _by_kind(commands, payloads) if commands else []
            if results:
                agent.post(
                    "/agent/v1/results",
                    json={"server_id": "nexo-1", "results": results},
                    headers=bearer("tok-machine-a"),
                )

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread


def _photo_result(photo: dict | None, *, taken_at: str | None = "2026-12-12T18:00:00Z", ok: bool = True):
    return {
        "inventory_photo": (
            ok,
            "",
            {
                "photo": photo,
                "source_mod": "storagelogger",
                "taken_at": taken_at,
                "can_refresh": True,
            },
        ),
        "inventory_snapshot": (
            ok,
            "",
            {
                "order_id": "a" * 32,
                "mod": "storagelogger",
                "source_mod": "storagelogger",
                "photo": photo,
                "taken_at": taken_at,
                "pending": False,
            },
        ),
    }


def _profile(tmp_path: Path, *, poll: int = 5, actions=("inventory_snapshot",), version: int = 2, when: float | None = None):
    profile = tmp_path / "profile"
    base = profile / "StorageLogger" / "admin"
    base.mkdir(parents=True)
    _write_status(base, poll=poll, actions=actions, version=version, when=when)
    return profile, base


def _write_status(base: Path, *, poll: int = 5, actions=("inventory_snapshot",), version: int = 2, when: float | None = None) -> Path:
    path = base / "status.json"
    doc: dict[str, Any] = {"m_Version": version, "m_PollSeconds": poll}
    if version >= 2:
        doc["m_Actions"] = list(actions)
    if not isinstance(poll, int) or isinstance(poll, bool):
        doc["m_PollSeconds"] = poll
    path.write_text(json.dumps(doc), encoding="utf-8")
    stamp = time.time() if when is None else when
    os.utime(path, (stamp, stamp))
    return path


def _executor(profile: Path, tmp_path: Path) -> CommandExecutor:
    cfg = SimpleNamespace(
        dayz=SimpleNamespace(profile_dir=profile, server_dir=profile),
        db_path=tmp_path / "agent.db",
    )
    # Dentro de la ventana `issued_at`/`expires_at` de `_command` (2026-12-12).
    return CommandExecutor(cfg, clock=lambda: 1797069700.0)


def _command(cid: str, kind: str, steam64: str) -> dict[str, Any]:
    return {
        "id": cid,
        "kind": kind,
        "args": {"steam64": steam64},
        "issued_by": PLAYER,
        "issued_at": "2026-12-12T10:00:00Z",
        "expires_at": "2026-12-12T10:10:00Z",
    }


def _nested(depth: int) -> list:
    value: Any = 1
    for _ in range(depth):
        value = [value]
    return value


# -- P0: la alternativa declarada no da datos de juego ---------------------


def test_an_alt_without_inventory_view_is_403(tmp_path: Path):
    """`POST /api/me/alts` es una declaración: no da acceso al inventario."""
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    _declare_alt(cfg, PLAYER, ALT)
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        read = ui.get(INVENTORY.format(steam64=ALT))
        refresh = post(ui, SNAPSHOT.format(steam64=ALT))

    assert read.status_code == 403, read.text
    assert read.json() == {"detail": "permiso requerido: inventory.view"}
    assert refresh.status_code == 403, refresh.text


def test_an_alt_with_inventory_view_reads_the_inventory(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    _declare_alt(cfg, PLAYER, ALT)
    with central_client(cfg, principal("inventory.view", steam64=PLAYER)) as ui:
        thread = _answer_in_thread(ui, _photo_result(realistic_inventory(ALT)))
        response = ui.get(INVENTORY.format(steam64=ALT))
        thread.join(10)

    assert response.status_code == 200, response.text
    assert response.json()["steam64"] == ALT


def test_me_card_hides_the_alt_data_without_players_view(tmp_path: Path):
    """La alternativa se lista por su Steam64, pero sin datos de juego."""
    cfg = make_central_config(tmp_path)
    _declare_alt(cfg, PLAYER, ALT)
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        ui.post(
            "/agent/v1/snapshot",
            json=snapshot_payload(
                "nexo-1",
                players=[
                    online_player(PLAYER, name="Dev"),
                    online_player(ALT, name="Alt", position=[4.0, 5.0, 6.0]),
                ],
            ),
            headers=bearer("tok-machine-a"),
        )
        body = ui.get(CARD).json()

    own, alt = body["accounts"]
    assert [item["steam64"] for item in body["accounts"]] == [PLAYER, ALT]
    assert own["player"]["name"] == "Dev"
    assert alt["player"] is None
    assert alt["hidden"] == "sin permiso"


def test_me_card_shows_the_alt_with_players_view_and_scrubs_its_position(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    _declare_alt(cfg, PLAYER, ALT)
    players = [
        online_player(PLAYER, name="Dev", position=[1.0, 2.0, 3.0]),
        online_player(ALT, name="Alt", position=[4.0, 5.0, 6.0]),
    ]
    with central_client(cfg, principal("players.view", steam64=PLAYER)) as ui:
        ui.post(
            "/agent/v1/snapshot",
            json=snapshot_payload("nexo-1", players=players),
            headers=bearer("tok-machine-a"),
        )
        without_map = ui.get(CARD).json()

    alt = without_map["accounts"][1]
    assert alt["player"]["name"] == "Alt"
    assert "hidden" not in alt
    assert "position" not in alt["player"]["last_event"]

    with central_client(cfg, principal("players.view", "map.view", steam64=PLAYER)) as ui:
        with_map = ui.get(CARD).json()
    assert with_map["accounts"][1]["player"]["last_event"]["position"] == [4.0, 5.0, 6.0]


# -- #2: la orden solo se enseña a quien podría haberla creado -------------


def _seed_command(ui, *, kind: str, steam64: str, issued_by: str, photo: dict | None = None):
    central = ui.app.state.central
    command = central.commands.submit("nexo-1", kind, {"steam64": steam64}, issued_by=issued_by)
    from starlette.testclient import TestClient

    with TestClient(ui.app, base_url="https://testserver") as agent:
        if photo is not None:
            reply = agent.post(
                "/agent/v1/results",
                json={
                    "server_id": "nexo-1",
                    "results": [
                        {
                            "id": command.id,
                            "ok": True,
                            "detail": "",
                            "data": {
                                "order_id": "b" * 32,
                                "source_mod": "storagelogger",
                                "photo": photo,
                                "taken_at": "2026-12-12T18:05:00Z",
                                "pending": False,
                            },
                        }
                    ],
                },
                headers=bearer("tok-machine-a"),
            )
            assert reply.status_code == 200
    return command.id


def test_a_command_of_another_player_is_403_without_permission(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        cid = _seed_command(ui, kind="inventory_snapshot", steam64=OTHER, issued_by=OTHER)
        response = ui.get(f"/api/servers/nexo-1/commands/{cid}")

    assert response.status_code == 403, response.text


def test_a_command_of_another_player_with_inventory_view_scrubs_positions(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    photo = realistic_inventory(OTHER)
    photo["player"]["pos"] = [6712.5, 142.3, 2510.7]
    photo["extra_vehicle"] = {"position": [111.0, 222.0, 333.0]}
    with central_client(cfg, principal("inventory.view", steam64=PLAYER)) as ui:
        cid = _seed_command(ui, kind="inventory_snapshot", steam64=OTHER, issued_by=OTHER, photo=photo)
        response = ui.get(f"/api/servers/nexo-1/commands/{cid}")

    assert response.status_code == 200, response.text
    served = response.json()["command"]["result"]["data"]["photo"]
    assert "pos" not in served["player"]
    assert "position" not in served["extra_vehicle"]


def test_the_author_still_reads_their_own_command_with_pos(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    photo = realistic_inventory(PLAYER)
    photo["player"]["pos"] = [1.0, 2.0, 3.0]
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        cid = _seed_command(ui, kind="inventory_snapshot", steam64=PLAYER, issued_by=PLAYER, photo=photo)
        response = ui.get(f"/api/servers/nexo-1/commands/{cid}")

    assert response.status_code == 200, response.text
    assert response.json()["command"]["result"]["data"]["photo"]["player"]["pos"] == [1.0, 2.0, 3.0]


# -- #3: turno de 30 s y auditoría cuando el mod falla ---------------------


def test_a_mod_failure_spends_the_turn_and_is_audited(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _answer_in_thread(
            ui, {"inventory_snapshot": (False, "mod: not_online", {"order_id": "a" * 32})}
        )
        first = post(ui, SNAPSHOT.format(steam64=PLAYER))
        thread.join(10)
        second = post(ui, SNAPSHOT.format(steam64=PLAYER))

    assert first.status_code == 502, first.text
    assert second.status_code == 429, second.text
    rows = audit.query(cfg.db_path, action="inventory_snapshot")
    assert [row["result"] for row in rows] == ["failed"]
    assert PLAYER in rows[0]["target"]


def test_a_channel_down_spends_the_turn(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    detail = "no_channel: no hay canal de inventario (simplegroup: canal inactivo)"
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _answer_in_thread(ui, {"inventory_snapshot": (False, detail, {})})
        first = post(ui, SNAPSHOT.format(steam64=PLAYER))
        thread.join(10)
        second = post(ui, SNAPSHOT.format(steam64=PLAYER))

    assert first.status_code == 409, first.text
    assert second.status_code == 429, second.text
    # Nada llegó al mod: el 409 no deja fila en auditoría.
    assert audit.query(cfg.db_path, action="inventory_snapshot") == []


# -- #4: Steam64 anclado (sin `\n`) ----------------------------------------


def test_the_steam64_pattern_rejects_a_trailing_newline():
    assert STEAM64_RE.match(PLAYER) is not None
    assert STEAM64_RE.match(PLAYER + "\n") is None
    assert STEAM64_RE.fullmatch(PLAYER + "\n") is None
    assert adminqueue.PLAYER_UID_PATTERN.match(PLAYER + "\n") is None
    assert adminqueue.ID_PATTERN.match("a" * 32 + "\n") is None
    assert adminqueue.GROUP_ID_PATTERN.match("grupo\n") is None
    assert users.ALT_STEAM64_RE.match(PLAYER + "\n") is None
    from sgpanel.central import commands as central_commands

    assert central_commands.STEAM64_RE.match(PLAYER + "\n") is None


@pytest.mark.parametrize("suffix", ["%0A", "%0D"])
def test_a_newline_in_the_steam64_is_400(tmp_path: Path, suffix: str):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal("inventory.view", steam64=PLAYER)) as ui:
        read = ui.get(f"/api/servers/nexo-1/players/{OTHER}{suffix}/inventory")
        refresh = post(ui, f"/api/servers/nexo-1/players/{OTHER}{suffix}/inventory/snapshot")

    assert read.status_code == 400, read.text
    assert refresh.status_code == 400, refresh.text


# -- #5 y sospecha 1: status.json y outbox manipulados ---------------------


def test_a_nested_status_json_does_not_crash_the_agent(tmp_path: Path):
    profile, base = _profile(tmp_path)
    (base / "status.json").write_text("[" * 1500 + "]" * 1500, encoding="utf-8")

    status = adminqueue.channel_status(profile, base=base)
    assert status["alive"] is False
    assert "ilegible" in status["reason"]

    result = _executor(profile, tmp_path).handle(_command("c_nested_status", "inventory_photo", PLAYER))
    assert result["ok"] is True
    assert result["data"]["photo"] is None


def test_a_huge_integer_in_status_json_does_not_crash_the_agent(tmp_path: Path):
    profile, base = _profile(tmp_path)
    (base / "status.json").write_text('{"m_Version": ' + "9" * 5000 + "}", encoding="utf-8")

    status = adminqueue.channel_status(profile, base=base)
    assert status["alive"] is False

    result = _executor(profile, tmp_path).handle(_command("c_huge_int", "inventory_snapshot", PLAYER))
    assert result["ok"] is False
    assert "no_channel" in result["detail"]


def test_a_huge_status_json_is_not_read(tmp_path: Path):
    profile, base = _profile(tmp_path)
    (base / "status.json").write_text("{" + " " * (2 * 1024 * 1024) + "}", encoding="utf-8")

    status = adminqueue.channel_status(profile, base=base)

    assert status["alive"] is False
    assert "tamaño" in status["reason"] or "demasiado" in status["reason"]


def test_an_absurd_poll_interval_is_not_alive_and_does_not_block(tmp_path: Path):
    profile, base = _profile(tmp_path, poll=3600, when=1000.0)

    status = adminqueue.channel_status(profile, base=base, now=1000.0)
    assert status["alive"] is False

    slept: list[float] = []
    t_sim = [1000.0]

    def fake_clock() -> float:
        return t_sim[0]

    def fake_sleep(dt: float) -> None:
        slept.append(dt)
        t_sim[0] += dt

    ok, detail, _data = inventorysource.request_snapshot(
        profile, PLAYER, clock=fake_clock, sleep=fake_sleep, interval=1.0
    )
    assert ok is False
    assert detail.startswith("no_channel")
    assert sum(slept) < 300.0


def test_a_nested_outbox_does_not_crash_the_agent(tmp_path: Path):
    profile, base = _profile(tmp_path)
    outbox = base / "outbox"
    outbox.mkdir()
    order_id = "a" * 32
    (outbox / f"{order_id}.json").write_text("[" * 1500 + "]" * 1500, encoding="utf-8")

    assert adminqueue.read_result(profile, order_id, base=base) is None


# -- #6: profundidad de la foto -------------------------------------------


def test_a_deep_extra_key_is_rejected_by_the_snapshot_validator():
    photo = realistic_inventory(PLAYER)
    photo["extra"] = _nested(700)

    with pytest.raises(inventory.SnapshotDataError):
        inventory.validate_snapshot(photo)


def test_a_deep_saved_photo_is_not_served_and_does_not_crash(tmp_path: Path):
    profile, base = _profile(tmp_path)
    snaps = base / "snapshots"
    snaps.mkdir()
    raw = json.dumps(realistic_inventory(PLAYER))[:-1] + ',"extra":' + ("[" * 700) + "1" + ("]" * 700) + "}"
    (snaps / f"{PLAYER}.json").write_text(raw, encoding="utf-8")

    assert snapshots.read_saved(profile, PLAYER, base=base) is None
    result = _executor(profile, tmp_path).handle(_command("c_deep_photo", "inventory_photo", PLAYER))
    assert result["ok"] is True
    assert result["data"]["photo"] is None


def test_scrub_positions_does_not_recurse_without_limit():
    deep = _nested(5000)
    # No lanza: acota la profundidad de la copia.
    assert scrub_positions(deep) is not None


def test_a_deep_photo_from_the_agent_does_not_break_the_central(tmp_path: Path):
    from starlette.testclient import TestClient

    cfg = make_central_config(tmp_path / "central", central={"command_wait_seconds": 5})
    raw_photo = json.dumps(realistic_inventory(PLAYER))[:-1] + ',"extra":' + ("[" * 920) + "1" + ("]" * 920) + "}"
    with central_client(cfg, principal("inventory.view", steam64=PLAYER)) as ui:
        cid = ui.app.state.central.commands.submit(
            "nexo-1", "inventory_snapshot", {"steam64": OTHER}, issued_by=PLAYER
        ).id
        with TestClient(ui.app, base_url="https://testserver") as agent:
            body = (
                '{"server_id":"nexo-1","results":[{"id":"'
                + cid
                + '","ok":true,"detail":"","data":{"photo":'
                + raw_photo
                + ',"source_mod":"storagelogger","taken_at":"2026-12-12T18:00:00Z"}}]}'
            )
            sent = agent.post(
                "/agent/v1/results",
                content=body.encode("utf-8"),
                headers={**bearer("tok-machine-a"), "Content-Type": "application/json"},
            )
            assert sent.status_code == 200, sent.text
        served = ui.get(f"/api/servers/nexo-1/commands/{cid}")

    assert served.status_code == 200, served.text
    assert served.json()["command"]["result"]["ok"] is False


# -- #7: junction fuera de la carpeta del mod -----------------------------


def _junction(link: Path, target: Path) -> bool:
    if os.name != "nt":
        return False
    done = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True
    )
    return done.returncode == 0


def test_a_snapshot_folder_junction_out_of_the_mod_is_not_followed(tmp_path: Path):
    profile, base = _profile(tmp_path)
    outside = tmp_path / "outside_snapshots"
    outside.mkdir()
    (outside / f"{PLAYER}.json").write_text(json.dumps(realistic_inventory(PLAYER)), encoding="utf-8")
    link = base / "snapshots"
    if not _junction(link, outside):
        pytest.skip("junctions no disponibles en este entorno")

    photo, mod = inventorysource.read_photo(profile, PLAYER)

    assert (photo, mod) == (None, None)


def test_an_admin_folder_junction_out_of_the_mod_is_not_followed(tmp_path: Path):
    profile = tmp_path / "profile"
    outside = tmp_path / "outside_admin"
    outside.mkdir(parents=True)
    (outside / "status.json").write_text(
        json.dumps({"m_Version": 2, "m_PollSeconds": 5, "m_Actions": ["inventory_snapshot"]}),
        encoding="utf-8",
    )
    os.utime(outside / "status.json", (time.time(), time.time()))
    base = profile / "StorageLogger" / "admin"
    base.parent.mkdir(parents=True)
    if not _junction(base, outside):
        pytest.skip("junctions no disponibles en este entorno")

    status = adminqueue.channel_status(profile, base=base)

    assert status["alive"] is False
    assert str(tmp_path) not in status["reason"]
    assert "junction" in status["reason"] or "enlace" in status["reason"]


# -- sospecha 2: el JSON del agente nunca es un 500 -----------------------


def test_a_nested_json_body_on_results_is_400(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    body = '{"server_id":"nexo-1","results":' + ("[" * 2000) + ("]" * 2000) + "}"
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        from starlette.testclient import TestClient

        with TestClient(ui.app, base_url="https://testserver", raise_server_exceptions=False) as agent:
            sent = agent.post(
                "/agent/v1/results",
                content=body.encode("utf-8"),
                headers={**bearer("tok-machine-a"), "Content-Type": "application/json"},
            )

    assert sent.status_code == 400, sent.text


def test_a_huge_integer_on_results_is_400(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    body = '{"server_id":"nexo-1","results":[],"seq":' + "9" * 5000 + "}"
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        from starlette.testclient import TestClient

        with TestClient(ui.app, base_url="https://testserver", raise_server_exceptions=False) as agent:
            sent = agent.post(
                "/agent/v1/results",
                content=body.encode("utf-8"),
                headers={**bearer("tok-machine-a"), "Content-Type": "application/json"},
            )

    assert sent.status_code == 400, sent.text


# -- P2: sin rutas locales y sin fotos viejas -----------------------------


def test_the_channel_reason_has_no_local_path(tmp_path: Path):
    profile = tmp_path / "profile"
    base = profile / "StorageLogger" / "admin"
    (base / "status.json").mkdir(parents=True)  # un directorio: leerlo falla

    status = adminqueue.channel_status(profile, base=base)
    reason = inventorysource.channel_reason(profile)

    assert status["alive"] is False
    assert adminqueue.channel_status(profile, base=base)["reason"] == status["reason"]
    assert str(profile) not in status["reason"]
    assert str(tmp_path) not in reason


def test_a_stale_refresh_photo_does_not_overwrite_a_newer_saved_one(tmp_path: Path):
    old_live = realistic_inventory(PLAYER, taken_at="2026-12-12T18:00:00Z")
    old_live["hands"]["type"] = "OLD_AKM"
    newer_saved = realistic_inventory(PLAYER, taken_at="2026-12-12T18:05:00Z")
    newer_saved["hands"]["type"] = "NEW_M4A1"

    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        thread = _answer_in_thread(ui, _photo_result(old_live, taken_at="2026-12-12T18:00:00Z"))
        accepted = post(ui, SNAPSHOT.format(steam64=PLAYER))
        thread.join(10)
        assert accepted.status_code == 202, accepted.text

        photo_thread = _answer_in_thread(ui, _photo_result(newer_saved, taken_at="2026-12-12T18:05:00Z"))
        response = ui.get(INVENTORY.format(steam64=PLAYER))
        photo_thread.join(10)

    body = response.json()
    assert body["photo"]["hands"]["type"] == "NEW_M4A1"
    assert body["taken_at"] == "2026-12-12T18:05:00Z"


# -- Ronda 2 de Neon ----------------------------------------------------------


def test_the_author_loses_a_third_party_command_once_the_permission_is_gone(tmp_path: Path):
    """R2 P1 #2: haber lanzado la orden no basta; sin el permiso, 403."""
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    photo = realistic_inventory(OTHER)
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        cid = _seed_command(ui, kind="inventory_snapshot", steam64=OTHER, issued_by=PLAYER, photo=photo)
        response = ui.get(f"/api/servers/nexo-1/commands/{cid}")

    assert response.status_code == 403, response.text


def test_the_author_loses_a_bans_list_once_the_permission_is_gone(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal(steam64=PLAYER)) as ui:
        cid = ui.app.state.central.commands.submit("nexo-1", "bans_list", {}, issued_by=PLAYER).id
        response = ui.get(f"/api/servers/nexo-1/commands/{cid}")

    assert response.status_code == 403, response.text


def _outbox_result(folder: Path, order_id: str, result: str = "ok") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{order_id}.json"
    path.write_text(json.dumps({"m_Id": order_id, "m_Result": result, "m_Detail": "fuera"}), encoding="utf-8")
    old = time.time() - 30 * 86400
    os.utime(path, (old, old))
    return path


def test_an_admin_junction_does_not_let_the_outbox_be_read_or_deleted(tmp_path: Path):
    """R2 P1 #1: el confinamiento empieza en `admin/`, no en `outbox/`."""
    profile = tmp_path / "profile"
    (profile / "StorageLogger").mkdir(parents=True)
    outside = tmp_path / "outside"
    victim = _outbox_result(outside / "outbox", "a" * 32)
    base = profile / "StorageLogger" / "admin"
    if not _junction(base, outside):
        pytest.skip("junctions no disponibles en este entorno")

    assert adminqueue.read_result(profile, "a" * 32, base=base) is None
    assert adminqueue.consume_result(profile, "a" * 32, base=base) is False
    assert victim.exists()


def test_an_outbox_junction_is_never_pruned(tmp_path: Path):
    profile = tmp_path / "profile"
    admin = adminqueue.admin_dir(profile)
    admin.mkdir(parents=True)
    outside = tmp_path / "outside"
    plain = _outbox_result(outside, "b" * 32)
    queued = _outbox_result(outside, "c" * 32, result="queued")
    if not _junction(admin / "outbox", outside):
        pytest.skip("junctions no disponibles en este entorno")

    assert adminqueue.prune_outbox(profile) == 0
    assert plain.exists() and queued.exists()
