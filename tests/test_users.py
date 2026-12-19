"""Usuarios y concesiones (SPEC-V3 §4, §13): tabla `users`/`grants` y sus mutaciones.

Lo que se comprueba aquí, además del comportamiento básico: las tres mutaciones
(``grant``, ``revoke``, ``set_disabled``) son una sola transacción ``BEGIN
IMMEDIATE`` con su entrada de auditoría, de forma que un escritor que lanza no
deja nada escrito; y ``set_disabled`` cierra sesiones con la misma conexión.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from sgpanel import audit, users
from sgpanel.auditmodel import Actor, AuditEntry, AuditWriter, memory_writer

STEAM64 = "76561190000000001"
OTHER64 = "76561190000000002"
OWNER = Actor(steam64="76561190000000009", session_id="0123456789abcdef", ip="192.0.2.10")
T0 = 1_700_000_000.0


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "panel.db"
    users.init(path)
    return path


def failing_writer(exc: BaseException | None = None) -> AuditWriter:
    """Escritor que siempre lanza: la transacción del llamador debe revertirse."""

    def write(conn: sqlite3.Connection, entry: AuditEntry) -> None:
        raise exc or RuntimeError("auditoría caída")

    return write


def spy_writer() -> tuple[AuditWriter, list[tuple[AuditEntry, bool, bool | None, set[str]]]]:
    """Escritor que fotografía el estado *visible en su conexión* al escribir."""
    seen: list[tuple[AuditEntry, bool, bool | None, set[str]]] = []

    def write(conn: sqlite3.Connection, entry: AuditEntry) -> None:
        row = conn.execute("SELECT disabled FROM users WHERE steam64 = ?", (entry.target,)).fetchone()
        perms = {item["perm"] for item in conn.execute("SELECT perm FROM grants WHERE steam64 = ?", (entry.target,))}
        seen.append((entry, conn.in_transaction, None if row is None else bool(row["disabled"]), perms))

    return write, seen


class FakeCloser:
    """Falso de ``sessions.close_all_in_tx`` ligado a (steam64, now) por el llamador."""

    def __init__(self, closed: int = 0, rename_user: bool = False) -> None:
        self.closed = closed
        self.rename_user = rename_user
        self.calls: list[tuple[sqlite3.Connection, str, float]] = []

    def __call__(self, conn: sqlite3.Connection, steam64: str, now: float) -> int:
        self.calls.append((conn, steam64, now))
        assert conn.in_transaction, "close_sessions debe recibir la transacción abierta"
        if self.rename_user:
            # Escritura dentro de la transacción del llamador: si hay rollback, no queda.
            conn.execute("UPDATE users SET name = 'closed:' || name WHERE steam64 = ?", (steam64,))
        return self.closed


# -- catálogo -----------------------------------------------------------------


def test_catalogo_de_permisos_es_el_de_la_spec() -> None:
    assert users.PERMISSIONS == (
        "players.view",
        "map.view",
        "inventory.view",
        "inventory.edit",
        "players.kick",
        "players.ban",
        "players.reset",
        "groups.manage",
        "incidents.view",
        "incidents.manage",
        "audit.view",
        "users.view",
        # BRIEF v2.1 §2: permiso nuevo del chat del central.
        "chat.use",
        # BRIEF v2.1 §4: listas de CFTools del servidor.
        "whitelist.manage",
        "priority.manage",
        # PLAN-FINAL §4.E: Chatty (ver y gestionar).
        "chatty.view",
        "chatty.manage",
        # Kanban de tareas por servidor (Panel 2.0).
        "tasks.view",
        "tasks.edit",
        # Red social «Nexo» (fase 1): moderar.
        "social.moderate",
        # BRIEF player-notes: notas, Twitch y usuario del jugador.
        "players.notes",
        "perms.grant",
    )
    assert len(set(users.PERMISSIONS)) == len(users.PERMISSIONS)


# -- altas y logins -----------------------------------------------------------


def test_init_crea_tablas_de_la_spec(db: Path) -> None:
    conn = audit.connect(db)
    try:
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        user_cols = {row["name"]: row for row in conn.execute("PRAGMA table_info(users)")}
        grant_cols = {row["name"]: row for row in conn.execute("PRAGMA table_info(grants)")}
        grant_pk = [row["name"] for row in conn.execute("PRAGMA table_info(grants)") if row["pk"]]
    finally:
        conn.close()
    assert {"users", "grants"} <= tables
    assert set(user_cols) == {"steam64", "name", "first_seen", "last_login", "disabled", "avatar_url"}
    assert user_cols["steam64"]["pk"] == 1
    assert user_cols["avatar_url"]["dflt_value"] == "''"
    assert set(grant_cols) == {"steam64", "perm", "granted_by", "granted_at"}
    assert grant_pk == ["steam64", "perm"]


def test_alta_en_el_primer_login(db: Path) -> None:
    users.record_login(db, STEAM64, "  Dev  ", T0)
    user = users.get(db, STEAM64)
    assert user == {
        "steam64": STEAM64,
        "name": "Dev",
        "first_seen": T0,
        "last_login": T0,
        "disabled": False,
        "avatar_url": "",
    }
    assert [item["steam64"] for item in users.list_users(db)] == [STEAM64]


def test_segundo_login_actualiza_last_login_y_nombre(db: Path) -> None:
    users.record_login(db, STEAM64, "Dev", T0)
    conn = audit.connect(db)
    try:  # deshabilitada a mano: record_login no debe resucitarla
        conn.execute("UPDATE users SET disabled = 1 WHERE steam64 = ?", (STEAM64,))
        conn.commit()
    finally:
        conn.close()
    users.record_login(db, STEAM64, "Dev Renombrada", T0 + 3600)
    user = users.get(db, STEAM64)
    assert user is not None
    assert user["first_seen"] == T0
    assert user["last_login"] == T0 + 3600
    assert user["name"] == "Dev Renombrada"
    assert user["disabled"] is True
    assert len(users.list_users(db)) == 1


def test_login_sin_nombre_conserva_el_ultimo_conocido(db: Path) -> None:
    users.record_login(db, STEAM64, "Dev", T0)
    users.record_login(db, STEAM64, "", T0 + 10)
    user = users.get(db, STEAM64)
    assert user is not None
    assert user["name"] == "Dev"
    users.record_login(db, OTHER64, "", T0)
    other = users.get(db, OTHER64)
    assert other is not None
    assert other["name"] == ""


def test_get_desconocido_y_listado_ordenado(db: Path) -> None:
    assert users.get(db, STEAM64) is None
    users.record_login(db, "76561190000000003", "zeta", T0)
    users.record_login(db, STEAM64, "alpha", T0)
    users.record_login(db, OTHER64, "Bravo", T0)
    # Orden sin distinguir mayúsculas: con el binario de SQLite saldría Bravo primero.
    assert [item["name"] for item in users.list_users(db)] == ["alpha", "Bravo", "zeta"]


# -- nombre y foto de Steam, e intentos (BRIEF H1, H3) -----------------------

AVATAR = "https://avatars.akamai.steamstatic.com/c5d5d5d5d5d5d5d5d5d5d5d5d5d5d5426_medium.jpg"


def test_init_crea_la_tabla_de_intentos_de_nombre(db: Path) -> None:
    conn = audit.connect(db)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(steam_name_attempts)")}
        pk = [row["name"] for row in conn.execute("PRAGMA table_info(steam_name_attempts)") if row["pk"]]
    finally:
        conn.close()
    assert cols == {"steam64", "attempted_at", "ok"}
    assert pk == ["steam64"]


def test_record_name_attempt_guarda_el_nombre_la_foto_y_la_hora(db: Path) -> None:
    users.record_login(db, STEAM64, "", T0)

    users.record_name_attempt(db, STEAM64, "SteamDev", T0 + 30, avatar_url=AVATAR, ok=True)

    user = users.get(db, STEAM64)
    assert user is not None
    assert (user["name"], user["avatar_url"]) == ("SteamDev", AVATAR)
    assert users.name_attempts(db) == {STEAM64: T0 + 30}
    assert users.name_attempt_states(db) == {STEAM64: (T0 + 30, True)}


def test_record_name_attempt_sin_foto_guarda_el_nombre_y_deja_la_foto_vacia(db: Path) -> None:
    """El perfil sin `<avatarMedium>` es un éxito: nombre sí, foto `""`."""
    users.record_login(db, STEAM64, "", T0)

    users.record_name_attempt(db, STEAM64, "SteamDev", T0 + 30, ok=True)

    user = users.get(db, STEAM64)
    assert user is not None
    assert (user["name"], user["avatar_url"]) == ("SteamDev", "")


def test_record_name_attempt_fallido_solo_mueve_la_hora_y_marca_el_fallo(db: Path) -> None:
    users.record_login(db, STEAM64, "SteamDev", T0)
    users.record_name_attempt(db, STEAM64, "SteamDev", T0 - 10, avatar_url=AVATAR, ok=True)

    users.record_name_attempt(db, STEAM64, "", T0 + 60, ok=False)

    user = users.get(db, STEAM64)
    assert user is not None
    assert (user["name"], user["avatar_url"]) == ("SteamDev", AVATAR)
    assert users.name_attempts(db) == {STEAM64: T0 + 60}
    assert users.name_attempt_states(db) == {STEAM64: (T0 + 60, False)}

    # Un segundo intento pisa la hora (upsert), no acumula filas.
    users.record_name_attempt(db, STEAM64, "", T0 + 120, ok=False)
    assert users.name_attempts(db) == {STEAM64: T0 + 120}
    assert len(users.name_attempt_states(db)) == 1


def test_record_name_attempt_sin_ficha_en_users_no_falla(db: Path) -> None:
    users.record_name_attempt(db, OTHER64, "Fantasma", T0, ok=True)

    assert users.get(db, OTHER64) is None
    assert users.name_attempts(db) == {OTHER64: T0}
    assert users.name_attempt_states(db) == {OTHER64: (T0, True)}


def test_init_anade_la_tabla_de_intentos_a_una_bd_existente(tmp_path: Path) -> None:
    """BD creada por una versión anterior (sin `steam_name_attempts`): `init` la añade."""
    db = tmp_path / "panel.db"
    conn = audit.connect(db)
    try:
        conn.execute(
            "CREATE TABLE users (steam64 TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', "
            "first_seen REAL NOT NULL, last_login REAL NOT NULL, disabled INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute("INSERT INTO users VALUES (?, 'Dev', ?, ?, 0)", (STEAM64, T0, T0))
        conn.commit()
    finally:
        conn.close()

    users.init(db)

    assert users.name_attempts(db) == {}
    users.record_name_attempt(db, STEAM64, "SteamDev", T0 + 5, avatar_url=AVATAR, ok=True)
    user = users.get(db, STEAM64)
    assert user is not None
    assert (user["name"], user["avatar_url"]) == ("SteamDev", AVATAR)


def test_init_migra_la_foto_y_el_resultado_del_intento_en_una_bd_existente(tmp_path: Path) -> None:
    """BD de la versión de H1 (sin `users.avatar_url` ni `steam_name_attempts.ok`).

    `init` añade las dos columnas sin perder filas: la foto queda `""` y el
    intento viejo se trata como fallido (se reintenta a la hora, H3 §2).
    """
    db = tmp_path / "panel.db"
    conn = audit.connect(db)
    try:
        conn.execute(
            "CREATE TABLE users (steam64 TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', "
            "first_seen REAL NOT NULL, last_login REAL NOT NULL, disabled INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE TABLE steam_name_attempts (steam64 TEXT PRIMARY KEY, attempted_at REAL NOT NULL)"
        )
        conn.execute("INSERT INTO users VALUES (?, 'Dev', ?, ?, 0)", (STEAM64, T0, T0))
        conn.execute("INSERT INTO steam_name_attempts VALUES (?, ?)", (STEAM64, T0))
        conn.commit()
    finally:
        conn.close()

    users.init(db)

    user = users.get(db, STEAM64)
    assert user is not None
    assert (user["name"], user["avatar_url"]) == ("Dev", "")
    assert users.name_attempt_states(db) == {STEAM64: (T0, False)}

    # La migración es idempotente y no duplica columnas ni pisa datos.
    users.init(db)
    user = users.get(db, STEAM64)
    assert user is not None and user["last_login"] == T0


# -- concesiones --------------------------------------------------------------


def test_conceder_y_leer(db: Path) -> None:
    write, entries = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    assert users.grants_of(db, STEAM64) == frozenset({"players.kick"})
    assert users.grants_of(db, OTHER64) == frozenset()
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.action, entry.target, entry.actor, entry.result) == ("grant", STEAM64, OWNER, "ok")
    assert entry.detail == "perm=players.kick"


def test_conceder_es_idempotente_y_conserva_el_origen(db: Path) -> None:
    write, entries = memory_writer()
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    conn = audit.connect(db)
    try:
        first = dict(
            conn.execute("SELECT granted_by, granted_at FROM grants WHERE steam64 = ? AND perm = ?", (STEAM64, "players.kick")).fetchone()
        )
    finally:
        conn.close()
    other_actor = Actor(steam64=OTHER64, session_id="fedcba9876543210", ip="192.0.2.20")
    users.grant(db, STEAM64, "players.kick", other_actor, T0 + 50, write)

    assert users.grants_of(db, STEAM64) == frozenset({"players.kick"})
    conn = audit.connect(db)
    try:
        rows = conn.execute("SELECT granted_by, granted_at FROM grants WHERE steam64 = ?", (STEAM64,)).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert dict(rows[0]) == first
    assert len(entries) == 2
    assert entries[1].detail == "perm=players.kick already=1"
    assert entries[1].actor == other_actor


def test_varios_permisos_son_concesiones_independientes(db: Path) -> None:
    write, _ = memory_writer()
    for perm in ("players.view", "map.view", "players.kick"):
        users.grant(db, STEAM64, perm, OWNER, T0, write)
    assert users.grants_of(db, STEAM64) == frozenset({"players.view", "map.view", "players.kick"})


def test_permiso_desconocido_es_error_sin_efectos(tmp_path: Path) -> None:
    write, entries = memory_writer()
    # Ni siquiera hace falta la base: se valida antes de abrir conexión.
    missing = tmp_path / "no-existe.db"
    with pytest.raises(ValueError, match="permiso desconocido"):
        users.grant(missing, STEAM64, "players.nuke", OWNER, T0, write)
    assert not missing.exists()
    assert entries == []

    db = tmp_path / "panel.db"
    users.init(db)
    users.record_login(db, STEAM64, "Dev", T0)
    with pytest.raises(ValueError, match="permiso desconocido"):
        users.grant(db, STEAM64, "perms.GRANT", OWNER, T0, write)
    assert users.grants_of(db, STEAM64) == frozenset()
    assert entries == []


def test_revocar(db: Path) -> None:
    write, entries = memory_writer()
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    entries.clear()
    assert users.revoke(db, STEAM64, "players.kick", OWNER, T0 + 5, write) is True
    assert users.grants_of(db, STEAM64) == frozenset()
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.action, entry.target, entry.actor) == ("revoke", STEAM64, OWNER)
    assert entry.detail == "perm=players.kick"


def test_revocar_lo_que_no_habia_devuelve_false_y_no_audita(db: Path) -> None:
    write, entries = memory_writer()
    assert users.revoke(db, STEAM64, "players.kick", OWNER, T0, write) is False
    assert entries == []


def test_revocar_solo_el_permiso_pedido(db: Path) -> None:
    write, _ = memory_writer()
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    users.grant(db, STEAM64, "players.view", OWNER, T0, write)
    assert users.revoke(db, STEAM64, "players.kick", OWNER, T0 + 1, write) is True
    assert users.grants_of(db, STEAM64) == frozenset({"players.view"})


# -- vetos del dueño (hallazgo 3 de Sol) -------------------------------------


def test_init_crea_la_tabla_de_vetos(db: Path) -> None:
    conn = audit.connect(db)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(grant_vetoes)")}
        pk = [row["name"] for row in conn.execute("PRAGMA table_info(grant_vetoes)") if row["pk"]]
    finally:
        conn.close()
    assert cols == {"steam64", "perm", "by", "at"}
    assert pk == ["steam64", "perm"]


def test_revocar_como_dueno_deja_veto_y_el_dueno_lo_levanta_al_conceder(db: Path) -> None:
    write, _ = memory_writer()
    users.grant(db, STEAM64, "audit.view", OWNER, T0, write)

    assert users.revoke(db, STEAM64, "audit.view", OWNER, T0 + 5, write, by_owner=True) is True

    assert users.has_veto(db, STEAM64, "audit.view") is True
    assert users.has_veto(db, STEAM64, "map.view") is False  # el veto es por permiso

    users.grant(db, STEAM64, "audit.view", OWNER, T0 + 10, write, by_owner=True)
    assert users.grants_of(db, STEAM64) == frozenset({"audit.view"})
    assert users.has_veto(db, STEAM64, "audit.view") is False


def test_revocar_sin_ser_dueno_no_deja_veto(db: Path) -> None:
    delegate = Actor(steam64=OTHER64, session_id="fedcba9876543210", ip="192.0.2.20")
    write, _ = memory_writer()
    users.grant(db, STEAM64, "map.view", OWNER, T0, write)

    assert users.revoke(db, STEAM64, "map.view", delegate, T0 + 1, write) is True

    assert users.has_veto(db, STEAM64, "map.view") is False


def test_conceder_sin_ser_dueno_no_levanta_el_veto(db: Path) -> None:
    # La regla de §4 no deja llegar aquí (la ruta responde 403); la persistencia no inventa
    # política: el veto sigue hasta que conceda un dueño.
    delegate = Actor(steam64=OTHER64, session_id="fedcba9876543210", ip="192.0.2.20")
    write, _ = memory_writer()
    users.grant(db, STEAM64, "audit.view", OWNER, T0, write)
    users.revoke(db, STEAM64, "audit.view", OWNER, T0 + 1, write, by_owner=True)

    users.grant(db, STEAM64, "audit.view", delegate, T0 + 2, write)

    assert users.has_veto(db, STEAM64, "audit.view") is True


def test_revocar_sin_ser_dueno_lo_que_no_habia_no_deja_veto(db: Path) -> None:
    """Un delegado que revoca algo ya ausente no inventa veto (solo el dueño veta)."""
    write, entries = memory_writer()
    delegate = Actor(steam64=OTHER64, session_id="fedcba9876543210", ip="192.0.2.20")

    assert users.revoke(db, STEAM64, "map.view", delegate, T0, write) is False

    assert users.has_veto(db, STEAM64, "map.view") is False
    assert entries == []


def test_hallazgo_3_revocar_como_dueno_lo_que_ya_no_existe_deja_veto_y_audita(db: Path) -> None:
    """Sol 3: B retira antes la concesión; la revocación explícita del dueño sigue vetando.

    El dueño conserva la intención de revocar aunque la fila de ``grants`` ya no
    esté: el veto se registra igual y la revocación queda auditada.
    """
    write, entries = memory_writer()
    delegate = Actor(steam64=OTHER64, session_id="fedcba9876543210", ip="192.0.2.20")
    users.grant(db, STEAM64, "audit.view", OWNER, T0, write)
    assert users.revoke(db, STEAM64, "audit.view", delegate, T0 + 1, write) is True
    assert users.has_veto(db, STEAM64, "audit.view") is False
    entries.clear()

    assert users.revoke(db, STEAM64, "audit.view", OWNER, T0 + 2, write, by_owner=True) is False

    assert users.has_veto(db, STEAM64, "audit.view") is True
    assert [(entry.action, entry.target, entry.detail) for entry in entries] == [
        ("revoke", STEAM64, "perm=audit.view absent=1")
    ]


def test_el_veto_no_sobrevive_a_un_rollback(db: Path) -> None:
    write, _ = memory_writer()
    users.grant(db, STEAM64, "audit.view", OWNER, T0, write)

    with pytest.raises(RuntimeError, match="auditoría caída"):
        users.revoke(db, STEAM64, "audit.view", OWNER, T0 + 1, failing_writer(), by_owner=True)

    assert users.grants_of(db, STEAM64) == frozenset({"audit.view"})
    assert users.has_veto(db, STEAM64, "audit.view") is False


# -- la regla se re-evalúa en la transacción (hallazgo 4 de Sol) -------------


def test_authorize_corre_dentro_de_la_transaccion_y_un_no_no_deja_nada(db: Path) -> None:
    write, entries = memory_writer()
    seen: list[tuple[sqlite3.Connection, str, set[str]]] = []

    def deny(conn: sqlite3.Connection, perm: str) -> tuple[bool, str]:
        # La conexión es la del escritor: ve la transacción abierta.
        seen.append((conn, perm, {row["perm"] for row in conn.execute("SELECT perm FROM grants")}))
        return False, "motivo de prueba"

    with pytest.raises(users.Denied) as caught:
        users.grant(db, STEAM64, "players.kick", OWNER, T0, write, authorize=deny)

    assert caught.value.reason == "motivo de prueba"
    assert isinstance(caught.value, PermissionError)
    assert len(seen) == 1 and seen[0][1] == "players.kick"
    assert seen[0][2] == set()
    assert users.grants_of(db, STEAM64) == frozenset()
    assert entries == []


def test_authorize_que_dice_no_no_levanta_el_veto(db: Path) -> None:
    write, _ = memory_writer()
    users.grant(db, STEAM64, "audit.view", OWNER, T0, write)
    users.revoke(db, STEAM64, "audit.view", OWNER, T0 + 1, write, by_owner=True)

    with pytest.raises(users.Denied):
        users.grant(
            db, STEAM64, "audit.view", OWNER, T0 + 2, write,
            by_owner=True,
            authorize=lambda conn, perm: (False, "no"),
        )

    assert users.grants_of(db, STEAM64) == frozenset()
    assert users.has_veto(db, STEAM64, "audit.view") is True


def test_authorize_que_dice_no_deja_la_concesion_al_revocar(db: Path) -> None:
    write, entries = memory_writer()
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    entries.clear()

    with pytest.raises(users.Denied):
        users.revoke(
            db, STEAM64, "players.kick", OWNER, T0 + 1, write,
            authorize=lambda conn, perm: (False, "sesión cerrada"),
        )

    assert users.grants_of(db, STEAM64) == frozenset({"players.kick"})
    assert entries == []


def test_authorize_que_dice_si_no_cambia_el_efecto(db: Path) -> None:
    write, entries = memory_writer()
    users.grant(
        db, STEAM64, "players.kick", OWNER, T0, write,
        authorize=lambda conn, perm: (True, "ok"),
    )
    assert users.grants_of(db, STEAM64) == frozenset({"players.kick"})
    assert [entry.action for entry in entries] == ["grant"]


# -- deshabilitar -------------------------------------------------------------


def test_deshabilitar_cierra_sesiones_en_la_misma_transaccion(db: Path) -> None:
    write, entries = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    closer = FakeCloser(closed=2)
    users.set_disabled(db, STEAM64, True, OWNER, T0 + 60, write, closer)

    user = users.get(db, STEAM64)
    assert user is not None and user["disabled"] is True
    assert len(closer.calls) == 1
    _conn, steam64, now = closer.calls[0]
    assert (steam64, now) == (STEAM64, T0 + 60)
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.action, entry.target) == ("disable", STEAM64)
    assert entry.detail == "disabled=1 sessions_closed=2"


def test_habilitar_no_cierra_sesiones(db: Path) -> None:
    write, entries = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    closer = FakeCloser(closed=1)
    users.set_disabled(db, STEAM64, True, OWNER, T0, write, closer)
    users.set_disabled(db, STEAM64, False, OWNER, T0 + 10, write, closer)

    user = users.get(db, STEAM64)
    assert user is not None and user["disabled"] is False
    assert len(closer.calls) == 1  # solo la de deshabilitar
    assert entries[-1].action == "enable"
    assert entries[-1].detail == "disabled=0 sessions_closed=0"


def test_deshabilitar_dos_veces_lo_deja_igual(db: Path) -> None:
    write, entries = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    closer = FakeCloser()
    users.set_disabled(db, STEAM64, True, OWNER, T0, write, closer)
    users.set_disabled(db, STEAM64, True, OWNER, T0 + 1, write, closer)
    user = users.get(db, STEAM64)
    assert user is not None and user["disabled"] is True
    assert entries[-1].detail.endswith("noop=1")


def test_deshabilitar_usuario_desconocido_es_error_sin_efectos(db: Path) -> None:
    write, entries = memory_writer()
    closer = FakeCloser()
    with pytest.raises(KeyError, match="usuario desconocido"):
        users.set_disabled(db, STEAM64, True, OWNER, T0, write, closer)
    assert closer.calls == []
    assert entries == []
    assert users.get(db, STEAM64) is None


# -- transacción y auditoría --------------------------------------------------


def test_grant_audita_dentro_de_la_transaccion(db: Path) -> None:
    write, seen = spy_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    assert len(seen) == 1
    entry, in_tx, disabled, perms = seen[0]
    assert entry.action == "grant"
    assert in_tx is True
    assert disabled is False
    assert perms == {"players.kick"}  # visible en la conexión del escritor


def test_revoke_audita_dentro_de_la_transaccion(db: Path) -> None:
    write, _ = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    spy, seen = spy_writer()
    users.revoke(db, STEAM64, "players.kick", OWNER, T0 + 1, spy)
    entry, in_tx, _disabled, perms = seen[0]
    assert entry.action == "revoke"
    assert in_tx is True
    assert perms == set()


def test_set_disabled_audita_dentro_de_la_transaccion(db: Path) -> None:
    write, _ = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    spy, seen = spy_writer()
    users.set_disabled(db, STEAM64, True, OWNER, T0, spy, FakeCloser(closed=0))
    entry, in_tx, disabled, _perms = seen[0]
    assert entry.action == "disable"
    assert in_tx is True
    assert disabled is True


def test_escritor_que_lanza_deja_la_concesion_sin_hacer(db: Path) -> None:
    write, _ = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    with pytest.raises(RuntimeError, match="auditoría caída"):
        users.grant(db, STEAM64, "players.kick", OWNER, T0, failing_writer())
    assert users.grants_of(db, STEAM64) == frozenset()
    # La conexión se cerró: otra conexión puede escribir y la base sigue usable.
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    assert users.grants_of(db, STEAM64) == frozenset({"players.kick"})
    assert len(users.list_users(db)) == 1


def test_escritor_que_lanza_no_borra_la_concesion_al_revocar(db: Path) -> None:
    write, _ = memory_writer()
    users.grant(db, STEAM64, "players.kick", OWNER, T0, write)
    with pytest.raises(RuntimeError):
        users.revoke(db, STEAM64, "players.kick", OWNER, T0 + 1, failing_writer())
    assert users.grants_of(db, STEAM64) == frozenset({"players.kick"})


def test_escritor_que_lanza_no_deshabilita_ni_cierra_sesiones(db: Path) -> None:
    write, _ = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    closer = FakeCloser(closed=3, rename_user=True)  # escribe dentro de la transacción
    with pytest.raises(RuntimeError):
        users.set_disabled(db, STEAM64, True, OWNER, T0 + 5, failing_writer(), closer)

    user = users.get(db, STEAM64)
    assert user is not None
    assert user["disabled"] is False
    assert user["name"] == "Dev"  # la escritura del falso closer se revirtió con todo
    assert len(closer.calls) == 1


# -- bases de datos existentes ------------------------------------------------


def test_init_sobre_bd_v2_existente(tmp_path: Path) -> None:
    db = tmp_path / "panel.db"
    audit.init_db(db)  # BD tal como la deja la V2
    audit.log(db, "kick", actor="Dev", target=OTHER64, detail="V2")
    users.init(db)  # migración aditiva: crea solo users y grants

    conn = audit.connect(db)
    try:
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        audit_rows = conn.execute("SELECT action, target, detail FROM audit").fetchall()
    finally:
        conn.close()
    assert {"audit", "sessions", "users", "grants"} <= tables
    assert [tuple(row) for row in audit_rows] == [("kick", OTHER64, "V2")]

    write, entries = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    users.grant(db, STEAM64, "inventory.view", OWNER, T0, write)
    user = users.get(db, STEAM64)
    assert user is not None and user["name"] == "Dev"
    assert users.grants_of(db, STEAM64) == frozenset({"inventory.view"})
    assert [entry.action for entry in entries] == ["grant"]


def test_init_es_idempotente_y_conserva_datos(db: Path) -> None:
    write, _ = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)
    users.grant(db, STEAM64, "map.view", OWNER, T0, write)
    users.init(db)
    users.init(db)
    user = users.get(db, STEAM64)
    assert user is not None and user["last_login"] == T0
    assert users.grants_of(db, STEAM64) == frozenset({"map.view"})


# -- cuentas alternativas de juego (BRIEF H5) --------------------------------

ALT64 = "76561190000000011"
ALT2_64 = "76561190000000012"


def test_init_crea_la_tabla_de_alternativas_y_es_idempotente(db: Path) -> None:
    conn = audit.connect(db)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(user_alts)")}
        unique = {
            tuple(row["name"] for row in conn.execute(f"PRAGMA index_info({index['name']})"))
            for index in conn.execute("PRAGMA index_list(user_alts)")
            if index["unique"]
        }
    finally:
        conn.close()
    assert cols == {"steam64", "alt_steam64", "declared_by", "declared_at"}
    assert ("alt_steam64",) in unique  # una alternativa, una sola cuenta del panel

    write, _ = memory_writer()
    users.add_alt(db, STEAM64, ALT64, OWNER, T0, write)
    users.init(db)  # idempotente sobre una BD que ya tiene la tabla y una fila
    assert users.alts_of(db, STEAM64) == (ALT64,)


def test_alta_y_baja_de_una_alternativa_auditadas(db: Path) -> None:
    write, entries = memory_writer()
    users.record_login(db, STEAM64, "Dev", T0)

    assert users.add_alt(db, STEAM64, ALT64, OWNER, T0, write) is True
    assert users.alts_of(db, STEAM64) == (ALT64,)
    assert (entries[0].action, entries[0].target, entries[0].actor) == ("alt_add", STEAM64, OWNER)
    assert entries[0].detail == f"alt={ALT64}"

    assert users.remove_alt(db, STEAM64, ALT64, OWNER, T0 + 5, write) is True
    assert users.alts_of(db, STEAM64) == ()
    assert (entries[1].action, entries[1].target) == ("alt_remove", STEAM64)
    assert entries[1].detail == f"alt={ALT64}"


def test_baja_de_lo_que_no_habia_no_audita(db: Path) -> None:
    write, entries = memory_writer()
    assert users.remove_alt(db, STEAM64, ALT64, OWNER, T0, write) is False
    assert entries == []


def test_una_alternativa_solo_la_declara_una_cuenta(db: Path) -> None:
    write, entries = memory_writer()
    users.add_alt(db, STEAM64, ALT64, OWNER, T0, write)

    with pytest.raises(users.AltTaken) as raised:
        users.add_alt(db, OTHER64, ALT64, OWNER, T0 + 5, write)
    assert raised.value.owner == STEAM64
    assert users.alts_of(db, OTHER64) == ()
    assert users.alt_owner(db, ALT64) == STEAM64
    assert len(entries) == 1  # el alta rechazada no audita


def test_altas_repetidas_son_idempotentes_y_conservan_el_origen(db: Path) -> None:
    write, entries = memory_writer()
    users.add_alt(db, STEAM64, ALT64, OWNER, T0, write)
    conn = audit.connect(db)
    try:
        first = dict(conn.execute("SELECT declared_by, declared_at FROM user_alts").fetchone())
    finally:
        conn.close()

    assert users.add_alt(db, STEAM64, ALT64, OWNER, T0 + 99, write) is False
    conn = audit.connect(db)
    try:
        rows = [dict(row) for row in conn.execute("SELECT declared_by, declared_at FROM user_alts")]
    finally:
        conn.close()
    assert rows == [first]
    assert entries[1].detail == f"alt={ALT64} already=1"


@pytest.mark.parametrize(
    "value",
    [
        "",  # vacío
        "abc",  # no numérico
        "12345",  # fuera del rango de cuentas
        "76561197960265728x",  # 17 dígitos y basura
        "7656119000000001",  # 16 dígitos
        "not-a-steam64",
    ],
)
def test_una_alternativa_invalida_es_400(db: Path, value: str) -> None:
    write, entries = memory_writer()
    with pytest.raises(users.AltInvalid):
        users.add_alt(db, STEAM64, value, OWNER, T0, write)
    assert entries == []
    assert users.alts_of(db, STEAM64) == ()


def test_la_propia_cuenta_no_puede_ser_su_alternativa(db: Path) -> None:
    write, entries = memory_writer()
    with pytest.raises(users.AltInvalid, match="su propia alternativa"):
        users.add_alt(db, STEAM64, STEAM64, OWNER, T0, write)
    assert entries == []


def test_un_escritor_que_lanza_no_deja_la_alternativa(db: Path) -> None:
    with pytest.raises(RuntimeError):
        users.add_alt(db, STEAM64, ALT64, OWNER, T0, failing_writer())
    assert users.alts_of(db, STEAM64) == ()
    assert users.alt_owner(db, ALT64) is None


def test_una_cuenta_del_panel_puede_ser_alternativa_de_otra(db: Path) -> None:
    """El admin que entra al panel con su alternativa: sí (§1 del encargo)."""
    write, _ = memory_writer()
    users.record_login(db, OTHER64, "Otro", T0)
    assert users.add_alt(db, STEAM64, OTHER64, OWNER, T0, write) is True
    assert users.alts_of(db, STEAM64) == (OTHER64,)
    assert users.alts_of(db, OTHER64) == ()  # la inversa no es un alta


def test_el_grupo_va_en_los_dos_sentidos_y_es_simetrico(db: Path) -> None:
    write, _ = memory_writer()
    users.add_alt(db, STEAM64, ALT64, OWNER, T0, write)
    users.add_alt(db, STEAM64, ALT2_64, OWNER, T0, write)
    # OTHER64 no declaró nada, pero declaró a STEAM64 como su alternativa.
    users.add_alt(db, OTHER64, STEAM64, OWNER, T0, write)

    assert users.linked_accounts(db, STEAM64) == frozenset({ALT64, ALT2_64, OTHER64})
    assert users.linked_accounts(db, ALT64) == frozenset({STEAM64})
    assert users.linked_accounts(db, ALT2_64) == frozenset({STEAM64})
    assert users.linked_accounts(db, OTHER64) == frozenset({STEAM64})
    # La propia cuenta nunca va en su grupo.
    assert STEAM64 not in users.linked_accounts(db, STEAM64)
    assert users.linked_accounts(db, "") == frozenset()

    assert users.link_map(db) == {
        STEAM64: frozenset({ALT64, ALT2_64, OTHER64}),
        ALT64: frozenset({STEAM64}),
        ALT2_64: frozenset({STEAM64}),
        OTHER64: frozenset({STEAM64}),
    }
    assert users.alt_map(db) == {STEAM64: (ALT64, ALT2_64), OTHER64: (STEAM64,)}


def test_lecturas_sin_tabla_no_revientan(tmp_path: Path) -> None:
    """Las lecturas de la API sin tabla (BD anterior a `init`) no revientan."""
    db = tmp_path / "panel.db"
    audit.init_db(db)
    assert users.alts_of(db, STEAM64) == ()
    assert users.alt_map(db) == {}
    assert users.alt_owner(db, ALT64) is None
    assert users.linked_accounts(db, STEAM64) == frozenset()


def test_link_map_no_se_traga_el_error_de_lectura(db: Path) -> None:
    """Sin tabla, `link_map` lanza: el ciclo de la regla no se evalúa (Sol R1).

    Un mapa vacío silencioso cerraría incidencias en curso como si las
    alternativas ya no existieran, y «no se sabe» no es «no hay» (§10).
    """
    empty = db.parent / "sin-tabla.db"
    audit.init_db(empty)
    with pytest.raises(sqlite3.OperationalError, match="user_alts"):
        users.link_map(empty)
