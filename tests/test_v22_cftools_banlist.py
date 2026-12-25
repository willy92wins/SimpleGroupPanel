"""La lista de baneos de CFTools entera (BRIEF v2.2): contrato, caché y permisos.

Todo va contra `tests/cftools_fake.py`, el servidor que escucha en `127.0.0.1`:
ninguna petición sale a la API real. El GET de bans del falso contesta **500**
`unexpected-error` por defecto, igual que hoy en producción; los tests que
necesitan filas lo abren a mano (`bans_broken = False`).

La forma real de un ban no está medida: los campos `steam64`/`name` se prueban
con las variantes que la ruta acepta (`steam64`, `user.steam64`, `user.name`,
`user.display_name`), no con una forma inventada como si fuera la medida.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .central_helpers import OTHER, PLAYER, principal
from .cftools_fake import BANLIST_OBJECT, CID, CID_OTHER, ban_entry, fake_cftools
from .test_central_cftools_api import BANLIST, _cfg, _ticker, cftools_app

BANLIST_URL = "/api/cftools/banlist"
BANS_GET = f"/v1/banlist/{BANLIST_OBJECT}/bans"
CSRF = {"X-CSRF-Token": "central-csrf"}


def _ban(ban_id: str, identifier: str = CID, **extra: Any) -> dict[str, Any]:
    """Un ban del SDK más los campos de la fila que el test quiera medir."""
    row = ban_entry(ban_id, identifier)
    row.update(extra)
    return row


def test_without_a_banlist_id_the_route_says_configured_false(tmp_path: Path):
    """Sin `banlist_id` no hay lista: `configured: false` y ni una petición."""
    cfg = _cfg(tmp_path, banlist=False)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.ban"), fake) as client:
        response = client.get(BANLIST_URL)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "configured": False,
        "unknown": False,
        "truncated": False,
        "bans": [],
    }
    assert fake.calls == []


def test_a_cftools_500_is_unknown_and_never_an_empty_list(tmp_path: Path):
    """Un 500 de CFTools: `unknown: true` con su `detail`, no «no hay baneos».

    El fallo se cachea 60 s: dos lecturas seguidas no son dos peticiones.
    """
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.fail_once("bans_get", 500, {"error": "unexpected-error", "status": False})
        with cftools_app(
            cfg, principal("players.ban"), fake, clock=_ticker(now)
        ) as client:
            first = client.get(BANLIST_URL)
            second = client.get(BANLIST_URL)

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["configured"] is True
    assert body["unknown"] is True
    assert body["truncated"] is False
    assert body["bans"] == []
    assert "HTTP 500" in body["detail"]
    assert "baneos" in body["detail"]
    assert second.json() == body
    assert len(fake.calls_to("GET", BANS_GET)) == 1


def test_a_429_waits_like_the_bans_route(tmp_path: Path):
    """Un 429 sale como 503 «CFTools pide esperar», sin reintentar."""
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.fail_once(
            "bans_get", 429, {"error": "rate-limited"}, {"Retry-After": "30"}
        )
        fake.fail_once("bans_get", 500, {"error": "unexpected-error", "status": False})
        with cftools_app(
            cfg, principal("players.ban"), fake, clock=_ticker(now)
        ) as client:
            first = client.get(BANLIST_URL)
            second = client.get(BANLIST_URL)
            now[0] += 31
            third = client.get(BANLIST_URL)

    assert first.status_code == 503
    assert first.json() == {"detail": "CFTools pide esperar"}
    assert second.status_code == 503
    # El 500 de después ya no es una espera: 200 con `unknown`.
    assert third.status_code == 200
    assert third.json()["unknown"] is True
    assert len(fake.calls_to("GET", BANS_GET)) == 2


def test_rows_are_dropped_ordered_and_filled_from_the_row_only(tmp_path: Path):
    """Filas de la lista: una inválida se descarta, el orden es el del contrato.

    `steam64` y `name` salen **solo** de la propia fila (con las variantes que
    acepta el lector); si no vienen, son `null` y no se pide nada por ban.
    """
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.bans = [
            _ban(
                "ban1",
                CID,
                created_at="2029-01-02T03:04:05Z",
                user={"cftools_id": CID, "steam64": PLAYER, "name": "Alfa"},
            ),
            # Caducado: va después de todos los activos aunque sea más nuevo.
            _ban(
                "ban2",
                CID_OTHER,
                created_at="2029-05-01T00:00:00Z",
                expires_at="2020-01-01T00:00:00Z",
            ),
            # `steam64` en la raíz y el nombre bajo `user.display_name`.
            _ban(
                "ban3",
                CID,
                created_at="2029-03-01T00:00:00Z",
                steam64=OTHER,
                user={"display_name": "  Beta   Dos "},
            ),
            # Sin `created_at`: el último de los activos.
            _ban("ban4", CID, created_at=None),
            # `ban_id` que no vale (`BAN_ID_RE`): no es una fila.
            _ban("ban.5", CID),
            # Ni `cftools_id` ni `steam64` válidos: los dos `null`.
            _ban("ban6", "", created_at="2029-06-01T00:00:00Z", user={"steam64": "12345"}),
        ]
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = client.get(BANLIST_URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["configured"] is True
    assert body["unknown"] is False
    assert body["truncated"] is False
    assert [ban["ban_id"] for ban in body["bans"]] == [
        "ban6",
        "ban3",
        "ban1",
        "ban4",
        "ban2",
    ]
    by_id = {ban["ban_id"]: ban for ban in body["bans"]}
    assert by_id["ban1"]["steam64"] == PLAYER
    assert by_id["ban1"]["name"] == "Alfa"
    assert by_id["ban3"]["steam64"] == OTHER
    assert by_id["ban3"]["name"] == "Beta Dos"
    assert by_id["ban1"]["cftools_id"] == CID
    assert by_id["ban6"]["cftools_id"] is None
    assert by_id["ban6"]["steam64"] is None
    assert by_id["ban6"]["name"] is None
    assert by_id["ban2"]["active"] is False
    assert by_id["ban1"]["active"] is True
    # La forma exacta del contrato, sin `identifier` interno. `name_source`
    # (BRIEF v2.2) dice de dónde salió el nombre: aquí, de la propia fila.
    assert set(by_id["ban1"]) == {
        "ban_id",
        "cftools_id",
        "steam64",
        "name",
        "name_source",
        "reason",
        "created_at",
        "expires_at",
        "active",
    }
    assert by_id["ban1"]["name_source"] == "cftools"
    assert by_id["ban6"]["name_source"] is None
    # Nada de una consulta por ban: el Steam64 no se resuelve con la API.
    assert fake.calls_to("GET", "/v1/users/lookup") == []


def test_a_missing_name_is_filled_from_what_the_central_knows(tmp_path: Path):
    """Sin nombre en la fila, se usa el que ya tiene el central: sin red."""
    cfg = _cfg(tmp_path)
    from sgpanel import users

    users.init(cfg.db_path)
    users.record_login(cfg.db_path, PLAYER, "Alfa", 1_800_000_000.0)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.bans = [_ban("ban1", CID, user={"cftools_id": CID, "steam64": PLAYER})]
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = client.get(BANLIST_URL)

    assert response.status_code == 200, response.text
    ban = response.json()["bans"][0]
    assert ban["steam64"] == PLAYER
    assert ban["name"] == "Alfa"
    assert fake.calls_to("GET", "/v1/users/lookup") == []


def test_a_long_list_does_not_ask_once_per_ban(tmp_path: Path):
    """Con 872 baneos eran 872 consultas, y en el bucle que atiende a todos."""
    asked = []
    for total in (3, 40):
        cfg = _cfg(tmp_path / str(total))
        ids = [f"{n:024x}" for n in range(total)]
        with fake_cftools() as fake:
            fake.bans_broken = False
            fake.bans = [_ban(f"ban{n}", cid) for n, cid in enumerate(ids)]
            with cftools_app(cfg, principal("players.ban"), fake) as client:
                identities = client.app.state.central.identities
                identities.record_lookup(ids[1], PLAYER)
                identities.record_player(ids[1], "Alfa", 1_800_000_000.0)
                asked.append(0)

                def counted(wanted, real=identities.fill):
                    asked[-1] += 1
                    return real(wanted)

                identities.fill = counted
                bans = client.get(BANLIST_URL).json()["bans"]
        assert len(bans) == total
        assert [(ban["ban_id"], ban["steam64"]) for ban in bans if ban["name"] == "Alfa"] == [("ban1", PLAYER)]
    assert asked[0] == asked[1]


def test_players_ban_is_required(tmp_path: Path):
    """Sin `players.ban` la lista no se ve: 403 y ni una petición."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.view"), fake) as client:
        response = client.get(BANLIST_URL)

    assert response.status_code == 403
    assert "players.ban" in response.json()["detail"]
    assert fake.calls == []


def test_the_list_is_cached_sixty_seconds_and_a_removal_invalidates_it(tmp_path: Path):
    """Dos lecturas seguidas son una petición; un desbaneo la tira."""
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.bans = [_ban("ban1", CID, reason="trampas")]
        with cftools_app(
            cfg, principal("players.ban"), fake, clock=_ticker(now)
        ) as client:
            first = client.get(BANLIST_URL)
            second = client.get(BANLIST_URL)
            after_two_reads = len(fake.calls_to("GET", BANS_GET))
            removed = client.request("DELETE", "/api/cftools/bans/ban1", headers=CSRF)
            after_removal = client.get(BANLIST_URL)
            after_a_removal = len(fake.calls_to("GET", BANS_GET))
            now[0] += 61
            after_ttl = client.get(BANLIST_URL)
            after_the_ttl = len(fake.calls_to("GET", BANS_GET))

    assert [ban["ban_id"] for ban in first.json()["bans"]] == ["ban1"]
    assert second.json() == first.json()
    assert after_two_reads == 1
    assert removed.status_code == 204, removed.text
    # El desbaneo invalidó la caché: la lista se vuelve a pedir y ya está vacía.
    assert after_removal.json()["bans"] == []
    assert after_removal.json()["unknown"] is False
    assert after_a_removal == 2
    # Los 60 s de caché: con el reloj 61 s más allá, otra petición.
    assert after_ttl.json()["unknown"] is False
    assert after_the_ttl == 3


def test_a_huge_list_is_truncated_by_entries_and_by_size(tmp_path: Path):
    """Más de 5000 filas se cortan; más de 2 MiB no se leen (`unknown`)."""
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake, cftools_app(
        cfg, principal("players.ban"), fake, clock=_ticker(now)
    ) as client:
        fake.bans_broken = False
        fake.bans = [_ban(f"ban{i}", CID) for i in range(5001)]
        by_entries = client.get(BANLIST_URL).json()
        # Un cuerpo de más de 2 MiB no se parsea: no hay forma de saber nada.
        fake.bans = [_ban(f"ban{i}", CID, reason="x" * 600) for i in range(5001)]
        now[0] += 61  # la caché de 60 s no tapa la segunda lectura
        by_size = client.get(BANLIST_URL).json()

    assert by_entries["unknown"] is False
    assert by_entries["truncated"] is True
    assert len(by_entries["bans"]) == 5000
    assert by_size["unknown"] is True
    assert by_size["truncated"] is True
    assert by_size["bans"] == []
    assert "2 MiB" in by_size["detail"]


def test_the_profile_route_does_not_swallow_the_banlist_route(tmp_path: Path):
    """`/api/cftools/banlist` no entra por `{steam64}`: nunca un 400 de Steam64."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("bans_get", 500, {"error": "unexpected-error", "status": False})
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = client.get(BANLIST_URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unknown"] is True  # el 500 inyectado, no un 400
    assert "bans" in body
    assert "Steam64 inválido" not in response.text
    assert fake.calls_to("GET", "/v1/users/lookup") == []
