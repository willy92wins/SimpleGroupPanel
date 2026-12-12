"""Arreglos de la revisión de Neon al backend de CFTools del central.

Un bloque por hallazgo de `_neon/REVIEW.md` (los `poc_*.py` de la revisión, que
fallaban antes del arreglo, más un test por cada desviación y por los P2/P3):

- P1-1: `"unknown"` ante una banlist truncada o con forma rara;
- P1-2: `minutes` normalizado una sola vez (`None`/`0`/`"30"` → entero);
- P1-3: un 4xx de `register` no cae al agente;
- P1-4: `register` con espera ante un 429, con lock, y `Retry-After <= 0` = 60 s;
- P1-5: `NaN`/`Infinity` no tumban el central ni envenenan la caché;
- P1-6: atribución fail-closed, `user.cftools_id`, `BAN_ID_RE`, `status` revocado;
- P1-7: la espera de leer bans no bloquea la de escribir bans;
- desviaciones: relookup del 404 y `"unconfigured"` sin `banlist_id`;
- P2/P3: User-Agent, auditoría del 4xx, `fullmatch`, tope de `Retry-After`,
  clave exacta en `stats_of`, `status: false` con 200, UUID duplicado, cachés
  acotadas, `comment` que no es texto y caducidad posterior a 2100.

Todo va contra `tests/cftools_fake.py`: ningún test habla con la API real.
"""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest
from starlette.testclient import TestClient

from sgpanel import audit
from sgpanel.central import config as central_config
from sgpanel.central.cftools import (
    BAN_ID_RE,
    RATE_LIMIT_SECONDS,
    RETRY_AFTER_MAX_SECONDS,
    CftoolsClient,
    _retry_after,
)
from sgpanel.config import ConfigError
from sgpanel.deps import Principal

from .central_helpers import (
    OTHER,
    OWNER,
    PLAYER,
    T0,
    bearer,
    central_client,
    make_central_config,
    post,
    principal,
)
from .cftools_fake import CID, CID_OTHER, FakeCftools, ban_entry, fake_cftools

APP_ID = "app-id-de-prueba"
SECRET = "secreto-de-prueba-9f3a"

SID = "00000000-0000-4000-8000-000000000001"
BANLIST = "00000000-0000-4000-8000-0000000000b1"

ENV = {
    "SGPANEL_CFTOOLS_APPLICATIONID": APP_ID,
    "SGPANEL_CFTOOLS_SECRET": SECRET,
}

CFTOOLS_URL = f"/api/servers/nexo-1/players/{PLAYER}/cftools"


def _cfg(tmp_path: Path, *, banlist: bool = True, wait: float = 0.1):
    table: dict[str, Any] = {"enabled": True}
    if banlist:
        table["banlist_id"] = BANLIST
    return make_central_config(
        tmp_path,
        servers=[
            {
                "id": "nexo-1",
                "name": "Nexo Chernarus",
                "map": "chernarusplus",
                "cftools_server_api_id": SID,
            },
            {"id": "nexo-2", "name": "Nexo Livonia", "map": "livonia"},
        ],
        central={"cftools": table, "command_wait_seconds": wait},
    )


@contextlib.contextmanager
def cftools_app(
    cfg, who: Principal | None, fake: FakeCftools, *, clock: Any = None
) -> Iterator[TestClient]:
    """App central con el cliente de CFTools apuntando al servidor falso."""
    with central_client(cfg, who) as client:
        spec = client.app.state.central.spec.cftools
        client.app.state.central.cftools = CftoolsClient(
            spec, base_url=fake.url, env=ENV, clock=clock
        )
        yield client


def _ticker(value: list[float]):
    def clock() -> float:
        return float(value[0])

    return clock


def _run_agent_once(app: Any) -> threading.Thread:
    """Un agente de prueba que recoge la orden encolada y la da por buena."""

    def loop() -> None:
        with TestClient(app, base_url="https://testserver") as agent:
            answer = agent.get(
                "/agent/v1/commands",
                params={"server_id": "nexo-1", "wait": 2},
                headers=bearer("tok-machine-a"),
            )
            commands = answer.json().get("commands") or []
            if commands:
                agent.post(
                    "/agent/v1/results",
                    json={
                        "server_id": "nexo-1",
                        "results": [{"id": commands[0]["id"], "ok": True, "detail": "banned"}],
                    },
                    headers=bearer("tok-machine-a"),
                )

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread


# -- P1-1: un banlist truncado o con forma rara no es «no baneado» -----------


def test_truncated_over_2mib_banlist_must_not_report_not_banned(tmp_path: Path):
    """Un cuerpo de bans > 2 MiB no se pudo parsear: `unknown`, nunca «no baneado»."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        # > 2 MiB de JSON: el transporte corta con `too_large=True`.
        fake.bans = [
            ban_entry(f"ban-{i}", CID, reason="x" * 600, expires_at=None)
            for i in range(4000)
        ]
        with cftools_app(cfg, principal("players.view", "players.ban", steam64=PLAYER), fake) as client:
            player_resp = client.get(CFTOOLS_URL)
            bans_resp = client.get(f"/api/cftools/bans?steam64={PLAYER}")

    assert player_resp.status_code == 200
    assert bans_resp.status_code == 200
    # Antes: `status.ban == None` («no baneado») y `unknown == False` sin haber
    # leído ni un ban.
    assert player_resp.json()["status"]["ban"] == "unknown"
    assert bans_resp.json()["unknown"] is True
    assert bans_resp.json()["truncated"] is True


def test_http_200_bans_under_entries_or_status_false_must_not_report_not_banned(
    tmp_path: Path,
):
    """Un 200 sin lista `"bans"` (p. ej. `entries` o `status: false`) no es «no baneado»."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.fail_once(
            "bans_get",
            200,
            {"entries": [ban_entry("ban1", CID, reason="trampas", expires_at=None)], "status": True},
        )
        fake.fail_once("bans_get", 200, {"status": False, "error": "unexpected-error"})
        with cftools_app(cfg, principal("players.view", "players.ban", steam64=PLAYER), fake) as client:
            first = client.get(CFTOOLS_URL)
            second = client.get(f"/api/cftools/bans?steam64={PLAYER}")

    assert first.status_code == 200
    # O reconoce el ban de `entries`, o responde `"unknown"`; nunca `None`.
    assert first.json()["status"]["ban"] is not None
    assert second.status_code == 200
    assert second.json()["unknown"] is True


# -- P1-2: `minutes` normalizado una sola vez --------------------------------


def test_permanent_ban_null_minutes_must_succeed_on_agent_fallback(tmp_path: Path):
    """Un ban permanente ante 500 de CFTools cae al agente con `minutes=0`, no 400."""
    cfg = _cfg(tmp_path, wait=3)
    with fake_cftools() as fake:
        fake.fail_once("bans_write", 500, {"error": "unexpected-error"})
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            thread = _run_agent_once(client.app)
            response = post(
                client,
                f"/api/servers/nexo-1/players/{PLAYER}/ban",
                {"reason": "trampas"},
            )
            thread.join(5)

    # Antes: 400 «minutes debe ser un entero entre 0 y 5256000» y sin banear.
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert response.json()["via"] == "agent"
    assert len(audit.query(cfg.db_path, action="ban")) == 1


def test_permanent_ban_zero_minutes_must_go_through_cftools(tmp_path: Path):
    """`minutes=0` es el permanente del panel: con CFTools sano va a NexoBans."""
    cfg = _cfg(tmp_path, wait=3)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            thread = _run_agent_once(client.app)
            response = post(
                client,
                f"/api/servers/nexo-1/players/{PLAYER}/ban",
                {"minutes": 0, "reason": "trampas"},
            )
            thread.join(5)

    # Antes: `_ban_expiry(0)` lanzaba ValueError y caía al agente.
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "via": "cftools"}
    writes = fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans")
    assert len(writes) == 1
    assert writes[0]["body"]["expires_at"] is None


def test_numeric_string_minutes_from_a_form_go_through_cftools(tmp_path: Path):
    """`minutes="30"` (formulario) es 30, no un «minutes inválido» que salta NexoBans."""
    cfg = _cfg(tmp_path, wait=3)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = client.post(
                f"/api/servers/nexo-1/players/{PLAYER}/ban",
                data={"minutes": "30", "reason": "trampas"},
                headers={"X-CSRF-Token": "central-csrf"},
                follow_redirects=False,
            )

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "via": "cftools"}
    sent = fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans")[0]["body"]
    assert sent["expires_at"] is not None


def test_huge_minutes_must_return_400_not_500(tmp_path: Path):
    """Un `minutes` fuera de rango responde 400, no tumba la ruta con 500."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = post(
                client,
                f"/api/servers/nexo-1/players/{PLAYER}/ban",
                {"minutes": 10**12, "reason": "x"},
            )

    assert response.status_code == 400, response.text
    assert fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans") == []


def test_minutes_that_are_not_a_number_are_400(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            for bad in (True, "treinta", [30], 1.5, "-5"):
                response = post(
                    client,
                    f"/api/servers/nexo-1/players/{PLAYER}/ban",
                    {"minutes": bad, "reason": "x"},
                )
                assert response.status_code == 400, (bad, response.text)

    assert fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans") == []


# -- P1-3: un 4xx de `register` no cae al agente -----------------------------


def test_register_403_must_not_fall_back_to_agent(tmp_path: Path):
    """Un 403 `no-grant` al registrar es un rechazo: 502 y el agente no se toca."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("register", 403, {"error": "no-grant"})
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = post(
                client,
                f"/api/servers/nexo-1/players/{PLAYER}/ban",
                {"minutes": 5, "reason": "x"},
            )
            queued = client.app.state.central.commands.wait_commands("nexo-1", 0)

    # Antes: 202 con la orden encolada en el agente pese al 403.
    assert response.status_code == 502, response.text
    assert "no-grant" in response.json()["detail"]
    assert queued == []
    rows = audit.query(cfg.db_path, action="ban")
    assert len(rows) == 1 and rows[0]["result"] == "failed"


# -- P1-4: 429 en `register` con espera, lock y `Retry-After: 0` ------------


def test_register_429_must_return_503_and_respect_backoff(tmp_path: Path):
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.fail_once("register", 429, {"error": "rate-limited"}, {"Retry-After": "30"})
        fake.fail_once("register", 429, {"error": "rate-limited"}, {"Retry-After": "30"})
        with cftools_app(cfg, principal("whitelist.manage"), fake, clock=_ticker(now)) as client:
            first = client.get("/api/servers/nexo-1/whitelist")
            second = client.get("/api/servers/nexo-1/whitelist")

    assert first.status_code == 503, first.text
    assert first.json() == {"detail": "CFTools pide esperar"}
    assert second.status_code == 503
    assert len(fake.calls_to("POST", "/v1/auth/register")) == 1


def test_single_player_cftools_request_must_not_hammer_register_on_429(tmp_path: Path):
    """Con `lookup` cacheado, una petición no puede disparar 4 registros."""
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.view"), fake, clock=_ticker(now)) as client:
            cf = client.app.state.central.cftools
            # Se calienta solo el `lookup` (24 h) y se borra el token.
            cf.lookup(PLAYER)
            cf._token = ""
            fake.calls.clear()
            for _ in range(4):
                fake.fail_once("register", 429, {"error": "rate-limited"}, {"Retry-After": "30"})

            response = client.get(CFTOOLS_URL)

    # Antes: 4 POST seguidos a `/v1/auth/register` y un 200.
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": "CFTools pide esperar"}
    assert len(fake.calls_to("POST", "/v1/auth/register")) == 1


def test_retry_after_zero_must_not_disable_backoff(tmp_path: Path):
    """Un `429` con `Retry-After: 0` no permite reintentar en el mismo instante."""
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.fail_once("whitelist_get", 429, {"error": "rate-limited"}, {"Retry-After": "0"})
        with cftools_app(cfg, principal("whitelist.manage"), fake, clock=_ticker(now)) as client:
            first = client.get("/api/servers/nexo-1/whitelist")
            second = client.get("/api/servers/nexo-1/whitelist")

    assert first.status_code == 503
    assert second.status_code == 503
    assert len(fake.calls_to("GET", f"/v1/server/{SID}/whitelist")) == 1


def test_retry_after_is_capped_at_ten_minutes():
    """Una cabecera anómala no puede bloquear una ruta durante horas (P2)."""
    assert _retry_after({"Retry-After": "86400"}) == RETRY_AFTER_MAX_SECONDS
    assert _retry_after({"Retry-After": "0"}) is None
    assert _retry_after({"Retry-After": "-5"}) is None
    assert _retry_after({"Retry-After": "nan"}) is None
    assert _retry_after({"Retry-After": "30"}) == 30.0
    assert RATE_LIMIT_SECONDS == 60.0


def test_the_cap_keeps_the_route_waiting_for_the_whole_backoff(tmp_path: Path):
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.fail_once(
            "whitelist_get", 429, {"error": "rate-limited"}, {"Retry-After": "86400"}
        )
        with cftools_app(cfg, principal("whitelist.manage"), fake, clock=_ticker(now)) as client:
            assert client.get("/api/servers/nexo-1/whitelist").status_code == 503
            now[0] += RETRY_AFTER_MAX_SECONDS - 1
            waiting = client.get("/api/servers/nexo-1/whitelist")
            now[0] += 2
            allowed = client.get("/api/servers/nexo-1/whitelist")

    assert waiting.status_code == 503
    assert allowed.status_code == 200
    assert len(fake.calls_to("GET", f"/v1/server/{SID}/whitelist")) == 2


# -- P1-5: `NaN`/`Infinity` no tumban ni envenenan ---------------------------


class _ScriptedTransport:
    """Transporte con respuestas guionizadas y un registro que siempre vale."""

    def __init__(self, responses: dict[str, list[Any]]) -> None:
        self.responses = responses

    def post(self, url: str, payload: Any, *, token: str = "", timeout: float = 10.0):
        from sgpanel.central.cftools import Response

        return Response(200, {"token": "tok"})

    def get(
        self, url: str, *, token: str = "", timeout: float = 10.0, max_bytes: int = 65536
    ):
        for needle, queue in self.responses.items():
            if needle in url and queue:
                return queue.pop(0)
        from sgpanel.central.cftools import Response

        return Response(200, {"status": True})


def test_info_gametime_infinity_must_not_crash_central(tmp_path: Path):
    from sgpanel.central.cftools import Response

    cfg = _cfg(tmp_path)
    transport = _ScriptedTransport(
        {
            "/info": [
                Response(
                    200,
                    {"server": {"gameserver": {"runtime": {"uptime": 100, "gametime": float("inf")}}}},
                )
            ]
        }
    )
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        client.app.state.central.cftools = CftoolsClient(
            client.app.state.central.spec.cftools, transport=transport, env=ENV
        )
        response = client.get("/api/servers/nexo-1/cftools/info")

    assert response.status_code == 200
    assert response.json()["gametime"] is None


def test_leaderboard_infinity_must_not_crash_or_poison_cache(tmp_path: Path):
    from sgpanel.central.cftools import Response

    cfg = _cfg(tmp_path)
    now = [1000.0]
    transport = _ScriptedTransport(
        {
            "/leaderboard": [
                Response(
                    200,
                    {
                        "leaderboard": [
                            {"rank": 1, "latest_name": "Alfa", "kills": 5, "kdratio": float("inf")}
                        ]
                    },
                ),
                Response(
                    200,
                    {
                        "leaderboard": [
                            {"rank": 1, "latest_name": "Alfa", "kills": 5, "kdratio": 5.0}
                        ]
                    },
                ),
            ]
        }
    )
    with central_client(cfg, principal(steam64=PLAYER)) as client:
        client.app.state.central.cftools = CftoolsClient(
            client.app.state.central.spec.cftools,
            transport=transport,
            env=ENV,
            clock=_ticker(now),
        )
        # Antes: 500 por el `inf` y con la entrada rota cacheada 5 minutos.
        first = client.get("/api/servers/nexo-1/leaderboard")
        second = client.get("/api/servers/nexo-1/leaderboard")

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["rows"][0]["kdratio"] == 0.0


def test_player_stats_nan_float_must_not_crash_central(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.player_body = {
            CID: {
                "omega": {"playtime": 60, "sessions": 1, "name_history": ["Alfa"]},
                "game": {"dayz": {"kdratio": float("nan"), "longest_kill": float("inf")}},
            },
            "status": True,
        }
        with cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
            response = client.get(CFTOOLS_URL)

    assert response.status_code == 200
    assert response.json()["stats"]["kdratio"] == 0.0
    assert response.json()["stats"]["longest_kill_m"] == 0.0


# -- P1-6: atribución fail-closed, `ban_id` y `status` -----------------------


def test_ban_of_another_player_with_nested_user_cftools_id_must_not_leak_to_player(
    tmp_path: Path,
):
    """Un ban de `CID_OTHER` bajo `user.cftools_id` no se filtra a `PLAYER`."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.fail_once(
            "bans_get",
            200,
            {
                "bans": [
                    {
                        "id": "ban-ajeno-1",
                        "user": {"cftools_id": CID_OTHER},
                        "reason": "motivo confidencial de otro jugador",
                        "expires_at": None,
                    }
                ],
                "status": True,
            },
        )
        with cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
            response = client.get(CFTOOLS_URL)

    assert response.status_code == 200
    body = response.json()
    assert "motivo confidencial de otro jugador" not in response.text
    assert body["status"]["ban"] is None


def test_ban_row_must_validate_ban_id_with_ban_id_re_and_respect_revoked_status(
    tmp_path: Path,
):
    """`ban_row` no devuelve un `ban_id` fuera de `BAN_ID_RE` ni revocados activos."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.fail_once(
            "bans_get",
            200,
            {
                "bans": [
                    {
                        "ban_id": "..?inject=1#frag",
                        "identifier": CID,
                        "reason": "test",
                        "expires_at": None,
                    },
                    {
                        "ban_id": "ban-revocado",
                        "identifier": CID,
                        "reason": "antiguo",
                        "status": "Ban.REVOKED",
                        "expires_at": None,
                    },
                ],
                "status": True,
            },
        )
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = client.get(f"/api/cftools/bans?steam64={PLAYER}")

    assert response.status_code == 200
    bans = response.json()["bans"]
    assert all(BAN_ID_RE.fullmatch(row["ban_id"]) for row in bans)
    revoked = [row for row in bans if row["ban_id"] == "ban-revocado"]
    assert revoked and revoked[0]["active"] is False


def test_a_ban_without_identifier_is_never_shown_to_a_player(tmp_path: Path):
    """Fail-closed: una fila sin `identifier` no es de este jugador."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.fail_once(
            "bans_get",
            200,
            {
                "bans": [
                    {"ban_id": "ban-sin-dueno", "reason": "ajeno", "expires_at": None}
                ],
                "status": True,
            },
        )
        with cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
            per_player = client.get(CFTOOLS_URL)
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            listing = client.get(f"/api/cftools/bans?steam64={PLAYER}")

    assert per_player.json()["status"]["ban"] is None
    assert listing.json()["bans"] == []


# -- P1-7: leer bans no bloquea escribir bans --------------------------------


def test_player_read_429_on_list_bans_must_not_block_admin_ban_writes(tmp_path: Path):
    """Un 429 en la lectura de un jugador no deja sin desbanear al admin."""
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.fail_once("bans_get", 429, {"error": "rate-limited"}, {"Retry-After": "60"})
        # Mismo `CftoolsClient` para el jugador y el admin (un solo central).
        with central_client(cfg, principal(steam64=PLAYER)) as player_client:
            shared = CftoolsClient(
                player_client.app.state.central.spec.cftools,
                base_url=fake.url,
                env=ENV,
                clock=_ticker(now),
            )
            player_client.app.state.central.cftools = shared
            read_resp = player_client.get(CFTOOLS_URL)
            assert read_resp.status_code == 503

        with central_client(cfg, principal("players.ban")) as admin_client:
            admin_client.app.state.central.cftools = shared
            unban_resp = admin_client.request(
                "DELETE",
                "/api/cftools/bans/ban1",
                headers={"X-CSRF-Token": "central-csrf"},
            )
            ban_resp = post(
                admin_client,
                f"/api/servers/nexo-1/players/{OTHER}/ban",
                {"minutes": 10, "reason": "trampas"},
            )

    # Antes: el DELETE daba 503 y el POST se degradaba al agente.
    assert unban_resp.status_code == 204, unban_resp.text
    assert ban_resp.status_code == 200 and ban_resp.json() == {"ok": True, "via": "cftools"}


# -- desviación: relookup del 404 antes de banear solo en local --------------


def test_a_cached_404_is_asked_again_before_banning_only_locally(tmp_path: Path):
    """Un 404 cacheado de hace una hora no deja el ban solo en local."""
    cfg = _cfg(tmp_path)
    newcomer = "76561190000000099"
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            cf = client.app.state.central.cftools
            with pytest.raises(Exception):
                cf.lookup(newcomer)  # 404 recordado una hora
            # La cuenta entra en CFTools después.
            fake.known[newcomer] = CID
            response = post(
                client,
                f"/api/servers/nexo-1/players/{newcomer}/ban",
                {"minutes": 10, "reason": "trampas"},
            )

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "via": "cftools"}
    assert len(fake.calls_to("GET", "/v1/users/lookup")) == 2
    assert len(fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans")) == 1


def test_a_404_after_the_relookup_still_falls_back_with_its_reason(tmp_path: Path):
    """Si sigue sin conocerla, se banea en local y se dice por qué."""
    cfg = _cfg(tmp_path, wait=3)
    newcomer = "76561190000000099"
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            thread = _run_agent_once(client.app)
            response = post(
                client,
                f"/api/servers/nexo-1/players/{newcomer}/ban",
                {"minutes": 10, "reason": "trampas"},
            )
            thread.join(5)

    assert response.status_code == 200, response.text
    assert response.json()["via"] == "agent"
    assert response.json()["fallback_reason"] == "CFTools no conoce esta cuenta"
    # El primer 404 y el relookup sin caché.
    assert len(fake.calls_to("GET", "/v1/users/lookup")) == 2


def test_a_429_while_registering_a_ban_still_banes_on_the_agent(tmp_path: Path):
    """Un 429 es «CFTools pide esperar»: se banea en local, con su motivo."""
    cfg = _cfg(tmp_path, wait=3)
    with fake_cftools() as fake:
        fake.fail_once("register", 429, {"error": "rate-limited"}, {"Retry-After": "30"})
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            thread = _run_agent_once(client.app)
            response = post(
                client,
                f"/api/servers/nexo-1/players/{PLAYER}/ban",
                {"minutes": 10, "reason": "trampas"},
            )
            thread.join(5)

    assert response.status_code == 200, response.text
    assert response.json()["via"] == "agent"
    assert response.json()["fallback_reason"] == "CFTools pide esperar"


# -- desviación: `"unconfigured"` cuando no hay `banlist_id` -----------------


def test_without_banlist_the_ban_status_is_unconfigured(tmp_path: Path):
    """Sin `banlist_id` no es un fallo: `"unconfigured"`, no `"unknown"`."""
    cfg = _cfg(tmp_path, banlist=False)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
            body = client.get(CFTOOLS_URL).json()
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            listing = client.get(f"/api/cftools/bans?steam64={PLAYER}").json()

    assert body["status"]["ban"] == "unconfigured"
    assert body["status"]["whitelist"] == {"expires_at": None, "comment": None}
    # La lista de bans sigue diciendo que no está configurada.
    assert listing == {"configured": False, "bans": [], "unknown": False}


def test_a_cftools_failure_is_still_unknown(tmp_path: Path):
    """`unknown` queda para los fallos de verdad (el GET de bans da 500)."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
        body = client.get(CFTOOLS_URL).json()

    assert body["status"]["ban"] == "unknown"


# -- P2: User-Agent = application_id ----------------------------------------


def test_every_request_carries_the_application_id_as_user_agent(tmp_path: Path):
    """La API real exige `User-Agent: <application_id>` en **toda** petición."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.view", steam64=PLAYER), fake) as client:
            client.get(CFTOOLS_URL)
            client.get("/api/servers/nexo-1/leaderboard")
            client.get("/api/servers/nexo-1/cftools/info")

        assert fake.calls
        assert {call["user_agent"] for call in fake.calls} == {APP_ID}
        assert any(call["path"] == "/v1/auth/register" for call in fake.calls)


# -- P2: configuración con `cftools_server_api_id` duplicado ----------------


def test_two_servers_with_the_same_cftools_server_api_id_are_rejected(tmp_path: Path):
    """Dos `[[servers]]` con el mismo UUID compartirían caché en silencio."""
    from .central_helpers import HASH_A

    cfg = make_central_config(
        tmp_path,
        servers=[
            {"id": "nexo-1", "cftools_server_api_id": SID},
            {"id": "nexo-2", "cftools_server_api_id": SID.upper()},
        ],
        agents=[{"id": "machine-a", "token_sha256": HASH_A, "servers": ["nexo-1", "nexo-2"]}],
    )
    with pytest.raises(ConfigError) as exc:
        central_config.load(cfg)

    assert "servers[2].cftools_server_api_id repite el de servers[1]" in str(exc.value)


# -- P2/P3 varios ------------------------------------------------------------


def test_a_200_with_status_false_in_a_write_is_a_rejection(tmp_path: Path):
    """Un 200 con `{"status": false}` en el POST de ban no es un ban hecho."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("bans_write", 200, {"status": False, "error": "unexpected-error"})
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = post(
                client,
                f"/api/servers/nexo-1/players/{PLAYER}/ban",
                {"minutes": 5, "reason": "x"},
            )
            queued = client.app.state.central.commands.wait_commands("nexo-1", 0)

    assert response.status_code == 502
    assert queued == []


def test_a_cftools_id_with_a_trailing_newline_is_rejected(tmp_path: Path):
    """`fullmatch` en `CFTOOLS_ID_RE`: un `\\n` final no cuela (P2)."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("lookup", 200, {"cftools_id": CID + "\n"})
        with cftools_app(cfg, principal("players.view", steam64=PLAYER), fake) as client:
            response = client.get(f"/api/cftools/{PLAYER}")

    assert response.status_code == 502


def test_stats_are_only_the_ones_under_the_exact_cftools_id(tmp_path: Path):
    """Otra clave del cuerpo no son las estadísticas de este jugador (P2)."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.player_body = {CID_OTHER: {"omega": {"playtime": 999, "sessions": 9}}}
        with cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
            body = client.get(CFTOOLS_URL).json()

    assert body["stats"] is None


def test_a_comment_that_is_not_text_is_400(tmp_path: Path):
    """Una lista o un objeto no son una nota: 400, no `str(...)` (P3)."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("whitelist.manage"), fake) as client:
            listed = post(client, "/api/servers/nexo-1/whitelist", {"steam64": PLAYER, "comment": ["x"]})
            obj = post(client, "/api/servers/nexo-1/whitelist", {"steam64": PLAYER, "comment": {"a": 1}})

    assert listed.status_code == 400 and "comment" in listed.json()["detail"]
    assert obj.status_code == 400 and "comment" in obj.json()["detail"]
    assert fake.calls_to("POST", f"/v1/server/{SID}/whitelist") == []


def test_an_expiry_beyond_2100_is_400(tmp_path: Path):
    """Un año mal tecleado es 400, no un 500 de `fromtimestamp` (P3)."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("whitelist.manage"), fake) as client:
            response = post(
                client,
                "/api/servers/nexo-1/whitelist",
                {"steam64": PLAYER, "comment": "x", "expires_at": "2200-01-01T00:00:00Z"},
            )
            allowed = post(
                client,
                "/api/servers/nexo-1/whitelist",
                {"steam64": PLAYER, "comment": "x", "expires_at": "2099-01-01T00:00:00Z"},
            )

    assert response.status_code == 400
    assert "2101" in response.json()["detail"]
    assert allowed.status_code == 204, allowed.text


def test_the_caches_are_bounded_and_purge_expired_entries(monkeypatch):
    """El tope purga primero las caducadas y, si aún sobra, la más antigua (P2)."""
    from sgpanel.central import cftools as mod

    monkeypatch.setattr(mod, "CACHE_MAX_ENTRIES", 3)
    store: dict[str, Any] = {}
    mod._remember(store, "vieja", {"n": 0}, 0.0, 1.0)  # caduca en 1 s
    mod._remember(store, "a", {"n": 1}, 0.0, 100.0)
    mod._remember(store, "b", {"n": 2}, 0.0, 100.0)
    # La cuarta entrada pasa del tope: se purga la caducada, no la más nueva.
    mod._remember(store, "c", {"n": 3}, 2.0, 102.0)

    assert list(store) == ["a", "b", "c"]
    # Sin caducadas que purgar, cae la entrada más antigua.
    mod._remember(store, "d", {"n": 4}, 2.0, 102.0)

    assert list(store) == ["b", "c", "d"]
    assert store["d"] == (102.0, {"n": 4})
