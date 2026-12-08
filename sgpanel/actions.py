"""Acciones V1: kick por RCon y reset de personaje (SPEC §5.2, §5.3)."""

from __future__ import annotations

import re
import time

from . import audit, identity
from .config import Config
from .rcon import RconClient, RconError
from .sources import adm as adm_source
from .sources import playersdb
from .sources.groups import Group, GroupsState, Member

DEFAULT_KICK_REASON = "Expulsado por un administrador"


class ActionError(Exception):
    """Error de acción con su código HTTP."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def sanitize_reason(reason: str | None) -> str:
    text = re.sub(r"[\x00-\x1f\x7f\"]", " ", reason or "")
    text = " ".join(text.split())
    if not text:
        return DEFAULT_KICK_REASON
    return text[:80]


def _validate_steam64(steam64: str) -> int:
    try:
        return identity.normalize_steam64(steam64)
    except identity.IdentityError as exc:
        raise ActionError(400, f"Steam64 inválido: {exc}") from exc


def _rcon_players(cfg: Config):
    try:
        with RconClient(cfg.rcon.host, cfg.rcon.port, cfg.rcon.password, cfg.rcon.timeout) as client:
            return client.players()
    except RconError as exc:
        raise ActionError(503, f"RCon no disponible: {exc}") from exc


def find_group(groups: list[Group], steam64: str) -> tuple[Group, Member] | None:
    for group in groups:
        member = group.member(steam64)
        if member is not None:
            return group, member
    return None


def kick_player(cfg: Config, groups_state: GroupsState, steam64: str, reason: str | None, actor: str) -> dict:
    value = _validate_steam64(steam64)
    steam = str(value)
    if not groups_state.readable:
        raise ActionError(
            409,
            "groups.json ilegible: no se puede resolver el GUID de BattlEye, no se expulsa por nombre",
        )
    entry = find_group(groups_state.groups, steam)
    if entry is None:
        raise ActionError(
            409,
            "ese Steam64 no aparece en ningún grupo: no hay GUID de BattlEye fiable para expulsar",
        )
    group, member = entry
    guid = identity.steam64_to_guid(steam)
    players = _rcon_players(cfg)
    target = next((p for p in players if p.guid == guid), None)
    if target is None:
        raise ActionError(
            409,
            "el GUID calculado no está en la lista RCon: el jugador no está online "
            "o la hipótesis Steam64->GUID no cuadra (no se adivina por nombre)",
        )
    clean_reason = sanitize_reason(reason)
    try:
        with RconClient(cfg.rcon.host, cfg.rcon.port, cfg.rcon.password, cfg.rcon.timeout) as client:
            client.kick(target.num, clean_reason)
    except RconError as exc:
        audit.log(cfg.db_path, "kick", actor, target=steam, result="error", detail=str(exc))
        raise ActionError(503, f"RCon no disponible: {exc}") from exc
    audit.log(
        cfg.db_path,
        "kick",
        actor,
        target=steam,
        result="ok",
        detail=f"slot={target.num} nombre={member.name!r} grupo={group.name!r} motivo={clean_reason!r}",
    )
    return {"kicked": member.name, "steam64": steam, "slot": target.num, "reason": clean_reason}


def _adm_latest_event(cfg: Config, uid: str, adm_latest: dict | None):
    """Último evento ADM del UID (del tailer si se pasa, si no leyendo el .ADM)."""
    if adm_latest is not None:
        return adm_latest.get(uid)
    try:
        state = adm_source.AdmTailer(cfg.dayz.profile_dir, cfg.dayz.adm_glob, None).poll()
    except Exception:
        return None
    return state.latest.get(uid)


def reset_character(
    cfg: Config,
    groups_state: GroupsState,
    steam64: str,
    actor: str,
    confirm: bool,
    adm_latest: dict | None = None,
) -> dict:
    """Reset de personaje según `[reset] mode` (default verificado: `delete`).

    Precondiciones duras (fail-closed): el jugador no está en la lista RCon
    `players` (RCon caído -> 503) y su última línea ADM es
    "has been disconnected" (sin desconexión posterior a la última conexión
    -> 409). Backup de players.db obligatorio antes de tocar la BD.
    """
    mode = (cfg.reset.mode or "delete").strip().lower()
    if mode == "pending":
        raise ActionError(
            409,
            "reset pendiente de verificación en caja: el botón está deshabilitado en la UI "
            "y la API no lo ejecuta (modo pending)",
        )
    value = _validate_steam64(steam64)
    steam = str(value)
    if not confirm:
        raise ActionError(400, "falta confirmación explícita (confirm=true)")

    uid = identity.steam64_to_uid(steam)
    guid = identity.steam64_to_guid(steam)

    # Fail-closed: si RCon falla no se puede demostrar que está offline.
    players = _rcon_players(cfg)
    if any(player.guid == guid for player in players):
        raise ActionError(409, "el jugador está online (lista RCon): desconéctalo antes del reset")

    # Segunda precondición verificada: última línea ADM = desconexión.
    event = _adm_latest_event(cfg, uid, adm_latest)
    if event is None or event.kind != "disconnected":
        raise ActionError(
            409,
            "sin línea ADM de desconexión posterior a la última conexión "
            f"(último evento ADM: {event.kind if event else 'ninguno'}): no se resetea",
        )

    try:
        rows = playersdb.list_players(cfg.dayz.players_db)
    except playersdb.PlayerDbError as exc:
        raise ActionError(503, f"players.db no disponible: {exc}") from exc
    db_path = cfg.dayz.players_db
    if db_path is None:
        raise ActionError(503, "dayz.players_db no configurado")
    row = rows.get(uid)
    if row is None:
        raise ActionError(404, "ese UID no existe en players.db (¿Steam64 incorrecto o personaje borrado?)")

    note = f"alive_antes={row.alive} data_bytes={row.data_bytes}"
    if mode == "queued":
        audit.add_pending_reset(cfg.db_path, uid, actor, note)
        audit.log(
            cfg.db_path,
            "reset",
            actor,
            target=steam,
            result="queued",
            detail=f"modo=queued uid={uid} {note}",
        )
        return {"status": "queued", "steam64": steam, "uid": uid, "mode": mode}

    try:
        backup = playersdb.backup_players_db(db_path, cfg.backups_dir, keep=20)
    except (playersdb.PlayerDbError, OSError) as exc:
        audit.log(cfg.db_path, "reset", actor, target=steam, result="error", detail=f"backup: {exc}")
        raise ActionError(503, f"no se pudo hacer backup de players.db: {exc}") from exc

    try:
        affected = playersdb.reset_uid(db_path, uid, mode)
    except (playersdb.PlayerDbError, ValueError) as exc:
        audit.log(
            cfg.db_path,
            "reset",
            actor,
            target=steam,
            result="error",
            detail=f"modo={mode} backup={backup} error={exc}",
        )
        raise ActionError(500, f"fallo al resetear: {exc}") from exc

    audit.log(
        cfg.db_path,
        "reset",
        actor,
        target=steam,
        result="ok",
        detail=f"modo={mode} uid={uid} filas={affected} backup={backup} {note}",
    )
    return {
        "status": "done",
        "mode": mode,
        "steam64": steam,
        "uid": uid,
        "affected": affected,
        "backup": str(backup),
        "at": time.time(),
    }
