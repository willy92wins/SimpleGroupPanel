"""Mapa UID (motor) -> Steam64, persistido en `panel.db` (SPEC-V3 §9 y §13).

La tabla `uid_map` permite abrir la ficha de un jugador que no está en
`groups.json`: se alimenta de los grupos, de los usuarios, de los nombres de
fichero de las fotos y de los eventos del mod. La única conversión usada es
`identity.steam64_to_uid` (sgpanel/identity.py:35), que está verificada con
pares reales; `remember` la aplica siempre, nunca acepta un UID de fuera.

El reloj se inyecta (`now: float`) y no hay red: el módulo solo habla con
SQLite.
"""

from __future__ import annotations

from pathlib import Path

from . import audit, identity

# Valores de `uid_map.source` que documenta la spec (§9). `remember` no rechaza
# otros (el productor puede añadir matices), pero estos son los acordados.
SOURCES: tuple[str, ...] = ("group", "user", "snapshot", "event")

SCHEMA = """
CREATE TABLE IF NOT EXISTS uid_map (
    uid     TEXT PRIMARY KEY,
    steam64 TEXT NOT NULL,
    source  TEXT NOT NULL,
    seen_at REAL NOT NULL
);
"""


def init(db: Path) -> None:
    """Crea `uid_map` si falta. Idempotente y sin efectos sobre las filas."""
    path = Path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = audit.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def remember(db: Path, steam64: str, source: str, now: float) -> str:
    """Apunta que `steam64` se ha visto (fuente `source`) en `now`. Devuelve el UID.

    Upsert por UID: si el jugador ya estaba, se actualizan `steam64`, `source` y
    `seen_at`. Un Steam64 inválido lanza `ValueError` (en la práctica
    `identity.IdentityError`, que hereda de `ValueError`) y no escribe nada.
    """
    # Valida y deriva el UID antes de tocar la BD: un Steam64 inválido no abre
    # siquiera conexión (identity.normalize_steam64, sgpanel/identity.py:20).
    uid = identity.steam64_to_uid(steam64)
    canonical = str(identity.normalize_steam64(steam64))
    label = source.strip() if isinstance(source, str) else ""
    if not label:
        raise ValueError("uid_map: source vacío")

    init(db)
    conn = audit.connect(db)
    try:
        conn.execute(
            "INSERT INTO uid_map (uid, steam64, source, seen_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(uid) DO UPDATE SET steam64 = excluded.steam64, "
            "source = excluded.source, seen_at = excluded.seen_at",
            (uid, canonical, label, float(now)),
        )
        conn.commit()
    finally:
        conn.close()
    return uid


def steam64_for(db: Path, uid: str) -> str | None:
    """Steam64 asociado a `uid`, o None si no se ha visto nunca."""
    if not isinstance(uid, str) or not uid:
        return None
    init(db)
    conn = audit.connect(db)
    try:
        row = conn.execute("SELECT steam64 FROM uid_map WHERE uid = ?", (uid,)).fetchone()
    finally:
        conn.close()
    return row["steam64"] if row is not None else None
