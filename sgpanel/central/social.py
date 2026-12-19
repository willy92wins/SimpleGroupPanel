"""Red social «Nexo» (fase 1) del modo central (Panel 2.0).

Persistido en la base del central (`cfg.db_path`), con una tabla por concepto:

- `social_profiles`: perfil social de cada cuenta (handle único, nombre visible,
  foto propia, bio, silencio temporal);
- `social_posts`: posts de texto con contadores precalculados, borrado lógico
  (`deleted_at`) y ocultación por moderación (`hidden_at` / `hidden_by`);
- `social_media`: fotos como BLOB (PNG, JPEG o WebP; el tipo se detecta por los
  bytes mágicos, como `tasks.sniff_image`);
- `social_post_media`: qué fotos van en cada post y en qué orden;
- `social_likes`, `social_follows`: likes y seguimientos idempotentes;
- `social_reports`: denuncias de posts, con una sola denuncia abierta por
  persona y post (índice único parcial).

Las columnas preparadas para fases posteriores (`quote_of`, `repost_count`,
`comment_count`) existen ya en el esquema pero no tienen rutas todavía.

Este módulo no sabe de HTTP: la autorización, el CSRF, el límite de ritmo
HTTP y la auditoría viven en `sgpanel/central/social_routes.py`.
"""

from __future__ import annotations

import base64
import binascii
import re
import sqlite3
import threading
import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .. import audit
from .store import decode_before, encode_before
from .tasks import sniff_image

# -- límites del contrato -----------------------------------------------------

MAX_BODY_CHARS = 2000
MAX_MEDIA = 6
MAX_MEDIA_BYTES = 4 * 1024 * 1024
#: Longitud máxima en base64 de una foto de 4 MiB (`ceil(n / 3) * 4`).
MAX_MEDIA_B64_CHARS = 4 * ((MAX_MEDIA_BYTES + 2) // 3)
MAX_ALT_CHARS = 300
MAX_AVATAR_BYTES = 2 * 1024 * 1024
MAX_AVATAR_B64_CHARS = 4 * ((MAX_AVATAR_BYTES + 2) // 3)
MAX_BIO_CHARS = 300
MAX_DISPLAY_NAME_CHARS = 40
MIN_HANDLE_CHARS = 3
MAX_HANDLE_CHARS = 20
HANDLE_RE = re.compile(r"[a-z0-9_]{3,20}")
HANDLE_CHANGE_SECONDS = 30 * 86400.0

#: Cuerpo máximo de `POST /api/social/posts`: 6 fotos de 4 MiB en base64 más
#: el texto y el JSON. Lo aplica `NetGate` solo en esa ruta (ver `app.py`).
MAX_POST_BODY_BYTES = 36 * 1024 * 1024

#: Paginación de los feeds.
FEED_PAGE_SIZE = 20

#: Límite de ritmo por cuenta (en memoria, como `TaskStore.allow_write`).
POSTS_PER_HOUR = 10
LIKES_PER_HOUR = 60
RATE_WINDOW_SECONDS = 3600.0

#: Denuncias, silencios y moderación.
MAX_REPORT_REASON_CHARS = 500
MAX_RESOLUTION_CHARS = 300
MAX_MUTE_HOURS = 24 * 365
MAX_MUTE_REASON_CHARS = 300

#: Caché de «ha jugado» (segundos).
PARTICIPATION_TTL_SECONDS = 300.0

DEFAULT_DISPLAY_NAME = "Jugador"

#: Mayor entero que SQLite guarda en una columna INTEGER (64 bits con signo).
MAX_RECORD_ID = 2**63 - 1

#: Marcador de «no tocar» en `update_profile`.
_UNSET: Any = object()

SCHEMA = """
CREATE TABLE IF NOT EXISTS social_profiles (
    steam64           TEXT PRIMARY KEY,
    handle            TEXT NOT NULL COLLATE NOCASE UNIQUE,
    display_name      TEXT NOT NULL DEFAULT '',
    avatar_media_id   INTEGER,
    bio               TEXT NOT NULL DEFAULT '',
    handle_changed_at INTEGER,
    muted_until       INTEGER,
    created_at        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS social_posts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    author        TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    quote_of      INTEGER DEFAULT NULL,
    created_at    INTEGER NOT NULL,
    edited_at     INTEGER,
    hidden_at     INTEGER,
    hidden_by     TEXT,
    deleted_at    INTEGER,
    like_count    INTEGER NOT NULL DEFAULT 0,
    repost_count  INTEGER NOT NULL DEFAULT 0,
    comment_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_social_posts_author
    ON social_posts(author, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_social_posts_created
    ON social_posts(created_at DESC);

CREATE TABLE IF NOT EXISTS social_media (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner      TEXT NOT NULL,
    mime       TEXT NOT NULL,
    bytes      BLOB NOT NULL,
    width      INTEGER,
    height     INTEGER,
    alt        TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_social_media_owner ON social_media(owner);

CREATE TABLE IF NOT EXISTS social_post_media (
    post_id  INTEGER NOT NULL,
    media_id INTEGER NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (post_id, media_id)
);
CREATE INDEX IF NOT EXISTS idx_social_post_media_post
    ON social_post_media(post_id, position);
CREATE INDEX IF NOT EXISTS idx_social_post_media_media
    ON social_post_media(media_id);

CREATE TABLE IF NOT EXISTS social_likes (
    post_id    INTEGER NOT NULL,
    steam64    TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (post_id, steam64)
);
CREATE INDEX IF NOT EXISTS idx_social_likes_steam ON social_likes(steam64);

CREATE TABLE IF NOT EXISTS social_follows (
    follower   TEXT NOT NULL,
    followee   TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (follower, followee)
);
CREATE INDEX IF NOT EXISTS idx_social_follows_followee
    ON social_follows(followee);

CREATE TABLE IF NOT EXISTS social_reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id     INTEGER NOT NULL,
    reporter    TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    created_at  INTEGER NOT NULL,
    resolved_by TEXT,
    resolved_at INTEGER,
    resolution  TEXT
);
CREATE INDEX IF NOT EXISTS idx_social_reports_state
    ON social_reports(resolved_at, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_social_reports_open
    ON social_reports(post_id, reporter) WHERE resolved_at IS NULL;
"""


# -- errores ------------------------------------------------------------------


class SocialError(ValueError):
    """Error controlado de la red social; las rutas usan `status_code`."""

    status_code = 422


class SocialValidationError(SocialError):
    """Validación del contrato (422)."""

    status_code = 422


class HandleTaken(SocialError):
    """El handle ya lo usa otra cuenta (409)."""

    status_code = 409


class HandleChangeTooSoon(SocialError):
    """El handle solo se cambia una vez cada 30 días (429)."""

    status_code = 429


class RateLimited(SocialError):
    """Límite de ritmo por cuenta superado (429)."""

    status_code = 429


class ReportExists(SocialError):
    """Ya hay una denuncia abierta de esa persona para ese post (409)."""

    status_code = 409


class ReportAlreadyResolved(SocialError):
    """La denuncia ya estaba resuelta (409)."""

    status_code = 409


def init_db(db_path: str | Path) -> None:
    """Crea las tablas de la red social. Idempotente."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


# -- validación ---------------------------------------------------------------


def validate_body(value: Any, *, has_media: bool = False) -> str:
    """Texto del post: 0–2000 caracteres; no vacío si no hay fotos."""
    if value is None:
        body = ""
    elif not isinstance(value, str):
        raise SocialValidationError("el texto debe ser texto")
    else:
        body = value.strip()
    if len(body) > MAX_BODY_CHARS:
        raise SocialValidationError(f"el texto supera {MAX_BODY_CHARS} caracteres")
    if not body and not has_media:
        raise SocialValidationError("el post está vacío")
    return body


def validate_display_name(value: Any) -> str:
    """Nombre visible: 1–40 caracteres tras `strip`."""
    if not isinstance(value, str):
        raise SocialValidationError("el nombre visible es obligatorio")
    name = value.strip()
    if not name:
        raise SocialValidationError("el nombre visible no puede estar vacío")
    if len(name) > MAX_DISPLAY_NAME_CHARS:
        raise SocialValidationError(
            f"el nombre visible supera {MAX_DISPLAY_NAME_CHARS} caracteres"
        )
    return name


def validate_bio(value: Any) -> str:
    """Bio: 0–300 caracteres tras `strip`."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SocialValidationError("la bio debe ser texto")
    bio = value.strip()
    if len(bio) > MAX_BIO_CHARS:
        raise SocialValidationError(f"la bio supera {MAX_BIO_CHARS} caracteres")
    return bio


def validate_handle(value: Any) -> str:
    """Handle: 3–20 caracteres `[a-z0-9_]` (en minúsculas)."""
    if not isinstance(value, str):
        raise SocialValidationError(
            f"el usuario debe tener de {MIN_HANDLE_CHARS} a {MAX_HANDLE_CHARS} "
            "caracteres [a-z0-9_]"
        )
    handle = value.strip()
    if HANDLE_RE.fullmatch(handle) is None:
        raise SocialValidationError(
            f"el usuario debe tener de {MIN_HANDLE_CHARS} a {MAX_HANDLE_CHARS} "
            "caracteres [a-z0-9_]"
        )
    return handle


def _decode_base64(encoded: Any, *, max_b64: int, max_bytes: int, label: str) -> bytes:
    if not isinstance(encoded, str):
        raise SocialValidationError(f"{label} inválida")
    if len(encoded) > max_b64:
        limit_mib = max_bytes // (1024 * 1024)
        raise SocialValidationError(f"{label} demasiado grande (máximo {limit_mib} MiB)")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise SocialValidationError(f"{label} no es base64 válido") from None
    if len(data) > max_bytes:
        limit_mib = max_bytes // (1024 * 1024)
        raise SocialValidationError(f"{label} demasiado grande (máximo {limit_mib} MiB)")
    return data


def validate_media(raw: Any) -> list[dict[str, Any]]:
    """Valida las fotos de un post (hasta 6, 4 MiB, PNG/JPEG/WebP por bytes)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise SocialValidationError("media debe ser una lista")
    if len(raw) > MAX_MEDIA:
        raise SocialValidationError(f"como mucho {MAX_MEDIA} fotos por post")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("data"), str):
            raise SocialValidationError("foto inválida")
        data = _decode_base64(
            item["data"],
            max_b64=MAX_MEDIA_B64_CHARS,
            max_bytes=MAX_MEDIA_BYTES,
            label="foto",
        )
        mime = sniff_image(data)
        if mime is None:
            raise SocialValidationError("la foto no es una imagen PNG, JPEG o WebP")
        alt_value = item.get("alt")
        if alt_value is None:
            alt = ""
        elif not isinstance(alt_value, str):
            raise SocialValidationError("el texto alternativo debe ser texto")
        else:
            alt = alt_value.strip()
        if len(alt) > MAX_ALT_CHARS:
            raise SocialValidationError(
                f"el texto alternativo supera {MAX_ALT_CHARS} caracteres"
            )
        width, height = image_size(data, mime)
        out.append(
            {
                "data": data,
                "mime": mime,
                "alt": alt,
                "width": width,
                "height": height,
            }
        )
    return out


def _checked_media(media: Any) -> list[dict[str, Any]]:
    """Acepta fotos ya validadas (bytes) o el JSON crudo del cliente."""
    if media is None:
        return []
    if isinstance(media, list) and media and all(
        isinstance(item, dict)
        and isinstance(item.get("data"), (bytes, bytearray))
        and isinstance(item.get("mime"), str)
        for item in media
    ):
        if len(media) > MAX_MEDIA:
            raise SocialValidationError(f"como mucho {MAX_MEDIA} fotos por post")
        clean: list[dict[str, Any]] = []
        for item in media:
            data = bytes(item["data"])
            mime = str(item["mime"])
            if len(data) > MAX_MEDIA_BYTES:
                raise SocialValidationError("foto demasiado grande (máximo 4 MiB)")
            if sniff_image(data) != mime:
                raise SocialValidationError(
                    "la foto no es una imagen PNG, JPEG o WebP"
                )
            alt = str(item.get("alt") or "").strip()
            if len(alt) > MAX_ALT_CHARS:
                raise SocialValidationError(
                    f"el texto alternativo supera {MAX_ALT_CHARS} caracteres"
                )
            width, height = item.get("width"), item.get("height")
            if not isinstance(width, int) or isinstance(width, bool):
                width = None
            if not isinstance(height, int) or isinstance(height, bool):
                height = None
            clean.append(
                {
                    "data": data,
                    "mime": mime,
                    "alt": alt,
                    "width": width,
                    "height": height,
                }
            )
        return clean
    return validate_media(media)


def validate_avatar(value: Any) -> tuple[bytes, str]:
    """Foto de perfil desde base64: PNG/JPEG/WebP de hasta 2 MiB."""
    data = _decode_base64(
        value,
        max_b64=MAX_AVATAR_B64_CHARS,
        max_bytes=MAX_AVATAR_BYTES,
        label="foto de perfil",
    )
    mime = sniff_image(data)
    if mime is None:
        raise SocialValidationError("la foto de perfil no es una imagen PNG, JPEG o WebP")
    return data, mime


def validate_report_reason(value: Any) -> str:
    """Motivo de denuncia: texto no vacío de hasta 500 caracteres."""
    if not isinstance(value, str):
        raise SocialValidationError("la denuncia necesita un motivo")
    reason = value.strip()
    if not reason:
        raise SocialValidationError("la denuncia necesita un motivo")
    if len(reason) > MAX_REPORT_REASON_CHARS:
        raise SocialValidationError(
            f"el motivo supera {MAX_REPORT_REASON_CHARS} caracteres"
        )
    return reason


def validate_resolution(value: Any) -> str:
    """Resolución de una denuncia: texto no vacío de hasta 300 caracteres."""
    if not isinstance(value, str):
        raise SocialValidationError("la resolución es obligatoria")
    resolution = value.strip()
    if not resolution:
        raise SocialValidationError("la resolución es obligatoria")
    if len(resolution) > MAX_RESOLUTION_CHARS:
        raise SocialValidationError(
            f"la resolución supera {MAX_RESOLUTION_CHARS} caracteres"
        )
    return resolution


def validate_hours(value: Any) -> float:
    """Horas de silencio: número > 0 y <= 1 año."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SocialValidationError("hours debe ser un número de horas")
    hours = float(value)
    if not (hours > 0) or hours > MAX_MUTE_HOURS:
        raise SocialValidationError(
            f"hours debe estar entre 1 y {MAX_MUTE_HOURS} horas"
        )
    return hours


def validate_mute_reason(value: Any) -> str:
    """Motivo del silencio: texto no vacío de hasta 300 caracteres."""
    if not isinstance(value, str):
        raise SocialValidationError("el silencio necesita un motivo")
    reason = value.strip()
    if not reason:
        raise SocialValidationError("el silencio necesita un motivo")
    if len(reason) > MAX_MUTE_REASON_CHARS:
        raise SocialValidationError(
            f"el motivo supera {MAX_MUTE_REASON_CHARS} caracteres"
        )
    return reason


def image_size(data: bytes, mime: str) -> tuple[int | None, int | None]:
    """Anchura y altura leídas de las cabeceras (mejor esfuerzo; `None` si no)."""
    try:
        if mime == "image/png":
            if len(data) >= 24 and data[12:16] == b"IHDR":
                width = int.from_bytes(data[16:20], "big")
                height = int.from_bytes(data[20:24], "big")
                if width > 0 and height > 0:
                    return width, height
        elif mime == "image/jpeg":
            index = 2
            while index + 4 <= len(data):
                if data[index] != 0xFF:
                    index += 1
                    continue
                marker = data[index + 1]
                if marker == 0xFF:
                    index += 1
                    continue
                if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                    index += 2
                    continue
                length = int.from_bytes(data[index + 2 : index + 4], "big")
                if length < 2:
                    break
                if marker in (
                    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
                ):
                    if index + 9 <= len(data):
                        height = int.from_bytes(data[index + 5 : index + 7], "big")
                        width = int.from_bytes(data[index + 7 : index + 9], "big")
                        if width > 0 and height > 0:
                            return width, height
                    break
                index += 2 + length
        elif mime == "image/webp" and len(data) >= 25:
            chunk = data[12:16]
            if chunk == b"VP8X" and len(data) >= 30:
                width = 1 + int.from_bytes(data[24:27], "little")
                height = 1 + int.from_bytes(data[27:30], "little")
                return width, height
            if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
                width = int.from_bytes(data[26:28], "little") & 0x3FFF
                height = int.from_bytes(data[28:30], "little") & 0x3FFF
                if width > 0 and height > 0:
                    return width, height
            if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
                bits = int.from_bytes(data[21:25], "little")
                width = (bits & 0x3FFF) + 1
                height = ((bits >> 14) & 0x3FFF) + 1
                return width, height
    except Exception:  # noqa: BLE001 - una cabecera rara no tumba la subida
        pass
    return None, None


def _record_id(value: Any) -> int | None:
    """Id de fila SQLite: entero en `1..MAX_RECORD_ID`; si no, `None`."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 1 or value > MAX_RECORD_ID:
        return None
    return value


def clean_default_display_name(value: Any) -> str:
    """Nombre por defecto limpio: recortado a 40 o «Jugador»."""
    text = str(value or "").strip()
    if not text:
        return DEFAULT_DISPLAY_NAME
    return text[:MAX_DISPLAY_NAME_CHARS]


def handle_base(name: str) -> str:
    """Base de handle a partir de un nombre: `[a-z0-9_]`, 3–20 caracteres."""
    folded = unicodedata.normalize("NFKD", str(name or ""))
    ascii_text = folded.encode("ascii", "ignore").decode("ascii").lower()
    base = re.sub(r"[^a-z0-9_]+", "_", ascii_text)
    base = re.sub(r"_+", "_", base).strip("_")
    if len(base) > MAX_HANDLE_CHARS:
        base = base[:MAX_HANDLE_CHARS]
    if not base:
        base = "jugador"
    while len(base) < MIN_HANDLE_CHARS:
        base += "1"
    return base


def _profile_row(row: Any) -> dict[str, Any]:
    return {
        "steam64": str(row["steam64"]),
        "handle": str(row["handle"]),
        "display_name": str(row["display_name"] or ""),
        "avatar_media_id": (
            None if row["avatar_media_id"] is None else int(row["avatar_media_id"])
        ),
        "bio": str(row["bio"] or ""),
        "handle_changed_at": (
            None if row["handle_changed_at"] is None else int(row["handle_changed_at"])
        ),
        "muted_until": (
            None if row["muted_until"] is None else int(row["muted_until"])
        ),
        "created_at": int(row["created_at"]),
    }


def _profile_json(
    row: dict[str, Any],
    *,
    steam_avatars: dict[str, str] | None = None,
    stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    steam64 = row["steam64"]
    avatar_id = row.get("avatar_media_id")
    out: dict[str, Any] = {
        "steam64": steam64,
        "handle": row["handle"],
        "display_name": row["display_name"],
        "bio": row["bio"],
        "avatar_url": f"/api/social/media/{avatar_id}" if avatar_id else None,
        "steam_avatar_url": (steam_avatars or {}).get(steam64) or None,
        "created_at": row["created_at"],
        "handle_changed_at": row["handle_changed_at"],
        "muted_until": row["muted_until"],
    }
    if stats is not None:
        out.update(stats)
    return out


#: Alias público del serializador de perfiles para las rutas.
profile_json = _profile_json


def _author_json(
    profile: dict[str, Any] | None,
    steam64: str,
    steam_avatars: dict[str, str] | None,
) -> dict[str, Any]:
    avatar_id = profile.get("avatar_media_id") if profile else None
    return {
        "steam64": steam64,
        "handle": str(profile["handle"]) if profile else "",
        "display_name": str(profile["display_name"]) if profile else steam64,
        "avatar_url": f"/api/social/media/{avatar_id}" if avatar_id else None,
        "steam_avatar_url": (steam_avatars or {}).get(steam64) or None,
    }


_REPORT_SELECT = """
SELECT r.id, r.post_id, r.reporter, r.reason, r.created_at,
       r.resolved_by, r.resolved_at, r.resolution,
       p.author AS post_author, p.body AS post_body,
       p.created_at AS post_created_at, p.hidden_at AS post_hidden_at,
       p.deleted_at AS post_deleted_at,
       a.handle AS post_handle, a.display_name AS post_display_name
FROM social_reports r
JOIN social_posts p ON p.id = r.post_id
LEFT JOIN social_profiles a ON a.steam64 = p.author
"""


def _report_json(row: Any) -> dict[str, Any]:
    author = str(row["post_author"])
    return {
        "id": int(row["id"]),
        "post_id": int(row["post_id"]),
        "reporter": str(row["reporter"]),
        "reason": str(row["reason"]),
        "created_at": int(row["created_at"]),
        "resolved_by": None if row["resolved_by"] is None else str(row["resolved_by"]),
        "resolved_at": None if row["resolved_at"] is None else int(row["resolved_at"]),
        "resolution": None if row["resolution"] is None else str(row["resolution"]),
        "post": {
            "id": int(row["post_id"]),
            "author": {
                "steam64": author,
                "handle": str(row["post_handle"] or ""),
                "display_name": str(row["post_display_name"] or author),
            },
            "body": str(row["post_body"] or ""),
            "created_at": int(row["post_created_at"]),
            "hidden": row["post_hidden_at"] is not None,
            "deleted": row["post_deleted_at"] is not None,
        },
    }


class SocialStore:
    """Perfiles, posts, fotos, likes, follows, denuncias y moderación."""

    def __init__(
        self, db_path: str | Path, *, clock: Callable[[], float] | None = None
    ) -> None:
        self.db_path = Path(db_path)
        self._clock = clock if clock is not None else time.time
        self._lock = threading.Lock()
        self._writes: dict[tuple[str, str], deque[float]] = {}
        self._played_cache: dict[str, tuple[bool, float]] = {}
        init_db(self.db_path)

    def _stamp(self, at: float | None = None) -> int:
        return int(float(self._clock() if at is None else at))

    # -- límite de ritmo --------------------------------------------------

    def _allow(self, bucket: str, account: str, limit: int, now: float | None) -> bool:
        moment = float(self._clock() if now is None else now)
        key = (bucket, str(account))
        with self._lock:
            window = self._writes.setdefault(key, deque())
            while window and moment - window[0] >= RATE_WINDOW_SECONDS:
                window.popleft()
            if len(window) >= limit:
                return False
            window.append(moment)
            return True

    def allow_post(self, account: str, now: float | None = None) -> bool:
        """¿Puede publicar ahora? 10 posts por hora y cuenta."""
        return self._allow("post", account, POSTS_PER_HOUR, now)

    def allow_like(self, account: str, now: float | None = None) -> bool:
        """¿Puede dar like o seguir ahora? 60 en total por hora y cuenta."""
        return self._allow("like", account, LIKES_PER_HOUR, now)

    # -- «ha jugado» y valores por defecto --------------------------------

    def has_played(
        self,
        steam64: str,
        now: float | None = None,
        snapshot_ids: Iterable[str] = (),
    ) -> bool:
        """¿Ese Steam64 aparece en una foto, en CFTools o en el registro de nombres?

        La respuesta se cachea unos minutos (`PARTICIPATION_TTL_SECONDS`).
        """
        key = str(steam64 or "").strip()
        if not key:
            return False
        moment = float(self._clock() if now is None else now)
        with self._lock:
            cached = self._played_cache.get(key)
            if cached is not None and moment < cached[1]:
                return cached[0]
        result = key in {str(item) for item in snapshot_ids if str(item)}
        if not result:
            conn = audit.connect(self.db_path)
            try:
                if conn.execute(
                    "SELECT 1 FROM cftools_identities WHERE steam64 = ? LIMIT 1",
                    (key,),
                ).fetchone() is not None:
                    result = True
                elif conn.execute(
                    "SELECT 1 FROM player_name_history "
                    "WHERE steam64 = ? AND source IN ('dayz', 'cftools') LIMIT 1",
                    (key,),
                ).fetchone() is not None:
                    result = True
            except sqlite3.OperationalError:
                pass  # tablas que aún no existen en una BD mínima
            finally:
                conn.close()
        with self._lock:
            self._played_cache[key] = (result, moment + PARTICIPATION_TTL_SECONDS)
        return result

    def last_played_name(self, steam64: str) -> str:
        """Último nick de juego guardado en el registro de nombres, o `""`."""
        key = str(steam64 or "").strip()
        if not key:
            return ""
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT name FROM player_name_history "
                "WHERE steam64 = ? AND source IN ('dayz', 'cftools') "
                "ORDER BY last_seen DESC, name ASC LIMIT 1",
                (key,),
            ).fetchone()
        except sqlite3.OperationalError:
            return ""
        finally:
            conn.close()
        return str(row["name"] or "").strip() if row is not None else ""

    # -- perfiles ---------------------------------------------------------

    def _free_handle(self, conn: Any, name: str) -> str:
        base = handle_base(name)
        candidate = base
        suffix_number = 2
        while conn.execute(
            "SELECT 1 FROM social_profiles WHERE handle = ? COLLATE NOCASE",
            (candidate,),
        ).fetchone() is not None:
            suffix = f"_{suffix_number}"
            candidate = base[: MAX_HANDLE_CHARS - len(suffix)] + suffix
            suffix_number += 1
            if suffix_number > 100_000:  # improbable: evita un bucle infinito
                raise SocialValidationError("no se pudo generar un usuario libre")
        return candidate

    def get_profile(self, steam64: str) -> dict[str, Any] | None:
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM social_profiles WHERE steam64 = ?", (str(steam64),)
            ).fetchone()
        finally:
            conn.close()
        return _profile_row(row) if row is not None else None

    def get_profile_by_handle(self, handle: str) -> dict[str, Any] | None:
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM social_profiles WHERE handle = ? COLLATE NOCASE",
                (str(handle or "").strip(),),
            ).fetchone()
        finally:
            conn.close()
        return _profile_row(row) if row is not None else None

    def ensure_profile(
        self,
        steam64: str,
        *,
        default_display_name: str = "",
        at: float | None = None,
    ) -> dict[str, Any]:
        """Devuelve el perfil de la cuenta y lo crea si falta (creación perezosa)."""
        key = str(steam64)
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM social_profiles WHERE steam64 = ?", (key,)
            ).fetchone()
            if row is None:
                display_name = clean_default_display_name(default_display_name)
                handle = self._free_handle(conn, display_name)
                conn.execute(
                    "INSERT INTO social_profiles "
                    "(steam64, handle, display_name, bio, created_at) "
                    "VALUES (?, ?, ?, '', ?)",
                    (key, handle, display_name, stamp),
                )
                row = conn.execute(
                    "SELECT * FROM social_profiles WHERE steam64 = ?", (key,)
                ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        assert row is not None
        return _profile_row(row)

    def update_profile(
        self,
        steam64: str,
        *,
        handle: Any = _UNSET,
        display_name: Any = _UNSET,
        bio: Any = _UNSET,
        avatar: tuple[bytes, str] | None = None,
        avatar_clear: bool = False,
        at: float | None = None,
    ) -> dict[str, Any] | None:
        """Edita el perfil; `None` si no existía (las rutas lo crean antes)."""
        key = str(steam64)
        stamp = self._stamp(at)
        if avatar is not None and avatar_clear:
            raise SocialValidationError("elige una foto nueva o quitarla, no las dos")
        clean_handle = _UNSET if handle is _UNSET else validate_handle(handle)
        clean_display = (
            _UNSET if display_name is _UNSET else validate_display_name(display_name)
        )
        clean_bio = _UNSET if bio is _UNSET else validate_bio(bio)
        if avatar is not None:
            data, mime = avatar
            if len(data) > MAX_AVATAR_BYTES:
                raise SocialValidationError(
                    "foto de perfil demasiado grande (máximo 2 MiB)"
                )
            if sniff_image(data) != mime:
                raise SocialValidationError(
                    "la foto de perfil no es una imagen PNG, JPEG o WebP"
                )
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM social_profiles WHERE steam64 = ?", (key,)
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            changes: dict[str, Any] = {}
            if clean_handle is not _UNSET and clean_handle != str(row["handle"]):
                changed_at = row["handle_changed_at"]
                if (
                    changed_at is not None
                    and float(stamp) - float(changed_at) < HANDLE_CHANGE_SECONDS
                ):
                    raise HandleChangeTooSoon(
                        "solo puedes cambiar el usuario una vez cada 30 días"
                    )
                clash = conn.execute(
                    "SELECT 1 FROM social_profiles "
                    "WHERE handle = ? COLLATE NOCASE AND steam64 <> ?",
                    (clean_handle, key),
                ).fetchone()
                if clash is not None:
                    raise HandleTaken("ese usuario ya está en uso")
                changes["handle"] = clean_handle
                changes["handle_changed_at"] = stamp
            if clean_display is not _UNSET:
                changes["display_name"] = clean_display
            if clean_bio is not _UNSET:
                changes["bio"] = clean_bio
            old_avatar = row["avatar_media_id"]
            if avatar_clear:
                changes["avatar_media_id"] = None
            elif avatar is not None:
                data, mime = avatar
                cursor = conn.execute(
                    "INSERT INTO social_media "
                    "(owner, mime, bytes, width, height, alt, created_at) "
                    "VALUES (?, ?, ?, NULL, NULL, '', ?)",
                    (key, mime, data, stamp),
                )
                changes["avatar_media_id"] = int(cursor.lastrowid or 0)
            if changes:
                assignments = ", ".join(f"{name} = ?" for name in changes)
                params = list(changes.values()) + [key]
                conn.execute(
                    f"UPDATE social_profiles SET {assignments} WHERE steam64 = ?",
                    params,
                )
            if old_avatar is not None and (
                avatar_clear or (avatar is not None)
            ):
                conn.execute(
                    "DELETE FROM social_media WHERE id = ? AND owner = ?",
                    (int(old_avatar), key),
                )
            row = conn.execute(
                "SELECT * FROM social_profiles WHERE steam64 = ?", (key,)
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        assert row is not None
        return _profile_row(row)

    def profile_stats(
        self, steam64: str, viewer_account: str | None = None, *, conn: Any = None
    ) -> dict[str, Any]:
        """Seguidores, seguidos, posts visibles y si el que mira le sigue."""
        own = conn is None
        if own:
            conn = audit.connect(self.db_path)
        try:
            followers = int(
                conn.execute(
                    "SELECT COUNT(*) AS total FROM social_follows WHERE followee = ?",
                    (str(steam64),),
                ).fetchone()["total"]
                or 0
            )
            following = int(
                conn.execute(
                    "SELECT COUNT(*) AS total FROM social_follows WHERE follower = ?",
                    (str(steam64),),
                ).fetchone()["total"]
                or 0
            )
            posts_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS total FROM social_posts "
                    "WHERE author = ? AND deleted_at IS NULL AND hidden_at IS NULL",
                    (str(steam64),),
                ).fetchone()["total"]
                or 0
            )
            followed_by_me = False
            if viewer_account and str(viewer_account) != str(steam64):
                followed_by_me = (
                    conn.execute(
                        "SELECT 1 FROM social_follows "
                        "WHERE follower = ? AND followee = ?",
                        (str(viewer_account), str(steam64)),
                    ).fetchone()
                    is not None
                )
        finally:
            if own:
                conn.close()
        return {
            "followers": followers,
            "following": following,
            "posts_count": posts_count,
            "followed_by_me": followed_by_me,
        }

    # -- posts ------------------------------------------------------------

    def _posts_json(
        self,
        conn: Any,
        rows: Sequence[Any],
        viewer: tuple[str, bool] | None,
        steam_avatars: dict[str, str] | None,
    ) -> list[dict[str, Any]]:
        if not rows:
            return []
        post_ids = [int(row["id"]) for row in rows]
        authors = sorted({str(row["author"]) for row in rows})
        placeholders = ", ".join("?" * len(authors))
        author_rows = conn.execute(
            f"SELECT * FROM social_profiles WHERE steam64 IN ({placeholders})",
            tuple(authors),
        ).fetchall()
        profiles = {str(item["steam64"]): _profile_row(item) for item in author_rows}

        media_placeholders = ", ".join("?" * len(post_ids))
        media_rows = conn.execute(
            "SELECT pm.post_id, pm.position, m.id, m.width, m.height, m.alt "
            "FROM social_post_media pm JOIN social_media m ON m.id = pm.media_id "
            f"WHERE pm.post_id IN ({media_placeholders}) "
            "ORDER BY pm.post_id ASC, pm.position ASC",
            tuple(post_ids),
        ).fetchall()
        media_by_post: dict[int, list[dict[str, Any]]] = {}
        for item in media_rows:
            media_by_post.setdefault(int(item["post_id"]), []).append(
                {
                    "id": int(item["id"]),
                    "url": f"/api/social/media/{int(item['id'])}",
                    "width": None if item["width"] is None else int(item["width"]),
                    "height": None if item["height"] is None else int(item["height"]),
                    "alt": str(item["alt"] or ""),
                }
            )

        viewer_account = str(viewer[0]) if viewer is not None else None
        can_moderate = bool(viewer[1]) if viewer is not None else False
        liked: set[int] = set()
        if viewer_account:
            like_rows = conn.execute(
                f"SELECT post_id FROM social_likes WHERE steam64 = ? "
                f"AND post_id IN ({media_placeholders})",
                (viewer_account, *post_ids),
            ).fetchall()
            liked = {int(item["post_id"]) for item in like_rows}

        out: list[dict[str, Any]] = []
        for row in rows:
            author = str(row["author"])
            post_id = int(row["id"])
            out.append(
                {
                    "id": post_id,
                    "author": _author_json(profiles.get(author), author, steam_avatars),
                    "body": str(row["body"] or ""),
                    "media": media_by_post.get(post_id, []),
                    "created_at": int(row["created_at"]),
                    "edited_at": (
                        None if row["edited_at"] is None else int(row["edited_at"])
                    ),
                    "like_count": int(row["like_count"]),
                    "liked_by_me": post_id in liked,
                    "can_delete": bool(
                        can_moderate
                        or (viewer_account is not None and viewer_account == author)
                    ),
                    "can_moderate": can_moderate,
                    "hidden": row["hidden_at"] is not None,
                }
            )
        return out

    def post_row(self, post_id: int) -> dict[str, Any] | None:
        """Fila mínima del post (autor, texto, estado) para autorizar escrituras."""
        rid = _record_id(post_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, author, body, created_at, edited_at, hidden_at, "
                "hidden_by, deleted_at, like_count FROM social_posts WHERE id = ?",
                (rid,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "author": str(row["author"]),
            "body": str(row["body"] or ""),
            "created_at": int(row["created_at"]),
            "edited_at": None if row["edited_at"] is None else int(row["edited_at"]),
            "hidden_at": None if row["hidden_at"] is None else int(row["hidden_at"]),
            "hidden_by": None if row["hidden_by"] is None else str(row["hidden_by"]),
            "deleted_at": (
                None if row["deleted_at"] is None else int(row["deleted_at"])
            ),
            "like_count": int(row["like_count"]),
        }

    def get_post(
        self,
        post_id: int,
        viewer: tuple[str, bool] | None = None,
        *,
        steam_avatars: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Post visible para `viewer` (oculto solo su autor y moderadores)."""
        rid = _record_id(post_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM social_posts WHERE id = ?", (rid,)
            ).fetchone()
            if row is None or row["deleted_at"] is not None:
                return None
            if row["hidden_at"] is not None:
                viewer_account = str(viewer[0]) if viewer is not None else None
                can_moderate = bool(viewer[1]) if viewer is not None else False
                if not can_moderate and viewer_account != str(row["author"]):
                    return None
            return self._posts_json(conn, [row], viewer, steam_avatars)[0]
        finally:
            conn.close()

    def create_post(
        self,
        author: str,
        *,
        body: Any,
        media: Any = None,
        at: float | None = None,
        viewer: tuple[str, bool] | None = None,
        steam_avatars: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Crea un post con su texto y fotos (valida y decodifica)."""
        clean_media = _checked_media(media)
        clean_body = validate_body(body, has_media=bool(clean_media))
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "INSERT INTO social_posts (author, body, created_at) VALUES (?, ?, ?)",
                (str(author), clean_body, stamp),
            )
            post_id = int(cursor.lastrowid or 0)
            for position, item in enumerate(clean_media):
                data = bytes(item["data"])
                mime = str(item["mime"])
                if sniff_image(data) != mime:
                    raise SocialValidationError(
                        "la foto no es una imagen PNG, JPEG o WebP"
                    )
                if len(data) > MAX_MEDIA_BYTES:
                    raise SocialValidationError(
                        "foto demasiado grande (máximo 4 MiB)"
                    )
                media_cursor = conn.execute(
                    "INSERT INTO social_media "
                    "(owner, mime, bytes, width, height, alt, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(author),
                        mime,
                        data,
                        item.get("width"),
                        item.get("height"),
                        str(item.get("alt") or ""),
                        stamp,
                    ),
                )
                media_id = int(media_cursor.lastrowid or 0)
                conn.execute(
                    "INSERT INTO social_post_media (post_id, media_id, position) "
                    "VALUES (?, ?, ?)",
                    (post_id, media_id, position),
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        look = viewer if viewer is not None else (str(author), False)
        created = self.get_post(post_id, look, steam_avatars=steam_avatars)
        assert created is not None
        return created

    def update_post(
        self,
        post_id: int,
        *,
        body: Any,
        at: float | None = None,
        viewer: tuple[str, bool] | None = None,
        steam_avatars: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Cambia solo el texto de un post vivo; `None` si no existe o borrado."""
        rid = _record_id(post_id)
        if rid is None:
            return None
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, author, deleted_at, "
                "(SELECT COUNT(*) FROM social_post_media pm WHERE pm.post_id = social_posts.id) AS media_count "
                "FROM social_posts WHERE id = ?",
                (rid,),
            ).fetchone()
            if row is None or row["deleted_at"] is not None:
                conn.rollback()
                return None
            clean_body = validate_body(body, has_media=int(row["media_count"]) > 0)
            conn.execute(
                "UPDATE social_posts SET body = ?, edited_at = ? WHERE id = ?",
                (clean_body, stamp, rid),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        look = viewer if viewer is not None else None
        return self.get_post(rid, look, steam_avatars=steam_avatars)

    def delete_post(self, post_id: int, at: float | None = None) -> bool:
        """Borrado lógico; False si no existe o ya estaba borrado."""
        rid = _record_id(post_id)
        if rid is None:
            return False
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE social_posts SET deleted_at = ? "
                "WHERE id = ? AND deleted_at IS NULL",
                (stamp, rid),
            )
            conn.commit()
            return cursor.rowcount == 1
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def set_hidden(
        self, post_id: int, moderator: str, hidden: bool, at: float | None = None
    ) -> bool:
        """Oculta o vuelve a mostrar un post vivo; False si no existe o borrado."""
        rid = _record_id(post_id)
        if rid is None:
            return False
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if hidden:
                cursor = conn.execute(
                    "UPDATE social_posts SET "
                    "hidden_by = CASE WHEN hidden_at IS NULL THEN ? ELSE hidden_by END, "
                    "hidden_at = COALESCE(hidden_at, ?) "
                    "WHERE id = ? AND deleted_at IS NULL",
                    (str(moderator), stamp, rid),
                )
            else:
                cursor = conn.execute(
                    "UPDATE social_posts SET hidden_at = NULL, hidden_by = NULL "
                    "WHERE id = ? AND deleted_at IS NULL",
                    (rid,),
                )
            conn.commit()
            return cursor.rowcount == 1
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # -- feeds ------------------------------------------------------------

    @staticmethod
    def _parse_cursor(cursor: str | None) -> tuple[float, int] | None:
        if cursor is None or str(cursor).strip() == "":
            return None
        try:
            return decode_before(str(cursor))
        except ValueError:
            raise SocialValidationError("cursor inválido") from None

    def feed(
        self,
        tab: str,
        viewer: tuple[str, bool],
        *,
        cursor: str | None = None,
        limit: int = FEED_PAGE_SIZE,
        steam_avatars: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Página de feed: `following` (sigues + tuyos) o `recent` (todos)."""
        if tab not in ("following", "recent"):
            raise SocialValidationError("tab inválida (following o recent)")
        position = self._parse_cursor(cursor)
        account = str(viewer[0])
        can_moderate = bool(viewer[1])
        clauses = ["p.deleted_at IS NULL"]
        params: list[Any] = []
        if not can_moderate:
            clauses.append("(p.hidden_at IS NULL OR p.author = ?)")
            params.append(account)
        if tab == "following":
            clauses.append(
                "(p.author = ? OR p.author IN "
                "(SELECT followee FROM social_follows WHERE follower = ?))"
            )
            params.extend([account, account])
        if position is not None:
            at, post_id = position
            clauses.append("(p.created_at < ? OR (p.created_at = ? AND p.id < ?))")
            params.extend([at, at, post_id])
        size = max(1, int(limit))
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT p.* FROM social_posts p WHERE "
                + " AND ".join(clauses)
                + " ORDER BY p.created_at DESC, p.id DESC LIMIT ?",
                (*params, size + 1),
            ).fetchall()
            more = len(rows) > size
            rows = rows[:size]
            posts = self._posts_json(conn, rows, viewer, steam_avatars)
        finally:
            conn.close()
        next_cursor = None
        if more and rows:
            last = rows[-1]
            next_cursor = encode_before(float(last["created_at"]), int(last["id"]))
        return {"posts": posts, "next_cursor": next_cursor}

    def author_posts(
        self,
        author: str,
        viewer: tuple[str, bool],
        *,
        cursor: str | None = None,
        limit: int = FEED_PAGE_SIZE,
        steam_avatars: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Posts visibles de un autor, del más nuevo al más viejo, por cursor."""
        position = self._parse_cursor(cursor)
        account = str(viewer[0])
        can_moderate = bool(viewer[1])
        clauses = ["p.author = ?", "p.deleted_at IS NULL"]
        params: list[Any] = [str(author)]
        if not can_moderate and account != str(author):
            clauses.append("p.hidden_at IS NULL")
        if position is not None:
            at, post_id = position
            clauses.append("(p.created_at < ? OR (p.created_at = ? AND p.id < ?))")
            params.extend([at, at, post_id])
        size = max(1, int(limit))
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT p.* FROM social_posts p WHERE "
                + " AND ".join(clauses)
                + " ORDER BY p.created_at DESC, p.id DESC LIMIT ?",
                (*params, size + 1),
            ).fetchall()
            more = len(rows) > size
            rows = rows[:size]
            posts = self._posts_json(conn, rows, viewer, steam_avatars)
        finally:
            conn.close()
        next_cursor = None
        if more and rows:
            last = rows[-1]
            next_cursor = encode_before(float(last["created_at"]), int(last["id"]))
        return {"posts": posts, "next_cursor": next_cursor}

    # -- likes y follows --------------------------------------------------

    def set_like(
        self, post_id: int, account: str, liked: bool, at: float | None = None
    ) -> dict[str, Any] | None:
        """Da o quita like de forma idempotente y devuelve el contador actual."""
        rid = _record_id(post_id)
        if rid is None:
            return None
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if liked:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO social_likes (post_id, steam64, created_at) "
                    "VALUES (?, ?, ?)",
                    (rid, str(account), stamp),
                )
                if cursor.rowcount == 1:
                    conn.execute(
                        "UPDATE social_posts SET like_count = like_count + 1 WHERE id = ?",
                        (rid,),
                    )
            else:
                cursor = conn.execute(
                    "DELETE FROM social_likes WHERE post_id = ? AND steam64 = ?",
                    (rid, str(account)),
                )
                if cursor.rowcount == 1:
                    conn.execute(
                        "UPDATE social_posts SET like_count = MAX(like_count - 1, 0) WHERE id = ?",
                        (rid,),
                    )
            row = conn.execute(
                "SELECT like_count FROM social_posts WHERE id = ?", (rid,)
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        if row is None:
            return None
        return {"liked": bool(liked), "like_count": int(row["like_count"])}

    def set_follow(
        self, follower: str, followee: str, following: bool, at: float | None = None
    ) -> dict[str, Any]:
        """Sigue o deja de seguir de forma idempotente."""
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if following:
                conn.execute(
                    "INSERT OR IGNORE INTO social_follows (follower, followee, created_at) "
                    "VALUES (?, ?, ?)",
                    (str(follower), str(followee), stamp),
                )
            else:
                conn.execute(
                    "DELETE FROM social_follows WHERE follower = ? AND followee = ?",
                    (str(follower), str(followee)),
                )
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM social_follows WHERE followee = ?",
                (str(followee),),
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {"following": bool(following), "followers": int(row["total"] or 0)}

    # -- fotos ------------------------------------------------------------

    def get_media(
        self, media_id: int, viewer: tuple[str, bool] | None
    ) -> dict[str, Any] | None:
        """Bytes de una foto si `viewer` puede verla; si no, `None` (404).

        Las fotos de un post oculto o borrado solo las ven su autor y quien
        tenga `social.moderate`. Las fotos de perfil las ve cualquier sesión.
        """
        rid = _record_id(media_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, owner, mime, bytes FROM social_media WHERE id = ?", (rid,)
            ).fetchone()
            if row is None:
                return None
            post = conn.execute(
                "SELECT p.author, p.hidden_at, p.deleted_at FROM social_post_media pm "
                "JOIN social_posts p ON p.id = pm.post_id "
                "WHERE pm.media_id = ? LIMIT 1",
                (rid,),
            ).fetchone()
        finally:
            conn.close()
        if post is not None and (
            post["hidden_at"] is not None or post["deleted_at"] is not None
        ):
            viewer_account = str(viewer[0]) if viewer is not None else None
            can_moderate = bool(viewer[1]) if viewer is not None else False
            is_author = viewer_account is not None and viewer_account == str(post["author"])
            if not (is_author or can_moderate):
                return None
        return {
            "id": int(row["id"]),
            "mime": str(row["mime"]),
            "data": bytes(row["bytes"]),
        }

    # -- denuncias y moderación -------------------------------------------

    def create_report(
        self, post_id: int, reporter: str, reason: Any, at: float | None = None
    ) -> dict[str, Any]:
        """Abre una denuncia; una sola abierta por persona y post."""
        rid = _record_id(post_id)
        if rid is None:
            raise SocialValidationError("post no encontrado")
        clean_reason = validate_report_reason(reason)
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT 1 FROM social_reports "
                "WHERE post_id = ? AND reporter = ? AND resolved_at IS NULL",
                (rid, str(reporter)),
            ).fetchone()
            if existing is not None:
                raise ReportExists("ya has denunciado este post")
            try:
                cursor = conn.execute(
                    "INSERT INTO social_reports "
                    "(post_id, reporter, reason, created_at) VALUES (?, ?, ?, ?)",
                    (rid, str(reporter), clean_reason, stamp),
                )
            except sqlite3.IntegrityError:
                raise ReportExists("ya has denunciado este post") from None
            report_id = int(cursor.lastrowid or 0)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.get_report(report_id)

    def get_report(self, report_id: int) -> dict[str, Any]:
        rid = _record_id(report_id)
        if rid is None:
            raise SocialValidationError("denuncia no encontrada")
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                _REPORT_SELECT + " WHERE r.id = ?", (rid,)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise SocialValidationError("denuncia no encontrada")
        return _report_json(row)

    def report_row(self, report_id: int) -> dict[str, Any] | None:
        rid = _record_id(report_id)
        if rid is None:
            return None
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                _REPORT_SELECT + " WHERE r.id = ?", (rid,)
            ).fetchone()
        finally:
            conn.close()
        return _report_json(row) if row is not None else None

    def list_reports(self, state: str = "open") -> list[dict[str, Any]]:
        """Denuncias abiertas o resueltas, de la más nueva a la más vieja."""
        if state not in ("open", "resolved"):
            raise SocialValidationError("state inválida (open o resolved)")
        clause = "WHERE r.resolved_at IS NULL" if state == "open" else "WHERE r.resolved_at IS NOT NULL"
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                _REPORT_SELECT + " " + clause + " ORDER BY r.created_at DESC, r.id DESC"
            ).fetchall()
        finally:
            conn.close()
        return [_report_json(row) for row in rows]

    def resolve_report(
        self,
        report_id: int,
        resolver: str,
        resolution: Any,
        at: float | None = None,
    ) -> dict[str, Any] | None:
        """Resuelve una denuncia abierta; `None` si no existe."""
        rid = _record_id(report_id)
        if rid is None:
            return None
        clean_resolution = validate_resolution(resolution)
        stamp = self._stamp(at)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, resolved_at FROM social_reports WHERE id = ?", (rid,)
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            if row["resolved_at"] is not None:
                raise ReportAlreadyResolved("la denuncia ya está resuelta")
            conn.execute(
                "UPDATE social_reports SET resolved_by = ?, resolved_at = ?, "
                "resolution = ? WHERE id = ? AND resolved_at IS NULL",
                (str(resolver), stamp, clean_resolution, rid),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.report_row(rid)

    def mute(
        self,
        steam64: str,
        hours: Any,
        reason: Any,
        at: float | None = None,
    ) -> dict[str, Any] | None:
        """Silencia una cuenta durante `hours`; `None` si no tiene perfil."""
        clean_hours = validate_hours(hours)
        validate_mute_reason(reason)
        moment = float(self._clock() if at is None else at)
        until = int(moment + clean_hours * 3600.0)
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE social_profiles SET muted_until = ? WHERE steam64 = ?",
                (until, str(steam64)),
            )
            row = conn.execute(
                "SELECT * FROM social_profiles WHERE steam64 = ?", (str(steam64),)
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        if cursor.rowcount != 1 or row is None:
            return None
        return _profile_row(row)

    def unmute(self, steam64: str) -> dict[str, Any] | None:
        """Quita el silencio de una cuenta; `None` si no tiene perfil."""
        conn = audit.connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE social_profiles SET muted_until = NULL WHERE steam64 = ?",
                (str(steam64),),
            )
            row = conn.execute(
                "SELECT * FROM social_profiles WHERE steam64 = ?", (str(steam64),)
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        if cursor.rowcount != 1 or row is None:
            return None
        return _profile_row(row)
