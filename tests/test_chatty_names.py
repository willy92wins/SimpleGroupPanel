"""Histórico de nicks de jugadores (tests 22-24 del plan base)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from sgpanel import audit, names, users
from sgpanel.central import config as central_config
from sgpanel.central.chatty import ChattyStore
from sgpanel.central.identities import CftoolsIdentities

from .central_helpers import T0, PLAYER, central_client, make_central_config, principal
from .chatty_helpers import Clock
from .groups_helpers import SnapshotBench, steam


def _store(tmp_path: Path, *, now: float = 1_800_000_000.0) -> ChattyStore:
    cfg = make_central_config(tmp_path)
    spec = central_config.load(cfg)
    users.init(cfg.db_path)
    # `cftools_identities` es del esquema del central (`store.init_db`).
    from sgpanel.central.store import init_db as central_init

    central_init(cfg.db_path)
    return ChattyStore(cfg.db_path, spec.chatty, clock=lambda: now)


# -- 22. enganche de `record_name_attempt` ----------------------------------


def test_un_acierto_guarda_el_nick_y_conserva_el_viejo(tmp_path: Path):
    store = _store(tmp_path)
    users.record_name_attempt(store.db_path, PLAYER, "Pepe", 1_800_000_000.0, ok=True)
    users.record_name_attempt(store.db_path, PLAYER, "Pepe Nuevo", 1_800_000_600.0, ok=True)
    names = store.names_map(PLAYER)[PLAYER]
    assert {item["name"] for item in names} == {"Pepe", "Pepe Nuevo"}
    assert all(item["source"] == "steam" for item in names)


def test_un_fallo_no_escribe_el_historico(tmp_path: Path):
    store = _store(tmp_path)
    users.record_name_attempt(store.db_path, PLAYER, "Pepe", 1_800_000_000.0, ok=False)
    assert store.names_map(PLAYER) == {}


def test_los_nombres_de_cftools_tambien_entran(tmp_path: Path):
    store = _store(tmp_path)
    identities = CftoolsIdentities(store.db_path)
    identities.record_gsm(
        [{"cftools_id": "abcdef0123456789abcdef01", "steam64": PLAYER, "name": "Pepe CFTools"}],
        1_800_000_000.0,
    )
    identities.record_player("abcdef0123456789abcdef01", "Pepe Viejo", 1_800_000_100.0)
    rows = store.names_map(PLAYER)[PLAYER]
    assert {item["name"] for item in rows} == {"Pepe CFTools", "Pepe Viejo"}
    assert all(item["source"] == "cftools" for item in rows)


# -- 23. siembra idempotente ------------------------------------------------


def test_siembra_desde_steam_y_cftools_es_idempotente(tmp_path: Path):
    store = _store(tmp_path)
    conn = audit.connect(store.db_path)
    try:
        conn.execute(
            "INSERT INTO steam_profiles (steam64, name, avatar_url, fetched_at) "
            "VALUES (?, 'Pepe Steam', '', 1.0)",
            (PLAYER,),
        )
        conn.execute(
            "INSERT INTO cftools_identities (cftools_id, steam64, name, name_source, fetched_at) "
            "VALUES ('abcdef0123456789abcdef01', ?, 'Pepe CFTools', 'gsm', 1.0)",
            (PLAYER,),
        )
        conn.commit()
    finally:
        conn.close()
    first = store.seed_names(now=1_800_000_000.0)
    assert first == 2
    second = store.seed_names(now=1_800_000_100.0)
    assert second == 0
    names = {item["name"] for item in store.names_map(PLAYER)[PLAYER]}
    assert names == {"Pepe Steam", "Pepe CFTools"}


# -- 24. nombres DayZ con tope de escrituras --------------------------------


def test_los_nombres_dayz_se_escriben_con_tope_de_10_minutos(tmp_path: Path):
    store = _store(tmp_path)
    players = {PLAYER: "Survivor"}
    assert store.remember_dayz_names(players, now=1_800_000_000.0) == 1
    # El mismo nombre dentro de los 10 min no vuelve a escribir.
    assert store.remember_dayz_names(players, now=1_800_000_100.0) == 0
    # Pasados los 10 min, refresca `last_seen`.
    assert store.remember_dayz_names(players, now=1_800_000_700.0) == 1
    rows = store.names_map(PLAYER)[PLAYER]
    assert len(rows) == 1 and rows[0]["last_seen"] == 1_800_000_700.0
    # Un nombre nuevo escribe aunque esté dentro del tope.
    assert store.remember_dayz_names({PLAYER: "Otro Nick"}, now=1_800_000_800.0) == 1
    assert len(store.names_map(PLAYER)[PLAYER]) == 2


def test_la_vuelta_de_vigilancia_no_relee_la_foto_por_cada_conectado(tmp_path: Path, monkeypatch):
    """Copiaba la foto entera de cada servidor por cada conectado: con 60 jugadores, segundos cada medio minuto."""

    class Players(list):
        walks = 0

        def __iter__(self):
            type(self).walks += 1
            return super().__iter__()

    monkeypatch.setattr(names, "refresher_for", lambda *_: SimpleNamespace(refresh=lambda *_: []))
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True), clock=Clock(T0)) as client:
        bench = SnapshotBench(client, cfg, Clock(T0))
        walks = []
        for online in (2, 40):
            bench.snapshot(players=[{"steam64": steam(n), "dayz_name": f"Nick {n}", "online": True} for n in range(online)])
            state = bench.central.store.photo("nexo-1")["state"]
            state["players"] = Players(state["players"])
            Players.walks = 0
            bench.central.chatty.evaluate(T0)
            walks.append(Players.walks)
        assert walks[0] == walks[1] > 0
        nicks = bench.central.chatty.store.names_map(steam(39))[steam(39)]
        assert [item["name"] for item in nicks] == ["Nick 39"]
