"""Red social «Nexo» (fase 1): perfiles, posts con fotos, feeds, likes,
seguimientos, moderación, límite de ritmo y auditoría.

Todo por HTTP contra la app real con el `Principal` de test de
`tests/central_helpers.py`, salvo la creación masiva de posts para paginar
feeds (que usa el almacén directamente para no chocar con el límite de 10/h).
"""

from __future__ import annotations

import base64
from pathlib import Path

from sgpanel import audit, users
from sgpanel.central import chatty, store as store_mod
from sgpanel.central.social import SocialStore

from .central_helpers import (
    CSRF,
    OTHER,
    OWNER,
    PLAYER,
    T0,
    TOKEN_A,
    bearer,
    central_client,
    make_central_config,
    online_player,
    principal,
    snapshot_payload,
)

AVATAR = "https://avatars.akamai.steamstatic.com/abc.jpg"
FOURTH = "76561190000000004"
FIFTH = "76561190000000005"
SIXTH = "76561190000000006"
SEVENTH = "76561190000000007"
MOD = "76561190000000008"
AUTHOR_A = "76561190000000011"
AUTHOR_B = "76561190000000012"
VIEWER = "76561190000000013"


def _png(width: int = 16, height: int = 8) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\rIHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
        + b"png-data"
    )


def _jpeg(width: int = 16, height: int = 8) -> bytes:
    return (
        b"\xff\xd8\xff\xe0\x00\x04ab"
        + b"\xff\xc0\x00\x11\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03" + b"jpeg-data"
    )


def _webp(width: int = 32, height: int = 24) -> bytes:
    return (
        b"RIFF"
        + (22).to_bytes(4, "little")
        + b"WEBP"
        + b"VP8X"
        + (10).to_bytes(4, "little")
        + b"\x00\x00\x00\x00"
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )


PNG = _png()
JPEG = _jpeg()
WEBP = _webp()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _photo(data: bytes, alt: str | None = None) -> dict:
    item: dict = {"data": _b64(data)}
    if alt is not None:
        item["alt"] = alt
    return item


def _req(client, method: str, path: str, payload: dict | None = None, *, csrf: bool = True):
    headers = {"X-CSRF-Token": CSRF} if csrf else {}
    return client.request(
        method,
        path,
        json=payload if payload is not None else {},
        headers=headers,
        follow_redirects=False,
    )


def _seed_steam(cfg, steam64: str, name: str, *, avatar: str = "") -> None:
    """Perfil de Steam en `users`/`steam_profiles` (no implica haber jugado)."""
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, steam64, name, T0)
    if avatar:
        users.record_name_attempt(cfg.db_path, steam64, name, T0, avatar_url=avatar, ok=True)


def _played(cfg, steam64: str, name: str = "JugadorNexo", at: float = T0) -> None:
    """Marca «ha jugado» con una fila del registro de nombres DayZ."""
    chatty.init_db(cfg.db_path)
    conn = audit.connect(cfg.db_path)
    try:
        conn.execute(
            "INSERT INTO player_name_history "
            "(steam64, source, name, name_norm, first_seen, last_seen) "
            "VALUES (?, 'dayz', ?, ?, ?, ?) "
            "ON CONFLICT(steam64, source, name) DO UPDATE SET last_seen = excluded.last_seen",
            (steam64, name, name.lower(), float(at), float(at)),
        )
        conn.commit()
    finally:
        conn.close()


def _played_cftools(cfg, steam64: str) -> None:
    store_mod.init_db(cfg.db_path)
    conn = audit.connect(cfg.db_path)
    try:
        conn.execute(
            "INSERT INTO cftools_identities (cftools_id, steam64, fetched_at) "
            "VALUES (?, ?, ?)",
            ("cft-" + steam64[-6:], steam64, float(T0)),
        )
        conn.commit()
    finally:
        conn.close()


def _me(client) -> dict:
    response = client.get("/api/social/me")
    assert response.status_code == 200, response.text
    return response.json()


def _create_post(client, body: str = "hola", media: list | None = None):
    payload: dict = {"body": body}
    if media is not None:
        payload["media"] = media
    return _req(client, "POST", "/api/social/posts", payload)


def _feed_all(client, tab: str) -> list[dict]:
    posts: list[dict] = []
    cursor = None
    for _ in range(20):
        params: dict = {"tab": tab}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get("/api/social/feed", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        posts.extend(page["posts"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    return posts


# -- perfil social ------------------------------------------------------------


def test_lazy_profile_creation_and_default_names(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _seed_steam(cfg, PLAYER, "SteamName", avatar=AVATAR)
    _played(cfg, PLAYER, "UltimoNick")

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: T0) as client:
        me = _me(client)
        assert me["steam64"] == PLAYER
        assert me["handle"] == "ultimonick"
        assert me["display_name"] == "UltimoNick"
        assert me["bio"] == ""
        assert me["avatar_url"] is None
        assert me["steam_avatar_url"] == AVATAR
        assert me["created_at"] == int(T0)
        assert me["handle_changed_at"] is None
        assert me["muted_until"] is None
        assert me["followers"] == 0 and me["following"] == 0
        assert me["posts_count"] == 0
        assert me["followed_by_me"] is False
        assert me["can_participate"] is True
        assert me["participate_reason"] == ""
        # Segunda visita: mismo perfil (creación perezosa idempotente).
        assert _me(client)["handle"] == "ultimonick"

    # Sin registro de nombres: el nombre DayZ de la última foto del servidor.
    with central_client(cfg, principal(steam64=OWNER), clock=lambda: T0) as client:
        snap = snapshot_payload(
            "nexo-1", players=[online_player(OTHER, name="DayzNick")]
        )
        response = client.post(
            "/agent/v1/snapshot", json=snap, headers=bearer(TOKEN_A)
        )
        assert response.status_code == 200, response.text

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: T0) as client:
        other = _me(client)
        assert other["display_name"] == "DayzNick"
        assert other["handle"] == "dayznick"
        # Aparece en la foto de un servidor: puede participar.
        assert other["can_participate"] is True

    # Sin registro ni foto DayZ: nombre de Steam; y sin Steam: «Jugador».
    _seed_steam(cfg, FOURTH, "SteamOnly")
    with central_client(cfg, principal(steam64=FOURTH), clock=lambda: T0) as client:
        fourth = _me(client)
        assert fourth["display_name"] == "SteamOnly"
        assert fourth["handle"] == "steamonly"
        # El nombre de Steam no cuenta como haber jugado.
        assert fourth["can_participate"] is False
        assert fourth["participate_reason"] == (
            "Para publicar tienes que haber jugado en algún servidor de Nexo"
        )

    with central_client(cfg, principal(steam64=FIFTH), clock=lambda: T0) as client:
        fifth = _me(client)
        assert fifth["display_name"] == "Jugador"
        assert fifth["handle"] == "jugador"

    with central_client(cfg, principal(steam64=SIXTH), clock=lambda: T0) as client:
        sixth = _me(client)
        assert sixth["display_name"] == "Jugador"
        assert sixth["handle"] == "jugador_2"


def test_handle_validation_uniqueness_and_30_day_change(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        me = _me(client)
        assert me["handle"] == "alice"
        for bad in ("ab", "Alicia", "con espacio", "a" * 21, "", "guion-malo"):
            response = _req(client, "PATCH", "/api/social/me", {"handle": bad})
            assert response.status_code == 422, (bad, response.text)

        changed = _req(client, "PATCH", "/api/social/me", {"handle": "alice_1"})
        assert changed.status_code == 200, changed.text
        assert changed.json()["handle"] == "alice_1"
        assert changed.json()["handle_changed_at"] == int(T0)

        # Cambiar otra vez antes de 30 días: 429.
        too_soon = _req(client, "PATCH", "/api/social/me", {"handle": "alice_2"})
        assert too_soon.status_code == 429
        assert "30 días" in too_soon.json()["detail"]

        clock[0] = T0 + 30 * 86400 + 1
        again = _req(client, "PATCH", "/api/social/me", {"handle": "alice_2"})
        assert again.status_code == 200, again.text
        assert again.json()["handle"] == "alice_2"

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        bob = _me(client)
        assert bob["handle"] == "bob"
        taken = _req(client, "PATCH", "/api/social/me", {"handle": "alice_2"})
        assert taken.status_code == 409
        assert "en uso" in taken.json()["detail"]

        # Nombre visible, bio y foto de perfil.
        bad_name = _req(client, "PATCH", "/api/social/me", {"display_name": "  "})
        assert bad_name.status_code == 422
        long_name = _req(client, "PATCH", "/api/social/me", {"display_name": "x" * 41})
        assert long_name.status_code == 422
        long_bio = _req(client, "PATCH", "/api/social/me", {"bio": "x" * 301})
        assert long_bio.status_code == 422

        edited = _req(
            client,
            "PATCH",
            "/api/social/me",
            {"display_name": "  Bob Nuevo  ", "bio": "  hola  "},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["display_name"] == "Bob Nuevo"
        assert edited.json()["bio"] == "hola"

        bad_avatar = _req(client, "PATCH", "/api/social/me", {"avatar": _b64(b"no es imagen")})
        assert bad_avatar.status_code == 422
        huge_avatar = b"\x89PNG\r\n\x1a\n" + b"\x00" * (2 * 1024 * 1024)
        too_big_avatar = _req(
            client, "PATCH", "/api/social/me", {"avatar": _b64(huge_avatar)}
        )
        assert too_big_avatar.status_code == 422
        assert "2 MiB" in too_big_avatar.json()["detail"]
        with_avatar = _req(client, "PATCH", "/api/social/me", {"avatar": _b64(PNG)})
        assert with_avatar.status_code == 200, with_avatar.text
        avatar_url = with_avatar.json()["avatar_url"]
        assert avatar_url is not None and avatar_url.startswith("/api/social/media/")
        raw = client.get(avatar_url)
        assert raw.status_code == 200
        assert raw.content == PNG
        assert raw.headers["content-type"].startswith("image/png")
        assert raw.headers["x-content-type-options"] == "nosniff"
        assert "private" in raw.headers["cache-control"]

        both = _req(
            client,
            "PATCH",
            "/api/social/me",
            {"avatar": _b64(PNG), "avatar_clear": True},
        )
        assert both.status_code == 422
        cleared = _req(client, "PATCH", "/api/social/me", {"avatar_clear": True})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["avatar_url"] is None
        assert client.get(avatar_url).status_code == 404


# -- posts y fotos ------------------------------------------------------------


def test_posts_media_limits_and_contract(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _seed_steam(cfg, PLAYER, "SteamAlice", avatar=AVATAR)
    clock = [T0]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        empty = _create_post(client, body="   ")
        assert empty.status_code == 422
        assert "vacío" in empty.json()["detail"]

        too_long = _create_post(client, body="x" * 2001)
        assert too_long.status_code == 422

        plain = _create_post(client, body="  hola mundo  ")
        assert plain.status_code == 201, plain.text
        post = plain.json()
        assert post["id"] >= 1
        assert post["author"] == {
            "steam64": PLAYER,
            "handle": "alice",
            "display_name": "Alice",
            "avatar_url": None,
            "steam_avatar_url": AVATAR,
        }
        assert post["body"] == "hola mundo"
        assert post["media"] == []
        assert post["created_at"] == int(T0)
        assert post["edited_at"] is None
        assert post["like_count"] == 0
        assert post["liked_by_me"] is False
        assert post["can_delete"] is True
        assert post["can_moderate"] is False
        assert post["hidden"] is False

        clock[0] = T0 + 10
        one = _create_post(client, body="con foto", media=[_photo(PNG, alt="un png")])
        assert one.status_code == 201, one.text
        one_post = one.json()
        assert len(one_post["media"]) == 1
        media = one_post["media"][0]
        assert media["url"] == f"/api/social/media/{media['id']}"
        assert media["width"] == 16 and media["height"] == 8
        assert media["alt"] == "un png"
        raw = client.get(media["url"])
        assert raw.status_code == 200
        assert raw.content == PNG
        assert raw.headers["content-type"].startswith("image/png")
        assert raw.headers["x-content-type-options"] == "nosniff"
        assert "private" in raw.headers["cache-control"]

        six_media = [
            _photo(PNG, alt="0"),
            _photo(JPEG, alt="1"),
            _photo(WEBP, alt="2"),
            _photo(PNG, alt="3"),
            _photo(JPEG, alt="4"),
            _photo(WEBP, alt="5"),
        ]
        six = _create_post(client, body="", media=six_media)
        assert six.status_code == 201, six.text
        six_post = six.json()
        assert len(six_post["media"]) == 6
        assert [item["alt"] for item in six_post["media"]] == ["0", "1", "2", "3", "4", "5"]
        assert six_post["body"] == ""
        dims = [(item["width"], item["height"]) for item in six_post["media"]]
        assert dims[0] == (16, 8)
        assert dims[1] == (16, 8)
        assert dims[2] == (32, 24)

        seven = _create_post(client, body="x", media=[_photo(PNG)] * 7)
        assert seven.status_code == 422
        assert "6" in seven.json()["detail"]

        fake = _create_post(client, body="x", media=[_photo(b"no soy imagen")])
        assert fake.status_code == 422

        huge = b"\x89PNG\r\n\x1a\n" + b"\x00" * (4 * 1024 * 1024)
        too_big = _create_post(client, body="x", media=[_photo(huge)])
        assert too_big.status_code == 422
        assert "4 MiB" in too_big.json()["detail"]

        long_alt = _create_post(client, body="x", media=[_photo(PNG, alt="a" * 301)])
        assert long_alt.status_code == 422

        # Editar solo el texto, solo el autor.
        edited = _req(client, "PATCH", f"/api/social/posts/{post['id']}", {"body": "editado"})
        assert edited.status_code == 200, edited.text
        assert edited.json()["body"] == "editado"
        assert edited.json()["edited_at"] == int(T0 + 10)
        blank_edit = _req(client, "PATCH", f"/api/social/posts/{post['id']}", {"body": ""})
        assert blank_edit.status_code == 422

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        forbidden = _req(client, "PATCH", f"/api/social/posts/{post['id']}", {"body": "ajeno"})
        assert forbidden.status_code == 403


# -- quién participa ----------------------------------------------------------


def test_has_played_gate_and_sources(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]
    not_played = SEVENTH

    with central_client(
        cfg, principal(steam64=PLAYER), clock=lambda: clock[0]
    ) as client:
        post = _create_post(client, body="de alice").json()
        post_id = post["id"]
        media_post = _create_post(client, body="con foto", media=[_photo(PNG)]).json()
        alice_media = media_post["media"][0]["url"]

    # Sin jugar: puede leer, pero no publicar, dar like, seguir ni denunciar.
    with central_client(
        cfg, principal(steam64=not_played), clock=lambda: clock[0]
    ) as client:
        me = _me(client)
        assert me["can_participate"] is False
        assert "Para publicar tienes que haber jugado" in me["participate_reason"]

        response = _create_post(client, body="hola")
        assert response.status_code == 403
        assert response.json()["detail"] == (
            "Para publicar tienes que haber jugado en algún servidor de Nexo"
        )
        like = _req(client, "POST", f"/api/social/posts/{post_id}/like")
        assert like.status_code == 403
        follow = _req(client, "POST", "/api/social/follow/bob")
        assert follow.status_code == 403
        report = _req(
            client, "POST", "/api/social/reports", {"post_id": post_id, "reason": "malo"}
        )
        assert report.status_code == 403
        # Leer sí puede.
        assert client.get("/api/social/feed?tab=recent").status_code == 200
        assert client.get(alice_media).status_code == 200

        # Pasada la caché de «ha jugado» y con una fila nueva, ya participa.
        clock[0] = T0 + 301
        _played(cfg, not_played, "Tarde")
        assert _me(client)["can_participate"] is True
        assert _create_post(client, body="ya juego").status_code == 201

    # Fuente CFTools: `cftools_identities`.
    _played_cftools(cfg, FOURTH)
    with central_client(
        cfg, principal(steam64=FOURTH), clock=lambda: clock[0]
    ) as client:
        assert _me(client)["can_participate"] is True
        assert _create_post(client, body="cftools").status_code == 201

    # Fuente foto de servidor: jugador en un snapshot.
    with central_client(
        cfg, principal(steam64=OWNER), clock=lambda: clock[0]
    ) as client:
        snap = snapshot_payload("nexo-1", players=[online_player(FIFTH, name="FotoNick")])
        assert client.post(
            "/agent/v1/snapshot", json=snap, headers=bearer(TOKEN_A)
        ).status_code == 200
    with central_client(
        cfg, principal(steam64=FIFTH), clock=lambda: clock[0]
    ) as client:
        assert _me(client)["can_participate"] is True
        assert _create_post(client, body="en la foto").status_code == 201


# -- feeds --------------------------------------------------------------------


def test_feeds_following_recent_and_cursor(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0 + 500]
    _played(cfg, VIEWER, "Vega")
    for steam64 in (AUTHOR_A, AUTHOR_B):
        _played(cfg, steam64, "X")

    store = SocialStore(cfg.db_path, clock=lambda: clock[0])
    store.ensure_profile(AUTHOR_A, default_display_name="Alpha", at=T0)
    store.ensure_profile(AUTHOR_B, default_display_name="Beta", at=T0)
    store.ensure_profile(VIEWER, default_display_name="Vega", at=T0)
    a_posts = [
        store.create_post(AUTHOR_A, body=f"a{i}", at=T0 + 200 + i)["id"]
        for i in range(25)
    ]
    b_posts = [
        store.create_post(AUTHOR_B, body=f"b{i}", at=T0 + 300 + i)["id"]
        for i in range(25)
    ]
    own_post = store.create_post(VIEWER, body="mia", at=T0 + 401)["id"]

    with central_client(
        cfg, principal(steam64=VIEWER), clock=lambda: clock[0]
    ) as client:
        # «Recientes»: todos, del más nuevo al más viejo, cursor de 20 en 20.
        first = client.get("/api/social/feed", params={"tab": "recent"})
        assert first.status_code == 200, first.text
        page = first.json()
        assert len(page["posts"]) == 20
        assert page["next_cursor"] is not None
        ids = [item["id"] for item in page["posts"]]
        assert ids == sorted(ids, reverse=True)
        assert ids[0] == own_post
        assert all(item["author"]["steam64"] in (AUTHOR_B, VIEWER) for item in page["posts"])

        all_recent = _feed_all(client, "recent")
        assert len(all_recent) == 51
        assert {item["id"] for item in all_recent} == {
            *a_posts,
            *b_posts,
            own_post,
        }
        recent_ids = [item["id"] for item in all_recent]
        assert recent_ids == sorted(recent_ids, reverse=True)

        # «Siguiendo»: tras seguir a Alpha, solo Alpha + los míos.
        follow = _req(client, "POST", "/api/social/follow/alpha")
        assert follow.status_code == 200, follow.text
        following = _feed_all(client, "following")
        assert len(following) == 26
        assert {item["id"] for item in following} == {*a_posts, own_post}
        assert all(
            item["author"]["steam64"] in (AUTHOR_A, VIEWER) for item in following
        )
        following_ids = [item["id"] for item in following]
        assert following_ids == sorted(following_ids, reverse=True)

        # Tab y cursor inválidos son 400.
        assert client.get("/api/social/feed", params={"tab": "foryou"}).status_code == 400
        assert (
            client.get("/api/social/feed", params={"tab": "recent", "cursor": "basura"}).status_code
            == 400
        )

    # Ocultar el post más nuevo de Beta y borrar el más nuevo de Alpha.
    hidden_id = b_posts[-1]
    deleted_id = a_posts[-1]
    with central_client(
        cfg,
        principal("social.moderate", steam64=MOD),
        clock=lambda: clock[0],
    ) as client:
        hide = _req(client, "POST", f"/api/social/posts/{hidden_id}/hide")
        assert hide.status_code == 200, hide.text
        assert hide.json()["hidden"] is True

    with central_client(
        cfg, principal(steam64=AUTHOR_A), clock=lambda: clock[0]
    ) as client:
        deleted = _req(client, "DELETE", f"/api/social/posts/{deleted_id}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"ok": True}

    with central_client(
        cfg, principal(steam64=VIEWER), clock=lambda: clock[0]
    ) as client:
        recent = _feed_all(client, "recent")
        recent_ids = {item["id"] for item in recent}
        assert hidden_id not in recent_ids
        assert deleted_id not in recent_ids
        assert len(recent) == 49

    with central_client(
        cfg, principal(steam64=AUTHOR_B), clock=lambda: clock[0]
    ) as client:
        mine = _feed_all(client, "recent")
        by_id = {item["id"]: item for item in mine}
        assert hidden_id in by_id and by_id[hidden_id]["hidden"] is True
        assert deleted_id not in by_id

    with central_client(
        cfg,
        principal("social.moderate", steam64=MOD),
        clock=lambda: clock[0],
    ) as client:
        all_as_mod = _feed_all(client, "recent")
        by_id = {item["id"]: item for item in all_as_mod}
        assert hidden_id in by_id and by_id[hidden_id]["hidden"] is True
        assert deleted_id not in by_id
        assert by_id[hidden_id]["can_moderate"] is True


# -- likes y follows ----------------------------------------------------------


def test_like_is_idempotent_and_updates_counter(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="dale like").json()
        post_id = post["id"]

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        first = _req(client, "POST", f"/api/social/posts/{post_id}/like")
        assert first.status_code == 200, first.text
        assert first.json() == {"liked": True, "like_count": 1}
        second = _req(client, "POST", f"/api/social/posts/{post_id}/like")
        assert second.status_code == 200
        assert second.json() == {"liked": True, "like_count": 1}
        seen = client.get(f"/api/social/posts/{post_id}").json()
        assert seen["liked_by_me"] is True and seen["like_count"] == 1

        removed = _req(client, "DELETE", f"/api/social/posts/{post_id}/like")
        assert removed.status_code == 200
        assert removed.json() == {"liked": False, "like_count": 0}
        again = _req(client, "DELETE", f"/api/social/posts/{post_id}/like")
        assert again.status_code == 200
        assert again.json() == {"liked": False, "like_count": 0}
        assert client.get(f"/api/social/posts/{post_id}").json()["liked_by_me"] is False

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        own = client.get(f"/api/social/posts/{post_id}").json()
        assert own["liked_by_me"] is False and own["like_count"] == 0
        assert _req(client, "POST", "/api/social/posts/9999/like").status_code == 404


def test_follow_unfollow_and_profile(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert _me(client)["handle"] == "bob"
        created = _create_post(client, body="de bob")
        assert created.status_code == 201
        bob_post = created.json()

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        profile = client.get("/api/social/profiles/bob")
        assert profile.status_code == 200, profile.text
        body = profile.json()
        assert body["handle"] == "bob"
        assert body["display_name"] == "Bob"
        assert body["followers"] == 0 and body["following"] == 0
        assert body["posts_count"] == 1
        assert body["followed_by_me"] is False
        assert [item["id"] for item in body["posts"]] == [bob_post["id"]]
        assert body["next_cursor"] is None

        followed = _req(client, "POST", "/api/social/follow/bob")
        assert followed.status_code == 200, followed.text
        assert followed.json() == {"following": True, "followers": 1}
        again = _req(client, "POST", "/api/social/follow/bob")
        assert again.status_code == 200
        assert again.json() == {"following": True, "followers": 1}

        after = client.get("/api/social/profiles/bob").json()
        assert after["followed_by_me"] is True
        assert after["followers"] == 1
        assert client.get("/api/social/profiles/desconocido").status_code == 404
        assert _req(client, "POST", "/api/social/follow/desconocido").status_code == 404
        assert _req(client, "DELETE", "/api/social/follow/desconocido").status_code == 404

        unfollowed = _req(client, "DELETE", "/api/social/follow/bob")
        assert unfollowed.status_code == 200
        assert unfollowed.json() == {"following": False, "followers": 0}
        assert (
            _req(client, "DELETE", "/api/social/follow/bob").json()
            == {"following": False, "followers": 0}
        )
        assert client.get("/api/social/profiles/bob").json()["followed_by_me"] is False

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        own = _me(client)
        self_follow = _req(client, "POST", f"/api/social/follow/{own['handle']}")
        assert self_follow.status_code == 422
        assert "a ti mismo" in self_follow.json()["detail"]


# -- borrado y moderación -----------------------------------------------------


def test_delete_own_and_403_other_and_moderator(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        first = _create_post(client, body="uno").json()
        second = _create_post(client, body="dos").json()

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        forbidden = _req(client, "DELETE", f"/api/social/posts/{first['id']}")
        assert forbidden.status_code == 403
        assert "moderador" in forbidden.json()["detail"]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        deleted = _req(client, "DELETE", f"/api/social/posts/{first['id']}")
        assert deleted.status_code == 200
        assert deleted.json() == {"ok": True}
        assert client.get(f"/api/social/posts/{first['id']}").status_code == 404
        assert _req(client, "DELETE", f"/api/social/posts/{first['id']}").status_code == 404
        feed_ids = {item["id"] for item in _feed_all(client, "recent")}
        assert first["id"] not in feed_ids
        assert second["id"] in feed_ids

    with central_client(
        cfg,
        principal("social.moderate", steam64=MOD),
        clock=lambda: clock[0],
    ) as client:
        post = client.get(f"/api/social/posts/{second['id']}").json()
        assert post["can_moderate"] is True and post["can_delete"] is True
        deleted = _req(client, "DELETE", f"/api/social/posts/{second['id']}")
        assert deleted.status_code == 200, deleted.text
        assert client.get(f"/api/social/posts/{second['id']}").status_code == 404

    rows = audit.query(cfg.db_path, action="social_post_delete")
    assert len(rows) == 2
    assert {row["target"] for row in rows} == {str(first["id"]), str(second["id"])}
    assert any("by_moderator=True" in row["detail"] for row in rows)
    assert any("by_moderator=False" in row["detail"] for row in rows)


def test_media_of_hidden_or_deleted_post_visibility(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="foto", media=[_photo(PNG)]).json()
        post_id = post["id"]
        url = post["media"][0]["url"]

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert client.get(url).status_code == 200

    # Oculta: invisible para terceros, visible para autor y moderador.
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert _req(client, "POST", f"/api/social/posts/{post_id}/hide").status_code == 200

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert client.get(url).status_code == 404
        assert client.get(f"/api/social/posts/{post_id}").status_code == 404
        assert _req(client, "POST", f"/api/social/posts/{post_id}/like").status_code == 404

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        assert client.get(url).status_code == 200
        assert client.get(f"/api/social/posts/{post_id}").json()["hidden"] is True

    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert client.get(url).status_code == 200
        assert client.get(f"/api/social/posts/{post_id}").json()["hidden"] is True
        assert _req(client, "POST", f"/api/social/posts/{post_id}/unhide").status_code == 200
        post = client.get(f"/api/social/posts/{post_id}").json()
        assert post["hidden"] is False

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert client.get(url).status_code == 200

    # Borrado lógico: la foto solo la ven autor y moderador; el post da 404.
    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        assert _req(client, "DELETE", f"/api/social/posts/{post_id}").status_code == 200
        assert client.get(url).status_code == 200
        assert client.get(f"/api/social/posts/{post_id}").status_code == 404

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert client.get(url).status_code == 404
        assert _req(client, "POST", f"/api/social/posts/{post_id}/like").status_code == 404

    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert client.get(url).status_code == 200


def test_moderation_permissions_reports_hide_and_mute(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="post denunciable").json()
        post_id = post["id"]

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        bob = _me(client)
        bob_handle = bob["handle"]

        # Sin `social.moderate`: 403 en toda la moderación.
        assert client.get("/api/social/reports").status_code == 403
        for path, payload in (
            (f"/api/social/posts/{post_id}/hide", {}),
            (f"/api/social/posts/{post_id}/unhide", {}),
            (f"/api/social/mute/{bob_handle}", {"hours": 24, "reason": "x"}),
            ("/api/social/reports/1/resolve", {"resolution": "x"}),
        ):
            response = _req(client, "POST", path, payload)
            assert response.status_code == 403, path
        assert _req(client, "DELETE", f"/api/social/mute/{bob_handle}").status_code == 403

        # Denunciar: motivo obligatorio, única abierta por persona y post.
        missing = _req(client, "POST", "/api/social/reports", {"post_id": post_id})
        assert missing.status_code == 422
        unknown = _req(
            client, "POST", "/api/social/reports", {"post_id": 9999, "reason": "x"}
        )
        assert unknown.status_code == 404
        created = _req(
            client,
            "POST",
            "/api/social/reports",
            {"post_id": post_id, "reason": "  spam  "},
        )
        assert created.status_code == 201, created.text
        report = created.json()
        assert report["post_id"] == post_id
        assert report["reporter"] == OTHER
        assert report["reason"] == "spam"
        assert report["created_at"] == int(T0)
        assert report["resolved_by"] is None
        assert report["resolved_at"] is None
        assert report["resolution"] is None
        assert report["post"]["id"] == post_id
        assert report["post"]["author"]["steam64"] == PLAYER
        assert report["post"]["author"]["handle"] == "alice"
        assert report["post"]["hidden"] is False
        assert report["post"]["deleted"] is False

        duplicate = _req(
            client, "POST", "/api/social/reports", {"post_id": post_id, "reason": "otra"}
        )
        assert duplicate.status_code == 409

    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        queue = client.get("/api/social/reports", params={"state": "open"})
        assert queue.status_code == 200, queue.text
        reports = queue.json()["reports"]
        assert [item["id"] for item in reports] == [report["id"]]
        assert client.get("/api/social/reports", params={"state": "resolved"}).json()[
            "reports"
        ] == []
        assert client.get("/api/social/reports", params={"state": "nope"}).status_code == 400

        # Resolver: resolución obligatoria y no se resuelve dos veces.
        blank = _req(client, "POST", f"/api/social/reports/{report['id']}/resolve", {})
        assert blank.status_code == 422
        missing_report = _req(
            client, "POST", "/api/social/reports/9999/resolve", {"resolution": "x"}
        )
        assert missing_report.status_code == 404
        resolved = _req(
            client,
            "POST",
            f"/api/social/reports/{report['id']}/resolve",
            {"resolution": "  retirado  "},
        )
        assert resolved.status_code == 200, resolved.text
        resolved_body = resolved.json()
        assert resolved_body["resolved_by"] == MOD
        assert resolved_body["resolved_at"] == int(T0)
        assert resolved_body["resolution"] == "retirado"
        twice = _req(
            client, "POST", f"/api/social/reports/{report['id']}/resolve", {"resolution": "x"}
        )
        assert twice.status_code == 409
        resolved_queue = client.get("/api/social/reports", params={"state": "resolved"})
        assert [item["id"] for item in resolved_queue.json()["reports"]] == [report["id"]]

        # Silenciar: validación, efecto y quitar el silencio.
        assert (
            _req(
                client, "POST", "/api/social/mute/bob", {"hours": 0, "reason": "x"}
            ).status_code
            == 422
        )
        assert (
            _req(
                client, "POST", "/api/social/mute/bob", {"hours": 24, "reason": "  "}
            ).status_code
            == 422
        )
        assert (
            _req(
                client, "POST", "/api/social/mute/nadie", {"hours": 24, "reason": "x"}
            ).status_code
            == 404
        )
        muted = _req(client, "POST", "/api/social/mute/bob", {"hours": 24, "reason": "spam"})
        assert muted.status_code == 200, muted.text
        assert muted.json()["muted_until"] == int(T0 + 24 * 3600)

    # Cuenta silenciada: puede leer, pero no publicar/interactuar; 403 con fecha.
    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        me = _me(client)
        assert me["can_participate"] is False
        assert "silenciada hasta" in me["participate_reason"]
        assert client.get("/api/social/feed?tab=recent").status_code == 200
        for response in (
            _create_post(client, body="callado"),
            _req(client, "POST", f"/api/social/posts/{post_id}/like"),
            _req(client, "POST", "/api/social/follow/alice"),
            _req(client, "POST", "/api/social/reports", {"post_id": post_id, "reason": "x"}),
        ):
            assert response.status_code == 403
            assert "silenciada hasta" in response.json()["detail"]

    clock[0] = T0 + 24 * 3600 + 1
    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert _me(client)["can_participate"] is True
        assert _create_post(client, body="ya pasó").status_code == 201

    # Quitar el silencio antes de tiempo.
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        muted = _req(client, "POST", "/api/social/mute/bob", {"hours": 5, "reason": "otra"})
        assert muted.status_code == 200
        unmuted = _req(client, "DELETE", "/api/social/mute/bob")
        assert unmuted.status_code == 200, unmuted.text
        assert unmuted.json()["muted_until"] is None
        assert _req(client, "DELETE", "/api/social/mute/nadie").status_code == 404

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert _me(client)["can_participate"] is True
        assert _create_post(client, body="libre").status_code == 201

    actions = {
        row["action"]
        for row in audit.query(cfg.db_path, limit=500)
    }
    assert {
        "social_report",
        "social_report_resolve",
        "social_mute",
        "social_unmute",
    } <= actions


def test_csrf_required_on_writes(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    clock = [T0]

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert _me(client)["handle"] == "bob"
        post = _create_post(client, body="hola").json()

    with central_client(cfg, principal(owner=True, steam64=OWNER), clock=lambda: clock[0]) as client:
        # Borrar el post y comprobar CSRF en todas las escrituras de la red social.
        checks = [
            ("POST", "/api/social/posts", {"body": "x"}),
            ("PATCH", "/api/social/me", {"bio": "x"}),
            ("PATCH", f"/api/social/posts/{post['id']}", {"body": "x"}),
            ("DELETE", f"/api/social/posts/{post['id']}", {}),
            ("POST", f"/api/social/posts/{post['id']}/like", {}),
            ("DELETE", f"/api/social/posts/{post['id']}/like", {}),
            ("POST", "/api/social/follow/bob", {}),
            ("DELETE", "/api/social/follow/bob", {}),
            ("POST", "/api/social/reports", {"post_id": post["id"], "reason": "x"}),
            ("POST", f"/api/social/posts/{post['id']}/hide", {}),
            ("POST", f"/api/social/posts/{post['id']}/unhide", {}),
            ("POST", "/api/social/mute/bob", {"hours": 1, "reason": "x"}),
            ("DELETE", "/api/social/mute/bob", {}),
            ("POST", "/api/social/reports/1/resolve", {"resolution": "x"}),
        ]
        for method, path, payload in checks:
            response = _req(client, method, path, payload, csrf=False)
            assert response.status_code == 403, (method, path, response.text)
            assert "CSRF" in response.json()["detail"]


# -- límite de ritmo ----------------------------------------------------------


def test_rate_limit_posts_and_likes(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    _played(cfg, PLAYER, "Alice")
    _played(cfg, OTHER, "Bob")
    _played(cfg, FOURTH, "Liker")
    clock = [T0]

    with central_client(cfg, principal(steam64=PLAYER), clock=lambda: clock[0]) as client:
        post_id = None
        for index in range(10):
            response = _create_post(client, body=f"post {index}")
            assert response.status_code == 201, response.text
            post_id = response.json()["id"]
        limited = _create_post(client, body="uno más")
        assert limited.status_code == 429
        assert "10 por hora" in limited.json()["detail"]

        clock[0] = T0 + 3601
        allowed = _create_post(client, body="tras la hora")
        assert allowed.status_code == 201, allowed.text

    with central_client(cfg, principal(steam64=OTHER), clock=lambda: clock[0]) as client:
        assert _me(client)["handle"] == "bob"

    # 59 likes + 1 follow = 60; el siguiente like da 429 (mismo cupo).
    with central_client(cfg, principal(steam64=FOURTH), clock=lambda: clock[0]) as client:
        for _ in range(59):
            response = _req(client, "POST", f"/api/social/posts/{post_id}/like")
            assert response.status_code == 200, response.text
        follow = _req(client, "POST", "/api/social/follow/bob")
        assert follow.status_code == 200, follow.text
        overflow = _req(client, "POST", f"/api/social/posts/{post_id}/like")
        assert overflow.status_code == 429
        assert "60 likes y seguidos por hora" in overflow.json()["detail"]
        overflow_follow = _req(client, "POST", "/api/social/follow/bob")
        assert overflow_follow.status_code == 429

        clock[0] += 3601
        assert (
            _req(client, "POST", f"/api/social/posts/{post_id}/like").status_code == 200
        )


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    SocialStore(cfg.db_path)
    SocialStore(cfg.db_path)
    conn = audit.connect(cfg.db_path)
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    finally:
        conn.close()
    assert {
        "social_profiles",
        "social_posts",
        "social_media",
        "social_post_media",
        "social_likes",
        "social_follows",
        "social_reports",
    } <= tables
