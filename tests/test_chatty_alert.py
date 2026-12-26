"""Alerta anti stream sniping: coincidencia, exclusiones y ciclo de vida (15-21).

Se hace con la app central completa para comprobar lo que no se puede fallar:
la incidencia lleva `server_id` del servidor donde juega el jugador y sale en
`GET /api/servers/{id}/incidents`. El reloj es el del test (`Clock`), así que la
foto sigue fresca aunque se evalúe «un día después».
"""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from sgpanel import audit
from sgpanel.central.chatty import ChattyStore, init_db, name_score, normalize_exact, normalize_loose
from sgpanel.central.chatty_match import build_matcher, find_matches

from .central_helpers import (
    PLAYER,
    T0,
    TOKEN_A,
    TOKEN_B,
    central_client,
    make_central_config,
    online_player,
    post,
    principal,
    snapshot_payload,
)
from .chatty_helpers import Clock

RULE = "stream_sniping_suspect"
RULE_POSSIBLE = "stream_sniping_possible"

#: El streamer del canal de demo: juega en nexo-1, como el sospechoso.
STREAMER = "76561190000000077"


def _send_snapshot(
    client, players, *, now: float, server_id: str = "nexo-1", token: str = TOKEN_A
) -> None:
    if server_id == "nexo-1" and not any(p.get("steam64") == STREAMER for p in players):
        players = [*players, online_player(STREAMER, name="ElStreamer")]
    body = snapshot_payload(server_id, players=players, sent_at=now)
    response = client.post(
        "/agent/v1/snapshot", json=body, headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200, response.text


def _set_steam_profile(cfg, steam64: str, name: str) -> None:
    conn = audit.connect(cfg.db_path)
    try:
        conn.execute(
            "INSERT INTO steam_profiles (steam64, name, avatar_url, fetched_at) "
            "VALUES (?, ?, '', ?) ON CONFLICT(steam64) DO UPDATE SET name = excluded.name",
            (steam64, name, T0),
        )
        conn.commit()
    finally:
        conn.close()


@contextlib.contextmanager
def env(tmp_path: Path, *, players=None, chatty: dict | None = None):
    """App central con Chatty activo, reloj de test y una foto fresca."""
    cfg = make_central_config(tmp_path, central={"chatty": chatty or {"enabled": True}})
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        central = client.app.state.central
        _send_snapshot(
            client,
            players if players is not None else [online_player(PLAYER, name="Jugador")],
            now=clock(),
        )
        channel = central.chatty_store.add_channel(login="canal_demo")
        central.chatty_store.set_streamer_steam64(int(channel["id"]), STREAMER)
        channel = {**channel, "streamer_steam64": STREAMER}
        yield client, central, cfg, channel, clock


def _incidents(cfg, rule: str = RULE) -> list[dict]:
    return audit.active_incidents(cfg.db_path, rule)


def _possible(cfg) -> list[dict]:
    return _incidents(cfg, RULE_POSSIBLE)


def _viewers(central, channel, *logins: str, at: float) -> None:
    for login in logins:
        central.chatty_store.open_presence(int(channel["id"]), login, at=at, source="irc")


# -- 15. nick de Steam actual y bandeja del servidor -------------------------


def test_nick_de_steam_actual_abre_aviso_en_el_servidor_correcto(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        _set_steam_profile(cfg, PLAYER, "Sn1per Joe")
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        found = _incidents(cfg)
        assert len(found) == 1
        incident = found[0]
        assert incident["severity"] == "warning"
        assert incident["server_id"] == "nexo-1"
        assert "sniperjoe" in incident["title"]
        evidence = incident["evidence"]
        assert evidence["match_rule"] == "approx"
        assert evidence["score"] == 1.0
        assert evidence["name_source"] == "steam_current"
        assert evidence["server_id"] == "nexo-1"
        # Y sale en la bandeja del servidor donde juega el jugador.
        inbox = client.get("/api/servers/nexo-1/incidents").json()
        assert any(item["rule"] == RULE for item in inbox["incidents"])
        other = client.get("/api/servers/nexo-2/incidents").json()
        assert not any(item["rule"] == RULE for item in other["incidents"])


# -- 16-17. otros orígenes del nick -----------------------------------------


def test_nick_pasado_de_steam(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        _set_steam_profile(cfg, PLAYER, "Otro Nombre")
        central.chatty_store.remember_name(PLAYER, "steam", "Sniper Joe", now=clock() - 86400)
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        incident = _incidents(cfg)[0]
        assert incident["evidence"]["name_source"] == "steam_past"
        assert incident["evidence"]["player_name"] == "Sniper Joe"


def test_nombre_dayz_de_la_foto(tmp_path: Path):
    with env(tmp_path, players=[online_player(PLAYER, name="Sn1per_Joe99")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        incident = _incidents(cfg)[0]
        assert incident["evidence"]["name_source"] == "dayz"
        assert incident["evidence"]["player_name"] == "Sn1per_Joe99"


def test_nombre_de_cftools(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        central.chatty_store.remember_name(PLAYER, "cftools", "Sniper Joe", now=clock())
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        incident = _incidents(cfg)[0]
        assert incident["evidence"]["name_source"] == "cftools"


# -- 18. exclusiones ---------------------------------------------------------


def _replace_photo(central, name: str, now: float) -> None:
    central.store.apply_snapshot(
        snapshot_payload(
            "nexo-1",
            players=[online_player(PLAYER, name=name), online_player(STREAMER, name="ElStreamer")],
            sent_at=now,
        )
    )


def test_exclusiones_no_abren_incidencia(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        store = central.chatty_store
        channel_id = int(channel["id"])

        # Nombre corto (< 5): nunca.
        _replace_photo(central, "Alx", clock())
        _viewers(central, channel, "alx", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert _incidents(cfg) == []

        # Nombre común por defecto de DayZ.
        _replace_photo(central, "Survivor", clock())
        store.open_presence(channel_id, "survivor", at=clock() - 30)
        central.evaluate_incidents(clock() + 1)
        assert _incidents(cfg) == []

        # Bot del chat.
        store.remember_name(PLAYER, "dayz", "Nightbot", now=clock())
        store.open_presence(channel_id, "nightbot", at=clock() - 30)
        central.evaluate_incidents(clock() + 2)
        assert _incidents(cfg) == []

        # El propio streamer.
        store.remember_name(PLAYER, "dayz", "Sniper Joe", now=clock())
        store.set_streamer_steam64(channel_id, PLAYER)
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock() + 3)
        assert _incidents(cfg) == []

        # Con el streamer de verdad (conectado en el mismo servidor) vuelve a coincidir.
        store.set_streamer_steam64(channel_id, STREAMER)
        central.evaluate_incidents(clock() + 4)
        assert len(_incidents(cfg)) == 1

        # Directo apagado (`live = false`): no se evalúa.
        for incident in _incidents(cfg):
            audit.close_incident(cfg.db_path, int(incident["id"]), by="test", note="limpieza")
        central.chatty._rt(channel_id)["live"] = False
        central.evaluate_incidents(clock() + 5)
        assert _incidents(cfg) == []


# -- 19. coincidencia aproximada --------------------------------------------


def test_sn1per_joe99_casa_con_sniperjoe_y_sniperjoettv(tmp_path: Path):
    with env(tmp_path, players=[online_player(PLAYER, name="Sn1per_Joe99")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        _viewers(central, channel, "sniperjoe", "sniperjoettv", at=clock() - 30)
        central.evaluate_incidents(clock())
        found = _incidents(cfg)
        # Un aviso por jugador, canal y día; las dos cuentas van en la evidencia.
        assert len(found) == 1
        pairs = {item["viewer_login"]: item["score"] for item in found[0]["evidence"]["matches"]}
        assert pairs["sniperjoe"] == 1.0
        assert 0.85 <= pairs["sniperjoettv"] < 1.0
        assert found[0]["evidence"]["viewer_login"] == "sniperjoe"
        assert "idéntico a" in found[0]["title"] or "parecido al 100 %" in found[0]["title"]


def test_un_nombre_con_tilde_avisa_igual(tmp_path: Path):
    """En Twitch no hay tildes ni eñes: se quita la marca, no la letra."""
    with env(tmp_path, players=[online_player(PLAYER, name="Ángel")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        _viewers(central, channel, "angel", at=clock() - 30)
        central.evaluate_incidents(clock())
        found = _incidents(cfg)
        assert len(found) == 1
        assert found[0]["evidence"]["player_name"] == "Ángel"
        assert found[0]["evidence"]["score"] == 1.0


def test_cada_letra_con_marca_se_compara_sin_ella():
    for name, login in (
        ("Iñaki", "inaki"),
        ("Toñín", "tonin"),
        ("PINGÜINO", "pinguino"),
        ("Señor Lobo", "senorlobo"),
        ("A\u0301ngel", "angel"),  # la misma tilde, escrita aparte
    ):
        assert normalize_exact(name) == normalize_loose(name) == login
    assert normalize_loose("Ñ1c0_99") == "nico"
    # Lo que no tiene letra de Twitch detrás sigue sin contar.
    assert normalize_exact("Иван 漢字") == ""


def test_un_nombre_acabado_en_numero_avisa(tmp_path: Path):
    with env(tmp_path, players=[online_player(PLAYER, name="Carlos")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        _viewers(central, channel, "carlos1988", at=clock() - 30)
        central.evaluate_incidents(clock())
        found = _incidents(cfg)
        assert len(found) == 1
        assert "parecido al 95 % a «carlos1988»" in found[0]["title"]


def test_el_numero_del_final_no_cuenta_si_lo_lleva_uno_solo():
    def score(player: str, login: str, threshold: float = 0.85) -> float | None:
        viewers = [{"user_login": login, "user_name": login, "first_seen": T0}]
        found = find_matches(
            _players(player), viewers, threshold=threshold, min_name_length=5, ignore_names=["survivor"]
        )
        return found[0]["score"] if found else None

    for player, login in (
        ("Carlos", "carlos1988"),
        ("Carlos1988", "carlos"),
        ("C4rl0s", "carlos_1988_"),
        ("Carlos (1988)", "carlos"),
        ("Ángel", "angel2001"),
    ):
        assert score(player, login) == 0.95, (player, login)
        assert score(player, login, threshold=1.0) is None, (player, login)
    # Lo que ya era idéntico lo sigue siendo, también si la cifra es una letra.
    for player, login in (("Carlos1988", "carlos1988"), ("Carlos99", "carlos"), ("Anton10", "antonio")):
        assert score(player, login) == 1.0, (player, login)
    for player, login in (
        ("Carlos77", "carlos1988"),  # cada uno con el suyo: son otros
        ("Carlos2001", "carlos1988"),
        ("Carl", "carl1988"),  # demasiado corto
        ("Survivor (13)", "survivor"),  # el nombre por defecto de DayZ nunca avisa
        ("Survivor (13)", "survivorie"),
        ("Survivor", "survivor1988"),
    ):
        assert score(player, login) is None, (player, login)


def test_nombres_cortos_y_parecidos_lejanos_no_casan(tmp_path: Path):
    with env(tmp_path, players=[online_player(PLAYER, name="alexis")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        # `alex` normaliza a 4 caracteres: por debajo de `min_name_length`.
        _viewers(central, channel, "alex", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert _incidents(cfg) == []
        # `ramiro` se queda por debajo del umbral 0,85.
        _viewers(central, channel, "ramiro", at=clock() - 30)
        central.evaluate_incidents(clock() + 1)
        assert _incidents(cfg) == []


# -- 20. ciclo de vida -------------------------------------------------------


def test_touch_mientras_sigue_y_cierre_automatico(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        _set_steam_profile(cfg, PLAYER, "Sniper Joe")
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        first = _incidents(cfg)[0]
        central.evaluate_incidents(clock() + 20)
        again = _incidents(cfg)[0]
        assert again["id"] == first["id"]
        assert float(again["updated_at"]) > float(first["updated_at"])
        # El espectador se va: a los 600 s sin condición se cierra sola.
        central.chatty_store.close_presence(int(channel["id"]), "sniperjoe", at=clock() + 21)
        central.evaluate_incidents(clock() + 21 + 570)
        assert [item["state"] for item in _incidents(cfg)] == ["open"]
        summary = central.evaluate_incidents(clock() + 21 + 601)
        assert summary["chatty"]["closed"] == 1
        assert _incidents(cfg) == []
        closed = audit.list_incidents(cfg.db_path, state="closed", limit=10)
        assert any(item["rule"] == RULE for item in closed)


def test_cierre_manual_no_reabre_ese_dia_y_si_al_siguiente(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        _set_steam_profile(cfg, PLAYER, "Sniper Joe")
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        incident = _incidents(cfg)[0]
        audit.close_incident(cfg.db_path, int(incident["id"]), by="test", note="revisado")
        central.evaluate_incidents(clock() + 5)
        assert _incidents(cfg) == []
        # Al día siguiente la clave (con el día) cambia y vuelve a avisar; el
        # agente sigue publicando fotos, así que el jugador sigue en línea.
        clock.advance(86400)
        _replace_photo(central, "Sniper Joe", clock())
        central.evaluate_incidents(clock())
        assert len(_incidents(cfg)) == 1


# -- 21. registro de coincidencias ------------------------------------------


def test_la_coincidencia_sobrevive_al_aviso(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        _set_steam_profile(cfg, PLAYER, "Sniper Joe")
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        central.evaluate_incidents(clock() + 20)
        matches = central.chatty_store.matches(steam64=PLAYER)
        assert len(matches) == 1
        assert matches[0]["viewer_login"] == "sniperjoe"
        assert matches[0]["name_source"] == "steam_current"
        assert matches[0]["match_rule"] == "approx"
        assert matches[0]["last_at"] == clock() + 20
        assert matches[0]["incident_id"] == int(_incidents(cfg)[0]["id"])
        listed = client.get("/api/chatty/matches", params={"steam64": PLAYER}).json()
        assert len(listed["matches"]) == 1


# -- prefiltro de coincidencias (ronda de arreglos 1) -----------------------


def _players(name: str) -> dict[str, list[tuple[str, str, str]]]:
    return {PLAYER: [(normalize_loose(name), name, "steam_current")]}


def test_un_nick_repetitivo_identico_casa_igual():
    """`lalalalala` comparte 2 bigramas distintos pero es idéntico: 1.0."""
    viewers = [{"user_login": "lalalalala", "user_name": "lalalalala", "first_seen": T0}]
    found = find_matches(
        _players("lalalalala"), viewers, threshold=0.70, min_name_length=3
    )
    assert len(found) == 1
    assert found[0]["score"] == 1.0
    assert found[0]["steam64"] == PLAYER


def test_el_prefiltro_no_descarta_ningun_par_que_alcance_el_umbral():
    """La cota de bigramas con multiplicidad conserva todos los pares válidos."""
    pairs = [
        ("lalalalala", "lalalalala"),
        ("ababababa", "babababab"),
        ("sniperjoe", "sn1perj0e"),
        ("alexis", "alex5"),
        ("sn1per_joe99", "sniperjoe"),
        ("ramiro", "alexis"),
        ("DayZSurvivor", "dayzsurvivor"),
        ("aaaaab", "baaaaa"),
    ]
    for left, right in pairs:
        needle = normalize_loose(left)
        other = normalize_loose(right)
        expected = name_score(needle, other)
        matcher = build_matcher(
            _players(right), threshold=0.70, min_name_length=3
        )
        hits = matcher.best(needle) if len(needle) >= 2 else []
        found = [entry for _score, entry in hits if entry[1] == other]
        if expected >= 0.70:
            assert found, f"se perdió el par {left!r}/{right!r} (score {expected:.2f})"
        else:
            assert not found, f"se coló el par {left!r}/{right!r} (score {expected:.2f})"



def _reference_best(names: list[str], needle: str, threshold: float) -> list[tuple[float, str]]:
    """El filtro documentado de `_Matcher.best`, aplicado a todos los nombres sin índice.

    Ventana de longitudes; después, pares comunes con multiplicidad: bigramas
    contra `ceil((1,5t - 1)(la + lb) - 1)` si esa cota es positiva; si no, pares
    a distancia 1 o 2 contra `ceil((t - 0,5)(la + lb) - 1)` si esta lo es; si
    tampoco, ninguno. Por último `ratio()`.
    """
    import math

    def pairs(text: str, reach: int) -> dict[str, int]:
        counts: dict[str, int] = {}
        for start in range(len(text)):
            for end in range(start + 1, min(start + reach + 1, len(text))):
                counts[text[start] + text[end]] = counts.get(text[start] + text[end], 0) + 1
        return counts

    def common(left: str, right: str, reach: int) -> int:
        mine, theirs = pairs(left, reach), pairs(right, reach)
        return sum(min(count, theirs.get(pair, 0)) for pair, count in mine.items())

    if len(needle) < 2:
        return []
    out = []
    for other in names:
        if other == needle:
            out.append((1.0, other))
            continue
        left, right = len(needle), len(other)
        if 2.0 * min(left, right) / (left + right) < threshold:
            continue
        bigram_need = math.ceil((1.5 * threshold - 1.0) * (left + right) - 1.0 - 1e-9)
        skip_need = math.ceil((threshold - 0.5) * (left + right) - 1.0 - 1e-9)
        if bigram_need >= 1:
            if common(needle, other, 1) < bigram_need:
                continue
        elif skip_need >= 1:
            if common(needle, other, 2) < skip_need:
                continue
        score = name_score(needle, other)
        if score >= threshold:
            out.append((score, other))
    return sorted(out)


def test_el_indice_con_muchas_longitudes_aplica_el_mismo_filtro_a_cada_nombre():
    """Con jugadores de muchas longitudes, `best()` = el filtro nombre a nombre.

    El bucle calcula una vez por longitud los bigramas mínimos y la ventana de
    longitudes; aquí se comprueba que eso no pierde ni cuela ningún par frente a
    aplicar el filtro a cada nombre por separado, y que todo lo que devuelve
    alcanza el umbral de verdad.
    """
    import random

    rng = random.Random(20261214)
    alphabets = ("abcdefghijklmnopqrstuvwxyz0123456789", "abl")

    def make(low: int, high: int) -> str:
        alphabet = alphabets[rng.random() < 0.2]
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(low, high)))

    names = sorted({make(2, 16) for _ in range(250)} | {"lalalalala", "abababab", "aaaa"})
    players = {f"7656119000000{index:04d}": [(name, name, "steam_current")] for index, name in enumerate(names)}
    needles = [make(2, 16) for _ in range(300)]
    for name in rng.sample(names, 80):
        chars = list(name)
        chars[rng.randrange(len(chars))] = rng.choice("abl0")
        needles += [name, "".join(chars), name + "x", name[1:]]
    needles += ["lalalalal", "alalalala", "abababa", "aaa"]
    for threshold in (0.70, 0.80, 0.90):
        matcher = build_matcher(players, threshold=threshold, min_name_length=2)
        for needle in needles:
            got = sorted((score, entry[1]) for score, entry in matcher.best(needle))
            assert got == _reference_best(names, needle, threshold), (threshold, needle)
            assert all(name_score(needle, other) >= threshold for _score, other in got)


def test_best_coincide_con_la_fuerza_bruta_en_alfabetos_pequenos():
    """`best()` devuelve exactamente los nombres con `name_score >= t`.

    Con alfabetos de 2-4 letras salen pares que alcanzan el umbral con bloques
    casados adyacentes en una de las cadenas, e incluso sin ningún bigrama común
    (`aaab0` / `a0a0a0` puntúa 0,727). La fuerza bruta compara el needle con
    todos los nombres, sin índice ni cotas.
    """
    import random

    rng = random.Random(20261215)
    alphabets = ("ab", "a0", "ab0", "abl0")

    def make() -> str:
        alphabet = rng.choice(alphabets)
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(5, 14)))

    names = sorted({make() for _ in range(300)} | {"a0a0a0", "aaab0"})
    players = {f"7656119000000{index:04d}": [(name, name, "steam_current")] for index, name in enumerate(names)}
    needles = [make() for _ in range(300)] + ["aaab0", "a0a0a0"]
    for threshold in (0.70, 0.80, 0.85):
        matcher = build_matcher(players, threshold=threshold, min_name_length=2)
        missing: list[tuple[str, str, float]] = []
        for needle in needles:
            got = sorted((score, entry[1]) for score, entry in matcher.best(needle))
            expected = sorted(
                (name_score(needle, other), other)
                for other in names
                if name_score(needle, other) >= threshold
            )
            if got != expected:
                missing += [(needle, other, score) for score, other in set(expected) - set(got)]
                assert set(got) <= set(expected), (threshold, needle)
        assert not missing, (threshold, len(missing), missing[:5])


def test_anadir_un_jugador_despues_de_buscar_no_usa_cotas_viejas():
    """Las cotas por longitud se recalculan si el índice cambia."""
    matcher = build_matcher(_players("abcdef"), threshold=0.80, min_name_length=3)
    assert matcher.best("abcdefghijklmnop") == []
    matcher.add("76561190000000999", "abcdefghijklmnoq", "abcdefghijklmnoq", "steam_current")
    hits = matcher.best("abcdefghijklmnop")
    assert [entry[1] for _score, entry in hits] == ["abcdefghijklmnoq"]


# -- solo en el mismo servidor que el streamer (18-12-2026) -------------------


def test_sospechoso_en_otro_servidor_no_avisa(tmp_path: Path):
    """El parecido existe, pero el jugador está en nexo-2 y el streamer en nexo-1."""
    with env(tmp_path, players=[]) as (client, central, cfg, channel, clock):
        _send_snapshot(
            client,
            [online_player(PLAYER, name="Sn1per Joe")],
            now=clock(),
            server_id="nexo-2",
            token=TOKEN_B,
        )
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert _incidents(cfg) == []


def test_mismo_servidor_que_el_streamer_si_avisa(tmp_path: Path):
    with env(tmp_path, players=[online_player(PLAYER, name="Sn1per Joe")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        found = _incidents(cfg)
        assert len(found) == 1
        assert found[0]["server_id"] == "nexo-1"


def test_streamer_desconectado_no_avisa(tmp_path: Path):
    with env(tmp_path, players=[]) as (client, central, cfg, channel, clock):
        # Foto de nexo-1 sin el streamer (se manda a mano, sin el relleno de `_send_snapshot`).
        body = snapshot_payload(
            "nexo-1", players=[online_player(PLAYER, name="Sn1per Joe")], sent_at=clock()
        )
        response = client.post(
            "/agent/v1/snapshot", json=body, headers={"Authorization": f"Bearer {TOKEN_A}"}
        )
        assert response.status_code == 200, response.text
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert _incidents(cfg) == []


def test_canal_sin_steam64_del_streamer_no_avisa(tmp_path: Path):
    with env(tmp_path, players=[online_player(PLAYER, name="Sn1per Joe")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        central.chatty_store.set_streamer_steam64(int(channel["id"]), "")
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert _incidents(cfg) == []
        found = _possible(cfg)
        assert len(found) == 1
        assert found[0]["evidence"]["reason"] == "no_streamer_steam64"
        assert "streamer_server_id" not in found[0]["evidence"]


# -- historial de posibles stream sniping (18-12-2026) -----------------------


def test_jugador_en_otro_servidor_deja_posible_sin_aviso(tmp_path: Path):
    """El parecido es de un jugador de nexo-2 con el streamer en nexo-1."""
    with env(tmp_path, players=[]) as (client, central, cfg, channel, clock):
        _send_snapshot(
            client,
            [online_player(PLAYER, name="Sn1per Joe")],
            now=clock(),
            server_id="nexo-2",
            token=TOKEN_B,
        )
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert _incidents(cfg) == []
        found = _possible(cfg)
        assert len(found) == 1
        incident = found[0]
        assert incident["severity"] == "info"
        assert incident["server_id"] == "nexo-2"
        assert incident["title"].startswith("Posible stream sniping: ")
        evidence = incident["evidence"]
        assert evidence["reason"] == "other_server"
        assert evidence["streamer_server_id"] == "nexo-1"
        assert evidence["server_id"] == "nexo-2"
        rows = central.chatty_store.matches(steam64=PLAYER)
        assert len(rows) == 1
        assert rows[0]["kind"] == "possible"
        assert rows[0]["server_id"] == "nexo-2"
        assert rows[0]["incident_id"] == int(incident["id"])
        # Bandeja del servidor donde juega, filtrable por severidad `info`.
        tray = client.get("/api/servers/nexo-2/incidents", params={"severity": "info"}).json()
        assert [item["rule"] for item in tray["incidents"]] == [RULE_POSSIBLE]


def test_streamer_desconectado_deja_posible_con_motivo(tmp_path: Path):
    with env(tmp_path, players=[]) as (client, central, cfg, channel, clock):
        body = snapshot_payload(
            "nexo-1", players=[online_player(PLAYER, name="Sn1per Joe")], sent_at=clock()
        )
        response = client.post(
            "/agent/v1/snapshot", json=body, headers={"Authorization": f"Bearer {TOKEN_A}"}
        )
        assert response.status_code == 200, response.text
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert _incidents(cfg) == []
        found = _possible(cfg)
        assert len(found) == 1
        assert found[0]["severity"] == "info"
        assert found[0]["server_id"] == "nexo-1"
        assert found[0]["evidence"]["reason"] == "streamer_offline"
        assert "streamer_server_id" not in found[0]["evidence"]
        rows = central.chatty_store.matches(steam64=PLAYER)
        assert [row["kind"] for row in rows] == ["possible"]


def test_mismo_servidor_guarda_kind_sniping(tmp_path: Path):
    with env(tmp_path, players=[online_player(PLAYER, name="Sn1per Joe")]) as (
        client,
        central,
        cfg,
        channel,
        clock,
    ):
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert len(_incidents(cfg)) == 1
        assert _possible(cfg) == []
        rows = central.chatty_store.matches(steam64=PLAYER)
        assert [row["kind"] for row in rows] == ["sniping"]
        listed = client.get("/api/chatty/matches", params={"steam64": PLAYER}).json()["matches"]
        assert listed[0]["kind"] == "sniping"


def test_possible_sube_a_sniping_y_no_baja(tmp_path: Path):
    with env(tmp_path, players=[]) as (client, central, cfg, channel, clock):
        _send_snapshot(
            client,
            [online_player(PLAYER, name="Sn1per Joe")],
            now=clock(),
            server_id="nexo-2",
            token=TOKEN_B,
        )
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        channel_id = int(channel["id"])
        rows = central.chatty_store.matches(steam64=PLAYER)
        assert [row["kind"] for row in rows] == ["possible"]
        match_id = int(rows[0]["id"])

        # El jugador pasa a nexo-1 (mismo servidor que el streamer): sube.
        _send_snapshot(client, [], now=clock(), server_id="nexo-2", token=TOKEN_B)
        _send_snapshot(
            client,
            [online_player(PLAYER, name="Sn1per Joe")],
            now=clock(),
            server_id="nexo-1",
            token=TOKEN_A,
        )
        central.evaluate_incidents(clock() + 1)
        rows = central.chatty_store.matches(steam64=PLAYER)
        assert [row["kind"] for row in rows] == ["sniping"]
        assert int(rows[0]["id"]) == match_id

        # Una coincidencia `possible` posterior no rebaja la fila `sniping`.
        row = rows[0]
        central.chatty_store.upsert_match(
            channel_id=channel_id,
            steam64=PLAYER,
            viewer_login=row["viewer_login"],
            player_name=row["player_name"],
            name_source=row["name_source"],
            score=1.0,
            at=clock() + 2,
            server_id="nexo-2",
            kind="possible",
        )
        rows = central.chatty_store.matches(steam64=PLAYER)
        assert [item["kind"] for item in rows] == ["sniping"]
        assert [item["kind"] for item in central.chatty_store.matches(kind="possible")] == []


def test_info_no_suma_a_los_contadores_de_cabecera(tmp_path: Path):
    with env(tmp_path, players=[]) as (client, central, cfg, channel, clock):
        _send_snapshot(
            client,
            [online_player(PLAYER, name="Sn1per Joe")],
            now=clock(),
            server_id="nexo-2",
            token=TOKEN_B,
        )
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        assert len(_possible(cfg)) == 1
        counts = audit.incident_counts(cfg.db_path)
        assert counts["open_critical"] == 0
        assert counts["open_warning"] == 0
        assert counts["open_info"] == 1
        tray = client.get("/api/servers/nexo-2/incidents").json()
        assert tray["counts"] == {"open_critical": 0, "open_warning": 0, "open_info": 1}
        state = client.get("/api/servers/nexo-2/state").json()
        assert state["incidents"] == {"open_critical": 0, "open_warning": 0, "open_info": 1}


def test_filtro_kind_en_la_ruta_y_400_con_valor_raro(tmp_path: Path):
    with env(tmp_path) as (client, central, cfg, channel, clock):
        channel_id = int(channel["id"])
        for index, kind in enumerate(("possible", "sniping")):
            central.chatty_store.upsert_match(
                channel_id=channel_id,
                steam64=PLAYER,
                viewer_login=f"cuenta{index}",
                player_name="Jugador",
                name_source="steam_current",
                score=0.9,
                at=clock() + index,
                kind=kind,
            )
        all_rows = client.get("/api/chatty/matches").json()["matches"]
        assert sorted(row["kind"] for row in all_rows) == ["possible", "sniping"]
        only_possible = client.get("/api/chatty/matches", params={"kind": "possible"}).json()
        assert [row["kind"] for row in only_possible["matches"]] == ["possible"]
        only_sniping = client.get("/api/chatty/matches", params={"kind": "sniping"}).json()
        assert [row["kind"] for row in only_sniping["matches"]] == ["sniping"]
        bad = client.get("/api/chatty/matches", params={"kind": "raro"})
        assert bad.status_code == 400
        assert "kind" in bad.json()["error"]


def test_ignorar_cierra_desde_el_central_y_no_reaparece_ese_dia(tmp_path: Path):
    with env(tmp_path, players=[]) as (client, central, cfg, channel, clock):
        _send_snapshot(
            client,
            [online_player(PLAYER, name="Sn1per Joe")],
            now=clock(),
            server_id="nexo-2",
            token=TOKEN_B,
        )
        _viewers(central, channel, "sniperjoe", at=clock() - 30)
        central.evaluate_incidents(clock())
        incident = _possible(cfg)[0]
        path = f"/api/incidents/{int(incident['id'])}/close"
        # Sin token CSRF no se cierra: la incidencia sigue activa.
        nonce = client.post(path, json={"note": "Ignorada a mano"}, follow_redirects=False)
        assert nonce.status_code == 403
        assert len(_possible(cfg)) == 1
        response = post(client, path, {"note": "Ignorada a mano"})
        assert response.status_code == 200, response.text
        closed = response.json()["incident"]
        assert closed["state"] == "closed"
        assert closed["note"] == "Ignorada a mano"
        assert closed["closed_by"] != "system"
        # Sigue el espectador y el jugador conectado: no se reabre ese día.
        central.evaluate_incidents(clock() + 5)
        assert _possible(cfg) == []
        # Sin permiso de gestión, 403.
        with central_client(cfg, principal("incidents.view")) as viewer:
            denied = post(
                viewer,
                f"/api/incidents/{int(incident['id'])}/close",
                {"note": "Ignorada a mano"},
            )
            assert denied.status_code == 403


def test_migracion_anade_kind_a_chatty_matches(tmp_path: Path):
    db_path = tmp_path / "chatty.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE chatty_matches (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id   INTEGER NOT NULL,
                steam64      TEXT NOT NULL,
                server_id    TEXT NOT NULL DEFAULT '',
                viewer_login TEXT NOT NULL,
                player_name  TEXT NOT NULL,
                name_source  TEXT NOT NULL,
                match_rule   TEXT NOT NULL DEFAULT 'approx',
                score        REAL NOT NULL DEFAULT 0,
                first_at     REAL NOT NULL,
                last_at      REAL NOT NULL,
                incident_id  INTEGER
            );
            INSERT INTO chatty_matches
                (channel_id, steam64, viewer_login, player_name, name_source, first_at, last_at)
            VALUES (1, '76561190000000002', 'sniperjoe', 'Sn1per Joe', 'steam_current', 1, 2);
            """
        )
        conn.commit()
    finally:
        conn.close()
    init_db(db_path)
    store = ChattyStore(db_path)
    rows = store.matches(steam64=PLAYER)
    assert len(rows) == 1
    assert rows[0]["kind"] == "sniping"
    assert store.matches(kind="possible") == []
    conn = sqlite3.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(chatty_matches)")}
    finally:
        conn.close()
    assert "kind" in columns
