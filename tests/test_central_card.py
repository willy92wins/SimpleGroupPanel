"""Ficha propia por servidor en el central (BRIEF v2.1 §1): `…/me/card`.

Lo que fija: política `self` (una sesión Steam basta, sin `players.view`), no
hay forma de pedir la ficha de otro, las alternativas declaradas salen después
de la cuenta propia, y los 404/503 del contrato.
"""

from __future__ import annotations

from pathlib import Path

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
    online_player,
    principal,
    snapshot_payload,
)

CARD = "/api/servers/nexo-1/me/card"


def _send(client, server_id: str = "nexo-1", token: str = "tok-machine-a", **kwargs):
    response = client.post(
        "/agent/v1/snapshot",
        json=snapshot_payload(server_id, **kwargs),
        headers=bearer(token),
    )
    assert response.status_code == 200, response.text
    return response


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


def test_self_card_without_players_view(tmp_path: Path):
    """Un usuario sin `players.view` ve su ficha: es la política `self`."""
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        _send(client, players=[online_player(PLAYER, name="Dev")])
        response = client.get(CARD)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"server_id", "steam64", "updated_at", "accounts"}
    assert body["server_id"] == "nexo-1"
    assert body["steam64"] == PLAYER
    assert body["updated_at"]
    assert len(body["accounts"]) == 1
    account = body["accounts"][0]
    assert account["steam64"] == PLAYER
    assert account["alt"] is False
    player = account["player"]
    # Los nombres se rellenan con la regla única de `_fill_state`/`names.resolve`.
    assert player["name"] == "Dev"
    assert player["dayz_name"] == "Dev"
    assert player["steam_name"] == ""
    assert player["avatar_url"] == ""
    # La entrada de la foto viaja tal cual (vivo, en línea, grupo, último evento).
    assert player["alive"] is None
    assert player["online"] is True
    assert player["uid"] == "uid-" + PLAYER
    assert player["last_event"]["kind"] == "connected"
    assert player["last_event"]["position"] is None


def test_card_has_no_parameter_for_another_player(tmp_path: Path):
    """No hay manera de pedir la ficha de otro: la query no se mira."""
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        _send(
            client,
            players=[
                online_player(PLAYER, name="Dev"),
                online_player(OTHER, name="Otro"),
            ],
        )
        response = client.get(CARD, params={"steam64": OTHER})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["steam64"] == PLAYER
    assert [item["steam64"] for item in body["accounts"]] == [PLAYER]
    assert OTHER not in response.text


def test_card_lists_the_declared_alts_after_the_own_account(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    _declare_alt(cfg, PLAYER, OTHER)
    with central_client(cfg, principal("players.view", steam64=PLAYER)) as client:
        _send(
            client,
            players=[
                online_player(PLAYER, name="Dev"),
                online_player(OTHER, name="Alt"),
            ],
        )
        body = client.get(CARD).json()

    accounts = body["accounts"]
    assert [item["steam64"] for item in accounts] == [PLAYER, OTHER]
    assert [item["alt"] for item in accounts] == [False, True]
    assert accounts[0]["player"]["name"] == "Dev"
    assert accounts[1]["player"]["name"] == "Alt"
    assert "hidden" not in accounts[1]


def test_an_alt_without_players_view_is_listed_but_hidden(tmp_path: Path):
    """La alternativa se lista por su Steam64; sus datos de juego, con `players.view`.

    `POST /api/me/alts` es una declaración sin verificar (decisión del dueño de
    producto tras la revisión de Neon, P0): sin permiso la entrada sale con
    `player: null` y `hidden: "sin permiso"`, para que la interfaz lo diga.
    """
    cfg = make_central_config(tmp_path)
    _declare_alt(cfg, PLAYER, OTHER)
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        _send(
            client,
            players=[
                online_player(PLAYER, name="Dev"),
                online_player(OTHER, name="Alt", position=[4.0, 5.0, 6.0]),
            ],
        )
        body = client.get(CARD).json()

    own, alt = body["accounts"]
    assert own["player"]["name"] == "Dev"
    assert alt == {"steam64": OTHER, "alt": True, "player": None, "hidden": "sin permiso"}


def test_an_alt_that_is_not_in_the_photo_is_null(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    _declare_alt(cfg, PLAYER, OTHER)
    with central_client(cfg, principal("players.view", steam64=PLAYER)) as client:
        _send(client, players=[online_player(PLAYER, name="Dev")])
        body = client.get(CARD).json()

    assert [item["player"] for item in body["accounts"]][1] is None
    assert "hidden" not in body["accounts"][1]


def test_a_third_party_is_never_listed_even_if_it_declared_this_account(tmp_path: Path):
    """`linked_accounts` va en los dos sentidos; la ficha solo usa `alts_of`."""
    cfg = make_central_config(tmp_path)
    _declare_alt(cfg, OTHER, PLAYER)  # OTHER declara a PLAYER como alternativa suya
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        _send(
            client,
            players=[
                online_player(PLAYER, name="Dev"),
                online_player(OTHER, name="Otro"),
            ],
        )
        body = client.get(CARD).json()

    assert [item["steam64"] for item in body["accounts"]] == [PLAYER]
    assert OTHER not in str(body)


def test_own_position_comes_but_the_alt_position_needs_map_view(tmp_path: Path):
    """Posiciones ajenas (§8): la alternativa solo enseña la suya con `map.view`."""
    cfg = make_central_config(tmp_path)
    _declare_alt(cfg, PLAYER, OTHER)
    players = [
        online_player(PLAYER, name="Dev", position=[1.0, 2.0, 3.0]),
        online_player(OTHER, name="Alt", position=[4.0, 5.0, 6.0]),
    ]
    with central_client(cfg, principal("players.view", steam64=PLAYER)) as client:
        _send(client, players=players)
        without = client.get(CARD).json()

    own, alt = without["accounts"]
    assert own["player"]["last_event"]["position"] == [1.0, 2.0, 3.0]
    assert "position" not in alt["player"]["last_event"]

    with central_client(cfg, principal("players.view", "map.view", steam64=PLAYER)) as client:
        with_map = client.get(CARD).json()
    assert with_map["accounts"][1]["player"]["last_event"]["position"] == [4.0, 5.0, 6.0]


def test_card_without_steam64_is_404(tmp_path: Path):
    """Acceso de emergencia o modo contraseña: no hay cuenta propia."""
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True, steam64="")) as client:
        _send(client)
        response = client.get(CARD)

    assert response.status_code == 404
    assert response.json() == {"detail": "esta sesión no tiene Steam64"}


def test_unknown_server_is_404(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        response = client.get("/api/servers/nope/me/card")
    assert response.status_code == 404
    assert response.json() == {"detail": "servidor desconocido"}


def test_server_without_photo_is_503(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        response = client.get(CARD)
    assert response.status_code == 503


def test_the_own_card_is_not_audited(tmp_path: Path):
    """Igual que la ficha propia de 1.x: no se audita."""
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        _send(client, players=[online_player(PLAYER, name="Dev")])
        assert client.get(CARD).status_code == 200

    assert audit.query(cfg.db_path, action="card_view") == []
