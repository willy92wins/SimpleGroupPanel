"""Chat del central (BRIEF v2.1 §2 y §3): permisos, CSRF, límites, menciones y paginación.

Todo se prueba por HTTP contra la app real (`create_app`) con el `Principal` de
test de `tests/central_helpers.py`, que es el mismo contrato que usa la
interfaz:

- sin `chat.use` es 403 y en standalone/agente `/api/chat/*` es 404;
- los POST exigen CSRF;
- texto 1–2000 tras quitar espacios y 20 mensajes por minuto y cuenta;
- `@Nombre` casa con nombres con espacios, sin distinguir mayúsculas y gana la
  coincidencia más larga;
- `unread` y `read` (este solo avanza);
- paginación con `after_id` y `before_id`.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, users
from sgpanel.agent.app import create_agent_app
from sgpanel.agent.config import AgentConfig
from sgpanel.app import create_app
from sgpanel.auditmodel import Actor
from sgpanel.central.chat import BOT_ID

from .agentfake import FakePanel
from .central_helpers import (
    OTHER,
    OWNER,
    PLAYER,
    T0,
    central_client,
    make_central_config,
    online_player,
    post,
    principal,
    snapshot_payload,
)
from .conftest import make_config

NO_CHAT = "76561190000000004"


def _seed(cfg, *, chat_users: tuple[str, ...] = (PLAYER, OTHER)) -> None:
    """Altas de `users` y concesiones de `chat.use` en la BD del central."""
    audit.init_db(cfg.db_path)
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, OWNER, "OwnerSteam", T0)
    users.record_login(cfg.db_path, PLAYER, "Ana", T0)
    users.record_login(cfg.db_path, OTHER, "Beto", T0)
    users.record_login(cfg.db_path, NO_CHAT, "SinChat", T0)
    actor = Actor(steam64=OWNER, session_id="", ip="")
    for steam64 in chat_users:
        users.grant(cfg.db_path, steam64, "chat.use", actor, T0, audit.writer, by_owner=True)


def _with_dayz_names(client) -> None:
    """Foto mínima: el dueño se llama «Ana Kappa» en DayZ (nombre con espacio)."""
    central = client.app.state.central
    central.store.apply_snapshot(
        snapshot_payload("nexo-1", players=[online_player(OWNER, name="Ana Kappa")])
    )


def _send(client, text: str):
    return post(client, "/api/chat/messages", {"text": text})


# -- permisos y montaje ----------------------------------------------------


def test_without_chat_use_is_403(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    who = principal("players.view")

    with central_client(cfg, who) as client:
        assert client.get("/api/chat/messages").status_code == 403
        assert client.get("/api/chat/participants").status_code == 403
        assert client.get("/api/chat/unread").status_code == 403
        assert _send(client, "hola").status_code == 403


def test_chat_routes_do_not_exist_in_standalone(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    with TestClient(create_app(cfg, queued_poll_interval=None, incidents_interval=0)) as client:
        for path in ("/api/chat/messages", "/api/chat/participants", "/api/chat/unread"):
            assert client.get(path).status_code == 404, path
        assert client.post("/api/chat/read", json={"last_id": 1}).status_code == 404


def test_chat_routes_do_not_exist_in_agent_mode(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    cfg.role = "agent"
    agent = AgentConfig(
        id="machine-a",
        central_url="http://127.0.0.1:9",
        server_id="nexo-1",
        token="t" * 32,
    )

    class Runner:
        status = SimpleNamespace(as_dict=lambda: {"ok": True})

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    app = create_agent_app(
        cfg, agent=agent, panel=FakePanel(cfg), runner=Runner(), local_loops=False
    )
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/chat/messages").status_code == 404


# -- CSRF, texto y frecuencia ---------------------------------------------


def test_post_requires_csrf(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        no_csrf = client.post("/api/chat/messages", json={"text": "hola"})
        assert no_csrf.status_code == 403
        assert _send(client, "hola").status_code == 200


def test_text_limits(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        assert _send(client, "   ").status_code == 400
        assert _send(client, "").status_code == 400
        assert _send(client, "x" * 2001).status_code == 400
        ok = _send(client, "x" * 2000)
        assert ok.status_code == 200
        assert len(ok.json()["message"]["text"]) == 2000
        # Los espacios de los extremos no cuentan.
        trimmed = _send(client, "  hola  ")
        assert trimmed.json()["message"]["text"] == "hola"


def test_twenty_messages_per_minute(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True, steam64=OTHER)) as client:
        _seed(cfg)
        for index in range(20):
            assert _send(client, f"mensaje {index}").status_code == 200, index
        assert _send(client, "uno más").status_code == 429


def test_chat_post_is_audited_without_the_text(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        assert _send(client, "texto-secreto-del-chat").status_code == 200

    rows = audit.query(cfg.db_path, action="chat_post")
    assert len(rows) == 1
    assert "texto-secreto-del-chat" not in str(rows[0])


# -- autores, participantes y menciones -----------------------------------


def test_author_name_is_frozen_with_the_dayz_name(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        _with_dayz_names(client)
        response = _send(client, "hola")
        assert response.status_code == 200, response.text
        message = response.json()["message"]
        assert message["author"] == {"id": OWNER, "name": "Ana Kappa", "bot": False}

    # Cambia el nombre DayZ: el mensaje guardado no se reescribe.
    cfg2 = cfg
    with central_client(cfg2, principal(owner=True)) as client:
        client.app.state.central.store.apply_snapshot(
            snapshot_payload("nexo-1", players=[online_player(OWNER, name="Otro Nombre")])
        )
        listing = client.get("/api/chat/messages").json()
        assert listing["messages"][0]["author"]["name"] == "Ana Kappa"


def test_participants_need_chat_use_and_include_the_owner(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _seed(cfg, chat_users=(PLAYER,))
    with central_client(cfg, principal(owner=True)) as client:
        participants = client.get("/api/chat/participants").json()["participants"]

    ids = {item["id"] for item in participants}
    assert ids == {OWNER, PLAYER}, participants
    assert all(item["bot"] is False for item in participants)


def test_bot_is_a_participant_only_when_enabled(tmp_path: Path) -> None:
    disabled = make_central_config(tmp_path / "off")
    with central_client(disabled, principal(owner=True)) as client:
        ids = {item["id"] for item in client.get("/api/chat/participants").json()["participants"]}
    assert BOT_ID not in ids

    enabled = make_central_config(
        tmp_path / "on",
        central={
            "nexobot": {
                "enabled": True,
                "url": "http://127.0.0.1:9/v1/chat/completions",
                "model": "modelo-de-prueba",
            }
        },
    )
    with central_client(enabled, principal(owner=True)) as client:
        participants = client.get("/api/chat/participants").json()["participants"]
    bot = [item for item in participants if item["id"] == BOT_ID]
    assert bot and bot[0]["bot"] is True and bot[0]["name"] == "NexoBot"


def test_mentions_match_names_with_spaces_and_the_longest_wins(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _seed(cfg, chat_users=(PLAYER,))
    with central_client(cfg, principal(owner=True, steam64=OTHER)) as client:
        _with_dayz_names(client)

        long = _send(client, "@Ana Kappa mira esto").json()["message"]
        assert long["mentions"] == [OWNER]

        short = _send(client, "@ana hola").json()["message"]
        assert short["mentions"] == [PLAYER]

        none = _send(client, "sin menciones").json()["message"]
        assert none["mentions"] == []


# -- no leídos y lectura ---------------------------------------------------


def test_unread_and_read_only_advance(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _seed(cfg, chat_users=(OTHER,))

    # Beto menciona al dueño.
    with central_client(cfg, principal(owner=True, steam64=OTHER)) as client:
        _with_dayz_names(client)
        message = _send(client, "@Ana Kappa revisa").json()["message"]
        assert message["mentions"] == [OWNER]
        assert client.get("/api/chat/unread").json()["mentions"] == 0

    # El dueño ve la mención pendiente.
    with central_client(cfg, principal(owner=True)) as client:
        unread = client.get("/api/chat/unread").json()
        assert unread == {"mentions": 1, "last_read_id": 0, "latest_id": message["id"]}

        assert post(client, "/api/chat/read", {"last_id": message["id"]}).json() == {"ok": True}
        after = client.get("/api/chat/unread").json()
        assert after["mentions"] == 0 and after["last_read_id"] == message["id"]

        # Retroceder no hace nada.
        assert post(client, "/api/chat/read", {"last_id": 1}).json() == {"ok": True}
        assert client.get("/api/chat/unread").json()["last_read_id"] == message["id"]
        assert post(client, "/api/chat/read", {"last_id": -1}).status_code == 400


# -- paginación ------------------------------------------------------------


def test_pagination_with_after_and_before(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        for index in range(1, 6):
            assert _send(client, f"m{index}").status_code == 200

        latest = client.get("/api/chat/messages", params={"limit": 2}).json()
        assert [item["text"] for item in latest["messages"]] == ["m4", "m5"]
        assert latest["has_more"] is True

        older = client.get(
            "/api/chat/messages", params={"before_id": 4, "limit": 2}
        ).json()
        assert [item["text"] for item in older["messages"]] == ["m2", "m3"]
        assert older["has_more"] is True

        oldest = client.get(
            "/api/chat/messages", params={"before_id": 2, "limit": 2}
        ).json()
        assert [item["text"] for item in oldest["messages"]] == ["m1"]
        assert oldest["has_more"] is False

        first_page = client.get(
            "/api/chat/messages", params={"after_id": 0, "limit": 3}
        ).json()
        assert [item["text"] for item in first_page["messages"]] == ["m1", "m2", "m3"]
        assert first_page["has_more"] is True

        tail = client.get(
            "/api/chat/messages", params={"after_id": 3, "limit": 10}
        ).json()
        assert [item["text"] for item in tail["messages"]] == ["m4", "m5"]
        assert tail["has_more"] is False

        too_big = client.get("/api/chat/messages", params={"limit": 500}).json()
        assert len(too_big["messages"]) == 5


@pytest.mark.parametrize("text", ["@NexoBot hola", "@nexobot hola", "@NEXOBOT hola"])
def test_bot_mentions_are_case_insensitive(tmp_path: Path, text: str) -> None:
    from sgpanel.central.chat import mention_ids

    assert mention_ids(text, [(BOT_ID, "NexoBot")]) == [BOT_ID]
