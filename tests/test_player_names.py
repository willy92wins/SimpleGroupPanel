"""Los nombres que ha usado un jugador.

Por la ruta `GET /api/servers/{server_id}/players/{steam64}/names` siempre que se
puede; `names.fetch_steam_aliases` y `names.used_names` solo para lo que por la
ruta costaría mucho (las fechas y el azar). Steam se inyecta con
`app.state.steam_get`; el reloj, con `Clock`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import email.message
import json
import random
import urllib.error
from pathlib import Path
from typing import Any, Iterator

import pytest

from sgpanel import names, users

from .central_helpers import (
    OTHER,
    OWNER,
    PLAYER,
    T0,
    TOKEN_A,
    TOKEN_B,
    central_client,
    iso,
    make_central_config,
    online_player,
    principal,
    snapshot_payload,
)
from .chatty_helpers import Clock

URL = "/api/servers/{server}/players/{steam64}/names"
SOURCES = ("dayz", "steam", "cftools")


def at(year: int, month: int, day: int, hour: int, minute: int) -> float:
    """Instante UTC escrito a mano para las fechas esperadas."""
    return dt.datetime(year, month, day, hour, minute, tzinfo=dt.timezone.utc).timestamp()


def aliases_url(steam64: str = PLAYER) -> str:
    return f"https://steamcommunity.com/profiles/{steam64}/ajaxaliases/?l=english"


class SteamScript:
    """GET de Steam falso: devuelve (o lanza) las respuestas en orden; la última se repite."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float = names.DEFAULT_TIMEOUT) -> object:
        self.calls.append((url, timeout))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def json_body(value: object) -> bytes:
    return json.dumps(value).encode("utf-8")


def alias(name: str, when: str) -> dict[str, str]:
    return {"newname": name, "timechanged": when}


def too_many(retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(aliases_url(), 429, "Too Many Requests", headers, None)


@contextlib.contextmanager
def env(
    tmp_path: Path,
    *,
    get: object | None = None,
    clock: Clock | None = None,
    who: Any = None,
    chatty: bool = False,
) -> Iterator[tuple[Any, Any, Clock]]:
    """App central con reloj de test; `get` es el `app.state.steam_get` inyectado."""
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": chatty}})
    timer = clock if clock is not None else Clock(T0)
    who = principal("players.view") if who is None else who
    with central_client(cfg, who, clock=timer) as client:
        if get is not None:
            client.app.state.steam_get = get
        yield client, cfg, timer


def send_snapshot(client: Any, server_id: str, players: list[dict[str, Any]], *, at_time: float = T0) -> None:
    token = TOKEN_A if server_id == "nexo-1" else TOKEN_B
    body = snapshot_payload(server_id, players=players, sent_at=at_time)
    response = client.post("/agent/v1/snapshot", json=body, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text


def remember(client: Any, steam64: str, source: str, name: str, last_seen: float) -> None:
    """Apunta un nombre en `player_name_history` como lo haría Chatty."""
    assert client.app.state.central.chatty_store.remember_name(steam64, source, name, now=last_seen)


def get_names(client: Any, steam64: str = PLAYER, *, server: str = "nexo-1") -> dict[str, Any]:
    response = client.get(URL.format(server=server, steam64=steam64))
    assert response.status_code == 200, response.text
    return response.json()


# -- N1. permiso, 400 y 404 --------------------------------------------------


def test_n1_sin_players_view_puede_pedir_los_suyos(tmp_path: Path) -> None:
    with env(tmp_path, who=principal(steam64=PLAYER)) as (client, _cfg, _clock):
        body = get_names(client, PLAYER)

    assert body == {"steam64": PLAYER, "names": [], "steam_read_at": None}


def test_n1_sin_players_view_el_de_otro_es_403(tmp_path: Path) -> None:
    with env(tmp_path, who=principal(steam64=PLAYER)) as (client, _cfg, _clock):
        response = client.get(URL.format(server="nexo-1", steam64=OTHER))

    assert response.status_code == 403


def test_n1_con_players_view_puede_pedir_el_de_otro(tmp_path: Path) -> None:
    with env(tmp_path) as (client, _cfg, _clock):
        response = client.get(URL.format(server="nexo-1", steam64=OTHER))

    assert response.status_code == 200, response.text


def test_n1_sin_sesion_es_401(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, None, clock=Clock(T0)) as client:
        response = client.get(URL.format(server="nexo-1", steam64=PLAYER))

    assert response.status_code == 401


@pytest.mark.parametrize("bad", ["123", "7656119000000000", "7656119000000000x", "765611900000000012"])
def test_n1_steam64_mal_escrito_es_400(tmp_path: Path, bad: str) -> None:
    with env(tmp_path) as (client, _cfg, _clock):
        response = client.get(URL.format(server="nexo-1", steam64=bad))

    assert response.status_code == 400


def test_n1_servidor_que_no_existe_es_404(tmp_path: Path) -> None:
    with env(tmp_path) as (client, _cfg, _clock):
        response = client.get(URL.format(server="nope", steam64=PLAYER))

    assert response.status_code == 404


# -- N2. forma de la respuesta -----------------------------------------------


def test_n2_respuesta_con_las_tres_fuentes_y_su_forma(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(
        json_body(
            [
                alias("SteamAhora", "19 May, 2024 @ 3:39pm"),
                alias("SteamMedio", "1 Dec, 2023 @ 10:00am"),
            ]
        )
    )
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        send_snapshot(client, "nexo-1", [online_player(PLAYER, name="DayZAhora")], at_time=clock())
        remember(client, PLAYER, "steam", "SteamViejo", at(2022, 1, 2, 3, 4))
        remember(client, PLAYER, "dayz", "DayZAntiguo", at(2021, 1, 1, 0, 0))
        remember(client, PLAYER, "cftools", "CFAntiguo", at(2020, 1, 1, 0, 0))
        body = get_names(client)

    assert body == {
        "steam64": PLAYER,
        "names": [
            {"name": "DayZAhora", "seen": [{"source": "dayz", "now": True, "since": None, "last": None}]},
            {
                "name": "SteamAhora",
                "seen": [{"source": "steam", "now": True, "since": "2024-05-19T15:39:00Z", "last": None}],
            },
            {
                "name": "SteamMedio",
                "seen": [
                    {"source": "steam", "now": False, "since": "2023-12-01T10:00:00Z", "last": "2024-05-19T15:39:00Z"}
                ],
            },
            {
                "name": "SteamViejo",
                "seen": [{"source": "steam", "now": False, "since": None, "last": "2022-01-02T03:04:00Z"}],
            },
            {
                "name": "DayZAntiguo",
                "seen": [{"source": "dayz", "now": False, "since": None, "last": "2021-01-01T00:00:00Z"}],
            },
            {
                "name": "CFAntiguo",
                "seen": [{"source": "cftools", "now": False, "since": None, "last": "2020-01-01T00:00:00Z"}],
            },
        ],
        "steam_read_at": iso(T0),
    }


# -- N3. de dónde salen ------------------------------------------------------


def test_n3_el_nombre_actual_sale_de_la_foto_y_del_perfil_guardado(tmp_path: Path) -> None:
    with env(tmp_path) as (client, cfg, clock):
        send_snapshot(client, "nexo-1", [online_player(PLAYER, name="EnDayZ")], at_time=clock())
        users.record_name_attempt(cfg.db_path, PLAYER, "EnSteam", T0 - 100, ok=True)
        body = get_names(client)

    assert body == {
        "steam64": PLAYER,
        "names": [
            {"name": "EnDayZ", "seen": [{"source": "dayz", "now": True, "since": None, "last": None}]},
            {
                "name": "EnSteam",
                "seen": [{"source": "steam", "now": True, "since": None, "last": iso(T0 - 100)}],
            },
        ],
        "steam_read_at": None,
    }


def test_n3_dos_servidores_dan_cada_uno_su_nombre_dayz(tmp_path: Path) -> None:
    with env(tmp_path) as (client, _cfg, clock):
        send_snapshot(client, "nexo-1", [online_player(PLAYER, name="Norte")], at_time=clock())
        send_snapshot(client, "nexo-2", [online_player(PLAYER, name="Sur")], at_time=clock())
        norte = get_names(client, server="nexo-1")
        sur = get_names(client, server="nexo-2")

    assert norte["names"] == [{"name": "Norte", "seen": [{"source": "dayz", "now": True, "since": None, "last": None}]}]
    assert sur["names"] == [{"name": "Sur", "seen": [{"source": "dayz", "now": True, "since": None, "last": None}]}]


# -- N4. la lista de Steam ---------------------------------------------------


def test_n4_horas_sin_anio_am_pm_y_cambio_de_anio() -> None:
    now = at(2026, 1, 1, 0, 10)
    get = SteamScript(
        json_body(
            [
                alias("Medianoche", "1 Jan @ 12:05am"),
                alias("Anoche", "31 Dec @ 11:50pm"),
                alias("Mediodia", "31 Dec, 2025 @ 12:05pm"),
            ]
        )
    )

    got = names.fetch_steam_aliases(PLAYER, http_get=get, now=now)

    assert got == [
        names.SteamAlias("Medianoche", at(2026, 1, 1, 0, 5)),
        names.SteamAlias("Anoche", at(2025, 12, 31, 23, 50)),
        names.SteamAlias("Mediodia", at(2025, 12, 31, 12, 5)),
    ]
    assert get.calls == [(aliases_url(PLAYER), 5.0)]


def test_n4_29_de_febrero_sin_anio_en_un_anio_que_no_lo_tiene() -> None:
    # T0 cae en 2027: ni 2027 ni 2026 tienen 29 de febrero.
    get = SteamScript(
        json_body(
            [
                alias("Reciente", "5 May, 2025 @ 1:02pm"),
                alias("Bisiesto", "29 Feb @ 12:00pm"),
                alias("Viejo", "1 Dec, 2023 @ 10:00am"),
            ]
        )
    )

    got = names.fetch_steam_aliases(PLAYER, http_get=get, now=T0)

    assert got == [
        names.SteamAlias("Reciente", at(2025, 5, 5, 13, 2)),
        names.SteamAlias("Bisiesto", None),
        names.SteamAlias("Viejo", at(2023, 12, 1, 10, 0)),
    ]


def test_n4_hora_sin_anio_que_cae_en_el_futuro_es_del_anio_pasado() -> None:
    """N4: «Una hora sin año que caería en el futuro es del año pasado»."""
    now = at(2026, 1, 1, 0, 10)
    get = SteamScript(json_body([alias("Futuro", "1 Jan @ 12:05pm")]))

    got = names.fetch_steam_aliases(PLAYER, http_get=get, now=now)

    assert got == [names.SteamAlias("Futuro", at(2025, 1, 1, 12, 5))]


def test_n4_fecha_en_otro_idioma_deja_since_null_y_no_tira_el_resto(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(
        json_body(
            [
                alias("Nuevo", "19 May, 2024 @ 3:39pm"),
                alias("Raro", "19 Mai, 2024 @ 3:39pm"),
                alias("Viejo", "1 Dec, 2023 @ 10:00am"),
            ]
        )
    )
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        body = get_names(client)

    assert body["steam_read_at"] == iso(T0)
    assert body["names"] == [
        {"name": "Nuevo", "seen": [{"source": "steam", "now": True, "since": "2024-05-19T15:39:00Z", "last": None}]},
        {
            "name": "Raro",
            "seen": [{"source": "steam", "now": False, "since": None, "last": "2024-05-19T15:39:00Z"}],
        },
        {
            "name": "Viejo",
            "seen": [{"source": "steam", "now": False, "since": "2023-12-01T10:00:00Z", "last": None}],
        },
    ]


@pytest.mark.parametrize(
    "answer",
    [b"<html><body>Error</body></html>", b'{"newname": "no es lista"}', b'"texto"', b"no es json"],
    ids=["html", "objeto", "texto", "basura"],
)
def test_n4_html_o_json_que_no_es_lista_es_none(answer: bytes) -> None:
    get = SteamScript(answer)

    assert names.fetch_steam_aliases(PLAYER, http_get=get, now=T0) is None


def test_n4_lista_con_numeros_y_null_dentro_queda_lo_que_es_nombre() -> None:
    body = json_body(
        [
            7,
            None,
            alias("Bien", "19 May, 2024 @ 3:39pm"),
            "texto",
            {"newname": None, "timechanged": "1 Dec, 2023 @ 10:00am"},
            {"newname": "   ", "timechanged": "1 Dec, 2023 @ 10:00am"},
        ]
    )
    get = SteamScript(body)

    got = names.fetch_steam_aliases(PLAYER, http_get=get, now=T0)

    assert got == [names.SteamAlias("Bien", at(2024, 5, 19, 15, 39))]


def test_n4_lista_vacia_es_lectura_buena_y_no_tira_lo_demas(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(b"[]")
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        remember(client, PLAYER, "dayz", "DeDayZ", at(2024, 1, 1, 0, 0))
        body = get_names(client)

    assert body == {
        "steam64": PLAYER,
        "names": [
            {
                "name": "DeDayZ",
                "seen": [{"source": "dayz", "now": False, "since": None, "last": "2024-01-01T00:00:00Z"}],
            }
        ],
        "steam_read_at": iso(T0),
    }


def test_n4_un_nombre_que_sale_dos_veces_lleva_las_horas_de_la_ultima_vez(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(
        json_body(
            [
                alias("X", "10 May, 2024 @ 1:00pm"),
                alias("A", "1 Apr, 2024 @ 9:00am"),
                alias("B", "1 Mar, 2024 @ 9:00am"),
                alias("A", "1 Feb, 2024 @ 9:00am"),
            ]
        )
    )
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        names_list = get_names(client)["names"]

    assert names_list == [
        {"name": "X", "seen": [{"source": "steam", "now": True, "since": "2024-05-10T13:00:00Z", "last": None}]},
        {
            "name": "A",
            "seen": [{"source": "steam", "now": False, "since": "2024-04-01T09:00:00Z", "last": "2024-05-10T13:00:00Z"}],
        },
        {
            "name": "B",
            "seen": [{"source": "steam", "now": False, "since": "2024-03-01T09:00:00Z", "last": "2024-04-01T09:00:00Z"}],
        },
    ]


def test_n4_si_el_historial_ya_tenia_ese_nombre_en_steam_mandan_las_horas_de_steam(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(
        json_body(
            [
                alias("McKayy", "1 Dec @ 12:05am"),
                alias("McKay", "19 May, 2024 @ 3:39pm"),
            ]
        )
    )
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        remember(client, PLAYER, "steam", "McKay", at(2026, 6, 6, 6, 6))
        body = get_names(client)

    assert body["names"] == [
        {"name": "McKayy", "seen": [{"source": "steam", "now": True, "since": "2026-12-01T00:05:00Z", "last": None}]},
        {
            "name": "McKay",
            "seen": [
                {"source": "steam", "now": False, "since": "2024-05-19T15:39:00Z", "last": "2026-12-01T00:05:00Z"}
            ],
        },
    ]


# -- N5. un nombre, una entrada ----------------------------------------------


def test_n5_un_nombre_una_entrada_con_filas_en_orden_dayz_steam_cftools(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(json_body([alias("Compartido", "19 May, 2024 @ 3:39pm")]))
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        send_snapshot(client, "nexo-1", [online_player(PLAYER, name="Compartido")], at_time=clock())
        remember(client, PLAYER, "cftools", "Compartido", at(2024, 1, 1, 0, 0))
        remember(client, PLAYER, "steam", "Compartido", at(2024, 3, 3, 0, 0))
        remember(client, PLAYER, "dayz", "Compartido", at(2024, 2, 2, 0, 0))
        body = get_names(client)

    assert body["names"] == [
        {
            "name": "Compartido",
            "seen": [
                {"source": "dayz", "now": True, "since": None, "last": "2024-02-02T00:00:00Z"},
                {"source": "steam", "now": True, "since": "2024-05-19T15:39:00Z", "last": None},
                {"source": "cftools", "now": False, "since": None, "last": "2024-01-01T00:00:00Z"},
            ],
        }
    ]


def test_n5_limpia_espacios_y_controles_y_deja_html_amp_y_emoji(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(json_body([alias("  <b>Ana & 😀\t  ", "19 May, 2024 @ 3:39pm")]))
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        remember(client, PLAYER, "dayz", " <b>Ana & 😀\x00 ", at(2024, 1, 1, 0, 0))
        body = get_names(client)

    assert body["names"] == [
        {
            "name": "<b>Ana & 😀",
            "seen": [
                {"source": "dayz", "now": False, "since": None, "last": "2024-01-01T00:00:00Z"},
                {"source": "steam", "now": True, "since": "2024-05-19T15:39:00Z", "last": None},
            ],
        }
    ]


def test_n5_solo_la_mayuscula_los_hace_nombres_distintos(tmp_path: Path) -> None:
    with env(tmp_path) as (client, _cfg, _clock):
        remember(client, PLAYER, "cftools", "Ana", at(2024, 1, 2, 0, 0))
        remember(client, PLAYER, "cftools", "ana", at(2024, 1, 1, 0, 0))
        body = get_names(client)

    assert [item["name"] for item in body["names"]] == ["Ana", "ana"]


def test_n5_jugador_del_que_no_se_sabe_nada(tmp_path: Path) -> None:
    with env(tmp_path) as (client, _cfg, _clock):
        body = get_names(client)

    assert body == {"steam64": PLAYER, "names": [], "steam_read_at": None}


# -- N6. orden ---------------------------------------------------------------


def test_n6_actuales_primero_dayz_antes_que_steam_y_luego_por_fecha(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(
        json_body(
            [
                alias("ActualSteam", "10 May, 2024 @ 1:00pm"),
                alias("Medio", "1 Mar, 2024 @ 10:00am"),
                alias("Viejo", "5 Jan, 2023 @ 9:00am"),
                alias("SinFecha1", "ayer"),
                alias("SinFecha2", "no se sabe"),
            ]
        )
    )
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        send_snapshot(client, "nexo-1", [online_player(PLAYER, name="ActualDayZ")], at_time=clock())
        remember(client, PLAYER, "cftools", "DeCFTools", at(2022, 2, 2, 2, 2))
        body = get_names(client)

    assert [item["name"] for item in body["names"]] == [
        "ActualDayZ",
        "ActualSteam",
        "Medio",
        "Viejo",
        "SinFecha1",
        "DeCFTools",
        "SinFecha2",
    ]
    by_name = {item["name"]: item["seen"][0] for item in body["names"]}
    assert by_name["ActualDayZ"]["now"] is True
    assert by_name["ActualSteam"]["now"] is True
    assert by_name["Medio"]["last"] == "2024-05-10T13:00:00Z"
    assert by_name["Viejo"]["last"] == "2024-03-01T10:00:00Z"
    assert by_name["SinFecha1"]["since"] is None and by_name["SinFecha1"]["last"] == "2023-01-05T09:00:00Z"
    assert by_name["SinFecha2"]["since"] is None and by_name["SinFecha2"]["last"] is None


# -- N7. Steam no siempre contesta -------------------------------------------


def test_n7_lectura_buena_vale_una_hora_ni_59_minutos_ni_61(tmp_path: Path) -> None:
    clock = Clock(T0)
    first = json_body([alias("Primero", "19 May, 2024 @ 3:39pm")])
    second = json_body(
        [alias("Segundo", "2 Jun, 2024 @ 4:00pm"), alias("Primero", "19 May, 2024 @ 3:39pm")]
    )
    get = SteamScript(first, second)
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        body = get_names(client)
        assert body["steam_read_at"] == iso(T0)
        assert body["names"] == [
            {"name": "Primero", "seen": [{"source": "steam", "now": True, "since": "2024-05-19T15:39:00Z", "last": None}]}
        ]
        clock.advance(59 * 60)
        again = get_names(client)
        assert again == body
        assert len(get.calls) == 1
        clock.advance(2 * 60)
        later = get_names(client)

    assert len(get.calls) == 2
    assert later["steam_read_at"] == iso(T0 + 61 * 60)
    assert later["names"] == [
        {"name": "Segundo", "seen": [{"source": "steam", "now": True, "since": "2024-06-02T16:00:00Z", "last": None}]},
        {
            "name": "Primero",
            "seen": [
                {"source": "steam", "now": False, "since": "2024-05-19T15:39:00Z", "last": "2024-06-02T16:00:00Z"}
            ],
        },
    ]


def test_n7_si_steam_falla_despues_sigue_saliendo_lo_leido_con_su_hora(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(json_body([alias("Primero", "19 May, 2024 @ 3:39pm")]), OSError("sin red"))
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        first = get_names(client)
        clock.advance(61 * 60)
        second = get_names(client)

    assert first["steam_read_at"] == iso(T0)
    assert second == first
    assert len(get.calls) == 2


@pytest.mark.parametrize(
    "answer",
    [OSError("sin red"), TimeoutError("tiempo"), b"<html>error</html>", b'{"error": 1}'],
    ids=["red", "tiempo", "html", "objeto"],
)
def test_n7_si_steam_falla_de_entrada_responde_200_con_lo_demas(tmp_path: Path, answer: object) -> None:
    with env(tmp_path, get=SteamScript(answer)) as (client, _cfg, _clock):
        remember(client, PLAYER, "dayz", "DeDayZ", at(2024, 1, 1, 0, 0))
        body = get_names(client)

    assert body == {
        "steam64": PLAYER,
        "names": [
            {
                "name": "DeDayZ",
                "seen": [{"source": "dayz", "now": False, "since": None, "last": "2024-01-01T00:00:00Z"}],
            }
        ],
        "steam_read_at": None,
    }


# -- N8. 429 -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("retry_after", "cooldown"),
    [("120", 120.0), (None, 900.0)],
    ids=["con-retry-after", "sin-retry-after"],
)
def test_n8_tras_un_429_no_se_pregunta_a_steam_por_nadie_hasta_el_enfriamiento(
    tmp_path: Path, retry_after: str | None, cooldown: float
) -> None:
    clock = Clock(T0)
    get = SteamScript(
        too_many(retry_after),
        json_body([alias("OtroAhora", "19 May, 2024 @ 3:39pm")]),
    )
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        first = get_names(client)
        assert first == {"steam64": PLAYER, "names": [], "steam_read_at": None}
        assert get.calls == [(aliases_url(PLAYER), 5.0)]

        clock.advance(cooldown - 1)
        blocked = get_names(client, OTHER)
        assert blocked == {"steam64": OTHER, "names": [], "steam_read_at": None}
        assert len(get.calls) == 1

        clock.advance(2)
        allowed = get_names(client, OTHER)

    assert len(get.calls) == 2
    assert get.calls[1] == (aliases_url(OTHER), 5.0)
    assert allowed == {
        "steam64": OTHER,
        "names": [
            {
                "name": "OtroAhora",
                "seen": [{"source": "steam", "now": True, "since": "2024-05-19T15:39:00Z", "last": None}],
            }
        ],
        "steam_read_at": iso(T0 + cooldown + 1),
    }


# -- N9. no alimenta la alerta de Chatty -------------------------------------


def test_n9_la_lista_de_steam_no_se_guarda_ni_alimenta_chatty(tmp_path: Path) -> None:
    clock = Clock(T0)
    get = SteamScript(json_body([alias("SoloSteam", "19 May, 2024 @ 3:39pm")]))
    with env(tmp_path, get=get, clock=clock) as (client, _cfg, _clock):
        store = client.app.state.central.chatty_store
        remember(client, PLAYER, "dayz", "Apendido", at(2024, 1, 1, 0, 0))
        before = store.names_map()
        body = get_names(client)
        after = store.names_map()

    assert [item["name"] for item in body["names"]] == ["SoloSteam", "Apendido"]
    assert after == before
    assert after[PLAYER] == [{"name": "Apendido", "source": "dayz", "last_seen": at(2024, 1, 1, 0, 0)}]


# -- N10. con Chatty apagado también se apunta y caduca ----------------------


def test_n10_con_chatty_apagado_se_apunta_el_nombre_dayz_de_quien_juega(tmp_path: Path) -> None:
    clock = Clock(T0)
    with env(tmp_path, clock=clock) as (client, _cfg, _clock):
        central = client.app.state.central
        assert central.chatty.enabled is False
        ausente = online_player(OTHER, name="Ausente")
        ausente["online"] = False
        send_snapshot(client, "nexo-1", [online_player(PLAYER, name="Jugando"), ausente], at_time=clock())
        summary = central.evaluate_incidents(clock())
        rows = central.chatty_store.names_map()

    assert summary["chatty"] == {}
    assert rows[PLAYER] == [{"name": "Jugando", "source": "dayz", "last_seen": T0}]
    assert OTHER not in rows


def test_n10_lo_que_lleva_mas_de_365_dias_sin_verse_se_borra(tmp_path: Path) -> None:
    clock = Clock(T0)
    with env(tmp_path, clock=clock) as (client, _cfg, _clock):
        central = client.app.state.central
        store = central.chatty_store
        remember(client, OWNER, "dayz", "Caducado", T0 - 365 * 86400 - 1)
        remember(client, OWNER, "dayz", "Borde", T0 - 365 * 86400)
        remember(client, OWNER, "dayz", "Reciente", T0 - 1000)
        central.evaluate_incidents(clock())
        left = sorted(row["name"] for row in store.names_map()[OWNER])

    assert left == ["Borde", "Reciente"]


# -- `used_names` con azar contra una versión simple y lenta ----------------


def slow_used_names(
    history: list[dict[str, Any]],
    aliases: list[names.SteamAlias],
    *,
    dayz_name: str = "",
    steam_name: str = "",
) -> list[dict[str, Any]]:
    """El contrato (N2-N6) escrito despacio, sin copiar el código."""
    rows: dict[str, dict[str, dict[str, Any]]] = {}

    def place(name: str, source: str) -> dict[str, Any] | None:
        if not name:
            return None
        return rows.setdefault(name, {}).setdefault(
            source, {"source": source, "now": False, "since": None, "last": None}
        )

    for item in history:
        if item["source"] not in SOURCES:
            continue
        target = place(item["name"], item["source"])
        if target is None:
            continue
        if target["last"] is None or item["last_seen"] > target["last"]:
            target["last"] = item["last_seen"]

    for name in {item.name for item in aliases}:
        target = place(name, "steam")
        if target is None:
            continue
        newest = min(index for index, item in enumerate(aliases) if item.name == name)
        target["since"] = aliases[newest].since
        target["last"] = aliases[newest - 1].since if newest > 0 else None

    if dayz_name:
        place(dayz_name, "dayz")["now"] = True
    current_steam = aliases[0].name if aliases else steam_name
    if current_steam:
        place(current_steam, "steam")["now"] = True

    def current_rank(name: str) -> int | None:
        ranks = [SOURCES.index(row["source"]) for row in rows[name].values() if row["now"]]
        return min(ranks) if ranks else None

    def latest(name: str) -> float:
        known = [
            row["last"] if row["last"] is not None else row["since"]
            for row in rows[name].values()
        ]
        dates = [value for value in known if value is not None]
        return max(dates) if dates else -1.0

    current = sorted((name for name in rows if current_rank(name) is not None), key=lambda n: (current_rank(n), n))
    past = sorted((name for name in rows if current_rank(name) is None), key=lambda n: (-latest(n), n))
    return [
        {"name": name, "seen": [rows[name][source] for source in SOURCES if source in rows[name]]}
        for name in current + past
    ]


def random_case(rng: random.Random) -> tuple[list[dict[str, Any]], list[names.SteamAlias], str, str]:
    """Una historia inventada con pocos nombres para que se repitan."""
    pool = ["Ana", "Beto", "Cris", "Dani"]
    base = 1_700_000_000
    alias_stamps = sorted(rng.sample(range(base, base + 900_000), rng.randint(0, 6)), reverse=True)
    aliases = [names.SteamAlias(rng.choice(pool), float(stamp)) for stamp in alias_stamps]
    used = set(alias_stamps)
    history: list[dict[str, Any]] = []
    for _ in range(rng.randint(0, 8)):
        stamp = rng.randrange(base - 900_000, base + 900_000)
        while stamp in used:
            stamp = rng.randrange(base - 900_000, base + 900_000)
        used.add(stamp)
        history.append(
            {"source": rng.choice(SOURCES), "name": rng.choice(pool), "last_seen": float(stamp)}
        )
    dayz_name = rng.choice(pool + [""])
    steam_name = rng.choice(pool + [""])
    return history, aliases, dayz_name, steam_name


def test_used_names_con_azar_repite_pocos_nombres_y_coincide_con_la_version_lenta() -> None:
    rng = random.Random(20261226)
    for _ in range(250):
        history, aliases, dayz_name, steam_name = random_case(rng)
        got = names.used_names(history, aliases, dayz_name=dayz_name, steam_name=steam_name)
        expected = slow_used_names(history, aliases, dayz_name=dayz_name, steam_name=steam_name)
        got_names = [item["name"] for item in got]
        assert len(got_names) == len(set(got_names))
        assert set(got_names) == {item["name"] for item in expected}
        assert got == expected
