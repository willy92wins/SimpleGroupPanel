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
from ..config import STEAM64_RE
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
from ..turns import ActionRoute, in_turn
from .social import (
    MAX_ALERTS_READ_IDS,
    MAX_RECORD_ID,
    OFFICIAL_ACCOUNT,
    OFFICIAL_HANDLE,
    SocialError,
    SocialStore,
    SocialValidationError,
    _author_json as _author_payload,
    _checked_media,
    clean_default_display_name,
    profile_json as _profile_json_contract,
    validate_avatar,
    validate_body,
    validate_comment_body,
)

router = APIRouter(route_class=ActionRoute)

MODERATE_PERM = "social.moderate"
OFFICIAL_PERM = "social.official"


def _central(request: Request) -> Any:
    return request.app.state.central


def _store(request: Request) -> SocialStore:
    return _central(request).social


def _account(principal: Principal) -> str:
    """Id del autor: el Steam64; en modo password, `password`."""
    return principal.steam64 or principal.kind or "password"


def _viewer(principal: Principal) -> tuple[str, bool]:
    return (_account(principal), bool(principal.has(MODERATE_PERM)))


def _admin_accounts(request: Request) -> frozenset[str]:
    """Cuentas con etiqueta Admin: dueños + `social.badge` activo (una consulta)."""
    central = _central(request)
    owners = {
        str(item).strip()
        for item in central.cfg.auth.owner_steam64
        if str(item).strip()
    }
    return frozenset(owners | set(_store(request).badge_accounts()))


def _actor_view(
    principal: Principal, acting_as: str | None
) -> tuple[str, tuple[str, bool], bool]:
    """Resuelve quién actúa: `(cuenta, viewer, acting_as_official)`.

    Sin `as`, la cuenta real. `as=nexo` exige `social.official`; cualquier
    otro valor es 422. Con `as=nexo`, los poderes de moderación siguen siendo
    los de la cuenta real.
    """
    can_moderate = bool(principal.has(MODERATE_PERM))
    if acting_as is not None:
        if acting_as != OFFICIAL_HANDLE:
            raise HTTPException(422, "as inválido (solo nexo)")
        if not principal.has(OFFICIAL_PERM):
            raise HTTPException(403, "no puedes usar la cuenta oficial")
        return (
            OFFICIAL_ACCOUNT,
            (OFFICIAL_ACCOUNT, can_moderate),
            True,
        )
    account = _account(principal)
    return account, (account, can_moderate), False


def _with_as(detail: str, acting_as_official: bool) -> str:
    """Añade `as=nexo` al detalle de auditoría de una escritura como Nexo."""
    if not acting_as_official:
        return detail
    return f"{detail} as=nexo" if detail else "as=nexo"


def _avatars_from_steam_profiles(
    profiles: dict[str, dict[str, str]],
) -> dict[str, str]:
    out: dict[str, str] = {}
    for steam64, profile in profiles.items():
        avatar = str((profile or {}).get("avatar_url") or "")
        if avatar:
            out[str(steam64)] = avatar
    return out


def _steam_avatars(central: Any) -> dict[str, str]:
    return _avatars_from_steam_profiles(central.steam_profiles())


def _snapshot_steam64s(central: Any) -> set[str]:
    """Steam64 de los jugadores que aparecen en las últimas fotos de servidor."""
    out: set[str] = set()
    try:
        photos = [central.store.photo(server.id) for server in central.spec.servers]
    except Exception:  # noqa: BLE001 - una foto rara no tumba la petición
        photos = []
    for snap in photos:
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


def _default_display_name(
    central: Any,
    store: SocialStore,
    account: str,
    *,
    steam_profiles: dict[str, dict[str, str]] | None = None,
    dayz_names: dict[str, str] | None = None,
) -> str:
    """Último nick de juego, si no el de la foto, si no el de Steam, si no
    el de CFTools, si no «Jugador»."""
    last = store.last_played_name(account)
    if last:
        return clean_default_display_name(last)
    if dayz_names is None:
        try:
            dayz_names = central.dayz_names()
        except Exception:  # noqa: BLE001
            dayz_names = {}
    dayz = str(dayz_names.get(account) or "").strip()
    if dayz:
        return clean_default_display_name(dayz)
    if steam_profiles is None:
        steam_profiles = central.steam_profiles()
    steam = str((steam_profiles.get(account) or {}).get("name") or "").strip()
    if steam:
        return clean_default_display_name(steam)
    cftools = store.cftools_name(account)
    if cftools:
        return clean_default_display_name(cftools)
    return clean_default_display_name("")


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
    request: Request,
    principal: Principal,
    moment: float,
    verb: str = "publicar",
    *,
    acting_as_official: bool = False,
) -> dict[str, Any]:
    """Exige «ha jugado» y no estar silenciado; devuelve el perfil del autor.

    Actuar como la cuenta oficial no pide haber jugado ni mira si la cuenta
    real está silenciada.
    """
    store = _store(request)
    if acting_as_official:
        return store.official_profile()
    account = _account(principal)
    profile = _ensure_profile(request, principal, moment)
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
    request: Request,
    principal: Principal,
    profile: dict[str, Any],
    moment: float,
    *,
    acting_as_official: bool = False,
    admin_accounts: frozenset[str] | None = None,
) -> dict[str, Any]:
    store = _store(request)
    central = _central(request)
    admins = _admin_accounts(request) if admin_accounts is None else admin_accounts
    steam_avatars = _steam_avatars(central)
    account = str(profile["steam64"])
    stats = store.profile_stats(profile["steam64"], account)
    payload = _profile_json_contract(
        profile,
        steam_avatars=steam_avatars,
        stats=stats,
        admin_accounts=admins,
    )
    if acting_as_official:
        payload["can_participate"] = True
        payload["participate_reason"] = ""
    else:
        can, reason = _participation_state(request, _account(principal), profile, moment)
        payload["can_participate"] = can
        payload["participate_reason"] = reason
    can_act = bool(principal.has(OFFICIAL_PERM))
    official_profile = store.get_profile(OFFICIAL_ACCOUNT) if can_act else None
    if can_act and official_profile is None:
        official_profile = store.official_profile()
    payload["can_act_as_official"] = can_act
    payload["official"] = (
        _author_payload(
            official_profile, OFFICIAL_ACCOUNT, steam_avatars, admins
        )
        if can_act and official_profile is not None
        else None
    )
    payload["acting_as_official"] = acting_as_official
    return payload


def _profile_payload(
    request: Request,
    row: dict[str, Any],
    viewer_account: str | None,
    *,
    admin_accounts: frozenset[str] | None = None,
) -> dict[str, Any]:
    store = _store(request)
    central = _central(request)
    admins = _admin_accounts(request) if admin_accounts is None else admin_accounts
    stats = store.profile_stats(row["steam64"], viewer_account)
    return _profile_json_contract(
        row,
        steam_avatars=_steam_avatars(central),
        stats=stats,
        admin_accounts=admins,
    )


# -- lectura ------------------------------------------------------------------


@router.get("/api/social/feed")
@in_turn  # apunta los fijados que ya ha enseñado
def api_social_feed(
    request: Request,
    tab: str = Query("following"),
    cursor: str | None = Query(None),
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Feed paginado: `following`, `recent` o `foryou` («Para ti»)."""
    store = _store(request)
    _, viewer, _ = _actor_view(principal, acting_as)
    admins = _admin_accounts(request)
    try:
        page = store.feed(
            tab,
            viewer,
            cursor=cursor,
            steam_avatars=_steam_avatars(_central(request)),
            admin_accounts=admins,
        )
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    return JSONResponse(page)


@router.get("/api/social/me")
@in_turn  # crea el perfil si falta
def api_social_me(
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Perfil propio (o el de Nexo con `as=nexo`); lo crea si falta."""
    moment = now(request)
    _, _, acting_official = _actor_view(principal, acting_as)
    admins = _admin_accounts(request)
    store = _store(request)
    if acting_official:
        profile = store.official_profile()
    else:
        profile = _ensure_profile(request, principal, moment)
    return JSONResponse(
        _me_payload(
            request,
            principal,
            profile,
            moment,
            acting_as_official=acting_official,
            admin_accounts=admins,
        )
    )


@router.get("/api/social/profiles/{handle}")
async def api_social_profile(
    handle: str,
    request: Request,
    cursor: str | None = Query(None),
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Perfil público por `@handle`, con sus contadores y sus posts por cursor."""
    store = _store(request)
    account, viewer, _ = _actor_view(principal, acting_as)
    admins = _admin_accounts(request)
    row = store.get_profile_by_handle(handle)
    if row is None:
        raise HTTPException(404, "perfil no encontrado")
    payload = _profile_payload(request, row, account, admin_accounts=admins)
    try:
        page = store.author_posts(
            row["steam64"],
            viewer,
            cursor=cursor,
            steam_avatars=_steam_avatars(_central(request)),
            admin_accounts=admins,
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
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Un post visible para quien pregunta (oculto/borrado: 404 salvo autor/mod)."""
    _, viewer, _ = _actor_view(principal, acting_as)
    admins = _admin_accounts(request)
    post = _store(request).get_post(
        post_id,
        viewer,
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=admins,
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    return JSONResponse(post)


@router.get("/api/social/media/{media_id}")
async def api_social_media(
    media_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> Response:
    """Bytes de una foto con su tipo detectado y caché privada."""
    _, viewer, _ = _actor_view(principal, acting_as)
    media = _store(request).get_media(media_id, viewer)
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
    """Cola de denuncias abiertas o resueltas (`social.moderate`). Ignora `as`."""
    admins = _admin_accounts(request)
    try:
        reports = _store(request).list_reports(state, admin_accounts=admins)
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    return JSONResponse({"reports": reports})


# -- escritura de perfil ------------------------------------------------------


@router.patch("/api/social/me")
def api_social_me_update(
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Edita handle, nombre visible, bio y foto propia (`avatar` o `avatar_clear`)."""
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    account, _, acting_official = _actor_view(principal, acting_as)
    admins = _admin_accounts(request)
    store = _store(request)
    if acting_official:
        store.official_profile()
    else:
        _ensure_profile(request, principal, moment)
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
        row = (
            store.official_profile()
            if acting_official
            else _ensure_profile(request, principal, moment)
        )
    if acting_official:
        _audit(
            request,
            principal,
            "social_profile_update",
            target=OFFICIAL_ACCOUNT,
            detail=_with_as("profile=nexo", True),
            moment=moment,
        )
    return JSONResponse(
        _me_payload(
            request,
            principal,
            row,
            moment,
            acting_as_official=acting_official,
            admin_accounts=admins,
        )
    )


# -- escritura de posts y social ----------------------------------------------


@router.post("/api/social/posts")
def api_social_post_create(
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Publica un post de texto con hasta 6 fotos y cita opcional (`quote_of`)."""
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    account, viewer, acting_official = _actor_view(principal, acting_as)
    _require_participant(
        request,
        principal,
        moment,
        "publicar",
        acting_as_official=acting_official,
    )
    store = _store(request)
    admins = _admin_accounts(request)
    steam_avatars = _steam_avatars(_central(request))
    try:
        clean_media = _checked_media(body.get("media"))
        clean_body = validate_body(body.get("body"), has_media=bool(clean_media))
    except SocialError as exc:
        raise _social_error(exc) from None
    quote_of = body.get("quote_of")
    quote_rid: int | None = None
    if quote_of is not None:
        if isinstance(quote_of, bool) or not isinstance(quote_of, int) or quote_of < 1:
            raise HTTPException(422, "quote_of inválido")
        target = store.get_post(
            quote_of,
            viewer,
            steam_avatars=steam_avatars,
            admin_accounts=admins,
        )
        if target is None:
            raise HTTPException(404, "post citado no encontrado")
        quote_rid = quote_of
    if not store.allow_post(account, moment):
        raise HTTPException(429, "demasiados posts (máximo 10 por hora)")
    post = store.create_post(
        account,
        body=clean_body,
        media=clean_media,
        quote_of=quote_rid,
        at=moment,
        viewer=viewer,
        steam_avatars=steam_avatars,
        admin_accounts=admins,
    )
    detail = f"post_id={post['id']} media={len(post['media'])}"
    if quote_rid is not None:
        detail += f" quote_of={quote_rid}"
    _audit(
        request,
        principal,
        "social_post_create",
        target=str(post["id"]),
        detail=_with_as(detail, acting_official),
        moment=moment,
    )
    return JSONResponse(post, status_code=201)


@router.patch("/api/social/posts/{post_id}")
def api_social_post_update(
    post_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Edita solo el texto de un post propio."""
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    store = _store(request)
    account, viewer, acting_official = _actor_view(principal, acting_as)
    admins = _admin_accounts(request)
    row = store.post_row(post_id)
    if row is None or row["deleted_at"] is not None:
        raise HTTPException(404, "post no encontrado")
    if row["author"] != account:
        raise HTTPException(403, "solo el autor puede editar el post")
    # Como publicar: el texto puede cambiar entero, y avisa a quien se mencione de nuevo.
    _require_participant(
        request, principal, moment, "editar", acting_as_official=acting_official
    )
    try:
        post = store.update_post(
            post_id,
            body=body.get("body"),
            at=moment,
            viewer=viewer,
            steam_avatars=_steam_avatars(_central(request)),
            admin_accounts=admins,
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
        detail=_with_as(f"post_id={post_id}", acting_official),
        moment=moment,
    )
    return JSONResponse(post)


@router.delete("/api/social/posts/{post_id}")
def api_social_post_delete(
    post_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Borra lógicamente un post (autor o `social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account, _, acting_official = _actor_view(principal, acting_as)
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
        detail=_with_as(
            f"post_id={post_id} author={row['author']} "
            f"by_moderator={bool(is_moderator and not is_author)}",
            acting_official,
        ),
        moment=moment,
    )
    return JSONResponse({"ok": True})


@router.post("/api/social/posts/{post_id}/like")
def api_social_like(
    post_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Da like (idempotente); 429 si se supera el límite de 60/hora."""
    require_csrf(request)
    moment = now(request)
    account, viewer, acting_official = _actor_view(principal, acting_as)
    _require_participant(
        request,
        principal,
        moment,
        "dar like",
        acting_as_official=acting_official,
    )
    store = _store(request)
    admins = _admin_accounts(request)
    post = store.get_post(
        post_id,
        viewer,
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=admins,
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
    if acting_official:
        _audit(
            request,
            principal,
            "social_like",
            target=str(post_id),
            detail=_with_as(f"post_id={post_id}", True),
            moment=moment,
        )
    return JSONResponse(result)


@router.delete("/api/social/posts/{post_id}/like")
def api_social_unlike(
    post_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Quita el like (idempotente)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account, viewer, acting_official = _actor_view(principal, acting_as)
    admins = _admin_accounts(request)
    post = store.get_post(
        post_id,
        viewer,
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=admins,
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    result = store.set_like(post_id, account, False, at=moment)
    if result is None:
        raise HTTPException(404, "post no encontrado")
    if acting_official:
        _audit(
            request,
            principal,
            "social_unlike",
            target=str(post_id),
            detail=_with_as(f"post_id={post_id}", True),
            moment=moment,
        )
    return JSONResponse(result)


@router.post("/api/social/follow/{handle}")
def api_social_follow(
    handle: str,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Sigue a una cuenta (no a uno mismo); cuenta para el límite de 60/hora."""
    require_csrf(request)
    moment = now(request)
    account, _, acting_official = _actor_view(principal, acting_as)
    _require_participant(
        request,
        principal,
        moment,
        "seguir",
        acting_as_official=acting_official,
    )
    store = _store(request)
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
    if acting_official:
        _audit(
            request,
            principal,
            "social_follow",
            target=target["steam64"],
            detail=_with_as(
                f"handle={target['handle']} steam64={target['steam64']}", True
            ),
            moment=moment,
        )
    return JSONResponse(result)


@router.delete("/api/social/follow/{handle}")
def api_social_unfollow(
    handle: str,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Deja de seguir a una cuenta (idempotente)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account, _, acting_official = _actor_view(principal, acting_as)
    target = store.get_profile_by_handle(handle)
    if target is None:
        raise HTTPException(404, "perfil no encontrado")
    result = store.set_follow(account, target["steam64"], False, at=moment)
    if acting_official:
        _audit(
            request,
            principal,
            "social_unfollow",
            target=target["steam64"],
            detail=_with_as(
                f"handle={target['handle']} steam64={target['steam64']}", True
            ),
            moment=moment,
        )
    return JSONResponse(result)


@router.post("/api/social/reports")
def api_social_report(
    request: Request,
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Denuncia un post o un comentario; una abierta por persona y objetivo.

    Las denuncias ignoran `as`: siempre las hace la cuenta real.
    """
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    _require_participant(request, principal, moment, "denunciar")
    post_id = body.get("post_id")
    comment_id = body.get("comment_id")
    has_post = post_id is not None
    has_comment = comment_id is not None
    if has_post == has_comment:
        raise HTTPException(422, "indica post_id o comment_id (solo uno)")
    store = _store(request)
    account = _account(principal)
    admins = _admin_accounts(request)
    if has_post:
        if isinstance(post_id, bool) or not isinstance(post_id, int):
            raise HTTPException(422, "post_id inválido")
        post = store.get_post(
            post_id,
            _viewer(principal),
            steam_avatars=_steam_avatars(_central(request)),
            admin_accounts=admins,
        )
        if post is None:
            raise HTTPException(404, "post no encontrado")
        try:
            report = store.create_report(
                post_id,
                account,
                body.get("reason"),
                at=moment,
                admin_accounts=admins,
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
    if isinstance(comment_id, bool) or not isinstance(comment_id, int):
        raise HTTPException(422, "comment_id inválido")
    comment = store.get_comment(
        comment_id,
        _viewer(principal),
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=admins,
    )
    if comment is None:
        raise HTTPException(404, "comentario no encontrado")
    try:
        report = store.create_report(
            comment["post_id"],
            account,
            body.get("reason"),
            at=moment,
            comment_id=comment_id,
            admin_accounts=admins,
        )
    except SocialError as exc:
        raise _social_error(exc) from None
    _audit(
        request,
        principal,
        "social_report",
        target=str(comment_id),
        detail=(
            f"report_id={report['id']} post_id={report['post_id']} "
            f"comment_id={comment_id}"
        ),
        moment=moment,
    )
    return JSONResponse(report, status_code=201)


# -- moderación ---------------------------------------------------------------


@router.post("/api/social/reports/{report_id}/resolve")
def api_social_report_resolve(
    report_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Resuelve una denuncia abierta con su texto de resolución."""
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    store = _store(request)
    admins = _admin_accounts(request)
    try:
        report = store.resolve_report(
            report_id,
            _account(principal),
            body.get("resolution"),
            at=moment,
            admin_accounts=admins,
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
def api_social_post_hide(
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
        post_id,
        _viewer(principal),
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=_admin_accounts(request),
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
def api_social_post_unhide(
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
        post_id,
        _viewer(principal),
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=_admin_accounts(request),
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
def api_social_mute(
    handle: str,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Silencia una cuenta durante `hours` (`social.moderate`)."""
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    store = _store(request)
    target = store.get_profile_by_handle(handle)
    if target is None:
        raise HTTPException(404, "perfil no encontrado")
    if target["steam64"] == OFFICIAL_ACCOUNT:
        raise HTTPException(409, "la cuenta oficial no se puede silenciar")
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
    return JSONResponse(
        _profile_payload(
            request,
            row,
            _account(principal),
            admin_accounts=_admin_accounts(request),
        )
    )


@router.delete("/api/social/mute/{handle}")
def api_social_unmute(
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
    return JSONResponse(
        _profile_payload(
            request,
            row,
            _account(principal),
            admin_accounts=_admin_accounts(request),
        )
    )


# -- comentarios (fase 2) -----------------------------------------------------


@router.get("/api/social/posts/{post_id}/comments")
async def api_social_comments_list(
    post_id: int,
    request: Request,
    cursor: str | None = Query(None),
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Comentarios visibles de un post, del más viejo al más nuevo (50 por página)."""
    _, viewer, _ = _actor_view(principal, acting_as)
    try:
        page = _store(request).list_comments(
            post_id,
            viewer,
            cursor=cursor,
            steam_avatars=_steam_avatars(_central(request)),
            admin_accounts=_admin_accounts(request),
        )
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    if page is None:
        raise HTTPException(404, "post no encontrado")
    return JSONResponse(page)


@router.post("/api/social/posts/{post_id}/comments")
def api_social_comment_create(
    post_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Comenta un post visible (puerta de participación y 60/hora)."""
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    account, viewer, acting_official = _actor_view(principal, acting_as)
    _require_participant(
        request,
        principal,
        moment,
        "comentar",
        acting_as_official=acting_official,
    )
    store = _store(request)
    admins = _admin_accounts(request)
    row = store.post_row(post_id)
    if row is None or row["deleted_at"] is not None:
        raise HTTPException(404, "post no encontrado")
    if row["hidden_at"] is not None:
        if viewer[1] or viewer[0] == row["author"]:
            raise HTTPException(409, "la publicación está oculta")
        raise HTTPException(404, "post no encontrado")
    try:
        clean_body = validate_comment_body(body.get("body"))
    except SocialError as exc:
        raise _social_error(exc) from None
    if not store.allow_comment(account, moment):
        raise HTTPException(429, "demasiados comentarios (máximo 60 por hora)")
    comment = store.create_comment(
        post_id,
        account,
        body=clean_body,
        at=moment,
        viewer=viewer,
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=admins,
    )
    if comment is None:
        raise HTTPException(404, "post no encontrado")
    if acting_official:
        _audit(
            request,
            principal,
            "social_comment_create",
            target=str(comment["id"]),
            detail=_with_as(
                f"comment_id={comment['id']} post_id={post_id}", True
            ),
            moment=moment,
        )
    return JSONResponse(comment, status_code=201)


@router.delete("/api/social/comments/{comment_id}")
def api_social_comment_delete(
    comment_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Borra lógicamente un comentario (su autor o `social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account, _, acting_official = _actor_view(principal, acting_as)
    row = store.comment_row(comment_id)
    if (
        row is None
        or row["deleted_at"] is not None
        or row["post_deleted_at"] is not None
    ):
        raise HTTPException(404, "comentario no encontrado")
    is_moderator = principal.has(MODERATE_PERM)
    # Un comentario oculto (o de un post oculto) que quien pregunta no puede
    # ver responde 404, no 403: no se revela que existe.
    if row["post_hidden_at"] is not None and not (
        is_moderator or account == row["post_author"]
    ):
        raise HTTPException(404, "comentario no encontrado")
    if row["hidden_at"] is not None and not (
        is_moderator or account == row["author"]
    ):
        raise HTTPException(404, "comentario no encontrado")
    is_author = row["author"] == account
    if not (is_author or is_moderator):
        raise HTTPException(
            403, "solo el autor o un moderador puede borrar el comentario"
        )
    if not store.delete_comment(comment_id, at=moment):
        raise HTTPException(404, "comentario no encontrado")
    _audit(
        request,
        principal,
        "social_comment_delete",
        target=str(comment_id),
        detail=_with_as(
            f"comment_id={comment_id} post_id={row['post_id']} "
            f"author={row['author']} "
            f"by_moderator={1 if (is_moderator and not is_author) else 0}",
            acting_official,
        ),
        moment=moment,
    )
    return JSONResponse({"ok": True})


@router.post("/api/social/comments/{comment_id}/hide")
def api_social_comment_hide(
    comment_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Oculta un comentario a los demás (`social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    if not store.set_comment_hidden(
        comment_id, _account(principal), True, at=moment
    ):
        raise HTTPException(404, "comentario no encontrado")
    comment = store.get_comment(
        comment_id,
        _viewer(principal),
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=_admin_accounts(request),
    )
    if comment is None:
        raise HTTPException(404, "comentario no encontrado")
    _audit(
        request,
        principal,
        "social_comment_hide",
        target=str(comment_id),
        detail=(
            f"comment_id={comment_id} post_id={comment['post_id']} "
            f"author={comment['author']['steam64']}"
        ),
        moment=moment,
    )
    return JSONResponse(comment)


@router.post("/api/social/comments/{comment_id}/unhide")
def api_social_comment_unhide(
    comment_id: int,
    request: Request,
    principal: Principal = Depends(require_perm(MODERATE_PERM)),
) -> JSONResponse:
    """Vuelve a mostrar un comentario oculto (`social.moderate`)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    if not store.set_comment_hidden(
        comment_id, _account(principal), False, at=moment
    ):
        raise HTTPException(404, "comentario no encontrado")
    comment = store.get_comment(
        comment_id,
        _viewer(principal),
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=_admin_accounts(request),
    )
    if comment is None:
        raise HTTPException(404, "comentario no encontrado")
    _audit(
        request,
        principal,
        "social_comment_unhide",
        target=str(comment_id),
        detail=(
            f"comment_id={comment_id} post_id={comment['post_id']} "
            f"author={comment['author']['steam64']}"
        ),
        moment=moment,
    )
    return JSONResponse(comment)


# -- repost sin cita (fase 2) -------------------------------------------------


@router.post("/api/social/posts/{post_id}/repost")
def api_social_repost(
    post_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Comparte un post sin cita (idempotente; cubo de 60/hora de likes)."""
    require_csrf(request)
    moment = now(request)
    account, viewer, acting_official = _actor_view(principal, acting_as)
    _require_participant(
        request,
        principal,
        moment,
        "compartir",
        acting_as_official=acting_official,
    )
    store = _store(request)
    post = store.get_post(
        post_id,
        viewer,
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=_admin_accounts(request),
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    if not store.allow_like(account, moment):
        raise HTTPException(
            429, "demasiadas acciones (máximo 60 likes y seguidos por hora)"
        )
    result = store.set_repost(post_id, account, True, at=moment)
    if result is None:
        raise HTTPException(404, "post no encontrado")
    if acting_official:
        _audit(
            request,
            principal,
            "social_repost",
            target=str(post_id),
            detail=_with_as(f"post_id={post_id}", True),
            moment=moment,
        )
    return JSONResponse(result)


@router.delete("/api/social/posts/{post_id}/repost")
def api_social_unrepost(
    post_id: int,
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Deja de compartir un post sin cita (idempotente)."""
    require_csrf(request)
    moment = now(request)
    store = _store(request)
    account, viewer, acting_official = _actor_view(principal, acting_as)
    post = store.get_post(
        post_id,
        viewer,
        steam_avatars=_steam_avatars(_central(request)),
        admin_accounts=_admin_accounts(request),
    )
    if post is None:
        raise HTTPException(404, "post no encontrado")
    result = store.set_repost(post_id, account, False, at=moment)
    if result is None:
        raise HTTPException(404, "post no encontrado")
    if acting_official:
        _audit(
            request,
            principal,
            "social_unrepost",
            target=str(post_id),
            detail=_with_as(f"post_id={post_id}", True),
            moment=moment,
        )
    return JSONResponse(result)


# -- hashtags (fase 2) --------------------------------------------------------


@router.get("/api/social/tags/{tag}")
async def api_social_tag(
    tag: str,
    request: Request,
    cursor: str | None = Query(None),
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Posts visibles con una etiqueta, del más nuevo al más viejo (20 por página)."""
    _, viewer, _ = _actor_view(principal, acting_as)
    try:
        page = _store(request).tag_posts(
            tag,
            viewer,
            cursor=cursor,
            steam_avatars=_steam_avatars(_central(request)),
            admin_accounts=_admin_accounts(request),
        )
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    return JSONResponse(page)


# -- avisos (fase 2) ----------------------------------------------------------


@router.get("/api/social/alerts")
async def api_social_alerts(
    request: Request,
    cursor: str | None = Query(None),
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Avisos propios visibles (o los de Nexo con `as=nexo`), 30 por página."""
    _, viewer, _ = _actor_view(principal, acting_as)
    try:
        page = _store(request).alerts(
            viewer,
            cursor=cursor,
            steam_avatars=_steam_avatars(_central(request)),
            admin_accounts=_admin_accounts(request),
        )
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    return JSONResponse(page)


@router.get("/api/social/alerts/count")
async def api_social_alerts_count(
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Número de avisos sin leer y visibles (barata)."""
    _, viewer, _ = _actor_view(principal, acting_as)
    unread = _store(request).unread_alerts(viewer)
    return JSONResponse({"unread": unread})


@router.post("/api/social/alerts/read")
def api_social_alerts_read(
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Marca avisos propios como leídos (`{ids}` o `{all: true}`)."""
    require_csrf(request)
    body = form_or_json(request)
    moment = now(request)
    _, viewer, acting_official = _actor_view(principal, acting_as)
    all_value = body.get("all")
    if all_value is not None and not isinstance(all_value, bool):
        raise HTTPException(422, "all debe ser booleano")
    use_all = bool(all_value)
    ids_payload: Any = None
    if not use_all:
        ids_payload = body.get("ids")
        if not isinstance(ids_payload, list):
            raise HTTPException(422, "indica ids o all")
        if len(ids_payload) > MAX_ALERTS_READ_IDS:
            raise HTTPException(
                422, f"como mucho {MAX_ALERTS_READ_IDS} avisos de una vez"
            )
        for item in ids_payload:
            if (
                isinstance(item, bool)
                or not isinstance(item, int)
                or item < 0
                or item > MAX_RECORD_ID
            ):
                raise HTTPException(422, "ids inválidos")
    try:
        unread = _store(request).mark_alerts_read(
            viewer,
            ids=ids_payload,
            all_alerts=use_all,
            at=moment,
        )
    except SocialError as exc:
        raise _social_error(exc) from None
    if acting_official:
        _audit(
            request,
            principal,
            "social_alerts_read",
            target=OFFICIAL_ACCOUNT,
            detail=_with_as(f"unread={unread}", True),
            moment=moment,
        )
    return JSONResponse({"unread": unread})


# -- autocompletado de menciones (fase 2) -------------------------------------


@router.get("/api/social/handles")
async def api_social_handles(
    request: Request,
    q: str = Query(""),
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Hasta 8 perfiles y jugadores sin perfil para autocompletar (`?q=`)."""
    _actor_view(principal, acting_as)
    central = _central(request)
    store = _store(request)
    try:
        dayz_names = central.dayz_names()
    except Exception:  # noqa: BLE001 - sin fotos legibles se busca solo en la BD
        dayz_names = {}
    steam_profiles = central.steam_profiles()
    try:
        items = store.search_handles(
            q,
            steam_avatars=_avatars_from_steam_profiles(steam_profiles),
            admin_accounts=_admin_accounts(request),
            dayz_names=dayz_names,
            steam_profiles=steam_profiles,
        )
    except SocialValidationError as exc:
        raise _social_error(exc, status_code=400) from None
    return JSONResponse({"items": items})


@router.post("/api/social/mention-profiles")
def api_social_mention_profile(
    request: Request,
    acting_as: str | None = Query(None, alias="as"),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    """Crea (si falta) el perfil de un jugador para poder mencionarle.

    Solo perfiles de quien ya ha jugado, con su nombre por defecto; repetir no
    crea nada. Actuando como Nexo deja auditoría.
    """
    require_csrf(request)
    moment = now(request)
    _, _, acting_official = _actor_view(principal, acting_as)
    _require_participant(
        request,
        principal,
        moment,
        "mencionar",
        acting_as_official=acting_official,
    )
    body = form_or_json(request)
    steam64 = body.get("steam64")
    if not isinstance(steam64, str) or STEAM64_RE.fullmatch(steam64) is None:
        raise HTTPException(400, "steam64 inválido")
    store = _store(request)
    central = _central(request)
    steam_profiles = central.steam_profiles()
    profile = store.get_profile(steam64)
    created = False
    if profile is None:
        if steam64 == OFFICIAL_ACCOUNT or not store.has_played(
            steam64, moment, _snapshot_steam64s(central)
        ):
            raise HTTPException(404, "jugador no encontrado")
        try:
            dayz_names = central.dayz_names()
        except Exception:  # noqa: BLE001
            dayz_names = {}
        profile, created = store.ensure_profile_with_created(
            steam64,
            default_display_name=_default_display_name(
                central,
                store,
                steam64,
                steam_profiles=steam_profiles,
                dayz_names=dayz_names,
            ),
            at=moment,
        )
    item = _author_payload(
        profile,
        steam64,
        _avatars_from_steam_profiles(steam_profiles),
        _admin_accounts(request),
    )
    item["has_profile"] = True
    if acting_official:
        _audit(
            request,
            principal,
            "social_mention_profile",
            target=steam64,
            detail=_with_as(
                f"created={'true' if created else 'false'}", True
            ),
            moment=moment,
        )
    return JSONResponse({"profile": item, "created": created})
