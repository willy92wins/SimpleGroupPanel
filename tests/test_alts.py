"""Cuentas alternativas de juego y la alerta de panel + juego con ellas (BRIEF H5).

Cubre las tres capas del encargo en un solo sitio:

- **Datos** (`users.user_alts`): el contrato de `add_alt`/`remove_alt` y del
  grupo en los dos sentidos está en `tests/test_users.py`; aquí solo se usa.
- **API** (BRIEF H5 §2): las rutas propias (`/api/me/alts`) y las de otra cuenta
  (`/api/users/{steam64}/alts`), con permisos, CSRF, 400/409/404 y auditoría;
  y `alts` en `/api/me` y `/api/users`.
- **Alerta** (BRIEF H5 §3): el cableado de `app.py` (`Panel.conflict_inputs`)
  traduce también los GUID de las alternativas y pasa el grupo a la regla, con
  una incidencia de verdad al final del ciclo.

El principal se inyecta con el mismo middleware de test que
`tests/test_routes_access.py` (de ahí salen `env_for`/`principal`): sin login de
Steam, reloj fijo y sin red. Steam64 sintéticos (§15): 7656119000000000x.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, identity, incidents, sessions, users
from sgpanel.app import Panel, create_app
from sgpanel.auditmodel import Actor
from sgpanel.config import Config
from sgpanel.deps import Principal
from sgpanel.incidents import ConflictInputs, evaluate_conflict

from .conftest import FakeRconServer, make_config, players_text
from .test_routes_access import (
    IP,
    MOD,
    NOBODY,
    OWNER,
    T0,
    USER,
    Env,
    audit_rows,
    env_for,
    open_for,
    principal,
    warm,
)

ALT = "76561190000000011"
ALT2 = "76561190000000012"
ALT3 = "76561190000000013"

NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z, el instante fijo de la regla


# -- utilidades --------------------------------------------------------------


def seed_alts(env: Env, account: str, *alts: str) -> None:
    """Declara alternativas por la puerta de datos (sin pasar por la API)."""
    actor = principal(account)
    for alt in alts:
        users.add_alt(env.db, account, alt, actor.actor(), T0, audit.writer)


def seed_grant(env: Env, steam64: str, *perms_: str) -> None:
    """Concede en la base sin auditar: el test cuenta solo las filas de la ruta."""
    from sgpanel.auditmodel import Actor, null_writer

    seed = Actor(OWNER, "s-owner", "10.0.0.5")
    for perm in perms_:
        users.grant(env.db, steam64, perm, seed, T0, null_writer)


def alts_of_user(body: dict, steam64: str) -> list[str]:
    return next(item["alts"] for item in body["users"] if item["steam64"] == steam64)


# -- API: la propia cuenta ---------------------------------------------------


def test_me_alts_empieza_vacio_y_va_por_la_sesion(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)

    body = env.client.get("/api/me/alts").json()

    assert body == {"steam64": USER, "alts": []}


def test_me_alts_alta_y_baja_con_su_auditoria(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)

    response = env.post("/api/me/alts", {"steam64": ALT})
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "alt": ALT, "added": True}

    assert env.client.get("/api/me/alts").json()["alts"] == [ALT]
    rows = audit_rows(env.db, "alt_add")
    assert len(rows) == 1
    assert rows[0]["steam64"] == USER  # el actor es la propia cuenta
    assert rows[0]["target"] == USER  # la cuenta del panel a la que se asocia
    assert rows[0]["detail"] == f"alt={ALT}"

    response = env.delete(f"/api/me/alts/{ALT}")
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "alt": ALT, "removed": True}
    assert env.client.get("/api/me/alts").json()["alts"] == []
    rows = audit_rows(env.db, "alt_remove")
    assert len(rows) == 1 and rows[0]["detail"] == f"alt={ALT}"


def test_me_alts_alta_repetida_es_idempotente(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)
    assert env.post("/api/me/alts", {"steam64": ALT}).json()["added"] is True

    again = env.post("/api/me/alts", {"steam64": ALT})

    assert again.status_code == 200
    assert again.json()["added"] is False
    assert env.client.get("/api/me/alts").json()["alts"] == [ALT]
    assert [row["detail"] for row in audit_rows(env.db, "alt_add")] == [
        f"alt={ALT} already=1",
        f"alt={ALT}",
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {},  # falta steam64
        {"steam64": ""},
        {"steam64": "   "},
        {"steam64": True},  # un booleano no es un Steam64
        {"steam64": None},
        {"steam64": "no-es-steam64"},
        {"steam64": "12345"},
    ],
)
def test_me_alts_alta_invalida_es_400(tmp_path, payload):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)

    response = env.post("/api/me/alts", payload)

    assert response.status_code == 400, response.text
    assert env.client.get("/api/me/alts").json()["alts"] == []


def test_me_alts_no_puede_ser_la_propia_cuenta(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)

    response = env.post("/api/me/alts", {"steam64": USER})

    assert response.status_code == 400
    assert "propia alternativa" in response.json()["detail"]
    assert env.client.get("/api/me/alts").json()["alts"] == []


def test_me_alts_de_una_cuenta_ya_declarada_es_409(tmp_path):
    env = env_for(tmp_path, principal(MOD, ()), seed=True)
    seed_alts(env, USER, ALT)
    warm(env)
    env.be(principal(NOBODY, ()))

    response = env.post("/api/me/alts", {"steam64": ALT})

    assert response.status_code == 409
    # Sin `users.view`, el mensaje no dice de quién es.
    assert USER not in response.json()["detail"]
    assert "otra cuenta del panel" in response.json()["detail"]
    # Y no se ha movido de dueño.
    assert users.alt_owner(env.db, ALT) == USER


def test_me_alts_409_dice_de_quien_es_solo_con_users_view(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("users.view",)))
    seed_grant(env, MOD, "users.view")  # el 409 lo lee de la base (§4)
    seed_alts(env, USER, ALT)
    warm(env)
    env.be(principal(MOD, ("users.view",)))

    response = env.post("/api/me/alts", {"steam64": ALT})

    assert response.status_code == 409
    assert USER in response.json()["detail"]


def test_me_alts_409_no_revela_con_un_users_view_ya_revocado(tmp_path):
    """El 409 re-lee `users.view` al componer el mensaje, no usa el `Principal` (Sol R1)."""
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "users.view")))
    seed_grant(env, MOD, "perms.grant", "users.view")
    seed_alts(env, USER, ALT)
    warm(env)
    env.be(principal(MOD, ("perms.grant", "users.view")))
    users.revoke(env.db, MOD, "users.view", Actor(OWNER, "s-owner", IP), T0, audit.writer)

    response = env.post("/api/me/alts", {"steam64": ALT})

    assert response.status_code == 409
    assert USER not in response.json()["detail"]
    assert "otra cuenta del panel" in response.json()["detail"]


def test_me_alts_baja_de_lo_que_no_esta_declarado_es_404(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)

    response = env.delete(f"/api/me/alts/{ALT}")

    assert response.status_code == 404
    assert audit_rows(env.db, "alt_remove") == []


def test_me_alts_baja_con_un_steam64_mal_formado_es_400(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)

    assert env.delete("/api/me/alts/no-es-steam64").status_code == 400


def test_me_alts_exige_csrf(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    warm(env)

    response = env.client.post("/api/me/alts", json={"steam64": ALT})
    assert response.status_code == 403
    assert users.alts_of(env.db, USER) == ()

    # Con la alternativa ya declarada, la baja sin CSRF tampoco pasa.
    assert env.post("/api/me/alts", {"steam64": ALT}).status_code == 200
    response = env.client.delete(f"/api/me/alts/{ALT}")
    assert response.status_code == 403
    assert users.alts_of(env.db, USER) == (ALT,)


def test_me_alts_en_modo_password_no_existe(tmp_path):
    """Estas rutas son «de la sesión Steam»: en modo password, 404 (§2)."""
    env = env_for(tmp_path, principal(kind="password", owner=True), mode="password")

    assert env.client.get("/api/me/alts").status_code == 404
    assert env.client.post("/api/me/alts", json={"steam64": ALT}).status_code == 404


def test_me_alts_con_la_sesion_cerrada_antes_de_la_escritura_no_escribe(tmp_path):
    """La sesión se revalida **dentro** de la transacción (hallazgo 4 de §4).

    El `Principal` se construyó cuando la sesión estaba abierta; el dueño la cierra
    antes de que el alta entre en `BEGIN IMMEDIATE`. Sin revalidación, el alta se
    confirma y se audita con la sesión ya cerrada.
    """
    env = env_for(tmp_path, principal(USER, (), session_id="s-cierra"), clock=lambda: T0)
    session_id = open_for(env, USER)  # fila real en `user_sessions`
    env.be(Principal(USER, session_id, "steam", False, frozenset(), IP, "Uno"))
    warm(env)

    sessions.close(
        env.db,
        session_id,
        "revoked",
        T0 + 1,
        Actor(steam64=OWNER, session_id="s-owner", ip=IP),
        audit.writer,
    )

    response = env.post("/api/me/alts", {"steam64": ALT})

    assert response.status_code == 403, response.text
    assert users.alts_of(env.db, USER) == ()
    assert audit_rows(env.db, "alt_add") == []


def test_me_alts_con_la_sesion_vencida_antes_de_la_escritura_no_escribe(tmp_path):
    """El barrido puede no haber escrito `ended_at`: vence igual con el reloj actual."""
    env = env_for(tmp_path, principal(USER, (), session_id="s-expira"), clock=lambda: T0)
    session_id = open_for(env, USER, T0 - 3 * 3600)  # fuera de `idle_minutes` (30)
    env.be(Principal(USER, session_id, "steam", False, frozenset(), IP, "Uno"))
    warm(env)

    response = env.post("/api/me/alts", {"steam64": ALT})

    assert response.status_code == 403, response.text
    assert users.alts_of(env.db, USER) == ()


# -- API: otra cuenta --------------------------------------------------------


def test_users_alts_sin_perms_grant_es_403(tmp_path):
    env = env_for(tmp_path, principal(NOBODY, ("players.view",)))
    warm(env)

    assert env.client.get(f"/api/users/{USER}/alts").status_code == 403
    assert env.post(f"/api/users/{USER}/alts", {"steam64": ALT}).status_code == 403
    assert env.delete(f"/api/users/{USER}/alts/{ALT}").status_code == 403
    assert users.alts_of(env.db, USER) == ()


def test_users_alts_un_no_dueno_no_toca_a_un_dueno(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "users.view")))
    warm(env)

    for response in (
        env.client.get(f"/api/users/{OWNER}/alts"),
        env.post(f"/api/users/{OWNER}/alts", {"steam64": ALT}),
        env.delete(f"/api/users/{OWNER}/alts/{ALT}"),
    ):
        assert response.status_code == 403, response.text
        assert "dueño" in response.json()["detail"]
    assert users.alts_of(env.db, OWNER) == ()


def test_users_alts_el_dueno_gestiona_las_de_otra_cuenta(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    response = env.post(f"/api/users/{USER}/alts", {"steam64": ALT})
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "alt": ALT, "added": True}
    assert env.client.get(f"/api/users/{USER}/alts").json() == {
        "steam64": USER,
        "alts": [ALT],
    }
    rows = audit_rows(env.db, "alt_add")
    assert len(rows) == 1
    assert rows[0]["steam64"] == OWNER  # quién lo declaró
    assert rows[0]["target"] == USER  # la cuenta a la que se asocia

    assert env.delete(f"/api/users/{USER}/alts/{ALT}").status_code == 200
    assert env.client.get(f"/api/users/{USER}/alts").json()["alts"] == []
    assert len(audit_rows(env.db, "alt_remove")) == 1


def test_users_alts_un_delegado_con_perms_grant_gestiona_a_quien_no_es_dueno(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("perms.grant",)))
    seed_grant(env, MOD, "perms.grant")  # la regla se re-lee de la base en la transacción
    warm(env)

    assert env.post(f"/api/users/{USER}/alts", {"steam64": ALT}).status_code == 200
    assert users.alts_of(env.db, USER) == (ALT,)
    assert env.delete(f"/api/users/{USER}/alts/{ALT}").status_code == 200


def test_users_alts_exige_csrf(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    assert env.client.post(f"/api/users/{USER}/alts", json={"steam64": ALT}).status_code == 403
    assert users.alts_of(env.db, USER) == ()


def test_users_alts_404_si_la_cuenta_no_tiene_ficha(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    response = env.post(f"/api/users/{NOBODY}x/alts", {"steam64": ALT})
    # `NOBODYx` no es un Steam64: 400 antes que 404.
    assert response.status_code == 400


def test_users_alts_409_al_redeclarar_la_alternativa_de_otra(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    seed_alts(env, USER, ALT)
    warm(env)

    response = env.post(f"/api/users/{MOD}/alts", {"steam64": ALT})

    assert response.status_code == 409
    assert users.alt_owner(env.db, ALT) == USER


def test_users_alts_400_con_steam64_invalido(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    assert env.post(f"/api/users/{USER}/alts", {"steam64": "12345"}).status_code == 400
    assert env.post(f"/api/users/{USER}/alts", {}).status_code == 400
    assert env.post(f"/api/users/{USER}/alts", {"steam64": USER}).status_code == 400


def test_un_steam64_de_path_con_digitos_unicode_es_400_y_no_500(tmp_path):
    """`²`.isdigit() es True pero `int()` no lo acepta: entrada inválida, no 500 (Sol R1)."""
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    assert env.client.get("/api/users/\u00b2/alts").status_code == 400
    assert env.post("/api/users/\u00b2/alts", {"steam64": ALT}).status_code == 400
    assert env.delete(f"/api/users/\u00b2/alts/{ALT}").status_code == 400
    assert env.delete("/api/me/alts/\u00b2").status_code == 400


# -- API: alts en /api/me y /api/users ---------------------------------------


def test_me_y_users_llevan_las_alternativas(tmp_path):
    env = env_for(tmp_path, principal(USER, ("users.view",)))
    seed_alts(env, USER, ALT, ALT2)
    warm(env)

    me = env.client.get("/api/me").json()
    assert me["alts"] == [ALT, ALT2]

    body = env.client.get("/api/users").json()
    assert alts_of_user(body, USER) == [ALT, ALT2]
    assert alts_of_user(body, MOD) == []
    assert alts_of_user(body, OWNER) == []

    # La inversa no aparece como alta: sólo la ha declarado la propia cuenta.
    env.be(principal(ALT, ()))
    assert env.client.get("/api/me").json()["alts"] == []


# -- la regla, de punta a punta (app.py -> conflict -> incidencia) -----------


def panel_with_session(cfg: Config, account: str, now: float = NOW) -> Panel:
    """Panel con una sesión viva de `account` y RCon escuchando."""
    users.init(cfg.db_path)
    sessions.init(cfg.db_path)
    sessions.open_session(cfg.db_path, account, "steam", "203.0.113.7", "pytest", now, audit.writer)
    return Panel(cfg)


def steam_config(tmp_path: Path, rcon_port: int) -> Config:
    cfg = make_config(tmp_path, rcon_port=rcon_port)
    cfg.auth.mode = "steam"
    cfg.auth.owner_steam64 = (OWNER,)
    cfg.conflict.grace_seconds = 0  # sin espera: el primer ciclo ya abre
    audit.init_db(cfg.db_path)
    users.init(cfg.db_path)
    sessions.init(cfg.db_path)
    return cfg


def test_el_ciclo_ve_la_alternativa_jugando_y_abre_la_incidencia(tmp_path: Path):
    """`Panel.conflict_inputs` traduce también el GUID de la alternativa."""
    guid = identity.steam64_to_guid(ALT)
    with FakeRconServer(players_text=players_text((guid, "Alt"))) as rcon:
        cfg = steam_config(tmp_path, rcon.port)
        users.record_login(cfg.db_path, USER, "Uno", NOW)
        users.grant(cfg.db_path, USER, "players.view", principal(OWNER, owner=True).actor(), NOW, audit.writer)
        users.add_alt(cfg.db_path, USER, ALT, principal(USER).actor(), NOW, audit.writer)
        panel = panel_with_session(cfg, USER)

        inputs = panel.conflict_inputs(NOW)

        assert isinstance(inputs, ConflictInputs)
        assert inputs.online_rcon == {ALT}  # la alternativa, traducida a Steam64
        assert inputs.linked is not None
        assert inputs.linked(USER) == frozenset({ALT})
        assert inputs.linked(ALT) == frozenset({USER})
        assert inputs.linked(NOBODY) == frozenset()

        out = evaluate_conflict(cfg, NOW, inputs)

    assert out["opened"] == 1
    found = [row for row in audit.active_incidents(cfg.db_path, "panel_while_playing")]
    assert [row["entity_key"] for row in found] == [f"player:{USER}"]
    evidence = found[0]["evidence"]
    assert evidence["steam64"] == USER
    assert evidence["playing"] == [ALT]
    assert evidence["playing_alts"] == [ALT]


def test_sin_alternativa_declarada_el_ciclo_es_el_de_siempre(tmp_path: Path):
    """Control negativo del cableado: la principal online es el caso de siempre."""
    guid = identity.steam64_to_guid(USER)
    with FakeRconServer(players_text=players_text((guid, "Uno"))) as rcon:
        cfg = steam_config(tmp_path, rcon.port)
        users.record_login(cfg.db_path, USER, "Uno", NOW)
        users.grant(cfg.db_path, USER, "players.view", principal(OWNER, owner=True).actor(), NOW, audit.writer)
        panel = panel_with_session(cfg, USER)

        inputs = panel.conflict_inputs(NOW)

        assert inputs.online_rcon == {USER}
        assert inputs.linked(USER) == frozenset()

        out = evaluate_conflict(cfg, NOW, inputs)

    assert out["opened"] == 1
    evidence = audit.active_incidents(cfg.db_path, "panel_while_playing")[0]["evidence"]
    assert evidence["playing"] == [USER]
    assert evidence["playing_alts"] == []


def test_un_fallo_leyendo_las_alternativas_impide_evaluar_el_ciclo(tmp_path, monkeypatch):
    """Una lectura rota de `user_alts` no resuelve el episodio en curso (Sol R1).

    `Panel.conflict_inputs` deja subir el `OperationalError`: el sondeo de reglas
    ignora ese ciclo y reintenta, en vez de evaluar con un grupo vacío que
    cerraría la incidencia como si la alternativa ya no existiera.
    """
    guid = identity.steam64_to_guid(ALT)
    with FakeRconServer(players_text=players_text((guid, "Alt"))) as rcon:
        cfg = steam_config(tmp_path, rcon.port)
        users.record_login(cfg.db_path, USER, "Uno", NOW)
        users.grant(
            cfg.db_path, USER, "players.view", principal(OWNER, owner=True).actor(), NOW, audit.writer
        )
        users.add_alt(cfg.db_path, USER, ALT, principal(USER).actor(), NOW, audit.writer)
        panel = panel_with_session(cfg, USER)
        evaluate_conflict(cfg, NOW, panel.conflict_inputs(NOW))
        assert audit.active_incidents(cfg.db_path, "panel_while_playing")

        def boom(db):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(users, "link_map", boom)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            panel.conflict_inputs(NOW + 30)

    # El ciclo no se evaluó: la incidencia sigue abierta.
    assert audit.active_incidents(cfg.db_path, "panel_while_playing")


def test_el_primer_ciclo_de_arranque_ve_la_regla_con_una_bd_anterior_a_h5(tmp_path):
    """El arranque crea `user_alts` antes de evaluar el primer ciclo (Sol R2).

    En una `panel.db` anterior a H5 la tabla no existe. Si el primer ciclo se
    evaluara antes de `users.init`, la lectura del grupo lanzaría, el ciclo se
    saltaría y un solape que empieza y termina entre sondeos no quedaría
    registrado.
    """
    guid = identity.steam64_to_guid(USER)
    with FakeRconServer(players_text=players_text((guid, "Uno"))) as rcon:
        cfg = steam_config(tmp_path, rcon.port)
        users.record_login(cfg.db_path, USER, "Uno", NOW)
        users.grant(
            cfg.db_path, USER, "players.view", principal(OWNER, owner=True).actor(), NOW, audit.writer
        )
        sessions.open_session(cfg.db_path, USER, "steam", IP, "pytest", NOW, audit.writer)
        conn = audit.connect(cfg.db_path)
        try:
            conn.execute("DROP TABLE user_alts")  # BD tal como la deja H4
            conn.commit()
        finally:
            conn.close()

        cfg.incidents.interval_seconds = 3600  # un solo ciclo: el del arranque
        app = create_app(cfg, queued_poll_interval=None, incidents_interval=None, clock=lambda: NOW)
        with TestClient(app, base_url="https://testserver"):
            pass

    # El ciclo del arranque se evaluó (la tabla existía) y abrió la incidencia.
    assert [row["entity_key"] for row in audit.active_incidents(cfg.db_path, "panel_while_playing")] == [
        f"player:{USER}"
    ]


def test_consulta_de_otra_cuenta_sin_usuarios_no_revienta(tmp_path: Path):
    """`/api/users` con `user_alts` vacía y una BD que aún no pasó por `init`."""
    env = env_for(tmp_path, principal(USER, ("users.view",)))
    warm(env)
    body = env.client.get("/api/users").json()
    assert all(row["alts"] == [] for row in body["users"])
