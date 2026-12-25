"""Identidades de CFTools que sobreviven al reinicio (BRIEF v2.2, nombres).

CFTools devuelve sus entradas —whitelist, cola de prioridad y baneos— solo con
``user.cftools_id``: ni el Steam64 ni el nombre. El central aprende esa pareja
de tres fuentes, en este orden de confianza para el **Steam64**:

1. cada ``lookup`` correcto (``CftoolsClient._fetch``) graba
   ``cftools_id -> steam64``;
2. ``GET /v1/server/{api_id}/GSM/list`` (jugadores en línea) da, por sesión,
   ``cftools_id``, ``gamedata.steam64`` y ``gamedata.player_name``: es la
   fuente más fresca del nombre y del Steam64;
3. ``GET /v2/server/{api_id}/player?cftools_id=…`` da el histórico de nombres
   (``omega.name_history``) para quien sigue sin nombre. Un 404 en **todos** los
   servidores se apunta como ``miss_until`` (24 h) para no repetirlo.

Todo se guarda en ``cftools_identities`` (BD del central, creada con
``IF NOT EXISTS`` por ``store.init_db``), así que sobrevive a un reinicio: la
caché en memoria del cliente (``_reverse``) se perdía.

**Las rutas de listas no esperan a CFTools.** La respuesta se monta con lo que
haya en la tabla y la tanda corre aparte, en un hilo (como el refresco de
perfiles de Steam, ``sgpanel/names.py``): una lista de 150 entradas no puede
lanzar 150 consultas en la misma petición. La tanda está acotada: como mucho
``PLAYER_BATCH_LIMIT`` ``cftools_id`` por pasada y una consulta GSM por servidor
cada ``GSM_TTL_SECONDS`` (5 min). Un 429 (``CftoolsError`` 503) corta la tanda
en el acto: el cliente ya apunta su espera y la siguiente pasada la respeta.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .. import audit
from ..config import STEAM64_RE
from .cftools import CFTOOLS_ID_RE, CftoolsError
from .store import init_db

logger = logging.getLogger("sgpanel.cftools")

#: `GSM/list` como mucho una vez cada 5 min por servidor (BRIEF v2.2).
GSM_TTL_SECONDS = 300.0

#: Un 404 en todos los servidores no se repite en 24 h (BRIEF v2.2).
MISS_TTL_SECONDS = 24 * 3600.0

#: Tope de `cftools_id` de la tanda de `v2 player` por pasada (BRIEF v2.2).
PLAYER_BATCH_LIMIT = 20

#: Columnas que se leen de la tabla (y forma del `dict` que devuelve `fill`).
_COLUMNS = "cftools_id, steam64, name, name_source, fetched_at, miss_until"

#: Tope de parámetros por `SELECT ... IN (...)` (SQLite admite 999; se deja aire).
_CHUNK = 400


def _remember_chatty_name(conn: Any, steam64: str, name: str, now: float) -> None:
    """Histórico de nicks de Chatty, en la conexión del llamador (sin commit)."""
    from ..users import _remember_chatty_name as remember

    remember(conn, steam64, "cftools", name, now)


def _valid_ids(cftools_ids: Iterable[Any]) -> list[str]:
    """`cftools_id` válidos, sin repetidos y en su orden (nada de basura a SQL)."""
    unique = dict.fromkeys(str(value or "").strip() for value in cftools_ids)
    return [text for text in unique if CFTOOLS_ID_RE.fullmatch(text)]


def _chunks(items: Sequence[str], size: int) -> list[Sequence[str]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


class CftoolsIdentities:
    """Tabla ``cftools_identities``: lecturas y escrituras de la pareja y el nombre.

    Cada método abre su propia conexión (son operaciones cortas y locales): las
    rutas leen la tabla sin esperar a CFTools y el hilo de la tanda escribe sin
    compartir conexión con el bucle de eventos.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        # La tabla vive en el esquema del central (`store.SCHEMA`, IF NOT EXISTS).
        init_db(self.db_path)

    # -- lecturas ----------------------------------------------------------
    def fill(self, cftools_ids: Iterable[Any]) -> dict[str, dict[str, Any]]:
        """`cftools_id -> fila` de los que estén en la tabla (los demás no salen)."""
        ids = _valid_ids(cftools_ids)
        found: dict[str, dict[str, Any]] = {}
        for chunk in _chunks(ids, _CHUNK):
            placeholders = ", ".join("?" * len(chunk))
            conn = audit.connect(self.db_path)
            try:
                rows = conn.execute(
                    f"SELECT {_COLUMNS} FROM cftools_identities "
                    f"WHERE cftools_id IN ({placeholders})",
                    tuple(chunk),
                ).fetchall()
            finally:
                conn.close()
            for row in rows:
                found[str(row["cftools_id"])] = dict(row)
        return found

    def ids_by_steam64(self, steam64s: Iterable[str]) -> dict[str, str]:
        """Alias de `by_steam64` (lo usa Chatty); misma lectura local por lotes."""
        return self.by_steam64(steam64s)

    def row_of(self, cftools_id: str) -> dict[str, Any]:
        """Fila de ese `cftools_id`; `{}` si no está (nunca lanza por un id raro)."""
        text = str(cftools_id or "").strip()
        return self.fill([text]).get(text, {}) if text else {}

    def steam64_of(self, cftools_id: str) -> str:
        """Steam64 aprendido de ese `cftools_id`; `""` si no se sabe."""
        steam64 = str(self.row_of(cftools_id).get("steam64") or "")
        return steam64

    def by_steam64(self, steam64s: Iterable[Any]) -> dict[str, str]:
        """`steam64 -> cftools_id` de los que estén en la tabla (sin red).

        Lo usa `GET /api/servers/{id}/cftools/bans-online`: el central cruza a
        los jugadores de la foto con la banlist con lo que ya sabe, sin un
        `lookup` por jugador. Si un Steam64 tuviera más de una fila, gana la
        de `fetched_at` más reciente.
        """
        valid: list[str] = []
        for value in steam64s:
            text = str(value or "").strip()
            if STEAM64_RE.fullmatch(text) and text not in valid:
                valid.append(text)
        found: dict[str, str] = {}
        for chunk in _chunks(valid, _CHUNK):
            placeholders = ", ".join("?" * len(chunk))
            conn = audit.connect(self.db_path)
            try:
                rows = conn.execute(
                    "SELECT steam64, cftools_id FROM cftools_identities "
                    f"WHERE steam64 IN ({placeholders}) "
                    "ORDER BY fetched_at DESC",
                    tuple(chunk),
                ).fetchall()
            finally:
                conn.close()
            for row in rows:
                steam64 = str(row["steam64"] or "").strip()
                cftools_id = str(row["cftools_id"] or "").strip()
                if steam64 and CFTOOLS_ID_RE.fullmatch(cftools_id.lower()):
                    found.setdefault(steam64, cftools_id)
        return found

    def name_of(self, cftools_id: str) -> str:
        """Nombre de CFTools aprendido de ese `cftools_id`; `""` si no hay."""
        return str(self.row_of(cftools_id).get("name") or "").strip()

    def due(
        self, cftools_ids: Iterable[Any], now: float, limit: int = PLAYER_BATCH_LIMIT
    ) -> list[str]:
        """`cftools_id` que siguen sin nombre y no están en espera de 24 h.

        Se miran todos de una vez (una consulta por bloque) y se devuelven en su
        orden, como mucho ``limit``. Un `cftools_id` con nombre no se vuelve a
        pedir aunque no tenga Steam64: el nombre ya es lo que faltaba.
        """
        ids = _valid_ids(cftools_ids)
        found = self.fill(ids)
        out: list[str] = []
        for cftools_id in ids:
            row = found.get(cftools_id) or {}
            if str(row.get("name") or "").strip():
                continue
            until = row.get("miss_until")
            if isinstance(until, (int, float)) and float(until) > float(now):
                continue
            out.append(cftools_id)
            if len(out) >= max(0, int(limit)):
                break
        return out

    # -- escrituras --------------------------------------------------------
    def record_lookup(self, cftools_id: str, steam64: str, now: float | None = None) -> None:
        """Aprende ``cftools_id -> steam64`` de un ``lookup`` correcto."""
        if not CFTOOLS_ID_RE.fullmatch(str(cftools_id or "")):
            return
        moment = float(time.time() if now is None else now)
        self._write(
            "INSERT INTO cftools_identities (cftools_id, steam64, fetched_at) "
            "VALUES (?, ?, ?) ON CONFLICT(cftools_id) DO UPDATE SET "
            "steam64 = excluded.steam64, fetched_at = excluded.fetched_at, "
            "miss_until = NULL",
            (str(cftools_id), str(steam64 or "").strip(), moment),
        )

    def record_gsm(self, rows: Iterable[dict[str, Any]], now: float) -> int:
        """Guarda las sesiones de `GSM/list`: `cftools_id`, `steam64` y nombre.

        El nombre de `GSM/list` es el que el jugador lleva **ahora** en el
        servidor (``gamedata.player_name``) y manda sobre el del histórico de
        ``v2 player``. Devuelve cuántas filas se guardaron. Una sola conexión y
        un solo `commit` para todas las sesiones.
        """
        cleaned: list[tuple[str, str, str]] = []
        for row in rows or []:
            cftools_id = str(row.get("cftools_id") or "")
            if not CFTOOLS_ID_RE.fullmatch(cftools_id):
                continue
            cleaned.append(
                (
                    cftools_id,
                    str(row.get("steam64") or "").strip(),
                    str(row.get("name") or "").strip(),
                )
            )
        if not cleaned:
            return 0
        conn = audit.connect(self.db_path)
        try:
            for cftools_id, steam64, name in cleaned:
                conn.execute(
                    "INSERT INTO cftools_identities "
                    "(cftools_id, steam64, name, name_source, fetched_at, miss_until) "
                    "VALUES (?, ?, ?, 'gsm', ?, NULL) ON CONFLICT(cftools_id) DO UPDATE SET "
                    "steam64 = CASE WHEN excluded.steam64 <> '' "
                    "THEN excluded.steam64 ELSE cftools_identities.steam64 END, "
                    "name = CASE WHEN excluded.name <> '' "
                    "THEN excluded.name ELSE cftools_identities.name END, "
                    "name_source = CASE WHEN excluded.name <> '' "
                    "THEN 'gsm' ELSE cftools_identities.name_source END, "
                    "fetched_at = excluded.fetched_at, miss_until = NULL",
                    (cftools_id, steam64, name, float(now)),
                )
                # Chatty (PLAN-BASE §4): el nombre de CFTools entra en el
                # histórico de nicks con su Steam64 cuando se conoce.
                if steam64 and name:
                    _remember_chatty_name(conn, steam64, name, float(now))
            conn.commit()
        finally:
            conn.close()
        return len(cleaned)

    def record_player(self, cftools_id: str, name: str, now: float) -> None:
        """Guarda el nombre de ``v2 player`` **solo** si no había ninguno.

        El de `GSM/list` es más fresco y no se pisa; y un nombre vacío no borra
        lo que ya se sabía.
        """
        text = str(name or "").strip()
        if not text or not CFTOOLS_ID_RE.fullmatch(str(cftools_id or "")):
            return
        self._write(
            "INSERT INTO cftools_identities "
            "(cftools_id, name, name_source, fetched_at, miss_until) "
            "VALUES (?, ?, 'player', ?, NULL) ON CONFLICT(cftools_id) DO UPDATE SET "
            "name = CASE WHEN coalesce(cftools_identities.name, '') = '' "
            "THEN excluded.name ELSE cftools_identities.name END, "
            "name_source = CASE WHEN coalesce(cftools_identities.name, '') = '' "
            "THEN 'player' ELSE cftools_identities.name_source END, "
            "fetched_at = excluded.fetched_at, miss_until = NULL",
            (str(cftools_id), text, float(now)),
        )
        self._remember_from_row(str(cftools_id), text, float(now))

    def _remember_from_row(self, cftools_id: str, name: str, now: float) -> None:
        """Copia el nombre al histórico de Chatty si esa fila ya tiene Steam64."""
        if not str(name or "").strip():
            return
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT steam64 FROM cftools_identities WHERE cftools_id = ?",
                (str(cftools_id),),
            ).fetchone()
            steam64 = str((row["steam64"] if row is not None else "") or "").strip()
            if steam64:
                _remember_chatty_name(conn, steam64, str(name), float(now))
                conn.commit()
        except Exception:  # noqa: BLE001 - el histórico es un extra
            conn.rollback()
        finally:
            conn.close()

    def mark_miss(self, cftools_id: str, until: float) -> None:
        """Apunta que CFTools no tiene a ese jugador hasta `until` (24 h)."""
        if not CFTOOLS_ID_RE.fullmatch(str(cftools_id or "")):
            return
        self._write(
            "INSERT INTO cftools_identities (cftools_id, miss_until) VALUES (?, ?) "
            "ON CONFLICT(cftools_id) DO UPDATE SET miss_until = excluded.miss_until",
            (str(cftools_id), float(until)),
        )

    def _write(self, sql: str, params: tuple[Any, ...]) -> None:
        """Una escritura corta y su commit (sin dejar la conexión abierta)."""
        conn = audit.connect(self.db_path)
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()


class CftoolsNamesRefresher:
    """Pide a CFTools los nombres en segundo plano, como mucho una tanda a la vez.

    El plan (qué servidores tocan `GSM/list` y qué `cftools_id` tocan
    ``v2 player``) se decide en la petición —son lecturas locales—, pero las
    consultas van en un hilo: la lista ya se está sirviendo cuando salen. El
    tope de ``PLAYER_BATCH_LIMIT`` y la espera de ``GSM_TTL_SECONDS`` acotan el
    trabajo por pasada.

    Inyecciones de test: ``app.state.cftools_name_spawn`` (ejecuta el trabajo en
    el hilo del test, para que el resultado sea determinista sin esperas). El
    reloj lo pasa siempre el llamador (``now``).
    """

    def __init__(self, identities: CftoolsIdentities, *, state: object = None) -> None:
        self.identities = identities
        self._state = state
        self._lock = threading.Lock()
        self._busy = False
        #: `server_api_id -> instante del último `GSM/list` intentado.
        self._gsm_at: dict[str, float] = {}
        self._threads: list[threading.Thread] = []

    @property
    def busy(self) -> bool:
        """¿Hay una tanda en curso?"""
        with self._lock:
            return self._busy

    def refresh(
        self,
        client: Any,
        servers: Iterable[str],
        cftools_ids: Iterable[Any],
        now: float,
    ) -> list[str]:
        """Lanza (sin esperar) la tanda. Devuelve los `cftools_id` pedidos.

        Sin CFTools configurado no se hace nada. `GSM/list` va como mucho una
        vez cada ``GSM_TTL_SECONDS`` por servidor, y ``v2 player`` como mucho
        para ``PLAYER_BATCH_LIMIT`` cuentas por pasada.
        """
        if not bool(getattr(client, "configured", False)):
            return []
        moment = float(now)
        api_ids: list[str] = []
        for value in servers or []:
            text = str(value or "").strip()
            if text and text not in api_ids:
                api_ids.append(text)
        due_ids = self.identities.due(cftools_ids, moment, PLAYER_BATCH_LIMIT)
        with self._lock:
            if self._busy:
                return []
            gsm_servers = [
                api_id
                for api_id in api_ids
                if moment - self._gsm_at.get(api_id, float("-inf")) >= GSM_TTL_SECONDS
            ]
            if not gsm_servers and not due_ids:
                return []
            self._busy = True
            # Se marca el intento aunque falle: un servidor con un 429 o caído
            # no puede recibir una consulta por cada refresco de la lista.
            for api_id in gsm_servers:
                self._gsm_at[api_id] = moment
        try:
            self._spawn(lambda: self._run(client, api_ids, gsm_servers, due_ids, moment))
        except Exception:  # noqa: BLE001 - no poder lanzar el hilo no rompe la petición
            with self._lock:
                self._busy = False
            return []
        return due_ids

    def wait(self, timeout: float | None = None) -> None:
        """Espera a los hilos lanzados (solo tests y cierre limpio)."""
        for thread in list(self._threads):
            thread.join(timeout)

    # -- interno ----------------------------------------------------------
    def _spawn(self, job: Callable[[], None]) -> None:
        injected = getattr(self._state, "cftools_name_spawn", None)
        if callable(injected):
            injected(job)  # tests: en línea, sin hilo
            return
        thread = threading.Thread(target=job, name="sgpanel-cftools-names", daemon=True)
        with self._lock:
            self._threads = [item for item in self._threads if item.is_alive()]
            self._threads.append(thread)
        thread.start()

    def _run(
        self,
        client: Any,
        all_servers: Sequence[str],
        gsm_servers: Sequence[str],
        cftools_ids: Sequence[str],
        now: float,
    ) -> None:
        """La tanda: `GSM/list` de los servidores que tocan y `v2 player` de los ids."""
        try:
            for api_id in gsm_servers:
                try:
                    rows = client.gsm_list(api_id)
                except CftoolsError as exc:
                    # 429 u otro rechazo: el cliente ya apunta su espera; la
                    # tanda entera se corta para no insistir contra CFTools.
                    logger.info(
                        "CFTools no dio la lista de jugadores en línea (%s)", exc.status_code
                    )
                    return
                except Exception as exc:  # noqa: BLE001 - un fallo en uno no para la tanda
                    logger.warning(
                        "Fallo al pedir la lista de jugadores en línea: %s", type(exc).__name__
                    )
                    continue
                try:
                    self.identities.record_gsm(rows, now)
                except Exception as exc:  # noqa: BLE001 - la BD no tumba el hilo
                    logger.warning("Fallo al guardar identidades de CFTools: %s", type(exc).__name__)

            for cftools_id in cftools_ids:
                # `GSM/list` pudo traer el nombre de este mismo jugador.
                if self.identities.name_of(cftools_id):
                    continue
                found = False
                for api_id in all_servers:
                    try:
                        name = client.player_name(api_id, cftools_id)
                    except CftoolsError:
                        return  # 429 / rechazo: se deja para la próxima pasada
                    except Exception as exc:  # noqa: BLE001 - sin dato, sin marca de 404
                        logger.warning(
                            "Fallo al pedir el nombre de un jugador en CFTools: %s",
                            type(exc).__name__,
                        )
                        found = True
                        break
                    if name is None:
                        continue  # 404 en ese servidor: se prueba el siguiente
                    found = True
                    if name:
                        try:
                            self.identities.record_player(cftools_id, name, now)
                        except Exception as exc:  # noqa: BLE001 - la BD no tumba el hilo
                            logger.warning(
                                "Fallo al guardar el nombre de CFTools: %s", type(exc).__name__
                            )
                    break
                if not found:
                    # 404 en todos los servidores: no se repite en 24 h.
                    try:
                        self.identities.mark_miss(cftools_id, now + MISS_TTL_SECONDS)
                    except Exception as exc:  # noqa: BLE001 - la BD no tumba el hilo
                        logger.warning(
                            "Fallo al apuntar un jugador ausente de CFTools: %s",
                            type(exc).__name__,
                        )
        finally:
            with self._lock:
                self._busy = False


#: Serializa la creación perezosa del refresher en `app.state`.
_REFRESHER_LOCK = threading.Lock()


def refresher_for(state: object, identities: CftoolsIdentities) -> CftoolsNamesRefresher:
    """El refresher del proceso (``app.state.cftools_names``), creado a la primera.

    Vive en el estado de la app y no en cada petición: el «una tanda a la vez»
    y la espera de 5 min del `GSM/list` son por proceso, no por petición.
    """
    existing = getattr(state, "cftools_names", None)
    if isinstance(existing, CftoolsNamesRefresher):
        return existing
    with _REFRESHER_LOCK:
        existing = getattr(state, "cftools_names", None)
        if isinstance(existing, CftoolsNamesRefresher):
            return existing
        created = CftoolsNamesRefresher(identities, state=state)
        try:
            setattr(state, "cftools_names", created)
        except AttributeError:  # estado de solo lectura (falso de test): sirve igual
            pass
        return created


__all__ = [
    "GSM_TTL_SECONDS",
    "MISS_TTL_SECONDS",
    "PLAYER_BATCH_LIMIT",
    "CftoolsIdentities",
    "CftoolsNamesRefresher",
    "refresher_for",
]
