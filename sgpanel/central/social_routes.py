"""Rutas de la red social «Nexo» (fase 1) del modo central.

Solo existen en modo central: en standalone y en el agente no se montan.

- Cualquier sesión válida lee (feeds, posts, perfiles, fotos, `/me`).
- Publicar, dar like, seguir y denunciar exigen que la cuenta «haya jugado» en
  algún servidor de Nexo (y no estar silenciada); si no, 403 con un motivo
  claro. El resto de escrituras de perfil y la moderación no lo exigen.
- Todo POST, PATCH y DELETE exige CSRF.
- La moderación exige el permiso `social.moderate` y deja su evento en la
  auditoría `log_v3`; también se auditan crear, editar y borrar posts.
- Límite de ritmo por cuenta: 10 posts/hora y 60 likes+seguimientos/hora; la
  respuesta es 429 con un mensaje claro.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from .. import audit
from ..deps import (
    Principal,
    current_principal,
    form_or_json,
    get_config,
    now,
    require_csrf,
    require_perm,
)
from ..routes.orders import actor_text
from .social import (
    SocialError,
    SocialStore,
    SocialValidationError,
    _checked_media,
    profile_json as _profile_json_contract,
    validate_avatar,
    validate_body,
)

router = APIRouter()

MODERATE_PERM = "social.moderate"


def _central(request: Request) -> Any:
    return request.app.state.central


def _store(request: Request) -> SocialStore:
    return _central(request).social


def _account(principal: Principal) -> str:
    """Id del autor: el Steam64; en modo password, `password`."""
    return principal.steam64 or principal.kind or "password"


def _viewer(principal: Principal) -> tuple[str, bool]:
    return (_account(principal), bool(principal.has(MODERATE_PERM)))


def _steam_avatars(central: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for steam64, profile in central.steam_profiles().items():
        avatar = str(profile.get("avatar_url") or "")
        if avatar:
            out[str(steam64)] = avatar
    return out


def _snapshot_steam64s(central: Any) -> set[str]:
    """Steam64 de los jugadores que aparecen en las últimas fotos de servidor."""
    out: set[str] = set()
    try:
        snapshots = central.store.snapshots()
    except Exception:  # noqa: BLE001 - una foto rara no tumba la petición
        snapshots = []
    for snap in snapshots:
        state = snap.get("state") if isinstance(snap, dict) else None
        if not isinstance(state, dict):
            continue
        for player in state.get("players") or []:
            if isinstance(player, dict):
                steam64 = str(player.get("steam64") or "").strip()
                if steam64:
                    out.add(steam64)
        for group in state.get("groups") or []:
            if not isinstance(group, dict):
                continue
            for member in group.get("members") or []:
                if isinstance(member, dict):
                    steam64 = str(member.get("steam64") or "").strip()
                    if steam64:
                        out.add(steam64)
    return out


def _default_display_name(central: Any, store: SocialStore, account: str) -> str:
    """Último nick de juego, si no el de la foto, si no el de Steam, si no «Jugador»."""
    last = store.last_played_name(account)
    if last:
        return last
    try:
        dayz = str(central.dayz_names().get(account) or "").strip()
    except Exception:  # noqa: BLE001
        dayz = ""
    if dayz:
        return dayz
    profiles = central.steam_profiles()
    steam = str((profiles.get(account) or {}).get("name") or "").strip()
    return steam


def _ensure_profile(request: Request, principal: Principal, moment: float) -> dict[str, Any]:
    central = _central(request)
    store = _store(request)
    account = _account(principal)
    return store.ensure_profile(
        account,
        default_display_name=_default_display_name(central, store, account),
        at=moment,
    )


def _iso_utc(epoch: float) -> str:
    return dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _participation_state(
    request: Request,
    account: str,
    profile: dict[str, Any],
    moment: float,
) -> tuple[bool, str]:
    """`(can_participate, motivo)` de una cuenta para publicar/interactuar."""
    central = _central(request)
    store = _store(request)
    if not store.has_played(account, moment, _snapshot_steam64s(central)):
        return False, "Para publicar tienes que haber jugado en algún servidor de Nexo"
    muted_until = profile.get("muted_until")
    if muted_until is not None and float(muted_until) > float(moment):
        return False, f"Tu cuenta está silenciada hasta {_iso_utc(muted_until)}"
    return True, ""


def _require_participant(
    request: Request, principal: Principal, moment: float, verb: str = "publicar"
) -> dict[str, Any]:
    """Exige «ha jugado» y no estar silenciado; devuelve el perfil del autor."""
    account = _account(principal)
    profile = _ensure_profile(request, principal, moment)
    store = _store(request)
    central = _central(request)
    if not store.has_played(account, moment, _snapshot_steam64s(central)):
        raise HTTPException(
            403,
            f"Para {verb} tienes que haber jugado en algún servidor de Nexo",
        )
    muted_until = profile.get("muted_until")
    if muted_until is not None and float(muted_until) > float(moment):
        raise HTTPException(
            403, f"Tu cuenta está silenciada hasta {_iso_utc(muted_until)}"
        )
    return profile


def _social_error(exc: SocialError, *, status_code: int | None = None) -> HTTPException:
    return HTTPException(
        exc.status_code if status_code is None else status_code, str(exc)
    )


def _audit(
    request: Request,
    principal: Principal,
    action: str,
    *,
    target: str = "",
    detail: str = "",
    moment: float | None = None,
) -> None:
    cfg = get_config(request)
    audit.log_v3(
        cfg.db_path,
        action,
        steam64=principal.steam64,
        session_id=principal.session_id,
        ip=principal.ip,
        actor=actor_text(principal),
        target=target,
        result="ok",
        detail=detail,
        server_id=None,
        at=now(request) if moment is None else moment,
    )


def _me_payload(
    request: Request, principal: Principal, profile: dict[str, Any], moment: float
) -> dict[str, Any]:
    store = _store(request)
    central = _central(request)
    account = _account(principal)
    stats = store.profile_stats(profile["steam64"], account)
    payload = _profile_json_contract(
        profile, steam_avatars=_steam_avatars(central), stats=stats
    )
    can, reason = _participation_state(request, account, profile, moment)
    payload["can_participate"] = can
    payload["participate_reason"] = reason
    return payload


def _profile_payload(
    request: Request,
    row: dict[str, Any],
    viewer_account: str | None,
) -> dict[str, Any]:
    store = _store(request)
    central = _central(request)
    stats = store.profile_stats(row["steam64"], viewer_account)
    return _profile_json_contract(
        row, steam_avatars=_steam_avatars(central), stats=stats
    )


# -- lectura ------------------------------------------------------------------


@router.get("/api/social/feed")
async def api_social_feed(
    request: Request,
    tab: str = Query("following"),
    cursor: str | None = Query(None),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Feed paginado: `following` (los que sigues + los tuyos) o `recent`."""
    store = _store(request)
    try:
        page = store.feed(
            tab,
            _viewer(principal),
            cursor=cursor,
            steam_avatars=_steam_avatars(_central(request)),
        )
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    return JSONResponse(page)


@router.get("/api/social/me")
async def api_social_me(
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Perfil propio; lo crea de forma perezosa si todavía no existe."""
    moment = now(request)
    profile = _ensure_profile(request, principal, moment)
    return JSONResponse(_me_payload(request, principal, profile, moment))


@router.get("/api/social/profiles/{handle}")
async def api_social_profile(
    handle: str,
    request: Request,
    cursor: str | None = Query(None),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Perfil público por `@handle`, con sus contadores y sus posts por cursor."""
    store = _store(request)
    row = store.get_profile_by_handle(handle)
    if row is None:
        raise HTTPException(404, "perfil no encontrado")
    account = _account(principal)
    payload = _profile_payload(request, row, account)
    try:
        page = store.author_posts(
            row["steam64"],
            _viewer(principal),
            cursor=cursor,
            steam_avatars=_steam_avatars(_central(request)),
        )
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    payload["posts"] = page["posts"]
    payload["next_cursor"] = page["next_cursor"]
    return JSONResponse(payload)


@router.get("/api/social/posts/{post_id}")
async def api_social_post_get(
    post_id: int,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Un post visible para quien pregunta (oculto/borrado: 404 salvo autor/mod)."""
    post = _store(request).get_post(
        post_id,
        _viewer(principal),
        steam_avatars=_steam_avatars(_central(request)),
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    return JSONResponse(post)


@router.get("/api/social/media/{media_id}")
async def api_social_media(
    media_id: int,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> Response:
    """Bytes de una foto con su tipo detectado y caché privada."""
    media = _store(request).get_media(media_id, _viewer(principal))
    if media is None:
        raise HTTPException(404, "foto no encontrada")
    return Response(
        content=media["data"],
        media_type=media["mime"],
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Cache-Control": "private, max-age=86400",
        },
    )


@router.get("/api/social/reports")
async def api_social_reports(
    request: Request,
    state: str = Query("open"),
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Cola de denuncias abiertas o resueltas (`social.moderate`)."""
    try:
        reports = _store(request).list_reports(state)
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    return JSONResponse({"reports": reports})


# -- escritura de perfil ------------------------------------------------------


@router.patch("/api/social/me")
async def api_social_me_update(
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Edita handle, nombre visible, bio y foto propia (`avatar` o `avatar_clear`)."""
    require_csrf(request)
    body = await form_or_json(request)
    moment = now(request)
    _ensure_profile(request, principal, moment)
    store = _store(request)
    account = _account(principal)
    kwargs: dict[str, Any] = {}
    try:
        if "handle" in body:
            kwargs["handle"] = body.get("handle")
        if "display_name" in body:
            kwargs["display_name"] = body.get("display_name")
        if "bio" in body:
            kwargs["bio"] = body.get("bio")
        avatar_clear = body.get("avatar_clear", False)
        if not isinstance(avatar_clear, bool):
            raise SocialValidationError("avatar_clear debe ser booleano")
        raw_avatar = body.get("avatar")
        if raw_avatar not in (None, ""):
            if avatar_clear:
                raise SocialValidationError(
                    "elige una foto nueva o quitarla, no las dos"
                )
            kwargs["avatar"] = validate_avatar(raw_avatar)
        if avatar_clear:
            kwargs["avatar_clear"] = True
        row = store.update_profile(account, at=moment, **kwargs)
    except SocialError as exc:
        raise _social_error(exc) from None
    if row is None:
        row = _ensure_profile(request, principal, moment)
    return JSONResponse(_me_payload(request, principal, row, moment))


# -- escritura de posts y social ----------------------------------------------


@router.post("/api/social/posts")
async def api_social_post_create(
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Publica un post de texto con hasta 6 fotos."""
    require_csrf(request)
    body = await form_or_json(request)
    moment = now(request)
    _require_participant(request, principal, moment, "publicar")
    store = _store(request)
    account = _account(principal)
    try:
        clean_media = _checked_media(body.get("media"))
        clean_body = validate_body(body.get("body"), has_media=bool(clean_media))
    except SocialError as exc:
        raise _social_error(exc) from None
    if not store.allow_post(account, moment):
        raise HTTPException(429, "demasiados posts (máximo 10 por hora)")
    post = store.create_post(
        account,
        body=clean_body,
        media=clean_media,
        at=moment,
        viewer=_viewer(principal),
        steam_avatars=_steam_avatars(_central(request)),
    )
    _audit(
        request,
        principal,
        "social_post_create",
        target=str(post["id"]),
        detail=f"post_id={post['id']} media={len(post['media'])}",
        moment=moment,
    )
    return JSONResponse(post, status_code=201)


@router.patch("/api/social/posts/{post_id}")
async def api_social_post_update(
    post_id: int,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Edita solo el texto de un post propio."""
    require_csrf(request)
    body = await form_or_json(request)
    moment = now(request)
    store = _store(request)
    account = _account(principal)
    row = store.post_row(post_id)
    if row is None or row["deleted_at"] is not None:
        raise HTTPException(404, "post no encontrado")
    if row["author"] != account:
        raise HTTPException(403, "solo el autor puede editar el post")
    try:
        post = store.update_post(
            post_id,
            body=body.get("body"),
            at=moment,
            viewer=_viewer(principal),
            steam_avatars=_steam_avatars(_central(request)),
        )
    except SocialError as exc:
        raise _social_error(exc) from None
    if post is None:
        raise HTTPException(404, "post no encontrado")
    _audit(
        request,
        principal,
        "social_post_edit",
        target=str(post_id),
        detail=f"post_id={post_id}",
        moment=moment,
    )
    return JSONResponse(post)


@router.delete("/api/social/posts/{post_id}")
async def api_social_post_delete(
    post_id: int,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Borra lógicamente un post (autor o `social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account = _account(principal)
    row = store.post_row(post_id)
    if row is None or row["deleted_at"] is not None:
        raise HTTPException(404, "post no encontrado")
    is_moderator = principal.has(MODERATE_PERM)
    is_author = row["author"] == account
    if not (is_author or is_moderator):
        raise HTTPException(
            403, "solo el autor o un moderador puede borrar el post"
        )
    if not store.delete_post(post_id, at=moment):
        raise HTTPException(404, "post no encontrado")
    _audit(
        request,
        principal,
        "social_post_delete",
        target=str(post_id),
        detail=(
            f"post_id={post_id} author={row['author']} "
            f"by_moderator={bool(is_moderator and not is_author)}"
        ),
        moment=moment,
    )
    return JSONResponse({"ok": True})


@router.post("/api/social/posts/{post_id}/like")
async def api_social_like(
    post_id: int,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Da like (idempotente); 429 si se supera el límite de 60/hora."""
    require_csrf(request)
    moment = now(request)
    _require_participant(request, principal, moment, "dar like")
    store = _store(request)
    account = _account(principal)
    post = store.get_post(
        post_id, _viewer(principal), steam_avatars=_steam_avatars(_central(request))
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    if not store.allow_like(account, moment):
        raise HTTPException(
            429, "demasiadas acciones (máximo 60 likes y seguidos por hora)"
        )
    result = store.set_like(post_id, account, True, at=moment)
    if result is None:
        raise HTTPException(404, "post no encontrado")
    return JSONResponse(result)


@router.delete("/api/social/posts/{post_id}/like")
async def api_social_unlike(
    post_id: int,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Quita el like (idempotente)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account = _account(principal)
    post = store.get_post(
        post_id, _viewer(principal), steam_avatars=_steam_avatars(_central(request))
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    result = store.set_like(post_id, account, False, at=moment)
    if result is None:
        raise HTTPException(404, "post no encontrado")
    return JSONResponse(result)


@router.post("/api/social/follow/{handle}")
async def api_social_follow(
    handle: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Sigue a una cuenta (no a uno mismo); cuenta para el límite de 60/hora."""
    require_csrf(request)
    moment = now(request)
    _require_participant(request, principal, moment, "seguir")
    store = _store(request)
    account = _account(principal)
    target = store.get_profile_by_handle(handle)
    if target is None:
        raise HTTPException(404, "perfil no encontrado")
    if target["steam64"] == account:
        raise HTTPException(422, "no puedes seguirte a ti mismo")
    if not store.allow_like(account, moment):
        raise HTTPException(
            429, "demasiadas acciones (máximo 60 likes y seguidos por hora)"
        )
    result = store.set_follow(account, target["steam64"], True, at=moment)
    return JSONResponse(result)


@router.delete("/api/social/follow/{handle}")
async def api_social_unfollow(
    handle: str,
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Deja de seguir a una cuenta (idempotente)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account = _account(principal)
    target = store.get_profile_by_handle(handle)
    if target is None:
        raise HTTPException(404, "perfil no encontrado")
    result = store.set_follow(account, target["steam64"], False, at=moment)
    return JSONResponse(result)


@router.post("/api/social/reports")
async def api_social_report(
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Denuncia un post; una sola denuncia abierta por persona y post."""
    require_csrf(request)
    body = await form_or_json(request)
    moment = now(request)
    _require_participant(request, principal, moment, "denunciar")
    post_id = body.get("post_id")
    if isinstance(post_id, bool) or not isinstance(post_id, int):
        raise HTTPException(422, "post_id inválido")
    store = _store(request)
    post = store.get_post(
        post_id, _viewer(principal), steam_avatars=_steam_avatars(_central(request))
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    try:
        report = store.create_report(
            post_id, _account(principal), body.get("reason"), at=moment
        )
    except SocialError as exc:
        raise _social_error(exc) from None
    _audit(
        request,
        principal,
        "social_report",
        target=str(post_id),
        detail=f"report_id={report['id']} post_id={post_id}",
        moment=moment,
    )
    return JSONResponse(report, status_code=201)


# -- moderación ---------------------------------------------------------------


@router.post("/api/social/reports/{report_id}/resolve")
async def api_social_report_resolve(
    report_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Resuelve una denuncia abierta con su texto de resolución."""
    require_csrf(request)
    body = await form_or_json(request)
    moment = now(request)
    store = _store(request)
    try:
        report = store.resolve_report(
            report_id, _account(principal), body.get("resolution"), at=moment
        )
    except SocialError as exc:
        raise _social_error(exc) from None
    if report is None:
        raise HTTPException(404, "denuncia no encontrada")
    _audit(
        request,
        principal,
        "social_report_resolve",
        target=str(report_id),
        detail=f"report_id={report_id} resolution={report['resolution']}",
        moment=moment,
    )
    return JSONResponse(report)


@router.post("/api/social/posts/{post_id}/hide")
async def api_social_post_hide(
    post_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Oculta un post a los demás (`social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    if not store.set_hidden(post_id, _account(principal), True, at=moment):
        raise HTTPException(404, "post no encontrado")
    post = store.get_post(
        post_id, _viewer(principal), steam_avatars=_steam_avatars(_central(request))
    )
    assert post is not None
    _audit(
        request,
        principal,
        "social_post_hide",
        target=str(post_id),
        detail=f"post_id={post_id} author={post['author']['steam64']}",
        moment=moment,
    )
    return JSONResponse(post)


@router.post("/api/social/posts/{post_id}/unhide")
async def api_social_post_unhide(
    post_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Vuelve a mostrar un post oculto (`social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    if not store.set_hidden(post_id, _account(principal), False, at=moment):
        raise HTTPException(404, "post no encontrado")
    post = store.get_post(
        post_id, _viewer(principal), steam_avatars=_steam_avatars(_central(request))
    )
    assert post is not None
    _audit(
        request,
        principal,
        "social_post_unhide",
        target=str(post_id),
        detail=f"post_id={post_id} author={post['author']['steam64']}",
        moment=moment,
    )
    return JSONResponse(post)


@router.post("/api/social/mute/{handle}")
async def api_social_mute(
    handle: str,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Silencia una cuenta durante `hours` (`social.moderate`)."""
    require_csrf(request)
    body = await form_or_json(request)
    moment = now(request)
    store = _store(request)
    target = store.get_profile_by_handle(handle)
    if target is None:
        raise HTTPException(404, "perfil no encontrado")
    try:
        row = store.mute(
            target["steam64"], body.get("hours"), body.get("reason"), at=moment
        )
    except SocialError as exc:
        raise _social_error(exc) from None
    if row is None:
        raise HTTPException(404, "perfil no encontrado")
    _audit(
        request,
        principal,
        "social_mute",
        target=target["steam64"],
        detail=(
            f"handle={row['handle']} steam64={target['steam64']} "
            f"hours={body.get('hours')} "
            f"reason={str(body.get('reason') or '').strip()}"
        ),
        moment=moment,
    )
    return JSONResponse(_profile_payload(request, row, _account(principal)))


@router.delete("/api/social/mute/{handle}")
async def api_social_unmute(
    handle: str,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Quita el silencio de una cuenta (`social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    target = store.get_profile_by_handle(handle)
    if target is None:
        raise HTTPException(404, "perfil no encontrado")
    row = store.unmute(target["steam64"])
    if row is None:
        raise HTTPException(404, "perfil no encontrado")
    _audit(
        request,
        principal,
        "social_unmute",
        target=target["steam64"],
        detail=f"handle={row['handle']} steam64={target['steam64']}",
        moment=moment,
    )
    return JSONResponse(_profile_payload(request, row, _account(principal)))
