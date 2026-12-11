"""sgpanel/sessions.py: sesiones con inactividad y cierre registrado (SPEC-V3 §5/§13).

Reloj inyectado en todas las llamadas; sin red, sin ``time.sleep``. La carrera
cerrar/barrido se simula con dos hilos y dos conexiones SQLite reales.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path

import pytest

from sgpanel import sessions
from sgpanel.auditmodel import Actor, null_writer, memory_writer

STEAM = "76561190000000001"
OTHER = "76561190000000002"
ADMIN = "76561190000000099"
IP = "203.0.113.7"
UA = "pytest-agent/1.0"

IDLE = 1800.0  # idle_minutes = 30
ABSOLUTE = 43200.0  # absolute_hours = 12

# SQL de §4: otro carril crea `users`; aquí solo hace falta para probar `disabled`.
USERS_SQL = """
CREATE TABLE users (
    steam64    TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_login REAL NOT NULL,
    disabled   INTEGER NOT NULL DEFAULT 0
);
"""


def _make_users(db: Path, users: dict[str, int]) -> None:
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(USERS_SQL)
        for steam64, disabled in users.items():
            conn.execute(
                "INSERT INTO users (steam64, name, first_seen, last_login, disabled) "
                "VALUES (?, '', 0, 0, ?)",
                (steam64, disabled),
            )
        conn.commit()
    finally:
        conn.close()


def _row(db: Path, session_id: str) -> sqlite3.Row:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            "SELECT * FROM user_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()


def _count(db: Path, where: str = "1", params: tuple = ()) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return int(
            conn.execute(
                f"SELECT COUNT(*) FROM user_sessions WHERE {where}", params
            ).fetchone()[0]
        )
    finally:
        conn.close()


def _open(
    db: Path,
    write,
    now: float,
    steam64: str = STEAM,
    kind: str = "steam",
) -> tuple[str, sessions.SessionInfo]:
    return sessions.open_session(db, steam64, kind, IP, UA, now, write)


def _endings(entries: list) -> list:
    return [entry for entry in entries if entry.action == "session_end"]


# -- apertura ---------------------------------------------------------------


def test_open_session_stores_only_token_hash(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()

    token, info = _open(db, write, 1000.0)

    assert isinstance(token, str) and len(token) >= 43  # 32 bytes urlsafe
    assert len(info.session_id) == 16
    assert int(info.session_id, 16) >= 0  # es hex
    assert token != info.session_id and info.session_id not in token

    conn = sqlite3.connect(str(db))
    try:
        stored = conn.execute("SELECT * FROM user_sessions").fetchone()
    finally:
        conn.close()
    assert token not in tuple(stored)  # el token en claro no se guarda
    assert stored[1] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert stored[2] == STEAM
    assert stored[3] == "steam"
    assert stored[6] == stored[7] == stored[8] == 1000.0  # created/activity/seen
    assert stored[9] is None and stored[10] is None  # abierta

    assert [entry.action for entry in entries] == ["session_start"]
    start = entries[0]
    assert start.target == f"session:{info.session_id}"
    assert start.actor.session_id == info.session_id
    assert start.actor.steam64 == STEAM
    assert start.detail == "steam"


def test_open_session_refuses_disabled_user_when_users_table_exists(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()

    # Sin tabla `users` no hay nada que comprobar: la sesión se abre.
    token, _info = _open(db, write, 1.0)
    assert token

    _make_users(db, {STEAM: 1, OTHER: 0})
    with pytest.raises(PermissionError):
        _open(db, write, 2.0)
    # No dejó fila nueva y la anterior sigue abierta.
    assert _count(db) == 1

    # Un usuario habilitado sí abre.
    token2, _info2 = _open(db, write, 3.0, steam64=OTHER)
    assert token2 and _count(db) == 2


def test_open_session_rolls_back_when_audit_write_fails(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)

    def failing(conn, entry):
        raise RuntimeError("auditoría caída")

    with pytest.raises(RuntimeError):
        _open(db, failing, 10.0)
    assert _count(db) == 0


def test_open_session_rejects_unknown_kind(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    with pytest.raises(ValueError):
        _open(db, null_writer, 1.0, kind="kerberos")


def test_emergency_session_actor_label(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()

    _token, info = sessions.open_session(db, "", "emergency", IP, UA, 5.0, write)

    assert info.steam64 == ""
    start = entries[0]
    assert start.action == "session_start"
    assert start.actor.steam64 == ""
    assert start.actor.label == "emergency"
    assert start.detail == "emergency"


# -- validación, actividad y sondeo ----------------------------------------


def test_poll_updates_last_seen_but_not_last_activity(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    token, info = _open(db, write, 0.0)

    polled = sessions.validate(db, token, 1000.0, IDLE, ABSOLUTE, False, write)

    assert polled is not None and polled.session_id == info.session_id
    assert polled.last_activity == 0.0
    row = _row(db, info.session_id)
    assert row["last_activity"] == 0.0
    assert row["last_seen"] == 1000.0
    assert row["ended_at"] is None

    # El sondeo no mantiene viva la sesión: vence por inactividad a los 1800.
    assert sessions.validate(db, token, 1801.0, IDLE, ABSOLUTE, False, write) is None
    row = _row(db, info.session_id)
    assert row["ended_at"] == 1800.0
    assert row["end_reason"] == "idle_timeout"


def test_activity_renews_last_activity_and_delays_expiry(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    token, info = _open(db, write, 0.0)

    touched = sessions.validate(db, token, 1000.0, IDLE, ABSOLUTE, True, write)
    assert touched is not None and touched.last_activity == 1000.0
    row = _row(db, info.session_id)
    assert row["last_activity"] == 1000.0 and row["last_seen"] == 1000.0

    # Sigue viva justo antes del nuevo vencimiento (1000 + 1800).
    assert sessions.validate(db, token, 2800.0, IDLE, ABSOLUTE, False, write) is not None
    # Y muere en el nuevo vencimiento, no en el original.
    assert sessions.validate(db, token, 2801.0, IDLE, ABSOLUTE, False, write) is None
    row = _row(db, info.session_id)
    assert row["ended_at"] == 2800.0 and row["end_reason"] == "idle_timeout"


def test_idle_timeout_records_expiry_not_detection_time(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()
    _token, info = _open(db, write, 5000.0)

    assert sessions.validate(db, _token, 6801.0, IDLE, ABSOLUTE, False, write) is None

    row = _row(db, info.session_id)
    assert row["ended_at"] == 6800.0  # last_activity + idle, no 6801
    assert row["end_reason"] == "idle_timeout"
    endings = _endings(entries)
    assert len(endings) == 1
    assert endings[0].target == f"session:{info.session_id}"
    assert endings[0].detail == "idle_timeout"
    assert endings[0].actor.label == "system"
    assert endings[0].actor.steam64 == STEAM


def test_absolute_timeout_ignores_renewals(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    token, info = _open(db, write, 0.0)

    for at in (1000.0, 2000.0, 3000.0):
        assert sessions.validate(db, token, at, IDLE, 3600.0, True, write) is not None

    assert sessions.validate(db, token, 3601.0, IDLE, 3600.0, False, write) is None
    row = _row(db, info.session_id)
    assert row["ended_at"] == 3600.0
    assert row["end_reason"] == "absolute_timeout"


def test_close_time_is_the_earlier_expiry(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()

    # Absoluto (1000) antes que inactividad (2700).
    token, info = _open(db, write, 0.0)
    assert sessions.validate(db, token, 900.0, IDLE, 1000.0, True, write) is not None
    assert sessions.validate(db, token, 1500.0, IDLE, 1000.0, False, write) is None
    row = _row(db, info.session_id)
    assert row["ended_at"] == 1000.0 and row["end_reason"] == "absolute_timeout"

    # Inactividad (300) antes que absoluto (100000).
    token2, info2 = _open(db, write, 0.0, steam64=OTHER)
    assert sessions.validate(db, token2, 301.0, 300.0, 100000.0, False, write) is None
    row2 = _row(db, info2.session_id)
    assert row2["ended_at"] == 300.0 and row2["end_reason"] == "idle_timeout"


def test_validate_unknown_or_ended_token_returns_none_without_events(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()

    assert sessions.validate(db, None, 1.0, IDLE, ABSOLUTE, True, write) is None
    assert sessions.validate(db, "token-que-no-existe", 1.0, IDLE, ABSOLUTE, True, write) is None
    assert entries == []

    token, info = _open(db, write, 0.0)
    actor = Actor(STEAM, info.session_id, IP)
    assert sessions.close(db, info.session_id, "logout", 10.0, actor, write) is True
    entries.clear()
    assert sessions.validate(db, token, 11.0, IDLE, ABSOLUTE, True, write) is None
    assert entries == []


# -- cierre -----------------------------------------------------------------


def test_close_is_idempotent_and_audits_once(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()
    _token, info = _open(db, write, 0.0)
    entries.clear()

    actor = Actor(STEAM, info.session_id, IP)
    assert sessions.close(db, info.session_id, "logout", 120.0, actor, write) is True
    assert sessions.close(db, info.session_id, "logout", 130.0, actor, write) is False
    assert sessions.close(db, "session-inexistente", "logout", 130.0, actor, write) is False

    row = _row(db, info.session_id)
    assert row["ended_at"] == 120.0  # la primera transición gana
    assert row["end_reason"] == "logout"
    endings = _endings(entries)
    assert len(endings) == 1
    assert endings[0].actor == actor
    assert endings[0].detail == "logout"


def test_close_rolls_back_when_audit_write_fails(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    _token, info = _open(db, write, 0.0)

    def failing(conn, entry):
        raise RuntimeError("auditoría caída")

    with pytest.raises(RuntimeError):
        sessions.close(
            db, info.session_id, "logout", 50.0, Actor(STEAM, info.session_id, IP), failing
        )
    row = _row(db, info.session_id)
    assert row["ended_at"] is None and row["end_reason"] is None


def test_close_all_in_tx_stays_in_callers_transaction(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()
    opened = [_open(db, write, float(at)) for at in (10.0, 20.0)]
    _open(db, write, 30.0, steam64=OTHER)
    entries.clear()
    admin = Actor(ADMIN, "admin-session", "198.51.100.9")

    conn = sqlite3.connect(str(db), timeout=5.0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        assert sessions.close_all_in_tx(conn, STEAM, 999.0, "disabled", admin, write) == 2

        # Sin commit, otra conexión sigue viendo las sesiones abiertas.
        reader = sqlite3.connect(str(db), timeout=5.0)
        try:
            assert reader.execute(
                "SELECT COUNT(*) FROM user_sessions WHERE ended_at IS NOT NULL"
            ).fetchone()[0] == 0
        finally:
            reader.close()

        conn.execute("COMMIT")
        # Dentro de la misma transacción no queda nada que cerrar.
        conn.execute("BEGIN IMMEDIATE")
        assert sessions.close_all_in_tx(conn, STEAM, 1000.0, "disabled", admin, write) == 0
        conn.execute("COMMIT")
    finally:
        conn.close()

    for _token, info in opened:
        row = _row(db, info.session_id)
        assert row["ended_at"] == 999.0 and row["end_reason"] == "disabled"
    other = _count(db, "steam64 = ? AND ended_at IS NULL", (OTHER,))
    assert other == 1

    endings = _endings(entries)
    assert len(endings) == 2
    assert {entry.target for entry in endings} == {
        f"session:{info.session_id}" for _token, info in opened
    }
    assert all(entry.actor == admin and entry.detail == "disabled" for entry in endings)


# -- barrido ----------------------------------------------------------------


def test_sweep_closes_idle_expired_and_skips_alive(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()

    _idle_token, idle_info = _open(db, write, 0.0)
    alive_token, alive_info = _open(db, write, 1900.0, steam64=OTHER)
    entries.clear()

    closed = sessions.sweep(db, 2000.0, IDLE, ABSOLUTE, write)

    assert closed == [(idle_info.session_id, "idle_timeout", 1800.0)]
    assert _row(db, idle_info.session_id)["end_reason"] == "idle_timeout"
    assert _row(db, alive_info.session_id)["ended_at"] is None
    assert sessions.validate(db, alive_token, 2000.0, IDLE, ABSOLUTE, False, write) is not None
    assert len(_endings(entries)) == 1


def test_sweep_closes_absolute_expired_at_absolute_time(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()
    _token, info = _open(db, write, 0.0)
    entries.clear()

    closed = sessions.sweep(db, 2000.0, IDLE, 1000.0, write)

    assert closed == [(info.session_id, "absolute_timeout", 1000.0)]
    row = _row(db, info.session_id)
    assert row["ended_at"] == 1000.0 and row["end_reason"] == "absolute_timeout"
    assert len(_endings(entries)) == 1


def test_sweep_uses_renewed_last_activity(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    token, info = _open(db, write, 0.0)

    assert sessions.validate(db, token, 1500.0, IDLE, ABSOLUTE, True, write) is not None
    # El barrido re-lee la fila dentro de su transacción: 1801 ya no vence.
    assert sessions.sweep(db, 1801.0, IDLE, ABSOLUTE, write) == []
    assert _row(db, info.session_id)["ended_at"] is None
    assert len(sessions.active(db, 1801.0)) == 1


def test_sweep_rolls_back_all_closes_if_audit_write_fails(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    _token, info = _open(db, write, 0.0)

    def failing(conn, entry):
        raise RuntimeError("auditoría caída")

    with pytest.raises(RuntimeError):
        sessions.sweep(db, 5000.0, IDLE, ABSOLUTE, failing)
    row = _row(db, info.session_id)
    assert row["ended_at"] is None


def test_logout_and_sweep_at_once_single_close_single_event(tmp_path: Path):
    """Dos conexiones reales: logout y barrido compiten por las mismas sesiones."""
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()
    opened = [_open(db, write, 0.0) for _ in range(8)]
    entries.clear()
    ids = [info.session_id for _token, info in opened]
    later = IDLE + 1.0
    barrier = threading.Barrier(2)
    results: dict[str, list] = {"swept": [], "closed": []}
    errors: list[BaseException] = []

    def run(name: str, fn) -> None:
        try:
            barrier.wait(timeout=10)
            results[name] = fn()
        except BaseException as exc:  # pragma: no cover - solo si algo revienta
            errors.append(exc)

    def do_sweep():
        return sessions.sweep(db, later, IDLE, ABSOLUTE, write)

    def do_close():
        actor = Actor(STEAM, "", IP)
        return [sid for sid in ids if sessions.close(db, sid, "logout", later + 0.5, actor, write)]

    threads = [
        threading.Thread(target=run, args=("swept", do_sweep)),
        threading.Thread(target=run, args=("closed", do_close)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()
    assert errors == []

    swept_ids = {session_id for session_id, _reason, _at in results["swept"]}
    closed_ids = set(results["closed"])
    assert swept_ids | closed_ids == set(ids)
    assert not (swept_ids & closed_ids)  # cada sesión la cerró exactamente uno

    endings = _endings(entries)
    assert len(endings) == len(ids)  # un solo evento por sesión
    assert len({entry.target for entry in endings}) == len(ids)
    for session_id in ids:
        row = _row(db, session_id)
        assert row["ended_at"] is not None
        assert row["end_reason"] in ("logout", "idle_timeout", "absolute_timeout")


# -- consultas --------------------------------------------------------------


def test_active_respects_seen_within(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    token, first = _open(db, write, 0.0)
    _token2, second = _open(db, write, 0.0, steam64=OTHER)

    assert sessions.validate(db, token, 140.0, IDLE, ABSOLUTE, False, write) is not None

    recent = sessions.active(db, 150.0, seen_within_s=60.0)
    assert [info.session_id for info in recent] == [first.session_id]  # 150 - 0 > 60
    assert {info.session_id for info in sessions.active(db, 150.0)} == {
        first.session_id,
        second.session_id,
    }
    # Borde: exactamente el límite entra.
    assert len(sessions.active(db, 150.0, seen_within_s=150.0)) == 2

    sessions.close(db, second.session_id, "logout", 150.0, Actor(OTHER, "", IP), write)
    assert [info.session_id for info in sessions.active(db, 150.0)] == [first.session_id]


def test_history_filters_by_steam_and_paginates(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _entries = memory_writer()
    first = _open(db, write, 100.0)[1]
    second = _open(db, write, 200.0)[1]
    newest = _open(db, write, 300.0)[1]
    other = _open(db, write, 400.0, steam64=OTHER)[1]
    sessions.close(db, second.session_id, "logout", 250.0, Actor(STEAM, "", IP), write)

    own = sessions.history(db, STEAM, 10, None)
    assert [item["session_id"] for item in own] == [
        newest.session_id,
        second.session_id,
        first.session_id,
    ]
    # Campos completos para la vista de historial.
    closed = next(item for item in own if item["session_id"] == second.session_id)
    assert closed["ended_at"] == 250.0 and closed["end_reason"] == "logout"
    assert closed["user_agent"] == UA and closed["ip"] == IP and closed["kind"] == "steam"

    assert [item["session_id"] for item in sessions.history(db, None, 2, None)] == [
        other.session_id,
        newest.session_id,
    ]
    assert [item["session_id"] for item in sessions.history(db, STEAM, 10, 250.0)] == [
        second.session_id,
        first.session_id,
    ]
    assert len(sessions.history(db, None, 999999, None)) == 4  # límite acotado, no rompe


def test_sweep_audit_entry_carries_expiry_time(tmp_path: Path):
    """El session_end del barrido lleva la hora de vencimiento, no la de detección."""
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()
    _open(db, write, 0.0)
    entries.clear()

    sessions.sweep(db, 5000.0, IDLE, ABSOLUTE, write)

    (end,) = _endings(entries)
    assert end.at == 1800.0


# -- emergencia al reactivar el canal (hallazgo 11, ronda 2) -----------------


def test_revoke_emergency_sessions_cierra_solo_las_abiertas_y_audita(tmp_path: Path):
    """Al arrancar con el canal apagado, las sesiones de emergencia vivas se revocan en bloque."""
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, entries = memory_writer()
    _token, emergency = _open(db, write, 1000.0, steam64="", kind="emergency")
    _token, steam = _open(db, write, 1000.0)
    already = _open(db, write, 1000.0, steam64="", kind="emergency")
    sessions.close(
        db,
        already[1].session_id,
        "logout",
        1100.0,
        Actor(STEAM, already[1].session_id, IP),
        write,
    )
    entries.clear()

    closed = sessions.revoke_emergency_sessions(db, 2000.0, write)

    assert closed == [emergency.session_id]
    row = _row(db, emergency.session_id)
    assert row["end_reason"] == "revoked"
    assert float(row["ended_at"]) == 2000.0
    # La sesión Steam y la de emergencia ya cerrada no se tocan.
    assert _row(db, steam.session_id)["ended_at"] is None
    assert float(_row(db, already[1].session_id)["ended_at"]) == 1100.0

    (end,) = _endings(entries)
    assert end.target == f"session:{emergency.session_id}"
    assert end.detail == "revoked"
    assert end.at == 2000.0
    assert end.actor.label == "system"

    # Idempotente: una segunda pasada no encuentra nada y no duplica la auditoría.
    assert sessions.revoke_emergency_sessions(db, 2001.0, write) == []
    assert len(_endings(entries)) == 1


def test_revoke_emergency_sessions_no_deja_cierres_si_la_auditoria_falla(tmp_path: Path):
    db = tmp_path / "panel.db"
    sessions.init(db)
    write, _ = memory_writer()
    _token, info = _open(db, write, 1000.0, steam64="", kind="emergency")

    def boom(conn, entry):
        raise RuntimeError("auditoría caída")

    with pytest.raises(RuntimeError, match="auditoría caída"):
        sessions.revoke_emergency_sessions(db, 2000.0, boom)

    assert _row(db, info.session_id)["ended_at"] is None
