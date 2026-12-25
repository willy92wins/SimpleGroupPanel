"""Rutas de identidad, usuarios, concesiones y sesiones (SPEC-V3 §4, §5 y §7).

Cubre `sgpanel/routes/me.py`, `sgpanel/routes/access.py` y
`sgpanel/routes/sessions.py`. El principal se inyecta con un middleware de test
(contrato de §13: `request.state.principal = Principal(...)`), sin depender del
carril x01 ni del login de Steam. Reloj: instantes fijos; sin `time.sleep`, sin
red.
"""

from __future__ import annotations

import time

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, names, perms, sessions, users
from sgpanel.app import create_app
from sgpanel.auditmodel import Actor, null_writer
from sgpanel.config import Config
from sgpanel.deps import Principal
from sgpanel.routes import access

from .conftest import PASSWORD, csrf_of, make_config

OWNER = "76561190000000002"
USER = "76561190000000001"
MOD = "76561190000000003"
NOBODY = "76561190000000004"
GHOST = "76561190000000009"  # nunca entró: sin fila en `users`

IP = "10.0.0.5"
UA = "pytest-agent/1.0"
T0 = 1_800_000_000.0  # instante fijo (unix); nada depende del reloj real

SEED_USERS = ((USER, "Uno"), (OWNER, "Dueño"), (MOD, "Mod"), (NOBODY, "Nadie"))


# -- utilidades --------------------------------------------------------------


def principal(
    steam: str = "",
    granted: frozenset[str] | tuple[str, ...] = frozenset(),
    *,
    owner: bool = False,
    kind: str = "steam",
    session_id: str = "s-principal",
    name: str = "",
) -> Principal:
    return Principal(
        steam64=steam,
        session_id=session_id,
        kind=kind,
        owner=owner,
        perms=frozenset(granted),
        ip=IP,
        name=name,
    )


class Env:
    """App + TestClient + el hueco donde el middleware de test lee el principal."""

    def __init__(self, cfg: Config, client: TestClient, holder: dict | None = None) -> None:
        self.cfg = cfg
        self.client = client
        self.holder = holder

    @property
    def db(self):
        return self.cfg.db_path

    def be(self, who: Principal) -> None:
        """Cambia el principal de las siguientes peticiones."""
        assert self.holder is not None
        self.holder["principal"] = who

    def post(self, path: str, payload: dict | None = None):
        return self.client.post(
            path,
            json={} if payload is None else payload,
            headers={"X-CSRF-Token": csrf_of(self.client)},
            follow_redirects=False,
        )

    def delete(self, path: str):
        return self.client.delete(
            path, headers={"X-CSRF-Token": csrf_of(self.client)}, follow_redirects=False
        )


def env_for(
    tmp_path, who: Principal | None, *, mode: str = "steam", owners=(OWNER,), seed=True, clock=None
) -> Env:
    """App con el principal fijo del middleware (sin middleware si `who` es None)."""
    cfg = make_config(tmp_path)
    cfg.auth.mode = mode
    cfg.auth.owner_steam64 = tuple(owners)
    if seed:
        users.init(cfg.db_path)
        sessions.init(cfg.db_path)  # la app real las crea al arrancar (carril integrador)
        for steam, name in SEED_USERS:
            users.record_login(cfg.db_path, steam, name, T0)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0, clock=clock)
    # BRIEF H3: el plazo del intento ya no depende de tener nombre (se refresca
    # la foto cada 24 h), así que cualquier `/api/users` de estos tests pediría
    # perfiles a Steam. Se inyecta un GET que falla y el lanzamiento en línea:
    # sin red y determinista. Los tests que miran el refresco lo sustituyen.
    app.state.steam_get = FakeSteamGet(error=OSError("sin red en los tests"))
    app.state.name_spawn = lambda job: job()
    holder: dict | None = None
    if who is not None:
        holder = {"principal": who}

        @app.middleware("http")
        async def _inject(request, call_next):
            request.state.principal = holder["principal"]
            return await call_next(request)

    return Env(cfg, TestClient(app, base_url="https://testserver"), holder)


def password_client(tmp_path) -> tuple[Config, TestClient]:
    """Cliente real del modo password (login de la V2), sin middleware."""
    cfg = make_config(tmp_path)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    client = TestClient(app, base_url="https://testserver")
    csrf = client.get("/login").cookies.get("sgp_csrf")
    response = client.post(
        "/login", data={"password": PASSWORD, "csrf_token": csrf}, follow_redirects=False
    )
    assert response.status_code == 303, response.text
    return cfg, client


def warm(env: Env) -> None:
    """Una lectura deja la cookie CSRF que pone el middleware de cabeceras."""
    assert env.client.get("/api/me").status_code == 200


def audit_rows(db, action: str) -> list[dict]:
    return audit.query(db, action=action, limit=500)


def session_row(db, session_id: str) -> dict:
    conn = audit.connect(db)
    try:
        row = conn.execute(
            "SELECT ended_at, end_reason FROM user_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()
    return {"ended_at": row["ended_at"], "end_reason": row["end_reason"]}


def open_for(env: Env, steam64: str, at: float = T0) -> str:
    _token, info = sessions.open_session(env.db, steam64, "steam", "10.0.0.9", UA, at, audit.writer)
    return info.session_id


# -- GET /api/me -------------------------------------------------------------


def test_me_sin_permisos_devuelve_el_json_exacto_de_la_spec(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    info = sessions.open_session(env.db, USER, "steam", IP, UA, T0, audit.writer)[1]
    env.be(Principal(USER, info.session_id, "steam", False, frozenset(), IP, "Uno"))

    response = env.client.get("/api/me")

    assert response.status_code == 200, response.text
    body = response.json()
    # BRIEF H1: además de §7, `dayz_name` y `steam_name`; `name` ya no es el de
    # Steam sino el de DayZ cuando lo hay.
    assert set(body) == {
        "steam64",
        "name",
        "dayz_name",
        "steam_name",
        "avatar_url",
        "owner",
        "perms",
        "alts",
        "session",
    }
    assert set(body["session"]) == {"session_id", "created_at", "idle_minutes", "absolute_hours"}
    assert body["steam64"] == USER
    # El fixture `tests/fixtures/groups.json` tiene a `76561190000000001` como «Dev».
    assert body["name"] == "Dev"
    assert body["dayz_name"] == "Dev"
    assert body["steam_name"] == "Uno"
    assert body["avatar_url"] == ""  # nadie ha pasado por el refresco todavía
    assert body["owner"] is False
    assert body["perms"] == []
    assert body["session"]["session_id"] == info.session_id
    assert body["session"]["created_at"] == T0
    assert body["session"]["idle_minutes"] == 30
    assert body["session"]["absolute_hours"] == 12


def test_me_del_dueno_lleva_el_catalogo_entero(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True, name="Dueño"))

    body = env.client.get("/api/me").json()

    assert body["owner"] is True
    assert body["perms"] == sorted(perms.PERMISSIONS)


def test_me_nombre_de_steam_sale_de_usuarios_si_no_hay_dayz(tmp_path):
    """Sin nombre de DayZ (el fixture no tiene a `NOBODY`), gana el de Steam."""
    env = env_for(tmp_path, principal(NOBODY, ()))

    body = env.client.get("/api/me").json()

    assert body["dayz_name"] == ""
    assert body["steam_name"] == "Nadie"
    assert body["name"] == "Nadie"


def test_me_el_nombre_de_dayz_manda_sobre_el_de_steam(tmp_path):
    """El fixture del ADM llama «TestPlayerB» a `76561190000000003`."""
    env = env_for(tmp_path, principal(MOD, ()))

    body = env.client.get("/api/me").json()

    assert body["dayz_name"] == "TestPlayerB"
    assert body["steam_name"] == "Mod"
    assert body["name"] == "TestPlayerB"


def test_me_sin_sesion_es_401(tmp_path):
    env = env_for(tmp_path, None, mode="password")

    assert env.client.get("/api/me").status_code == 401


def test_me_en_modo_password_es_exactamente_el_de_la_v2(tmp_path):
    cfg, client = password_client(tmp_path)

    body = client.get("/api/me").json()

    assert body["steam64"] == ""
    assert body["owner"] is True
    assert body["name"] == ""
    assert body["perms"] == sorted(perms.PERMISSIONS)
    # La sesión de la V2 solo vence en absoluto por `session_hours`.
    assert body["session"]["session_id"] != ""
    assert body["session"]["absolute_hours"] == cfg.auth.session_hours
    assert body["session"]["idle_minutes"] == 0
    # `created_at = expires_at - session_hours`: la sesión de la V2 se acaba de abrir.
    assert body["session"]["created_at"] == pytest.approx(time.time(), abs=60)


# -- GET /api/me/sessions ----------------------------------------------------


def test_me_sessions_ve_solo_las_suyas_y_sin_token_hash(tmp_path):
    env = env_for(tmp_path, principal(USER, ()))
    first = open_for(env, USER)
    second = open_for(env, USER, at=T0 + 60)
    open_for(env, MOD)

    body = env.client.get("/api/me/sessions").json()

    ids = {row["session_id"] for row in body["sessions"]}
    assert ids == {first, second}
    assert all(row["steam64"] == USER for row in body["sessions"])
    assert all("token_hash" not in row for row in body["sessions"])


def test_me_sessions_en_modo_password_no_ve_la_tabla_de_steam(tmp_path):
    _cfg, client = password_client(tmp_path)

    assert client.get("/api/me/sessions").json() == {"sessions": []}


# -- GET /api/users ----------------------------------------------------------


def test_users_exige_users_view(tmp_path):
    env = env_for(tmp_path, principal(NOBODY, ()))

    response = env.client.get("/api/users")

    assert response.status_code == 403
    assert response.json() == {"detail": "permiso requerido: users.view"}


def test_users_con_el_permiso_justo_lista_permisos_y_dueno(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("users.view",)))
    users.grant(env.db, USER, "map.view", Actor(OWNER, "s", IP), T0, audit.writer)

    body = env.client.get("/api/users").json()

    by_steam = {row["steam64"]: row for row in body["users"]}
    assert set(by_steam) == {USER, OWNER, MOD, NOBODY}
    assert by_steam[USER]["perms"] == ["map.view"]
    assert by_steam[USER]["disabled"] is False
    assert by_steam[USER]["last_login"] == T0
    assert by_steam[USER]["owner"] is False
    assert by_steam[OWNER]["owner"] is True
    assert by_steam[OWNER]["perms"] == sorted(perms.PERMISSIONS)


def test_la_lista_de_cuentas_no_pregunta_por_cada_una(tmp_path, monkeypatch):
    """Con 3.000 cuentas eran 3.000 consultas de permisos, y en el bucle que atiende a todos."""
    env = env_for(tmp_path, principal(MOD, ("users.view",)))
    users.grant(env.db, USER, "map.view", Actor(OWNER, "s", IP), T0, audit.writer)
    monkeypatch.setattr(names, "due_records", lambda *_args: [])  # Sin pedir perfiles a Steam.
    asked = []
    real = audit.connect
    monkeypatch.setattr(audit, "connect", lambda *args, **kwargs: asked.append(1) or real(*args, **kwargs))

    def ask():
        asked.clear()
        rows = {row["steam64"]: row["perms"] for row in env.client.get("/api/users").json()["users"]}
        return rows, len(asked)

    ask()  # La primera deja la base preparada.
    few, before = ask()
    assert few[USER] == ["map.view"] and few[NOBODY] == []
    for n in range(20):
        users.record_login(env.db, f"765611900000001{n:02d}", f"Cuenta {n}", T0)
    many, after = ask()
    assert len(many) == len(few) + 20 and after == before


def test_users_lo_ve_tambien_el_dueno(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))

    assert env.client.get("/api/users").status_code == 200


# -- BRIEF H1: nombre visible (DayZ, si no Steam) ----------------------------


PROFILE_XML = (
    "<profile><steamID64>{steam64}</steamID64>"
    "<steamID><![CDATA[{name}]]></steamID>"
    "<avatarMedium><![CDATA[{avatar}]]></avatarMedium></profile>"
)

#: Foto del fixture (BRIEF H3): host real de Steam, sintética.
AVATAR = "https://avatars.akamai.steamstatic.com/c5d5d5d5d5d5d5d5d5d5d5d5d5d5d5426_medium.jpg"


class FakeSteamGet:
    """Doble del GET del perfil público: apunta cuántas veces se le llamó."""

    def __init__(
        self,
        name: str = "SteamGhost",
        error: BaseException | None = None,
        avatar: str = AVATAR,
    ) -> None:
        self.name = name
        self.error = error
        self.avatar = avatar
        self.calls: list[str] = []

    def __call__(self, url: str, timeout: float = 5.0) -> str:
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        steam64 = url.split("/profiles/", 1)[1].split("/", 1)[0]
        return PROFILE_XML.format(steam64=steam64, name=self.name, avatar=self.avatar)


def name_env(tmp_path, get: FakeSteamGet, clock) -> Env:
    """App con el GET de Steam y el lanzamiento del refresco en línea (determinista)."""
    env = env_for(tmp_path, principal(OWNER, (), owner=True), clock=clock)
    env.client.app.state.steam_get = get
    env.client.app.state.name_spawn = lambda job: job()
    return env


def test_users_devuelve_name_dayz_name_y_steam_name(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))

    body = env.client.get("/api/users").json()

    by_steam = {row["steam64"]: row for row in body["users"]}
    # `76561190000000001` es «Dev» en `groups.json` y «Uno» en `users.name`.
    assert by_steam[USER]["name"] == "Dev"
    assert by_steam[USER]["dayz_name"] == "Dev"
    assert by_steam[USER]["steam_name"] == "Uno"
    # Nadie (no está en los fixtures): solo nombre de Steam.
    assert by_steam[NOBODY]["name"] == "Nadie"
    assert by_steam[NOBODY]["dayz_name"] == ""
    assert by_steam[NOBODY]["steam_name"] == "Nadie"


def calls_for(get: FakeSteamGet, steam64: str) -> list[str]:
    """GET del perfil de un Steam64 concreto (`get.calls` lleva todos los del lote)."""
    return [url for url in get.calls if f"/{steam64}/" in url]


def test_users_pide_el_nombre_de_steam_que_falta_y_la_siguiente_lectura_lo_trae(tmp_path):
    clock = {"now": T0}
    get = FakeSteamGet("Fantasma")
    env = name_env(tmp_path, get, lambda: clock["now"])
    users.record_login(env.db, GHOST, "", T0)  # sin nombre de Steam

    body = env.client.get("/api/users").json()

    by_steam = {row["steam64"]: row for row in body["users"]}
    # Esta respuesta se armó antes del intento (en producción va en un hilo): la
    # ficha aún no tiene nombre. Lo que importa es que el intento se hizo y quedó.
    assert by_steam[GHOST]["name"] == ""
    assert by_steam[GHOST]["avatar_url"] == ""
    assert calls_for(get, GHOST) == [f"https://steamcommunity.com/profiles/{GHOST}/?xml=1"]
    # Un GET por perfil, sin repetir el mismo Steam64 en el lote.
    assert len(get.calls) == len(set(get.calls))
    assert users.name_attempts(env.db)[GHOST] == T0
    assert users.name_attempt_states(env.db)[GHOST] == (T0, True)
    user = users.get(env.db, GHOST)
    assert user is not None
    assert (user["name"], user["avatar_url"]) == ("Fantasma", AVATAR)

    # La siguiente lectura ya lo trae, nombre y foto de la misma petición.
    clock["now"] = T0 + 60
    by_steam = {row["steam64"]: row for row in env.client.get("/api/users").json()["users"]}
    assert by_steam[GHOST]["name"] == "Fantasma"
    assert by_steam[GHOST]["steam_name"] == "Fantasma"
    assert by_steam[GHOST]["dayz_name"] == ""
    assert by_steam[GHOST]["avatar_url"] == AVATAR
    assert len(calls_for(get, GHOST)) == 1


def test_users_tras_un_fallo_reintenta_a_la_hora_y_no_antes(tmp_path):
    """BRIEF H3 §2: sin nombre (Steam falló), el siguiente intento toca a 1 h."""
    clock = {"now": T0}
    get = FakeSteamGet(error=OSError("429 Too Many Requests"))
    env = name_env(tmp_path, get, lambda: clock["now"])
    users.record_login(env.db, GHOST, "", T0)

    assert env.client.get("/api/users").status_code == 200
    assert len(calls_for(get, GHOST)) == 1
    assert users.get(env.db, GHOST)["name"] == ""
    assert users.name_attempt_states(env.db)[GHOST] == (T0, False)

    # Dentro de la hora no se vuelve a preguntar.
    clock["now"] = T0 + names.FAILED_ATTEMPT_INTERVAL_SECONDS
    assert env.client.get("/api/users").status_code == 200
    assert len(calls_for(get, GHOST)) == 1

    # Pasada la hora, sí (no hace falta esperar 24 h).
    clock["now"] = T0 + names.FAILED_ATTEMPT_INTERVAL_SECONDS + 1
    assert env.client.get("/api/users").status_code == 200
    assert len(calls_for(get, GHOST)) == 2
    assert users.name_attempts(env.db)[GHOST] == T0 + names.FAILED_ATTEMPT_INTERVAL_SECONDS + 1


def test_users_tras_un_exito_vuelve_a_preguntar_a_las_24_horas(tmp_path):
    """Y así se refresca la foto: un éxito ya tiene nombre y aun así se repite."""
    clock = {"now": T0}
    get = FakeSteamGet("Fantasma")
    env = name_env(tmp_path, get, lambda: clock["now"])
    users.record_login(env.db, GHOST, "", T0)

    assert env.client.get("/api/users").status_code == 200
    assert len(calls_for(get, GHOST)) == 1
    assert users.name_attempt_states(env.db)[GHOST] == (T0, True)

    clock["now"] = T0 + names.ATTEMPT_INTERVAL_SECONDS
    assert env.client.get("/api/users").status_code == 200
    assert len(calls_for(get, GHOST)) == 1

    clock["now"] = T0 + names.ATTEMPT_INTERVAL_SECONDS + 1
    assert env.client.get("/api/users").status_code == 200
    assert len(calls_for(get, GHOST)) == 2


# -- BRIEF H1 en /api/state --------------------------------------------------


def test_state_players_llevan_los_tres_nombres_y_la_foto(tmp_path):
    env = env_for(tmp_path, principal(OWNER, ("players.view",), owner=True))
    users.record_name_attempt(env.db, USER, "", T0, avatar_url=AVATAR, ok=True)

    body = env.client.get("/api/state").json()

    assert body["players"], "el fixture tiene que traer jugadores"
    assert all(
        {"name", "dayz_name", "steam_name", "avatar_url"} <= set(row)
        for row in body["players"]
    )
    rows = {row["steam64"]: row for row in body["players"] if row.get("steam64")}
    # `76561190000000001`: «Dev» en groups.json y «Uno» en users.name.
    assert rows[USER]["name"] == "Dev"
    assert rows[USER]["dayz_name"] == "Dev"
    assert rows[USER]["steam_name"] == "Uno"
    assert rows[USER]["avatar_url"] == AVATAR


def test_state_sin_players_view_trae_los_tres_nombres_del_principal(tmp_path):
    # El principal de verdad trae `name` de `users.name`; aquí se inyecta a mano.
    env = env_for(tmp_path, principal(USER, (), name="Uno"))

    body = env.client.get("/api/state").json()

    assert body["me"]["name"] == "Dev"
    assert body["me"]["dayz_name"] == "Dev"
    assert body["me"]["steam_name"] == "Uno"
    assert body["me"]["avatar_url"] == ""


# -- regla de §4 de punta a punta -------------------------------------------


def test_conceder_aplica_la_regla_de_la_spec(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "players.view"), session_id="s-mod"))
    warm(env)
    # El principal inyectado es una foto; la regla se re-evalúa con la base (§4, hallazgo 4).
    _seed_delegate(env, MOD, "perms.grant", "players.view")

    granted = env.post(f"/api/users/{USER}/grants", {"perm": "players.view"})
    assert granted.status_code == 200, granted.text
    assert granted.json() == {"ok": True}
    assert users.grants_of(env.db, USER) == frozenset({"players.view"})
    (row,) = audit_rows(env.db, "grant")
    assert row["steam64"] == MOD and row["target"] == USER and row["detail"] == "perm=players.view"
    assert row["session_id"] == "s-mod"

    # No dar lo que no se tiene.
    response = env.post(f"/api/users/{USER}/grants", {"perm": "players.kick"})
    assert response.status_code == 403
    assert response.json()["detail"] == "no puedes conceder un permiso que no tienes"
    # `perms.grant` solo lo concede un dueño.
    response = env.post(f"/api/users/{USER}/grants", {"perm": "perms.grant"})
    assert response.status_code == 403
    assert response.json()["detail"] == "solo un dueño concede perms.grant"
    # Nadie se modifica a sí mismo.
    response = env.post(f"/api/users/{MOD}/grants", {"perm": "players.view"})
    assert response.status_code == 403
    assert response.json()["detail"] == "nadie se modifica a sí mismo"
    # No se toca a un dueño.
    response = env.post(f"/api/users/{OWNER}/grants", {"perm": "players.view"})
    assert response.status_code == 403
    assert "irrevocables" in response.json()["detail"]
    # Permiso desconocido.
    response = env.post(f"/api/users/{USER}/grants", {"perm": "no.existe"})
    assert response.status_code == 403
    assert response.json()["detail"] == "permiso desconocido: no.existe"
    # Objetivo que nunca entró.
    response = env.post(f"/api/users/{GHOST}/grants", {"perm": "players.view"})
    assert response.status_code == 404
    assert response.json() == {"detail": "usuario desconocido"}
    # Solo la concesión buena dejó fila.
    assert len(audit_rows(env.db, "grant")) == 1
    assert users.grants_of(env.db, USER) == frozenset({"players.view"})


def test_conceder_sin_perms_grant_es_403(tmp_path):
    env = env_for(tmp_path, principal(USER, ("users.view",)))

    response = env.post(f"/api/users/{NOBODY}/grants", {"perm": "map.view"})

    assert response.status_code == 403
    assert response.json() == {"detail": "permiso requerido: perms.grant"}


def test_conceder_exige_csrf_y_no_deja_efecto(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "players.view")))
    warm(env)

    response = env.client.post(f"/api/users/{USER}/grants", json={"perm": "players.view"})

    assert response.status_code == 403
    assert response.json() == {"detail": "token CSRF inválido o ausente"}
    assert users.grants_of(env.db, USER) == frozenset()
    assert audit_rows(env.db, "grant") == []


def test_el_dueno_concede_y_revoca_y_lo_audita(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    assert env.post(f"/api/users/{USER}/grants", {"perm": "map.view"}).status_code == 200
    assert users.grants_of(env.db, USER) == frozenset({"map.view"})
    assert audit_rows(env.db, "grant")[0]["steam64"] == OWNER

    revoke = env.delete(f"/api/users/{USER}/grants/map.view")
    assert revoke.status_code == 200
    assert revoke.json() == {"ok": True, "revoked": True}
    assert users.grants_of(env.db, USER) == frozenset()
    assert audit_rows(env.db, "revoke")[0]["detail"] == "perm=map.view"

    # Revocar lo que no está: recibo ok y sin efecto, pero la revocación explícita
    # del dueño deja veto y fila de auditoría igualmente (hallazgo 3 de la ronda 2).
    again = env.delete(f"/api/users/{USER}/grants/map.view")
    assert again.status_code == 200
    assert again.json() == {"ok": True, "revoked": False}
    revokes = audit_rows(env.db, "revoke")
    assert len(revokes) == 2
    assert revokes[0]["detail"] == "perm=map.view absent=1"
    assert [(row["perm"], row["by"]) for row in vetoes(env.db)] == [("map.view", OWNER)]
    assert users.grants_of(env.db, USER) == frozenset()


def test_revocar_sigue_la_misma_regla_que_conceder(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "players.view")))
    warm(env)
    _seed_delegate(env, MOD, "perms.grant", "players.view")
    assert env.post(f"/api/users/{USER}/grants", {"perm": "players.view"}).status_code == 200

    # No se revoca a un dueño, ni a uno mismo, ni lo que no se tiene.
    assert env.delete(f"/api/users/{OWNER}/grants/players.view").status_code == 403
    assert env.delete(f"/api/users/{MOD}/grants/players.view").status_code == 403
    response = env.delete(f"/api/users/{USER}/grants/players.kick")
    assert response.status_code == 403
    assert response.json()["detail"] == "no puedes conceder un permiso que no tienes"
    assert users.grants_of(env.db, USER) == frozenset({"players.view"})


# -- hallazgo 3 de Sol: el veto del dueño ------------------------------------


def vetoes(db) -> list[dict]:
    conn = audit.connect(db)
    try:
        rows = conn.execute("SELECT steam64, perm, by, at FROM grant_vetoes ORDER BY steam64, perm").fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def test_hallazgo_3_un_delegado_no_puede_devolver_un_permiso_revocado_por_el_dueno(tmp_path):
    """Sol 3: A y B con `perms.grant`; el dueño revoca `audit.view` a A y B intenta devolvérselo."""
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)
    seed = Actor(OWNER, "s-owner", IP)
    for steam in (MOD, USER):
        users.grant(env.db, steam, "perms.grant", seed, T0, audit.writer)
    users.grant(env.db, MOD, "audit.view", seed, T0, audit.writer)
    a = principal(MOD, ("perms.grant", "audit.view"), session_id="s-a")
    b = principal(USER, ("perms.grant", "audit.view"), session_id="s-b")

    env.be(a)  # A da `audit.view` a B
    given = env.post(f"/api/users/{USER}/grants", {"perm": "audit.view"})
    assert given.status_code == 200, given.text
    assert users.grants_of(env.db, USER) == frozenset({"perms.grant", "audit.view"})

    env.be(principal(OWNER, (), owner=True))  # el dueño revoca `audit.view` a A
    revoked = env.delete(f"/api/users/{MOD}/grants/audit.view")
    assert revoked.status_code == 200, revoked.text
    assert users.grants_of(env.db, MOD) == frozenset({"perms.grant"})

    env.be(b)  # B intenta devolvérselo
    back = env.post(f"/api/users/{MOD}/grants", {"perm": "audit.view"})
    assert back.status_code == 403
    assert "vet" in back.json()["detail"]
    assert users.grants_of(env.db, MOD) == frozenset({"perms.grant"})

    # El veto quedó registrado a nombre del dueño que revocó.
    rows = vetoes(env.db)
    assert [(row["steam64"], row["perm"], row["by"]) for row in rows] == [(MOD, "audit.view", OWNER)]
    assert rows[0]["at"] == pytest.approx(time.time(), abs=60)

    # Un dueño sí puede, y al hacerlo levanta el veto.
    env.be(principal(OWNER, (), owner=True))
    again = env.post(f"/api/users/{MOD}/grants", {"perm": "audit.view"})
    assert again.status_code == 200, again.text
    assert users.grants_of(env.db, MOD) == frozenset({"perms.grant", "audit.view"})
    assert vetoes(env.db) == []


def test_hallazgo_3_un_delegado_al_revocar_no_deja_veto(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)
    seed = Actor(OWNER, "s-owner", IP)
    for steam in (MOD, USER):
        users.grant(env.db, steam, "perms.grant", seed, T0, audit.writer)
        users.grant(env.db, steam, "map.view", seed, T0, audit.writer)

    env.be(principal(MOD, ("perms.grant", "map.view"), session_id="s-mod"))
    revoked = env.delete(f"/api/users/{USER}/grants/map.view")
    assert revoked.status_code == 200, revoked.text

    assert users.grants_of(env.db, USER) == frozenset({"perms.grant"})
    assert vetoes(env.db) == []


def test_hallazgo_3_el_veto_del_dueno_sobrevive_a_la_revocacion_previa_de_un_delegado(tmp_path):
    """Secuencia de Sol 3: B retira el permiso a A; la revocación del dueño, ya sin fila, veta igual.

    Antes, `revoke` encontraba cero filas y no dejaba veto, así que B podía
    devolver el permiso a A. Ahora el dueño veta en cualquier caso y la
    revocación ausente también queda auditada.
    """
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)
    seed = Actor(OWNER, "s-owner", IP)
    for steam in (MOD, USER):
        users.grant(env.db, steam, "perms.grant", seed, T0, audit.writer)
        users.grant(env.db, steam, "map.view", seed, T0, audit.writer)
    b = principal(USER, ("perms.grant", "map.view"), session_id="s-b")

    env.be(b)  # B retira antes el permiso a A
    first = env.delete(f"/api/users/{MOD}/grants/map.view")
    assert first.status_code == 200, first.text
    assert first.json() == {"ok": True, "revoked": True}
    assert vetoes(env.db) == []  # la revocación de B no veta

    env.be(principal(OWNER, (), owner=True))  # el dueño revoca lo que ya no existe
    second = env.delete(f"/api/users/{MOD}/grants/map.view")
    assert second.status_code == 200, second.text
    assert second.json() == {"ok": True, "revoked": False}
    assert [(row["steam64"], row["perm"], row["by"]) for row in vetoes(env.db)] == [
        (MOD, "map.view", OWNER)
    ]
    owner_revokes = [
        row
        for row in audit_rows(env.db, "revoke")
        if row["target"] == MOD and row["steam64"] == OWNER
    ]
    assert [(row["detail"], row["result"]) for row in owner_revokes] == [
        ("perm=map.view absent=1", "ok")
    ]

    env.be(b)  # B ya no puede devolvérselo
    back = env.post(f"/api/users/{MOD}/grants", {"perm": "map.view"})
    assert back.status_code == 403
    assert "vet" in back.json()["detail"]
    assert users.grants_of(env.db, MOD) == frozenset({"perms.grant"})


# -- hallazgo 4 de Sol: la decisión se toma con la transacción abierta -------


def _race_body_read(monkeypatch, action) -> None:
    """Lo que pasa entre que el handler obtiene el principal y escribe la concesión.

    `form_or_json` es la lectura del cuerpo: el punto exacto que señala Sol (el
    POST ya tiene su `Principal` y todavía no ha decidido con la base).
    """
    real = access.form_or_json

    def racing(request):
        action()
        return real(request)

    monkeypatch.setattr(access, "form_or_json", racing)


def _seed_delegate(env: Env, steam: str, *perms_: str) -> None:
    """Concede en la base sin auditar: el test cuenta solo las filas de la ruta."""
    seed = Actor(OWNER, "s-owner", IP)
    for perm in perms_:
        users.grant(env.db, steam, perm, seed, T0, null_writer)


def test_hallazgo_4_revocar_al_concedente_durante_la_lectura_cancela_la_concesion(tmp_path, monkeypatch):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "players.view"), session_id="s-mod"))
    warm(env)
    _seed_delegate(env, MOD, "perms.grant", "players.view")

    _race_body_read(
        monkeypatch,
        lambda: users.revoke(env.db, MOD, "perms.grant", Actor(OWNER, "s-owner", IP), T0, audit.writer),
    )

    response = env.post(f"/api/users/{USER}/grants", {"perm": "players.view"})

    assert response.status_code == 403
    assert response.json()["detail"] == "permiso requerido: perms.grant"
    assert users.grants_of(env.db, USER) == frozenset()
    assert audit_rows(env.db, "grant") == []


def test_hallazgo_4_deshabilitar_al_concedente_durante_la_lectura_cancela_la_concesion(tmp_path, monkeypatch):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "players.view"), session_id="s-mod"))
    warm(env)
    _seed_delegate(env, MOD, "perms.grant", "players.view")

    def disable() -> None:
        users.set_disabled(
            env.db, MOD, True, Actor(OWNER, "s-owner", IP), T0, audit.writer,
            lambda conn, steam, at: 0,
        )

    _race_body_read(monkeypatch, disable)

    response = env.post(f"/api/users/{USER}/grants", {"perm": "players.view"})

    assert response.status_code == 403
    assert users.grants_of(env.db, USER) == frozenset()


def test_hallazgo_4_cerrar_la_sesion_del_concedente_durante_la_lectura_cancela_la_concesion(tmp_path, monkeypatch):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "players.view")))
    warm(env)
    _seed_delegate(env, MOD, "perms.grant", "players.view")
    session_id = open_for(env, MOD)
    env.be(principal(MOD, ("perms.grant", "players.view"), session_id=session_id))

    _race_body_read(
        monkeypatch,
        lambda: sessions.close(
            env.db, session_id, "revoked", T0 + 1, Actor(OWNER, "s-owner", IP), audit.writer
        ),
    )

    response = env.post(f"/api/users/{USER}/grants", {"perm": "players.view"})

    assert response.status_code == 403
    assert users.grants_of(env.db, USER) == frozenset()


def test_hallazgo_4_revocar_al_concedente_durante_la_lectura_cancela_la_revocacion(tmp_path, monkeypatch):
    env = env_for(tmp_path, principal(MOD, ("perms.grant", "players.view"), session_id="s-mod"))
    warm(env)
    _seed_delegate(env, MOD, "perms.grant", "players.view")
    _seed_delegate(env, USER, "players.view")

    real_revoke = users.revoke

    def racing(*args, **kwargs):
        # El dueño revoca al concedente justo antes de la transacción de la revocación.
        real_revoke(env.db, MOD, "players.view", Actor(OWNER, "s-owner", IP), T0, audit.writer)
        return real_revoke(*args, **kwargs)

    monkeypatch.setattr(access.users, "revoke", racing)

    response = env.delete(f"/api/users/{USER}/grants/players.view")

    assert response.status_code == 403
    assert users.grants_of(env.db, USER) == frozenset({"players.view"})


def test_hallazgo_4_una_sesion_vencida_entre_la_autorizacion_y_la_escritura_no_concede(tmp_path):
    """Sol 4: el vencimiento absoluto llega antes de la escritura y el barrido no ha pasado.

    La fila sigue abierta (`ended_at IS NULL`), así que la comprobación antigua
    la aceptaba; ahora la transacción re-lee los plazos con el reloj actual y
    niega la concesión sin escribir nada.
    """
    later = T0 + 13 * 3600  # `absolute_hours` = 12 en la configuración de test
    env = env_for(
        tmp_path, principal(MOD, (), session_id="s-mod"), clock=lambda: later
    )
    warm(env)
    _seed_delegate(env, MOD, "perms.grant", "players.view")
    session_id = open_for(env, MOD, at=T0)  # abierta en el pasado: vencida a `later`
    env.be(principal(MOD, ("perms.grant", "players.view"), session_id=session_id))
    assert session_row(env.db, session_id) == {"ended_at": None, "end_reason": None}

    response = env.post(f"/api/users/{USER}/grants", {"perm": "players.view"})

    assert response.status_code == 403
    assert "vencid" in response.json()["detail"]
    assert users.grants_of(env.db, USER) == frozenset()
    assert audit_rows(env.db, "grant") == []


def test_hallazgo_4_la_transaccion_sigue_admitiendo_una_sesion_viva(tmp_path):
    """Control: una sesión dentro de sus plazos no se bloquea (el arreglo no sobre-rechaza)."""
    now = T0 + 3600.0
    env = env_for(tmp_path, principal(MOD, (), session_id="s-mod"), clock=lambda: now)
    warm(env)
    _seed_delegate(env, MOD, "perms.grant", "players.view")
    session_id = open_for(env, MOD, at=now - 60.0)
    env.be(principal(MOD, ("perms.grant", "players.view"), session_id=session_id))

    response = env.post(f"/api/users/{USER}/grants", {"perm": "players.view"})

    assert response.status_code == 200, response.text
    assert users.grants_of(env.db, USER) == frozenset({"players.view"})


# -- POST /api/users/{steam64}/disable --------------------------------------

def test_deshabilitar_cierra_sesiones_y_audita(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)
    first = open_for(env, USER)
    second = open_for(env, USER, at=T0 + 10)
    other = open_for(env, MOD)

    response = env.post(f"/api/users/{USER}/disable", {"disabled": True})

    assert response.status_code == 200
    assert response.json() == {"ok": True, "disabled": True}
    assert users.get(env.db, USER)["disabled"] is True
    assert session_row(env.db, first)["end_reason"] == "disabled"
    assert session_row(env.db, second)["end_reason"] == "disabled"
    assert session_row(env.db, first)["ended_at"] is not None
    # Las sesiones de otros no se tocan.
    assert session_row(env.db, other)["ended_at"] is None
    (disable,) = audit_rows(env.db, "disable")
    assert disable["target"] == USER
    assert disable["detail"] == "disabled=1 sessions_closed=2"
    assert disable["steam64"] == OWNER
    ends = audit_rows(env.db, "session_end")
    assert {row["target"] for row in ends} == {f"session:{first}", f"session:{second}"}
    assert all(row["detail"] == "disabled" for row in ends)

    # Volver a habilitar también se audita y no cierra nada.
    assert env.post(f"/api/users/{USER}/disable", {"disabled": False}).status_code == 200
    assert users.get(env.db, USER)["disabled"] is False
    (enable,) = audit_rows(env.db, "enable")
    assert enable["detail"] == "disabled=0 sessions_closed=0"


def test_deshabilitar_solo_lo_hace_el_dueno(tmp_path):
    env = env_for(tmp_path, principal(MOD, ()))
    warm(env)

    response = env.post(f"/api/users/{USER}/disable", {"disabled": True})

    assert response.status_code == 403
    assert response.json() == {"detail": "solo el dueño"}
    assert users.get(env.db, USER)["disabled"] is False
    assert audit_rows(env.db, "disable") == []


def test_un_dueno_no_se_deshabilita(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    response = env.post(f"/api/users/{OWNER}/disable", {"disabled": True})

    assert response.status_code == 403
    assert response.json() == {"detail": "el dueño no se puede deshabilitar"}
    assert users.get(env.db, OWNER)["disabled"] is False


def test_deshabilitar_usuario_desconocido_es_404_y_body_invalido_400(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    missing = env.post(f"/api/users/{GHOST}/disable", {"disabled": True})
    assert missing.status_code == 404
    assert missing.json() == {"detail": "usuario desconocido"}

    assert env.post(f"/api/users/{USER}/disable", {"disabled": "quizá"}).status_code == 400
    assert env.post(f"/api/users/{USER}/disable", {}).status_code == 400
    assert audit_rows(env.db, "disable") == []


def test_deshabilitar_exige_csrf(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)

    response = env.client.post(f"/api/users/{USER}/disable", json={"disabled": True})

    assert response.status_code == 403
    assert users.get(env.db, USER)["disabled"] is False


# -- GET /api/sessions -------------------------------------------------------


def _seed_sessions(env: Env) -> tuple[str, str]:
    open_id = open_for(env, USER)
    closed_id = open_for(env, MOD)
    sessions.close(env.db, closed_id, "logout", T0 + 5, Actor(MOD, closed_id, IP), audit.writer)
    return open_id, closed_id


def test_sessions_exige_audit_view(tmp_path):
    env = env_for(tmp_path, principal(NOBODY, ()))

    response = env.client.get("/api/sessions")

    assert response.status_code == 403
    assert response.json() == {"detail": "permiso requerido: audit.view"}


def test_sessions_con_audit_view_ve_historial_y_activas(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("audit.view",)))
    open_id, closed_id = _seed_sessions(env)

    history = env.client.get("/api/sessions").json()
    assert history["active"] is False
    assert {row["session_id"] for row in history["sessions"]} == {open_id, closed_id}
    assert all("token_hash" not in row for row in history["sessions"])

    active = env.client.get("/api/sessions", params={"active": 1}).json()
    assert active["active"] is True
    assert [row["session_id"] for row in active["sessions"]] == [open_id]
    # BRIEF H1 §4 y H3 §1: los tres campos de nombre y la foto, siempre.
    assert set(active["sessions"][0]) == {
        "session_id",
        "steam64",
        "kind",
        "ip",
        "created_at",
        "last_activity",
        "name",
        "dayz_name",
        "steam_name",
        "avatar_url",
    }
    assert active["sessions"][0]["steam_name"] == "Uno"  # `users.name` de USER
    assert active["sessions"][0]["dayz_name"] == "Dev"  # groups.json del fixture

    filtered = env.client.get("/api/sessions", params={"steam64": MOD}).json()
    assert [row["session_id"] for row in filtered["sessions"]] == [closed_id]


def test_sessions_lo_ve_el_dueno(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))

    assert env.client.get("/api/sessions").status_code == 200


# -- POST /api/sessions/{session_id}/close ----------------------------------


def test_cerrar_sesion_ajena_la_revoca_y_audita(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    warm(env)
    target = open_for(env, USER)

    response = env.post(f"/api/sessions/{target}/close")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert session_row(env.db, target)["end_reason"] == "revoked"
    (row,) = audit_rows(env.db, "session_end")
    assert row["target"] == f"session:{target}"
    assert row["detail"] == "revoked"
    assert row["steam64"] == OWNER

    # Cerrar dos veces: 404, sin segunda fila de auditoría.
    assert env.post(f"/api/sessions/{target}/close").status_code == 404
    assert len(audit_rows(env.db, "session_end")) == 1


def test_cerrar_sesion_solo_lo_hace_el_dueno(tmp_path):
    env = env_for(tmp_path, principal(MOD, ("audit.view",)))
    warm(env)
    target = open_for(env, USER)

    response = env.post(f"/api/sessions/{target}/close")

    assert response.status_code == 403
    assert response.json() == {"detail": "solo el dueño"}
    assert session_row(env.db, target)["ended_at"] is None
    assert audit_rows(env.db, "session_end") == []


def test_cerrar_sesion_inexistente_es_404_y_exige_csrf(tmp_path):
    env = env_for(tmp_path, principal(OWNER, (), owner=True))
    target = open_for(env, USER)

    # Sin CSRF (la cookie ya existe tras la lectura), no se cierra.
    assert env.client.get("/api/me").status_code == 200
    response = env.client.post(f"/api/sessions/{target}/close")
    assert response.status_code == 403
    assert session_row(env.db, target)["ended_at"] is None

    assert env.post("/api/sessions/no-existe/close").status_code == 404


# -- modo password: rutas «de otros» ----------------------------------------


def test_rutas_de_usuarios_y_sesiones_son_404_en_modo_password(tmp_path):
    cfg, client = password_client(tmp_path)
    users.init(cfg.db_path)  # las tablas las crea el login en modo steam; aquí, el test
    token = client.cookies.get("sgp_csrf")

    def post(path: str, payload: dict):
        return client.post(
            path, json=payload, headers={"X-CSRF-Token": token}, follow_redirects=False
        )

    responses = [
        client.get("/api/users"),
        post(f"/api/users/{USER}/grants", {"perm": "map.view"}),
        client.delete(f"/api/users/{USER}/grants/map.view", headers={"X-CSRF-Token": token}),
        post(f"/api/users/{USER}/disable", {"disabled": True}),
        client.get("/api/sessions"),
        post("/api/sessions/abcdef0123456789/close", {}),
    ]
    for response in responses:
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "solo en modo steam"}

    # Ni efectos ni auditoría.
    assert users.grants_of(cfg.db_path, USER) == frozenset()
    for action in ("grant", "revoke", "disable", "enable", "session_end"):
        assert audit_rows(cfg.db_path, action) == []


# -- BRIEF H3: la foto (avatar_url) y la CSP --------------------------------


def test_avatar_url_esta_en_users_me_sessions_y_state(tmp_path):
    """La misma foto en todas las respuestas que ya llevaban `steam_name` (§1)."""
    env = env_for(tmp_path, principal(OWNER, ("players.view", "audit.view"), owner=True))
    users.record_name_attempt(env.db, USER, "", T0, avatar_url=AVATAR, ok=True)

    by_steam = {row["steam64"]: row for row in env.client.get("/api/users").json()["users"]}
    assert by_steam[USER]["avatar_url"] == AVATAR

    env.be(principal(USER, (), name="Uno"))
    assert env.client.get("/api/me").json()["avatar_url"] == AVATAR
    assert env.client.get("/api/state").json()["me"]["avatar_url"] == AVATAR

    env.be(principal(OWNER, ("players.view", "audit.view"), owner=True))
    open_for(env, USER)
    active = env.client.get("/api/sessions", params={"active": 1}).json()["sessions"]
    assert [(row["steam64"], row["avatar_url"]) for row in active] == [(USER, AVATAR)]
    history = env.client.get("/api/sessions").json()["sessions"]
    assert [(row["steam64"], row["avatar_url"]) for row in history] == [(USER, AVATAR)]

    rows = {
        row["steam64"]: row
        for row in env.client.get("/api/state").json()["players"]
        if row.get("steam64")
    }
    assert rows[USER]["avatar_url"] == AVATAR


def test_avatar_url_sale_vacia_cuando_no_hay_foto(tmp_path):
    """Sin refresco (o con una URL rechazada) el campo va `""`, nunca `None`."""
    env = env_for(tmp_path, principal(OWNER, ("players.view",), owner=True))
    users.record_name_attempt(
        env.db, USER, "", T0, avatar_url="https://evil.example/a.jpg", ok=True
    )

    by_steam = {row["steam64"]: row for row in env.client.get("/api/users").json()["users"]}
    assert by_steam[USER]["avatar_url"] == ""
    rows = {
        row["steam64"]: row
        for row in env.client.get("/api/state").json()["players"]
        if row.get("steam64")
    }
    assert rows[USER]["avatar_url"] == ""


def test_la_csp_permite_solo_steamstatic_y_los_videos_incrustados(tmp_path):
    """La cabecera exacta: fotos de Steam, miniaturas y reproductores de YouTube y Twitch; sin scripts ni otros orígenes."""
    env = env_for(tmp_path, principal(USER, ()))

    response = env.client.get("/api/me")

    assert response.status_code == 200
    assert response.headers["content-security-policy"] == (
        "default-src 'self'; img-src 'self' https://*.steamstatic.com https://i.ytimg.com; "
        "frame-src https://www.youtube-nocookie.com https://player.twitch.tv https://clips.twitch.tv"
    )
