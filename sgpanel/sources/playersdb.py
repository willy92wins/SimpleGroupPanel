"""Lectura de `players.db` (SQLite vanilla) y backup/update para el reset (SPEC §4.3, §5.3).

Reglas: lectura siempre `mode=ro`, `timeout=2`, solo `Id, Alive, UID, length(Data)`.
Este módulo **no** parsea el blob `Data`: solo mide su longitud. El inventario real
lo lee `sgpanel/inventory_db.py`, que usa `connect_readonly` de aquí y el lector
`sgpanel/sources/playersdb_blob.py` sobre una única fila (`SELECT Alive, Data FROM
Players WHERE UID=?`). El blob sigue sin editarse en ningún sitio.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


class PlayerDbError(Exception):
    """players.db ausente, ilegible o con un esquema inesperado."""


@dataclass(frozen=True)
class PlayerRow:
    id: int
    alive: int
    uid: str
    data_bytes: int


def _uri_readonly(path: Path) -> str:
    native = path.resolve().as_posix()
    return f"file:{quote(native, safe='/')}?mode=ro"


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if not path.is_file():
        raise PlayerDbError(f"no existe {path}")
    try:
        conn = sqlite3.connect(_uri_readonly(path), uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error as exc:
        raise PlayerDbError(f"no se puede abrir {path}: {exc}") from exc


def list_players(path: str | Path | None, uid: str | None = None) -> dict[str, PlayerRow]:
    """Mapa UID -> PlayerRow, de todos o solo de `uid`. Solo Id, Alive, UID, length(Data)."""
    if path is None:
        raise PlayerDbError("dayz.players_db no configurado")
    conn = connect_readonly(path)
    where, args = ("", ()) if uid is None else (" WHERE UID = ?", (uid,))
    try:
        rows = conn.execute("SELECT Id, Alive, UID, length(Data) AS data_bytes FROM Players" + where, args).fetchall()
    except sqlite3.Error as exc:
        raise PlayerDbError(f"consulta fallida: {exc}") from exc
    finally:
        conn.close()
    return {
        str(row["UID"]): PlayerRow(
            id=int(row["Id"]),
            alive=int(row["Alive"]),
            uid=str(row["UID"]),
            data_bytes=int(row["data_bytes"] or 0),
        )
        for row in rows
    }


def backup_players_db(path: str | Path, backup_dir: str | Path, keep: int = 20) -> Path:
    """Copia timestampada en data_dir/backups, rotando a `keep` copias."""
    path = Path(path)
    if not path.is_file():
        raise PlayerDbError(f"no existe {path}")
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = directory / f"players-{stamp}.db"
    counter = 1
    while target.exists():
        counter += 1
        target = directory / f"players-{stamp}-{counter}.db"
    # El servidor sigue en marcha: copiar el fichero tal cual podría coger una escritura a medias.
    try:
        with closing(connect_readonly(path)) as source, closing(sqlite3.connect(target)) as copy:
            source.execute("BEGIN")
            source.execute("SELECT count(*) FROM Players").fetchone()  # espera su turno 2 s; backup() esperaría para siempre
            source.backup(copy)
    except sqlite3.Error as exc:
        target.unlink(missing_ok=True)
        raise PlayerDbError(f"no se puede copiar {path}: {exc}") from exc
    backups = sorted(directory.glob("players-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in backups[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass
    return target


def reset_uid(path: str | Path, uid: str, mode: str) -> int:
    """Aplica el reset con el modo elegido. Devuelve filas afectadas.

    alive0 (alias `update`) -> UPDATE Players SET Alive=0 WHERE UID=?
    delete -> DELETE FROM Players WHERE UID=? (modo por defecto, verificado)
    """
    path = Path(path)
    if mode not in ("update", "alive0", "delete"):
        raise ValueError(f"modo de reset no aplicable online: {mode!r}")
    try:
        conn = sqlite3.connect(str(path), timeout=2.0)
    except sqlite3.Error as exc:
        raise PlayerDbError(f"no se puede abrir {path}: {exc}") from exc
    try:
        if mode in ("update", "alive0"):
            cur = conn.execute("UPDATE Players SET Alive = 0 WHERE UID = ?", (uid,))
        else:
            cur = conn.execute("DELETE FROM Players WHERE UID = ?", (uid,))
        conn.commit()
        return int(cur.rowcount or 0)
    except sqlite3.Error as exc:
        conn.rollback()
        raise PlayerDbError(f"escritura fallida: {exc}") from exc
    finally:
        conn.close()
