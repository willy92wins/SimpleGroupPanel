"""Usuarios y concesiones (SPEC-V3 §4 y §13).

Este módulo **solo persiste**: no decide quién puede conceder ni qué concede un
permiso (eso es ``perms.py``, otro carril). Las tablas ``users`` y ``grants``
viven en la misma ``panel.db`` que el resto (``audit.connect``), pero se crean
en ``init()`` de aquí, no en ``audit.init_db``.

Contrato transaccional (§6, ``sgpanel/auditmodel.py``): ``grant``, ``revoke`` y
``set_disabled`` abren cada una **una** transacción ``BEGIN IMMEDIATE``, aplican
el cambio, llaman a ``write(conn, AuditEntry(...))`` con esa misma conexión y
confirman una sola vez. Si el escritor lanza, el ``rollback`` deja la base como
estaba: no hay cambio sin su entrada de auditoría ni entrada sin su cambio.

Vetos (§4): cuando un dueño revoca un permiso, queda un veto
``grant_vetoes(steam64, perm, by, at)``; solo un dueño lo levanta al volver a
conceder ese permiso a esa cuenta. La regla que decide (``perms.can_grant``) no
vive aquí, pero sí el dato: ``has_veto`` y el ``by_owner`` de ``grant``/``revoke``.

La misma regla se re-evalúa **dentro** de la transacción que escribe: el
llamador que lo necesite pasa ``authorize``, y esta función la ejecuta con su
conexión abierta, antes de tocar nada (hallazgo 4: entre que la ruta obtiene el
``Principal`` y escribe puede haber cambiado la sesión, el ``disabled`` o los
permisos del concedente).

``users.name`` es **el nombre de Steam** (lo que el login sabe de la cuenta),
``users.avatar_url`` su **foto** (BRIEF H3, validada por ``names.clean_avatar_url``
antes de llegar aquí) y ``steam_name_attempts`` guarda cuándo se preguntó a Steam
por última vez y si el intento **acertó** (``ok``), para no repetirlo antes de
24 h tras un éxito ni antes de 1 h tras un fallo (BRIEF H1 §3, H3 §2). Los dos
añadidos son columnas nuevas con ``ALTER TABLE`` sobre una BD existente
(``init()``); la tabla `users` conserva el resto de su forma de §4. El nombre de
DayZ no se guarda aquí: sale de ``groups.json`` y del ADM
(``Panel.dayz_names``).

Cuentas alternativas de juego (BRIEF H5)
----------------------------------------
``user_alts(steam64, alt_steam64, declared_by, declared_at)`` asocia una cuenta
del panel con sus cuentas de juego secundarias. ``alt_steam64`` es único en toda
la tabla: una cuenta alternativa solo puede estar declarada por una cuenta del
panel. ``add_alt``/``remove_alt`` siguen el mismo contrato transaccional que
``grant``/``revoke`` (una ``BEGIN IMMEDIATE`` con la entrada de auditoría dentro).
``linked_accounts`` devuelve el grupo en los dos sentidos que usa la regla
``panel_while_playing`` (§10): las alternativas declaradas por una cuenta y la
cuenta que la declaró como alternativa.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Callable

from . import audit, identity, perms
from .auditmodel import Actor, AuditEntry, AuditWriter

# Catálogo cerrado de permisos: la fuente de verdad es ``perms.PERMISSIONS`` (SPEC-V3 §4).
PERMISSIONS = perms.PERMISSIONS

# Nombres de auditoría. El vocabulario del resto del panel son verbos sueltos
# («kick», «ban», «reset»), así que aquí van «grant», «revoke», «disable» y
# «enable»; las cuentas alternativas, «alt_add» y «alt_remove».
ACTION_GRANT = "grant"
ACTION_REVOKE = "revoke"
ACTION_DISABLE = "disable"
ACTION_ENABLE = "enable"
ACTION_ALT_ADD = "alt_add"
ACTION_ALT_REMOVE = "alt_remove"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    steam64    TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_login REAL NOT NULL,
    disabled   INTEGER NOT NULL DEFAULT 0,
    avatar_url TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS grants (
    steam64    TEXT NOT NULL,
    perm       TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    granted_at REAL NOT NULL,
    PRIMARY KEY (steam64, perm)
);

CREATE TABLE IF NOT EXISTS grant_vetoes (
    steam64    TEXT NOT NULL,
    perm       TEXT NOT NULL,
    by         TEXT NOT NULL,
    at         REAL NOT NULL,
    PRIMARY KEY (steam64, perm)
);

-- Último intento de perfil de Steam por cuenta (BRIEF H1 §3, H3 §2). Tabla
-- aparte para no tocar el resto de la forma de `users` (§4 la fija):
-- `users.name`/`users.avatar_url` son lo último que dijo Steam y esta guarda
-- cuándo se preguntó y si acertó (`ok`), para no repetirlo antes de 24 h tras
-- un éxito ni antes de 1 h tras un fallo. Se crea con el mismo `init()`
-- (idempotente sobre BD existente).
CREATE TABLE IF NOT EXISTS steam_name_attempts (
    steam64      TEXT PRIMARY KEY,
    attempted_at REAL NOT NULL,
    ok           INTEGER NOT NULL DEFAULT 0
);

-- Cuentas alternativas de juego (BRIEF H5). `alt_steam64` es único: una misma
-- cuenta alternativa solo puede estar declarada por una cuenta del panel.
-- `declared_by` es quien hizo el alta (puede ser otro admin con `perms.grant`).
CREATE TABLE IF NOT EXISTS user_alts (
    steam64     TEXT NOT NULL,
    alt_steam64 TEXT NOT NULL,
    declared_by TEXT NOT NULL,
    declared_at REAL NOT NULL,
    PRIMARY KEY (steam64, alt_steam64),
    UNIQUE (alt_steam64)
);

-- Perfil público de **cualquier** Steam64, tenga o no cuenta en el panel
-- (BRIEF v2.2 §1). `fetched_at` es la hora del último acierto: con
-- `steam_name_attempts` se decide cuándo volver a preguntar (24 h tras un
-- acierto, 1 h tras un fallo). Tabla aparte para no tocar la forma de `users`
-- (§4 la fija): la ficha de un jugador de la foto también tiene nombre y foto.
CREATE TABLE IF NOT EXISTS steam_profiles (
    steam64    TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    fetched_at REAL NOT NULL DEFAULT 0
);
"""

#: Columnas añadidas después de la primera versión de cada tabla (BRIEF H3).
#: `init()` las añade con `ALTER TABLE` sobre una BD ya existente: los perfiles
#: de antes se quedan sin foto (y con `ok = 0`, que se reintenta a la hora).
MIGRATED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("users", "avatar_url", "TEXT NOT NULL DEFAULT ''"),
    ("steam_name_attempts", "ok", "INTEGER NOT NULL DEFAULT 0"),
)


class Denied(PermissionError):
    """La regla de §4, re-evaluada dentro de la transacción, dijo no.

    ``reason`` es el motivo corto de ``perms.can_grant``: la ruta lo devuelve
    tal cual en su 403.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AltInvalid(ValueError):
    """La cuenta alternativa no es válida (Steam64 malo o igual a la propia)."""


class AltTaken(ValueError):
    """La cuenta alternativa ya la declaró otra cuenta del panel (409).

    ``owner`` es la cuenta del panel que la tiene; la ruta solo lo revela a
    quien tenga ``users.view``.
    """

    def __init__(self, owner: str) -> None:
        super().__init__("esa cuenta ya está declarada como alternativa")
        self.owner = owner


def canonical_steam64(value: str | int) -> str:
    """Texto canónico de un Steam64 (``identity.normalize_steam64``, §15).

    Lanza ``identity.IdentityError`` (subclase de ``ValueError``) si no vale.
    """
    return str(identity.normalize_steam64(value))


#: Forma de una cuenta de Steam individual: 17 dígitos y el prefijo de las
#: cuentas de usuario (el mismo patrón que §2 usa para ``owner_steam64``).
#: `\A…\Z`: `$` aceptaría un `\n` final (revisión de Neon, P1 #4).
ALT_STEAM64_RE = re.compile(r"\A7656119[0-9]{10}\Z")

#: Re-evaluación de «quién puede tocar a quién» con la transacción del llamador
#: abierta: ``authorize(conn) -> (ok, motivo)``. Igual que ``Authorizer`` pero sin
#: permiso en juego: las alternativas no conceden nada, solo enlazan cuentas.
Toucher = Callable[[sqlite3.Connection], tuple[bool, str]]


def check_alt_steam64(value: str | int, own: str = "") -> str:
    """Valida una cuenta alternativa y la devuelve canónica (BRIEF H5 §1).

    Tiene que ser un Steam64 de cuenta individual (``7656119XXXXXXXXXX``) y no
    puede ser la propia cuenta del panel. ``AltInvalid`` (400) en otro caso.
    """
    text = str(value if value is not None else "").strip()
    if not ALT_STEAM64_RE.fullmatch(text):
        raise AltInvalid("Steam64 inválido")
    try:
        canonical = canonical_steam64(text)
    except ValueError:
        raise AltInvalid("Steam64 inválido")
    if own and canonical == str(own).strip():
        raise AltInvalid("una cuenta no puede ser su propia alternativa")
    return canonical


#: Re-evaluación de §4 con la conexión de la transacción abierta:
#: ``authorize(conn, perm) -> (ok, motivo)``. Se llama antes de escribir nada.
Authorizer = Callable[[sqlite3.Connection, str], tuple[bool, str]]

# Añade o actualiza la ficha en un solo statement (dos logins simultáneos del
# mismo Steam64 no pueden chocar en el PRIMARY KEY). ``first_seen`` y
# ``disabled`` se conservan; el nombre solo se pisa si llega uno no vacío, para
# que un ADM sin nombre visible no borre el último nombre conocido.
_RECORD_LOGIN_SQL = """
INSERT INTO users (steam64, name, first_seen, last_login, disabled)
VALUES (?, ?, ?, ?, 0)
ON CONFLICT(steam64) DO UPDATE SET
    last_login = excluded.last_login,
    name       = CASE WHEN excluded.name <> '' THEN excluded.name ELSE users.name END
"""


#: Bases (clave de ``audit``) con las tablas ya creadas en este proceso.
_INITIALIZED: set[str] = set()


def _begin(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")


def _migrate(conn: sqlite3.Connection) -> None:
    """Añade las columnas de ``MIGRATED_COLUMNS`` que falten (BD de antes de H3).

    ``ALTER TABLE ... ADD COLUMN`` con ``NOT NULL DEFAULT`` es lo único que
    SQLite deja hacer sin reconstruir la tabla, y basta: las filas existentes
    se quedan con el valor por defecto (sin foto; intento fallido).
    """
    for table, column, declaration in MIGRATED_COLUMNS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def init(db: Path) -> None:
    """Crea ``users``, ``grants``, ``grant_vetoes`` y ``steam_name_attempts`` si faltan.

    Idempotente sobre BD nueva, de V2, de V3 sin vetos y de V3 sin la foto ni el
    resultado del intento (``_migrate``). Una sola vez por proceso, como ``sessions.init``.
    """
    key = audit._db_key(db)
    if key in _INITIALIZED:
        return
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = audit.connect(db)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()
    _INITIALIZED.add(key)


def record_login(db: Path, steam64: str, name: str, now: float) -> None:
    """Alta en el primer login; después actualiza ``last_login`` y el nombre."""
    conn = audit.connect(db)
    try:
        conn.execute(_RECORD_LOGIN_SQL, (steam64, (name or "").strip(), now, now))
        conn.commit()
    finally:
        conn.close()


def get(db: Path, steam64: str) -> dict | None:
    """Ficha del usuario, o ``None`` si nunca entró. ``disabled`` sale como bool."""
    conn = audit.connect(db)
    try:
        row = conn.execute(
            "SELECT steam64, name, first_seen, last_login, disabled, avatar_url "
            "FROM users WHERE steam64 = ?",
            (steam64,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "steam64": row["steam64"],
        "name": row["name"],
        "first_seen": row["first_seen"],
        "last_login": row["last_login"],
        "disabled": bool(row["disabled"]),
        "avatar_url": row["avatar_url"],
    }


def list_users(db: Path) -> list[dict]:
    """Todos los usuarios, por nombre (sin distinguir mayúsculas) y Steam64."""
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT steam64, name, first_seen, last_login, disabled, avatar_url FROM users "
            "ORDER BY name COLLATE NOCASE, steam64"
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "steam64": row["steam64"],
            "name": row["name"],
            "first_seen": row["first_seen"],
            "last_login": row["last_login"],
            "disabled": bool(row["disabled"]),
            "avatar_url": row["avatar_url"],
        }
        for row in rows
    ]


def _remember_chatty_name(
    conn: sqlite3.Connection, steam64: str, source: str, name: str, now: float
) -> None:
    """Upsert en `player_name_history` de Chatty con la conexión del llamador.

    La tabla la crea Chatty (`sgpanel/central/chatty.py`); en una BD sin ella
    (modo password antiguo, tests que no inicializan Chatty) el histórico de
    nicks simplemente no se escribe: esto es un extra, no un requisito.
    """
    try:
        from .central.chatty import normalize_exact

        conn.execute(
            "INSERT INTO player_name_history "
            "(steam64, source, name, name_norm, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(steam64, source, name) "
            "DO UPDATE SET last_seen = excluded.last_seen, name_norm = excluded.name_norm",
            (
                str(steam64),
                str(source),
                str(name),
                normalize_exact(str(name)),
                float(now),
                float(now),
            ),
        )
    except sqlite3.OperationalError:
        return


def record_name_attempt(
    db: Path,
    steam64: str,
    name: str,
    now: float,
    *,
    avatar_url: str = "",
    ok: bool,
) -> None:
    """Anota el intento de perfil de Steam y guarda lo que llegó **solo si acertó**.

    ``ok=False`` (``fetch_steam_profile`` devolvió ``None``: red, 429, XML sin
    nombre) no borra el último nombre ni la última foto conocidos: solo mueve
    la hora del intento y lo marca como fallido, que es lo que lo reintenta a
    la hora (BRIEF H3 §2). ``ok=True`` guarda el nombre si llegó no vacío y la
    foto tal cual la dio Steam (``""`` si el perfil no trae ``<avatarMedium>``),
    de forma que un cambio de foto o su retirada se ven en el panel. Sin fila en
    ``users`` no hay nada que renombrar, pero el intento se registra igual.

    BRIEF v2.2 §1: un acierto se guarda siempre en ``steam_profiles``, tenga o
    no esa cuenta fila en ``users`` (es lo que da nombre y foto a un jugador de
    la foto sin cuenta del panel). Si la tiene, ``users`` se sigue actualizando
    como siempre. Un fallo no toca ninguna de las dos: lo último bueno se queda.
    """
    conn = audit.connect(db)
    try:
        conn.execute(
            "INSERT INTO steam_name_attempts (steam64, attempted_at, ok) VALUES (?, ?, ?) "
            "ON CONFLICT(steam64) DO UPDATE SET "
            "attempted_at = excluded.attempted_at, ok = excluded.ok",
            (steam64, float(now), 1 if ok else 0),
        )
        if ok:
            cleaned = (name or "").strip()
            if cleaned:
                conn.execute("UPDATE users SET name = ? WHERE steam64 = ?", (cleaned, steam64))
                conn.execute(
                    "INSERT INTO steam_profiles (steam64, name, avatar_url, fetched_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(steam64) DO UPDATE SET "
                    "name = excluded.name, avatar_url = excluded.avatar_url, "
                    "fetched_at = excluded.fetched_at",
                    (
                        steam64,
                        cleaned,
                        (avatar_url or "").strip(),
                        float(now),
                    ),
                )
                # Chatty (PLAN-BASE §4): cada nombre que confirma Steam queda en el
                # histórico de nicks. El anterior conserva su `last_seen` porque la
                # clave es `(steam64, source, name)`; así la alerta puede cruzar el
                # nick pasado aunque el jugador ya se haya renombrado.
                _remember_chatty_name(conn, steam64, "steam", cleaned, float(now))
            conn.execute(
                "UPDATE users SET avatar_url = ? WHERE steam64 = ?",
                ((avatar_url or "").strip(), steam64),
            )
        conn.commit()
    finally:
        conn.close()


def steam_profile(db: Path, steam64: str) -> dict | None:
    """Perfil de Steam guardado de un Steam64, o ``None`` si nunca se acertó.

    Cualquier Steam64 vale, tenga o no cuenta en el panel (BRIEF v2.2 §1).
    ``fetched_at`` es la hora del último acierto. En una BD sin la tabla, ``None``.
    """
    conn = audit.connect(db)
    try:
        row = conn.execute(
            "SELECT steam64, name, avatar_url, fetched_at FROM steam_profiles "
            "WHERE steam64 = ?",
            (str(steam64 or ""),),
        ).fetchone()
    except sqlite3.OperationalError:  # BD anterior a `steam_profiles`
        return None
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "steam64": row["steam64"],
        "name": row["name"],
        "avatar_url": row["avatar_url"],
        "fetched_at": float(row["fetched_at"]),
    }


def steam_profile_map(db: Path) -> dict[str, dict]:
    """``steam64 -> {name, avatar_url, fetched_at}`` de todos los perfiles guardados.

    Una sola lectura para el central (``Central.steam_profiles``). Sin la tabla
    (BD anterior) o sin poder leerla, ``{}``.
    """
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT steam64, name, avatar_url, fetched_at FROM steam_profiles"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {
        str(row["steam64"]): {
            "name": str(row["name"] or ""),
            "avatar_url": str(row["avatar_url"] or ""),
            "fetched_at": float(row["fetched_at"]),
        }
        for row in rows
    }


def name_attempt_states(db: Path) -> dict[str, tuple[float, bool]]:
    """``steam64 -> (hora del último intento, acertó)``; vacío si nunca.

    ``names.due_records`` decide con esto el plazo (24 h tras un éxito, 1 h tras
    un fallo). ``name_attempts`` es la vista de solo horas que ya usaban otros
    consumidores.
    """
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT steam64, attempted_at, ok FROM steam_name_attempts"
        ).fetchall()
    finally:
        conn.close()
    return {row["steam64"]: (float(row["attempted_at"]), bool(row["ok"])) for row in rows}


def name_attempts(db: Path) -> dict[str, float]:
    """``steam64 -> hora del último intento`` de perfil de Steam (vacío si nunca)."""
    return {steam64: at for steam64, (at, _ok) in name_attempt_states(db).items()}


def grants_of(db: Path, steam64: str) -> frozenset[str]:
    """Permisos concedidos en la base, tal cual. Se leen en cada petición (§4)."""
    conn = audit.connect(db)
    try:
        rows = conn.execute("SELECT perm FROM grants WHERE steam64 = ?", (steam64,)).fetchall()
    finally:
        conn.close()
    return frozenset(row["perm"] for row in rows)


def grants_map(db: Path) -> dict[str, frozenset[str]]:
    """``steam64 -> permisos concedidos`` de todas las cuentas, en una consulta (para la lista)."""
    conn = audit.connect(db)
    try:
        rows = conn.execute("SELECT steam64, perm FROM grants").fetchall()
    finally:
        conn.close()
    granted: dict[str, set[str]] = {}
    for row in rows:
        granted.setdefault(row["steam64"], set()).add(row["perm"])
    return {steam64: frozenset(found) for steam64, found in granted.items()}


def has_veto(db: Path, steam64: str, perm: str) -> bool:
    """¿El dueño revocó antes ``perm`` a esa cuenta (§4)? Se lee en cada petición."""
    conn = audit.connect(db)
    try:
        row = conn.execute(
            "SELECT 1 FROM grant_vetoes WHERE steam64 = ? AND perm = ?", (steam64, perm)
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def has_veto_in_tx(conn: sqlite3.Connection, steam64: str, perm: str) -> bool:
    """Igual que ``has_veto``, con la conexión de la transacción del llamador (sin commit)."""
    row = conn.execute(
        "SELECT 1 FROM grant_vetoes WHERE steam64 = ? AND perm = ?", (steam64, perm)
    ).fetchone()
    return row is not None


def _check(authorize: Authorizer | None, conn: sqlite3.Connection, perm: str) -> None:
    """Aplica la re-evaluación de §4 con la transacción abierta; si dice no, ``Denied``."""
    if authorize is None:
        return
    ok, reason = authorize(conn, perm)
    if not ok:
        raise Denied(reason)


def grant(
    db: Path,
    steam64: str,
    perm: str,
    actor: Actor,
    now: float,
    write: AuditWriter,
    *,
    by_owner: bool = False,
    authorize: Authorizer | None = None,
) -> None:
    """Concede ``perm`` de forma idempotente, auditado en la misma transacción.

    Un segundo ``grant`` del mismo permiso no cambia nada: se conserva
    ``granted_by``/``granted_at`` del primero y la entrada de auditoría lo dice.

    ``by_owner`` dice que concede un dueño: ese es quien levanta el veto que
    hubiera de una revocación anterior (§4). ``authorize`` es la regla de §4
    re-evaluada dentro de la transacción; ver ``Authorizer``.
    """
    if perm not in PERMISSIONS:
        raise ValueError(f"permiso desconocido: {perm!r}")
    conn = audit.connect(db)
    try:
        _begin(conn)
        _check(authorize, conn, perm)
        existing = conn.execute(
            "SELECT 1 FROM grants WHERE steam64 = ? AND perm = ?", (steam64, perm)
        ).fetchone()
        conn.execute(
            "INSERT INTO grants (steam64, perm, granted_by, granted_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(steam64, perm) DO NOTHING",
            (steam64, perm, actor.steam64, now),
        )
        if by_owner:
            conn.execute("DELETE FROM grant_vetoes WHERE steam64 = ? AND perm = ?", (steam64, perm))
        detail = f"perm={perm}" + ("" if existing is None else " already=1")
        write(conn, AuditEntry(ACTION_GRANT, actor, target=steam64, detail=detail))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def revoke(
    db: Path,
    steam64: str,
    perm: str,
    actor: Actor,
    now: float,
    write: AuditWriter,
    *,
    by_owner: bool = False,
    authorize: Authorizer | None = None,
) -> bool:
    """Retira ``perm``. ``True`` solo si había algo que retirar.

    ``by_owner`` dice que revoca un dueño: entonces queda un veto
    ``grant_vetoes(steam64, perm, by, at)`` y solo un dueño podrá volver a
    concederlo (§4). El veto y su auditoría se escriben aunque la concesión ya
    no exista (hallazgo 3 de la ronda 2 de Sol); la revocación de un delegado no
    deja veto y, si no había fila, no audita nada.
    """
    conn = audit.connect(db)
    try:
        _begin(conn)
        _check(authorize, conn, perm)
        cursor = conn.execute("DELETE FROM grants WHERE steam64 = ? AND perm = ?", (steam64, perm))
        removed = cursor.rowcount > 0
        if by_owner:
            # Hallazgo 3 de la ronda 2 de Sol: la revocación explícita de un dueño
            # veta aunque la concesión ya no existiera (un delegado pudo retirarla
            # antes); si no se registrara, ese delegado podría devolverla.
            conn.execute(
                "INSERT INTO grant_vetoes (steam64, perm, by, at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(steam64, perm) DO UPDATE SET by = excluded.by, at = excluded.at",
                (steam64, perm, actor.steam64, now),
            )
        if removed or by_owner:
            detail = f"perm={perm}" + ("" if removed else " absent=1")
            write(conn, AuditEntry(ACTION_REVOKE, actor, target=steam64, detail=detail))
        conn.commit()
        return removed
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_disabled(
    db: Path,
    steam64: str,
    disabled: bool,
    actor: Actor,
    now: float,
    write: AuditWriter,
    close_sessions: Callable[[sqlite3.Connection, str, float], int],
) -> None:
    """Marca ``disabled`` y, al deshabilitar, cierra las sesiones vivas en la misma transacción.

    ``close_sessions(conn, steam64, now)`` recibe la conexión abierta: el
    integrador le pasa un cierre ligado a ``reason="disabled"`` y a este mismo
    escritor (``sessions.close_all_in_tx``). Devuelve cuántas cerró, que va en el
    detalle de la auditoría. Un Steam64 sin ficha es un error (``KeyError``):
    ``disabled`` solo tiene sentido sobre un usuario que existe.
    """
    conn = audit.connect(db)
    try:
        _begin(conn)
        row = conn.execute("SELECT disabled FROM users WHERE steam64 = ?", (steam64,)).fetchone()
        if row is None:
            raise KeyError(f"usuario desconocido: {steam64}")
        was_disabled = bool(row["disabled"])
        conn.execute(
            "UPDATE users SET disabled = ? WHERE steam64 = ?", (1 if disabled else 0, steam64)
        )
        closed = 0
        if disabled:
            closed = int(close_sessions(conn, steam64, now))
        detail = f"disabled={int(disabled)} sessions_closed={closed}"
        if was_disabled == bool(disabled):
            detail += " noop=1"
        action = ACTION_DISABLE if disabled else ACTION_ENABLE
        write(conn, AuditEntry(action, actor, target=steam64, detail=detail))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# -- cuentas alternativas de juego (BRIEF H5) --------------------------------
#
# Lecturas: `alts_of`/`alt_map` (lo que una cuenta declaró), `alt_owner` (quién
# declaró una alternativa), `linked_accounts`/`link_map` (el grupo en los dos
# sentidos que usa `panel_while_playing`, §10). Mutaciones: `add_alt` y
# `remove_alt`, con el mismo contrato transaccional que `grant`/`revoke`.


def alts_of(db: Path, steam64: str) -> tuple[str, ...]:
    """Alternativas que declaró esa cuenta del panel, ordenadas (sin repetidos).

    Sin tabla `user_alts` (BD anterior a ``init``) no hay alternativas: vacío.
    """
    own = str(steam64 or "").strip()
    if not own:
        return ()
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT alt_steam64 FROM user_alts WHERE steam64 = ? ORDER BY alt_steam64", (own,)
        ).fetchall()
    except sqlite3.OperationalError:
        return ()
    finally:
        conn.close()
    return tuple(str(row["alt_steam64"]) for row in rows)


def alt_map(db: Path) -> dict[str, tuple[str, ...]]:
    """``steam64 -> alternativas declaradas`` de todas las cuentas, en una lectura."""
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT steam64, alt_steam64 FROM user_alts ORDER BY steam64, alt_steam64"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    out: dict[str, list[str]] = {}
    for row in rows:
        out.setdefault(str(row["steam64"]), []).append(str(row["alt_steam64"]))
    return {steam64: tuple(alts) for steam64, alts in out.items()}


def alt_owner(db: Path, alt_steam64: str) -> str | None:
    """Cuenta del panel que declaró esa alternativa, o ``None`` si no está declarada."""
    conn = audit.connect(db)
    try:
        row = conn.execute(
            "SELECT steam64 FROM user_alts WHERE alt_steam64 = ?", (str(alt_steam64),)
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    return None if row is None else str(row["steam64"])


def linked_accounts(db: Path, steam64: str) -> frozenset[str]:
    """Grupo de §10 en los dos sentidos: alternativas declaradas y quien la declaró.

    Devuelve las **demás** cuentas del grupo (la propia no va): con la sesión del
    panel de A, el grupo es ``{A} | linked_accounts(A)``. Una cuenta que declaró a
    A como alternativa también juega «como A» (BRIEF H5 §3).
    """
    own = str(steam64 or "").strip()
    if not own:
        return frozenset()
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT alt_steam64 AS other FROM user_alts WHERE steam64 = ? "
            "UNION SELECT steam64 AS other FROM user_alts WHERE alt_steam64 = ?",
            (own, own),
        ).fetchall()
    except sqlite3.OperationalError:
        return frozenset()
    finally:
        conn.close()
    return frozenset(
        str(row["other"]) for row in rows if str(row["other"]) and str(row["other"]) != own
    )


def link_map(db: Path) -> dict[str, frozenset[str]]:
    """Grupo de §10 para **todas** las cuentas de una sola lectura (sin la propia).

    Lo usa el ciclo de la regla. Si la lectura falla (`OperationalError`), la
    excepción sube y el ciclo **no se evalúa**: un mapa vacío silencioso cerraría
    incidencias en curso como si las alternativas ya no existieran, y «no se
    sabe» no es «no hay» (§10; revisión de Sol R1). El sondeo de reglas ya
    ignora un ciclo con error de SQLite y lo reintenta en el siguiente.
    """
    conn = audit.connect(db)
    try:
        rows = conn.execute("SELECT steam64, alt_steam64 FROM user_alts").fetchall()
    finally:
        conn.close()
    links: dict[str, set[str]] = {}
    for row in rows:
        account = str(row["steam64"])
        alt = str(row["alt_steam64"])
        if not account or not alt or account == alt:
            continue
        links.setdefault(account, set()).add(alt)
        links.setdefault(alt, set()).add(account)
    return {steam64: frozenset(alts) for steam64, alts in links.items()}


def _check_touch(authorize: Toucher | None, conn: sqlite3.Connection) -> None:
    """Re-evaluación de «quién puede tocar a quién» dentro de la transacción."""
    if authorize is None:
        return
    ok, reason = authorize(conn)
    if not ok:
        raise Denied(reason)


def add_alt(
    db: Path,
    steam64: str,
    alt_steam64: str,
    actor: Actor,
    now: float,
    write: AuditWriter,
    *,
    authorize: Toucher | None = None,
) -> bool:
    """Declara una cuenta alternativa. ``True`` solo si la insertó ahora.

    Reglas de §1 del encargo: Steam64 válido (``AltInvalid`` → 400), nunca la
    propia cuenta, y una alternativa solo puede estar declarada por una cuenta
    del panel (``AltTaken`` → 409; la ruta decide si revela de quién es). Repetir
    el alta de la misma pareja es idempotente: se conserva ``declared_by``/
    ``declared_at`` del primero y la auditoría lo dice (``already=1``), igual que
    ``grant``. ``UNIQUE(alt_steam64)`` es la última palabra ante una carrera: dos
    ``BEGIN IMMEDIATE`` van en serie, y si aun así choca, se convierte en
    ``AltTaken``.
    """
    own = str(steam64 or "").strip()
    if not ALT_STEAM64_RE.fullmatch(own):
        raise AltInvalid("cuenta del panel inválida")
    alt = check_alt_steam64(alt_steam64, own)
    conn = audit.connect(db)
    try:
        _begin(conn)
        _check_touch(authorize, conn)
        existing = conn.execute(
            "SELECT steam64 FROM user_alts WHERE alt_steam64 = ?", (alt,)
        ).fetchone()
        if existing is not None and str(existing["steam64"]) != own:
            raise AltTaken(str(existing["steam64"]))
        added = existing is None
        if added:
            try:
                conn.execute(
                    "INSERT INTO user_alts (steam64, alt_steam64, declared_by, declared_at) "
                    "VALUES (?, ?, ?, ?)",
                    (own, alt, actor.steam64, float(now)),
                )
            except sqlite3.IntegrityError:
                row = conn.execute(
                    "SELECT steam64 FROM user_alts WHERE alt_steam64 = ?", (alt,)
                ).fetchone()
                raise AltTaken("" if row is None else str(row["steam64"]))
        detail = f"alt={alt}" + ("" if added else " already=1")
        write(conn, AuditEntry(ACTION_ALT_ADD, actor, target=own, detail=detail))
        conn.commit()
        return added
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def remove_alt(
    db: Path,
    steam64: str,
    alt_steam64: str,
    actor: Actor,
    now: float,
    write: AuditWriter,
    *,
    authorize: Toucher | None = None,
) -> bool:
    """Da de baja una cuenta alternativa. ``True`` solo si había algo que quitar.

    Como ``revoke`` con una concesión inexistente: si no estaba declarada, no se
    audita nada (no hay baja). La baja solo puede quitarla la cuenta que la
    declaró: el ``DELETE`` va por ``(steam64, alt_steam64)``.
    """
    own = str(steam64 or "").strip()
    alt = str(alt_steam64 or "").strip()
    if not own or not alt:
        return False
    conn = audit.connect(db)
    try:
        _begin(conn)
        _check_touch(authorize, conn)
        cursor = conn.execute(
            "DELETE FROM user_alts WHERE steam64 = ? AND alt_steam64 = ?", (own, alt)
        )
        removed = cursor.rowcount > 0
        if removed:
            write(conn, AuditEntry(ACTION_ALT_REMOVE, actor, target=own, detail=f"alt={alt}"))
        conn.commit()
        return removed
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
