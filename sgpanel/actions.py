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
DEFAULT_BAN_REASON = "Baneado por un administrador"

# §1: `minutes` admitido por la API [0, 5256000] (0 = permanente, 10 años máx.).
MAX_BAN_MINUTES = 5_256_000
MAX_BAN_REASON = 120


class ActionError(Exception):
    """Error de acción con su código HTTP."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def sanitize_reason(reason: str | None, limit: int = 80, default: str = DEFAULT_KICK_REASON) -> str:
    text = re.sub(r"[\x00-\x1f\x7f\"]", " ", reason or "")
    text = " ".join(text.split())
    if not text:
        return default
    return text[:limit]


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


def _validate_guid(guid: str) -> str:
    text = str(guid or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", text):
        raise ActionError(400, f"GUID inválido (se esperan 32 hex): {guid!r}")
    return text.lower()


def _validate_minutes(minutes: object) -> int:
    value: object = minutes
    if isinstance(value, str):
        text = value.strip()
        value = int(text) if text.lstrip("-").isdigit() else text
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ActionError(400, "minutes debe ser un entero entre 0 y 5256000")
    if value < 0 or value > MAX_BAN_MINUTES:
        raise ActionError(400, f"minutes fuera de rango [0, {MAX_BAN_MINUTES}]: {value}")
    return value


def ban_player(
    cfg: Config,
    groups_state: GroupsState,
    steam64: str,
    minutes: object,
    reason: str | None,
    actor: str,
) -> dict:
    """Banea por GUID calculado: `ban <slot>` si está online, `addBan` si no.

    Después de la orden se relee `bans` y se confirma que el GUID aparece;
    fail-closed (503) si RCon no responde y 502 si el ban no se refleja.
    """
    steam = str(_validate_steam64(steam64))
    mins = _validate_minutes(minutes)
    guid = identity.steam64_to_guid(steam)
    clean_reason = sanitize_reason(reason, limit=MAX_BAN_REASON, default=DEFAULT_BAN_REASON)
    entry = find_group(groups_state.groups, steam) if groups_state.readable else None
    label = f"nombre={entry[1].name!r} grupo={entry[0].name!r}" if entry else "sin grupo"

    try:
        with RconClient(cfg.rcon.host, cfg.rcon.port, cfg.rcon.password, cfg.rcon.timeout) as client:
            players = client.players()
            target = next((player for player in players if player.guid.lower() == guid), None)
            mode = "online" if target is not None else "offline"
            if target is not None:
                client.ban(target.num, mins, clean_reason)
                detail = f"modo=online slot={target.num}"
            else:
                client.add_ban(guid, mins, clean_reason)
                detail = "modo=offline"
            bans = client.bans()
    except RconError as exc:
        audit.log(cfg.db_path, "ban", actor, target=steam, result="error", detail=str(exc))
        raise ActionError(503, f"RCon no disponible: {exc}") from exc

    if bans.find_guid(guid) is None:
        detail = f"{detail} {label} guid={guid} minutos={mins} motivo={clean_reason!r}"
        audit.log(
            cfg.db_path,
            "ban",
            actor,
            target=steam,
            result="error",
            detail=f"{detail} error=el ban no aparece en la lista tras la orden",
        )
        raise ActionError(
            502,
            "RCon aceptó la orden pero el ban no aparece en la lista",
        )

    audit.log(
        cfg.db_path,
        "ban",
        actor,
        target=steam,
        result="ok",
        detail=f"{detail} {label} guid={guid} minutos={mins} motivo={clean_reason!r}",
    )
    return {"mode": mode, "guid": guid, "minutes": mins, "reason": clean_reason}


def list_bans(cfg: Config, groups_state: GroupsState) -> dict:
    """Lista `bans` de RCon con steam64/nombre cuando el GUID casa con un miembro."""
    try:
        with RconClient(cfg.rcon.host, cfg.rcon.port, cfg.rcon.password, cfg.rcon.timeout) as client:
            bans = client.bans()
    except RconError as exc:
        raise ActionError(503, f"RCon no disponible: {exc}") from exc

    known: dict[str, Member] = {}
    for group in groups_state.groups if groups_state.readable else []:
        for member in group.members:
            try:
                known.setdefault(identity.steam64_to_guid(member.uid), member)
            except identity.IdentityError:
                continue

    guid_bans = []
    for ban in bans.guid_bans:
        member = known.get(ban.value.lower())
        guid_bans.append(
            {
                "index": ban.index,
                "guid": ban.value,
                "minutes_left": ban.minutes_left,
                "reason": ban.reason,
                "steam64": member.uid if member is not None else None,
                "name": member.name if member is not None else None,
            }
        )
    ip_bans = [
        {
            "index": ban.index,
            "ip": ban.value,
            "minutes_left": ban.minutes_left,
            "reason": ban.reason,
        }
        for ban in bans.ip_bans
    ]
    return {"guid_bans": guid_bans, "ip_bans": ip_bans}


def unban_guid(cfg: Config, guid: str, actor: str) -> dict:
    """Quita el ban de un GUID: relee la lista justo antes y verifica después.

    El índice de `removeBan` cambia cuando cambia la lista, así que se localiza
    la fila por GUID en una lectura fresca. Si tras la orden el ban sigue
    presente, 409 (no se finge éxito).
    """
    target = _validate_guid(guid)
    try:
        with RconClient(cfg.rcon.host, cfg.rcon.port, cfg.rcon.password, cfg.rcon.timeout) as client:
            first = client.bans()
            if first.find_guid(target) is None:
                audit.log(
                    cfg.db_path,
                    "unban",
                    actor,
                    target=target,
                    result="error",
                    detail="el GUID no está en la lista de bans",
                )
                raise ActionError(404, "ese GUID no está en la lista de bans")
            current = client.bans()  # relectura justo antes de la orden
            entry = current.find_guid(target)
            if entry is None:
                raise ActionError(404, "ese GUID ya no está en la lista de bans")
            client.remove_ban(entry.index)
            after = client.bans()
    except RconError as exc:
        audit.log(cfg.db_path, "unban", actor, target=target, result="error", detail=str(exc))
        raise ActionError(503, f"RCon no disponible: {exc}") from exc

    if after.find_guid(target) is not None:
        audit.log(
            cfg.db_path,
            "unban",
            actor,
            target=target,
            result="error",
            detail=f"índice={entry.index}; el ban sigue en la lista tras removeBan",
        )
        raise ActionError(
            409,
            f"se envió removeBan {entry.index} pero el GUID sigue en la lista de bans",
        )

    audit.log(
        cfg.db_path,
        "unban",
        actor,
        target=target,
        result="ok",
        detail=f"índice={entry.index} quitado de la lista",
    )
    return {"removed_index": entry.index}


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
