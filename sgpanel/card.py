"""Ficha única del jugador (SPEC-V3 §8).

Un solo contrato para `GET /api/me/card` y `GET /api/players/{steam64}/card`.
El servidor **omite** los bloques que la sesión no puede ver y no encola nada al
mod: el equipo sale siempre de la foto guardada (`sources/inventorysource.read_photo`
—StorageLogger primero, SimpleGroup después— o la última de `inventory_photos`),
nunca de una orden `inventory_snapshot`.

Decisiones de este módulo (las que la spec deja abiertas):

- **Nada tumba la ficha.** Cada fuente (`players.db`, ADM persistido, foto,
  grupos, incidencias, auditoría) va dentro de su propio `try`: si falla, su
  campo va a `None` (o el bloque se queda vacío) y el resto se sirve igual.
- **`online` sin fuente = `None`.** El llamador puede pasar `online=True/False`
  si ya lo sabe (RCon, autoridad cuando responde). Si no, se deriva del ADM
  persistido mirando **solo la generación vigente** (§9): la generación vigente
  es la del último evento guardado. Sin eventos, o si el UID no aparece en esa
  generación, es `None` («no se sabe»), que no es lo mismo que `False`.
- **Posiciones ajenas.** `last_disconnect.pos` de otro jugador solo con
  `map.view`; sin él, `pos` va a `null` (§8, council). Lo mismo dentro de la
  foto: `equipment.items` se sirve sin `player.pos` ni ninguna otra `pos` /
  `position` (hallazgo 6 de la revisión de Sol: una foto de desconexión dice
  dónde dejó el cuerpo un tercero). La posición que aporta la foto cuando el
  ADM no tiene desconexión también se anula.
- **Incidencias.** `admin.incidents` sale de `incidents.project`, la proyección
  única de §7: sin `audit.view` no viaja la evidencia de `panel_while_playing`
  ni el actor completo de `closed_by` (nombre o `system`) — los mismos campos
  que filtra la bandeja.
- **Equipo ajeno.** El bloque `equipment` de un tercero exige `inventory.view`
  (§7: «foto en vivo de un jugador»); el del propio jugador va siempre. Para
  otro jugador se lee la **foto guardada**, nunca una orden al mod.
- **`stale`.** `True` si la foto tiene más de 7 días, o si `players.db` dice que
  el personaje está muerto (`Alive = 0`) y la foto se tomó con el jugador vivo
  (la muerte es posterior a la foto). No hay hora de muerte persistida en V3
  (§9 solo guarda `connected`/`disconnected`); si V3d la añade, esta regla se
  puede afinar sin cambiar el contrato.
- **`last_disconnect.source`.** `adm` si hay desconexión en el ADM persistido
  (con su posición); si no, `snapshot` (hora de la foto guardada, que el mod
  escribe al desconectar; posición del `player.pos` de la foto).
- **`group` / `stats` / `last_disconnect` / `equipment` sin dato = `null`.**
  Son bloques que no dependen de permisos (o cuyo permiso ya se comprobó):
  `null` dice «no hay dato», mientras que un bloque ausente dice «no lo puedes
  ver» (los sensibles: `admin`).
- **Identidad.** El UID del motor sale de `identity.steam64_to_uid`
  (sgpanel/identity.py:35). `groups.json` guarda el Steam64 en `m_PlayerUID`
  (m_GetPlainId, sgpanel/sources/adminqueue.py:61-63), así que el grupo se busca
  por Steam64; además se aceptan miembros cuyo UID resuelva por `uid_map` a
  este Steam64 — así también se abre la ficha de un jugador que no está en
  `groups.json` (su `uid_map` lo puso el productor del ADM).
- En las consultas a `uid_map` se lee con SQL directo en vez de
  `identitymap.steam64_for`: esa función llama a `identitymap.init` y una
  lectura de la ficha no debe crear tablas (misma conexión que `audit.connect`).
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from . import audit, identity, incidents, inventory
from .config import STEAM64_RE, Config
from .deps import Principal
from .sources import admstore
from .sources import groups as groups_source
from .sources import inventorysource, playersdb

#: §8: la foto deja de ser fiable a los 7 días.
STALE_AFTER_SECONDS = 7 * 86400.0
#: Corte del recorrido de `scrub_positions`: por encima, contenedor vacío.
MAX_PROJECTION_DEPTH = inventory.MAX_JSON_DEPTH
#: Ventana de `stats_30d` y de `build_blocked_30d`.
STATS_WINDOW_SECONDS = 30 * 86400.0
#: Cuántas filas de historial devuelve cada lista de `admin`.
HISTORY_LIMIT = 50
#: Cuántas incidencias se miran para filtrar las del jugador.
INCIDENTS_SCAN_LIMIT = 500

#: `actions` de §8, en el orden del ejemplo, con el permiso que las habilita.
ACTIONS: tuple[tuple[str, str], ...] = (
    ("players.kick", "kick"),
    ("players.ban", "ban"),
    ("players.reset", "reset"),
    ("inventory.view", "inventory.snapshot"),
    ("inventory.edit", "inventory.edit"),
)


# -- utilidades -------------------------------------------------------------


def _iso(stamp: float | None) -> str | None:
    """Epoch -> `2026-12-10T12:03:26Z` (forma literal de §8)."""
    if stamp is None:
        return None
    return dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(value: Any) -> float | None:
    """Hora de una foto: epoch, ISO 8601 (sin zona = UTC) o `None`."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        iso = text[:-1] + "+00:00" if text[-1:] in ("Z", "z") else text
        try:
            parsed = dt.datetime.fromisoformat(iso)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    return None


def taken_at_epoch(value: Any) -> float | None:
    """Fecha de una foto (epoch o ISO 8601) -> epoch UTC, o `None`."""
    return _epoch(value)


def _uid_for(steam64: str) -> str | None:
    try:
        return identity.steam64_to_uid(steam64)
    except (identity.IdentityError, ValueError):
        return None


def _steam64_for_uid(db: Path, uid: str) -> str | None:
    """Inversa por `uid_map` (solo lectura; no crea la tabla)."""
    if not uid:
        return None
    conn = audit.connect(db)
    try:
        row = conn.execute("SELECT steam64 FROM uid_map WHERE uid = ?", (uid,)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return str(row["steam64"]) if row is not None else None


def _latest_generation(db: Path) -> str | None:
    """Generación vigente del ADM persistido: la del último evento guardado."""
    conn = audit.connect(db)
    try:
        row = conn.execute(
            "SELECT generation FROM adm_events ORDER BY at DESC, id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return str(row["generation"]) if row is not None else None


def _count_of_payload(raw: Any) -> int:
    """`count` de un evento `build_blocked` (1 si no viene o no cuadra)."""
    try:
        doc = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return 1
    value = doc.get("count", 1) if isinstance(doc, dict) else 1
    if isinstance(value, bool):
        return 1
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return 1


# -- fuentes ----------------------------------------------------------------


def _alive(cfg: Config, uid: str | None) -> bool | None:
    """`players.db.Alive`; `None` si no hay fila o la fuente falla."""
    if not uid:
        return None
    try:
        rows = playersdb.list_players(cfg.dayz.players_db)
    except (playersdb.PlayerDbError, OSError):
        return None
    row = rows.get(uid)
    return None if row is None else bool(row.alive)


def _online(db: Path, uid: str | None, given: bool | None) -> bool | None:
    """`online` de §8: lo inyectado manda; si no, la generación vigente del ADM."""
    if given is not None:
        return bool(given)
    if not uid:
        return None
    try:
        generation = _latest_generation(db)
        if not generation:
            return None
        state = admstore.last_state(db, uid, generation)
    except (sqlite3.Error, OSError):
        return None
    if state is None:
        return None
    return state == "connected"


def _photo(cfg: Config, db: Path, steam64: str) -> dict[str, Any] | None:
    """Foto guardada del jugador: `{doc, count, taken_at, source, source_mod, truncated}`.

    Primero la que deja el mod en el perfil, con la prioridad del BRIEF v2.1 §1:
    StorageLogger y después SimpleGroup (`inventorysource.read_photo`), así el
    panel local también tiene inventario con el SimpleGroup nuevo. Si no hay
    ninguna, la última de `inventory_photos` (V2b). Nunca pide nada al mod.
    """
    profile = cfg.dayz.profile_dir
    if profile is not None:
        try:
            doc, source_mod = inventorysource.read_photo(profile, steam64)
            if doc is not None:
                # `read_photo` ya validó: se recuenta sin fiarse del documento.
                count = inventory.validate_snapshot(doc)
                return {
                    "doc": doc,
                    "count": count,
                    "taken_at": _epoch(doc.get("taken_at")),
                    "source": _source_of(doc),
                    "source_mod": source_mod,
                    "truncated": doc.get("truncated") is True,
                }
        except inventory.SnapshotDataError:
            pass
        except Exception:  # noqa: BLE001 - la ficha no se cae por la foto
            pass

    try:
        row = audit.latest_inventory_photo(db, steam64)
    except (sqlite3.Error, OSError):
        return None
    if row is None:
        return None
    data = row.get("data")
    if not isinstance(data, dict):
        return None
    try:
        count = inventory.validate_snapshot(data)
    except inventory.SnapshotDataError:
        return None
    taken = _epoch(data.get("taken_at"))
    if taken is None:
        taken = float(row["at"]) if row.get("at") is not None else None
    return {
        "doc": data,
        "count": count,
        "taken_at": taken,
        "source": "live" if row.get("source") == "live" else "disconnect",
        # La foto de la BD no recuerda el canal del que vino.
        "source_mod": None,
        "truncated": data.get("truncated") is True,
    }


def _source_of(doc: dict[str, Any]) -> str:
    """`disconnect` | `live` (únicos valores de §8; la foto de desconexión es la norma)."""
    raw = doc.get("source") if isinstance(doc, dict) else None
    return "live" if raw == "live" else "disconnect"


def _position(doc: dict[str, Any]) -> list[float] | None:
    player = doc.get("player") if isinstance(doc, dict) else None
    pos = player.get("pos") if isinstance(player, dict) else None
    if isinstance(pos, list) and len(pos) == 3 and all(isinstance(part, (int, float)) for part in pos):
        return [float(part) for part in pos]
    return None


def scrub_positions(value: Any) -> Any:
    """Copia de la foto sin ninguna posición (`pos`/`position`, a cualquier profundidad).

    Hasta V3d el único campo con coordenadas del documento validado es
    `player.pos`; el recorrido es defensivo porque la foto admite claves extra
    que el mod puede añadir (un vehículo, por ejemplo). Es la proyección ÚNICA
    de la foto: la usa la ficha (`_equipment`) y las respuestas de los POST de
    inventario (ronda 2 de Sol, hallazgo P1), para que las coordenadas de un
    tercero no viajen por ninguna de las dos vías.

    La copia se corta a `MAX_PROJECTION_DEPTH` niveles (revisión de Neon, P1
    #6): una foto manipulada con 900 niveles ya no puede provocar un
    `RecursionError` (ni un 500) en esta ruta. Lo que queda por debajo del
    corte se sirve como contenedor vacío, nunca como excepción.
    """
    return _scrub(value, 0)


def _scrub(value: Any, depth: int) -> Any:
    if isinstance(value, dict):
        if depth >= MAX_PROJECTION_DEPTH:
            return {}
        return {
            key: _scrub(inner, depth + 1)
            for key, inner in value.items()
            if key not in ("pos", "position")
        }
    if isinstance(value, list):
        if depth >= MAX_PROJECTION_DEPTH:
            return []
        return [_scrub(item, depth + 1) for item in value]
    return value


def _equipment(
    photo: dict[str, Any] | None,
    alive: bool | None,
    now: float,
    *,
    hide_position: bool = False,
) -> dict[str, Any] | None:
    """Bloque `equipment` de §8, con `stale` por antigüedad y por muerte.

    `hide_position` (ficha ajena sin `map.view`, hallazgo 6 de Sol) sirve la
    foto sin sus posiciones: el `player.pos` de una foto de desconexión dice
    dónde dejó el cuerpo un tercero.
    """
    if photo is None:
        return None
    taken_at = photo["taken_at"]
    stale = taken_at is not None and (now - float(taken_at)) > STALE_AFTER_SECONDS
    doc = photo["doc"]
    player = doc.get("player") if isinstance(doc, dict) else None
    photo_alive = player.get("alive") if isinstance(player, dict) else None
    if alive is False and photo_alive is True:
        # La foto es anterior a la muerte conocida: ya no representa el cuerpo.
        stale = True
    items = scrub_positions(doc) if hide_position else doc
    return {
        "taken_at": _iso(taken_at),
        "source": photo["source"],
        # De qué mod viene la foto guardada (`storagelogger`, `simplegroup`) o
        # None si salió de `inventory_photos`, que no recuerda el canal.
        "source_mod": photo.get("source_mod"),
        "stale": bool(stale),
        "truncated": bool(photo["truncated"]),
        "items": items,
        "count": photo["count"] if photo["count"] is not None else 0,
    }


def _last_disconnect(
    db: Path,
    uid: str | None,
    photo: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """`last_disconnect` de §8 con su `source` (`adm` | `snapshot`)."""
    if uid:
        try:
            found = admstore.last_disconnect(db, uid)
        except (sqlite3.Error, OSError):
            found = None
        if found is not None:
            return {"at": found.get("at"), "pos": found.get("pos"), "source": "adm"}
    if photo is not None and photo["taken_at"] is not None:
        return {
            "at": _iso(photo["taken_at"]),
            "pos": _position(photo["doc"]),
            "source": "snapshot",
        }
    return None


def _group(
    cfg: Config, db: Path, steam64: str, uid: str | None
) -> tuple[dict[str, Any] | None, str]:
    """Bloque `group` y nombre del miembro, buscando por Steam64 o por UID."""
    try:
        state = groups_source.read_groups(cfg.dayz.profile_dir)
    except Exception:  # noqa: BLE001 - groups.json corrupto no tumba la ficha
        return None, ""
    if not state.readable:
        return None, ""
    targets = {value for value in (steam64, uid) if value}
    for group in state.groups:
        for member in group.members:
            if member.uid in targets or (
                len(member.uid) != 17 and _steam64_for_uid(db, member.uid) == steam64
            ):
                block = {
                    "id": group.id,
                    "name": group.name,
                    "role": group.role(member.uid) or "member",
                    "tier": int(group.tier),
                }
                return block, member.name
    return None, ""


def _stats(db: Path, uid: str | None, now: float) -> dict[str, Any] | None:
    if not uid:
        return None
    try:
        return admstore.stats(db, uid, now)
    except (sqlite3.Error, OSError):
        return None


def _player_incidents(
    db: Path, principal: Principal, steam64: str, uid: str | None
) -> list[dict[str, Any]]:
    """Incidencias del jugador, de la más reciente a la más antigua (§8).

    La forma de cada una sale de `incidents.project` (proyección única, §7):
    sin `audit.view` no viaja la evidencia de `panel_while_playing` ni el actor
    completo de `closed_by`.
    """
    targets = {value for value in (steam64, uid) if value}
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            f"SELECT {audit.INCIDENT_COLUMNS} FROM incidents"
            " WHERE entity_kind = 'player' ORDER BY id DESC LIMIT ?",
            (INCIDENTS_SCAN_LIMIT,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()

    found: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        key = str(item.get("entity_key") or "")
        value = key.split(":", 1)[1].split("@", 1)[0] if ":" in key else key
        if value not in targets and (
            len(value) == 17 or _steam64_for_uid(db, value) != steam64
        ):
            continue
        try:
            item["evidence"] = json.loads(item.get("evidence") or "{}")
        except (TypeError, ValueError):
            item["evidence"] = {}
        found.append(incidents.project(item, principal, db=db))
        if len(found) >= HISTORY_LIMIT:
            break
    return found


def _build_blocked(db: Path, steam64: str, uid: str | None, now: float) -> int:
    """Suma de `build_blocked` del jugador en los últimos 30 días (§8)."""
    targets = {value for value in (steam64, uid) if value}
    try:
        rows = audit.events_of_type(
            db, "build_blocked", since=now - STATS_WINDOW_SECONDS, limit=10_000
        )
    except (sqlite3.Error, OSError):
        return 0
    total = 0
    for row in rows:
        if str(row.get("uid") or "") in targets:
            total += _count_of_payload(row.get("payload"))
    return total


def _inventory_ops(db: Path, steam64: str) -> list[dict[str, Any]]:
    """Últimas órdenes de inventario de este jugador (`inventory_ops`)."""
    conn = audit.connect(db)
    try:
        rows = conn.execute(
            "SELECT id, order_id, at, finished, action, result, object_count,"
            " item_type, net, item_path, detail FROM inventory_ops"
            " WHERE steam64 = ? ORDER BY id DESC LIMIT ?",
            (steam64, HISTORY_LIMIT),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["at_iso"] = _iso(item.get("at"))
        item["finished_iso"] = _iso(item.get("finished"))
        out.append(item)
    return out


def _admin(
    db: Path,
    principal: Principal,
    steam64: str,
    uid: str | None,
    now: float,
) -> dict[str, Any] | None:
    """Bloque `admin` de §8: cada clave solo con su permiso; sin ninguno, no hay bloque."""
    block: dict[str, Any] = {}
    if principal.has("incidents.view"):
        block["incidents"] = _player_incidents(db, principal, steam64, uid)
        block["build_blocked_30d"] = _build_blocked(db, steam64, uid, now)
    if principal.has("audit.view"):
        try:
            block["admin_actions"] = audit.query(db, steam64=steam64, limit=HISTORY_LIMIT)
        except (sqlite3.Error, OSError, ValueError):
            block["admin_actions"] = []
    if principal.has("inventory.view"):
        block["inventory_ops"] = _inventory_ops(db, steam64)
    return block or None


# -- contrato ---------------------------------------------------------------


def build(
    cfg: Config,
    db: Path,
    principal: Principal,
    steam64: str,
    now: float,
    *,
    online: bool | None = None,
) -> dict:
    """Ficha de `steam64` vista por `principal` (SPEC-V3 §8, JSON exacto).

    `now` se inyecta; `online` solo si el llamador ya lo sabe (RCon). Lanza
    `identity.IdentityError` si el Steam64 no es un número válido: las rutas lo
    validan antes de llamar.
    """
    now = float(now)
    steam = str(steam64).strip()
    identity.normalize_steam64(steam)  # fail-fast: 400 en la ruta
    uid = _uid_for(steam)
    is_self = bool(steam) and steam == str(principal.steam64 or "").strip()
    sees_map = principal.has("map.view")
    sees_inventory = principal.has("inventory.view")

    alive = _alive(cfg, uid)
    photo = _photo(cfg, db, steam)
    # Equipo ajeno: bloque que la sesión no puede ver (§7, inventory.view) → omitido.
    sees_equipment = is_self or sees_inventory

    last_disconnect = _last_disconnect(db, uid, photo)
    if last_disconnect is not None and not is_self and not sees_map:
        last_disconnect["pos"] = None  # posiciones ajenas: solo con map.view

    group, member_name = _group(cfg, db, steam, uid)
    stats = _stats(db, uid, now)

    name = ""
    if is_self:
        name = str(principal.name or "")
    if not name:
        name = member_name
    if not name and stats and stats.get("names"):
        name = str(stats["names"][0])

    card: dict[str, Any] = {
        "steam64": steam,
        "uid": uid,
        "name": name,
        "self": is_self,
        "alive": alive,
        "online": _online(db, uid, online),
        "last_disconnect": last_disconnect,
    }
    if sees_equipment:
        # Ficha ajena sin `map.view`: la foto se sirve sin sus posiciones (§7, §8).
        card["equipment"] = _equipment(
            photo, alive, now, hide_position=not is_self and not sees_map
        )
    card["group"] = group
    card["stats"] = stats

    admin = _admin(db, principal, steam, uid, now)
    if admin is not None:
        card["admin"] = admin

    card["actions"] = [action for perm, action in ACTIONS if principal.has(perm)]
    return card
