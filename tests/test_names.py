"""Nombre visible por Steam64 (BRIEF H1): perfil de Steam, prioridad DayZ/Steam y refresco.

Todo con `http_get` y reloj falsos: sin red y sin `time.sleep`. El hilo del
refresco, cuando se prueba de verdad, se libera con `threading.Event` y se
espera con `join`/`wait` acotados.
"""

from __future__ import annotations

import datetime as dt
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from sgpanel import names, users
from sgpanel.app import Panel
from sgpanel.sources.adm import AdmEvent, AdmState
from sgpanel.sources.groups import Group, GroupsState, Member

STEAM64 = "76561190000000001"
OTHER64 = "76561190000000002"
T0 = 1_800_000_000.0

PROFILE_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    "<profile>\n"
    "  <steamID64>76561190000000001</steamID64>\n"
    "  <steamID><![CDATA[Dev]]></steamID>\n"
    "  <onlineState>offline</onlineState>\n"
    "</profile>\n"
)


class FakeGet:
    """Doble del GET: apunta la URL y devuelve (o lanza) lo que se le diga."""

    def __init__(self, body: object = PROFILE_XML, error: BaseException | None = None) -> None:
        self.body = body
        self.error = error
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float = names.DEFAULT_TIMEOUT) -> object:
        self.calls.append((url, timeout))
        if self.error is not None:
            raise self.error
        return self.body


def xml_with(text: str) -> str:
    return f"<profile><steamID64>{STEAM64}</steamID64><steamID><![CDATA[{text}]]></steamID></profile>"


# -- fetch_steam_name --------------------------------------------------------


def test_fetch_lee_el_nombre_del_cdata_y_pide_el_perfil_xml() -> None:
    get = FakeGet()

    assert names.fetch_steam_name(STEAM64, http_get=get) == "Dev"
    assert get.calls == [(f"https://steamcommunity.com/profiles/{STEAM64}/?xml=1", 5.0)]


def test_fetch_acepta_texto_y_usa_el_timeout_indicado() -> None:
    get = FakeGet(body=PROFILE_XML)

    assert names.fetch_steam_name(STEAM64, http_get=get, timeout=1.5) == "Dev"
    assert get.calls[0][1] == 1.5


def test_fetch_sin_la_etiqueta_steamid_es_none() -> None:
    body = f"<profile><steamID64>{STEAM64}</steamID64></profile>"

    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=body)) is None


def test_fetch_con_steamid_vacia_es_none() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=xml_with("   "))) is None


def test_fetch_xml_roto_es_none() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body="<profile><steamID>Dev")) is None


def test_fetch_con_respuesta_basura_es_none() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=b"\x00\xffnot xml")) is None


@pytest.mark.parametrize(
    "error",
    [OSError("sin red"), TimeoutError("timeout"), ValueError("basura")],
    ids=["red", "timeout", "inesperado"],
)
def test_fetch_nunca_lanza_y_devuelve_none(error: BaseException) -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(error=error)) is None


def test_fetch_con_respuesta_enorme_es_none() -> None:
    huge = PROFILE_XML.encode() + b" " * (names.MAX_RESPONSE_BYTES + 1)

    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=huge)) is None


@pytest.mark.parametrize(
    "bad", ["", "123", "7656119", "7656119000000000", "7656119000000000x", "765611900000000012"]
)
def test_fetch_con_steam64_invalido_no_llama_a_http_get(bad: str) -> None:
    get = FakeGet()

    assert names.fetch_steam_name(bad, http_get=get) is None
    assert get.calls == []


def test_fetch_recorta_espacios_y_limita_a_64_caracteres() -> None:
    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=xml_with("  Dev  "))) == "Dev"

    long_name = "A" * 100
    got = names.fetch_steam_name(STEAM64, http_get=FakeGet(body=xml_with(long_name)))
    assert got == "A" * names.MAX_NAME_CHARS


def test_clean_name_quita_caracteres_de_control() -> None:
    """Los controles caen fuera del nombre (incluidos los saltos, que parten palabras)."""
    assert names.clean_name("  De\x00v\x1b  ") == "Dev"
    assert names.clean_name("De\r\nv\tX") == "DevX"
    assert names.clean_name(None) == ""
    assert names.clean_name("A" * 100) == "A" * names.MAX_NAME_CHARS


def test_fetch_tolera_namespaces_en_el_xml() -> None:
    body = f'<profile xmlns="https://steamcommunity.com/x"><steamID>Nexo</steamID></profile>'

    assert names.fetch_steam_name(STEAM64, http_get=FakeGet(body=body)) == "Nexo"


# -- prioridad del nombre (BRIEF H1 §4) --------------------------------------


def test_resolve_prioridad_dayz_steam_y_nada() -> None:
    assert names.resolve("Dev", "SteamDev") == {
        "name": "Dev",
        "dayz_name": "Dev",
        "steam_name": "SteamDev",
    }
    assert names.resolve("", "SteamDev") == {
        "name": "SteamDev",
        "dayz_name": "",
        "steam_name": "SteamDev",
    }
    assert names.resolve(None, None) == {"name": "", "dayz_name": "", "steam_name": ""}


# -- cuándo se pregunta a Steam ---------------------------------------------


def test_due_for_attempt_solo_sin_nombre_y_pasadas_24_horas() -> None:
    day = names.ATTEMPT_INTERVAL_SECONDS
    # Con nombre de Steam no se pregunta nunca.
    assert names.due_for_attempt("Dev", None, T0) is False
    # Sin nombre y sin intento previo, toca.
    assert names.due_for_attempt("", None, T0) is True
    assert names.due_for_attempt("", T0 - 60, T0) is False  # recién intentado
    assert names.due_for_attempt("", T0 - day + 1, T0) is False  # menos de 24 h
    assert names.due_for_attempt("", T0 - day - 1, T0) is True  # más de 24 h


def test_due_records_filtra_las_fichas_que_tocan() -> None:
    records = [
        {"steam64": STEAM64, "name": ""},
        {"steam64": OTHER64, "name": "Ya tiene"},
        {"steam64": "no-es-steam64", "name": ""},
    ]
    attempts = {OTHER64: 0.0}

    assert names.due_records(records, attempts, T0) == [STEAM64]


# -- refresco en segundo plano ----------------------------------------------


def state_for(get: object, spawn: object = None) -> SimpleNamespace:
    state = SimpleNamespace(steam_get=get)
    if spawn is not None:
        state.name_spawn = spawn
    return state


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "panel.db"
    users.init(path)
    users.record_login(path, STEAM64, "", T0)
    return path


def test_refresher_guarda_el_nombre_de_steam_y_la_hora_del_intento(db: Path) -> None:
    get = FakeGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))

    assert refresher.refresh([STEAM64], T0) == [STEAM64]

    assert users.get(db, STEAM64)["name"] == "Dev"
    assert users.name_attempts(db) == {STEAM64: T0}
    assert len(get.calls) == 1


def test_refresher_sin_nombre_no_borra_el_que_hubiera(db: Path) -> None:
    users.record_login(db, STEAM64, "Viejo", T0)
    refresher = names.SteamNameRefresher(
        db, state=state_for(FakeGet(error=OSError("sin red")), lambda job: job())
    )

    refresher.refresh([STEAM64], T0)

    assert users.get(db, STEAM64)["name"] == "Viejo"
    assert users.name_attempts(db) == {STEAM64: T0}


def test_refresher_no_repite_antes_de_24_horas(db: Path) -> None:
    """La segunda lectura de `/api/users` no vuelve a preguntar dentro de 24 h."""
    get = FakeGet(error=OSError("sin red"))
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))
    records = users.list_users(db)

    first = names.due_records(records, users.name_attempts(db), T0)
    refresher.refresh(first, T0)

    later = T0 + 3600
    second = names.due_records(users.list_users(db), users.name_attempts(db), later)
    refresher.refresh(second, later)

    assert first == [STEAM64]
    assert second == []
    assert len(get.calls) == 1

    # Pasadas 24 h vuelve a tocar.
    after = T0 + names.ATTEMPT_INTERVAL_SECONDS + 1
    assert names.due_records(users.list_users(db), users.name_attempts(db), after) == [STEAM64]


def test_refresher_ignora_un_steam64_invalido(db: Path) -> None:
    get = FakeGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get, lambda job: job()))

    assert refresher.refresh(["", "123"], T0) == []
    assert get.calls == []


class BlockingGet:
    """GET que se queda hasta que el test lo libera (sin `sleep`)."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, url: str, timeout: float = names.DEFAULT_TIMEOUT) -> str:
        self.started.set()
        self.release.wait(timeout=5.0)
        return PROFILE_XML


def test_refresher_hace_como_mucho_un_lote_a_la_vez(db: Path) -> None:
    get = BlockingGet()
    refresher = names.SteamNameRefresher(db, state=state_for(get))

    assert refresher.refresh([STEAM64], T0) == [STEAM64]
    assert get.started.wait(5.0), "el lote no llegó a Steam"
    try:
        # Con el lote en curso no se encola otro ni se espera.
        assert refresher.refresh([OTHER64], T0) == []
        assert refresher.busy is True
    finally:
        get.release.set()
        refresher.wait(5.0)

    assert refresher.busy is False
    assert users.get(db, STEAM64)["name"] == "Dev"
    # El otro no se ha pedido: se reintentará en la siguiente lectura.
    assert users.get(db, OTHER64) is None


# -- de dónde sale el nombre DayZ (Panel.dayz_names) ------------------------


def adm_state(uid: str, name: str) -> AdmState:
    """Estado del ADM con un único evento (`latest`) para ese uid."""
    event = AdmEvent(
        at=dt.datetime(2026, 12, 3, 18, 23, 57, tzinfo=dt.timezone.utc),
        name=name,
        uid=uid,
        kind="connected",
        text=name,
    )
    state = AdmState(status="ok")
    state.latest[uid] = event
    return state


def groups_state(members: list[tuple[str, str]]) -> GroupsState:
    group = Group(
        id="grp",
        name="Nexo",
        leader_uid=members[0][0] if members else "",
        members=[Member(uid=uid, name=name, join_timestamp_ms=0) for uid, name in members],
    )
    return GroupsState(status="ok", groups=[group])


def test_dayz_by_steam_grupo_primero_y_adm_si_no_hay_grupo() -> None:
    from sgpanel import identity

    adm_uid = identity.steam64_to_uid(OTHER64)
    gstate = groups_state([(STEAM64, "Dev")])
    astate = adm_state(adm_uid, "Ganzua")

    got = Panel.dayz_by_steam(gstate, astate, [STEAM64, OTHER64])

    assert got == {STEAM64: "Dev", OTHER64: "Ganzua"}


def test_dayz_by_steam_el_grupo_manda_sobre_el_adm() -> None:
    from sgpanel import identity

    gstate = groups_state([(STEAM64, "Dev")])
    astate = adm_state(identity.steam64_to_uid(STEAM64), "OtroNombre")

    assert Panel.dayz_by_steam(gstate, astate, [STEAM64]) == {STEAM64: "Dev"}


def test_dayz_by_steam_sin_fuentes_es_vacio() -> None:
    assert Panel.dayz_by_steam(GroupsState(status="missing"), AdmState("missing"), [STEAM64]) == {}
