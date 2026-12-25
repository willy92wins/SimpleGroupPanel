"""Inventario del jugador leído de `players.db`, cableado en el agente (B3).

`docs/inventory-db/PLAN.md` §1, §2 y §3. Este módulo **no** lee PBO ni blobs: el
catálogo lo construye `sgpanel/catalog/` y el documento §3 lo monta
`sgpanel/inventory_db.py`. Aquí vive el cableado:

- `resolve_mods`: la lista de mods por orden de fuente (proceso → config → nada).
- `CatalogManager`: catálogo construido al arrancar en un hilo aparte (no bloquea
  `/healthz` ni el bucle de órdenes) y revalidado con `stat` en cada orden.
- `SavedWatcher`: el vigía de `players.db` que alimenta `saved.saved_at`.
- `AgentInventory`: las tres piezas juntas, con `photo_data(steam64)` para
  `CommandExecutor._execute_inventory`.

Nada de aquí lanza hacia el bucle de órdenes: cualquier fallo devuelve `None` y
el agente cae a la foto del mod, como antes de B3.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote

from .. import catalog, inventory_db
from ..config import mod_entry_problem, resolve_mod_entry
from ..identity import IdentityError, steam64_to_uid
from ..sources import admstore
from ..sources.playersdb import PlayerDbError, connect_readonly

logger = logging.getLogger("sgpanel.agent")

#: Caché del catálogo bajo el directorio de datos del agente (`server.data_dir`).
CATALOG_DIRNAME = "catalog"
#: Periodo del vigía de guardados (PLAN §3: 5 s por defecto).
WATCH_SECONDS = 5.0
#: Proceso cuyo `-mod`/`-serverMod` manda (PLAN §2).
PROCESS_NAME = "DayZServer_x64.exe"
#: `Get-CimInstance` es lo que ve la línea de comandos entera en Windows.
#: `[Console]::OutputEncoding` fija la salida a UTF-8: con la página OEM
#: (`cp850`) una ruta con tildes tumbaba la lectura (revisión de Neon, P2 #3).
CIM_QUERY = (
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    f"Get-CimInstance Win32_Process -Filter \"Name='{PROCESS_NAME}'\" "
    "| Select-Object -ExpandProperty CommandLine"
)
POWERSHELL_TIMEOUT_S = 10.0
#: Estados del documento que se sirven tal cual; el resto cae a la foto del mod.
READ_STATUSES = ("ok", "partial")
#: Tope de `UID IN (…)` por consulta (el límite de parámetros de SQLite es 999).
UID_CHUNK = 500
#: Tope del documento que viaja en un lote agente → central. El contrato corta el
#: cuerpo en 4 MiB (`sgpanel/central/api_agent.MAX_BODY_BYTES`); un documento que
#: no cabe se descarta aquí (se cae a la foto del mod) en vez de mandarlo y dejar
#: el lote en 413 para siempre. Nunca se trunca (PLAN §3).
MAX_DOC_BYTES = 3 * 1024 * 1024


def _iso(stamp: float) -> str:
    return dt.datetime.fromtimestamp(stamp, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- #
# Lista de mods (PLAN §2)
# --------------------------------------------------------------------------- #


def process_cmdlines(timeout: float = POWERSHELL_TIMEOUT_S) -> list[str]:
    """Líneas de comandos de los `DayZServer_x64.exe` en marcha (Windows).

    `Get-CimInstance` es la vía que ve el `-mod=` completo del proceso. Fuera de
    Windows (o si PowerShell falla) devuelve `[]`: el llamante cae a `[dayz] mods`
    y lo deja dicho en `catalog.mods_source`.
    """
    if os.name != "nt":
        return []
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", CIM_QUERY],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]


def _normalised(text: Any) -> str:
    return str(text).replace("\\", "/").casefold()


def runs_from(cmdline: str, server_dir: str | Path) -> bool:
    """True si esa línea de comandos parece el servidor de `server_dir`.

    La ruta tiene que aparecer con límites de ruta: `C:/DayZ/Server` **no** vale
    para `C:/DayZ/Server_PVP` ni para `C:/DayZ/Server2` (revisión de Neon, P1 #8).
    Delante solo se admite el inicio, un espacio, una comilla o `=`; detrás, el
    inicio/fin de la cadena, `/`, un espacio o una comilla.
    """
    root = _normalised(server_dir).rstrip("/")
    if not root:
        return False
    haystack = _normalised(cmdline)
    start = haystack.find(root)
    while start != -1:
        before = haystack[start - 1] if start else ""
        end = start + len(root)
        after = haystack[end] if end < len(haystack) else ""
        if before in ('', ' ', '"', "'", "=") and after in ('', '/', ' ', '"', "'", "\t"):
            return True
        start = haystack.find(root, start + 1)
    return False


def mods_from_process(
    cmdlines: Iterable[str], server_dir: str | Path
) -> list[Path]:
    """Mods de la línea de comandos del proceso que corre desde `server_dir`."""
    for line in cmdlines:
        if not isinstance(line, str) or not runs_from(line, server_dir):
            continue
        mods = catalog.mods_from_cmdline(line, server_dir)
        if mods:
            return mods
    return []


def _config_mods(entries: Iterable[str], server_dir: str | Path | None) -> list[Path]:
    """`[dayz] mods` resuelto contra `server_dir`.

    Repite la validación de `Config.validate()` (`config.mod_entry_problem`)
    porque una `Config` se puede construir sin llamarla (revisión de Neon, P1 #6).
    """
    seen: set[str] = set()
    out: list[Path] = []
    for entry in entries:
        path = resolve_mod_entry(entry, server_dir)
        if path is None:
            logger.warning("lista de mods: entrada ignorada por insegura: %r", entry)
            continue
        token = _normalised(path).rstrip("/")
        if token in seen:
            continue
        seen.add(token)
        out.append(path)
    return out


def resolve_mods(
    cfg, *, cmdline_reader: Callable[[], list[str]] | None = None
) -> tuple[list[Path], str]:
    """`(mods, mods_source)` con el orden de fuentes del PLAN §2.

    Proceso → `[dayz] mods` → `none`. **Nunca** se recorren todos los `@*`.
    """
    server_dir = getattr(cfg.dayz, "server_dir", None)
    reader = cmdline_reader if cmdline_reader is not None else process_cmdlines
    if server_dir is not None:
        try:
            lines = reader() or []
            # El parseo de la línea también va dentro del `try`: una línea mal
            # formada no puede saltarse el respaldo `[dayz] mods` (P2 #6).
            mods = mods_from_process(lines, server_dir)
        except Exception as exc:  # noqa: BLE001 - sin línea de comandos se sigue
            logger.info("lista de mods: línea de comandos no utilizable (%s)", type(exc).__name__)
            mods = []
        if mods:
            return mods, "process"
    configured = tuple(getattr(cfg.dayz, "mods", ()) or ())
    if configured:
        mods = _config_mods(configured, server_dir)
        if mods:
            return mods, "config"
    return [], "none"


# --------------------------------------------------------------------------- #
# Catálogo en un hilo aparte (PLAN §1)
# --------------------------------------------------------------------------- #


class CatalogManager:
    """Catálogo del servidor: se construye al arrancar y se revalida por `stat`.

    Mientras se construye (o se reconstruye porque cambió un PBO) el estado es
    `building` y `lookup` devuelve `None`: los objetos salen sin tamaño, como en
    `tests/fixtures/inventory_db/partial.json`. El agente entonces no sirve el
    documento de `players.db` y cae a la foto del mod.
    """

    def __init__(
        self,
        server_dir: str | Path | None,
        cache_dir: str | Path,
        mods: Iterable[str | Path] = (),
        *,
        builder: Callable[..., Any] = catalog.build_catalog,
        mods_source: str = "none",
        mods_provider: Callable[[], tuple[list[Path], str]] | None = None,
    ) -> None:
        self.server_dir = Path(server_dir) if server_dir is not None else None
        self.cache_dir = Path(cache_dir)
        self.mods = [Path(mod) for mod in mods]
        self.mods_source = mods_source
        self._builder = builder
        #: La lista de mods se resuelve **dentro del hilo** del catálogo: leer la
        #: línea de comandos con `Get-CimInstance` puede tardar y no debe retrasar
        #: `/healthz`, el arranque ni el bucle de órdenes (Neon P1 #1).
        self._mods_provider = mods_provider
        self._resolved = mods_provider is None
        self._lock = threading.Lock()
        self._catalog: Any | None = None
        self._signature: tuple[Any, ...] | None = None
        #: Una construcción está ejecutándose ahora mismo.
        self._building = False
        #: Hay un hilo lanzado que todavía no ha entrado en `build()`.
        self._scheduled = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state = "building"
        self.error: str | None = None

    # -- lectura ----------------------------------------------------------
    def _meta_locked(self, built: Any | None) -> dict[str, Any]:
        """Bloque `catalog` leyendo `mods`/`mods_source` bajo el cerrojo."""
        names = list(getattr(built, "mods", None) or []) or [mod.name for mod in self.mods]
        return {
            "state": self.state,
            "fingerprint": getattr(built, "fingerprint", None) if built is not None else None,
            "mods_source": self.mods_source if self.mods_source in inventory_db.MODS_SOURCES else "none",
            "mods": [str(name) for name in names],
            "unreadable": [str(item) for item in (getattr(built, "unreadable", None) or [])],
            "unknown_classes": [],
        }

    def snapshot(self) -> tuple[dict[str, Any], Any | None]:
        """`(meta, catálogo)` del mismo instante, bajo un único `with self._lock`.

        `photo_data()` usa este par para todo `read_player()`: los metadatos y el
        catálogo no pueden venir de dos construcciones distintas (Neon P1 #1).
        """
        with self._lock:
            built = self._catalog
            return self._meta_locked(built), built

    def meta(self) -> dict[str, Any]:
        """Bloque `catalog` del documento §3."""
        return self.snapshot()[0]

    @staticmethod
    def _lookup_in(built: Any | None, classname: str) -> dict[str, Any] | None:
        """Entrada del catálogo dado; una clase rara no tumba una orden."""
        if built is None:
            return None
        try:
            return built.lookup(classname)
        except Exception:  # noqa: BLE001
            return None

    def lookup(self, classname: str) -> dict[str, Any] | None:
        """Entrada del catálogo, o `None` mientras se construye."""
        return self._lookup_in(self.snapshot()[1], classname)

    def pbo_paths(self) -> list[Path]:
        """Los PBO que entran en el catálogo (mismo criterio que B1)."""
        if self.server_dir is None:
            return []
        with self._lock:
            mods = list(self.mods)
        paths = list(catalog._vanilla_pbos(self.server_dir))  # noqa: SLF001 - una sola definición
        for mod in mods:
            paths.extend(catalog._mod_pbos(mod))  # noqa: SLF001
        return paths

    def signature(self) -> tuple[Any, ...]:
        """`(ruta, tamaño, mtime_ns)` de cada PBO: la revalidación barata."""
        out: list[tuple[str, int | None, int | None]] = []
        for path in self.pbo_paths():
            try:
                info = path.stat()
            except OSError:
                out.append((str(path), None, None))
                continue
            out.append((str(path), int(info.st_size), int(info.st_mtime_ns)))
        return tuple(out)

    # -- construcción -----------------------------------------------------
    def _resolve_mods(self) -> None:
        """Resuelve la lista de mods **una sola vez** y la publica de golpe.

        `provider()` se ejecuta fuera del cerrojo (puede tardar hasta 10 s) y el
        `(mods, mods_source, _resolved)` se fija dentro, en una sola sección
        crítica: nadie puede leer el par a medio escribir (Neon P1 #1).
        """
        with self._lock:
            if self._resolved:
                return
            provider = self._mods_provider
        mods: Iterable[str | Path] = []
        source = "none"
        if provider is not None:
            try:
                mods, source = provider()
            except Exception as exc:  # noqa: BLE001 - sin lista de mods queda vanilla
                logger.info("lista de mods no resuelta (%s)", type(exc).__name__)
                mods, source = [], "none"
        resolved = [Path(mod) for mod in mods]
        with self._lock:
            self.mods = resolved
            self.mods_source = source if source in inventory_db.MODS_SOURCES else "none"
            self._resolved = True

    def build(self) -> None:
        """Construye el catálogo ahora mismo (hilo del catálogo o test).

        Si ya hay una construcción en curso esta llamada vuelve sin tocar nada:
        dos construcciones a la vez publicarían un catálogo con la lista de mods
        a medias (Neon P1 #1).
        """
        with self._lock:
            if self._building:
                return
            self._building = True
            self._scheduled = False
            self.state = "building"
        try:
            self._build_once()
        finally:
            with self._lock:
                self._building = False
                self._scheduled = False
                if self.state == "building":
                    # Salida anómala del hilo (incluida `BaseException`): no se
                    # queda en «building» para siempre (Neon P1 #2).
                    self.state = "error"
                    self.error = self.error or "construcción interrumpida"

    def _build_once(self) -> None:
        self._resolve_mods()
        signature = self.signature()
        with self._lock:
            self._signature = signature
            mods = list(self.mods)
        if self._stop.is_set():
            return
        try:
            built = self._builder(self.server_dir, mods, self.cache_dir)
        except Exception as exc:  # noqa: BLE001 - el catálogo nunca tumba al agente
            self._failed(f"{type(exc).__name__}: {exc}", signature)
            return
        state = str(getattr(built, "state", "error") or "error")
        with self._lock:
            if self._stop.is_set():
                # Parada pedida mientras se construía: no se publica (Neon P1 #3).
                self.state = "error"
                self.error = "detenido"
                return
            self._catalog = built if state == "ready" else None
            self.state = "ready" if state == "ready" else "error"
            self.error = None if state == "ready" else str(getattr(built, "error", "") or "")
            self._signature = signature
        if self.state != "ready":
            logger.warning("catálogo del servidor no construido: %s", self.error)

    def _failed(self, detail: str, signature: tuple[Any, ...] | None = None) -> None:
        with self._lock:
            self._catalog = None
            self.state = "error"
            self.error = detail
            self._building = False
            self._scheduled = False
            if signature is not None:
                self._signature = signature
        logger.warning("catálogo del servidor no construido: %s", detail)

    def _rebuild(self) -> None:
        try:
            self.build()
        except Exception as exc:  # noqa: BLE001 - el hilo no puede morir con traza
            self._failed(f"{type(exc).__name__}: {exc}")

    def _spawn(self) -> bool:
        """Lanza el hilo del catálogo; si no se puede, el estado es `error`."""
        thread = threading.Thread(target=self._rebuild, name="sgpanel-agent-catalog", daemon=True)
        with self._lock:
            self._thread = thread
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001 - RuntimeError si no hay hilos
            # Sin esto, `_building` se quedaba en True para siempre y cada orden
            # salía por el `return False` de `revalidate()` (Neon P1 #2).
            self._failed(f"{type(exc).__name__}: {exc}")
            return False
        return True

    def start(self) -> None:
        """Arranca la construcción en un hilo aparte (una sola vez)."""
        with self._lock:
            if self._stop.is_set() or self._building or self._scheduled:
                return
            if self._catalog is not None:
                return
            self._scheduled = True
            self.state = "building"
        self._spawn()

    def revalidate(self) -> bool:
        """Revalida con `stat`; si cambió algún PBO, reconstruye en otro hilo.

        Devuelve True si lanzó una reconstrucción. Nunca resuelve la lista de
        mods ni espera a PowerShell en el hilo que llama (el bucle de órdenes):
        si la lista no está resuelta, arranca la construcción y vuelve (Neon
        P1 #1). Mientras dure, el estado es `building` y `lookup` devuelve `None`.
        """
        with self._lock:
            if self._stop.is_set() or self._building or self._scheduled:
                return False
            resolved = self._resolved
        if not resolved:
            self.start()
            return False
        signature = self.signature()
        with self._lock:
            if self._stop.is_set() or self._building or self._scheduled:
                return False
            # Solo se reconstruye si cambió el conjunto de PBO desde el último
            # intento: con el catálogo roto (`error`) y los mismos ficheros no
            # se reintenta en cada orden. Lo apunta la construcción al empezar.
            if signature == self._signature:
                return False
            self._scheduled = True
            self._catalog = None
            self.state = "building"
        logger.info("catálogo del servidor: los PBO cambiaron, se reconstruye")
        return self._spawn()

    def join(self, timeout: float | None = None) -> None:
        """Espera a la construcción en curso (solo tests)."""
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def stop(self, timeout: float = 2.0) -> None:
        """Señala la parada y espera al hilo del catálogo (Neon P1 #3)."""
        self._stop.set()
        with self._lock:
            thread = self._thread
            self._thread = None
            if self._building or self._scheduled:
                self._building = False
                self._scheduled = False
                if self.state == "building":
                    self.state = "error"
                    self.error = "detenido"
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)


# --------------------------------------------------------------------------- #
# Vigía de guardados (PLAN §3, `saved.saved_at`)
# --------------------------------------------------------------------------- #


def _latest_generation(panel_db: Path) -> str | None:
    """Generación vigente del ADM persistido (como `card._latest_generation`)."""
    try:
        # La ruta se escapa: `#`, `?` o `%` en el nombre cortaban la URI y
        # dejaban `saved_at` siempre en `null` (Neon P2 #4).
        uri = f"file:{quote(panel_db.as_posix(), safe='/:')}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return None
    try:
        row = conn.execute(
            "SELECT generation FROM adm_events ORDER BY at DESC, id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return str(row["generation"]) if row is not None else None


def adm_online_uids(panel_db: Path | None) -> set[str] | None:
    """UIDs conectados según el ADM del panel; `None` si no hay fuente fiable.

    Sin `panel.db`, sin tabla `adm_events` o sin generación vigente no se puede
    decir quién está conectado: el vigía no inventa y `saved_at` queda en `null`
    (PLAN §3 y BRIEF §4).
    """
    if panel_db is None:
        return None
    path = Path(panel_db)
    if not path.is_file():
        return None
    generation = _latest_generation(path)
    if not generation:
        return None
    try:
        return set(admstore.online_uids(path, generation))
    except (sqlite3.Error, OSError):
        return None


class SavedWatcher:
    """Vigía de `players.db`: mtime de la base y hash de las filas conectadas.

    - Solo mira si cambió el mtime (o el tamaño) de `players.db` o de su `-wal`.
    - Solo hashea las filas de los jugadores conectados, y apunta el instante en
      que cambió cada una: ese es `saved_at`, con `precision_s` = periodo.
    - Si no lo ha visto, `saved_at` es `null` (el front usa `db_mtime`).
    """

    def __init__(
        self,
        db_path: str | Path | None,
        *,
        period: float = WATCH_SECONDS,
        online_uids: Callable[[], set[str] | None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else None
        self.period = float(period)
        self._online_uids = online_uids
        self._clock = clock
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}
        self._digests: dict[str, str] = {}
        self._stamp: tuple[Any, ...] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.ticks = 0

    # -- estado -----------------------------------------------------------
    def saved(self, steam64: str | int) -> dict[str, Any]:
        """`saved` del documento §3: `{saved_at, precision_s}` (o `null`s)."""
        try:
            uid = steam64_to_uid(steam64)
        except IdentityError:
            return {"saved_at": None, "precision_s": None}
        with self._lock:
            record = self._records.get(uid)
        if record is None:
            return {"saved_at": None, "precision_s": None}
        return dict(record)

    def seen(self) -> dict[str, dict[str, Any]]:
        """Copia de lo apuntado (solo tests)."""
        with self._lock:
            return {uid: dict(record) for uid, record in self._records.items()}

    # -- vigilancia -------------------------------------------------------
    def _file_stamp(self) -> tuple[Any, ...]:
        if self.db_path is None:
            return ()
        out: list[tuple[str, int | None, int | None]] = []
        for path in (self.db_path, self.db_path.with_name(self.db_path.name + "-wal")):
            try:
                info = path.stat()
            except OSError:
                out.append((str(path), None, None))
                continue
            out.append((str(path), int(info.st_mtime_ns), int(info.st_size)))
        return tuple(out)

    def _online(self) -> set[str] | None:
        """UIDs conectados, o `None` si la fuente no es fiable.

        Un fallo de lectura **no** es un conjunto vacío: si se confunden, el
        vigía sella el fichero con una lectura que no ocurrió (Neon P1 #4).
        """
        provider = self._online_uids
        if provider is None:
            return None
        try:
            value = provider()
        except Exception:  # noqa: BLE001 - el ADM no es crítica
            return None
        if value is None:
            return None
        return {str(uid) for uid in value}

    def _row_digests(self, online: set[str]) -> dict[str, str] | None:
        """Hash de `(Alive, Data)` de cada fila; `None` si la lectura falló."""
        if self.db_path is None:
            return None
        if not online:
            return {}
        try:
            conn = connect_readonly(self.db_path)
        except (PlayerDbError, OSError):
            return None
        out: dict[str, str] = {}
        try:
            uids = sorted(online)
            for start in range(0, len(uids), UID_CHUNK):
                chunk = uids[start : start + UID_CHUNK]
                marks = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT UID, Alive, Data FROM Players WHERE UID IN ({marks})",
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    uid = str(row["UID"])
                    data = row["Data"]
                    alive = row["Alive"]
                    digest = hashlib.sha256()
                    digest.update(f"{alive!r}:".encode("utf-8"))
                    digest.update(data if isinstance(data, bytes) else repr(data).encode("utf-8", "replace"))
                    out[uid] = digest.hexdigest()
        except (sqlite3.Error, OSError):
            return None
        finally:
            conn.close()
        return out

    def tick(self) -> bool:
        """Una pasada. True si apuntó algún guardado nuevo.

        La primera vez que se ve una fila solo se guarda su hash: el vigía **no**
        ha visto el cambio (acaba de arrancar), así que no inventa una fecha y
        `saved_at` sigue en `null` hasta que la fila cambie de verdad.

        El sello del fichero se actualiza **al final**, y solo si las dos
        lecturas terminaron bien: un `busy` momentáneo no puede descartar ese
        guardado para siempre (Neon P1 #4). Al desconectarse un jugador se borra
        su hash, así que al reconectar vuelve a ser línea base (Neon P1 #5).
        """
        self.ticks += 1
        stamp = self._file_stamp()
        with self._lock:
            if stamp == self._stamp:
                return False
        online = self._online()
        if online is None:
            # Sin fuente fiable no se sella nada: la próxima pasada reintenta.
            return False
        rows: dict[str, str] = {}
        if online:
            digests = self._row_digests(online)
            if digests is None:
                return False
            rows = digests
        moment = _iso(self._clock())
        changed = False
        with self._lock:
            for uid in list(self._digests):
                if uid not in online:
                    del self._digests[uid]
            for uid, digest in rows.items():
                previous = self._digests.get(uid)
                self._digests[uid] = digest
                if previous is None or previous == digest:
                    continue
                self._records[uid] = {"saved_at": moment, "precision_s": self.period}
                changed = True
            self._stamp = stamp
        return changed

    def _run(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - el vigía nunca tumba el agente
                logger.info("vigía de guardados: %s", type(exc).__name__)
            if stop_event.wait(self.period):
                break

    def start(self) -> None:
        """Arranca el vigía (una sola vez por hilo, con su propio `Event`).

        Cada hilo lleva su `Event` de parada: un `start()` posterior no puede
        reactivar al anterior aunque su `join` se haya rendido (Neon P1 #3).
        """
        with self._lock:
            if self.db_path is None or self._thread is not None:
                return
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run, args=(stop_event,), name="sgpanel-agent-saved", daemon=True
            )
            thread.start()  # si no hay hilos, otro `start()` vuelve a probar
            self._stop = stop_event
            self._thread = thread

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            event = self._stop
            thread = self._thread
            self._thread = None
        event.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)


# --------------------------------------------------------------------------- #
# Las tres piezas juntas
# --------------------------------------------------------------------------- #


class AgentInventory:
    """`players.db` como fuente de `inventory_photo` en el agente.

    `photo_data` devuelve el `data` del resultado (el envoltorio del PLAN §3) o
    `None` para que `CommandExecutor` caiga a la foto del mod. Nunca lanza.
    """

    def __init__(
        self,
        cfg,
        *,
        builder: Callable[..., Any] = catalog.build_catalog,
        cmdline_reader: Callable[[], list[str]] | None = None,
        online_uids: Callable[[], set[str] | None] | None = None,
        period: float = WATCH_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.db_path = getattr(cfg.dayz, "players_db", None)
        self.catalog = CatalogManager(
            getattr(cfg.dayz, "server_dir", None),
            Path(cfg.data_dir) / CATALOG_DIRNAME,
            builder=builder,
            mods_provider=lambda: resolve_mods(cfg, cmdline_reader=cmdline_reader),
        )
        provider = online_uids if online_uids is not None else _panel_online_provider(cfg)
        self.watcher = SavedWatcher(
            self.db_path, period=period, online_uids=provider, clock=clock
        )

    # -- ciclo de vida ----------------------------------------------------
    def start(self) -> None:
        self.catalog.start()
        self.watcher.start()

    def stop(self) -> None:
        """Para el vigía y, después, el hilo del catálogo (Neon P1 #3)."""
        self.watcher.stop()
        self.catalog.stop()

    def join(self, timeout: float | None = None) -> None:
        self.catalog.join(timeout)

    # -- lectura ----------------------------------------------------------
    def photo_data(self, steam64: str) -> dict[str, Any] | None:
        """`data` del resultado de `inventory_photo`, o `None` (caer al mod)."""
        if self.db_path is None:
            return None
        try:
            self.catalog.revalidate()
            # Metadatos y catálogo del mismo instante: sin ventana TOCTOU entre
            # `meta()` y `lookup()` (Neon P1 #1).
            meta, built = self.catalog.snapshot()
            if meta["state"] != "ready" or built is None:
                return None
            doc = inventory_db.read_player(
                self.db_path,
                steam64,
                lookup=lambda classname: CatalogManager._lookup_in(built, classname),
                catalog_meta=meta,
                saved=self.watcher.saved(steam64),
            )
        except Exception as exc:  # noqa: BLE001 - una orden nunca rompe el bucle
            logger.warning("inventario de players.db no leído: %s", type(exc).__name__)
            return None
        if not isinstance(doc, dict) or doc.get("status") not in READ_STATUSES:
            return None
        # El agente es la única puerta que valida el §3: `routes.py` no valida
        # (B3-NOTES §2.9). Un documento que no cumple el contrato no sale de
        # aquí; se cae a la foto del mod (Neon P1 #7).
        try:
            inventory_db.validate_doc(doc)
        except ValueError as exc:
            logger.warning(
                "inventario de players.db: documento fuera del contrato §3 (%s)",
                type(exc).__name__,
            )
            return None
        try:
            # Bytes UTF-8, no caracteres: un nombre en cirílico o CJK ocupa 2-4
            # bytes por carácter (Neon P2 #2).
            size = len(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
        except (TypeError, ValueError):  # no debería: el documento es JSON puro
            return None
        if size > MAX_DOC_BYTES:
            # No cabe en un lote del canal (4 MiB): se rechaza sin truncar y se
            # cae a la foto del mod, en vez de dejar los resultados en 413.
            logger.warning(
                "inventario de players.db: %d bytes no caben en el lote (tope %d)",
                size,
                MAX_DOC_BYTES,
            )
            return None
        block = doc.get("saved")
        saved: dict[str, Any] = block if isinstance(block, dict) else {}
        return {
            "photo": doc,
            "source_mod": inventory_db.SOURCE,
            "taken_at": saved.get("saved_at"),
            "can_refresh": False,
        }


def _panel_online_provider(cfg) -> Callable[[], set[str] | None]:
    """Quién está conectado: el ADM del `panel.db` del agente."""
    panel_db = getattr(cfg, "db_path", None)
    return lambda: adm_online_uids(panel_db)


def build_agent_inventory(cfg, **kwargs: Any) -> AgentInventory | None:
    """`AgentInventory` si hay `players_db` y `server_dir`; si no, `None`.

    Sin `server_dir` no hay PBO que leer y, por tanto, ni catálogo ni documento
    §3: el agente sirve la foto del mod como antes de B3.
    """
    dayz = getattr(cfg, "dayz", None)
    if dayz is None:
        return None
    if getattr(dayz, "players_db", None) is None:
        return None
    if getattr(dayz, "server_dir", None) is None:
        return None
    return AgentInventory(cfg, **kwargs)


__all__ = [
    "AgentInventory",
    "CatalogManager",
    "SavedWatcher",
    "adm_online_uids",
    "build_agent_inventory",
    "mod_entry_problem",
    "mods_from_process",
    "process_cmdlines",
    "resolve_mod_entry",
    "resolve_mods",
    "runs_from",
]
