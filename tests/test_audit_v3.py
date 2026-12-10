"""Auditoría de la V3: migración, escritor transaccional, consulta y retención.

Cubre `docs/SPEC-V3.md` §6 sobre `sgpanel/audit.py`: columnas aditivas
(`steam64`, `session_id`, `ip`), `log_v3`, `writer` (sin commit), `query` con
filtros/paginación y `purge_older_than`. Sin reloj real ni red: los instantes
se pasan explícitos (epoch o ISO 8601 UTC).
"""

from __future__ import annotations

import datetime as dt
import sqlite3

import pytest

from sgpanel import audit
from sgpanel.auditmodel import Actor, AuditEntry

S1 = "76561190000000001"
S2 = "76561190000000002"
S3 = "76561190000000003"

T0 = dt.datetime(2026, 12, 10, 12, 0, 0, tzinfo=dt.timezone.utc).timestamp()
DAY = 86400.0

# Esquema de `audit` tal como lo dejaba la V2 (sin las columnas nuevas): es el
# punto de partida real de la migración de una BD en producción.
V2_AUDIT_SCHEMA = """
CREATE TABLE audit (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at     REAL NOT NULL,
    action TEXT NOT NULL,
    actor  TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT 'ok',
    detail TEXT NOT NULL DEFAULT ''
);
"""


def _columns(db) -> set[str]:
    conn = sqlite3.connect(str(db))
    try:
        return {row[1] for row in conn.execute("PRAGMA table_info(audit)")}
    finally:
        conn.close()


def _v2_db_with_rows(db) -> None:
    """BD de la V2 con tres filas de auditoría (y ninguna columna nueva)."""
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(V2_AUDIT_SCHEMA)
        conn.executemany(
            "INSERT INTO audit (at, action, actor, target, result, detail) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (T0, "login", "ip=10.0.0.1", "", "ok", ""),
                (T0 + 60, "kick", "ip=10.0.0.1 session=abc", S1, "ok", "flood"),
                (T0 + 120, "ban", "ip=10.0.0.2", S2, "error", "rcon"),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def _seed(db, rows) -> None:
    """Inserta filas de la V3 con instantes fijos (una sola transacción)."""
    audit.init_db(db)
    conn = audit.connect(db)
    try:
        conn.executemany(
            "INSERT INTO audit (at, action, actor, steam64, session_id, ip, target, result, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


# -- migración ---------------------------------------------------------------


def test_migracion_v2_anade_columnas_y_conserva_filas(tmp_path):
    db = tmp_path / "panel.db"
    _v2_db_with_rows(db)
    assert _columns(db) == {"id", "at", "action", "actor", "target", "result", "detail"}

    audit.init_db(db)

    assert {"steam64", "session_id", "ip"} <= _columns(db)
    # Las filas de la V2 siguen ahí, con su texto libre y las columnas nuevas vacías.
    legacy = audit.recent(db)
    assert [row["action"] for row in legacy] == ["ban", "kick", "login"]
    assert legacy[1]["actor"] == "ip=10.0.0.1 session=abc"
    assert legacy[0]["detail"] == "rcon"
    rows = audit.query(db)
    assert len(rows) == 3
    assert all(row["steam64"] == "" and row["session_id"] == "" and row["ip"] == "" for row in rows)


def test_migracion_repetida_es_idempotente(tmp_path):
    db = tmp_path / "panel.db"
    _v2_db_with_rows(db)

    audit.init_db(db)
    audit.init_db(db)
    audit.init_db(db)

    assert {"steam64", "session_id", "ip"} <= _columns(db)
    # `log` sigue funcionando sobre la BD migrada (y no toca las columnas nuevas).
    audit.log(db, "login", actor="ip=10.0.0.9", at=T0 + 600)
    rows = audit.query(db)
    assert len(rows) == 4
    assert rows[0]["action"] == "login"
    assert rows[0]["steam64"] == ""
    assert rows[0]["actor"] == "ip=10.0.0.9"


def test_init_db_crea_las_columnas_en_una_bd_nueva(tmp_path):
    db = tmp_path / "panel.db"
    audit.init_db(db)
    assert {"steam64", "session_id", "ip"} <= _columns(db)


# -- migración concurrente (BRIEF 15) ---------------------------------------


def test_migracion_bloquea_la_bd_mientras_corre(tmp_path, monkeypatch):
    """Inspección, `ALTER` e índices van en un `BEGIN IMMEDIATE`.

    Durante la migración, otra conexión no puede abrir una transacción de
    escritura: se serializa (antes, los `ALTER` corrían en autocommit y dos
    procesos podían chocar).
    """
    db = tmp_path / "panel.db"
    _v2_db_with_rows(db)
    real = audit._add_columns
    checked: list[bool] = []

    def checking(conn, table, migrations):
        real(conn, table, migrations)
        if table == "audit" and not checked:
            other = sqlite3.connect(str(db), timeout=0.05)
            try:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    other.execute("BEGIN IMMEDIATE")
            finally:
                other.close()
            checked.append(True)

    monkeypatch.setattr(audit, "_add_columns", checking)
    audit.init_db(db)

    assert checked == [True]
    assert {"steam64", "session_id", "ip"} <= _columns(db)


def test_migracion_tolera_columna_duplicada(tmp_path, monkeypatch):
    """Si otro proceso se adelantó y añadió la columna, no es un fallo.

    La segunda conexión añade `steam64` antes; la inspección de la migración
    ve el esquema viejo (como si se hubiera leído antes de ese `ALTER`), así
    que el `ALTER` choca con «duplicate column» y la migración sigue.
    """
    db = tmp_path / "panel.db"
    _v2_db_with_rows(db)
    other = sqlite3.connect(str(db))
    try:
        other.execute("ALTER TABLE audit ADD COLUMN steam64 TEXT NOT NULL DEFAULT ''")
        other.commit()
    finally:
        other.close()

    real_columns = audit._columns

    def stale(conn, table):
        cols = real_columns(conn, table)
        if table == "audit":
            return cols - {"steam64", "session_id", "ip"}
        return cols

    monkeypatch.setattr(audit, "_columns", stale)
    audit.init_db(db)  # no lanza

    assert {"steam64", "session_id", "ip"} <= _columns(db)
    # Las filas V2 siguen ahí y la columna preexistente no se duplica.
    assert len(audit.query(db)) == 3


def test_migracion_es_atomica_si_un_alter_falla(tmp_path, monkeypatch):
    """Un fallo a mitad de la migración no deja el esquema a medias."""
    db = tmp_path / "panel.db"
    _v2_db_with_rows(db)
    # Una columna de prueba en la primera tabla que se migra (inventory_ops).
    monkeypatch.setattr(audit, "INVENTORY_OP_MIGRATIONS", {"__prueba": "TEXT"})
    real_columns = audit._columns

    def failing(conn, table):
        if table == "incidents":  # la segunda tabla: ya hubo un ALTER
            raise sqlite3.OperationalError("fallo simulado de migración")
        return real_columns(conn, table)

    monkeypatch.setattr(audit, "_columns", failing)
    with pytest.raises(sqlite3.OperationalError):
        audit.init_db(db)

    conn = sqlite3.connect(str(db))
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(inventory_ops)")}
    finally:
        conn.close()
    assert "__prueba" not in columns, "el ALTER de la primera tabla se deshizo"
    assert "steam64" not in _columns(db)


# -- consultas ordinarias y contención de escritura (Sol R2, P2) -------------


def test_query_responde_mientras_otra_conexion_escribe(tmp_path):
    """Una lectura ordinaria no pide `BEGIN IMMEDIATE` ni espera al escritor.

    Escenario de Sol R2: el sondeo de inventario tiene una transacción de
    escritura en curso y `GET /api/audit` llega en ese momento. La migración va
    una sola vez al inicializar la BD; `audit.query` no la reintenta.
    """
    db = tmp_path / "panel.db"
    audit.init_db(db)
    audit.log_v3(db, "login_ok", steam64=S1, at=T0)

    writer = sqlite3.connect(str(db), timeout=0.05)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO kv (key, value) VALUES ('sondeo', 'en curso')")

        rows = audit.query(db)  # sin `SQLITE_BUSY`, sin esperar el `timeout`

        assert [row["action"] for row in rows] == ["login_ok"]
        assert rows[0]["steam64"] == S1
    finally:
        writer.rollback()
        writer.close()


@pytest.mark.parametrize(
    "read", ["query", "recent", "get_order", "get_inventory_op", "queued_order_ids"]
)
def test_lecturas_ordinarias_no_pasan_por_init_db(tmp_path, monkeypatch, read):
    """Con el esquema al día, una lectura no llama a `init_db` (ni a `_migrate`)."""
    db = tmp_path / "panel.db"
    audit.init_db(db)
    audit.log_v3(db, "login_ok", steam64=S1, at=T0)

    called: list[object] = []
    real = audit.init_db

    def spy(path):
        called.append(path)
        return real(path)

    monkeypatch.setattr(audit, "init_db", spy)
    ids = {"get_order": ("0" * 32,), "get_inventory_op": ("0" * 32,)}
    getattr(audit, read)(db, *ids.get(read, ()))

    assert called == []


# -- escritor transaccional --------------------------------------------------


def test_writer_no_hace_commit(tmp_path):
    db = tmp_path / "panel.db"
    audit.init_db(db)
    conn = audit.connect(db)
    try:
        audit.writer(
            conn,
            AuditEntry(
                action="session_end",
                actor=Actor(steam64=S1, session_id="deadbeef", ip="10.0.0.7"),
                result="ok",
                detail="idle_timeout",
            ),
        )
        # Dentro de la transacción del llamador está; fuera, no.
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1
        conn.rollback()
    finally:
        conn.close()
    assert audit.query(db) == []


def test_writer_rellena_actor_y_columnas_nuevas(tmp_path):
    db = tmp_path / "panel.db"
    audit.init_db(db)
    conn = audit.connect(db)
    try:
        audit.writer(
            conn,
            AuditEntry(
                action="grant",
                actor=Actor(steam64=S2, session_id="sess002", ip="10.0.0.8", label="Dev"),
                target="map.view",
                result="ok",
                detail="por el dueño",
            ),
        )
        audit.writer(
            conn,
            AuditEntry(action="login_failed", actor=Actor(steam64="", session_id="", ip="10.0.0.9")),
        )
        conn.commit()
    finally:
        conn.close()

    failed, granted = audit.query(db)
    assert granted["action"] == "grant"
    assert granted["actor"] == "Dev"          # texto legible de `actor.label`
    assert granted["steam64"] == S2
    assert granted["session_id"] == "sess002"
    assert granted["ip"] == "10.0.0.8"
    assert granted["target"] == "map.view"
    assert granted["detail"] == "por el dueño"
    assert granted["result"] == "ok"
    # Sin etiqueta, `actor` lleva el steam64; sin steam64 (fallo de login), queda vacío.
    assert failed["actor"] == ""
    assert failed["result"] == "ok"
    assert failed["ip"] == "10.0.0.9"


# -- log_v3 ------------------------------------------------------------------


def test_log_v3_devuelve_el_id_y_no_rompe_log(tmp_path):
    db = tmp_path / "panel.db"
    first = audit.log_v3(db, "login_ok", steam64=S1, session_id="sess001", ip="10.0.0.7", at=T0)
    second = audit.log_v3(
        db, "login_failed", ip="10.0.0.8", result="error", detail="duplicate_param", at=T0 + 1
    )
    assert (first, second) == (1, 2)

    rows = audit.query(db)
    assert [row["id"] for row in rows] == [2, 1]
    assert rows[1]["steam64"] == S1
    assert rows[1]["session_id"] == "sess001"
    assert rows[1]["ip"] == "10.0.0.7"
    assert rows[0]["detail"] == "duplicate_param"
    # `log` (V2) llega intacto y escribe en la misma tabla.
    audit.log(db, "logout", actor="ip=10.0.0.7", at=T0 + 2)
    assert [row["action"] for row in audit.recent(db)] == ["logout", "login_failed", "login_ok"]


# -- consulta ----------------------------------------------------------------


def _seed_filters(db) -> None:
    _seed(
        db,
        [
            (T0, "login_ok", "Dev", S1, "s1", "10.0.0.1", "", "ok", ""),
            (T0 + 60, "kick", "Dev", S1, "s1", "10.0.0.1", S2, "ok", "flood"),
            (T0 + 120, "login_ok", "Otro", S2, "s2", "10.0.0.2", "", "ok", ""),
            (T0 + 180, "kick", "Otro", S2, "s2", "10.0.0.2", S3, "error", "rcon"),
            (T0 + 240, "logout", "Dev", S1, "s1", "10.0.0.1", "", "ok", ""),
        ],
    )


def test_query_filtros_combinados(tmp_path):
    db = tmp_path / "panel.db"
    _seed_filters(db)

    rows = audit.query(db, steam64=S1, action="kick")
    assert [row["id"] for row in rows] == [2]
    assert rows[0]["target"] == S2

    # Ventana temporal + steam64: solo la primera fila de S1.
    rows = audit.query(db, steam64=S1, since=T0, until=T0 + 100)
    assert [row["action"] for row in rows] == ["kick", "login_ok"]
    assert len(rows) == 2

    # Sin filtros: todas, de la más nueva a la más antigua.
    assert [row["id"] for row in audit.query(db)] == [5, 4, 3, 2, 1]
    # Un filtro que no casa no devuelve nada.
    assert audit.query(db, steam64=S3) == []


def test_query_acepta_iso_utc_y_until_es_exclusivo(tmp_path):
    db = tmp_path / "panel.db"
    _seed_filters(db)

    iso = "2026-12-10T12:00:00Z"
    rows = audit.query(db, since=iso, until="2026-12-10T12:03:00Z")
    # El límite superior es exclusivo: la fila de T0+180 queda fuera.
    assert [row["action"] for row in rows] == ["login_ok", "kick", "login_ok"]
    assert [row["id"] for row in rows] == [3, 2, 1]

    # `at_iso` sale en ISO 8601 UTC con Z y coincide con el instante guardado.
    assert rows[-1]["at_iso"] == "2026-12-10T12:00:00Z"
    assert rows[-1]["at"] == T0


def test_query_rechaza_fecha_invalida(tmp_path):
    db = tmp_path / "panel.db"
    audit.init_db(db)
    with pytest.raises(ValueError):
        audit.query(db, since="ayer")


def test_query_paginacion_con_before_id(tmp_path):
    db = tmp_path / "panel.db"
    _seed_filters(db)

    first = audit.query(db, limit=2)
    assert [row["id"] for row in first] == [5, 4]

    second = audit.query(db, before_id=first[-1]["id"], limit=2)
    assert [row["id"] for row in second] == [3, 2]

    third = audit.query(db, before_id=second[-1]["id"], limit=2)
    assert [row["id"] for row in third] == [1]

    # Encadenando no se repite ni se pierde ninguna fila.
    seen = [row["id"] for row in first + second + third]
    assert seen == [5, 4, 3, 2, 1]
    assert audit.query(db, before_id=1) == []


def test_query_acota_limit_a_500(tmp_path):
    db = tmp_path / "panel.db"
    rows = [
        (T0 + index, "login_ok", "", S1, "s1", "10.0.0.1", "", "ok", "")
        for index in range(501)
    ]
    _seed(db, rows)

    assert len(audit.query(db, limit=10_000)) == 500
    assert len(audit.query(db, limit=0)) == 1
    assert len(audit.query(db, limit=501)) == 500
    assert len(audit.query(db, limit=7)) == 7


# -- retención ---------------------------------------------------------------


def test_purge_older_than(tmp_path):
    db = tmp_path / "panel.db"
    now = T0
    _seed(
        db,
        [
            (now - 100 * DAY, "login_ok", "", S1, "s1", "10.0.0.1", "", "ok", ""),
            (now - 40 * DAY, "login_ok", "", S1, "s1", "10.0.0.1", "", "ok", ""),
            (now - 10 * DAY, "login_ok", "", S2, "s2", "10.0.0.2", "", "ok", ""),
            (now - 1 * DAY, "login_ok", "", S2, "s2", "10.0.0.2", "", "ok", ""),
        ],
    )

    assert audit.purge_older_than(db, 30, now) == 2
    remaining = audit.query(db)
    assert len(remaining) == 2
    assert all(row["steam64"] == S2 for row in remaining)
    # La purga está justo en el corte: `at == now - days` no se borra.
    assert audit.purge_older_than(db, 10, now) == 0
    assert audit.purge_older_than(db, 30, now) == 0


def test_purge_desactivada_no_borra_nada(tmp_path):
    db = tmp_path / "panel.db"
    _seed(db, [(T0 - 10 * DAY, "login_ok", "", S1, "s1", "10.0.0.1", "", "ok", "")])
    assert audit.purge_older_than(db, 0, T0) == 0
    assert audit.purge_older_than(db, -1, T0) == 0
    assert len(audit.query(db)) == 1


def test_writer_uses_entry_time_when_given(tmp_path):
    """`AuditEntry.at` fija la hora de la fila; sin ella, la de escritura."""
    from sgpanel import audit
    from sgpanel.auditmodel import Actor, AuditEntry

    db = tmp_path / "panel.db"
    audit.init_db(db)
    actor = Actor("76561190000000001", "s1", "127.0.0.1")
    conn = audit.connect(db)
    try:
        audit.writer(conn, AuditEntry("session_end", actor, at=1234.0))
        conn.commit()
        (at,) = conn.execute("SELECT at FROM audit WHERE action = 'session_end'").fetchone()
    finally:
        conn.close()
    assert at == 1234.0
