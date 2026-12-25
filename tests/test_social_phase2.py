"""Red social «Nexo» (fase 2): comentarios, menciones y avisos, reposts y
citas, hashtags, autocompletado, moderación de comentarios y migraciones.

Casi todo va por HTTP contra la app real; algunos escenarios de volumen
(paginación de feeds mezclados, alertas antiguas) usan el almacén directamente
para no chocar con los límites de ritmo.
"""

from __future__ import annotations

import base64
from pathlib import Path
from urllib.parse import quote as urlquote

from sgpanel import audit
from sgpanel.central import chatty
from sgpanel.central.social import ReportExists, SocialStore

from .central_helpers import (
    CSRF,
    OTHER,
    OWNER,
    PLAYER,
    T0,
    central_client,
    make_central_config,
    principal,
)

ALICE = PLAYER
BOB = OTHER
CAROL = "76561190000000021"
DAVE = "76561190000000022"
MOD = "76561190000000023"
UNPLAYED = "76561190000000024"
VIEWER = "76561190000000025"
SIXTH = "76561190000000026"

PNG = (
    b"\x89PNG\r\n\x1a\n"
    + b"\x00\x00\x00\rIHDR"
    + (16).to_bytes(4, "big")
    + (8).to_bytes(4, "big")
    + b"\x08\x06\x00\x00\x00png-data"
)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _req(client, method: str, path: str, payload: dict | None = None, *, csrf: bool = True):
    headers = {"X-CSRF-Token": CSRF} if csrf else {}
    return client.request(
        method,
        path,
        json=payload if payload is not None else {},
        headers=headers,
        follow_redirects=False,
    )


def _played(cfg, steam64: str, name: str = "JugadorNexo", *, at: float = T0) -> None:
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


def _profile(
    cfg,
    steam64: str,
    display_name: str,
    *,
    handle: str | None = None,
    played: bool = True,
) -> None:
    if played:
        _played(cfg, steam64, display_name)
    store = SocialStore(cfg.db_path)
    store.ensure_profile(steam64, default_display_name=display_name, at=T0)
    if handle is not None:
        store.update_profile(
            steam64, handle=handle, display_name=display_name, at=T0
        )


def _me(client) -> dict:
    response = client.get("/api/social/me")
    assert response.status_code == 200, response.text
    return response.json()


def _create_post(client, body: str = "hola", **extra):
    payload: dict = {"body": body}
    payload.update(extra)
    return _req(client, "POST", "/api/social/posts", payload)


def _comments_all(client, post_id: int) -> list[dict]:
    comments: list[dict] = []
    cursor = None
    for _ in range(100):
        params: dict = {}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get(f"/api/social/posts/{post_id}/comments", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        comments.extend(page["comments"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    return comments


def _alerts_all(client) -> list[dict]:
    items: list[dict] = []
    cursor = None
    for _ in range(100):
        params: dict = {}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get("/api/social/alerts", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    return items


def _alert_rows(cfg, steam64: str) -> list[dict]:
    conn = audit.connect(cfg.db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM social_alerts WHERE steam64 = ? ORDER BY id ASC",
            (steam64,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


# -- comentarios --------------------------------------------------------------


def test_comments_create_list_cursor_delete_and_count(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in ((ALICE, "Alice"), (BOB, "Bob"), (MOD, "Mod")):
        _profile(cfg, steam64, name, played=steam64 != MOD)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="post base").json()
        assert post["comment_count"] == 0
        post_id = post["id"]

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        created = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "  primer comentario  "},
        )
        assert created.status_code == 201, created.text
        comment = created.json()
        assert set(comment) == {
            "id",
            "post_id",
            "author",
            "body",
            "mentions",
            "created_at",
            "can_delete",
            "can_moderate",
            "hidden",
        }
        assert comment["post_id"] == post_id
        assert comment["author"]["steam64"] == BOB
        assert comment["author"]["handle"] == "bob"
        assert comment["body"] == "primer comentario"
        assert comment["mentions"] == []
        assert comment["created_at"] == int(T0)
        assert comment["can_delete"] is True
        assert comment["can_moderate"] is False
        assert comment["hidden"] is False
        comment_id = comment["id"]

        # Validación del texto y post inexistente.
        for bad in ({"body": "   "}, {"body": "x" * 1001}, {}):
            response = _req(
                client, "POST", f"/api/social/posts/{post_id}/comments", bad
            )
            assert response.status_code == 422, bad
        missing = _req(
            client, "POST", "/api/social/posts/9999/comments", {"body": "x"}
        )
        assert missing.status_code == 404
        assert client.get("/api/social/posts/9999/comments").status_code == 404

        assert client.get(f"/api/social/posts/{post_id}").json()["comment_count"] == 1
        listed = client.get(f"/api/social/posts/{post_id}/comments").json()
        assert [item["id"] for item in listed["comments"]] == [comment_id]
        assert listed["next_cursor"] is None
        assert listed["comments"][0]["body"] == "primer comentario"

        # Lista plana, del más viejo al más nuevo, de 50 en 50.
        store = SocialStore(cfg.db_path, clock=lambda: clock[0])
        for index in range(52):
            store.create_comment(
                post_id,
                ALICE,
                body=f"relleno {index:02d}",
                at=T0 + 10 + index,
            )
        first = client.get(f"/api/social/posts/{post_id}/comments")
        assert first.status_code == 200, first.text
        page1 = first.json()
        assert len(page1["comments"]) == 50
        assert page1["next_cursor"] is not None
        page2 = client.get(
            f"/api/social/posts/{post_id}/comments",
            params={"cursor": page1["next_cursor"]},
        ).json()
        all_comments = page1["comments"] + page2["comments"]
        assert len(all_comments) == 53
        assert page2["next_cursor"] is None
        ids = [item["id"] for item in all_comments]
        assert ids == sorted(ids)
        assert [item["created_at"] for item in all_comments] == sorted(
            item["created_at"] for item in all_comments
        )
        bad_cursor = client.get(
            f"/api/social/posts/{post_id}/comments", params={"cursor": "basura"}
        )
        assert bad_cursor.status_code == 400

        # Borrar lo propio: sale de la lista y baja comment_count.
        own = _comments_all(client, post_id)
        before = len(own)
        removed = _req(client, "DELETE", f"/api/social/comments/{comment_id}")
        assert removed.status_code == 200
        assert removed.json() == {"ok": True}
        assert len(_comments_all(client, post_id)) == before - 1
        assert (
            _req(client, "DELETE", f"/api/social/comments/{comment_id}").status_code
            == 404
        )
        assert (
            _req(client, "DELETE", "/api/social/comments/9999").status_code == 404
        )
        assert (
            client.get(f"/api/social/posts/{post_id}").json()["comment_count"]
            == before - 1
        )

    # El autor del post NO borra comentarios ajenos; 403.
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        alice_comment = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "comentario de alice"},
        ).json()
        assert (
            _req(
                client,
                "DELETE",
                f"/api/social/comments/{alice_comment['id']}",
            ).status_code
            == 200
        )

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        bob_post = _create_post(client, body="post de bob").json()
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        on_bob = _req(
            client,
            "POST",
            f"/api/social/posts/{bob_post['id']}/comments",
            {"body": "alice en lo de bob"},
        ).json()
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        forbidden = _req(
            client, "DELETE", f"/api/social/comments/{on_bob['id']}"
        )
        assert forbidden.status_code == 403
        # Ocultar y mostrar exige social.moderate.
        assert (
            _req(
                client, "POST", f"/api/social/comments/{on_bob['id']}/hide"
            ).status_code
            == 403
        )

    # Moderador (sin haber jugado) oculta, ve el oculto y lo vuelve a mostrar.
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        hidden = _req(client, "POST", f"/api/social/comments/{on_bob['id']}/hide")
        assert hidden.status_code == 200, hidden.text
        assert hidden.json()["hidden"] is True
        assert hidden.json()["can_moderate"] is True

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        # Comentario oculto: no lo ve quien no es su autor ni moderador.
        visible_to_bob = [
            item["id"] for item in _comments_all(client, bob_post["id"])
        ]
        assert on_bob["id"] not in visible_to_bob
        assert (
            client.get(f"/api/social/posts/{bob_post['id']}").json()["comment_count"]
            == 0
        )
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        # Su autora sí lo ve, con hidden: true.
        mine = [
            item for item in _comments_all(client, bob_post["id"])
            if item["id"] == on_bob["id"]
        ]
        assert len(mine) == 1 and mine[0]["hidden"] is True
        # El autor del post (Bob) no lo ve; comentar en un post oculto da 409.
        assert (
            client.get(f"/api/social/posts/{bob_post['id']}").json()["comment_count"]
            == 0
        )
        hidden_post = _create_post(client, body="post que se ocultará").json()
        hidden_pid = hidden_post["id"]
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{hidden_pid}/hide").status_code
            == 200
        )
    # Moderador jugador para poder comentar y comprobar el 409.
    _played(cfg, MOD, "Mod")
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        # Post oculto para un tercero: 404.
        assert (
            _req(
                client,
                "POST",
                f"/api/social/posts/{hidden_pid}/comments",
                {"body": "no veo el post"},
            ).status_code
            == 404
        )
        assert client.get(f"/api/social/posts/{hidden_pid}/comments").status_code == 404
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        # La autora lo ve, pero está oculta: 409 al comentar; listar sí puede.
        assert client.get(f"/api/social/posts/{hidden_pid}/comments").status_code == 200
        hidden_comment = _req(
            client,
            "POST",
            f"/api/social/posts/{hidden_pid}/comments",
            {"body": "en mi post oculto"},
        )
        assert hidden_comment.status_code == 409
        assert hidden_comment.json()["detail"] == "la publicación está oculta"
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        hidden_mod = _req(
            client,
            "POST",
            f"/api/social/posts/{hidden_pid}/comments",
            {"body": "moderador"},
        )
        assert hidden_mod.status_code == 409
        # Mostrar el comentario oculto vuelve a contar y a verse.
        assert (
            _req(
                client, "POST", f"/api/social/comments/{on_bob['id']}/unhide"
            ).status_code
            == 200
        )
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        ids_now = [item["id"] for item in _comments_all(client, bob_post["id"])]
        assert on_bob["id"] in ids_now
        assert (
            client.get(f"/api/social/posts/{bob_post['id']}").json()["comment_count"]
            == 1
        )
        # Post borrado: 404 al comentar.
        deleted = _req(client, "DELETE", f"/api/social/posts/{bob_post['id']}")
        assert deleted.status_code == 200
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        gone = _req(
            client,
            "POST",
            f"/api/social/posts/{bob_post['id']}/comments",
            {"body": "tarde"},
        )
        assert gone.status_code == 404
        assert (
            client.get(f"/api/social/posts/{bob_post['id']}/comments").status_code
            == 404
        )


def test_comment_participation_gate_and_mute(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    _profile(cfg, ALICE, "Alice")
    _profile(cfg, BOB, "Bob")
    _profile(cfg, UNPLAYED, "SinJugar", played=False)
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post_id = _create_post(client, body="post").json()["id"]
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        own_id = _create_post(client, body="antes del silencio").json()["id"]

    with central_client(cfg, principal(steam64=UNPLAYED), clock=lambda: clock[0]) as client:
        denied = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "hola"},
        )
        assert denied.status_code == 403
        assert denied.json()["detail"] == (
            "Para comentar tienes que haber jugado en algún servidor de Nexo"
        )
        # Leer sí puede.
        assert client.get(f"/api/social/posts/{post_id}/comments").status_code == 200
        assert client.get("/api/social/alerts").status_code == 200

    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        muted = _req(
            client, "POST", "/api/social/mute/bob", {"hours": 2, "reason": "spam"}
        )
        assert muted.status_code == 200, muted.text
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        silenced = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "callado"},
        )
        assert silenced.status_code == 403
        assert "silenciada hasta" in silenced.json()["detail"]
        assert client.get(f"/api/social/posts/{post_id}/comments").status_code == 200
        # Reescribir lo ya publicado sería publicar.
        edited = _req(client, "PATCH", f"/api/social/posts/{own_id}", {"body": "@alice insisto"})
        assert edited.status_code == 403
        assert "silenciada hasta" in edited.json()["detail"]
        assert client.get(f"/api/social/posts/{own_id}").json()["body"] == "antes del silencio"
        clock[0] = T0 + 2 * 3600 + 1
        assert _me(client)["can_participate"] is True
        allowed = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "ya libre"},
        )
        assert allowed.status_code == 201, allowed.text
        edited = _req(client, "PATCH", f"/api/social/posts/{own_id}", {"body": "ya puedo"})
        assert edited.status_code == 200, edited.text


# -- menciones ----------------------------------------------------------------


def test_mentions_extraction_limit_rename_and_output(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    _profile(cfg, ALICE, "Alice")
    _profile(cfg, BOB, "Bob")
    _profile(cfg, CAROL, "Carol")
    extras = [f"7656119000001{i:04d}" for i in range(12)]
    for index, steam64 in enumerate(extras):
        _profile(cfg, steam64, f"User{index:02d}")

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post = _create_post(
            client,
            body="@bob hola@carol.org @CAROL @nadie @alice y @BOB",
        ).json()
        assert [item["handle"] for item in post["mentions"]] == [
            "bob",
            "carol",
            "alice",
        ]
        assert post["mentions"][0] == {
            "handle": "bob",
            "current_handle": "bob",
            "display_name": "Bob",
        }
        assert post["mentions"][2]["current_handle"] == "alice"
        # Límite de 10 menciones distintas; las demás quedan como texto.
        body = " ".join(f"@user{index:02d}" for index in range(12))
        limited = _create_post(client, body=body).json()
        assert [item["handle"] for item in limited["mentions"]] == [
            f"user{index:02d}" for index in range(10)
        ]

    # Cambio de handle: la mención guardada sigue apuntando a la persona.
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        changed = _req(client, "PATCH", "/api/social/me", {"handle": "bob_new"})
        assert changed.status_code == 200, changed.text
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        old = client.get(f"/api/social/posts/{post['id']}").json()
        assert old["mentions"][0] == {
            "handle": "bob",
            "current_handle": "bob_new",
            "display_name": "Bob",
        }
        fresh = _create_post(client, body="@bob_new y @bob").json()
        assert [item["handle"] for item in fresh["mentions"]] == ["bob_new"]
        assert fresh["mentions"][0]["current_handle"] == "bob_new"
        # Editar recalcula las menciones.
        edited = _req(
            client, "PATCH", f"/api/social/posts/{fresh['id']}", {"body": "@carol"}
        )
        assert edited.status_code == 200, edited.text
        assert [item["handle"] for item in edited.json()["mentions"]] == ["carol"]

    # Menciones en comentarios: guardadas y resueltas igual.
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        comment = _req(
            client,
            "POST",
            f"/api/social/posts/{post['id']}/comments",
            {"body": "hola @carol y @ALICE"},
        ).json()
        assert [item["handle"] for item in comment["mentions"]] == ["carol", "alice"]
        assert comment["mentions"][1]["current_handle"] == "alice"


# -- avisos -------------------------------------------------------------------


def test_alerts_each_kind_single_rule_and_excerpts(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in (
        (ALICE, "Alice"),
        (BOB, "Bob"),
        (CAROL, "Carol"),
        (DAVE, "Dave"),
    ):
        _profile(cfg, steam64, name)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        mention_post = _create_post(client, body="@bob hola mundo").json()
        target_post = _create_post(client, body="post de alice").json()

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        mention_comment = _req(
            client,
            "POST",
            f"/api/social/posts/{target_post['id']}/comments",
            {"body": "te menciones @alice y @carol"},
        ).json()
        quote = _create_post(
            client,
            body="cita @alice y @carol",
            quote_of=target_post["id"],
        ).json()
        # Repost sin cita; like sin aviso.
        assert (
            _req(client, "POST", f"/api/social/posts/{target_post['id']}/repost")
            .status_code
            == 200
        )
        assert (
            _req(client, "POST", f"/api/social/posts/{target_post['id']}/like")
            .status_code
            == 200
        )

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        # Comentar en el propio post: sin aviso a uno mismo.
        own_comment = _req(
            client,
            "POST",
            f"/api/social/posts/{target_post['id']}/comments",
            {"body": "yo mismo @alice y @carol"},
        ).json()
        assert own_comment["mentions"]

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        followed = _req(client, "POST", "/api/social/follow/carol")
        assert followed.status_code == 200

    # Bob: solo el aviso de mención del post de Alice; sus acciones no le avisan.
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        page = client.get("/api/social/alerts").json()
        assert page["unread"] == 1
        assert client.get("/api/social/alerts/count").json() == {"unread": 1}
        assert len(page["items"]) == 1
        alert = page["items"][0]
        assert set(alert) == {
            "id",
            "kind",
            "actor",
            "post_id",
            "comment_id",
            "excerpt",
            "created_at",
            "read",
        }
        assert alert["kind"] == "mention"
        assert alert["actor"]["steam64"] == ALICE
        assert alert["post_id"] == mention_post["id"]
        assert alert["comment_id"] is None
        assert alert["excerpt"] == "@bob hola mundo"
        assert alert["read"] is False

    # Alice: mención(comment? no), comment, quote, repost; nunca mention del
    # mismo suceso en que es autora del post citado o comentado.
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        items = _alerts_all(client)
        kinds = sorted(item["kind"] for item in items)
        assert kinds == ["comment", "quote", "repost"]
        by_kind = {item["kind"]: item for item in items}
        comment_alert = by_kind["comment"]
        # El comentario de Bob menciona a Alice, pero solo recibe `comment`.
        assert comment_alert["comment_id"] == mention_comment["id"]
        assert comment_alert["actor"]["steam64"] == BOB
        assert comment_alert["excerpt"] == "te menciones @alice y @carol"
        assert all(item["kind"] != "mention" for item in items)
        quote_alert = by_kind["quote"]
        assert quote_alert["actor"]["steam64"] == BOB
        assert quote_alert["post_id"] == quote["id"]
        assert quote_alert["comment_id"] is None
        assert quote_alert["excerpt"] == "cita @alice y @carol"
        repost_alert = by_kind["repost"]
        assert repost_alert["post_id"] == target_post["id"]
        assert repost_alert["excerpt"] == "post de alice"
        assert comment_alert["post_id"] == target_post["id"]

    # Carol: mention en post, mention en comentario, mention en cita, follow.
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        items = _alerts_all(client)
        kinds = sorted(item["kind"] for item in items)
        assert kinds == ["follow", "mention", "mention", "mention"]
        follow_alert = next(item for item in items if item["kind"] == "follow")
        assert follow_alert["actor"]["steam64"] == BOB
        assert follow_alert["post_id"] is None
        assert follow_alert["comment_id"] is None
        assert follow_alert["excerpt"] == ""
        mentions = [item for item in items if item["kind"] == "mention"]
        assert sorted(item["excerpt"] for item in mentions) == [
            "cita @alice y @carol",
            "te menciones @alice y @carol",
            "yo mismo @alice y @carol",
        ]
        in_comment = [
            item for item in mentions if item["excerpt"] == "te menciones @alice y @carol"
        ]
        assert len(in_comment) == 1
        assert in_comment[0]["comment_id"] == mention_comment["id"]
        in_quote = [item for item in mentions if item["comment_id"] is None]
        assert len(in_quote) == 1
        assert in_quote[0]["post_id"] == quote["id"]

    # Dave: mención en post normal de Carol (no cita).
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        plain = _create_post(client, body="@dave hey").json()
    with central_client(cfg, principal(steam64=DAVE), clock=lambda: clock[0]) as client:
        items = _alerts_all(client)
        assert len(items) == 1
        assert items[0]["kind"] == "mention"
        assert items[0]["post_id"] == plain["id"]
        assert items[0]["excerpt"] == "@dave hey"


def test_alert_duplicates_edit_and_90_day_cleanup(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in (
        (ALICE, "Alice"),
        (BOB, "Bob"),
        (CAROL, "Carol"),
        (DAVE, "Dave"),
    ):
        _profile(cfg, steam64, name)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="@bob hola").json()
        own = _create_post(client, body="post propio de alice").json()

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        bob_own_post = _create_post(client, body="post propio de bob").json()
        # Seguir → dejar de seguir → seguir: un solo aviso.
        for _ in range(2):
            assert _req(client, "POST", "/api/social/follow/alice").status_code == 200
            assert _req(client, "DELETE", "/api/social/follow/alice").status_code == 200
        assert _req(client, "POST", "/api/social/follow/alice").status_code == 200
        # Compartir → descompartir → compartir: un solo aviso.
        for _ in range(2):
            assert (
                _req(client, "POST", f"/api/social/posts/{own['id']}/repost").status_code
                == 200
            )
            assert (
                _req(
                    client, "DELETE", f"/api/social/posts/{own['id']}/repost"
                ).status_code
                == 200
            )
        assert (
            _req(client, "POST", f"/api/social/posts/{own['id']}/repost").status_code
            == 200
        )
        # Compartir un post de Alice: aviso a Alice.
        assert (
            _req(client, "POST", f"/api/social/posts/{post['id']}/repost").status_code
            == 200
        )
        # Compartir el post propio: sin aviso a uno mismo.
        assert (
            _req(
                client, "POST", f"/api/social/posts/{bob_own_post['id']}/repost"
            ).status_code
            == 200
        )
        assert _req(client, "POST", f"/api/social/posts/{bob_own_post['id']}/like").status_code == 200
        # Bob solo tiene el aviso de mención del post de Alice.
        assert [row["kind"] for row in _alert_rows(cfg, BOB)] == ["mention"]

    alice_rows = _alert_rows(cfg, ALICE)
    assert [row["kind"] for row in alice_rows].count("follow") == 1
    assert [row["kind"] for row in alice_rows].count("repost") == 2
    alice_reposts = [row for row in alice_rows if row["kind"] == "repost"]
    assert {row["post_id"] for row in alice_reposts} == {post["id"], own["id"]}

    # Editar un post solo avisa a las menciones nuevas.
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        edited = _req(
            client,
            "PATCH",
            f"/api/social/posts/{post['id']}",
            {"body": "@bob @carol"},
        )
        assert edited.status_code == 200, edited.text
        again = _req(
            client,
            "PATCH",
            f"/api/social/posts/{post['id']}",
            {"body": "@bob @carol"},
        )
        assert again.status_code == 200
        edited2 = _req(
            client,
            "PATCH",
            f"/api/social/posts/{post['id']}",
            {"body": "@carol @dave"},
        )
        assert edited2.status_code == 200

    def mention_rows(steam64: str, post_id: int) -> list[dict]:
        return [
            row
            for row in _alert_rows(cfg, steam64)
            if row["kind"] == "mention" and row["post_id"] == post_id
        ]

    assert len(mention_rows(BOB, post["id"])) == 1
    assert len(mention_rows(CAROL, post["id"])) == 1
    assert len(mention_rows(DAVE, post["id"])) == 1

    # Limpieza de avisos de más de 90 días: al escribir avisos y como mucho
    # una vez por hora.
    conn = audit.connect(cfg.db_path)
    try:
        old_at = int(T0 - 100 * 86400)
        recent_at = int(T0 - 10 * 86400)
        conn.execute(
            "INSERT OR IGNORE INTO social_alerts "
            "(steam64, kind, actor, post_id, comment_id, created_at) "
            "VALUES (?, 'follow', ?, NULL, NULL, ?)",
            (SIXTH, DAVE, old_at),
        )
        conn.execute(
            "INSERT OR IGNORE INTO social_alerts "
            "(steam64, kind, actor, post_id, comment_id, created_at) "
            "VALUES (?, 'follow', ?, NULL, NULL, ?)",
            (SIXTH, BOB, recent_at),
        )
        conn.commit()
    finally:
        conn.close()

    cleanup_clock = [T0]
    with central_client(
        cfg, principal(steam64=BOB), clock=lambda: cleanup_clock[0]
    ) as client:
        # Un comentario dispara el alta de avisos y la limpieza (instancia nueva
        # de la app con la marca en memoria vacía).
        created = _req(
            client,
            "POST",
            f"/api/social/posts/{post['id']}/comments",
            {"body": "limpia"},
        )
        assert created.status_code == 201, created.text
        remaining = _alert_rows(cfg, SIXTH)
        assert [row["actor"] for row in remaining] == [BOB]
        # Otra vez dentro de la misma hora: no limpia.
        conn = audit.connect(cfg.db_path)
        try:
            conn.execute(
                "INSERT OR IGNORE INTO social_alerts "
                "(steam64, kind, actor, post_id, comment_id, created_at) "
                "VALUES (?, 'follow', ?, NULL, NULL, ?)",
                (SIXTH, ALICE, old_at),
            )
            conn.commit()
        finally:
            conn.close()
        created = _req(
            client,
            "POST",
            f"/api/social/posts/{post['id']}/comments",
            {"body": "sin limpiar"},
        )
        assert created.status_code == 201
        assert len(_alert_rows(cfg, SIXTH)) == 2
        cleanup_clock[0] = T0 + 3601
        created = _req(
            client,
            "POST",
            f"/api/social/posts/{post['id']}/comments",
            {"body": "limpia otra vez"},
        )
        assert created.status_code == 201
        remaining = _alert_rows(cfg, SIXTH)
        assert [row["actor"] for row in remaining] == [BOB]


def test_alert_reads_count_pagination_and_visibility(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in ((ALICE, "Alice"), (BOB, "Bob"), (CAROL, "Carol")):
        _profile(cfg, steam64, name)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="post de alice @bob").json()
        target = _create_post(client, body="otro post de alice").json()

    # Comentarios de Bob en el post de Alice: 35 avisos `comment` + menciones.
    store = SocialStore(cfg.db_path, clock=lambda: clock[0])
    for index in range(35):
        store.create_comment(
            target["id"], BOB, body=f"comentario {index:02d}", at=T0 + 10 + index
        )

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        first = client.get("/api/social/alerts")
        assert first.status_code == 200, first.text
        page1 = first.json()
        assert len(page1["items"]) == 30
        assert page1["next_cursor"] is not None
        # `unread` cuenta todos los visibles sin leer, no solo la página.
        assert page1["unread"] == 35
        assert client.get("/api/social/alerts/count").json() == {"unread": 35}
        rest = _alerts_all(client)
        assert len(rest) == 35
        ids = [item["id"] for item in rest]
        assert ids == sorted(ids, reverse=True)
        assert len(set(ids)) == 35
        assert client.get("/api/social/alerts", params={"cursor": "basura"}).status_code == 400

        # Solo se marcan avisos propios; ids ajenos o inexistentes se ignoran.
        my_items = rest
        first_id = my_items[0]["id"]
        bob_alert_ids = [row["id"] for row in _alert_rows(cfg, BOB)]
        assert bob_alert_ids
        marked = _req(
            client,
            "POST",
            "/api/social/alerts/read",
            {"ids": [first_id, bob_alert_ids[0], 9999]},
        )
        assert marked.status_code == 200, marked.text
        assert marked.json() == {"unread": 34}
        assert client.get("/api/social/alerts/count").json() == {"unread": 34}
        # El aviso de Bob sigue sin leer.
        with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as bob:
            assert bob.get("/api/social/alerts/count").json() == {"unread": 1}
            assert bob.get("/api/social/alerts").json()["items"][0]["read"] is False

        # `all: true` marca todos los propios.
        all_read = _req(client, "POST", "/api/social/alerts/read", {"all": True})
        assert all_read.status_code == 200
        assert all_read.json() == {"unread": 0}
        assert client.get("/api/social/alerts").json()["unread"] == 0
        # Validación del cuerpo.
        for payload in (
            {},
            {"ids": "x"},
            {"ids": [True]},
            {"ids": [-1]},
            {"ids": [2**63]},
            {"ids": list(range(1, 1002))},
            {"all": "sí"},
        ):
            response = _req(client, "POST", "/api/social/alerts/read", payload)
            assert response.status_code == 422, payload

    # Visibilidad: un aviso de contenido oculto o borrado no se lista ni cuenta
    # (salvo que quien lo recibe sea moderador).
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        fresh = _create_post(client, body="para ocultar @carol").json()
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 1}
        assert len(_alerts_all(client)) == 1
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{fresh['id']}/hide").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 0}
        assert _alerts_all(client) == []
        # Como moderadora sí lo ve.
    with central_client(
        cfg, principal("social.moderate", steam64=CAROL), clock=lambda: clock[0]
    ) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 1}
        assert len(_alerts_all(client)) == 1
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{fresh['id']}/unhide").status_code
            == 200
        )
    # Comentario oculto: su aviso desaparece salvo para moderador.
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        comment = _req(
            client,
            "POST",
            f"/api/social/posts/{fresh['id']}/comments",
            {"body": "menciono a @carol"},
        ).json()
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        # mention en comentario + mention en el post: 2 avisos visibles.
        assert client.get("/api/social/alerts/count").json() == {"unread": 2}
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(
                client, "POST", f"/api/social/comments/{comment['id']}/hide"
            ).status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 1}
        assert all(item["comment_id"] is None for item in _alerts_all(client))
    with central_client(
        cfg, principal("social.moderate", steam64=CAROL), clock=lambda: clock[0]
    ) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 2}
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(
                client, "POST", f"/api/social/comments/{comment['id']}/unhide"
            ).status_code
            == 200
        )
        # Borrar el comentario: el aviso desaparece para todos.
        assert (
            _req(client, "DELETE", f"/api/social/comments/{comment['id']}").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 1}
    with central_client(
        cfg, principal("social.moderate", steam64=CAROL), clock=lambda: clock[0]
    ) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 1}
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        assert (
            _req(client, "DELETE", f"/api/social/posts/{fresh['id']}").status_code
            == 200
        )
    with central_client(
        cfg, principal("social.moderate", steam64=CAROL), clock=lambda: clock[0]
    ) as client:
        assert client.get("/api/social/alerts/count").json() == {"unread": 0}
        assert _alerts_all(client) == []


def test_alert_excerpt_truncation_and_quote_alert_visibility(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in ((ALICE, "Alice"), (BOB, "Bob"), (CAROL, "Carol")):
        _profile(cfg, steam64, name)
    long_post = "@bob " + "x" * 200
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        mention_post = _create_post(client, body=long_post).json()
        target = _create_post(client, body="@carol objetivo").json()
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        items = _alerts_all(client)
        assert len(items) == 1
        assert items[0]["excerpt"] == long_post[:139] + "…"
        assert len(items[0]["excerpt"]) == 140
        long_comment = "@carol " + "y" * 300
        comment = _req(
            client,
            "POST",
            f"/api/social/posts/{mention_post['id']}/comments",
            {"body": long_comment},
        ).json()
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        # Mención del comentario largo (el aviso `comment` es para la autora).
        long_mentions = [
            item
            for item in _alerts_all(client)
            if item["kind"] == "mention" and item["comment_id"] is not None
        ]
        assert len(long_mentions) == 1
        assert long_mentions[0]["excerpt"] == long_comment[:139] + "…"
        assert long_mentions[0]["comment_id"] == comment["id"]
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        comment_alerts = [
            item for item in _alerts_all(client) if item["kind"] == "comment"
        ]
        assert len(comment_alerts) == 1
        assert comment_alerts[0]["excerpt"] == long_comment[:139] + "…"

    # Aviso `quote`: si el post que cita se oculta o se borra, no se lista ni
    # cuenta (salvo moderador); al mostrarlo vuelve.
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        quote_body = "@carol " + "z" * 200
        quote = _create_post(client, body=quote_body, quote_of=target["id"]).json()
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        quote_alerts = [
            item
            for item in _alerts_all(client)
            if item["kind"] == "mention" and item["post_id"] == quote["id"]
        ]
        assert len(quote_alerts) == 1
        assert quote_alerts[0]["excerpt"] == quote_body[:139] + "…"
        before = client.get("/api/social/alerts/count").json()["unread"]
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{quote['id']}/hide").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        assert client.get("/api/social/alerts/count").json()["unread"] == before - 1
        assert all(item["post_id"] != quote["id"] for item in _alerts_all(client))
    with central_client(
        cfg, principal("social.moderate", steam64=CAROL), clock=lambda: clock[0]
    ) as client:
        assert client.get("/api/social/alerts/count").json()["unread"] == before
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        assert (
            _req(client, "DELETE", f"/api/social/posts/{quote['id']}").status_code
            == 200
        )
    with central_client(
        cfg, principal("social.moderate", steam64=CAROL), clock=lambda: clock[0]
    ) as client:
        assert client.get("/api/social/alerts/count").json()["unread"] == before - 1


# -- repost sin cita ----------------------------------------------------------


def test_repost_endpoint_idempotent_counter_and_rate(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in ((ALICE, "Alice"), (BOB, "Bob"), (CAROL, "Carol")):
        _profile(cfg, steam64, name)
    _profile(cfg, UNPLAYED, "SinJugar", played=False)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="comparteme").json()
        post_id = post["id"]
        assert post["repost_count"] == 0
        assert post["reposted_by_me"] is False

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        first = _req(client, "POST", f"/api/social/posts/{post_id}/repost")
        assert first.status_code == 200, first.text
        assert first.json() == {"reposted": True, "repost_count": 1}
        again = _req(client, "POST", f"/api/social/posts/{post_id}/repost")
        assert again.status_code == 200
        assert again.json() == {"reposted": True, "repost_count": 1}
        seen = client.get(f"/api/social/posts/{post_id}").json()
        assert seen["repost_count"] == 1
        assert seen["reposted_by_me"] is True
        removed = _req(client, "DELETE", f"/api/social/posts/{post_id}/repost")
        assert removed.status_code == 200
        assert removed.json() == {"reposted": False, "repost_count": 0}
        again_removed = _req(client, "DELETE", f"/api/social/posts/{post_id}/repost")
        assert again_removed.status_code == 200
        assert again_removed.json() == {"reposted": False, "repost_count": 0}
        assert client.get(f"/api/social/posts/{post_id}").json()["reposted_by_me"] is False

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        own = _req(client, "POST", f"/api/social/posts/{post_id}/repost")
        assert own.status_code == 200
        assert own.json() == {"reposted": True, "repost_count": 1}
        seen = client.get(f"/api/social/posts/{post_id}").json()
        assert seen["repost_count"] == 1
        assert seen["reposted_by_me"] is True
        # Sin aviso a uno mismo (solo queda el de Bob, que sí compartió el post).
        own_alerts = _alerts_all(client)
        assert all(item["actor"]["steam64"] != ALICE for item in own_alerts)
        assert [(item["kind"], item["actor"]["steam64"]) for item in own_alerts] == [
            ("repost", BOB)
        ]

    with central_client(cfg, principal(steam64=UNPLAYED), clock=lambda: clock[0]) as client:
        denied = _req(client, "POST", f"/api/social/posts/{post_id}/repost")
        assert denied.status_code == 403
        assert denied.json()["detail"] == (
            "Para compartir tienes que haber jugado en algún servidor de Nexo"
        )

    # Post oculto para quien comparte → 404; borrado → 404.
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        hidden_post = _create_post(client, body="oculto").json()["id"]
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{hidden_post}/hide").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{hidden_post}/repost").status_code
            == 404
        )
        assert (
            _req(client, "DELETE", f"/api/social/posts/{hidden_post}/repost").status_code
            == 404
        )
        assert (
            _req(client, "POST", "/api/social/posts/9999/repost").status_code == 404
        )
    # El cubo de 60/hora es el mismo que likes y seguidos.
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        for _ in range(59):
            like = _req(client, "POST", f"/api/social/posts/{post_id}/like")
            assert like.status_code == 200, like.text
        repost = _req(client, "POST", f"/api/social/posts/{post_id}/repost")
        assert repost.status_code == 200, repost.text
        overflow = _req(client, "POST", f"/api/social/posts/{post_id}/repost")
        assert overflow.status_code == 429
        assert "60 likes y seguidos por hora" in overflow.json()["detail"]
        clock[0] += 3601
        assert (
            _req(client, "POST", f"/api/social/posts/{post_id}/repost").status_code
            == 200
        )


# -- citas --------------------------------------------------------------------


def test_quote_contract_visibility_quote_count_and_audit(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in ((ALICE, "Alice"), (BOB, "Bob"), (CAROL, "Carol")):
        _profile(cfg, steam64, name)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        original = _create_post(
            client,
            body="original",
            media=[{"data": _b64(PNG), "alt": "foto"}],
        ).json()
        original_id = original["id"]
        assert original["quote"] is None
        assert original["quote_count"] == 0
        assert len(original["media"]) == 1

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        quoted = _create_post(client, body="mi cita", quote_of=original_id)
        assert quoted.status_code == 201, quoted.text
        quote_post = quoted.json()
        assert quote_post["quote"] == {
            "id": original_id,
            "author": {
                "steam64": ALICE,
                "handle": "alice",
                "display_name": "Alice",
                "avatar_url": None,
                "steam_avatar_url": None,
                "official": False,
                "admin": False,
            },
            "body": "original",
            "media": original["media"],
            "created_at": int(T0),
            "edited_at": None,
            "quote_of": None,
            "unavailable": False,
        }
        assert quote_post["quote_count"] == 0
        # Para compartir sin comentario está el repost: texto o fotos obligatorios.
        empty_quote = _create_post(client, body="   ", quote_of=original_id)
        assert empty_quote.status_code == 422
        photo_quote = _create_post(
            client,
            body="",
            quote_of=original_id,
            media=[{"data": _b64(PNG)}],
        )
        assert photo_quote.status_code == 201, photo_quote.text
        assert photo_quote.json()["quote"]["media"] == original["media"]
        for bad in ("x", 0, True, -3):
            response = _create_post(client, body="cita", quote_of=bad)
            assert response.status_code == 422, bad
        assert _create_post(client, body="cita", quote_of=9999).status_code == 404

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        refreshed = client.get(f"/api/social/posts/{original_id}").json()
        assert refreshed["quote_count"] == 2

    # Cita de una cita: un solo nivel (la cita de la cita no se anida).
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        nested = _create_post(
            client, body="cita de cita", quote_of=quote_post["id"]
        ).json()
        inner = nested["quote"]
        assert inner["id"] == quote_post["id"]
        assert inner["body"] == "mi cita"
        assert inner["quote_of"] == original_id
        assert "quote" not in inner
        assert inner["unavailable"] is False

    # Ocultar el post citado: unavailable para terceros, visible para su autora
    # y para moderadores; la cita conserva su id.
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{original_id}/hide").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        seen = client.get(f"/api/social/posts/{quote_post['id']}").json()
        assert seen["quote"] == {"id": original_id, "unavailable": True}
        # La cita de una cita no filtra el cuerpo del citado oculto.
        nested_view = client.get(f"/api/social/posts/{nested['id']}").json()
        assert nested_view["quote"]["unavailable"] is False
        assert nested_view["quote"]["body"] == "mi cita"
        assert nested_view["quote"]["quote_of"] == original_id
        assert (
            _create_post(client, body="otra cita", quote_of=original_id).status_code
            == 404
        )
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        # La autora del citado oculto sí lo ve y puede citarlo.
        own_view = client.get(f"/api/social/posts/{quote_post['id']}").json()
        assert own_view["quote"]["unavailable"] is False
        assert own_view["quote"]["body"] == "original"
        assert own_view["quote"]["media"] == original["media"]
        requote = _create_post(client, body="cita propia", quote_of=original_id)
        assert requote.status_code == 201, requote.text
        requote_id = requote.json()["id"]
        assert requote.json()["quote"]["unavailable"] is False
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        mod_view = client.get(f"/api/social/posts/{quote_post['id']}").json()
        assert mod_view["quote"]["unavailable"] is False
        assert (
            _req(client, "POST", f"/api/social/posts/{original_id}/unhide").status_code
            == 200
        )

    # quote_count = citas visibles (ni borradas ni ocultas).
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        assert (
            client.get(f"/api/social/posts/{original_id}").json()["quote_count"] == 3
        )
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/posts/{quote_post['id']}/hide").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        assert (
            client.get(f"/api/social/posts/{original_id}").json()["quote_count"] == 2
        )
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(
                client, "POST", f"/api/social/posts/{quote_post['id']}/unhide"
            ).status_code
            == 200
        )
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        assert (
            client.get(f"/api/social/posts/{original_id}").json()["quote_count"] == 3
        )
        assert (
            _req(client, "DELETE", f"/api/social/posts/{quote_post['id']}").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        assert (
            client.get(f"/api/social/posts/{original_id}").json()["quote_count"] == 2
        )

    # Borrar el citado deja las citas como unavailable y no se puede citar más.
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        assert (
            _req(client, "DELETE", f"/api/social/posts/{original_id}").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        seen = client.get(f"/api/social/posts/{requote_id}").json()
        assert seen["quote"] == {"id": original_id, "unavailable": True}
        photo_seen = client.get(f"/api/social/posts/{photo_quote.json()['id']}").json()
        assert photo_seen["quote"] == {"id": original_id, "unavailable": True}
        assert _create_post(client, body="tarde", quote_of=original_id).status_code == 404

    # Auditoría: la cita es social_post_create con quote_of=<id> en detail.
    rows = audit.query(cfg.db_path, action="social_post_create", limit=500)
    assert any(
        row["target"] == str(quote_post["id"])
        and f"quote_of={original_id}" in row["detail"]
        for row in rows
    )


# -- feeds y perfil con reposts -----------------------------------------------


def test_following_feed_and_profile_with_reposts_and_cursor(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in (
        (ALICE, "Alice"),
        (BOB, "Bob"),
        (CAROL, "Carol"),
        (VIEWER, "Vega"),
    ):
        _profile(cfg, steam64, name)
    store = SocialStore(cfg.db_path, clock=lambda: clock[0])
    viewer_view = (VIEWER, False)

    a1 = store.create_post(ALICE, body="a1", at=T0 + 100)["id"]
    a2 = store.create_post(ALICE, body="a2", at=T0 + 200)["id"]
    b1 = store.create_post(BOB, body="b1", at=T0 + 150)["id"]
    b2 = store.create_post(BOB, body="b2", at=T0 + 250)["id"]
    own = store.create_post(VIEWER, body="propio", at=T0 + 120)["id"]
    carol_post = store.create_post(CAROL, body="c1", at=T0 + 130)["id"]

    store.set_follow(VIEWER, ALICE, True, at=T0 + 10)
    store.set_follow(VIEWER, BOB, True, at=T0 + 10)

    # Reposts de posts ajenos y propios (sin cita).
    store.set_repost(b2, ALICE, True, at=T0 + 300)  # Alice reposta b2
    store.set_repost(a1, BOB, True, at=T0 + 350)  # Bob reposta a1
    store.set_repost(a2, VIEWER, True, at=T0 + 220)  # Vega reposta a2
    store.set_repost(a1, CAROL, True, at=T0 + 400)  # Carol no la sigue Vega

    page = store.feed("following", viewer_view)
    ids = [item["id"] for item in page["posts"]]
    assert ids == [a1, b2, a2, b1, own]
    by_id = {item["id"]: item for item in page["posts"]}
    assert by_id[a1]["reposted_by"]["handle"] == "bob"
    assert by_id[a1]["reposted_at"] == int(T0 + 350)
    assert by_id[b2]["reposted_by"]["handle"] == "alice"
    assert by_id[b2]["reposted_at"] == int(T0 + 300)
    assert by_id[a2]["reposted_by"]["handle"] == "vega"
    assert by_id[a2]["reposted_at"] == int(T0 + 220)
    assert by_id[a2]["reposted_by_me"] is True
    assert by_id[b1]["reposted_by"] is None and by_id[b1]["reposted_at"] is None
    assert by_id[own]["reposted_by"] is None

    # «Recientes»: solo posts, incluida la de Carol (y las citas), sin reposts.
    recent = store.feed("recent", viewer_view)
    recent_ids = [item["id"] for item in recent["posts"]]
    recent_created = [item["created_at"] for item in recent["posts"]]
    assert recent_created == sorted(recent_created, reverse=True)
    assert set(recent_ids) == {a1, a2, b1, b2, own, carol_post}
    assert all(item["reposted_by"] is None for item in recent["posts"])
    assert all(item["reposted_at"] is None for item in recent["posts"])

    # Perfil: sus posts y sus reposts, con reposted_by.
    profile = store.author_posts(BOB, viewer_view)
    bob_ids = [item["id"] for item in profile["posts"]]
    assert bob_ids == [a1, b2, b1]
    bob_by_id = {item["id"]: item for item in profile["posts"]}
    assert bob_by_id[a1]["reposted_by"]["handle"] == "bob"
    assert bob_by_id[a1]["reposted_at"] == int(T0 + 350)
    assert bob_by_id[b2]["reposted_by"] is None
    assert bob_by_id[b1]["reposted_by"] is None
    assert all(pid != carol_post for pid in bob_ids)

    # Paginación con cursor mezclando posts y reposts, sin saltos ni
    # repeticiones, incluso con segundos repetidos.
    many: list[int] = []
    for index in range(8):
        pid = store.create_post(
            ALICE if index % 2 == 0 else BOB,
            body=f"muchos {index}",
            at=T0 + 600 + index,
        )["id"]
        many.append(pid)
        store.set_repost(pid, BOB if index % 2 == 0 else ALICE, True, at=T0 + 700 + index)
    tie_a = store.create_post(ALICE, body="empate a", at=T0 + 900)["id"]
    tie_b = store.create_post(BOB, body="empate b", at=T0 + 900)["id"]
    store.set_repost(tie_a, BOB, True, at=T0 + 950)
    store.set_repost(tie_b, ALICE, True, at=T0 + 950)

    full = store.feed("following", viewer_view, limit=200)
    full_ids = [item["id"] for item in full["posts"]]
    assert len(full_ids) == len(set(full_ids))
    collected: list[int] = []
    cursor = None
    for _ in range(100):
        page_i = store.feed("following", viewer_view, cursor=cursor, limit=3)
        collected.extend(item["id"] for item in page_i["posts"])
        cursor = page_i["next_cursor"]
        if cursor is None:
            break
    assert collected == full_ids
    assert len(collected) == len(set(collected))

    # Ocultar el post de un autor seguido: su repost y su post desaparecen,
    # salvo para su autora o un moderador.
    store.set_follow(MOD, ALICE, True, at=T0 + 990)
    store.set_hidden(a1, MOD, True, at=T0 + 1000)
    hidden_view = [item["id"] for item in store.feed("following", viewer_view)["posts"]]
    assert a1 not in hidden_view
    author_view = [
        item["id"] for item in store.feed("following", (ALICE, False))["posts"]
    ]
    assert a1 in author_view
    mod_view = [
        item["id"] for item in store.feed("following", (MOD, True))["posts"]
    ]
    assert a1 in mod_view
    store.set_hidden(a1, MOD, False, at=T0 + 1010)

    # Borrar un post: desaparece también su repost.
    store.delete_post(b1, at=T0 + 1020)
    after_delete = [
        item["id"] for item in store.feed("following", viewer_view)["posts"]
    ]
    assert b1 not in after_delete

    # Por HTTP: mismo perfil con reposts y cursor inválido → 400.
    with central_client(cfg, principal(steam64=VIEWER), clock=lambda: clock[0]) as client:
        profile_http = client.get("/api/social/profiles/bob")
        assert profile_http.status_code == 200, profile_http.text
        body = profile_http.json()
        a1_in_profile = next(
            item for item in body["posts"] if item["id"] == a1
        )
        assert a1_in_profile["reposted_by"]["handle"] == "bob"
        assert a1_in_profile["reposted_at"] == int(T0 + 350)
        feed_http = client.get("/api/social/feed", params={"tab": "following"})
        assert feed_http.status_code == 200, feed_http.text
        http_ids = [item["id"] for item in feed_http.json()["posts"]]
        assert http_ids == after_delete
        assert (
            client.get(
                "/api/social/feed", params={"tab": "following", "cursor": "basura"}
            ).status_code
            == 400
        )


# -- hashtags -----------------------------------------------------------------


def test_hashtags_extraction_edit_limits_and_tags_route(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    _profile(cfg, ALICE, "Alice")
    _profile(cfg, BOB, "Bob")

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post = _create_post(
            client,
            body="#DayZ #DÍA #ÑANDÚ #dayz #123 #_ hola#no ##doble #a_b",
        ).json()
        assert post["hashtags"] == ["a_b", "dayz", "día", "ñandú"]
        # Etiqueta de más de 50 caracteres: no cuenta.
        too_long = _create_post(client, body="#" + "a" * 51).json()
        assert too_long["hashtags"] == []
        # Como mucho 10 distintas.
        body = " ".join(f"#tag{index:02d}" for index in range(12))
        limited = _create_post(client, body=body).json()
        assert limited["hashtags"] == [f"tag{index:02d}" for index in range(10)]

    # La etiqueta se recalcula al editar.
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        edited = _req(
            client,
            "PATCH",
            f"/api/social/posts/{post['id']}",
            {"body": "#nuevo y #DayZ"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["hashtags"] == ["dayz", "nuevo"]
        via_old = client.get("/api/social/tags/" + urlquote("día"))
        assert via_old.status_code == 200, via_old.text
        assert post["id"] not in [item["id"] for item in via_old.json()["posts"]]
        tagged = client.get("/api/social/tags/nuevo")
        assert tagged.status_code == 200, tagged.text
        assert tagged.json()["tag"] == "nuevo"
        assert [item["id"] for item in tagged.json()["posts"]] == [post["id"]]

        unicode_post = _create_post(client, body="hola #Día").json()
        unicode_tag = client.get("/api/social/tags/" + urlquote("DÍA"))
        assert unicode_tag.status_code == 200, unicode_tag.text
        assert unicode_tag.json()["tag"] == "día"
        assert [item["id"] for item in unicode_tag.json()["posts"]] == [
            unicode_post["id"]
        ]
        # La cita también procesa hashtags.
        quote = _create_post(
            client, body="cita #citado", quote_of=unicode_post["id"]
        ).json()
        assert quote["hashtags"] == ["citado"]

        # Etiquetas inválidas y cursor inválido → 400.
        for bad in ("123", "_", "a-b", "a" * 51):
            response = client.get("/api/social/tags/" + urlquote(bad))
            assert response.status_code == 400, bad
        assert (
            client.get(
                "/api/social/tags/nuevo", params={"cursor": "basura"}
            ).status_code
            == 400
        )

    # /tags/{tag}: 20 por página, del más nuevo al más viejo, con visibilidad.
    store = SocialStore(cfg.db_path, clock=lambda: clock[0])
    tag_ids: list[int] = []
    for index in range(25):
        tag_ids.append(
            store.create_post(
                BOB, body=f"#paginado {index:02d}", at=T0 + 100 + index
            )["id"]
        )
    hidden_id = tag_ids[-1]
    deleted_id = tag_ids[0]
    store.set_hidden(hidden_id, MOD, True, at=T0 + 500)
    store.delete_post(deleted_id, at=T0 + 500)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        first = client.get("/api/social/tags/Paginado")
        assert first.status_code == 200, first.text
        page1 = first.json()
        assert page1["tag"] == "paginado"
        assert len(page1["posts"]) == 20
        assert page1["next_cursor"] is not None
        page2 = client.get(
            "/api/social/tags/paginado",
            params={"cursor": page1["next_cursor"]},
        ).json()
        items = page1["posts"] + page2["posts"]
        ids = [item["id"] for item in items]
        assert ids == sorted(ids, reverse=True)
        assert set(ids) == set(tag_ids[1:-1])
        assert hidden_id not in ids and deleted_id not in ids
        assert page2["next_cursor"] is None
        assert all("paginado" in item["hashtags"] for item in items)
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        own = client.get("/api/social/tags/paginado").json()
        assert own["posts"][0]["id"] == hidden_id
        assert hidden_id in [item["id"] for item in own["posts"]]
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        as_mod = client.get("/api/social/tags/paginado").json()
        assert hidden_id in [item["id"] for item in as_mod["posts"]]


# -- autocompletado -----------------------------------------------------------


def test_handles_autocomplete_ordering_wildcards_and_limits(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    for steam64, handle, display in (
        ("7656119000002_1", "ana_1", "Ana Uno"),
        ("7656119000002_2", "ana_2", "Ana Dos"),
        ("7656119000002_3", "anax1", "Otra Ana"),
        ("7656119000002_4", "dana", "Dana Banana"),
        ("7656119000002_5", "bob", "100% real"),
        ("7656119000002_6", "carol", "Normal"),
    ):
        _profile(cfg, steam64.replace("_", "0"), display, handle=handle, played=False)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: T0) as client:
        by_under = client.get("/api/social/handles", params={"q": "ana_"})
        assert by_under.status_code == 200, by_under.text
        items = by_under.json()["items"]
        assert [item["handle"] for item in items] == ["ana_1", "ana_2"]
        assert set(items[0]) == {
            "handle",
            "display_name",
            "avatar_url",
            "steam_avatar_url",
            "official",
            "admin",
            "has_profile",
        }

        prefix = client.get("/api/social/handles", params={"q": "ana"}).json()["items"]
        handles = [item["handle"] for item in prefix]
        assert handles[:3] == ["ana_1", "ana_2", "anax1"]
        assert handles[3:] == ["dana"]
        assert len(handles) == 4

        percent = client.get("/api/social/handles", params={"q": "%"}).json()["items"]
        assert [item["handle"] for item in percent] == ["bob"]

        at_sign = client.get("/api/social/handles", params={"q": "@ana_"}).json()["items"]
        assert [item["handle"] for item in at_sign] == ["ana_1", "ana_2"]

        assert client.get("/api/social/handles", params={"q": ""}).json() == {"items": []}
        assert client.get("/api/social/handles", params={"q": "   "}).json() == {"items": []}
        assert client.get("/api/social/handles", params={"q": "@"}).json() == {"items": []}
        too_long = client.get("/api/social/handles", params={"q": "a" * 21})
        assert too_long.status_code == 400
        twenty = client.get("/api/social/handles", params={"q": "@" + "a" * 20})
        assert twenty.status_code == 200

    # Como mucho 8: primero los handles que empiezan por q.
    for index in range(10):
        _profile(
            cfg,
            f"7656119000003{index:02d}0",
            f"Usuario {index:02d}",
            handle=f"user{index:02d}",
            played=False,
        )
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: T0) as client:
        many = client.get("/api/social/handles", params={"q": "user"}).json()["items"]
        assert [item["handle"] for item in many] == [
            f"user{index:02d}" for index in range(8)
        ]


# -- moderación de comentarios y denuncias ------------------------------------


def test_comment_reports_moderation_and_audit(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in ((ALICE, "Alice"), (BOB, "Bob"), (CAROL, "Carol")):
        _profile(cfg, steam64, name)

    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post = _create_post(client, body="post con comentarios").json()
        post_id = post["id"]

    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        c1 = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "comentario de bob"},
        ).json()
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        c2 = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "comentario de carol"},
        ).json()

    # Denunciar comentario.
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        created = _req(
            client,
            "POST",
            "/api/social/reports",
            {"comment_id": c1["id"], "reason": "  malo  "},
        )
        assert created.status_code == 201, created.text
        report = created.json()
        assert report["kind"] == "comment"
        assert report["post_id"] == post_id
        assert report["comment_id"] == c1["id"]
        assert report["reporter"] == BOB
        assert report["reason"] == "malo"
        assert report["comment"]["id"] == c1["id"]
        assert report["comment"]["author"]["steam64"] == BOB
        assert report["comment"]["author"]["handle"] == "bob"
        assert report["comment"]["body"] == "comentario de bob"
        assert report["comment"]["hidden"] is False
        assert report["comment"]["deleted"] is False
        assert report["post"]["id"] == post_id

        duplicate = _req(
            client,
            "POST",
            "/api/social/reports",
            {"comment_id": c1["id"], "reason": "otra vez"},
        )
        assert duplicate.status_code == 409
        assert "comentario" in duplicate.json()["detail"]
        # Denunciar el post a la vez es otro objetivo distinto.
        post_report = _req(
            client,
            "POST",
            "/api/social/reports",
            {"post_id": post_id, "reason": "post"},
        )
        assert post_report.status_code == 201
        assert post_report.json()["kind"] == "post"
        assert post_report.json()["comment"] is None

        for payload in (
            {},
            {"post_id": post_id, "comment_id": c1["id"], "reason": "x"},
            {"comment_id": "x", "reason": "x"},
            {"comment_id": True, "reason": "x"},
            {"comment_id": c1["id"]},
            {"post_id": True, "reason": "x"},
        ):
            response = _req(client, "POST", "/api/social/reports", payload)
            assert response.status_code == 422, payload
        assert (
            _req(
                client,
                "POST",
                "/api/social/reports",
                {"comment_id": 9999, "reason": "x"},
            ).status_code
            == 404
        )
        # Mismo comentario, otra persona: permitido.
        # (se prueba abajo con Carol)

    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        carol_report = _req(
            client,
            "POST",
            "/api/social/reports",
            {"comment_id": c1["id"], "reason": "spam"},
        )
        assert carol_report.status_code == 201

    # Comentario oculto: invisible para un tercero que lo denuncia → 404;
    # su autor sí lo ve (y choca con su denuncia abierta).
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        assert (
            _req(client, "POST", f"/api/social/comments/{c1['id']}/hide").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        assert (
            _req(
                client,
                "POST",
                "/api/social/reports",
                {"comment_id": c1["id"], "reason": "x"},
            ).status_code
            == 404
        )
        # Tampoco se revela que existe al intentar borrarlo.
        assert (
            _req(client, "DELETE", f"/api/social/comments/{c1['id']}").status_code
            == 404
        )
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        hidden_duplicate = _req(
            client,
            "POST",
            "/api/social/reports",
            {"comment_id": c1["id"], "reason": "otra más"},
        )
        assert hidden_duplicate.status_code == 409

    # Cola de denuncias para moderación, con kind y comment.
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        queue = client.get("/api/social/reports", params={"state": "open"})
        assert queue.status_code == 200, queue.text
        reports = queue.json()["reports"]
        comment_reports = [item for item in reports if item["kind"] == "comment"]
        assert any(
            item["comment"]["id"] == c1["id"] and item["comment"]["hidden"] is True
            for item in comment_reports
        )
        post_reports = [item for item in reports if item["kind"] == "post"]
        assert any(item["post_id"] == post_id and item["comment"] is None for item in post_reports)

        resolved = _req(
            client,
            "POST",
            f"/api/social/reports/{carol_report.json()['id']}/resolve",
            {"resolution": "revisado"},
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["kind"] == "comment"
        assert resolved.json()["comment"]["id"] == c1["id"]
        assert resolved.json()["resolution"] == "revisado"

        # Mostrar el comentario otra vez y ocultar/mostrar con auditoría.
        assert (
            _req(client, "POST", f"/api/social/comments/{c1['id']}/unhide").status_code
            == 200
        )

    # Borrado de comentarios: propio (by_moderator=0) y por moderador (=1).
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        assert (
            _req(client, "DELETE", f"/api/social/comments/{c1['id']}").status_code
            == 200
        )
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        deleted = _req(client, "DELETE", f"/api/social/comments/{c2['id']}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"ok": True}
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        # Denunciar un comentario borrado → 404.
        assert (
            _req(
                client,
                "POST",
                "/api/social/reports",
                {"comment_id": c2["id"], "reason": "x"},
            ).status_code
            == 404
        )

    actions = {row["action"] for row in audit.query(cfg.db_path, limit=500)}
    assert {
        "social_comment_hide",
        "social_comment_unhide",
        "social_comment_delete",
        "social_report",
        "social_report_resolve",
    } <= actions
    delete_rows = audit.query(cfg.db_path, action="social_comment_delete")
    assert any("by_moderator=1" in row["detail"] for row in delete_rows)
    assert any("by_moderator=0" in row["detail"] for row in delete_rows)


def test_report_comment_deleted_and_permissions(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    for steam64, name in ((ALICE, "Alice"), (BOB, "Bob"), (CAROL, "Carol")):
        _profile(cfg, steam64, name)
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post_id = _create_post(client, body="post").json()["id"]
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        c1 = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "de bob"},
        ).json()
        c2 = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "otro de bob"},
        ).json()

    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        report = _req(
            client,
            "POST",
            "/api/social/reports",
            {"comment_id": c1["id"], "reason": "spam"},
        )
        assert report.status_code == 201
        # Comentario ajeno: Carol (no autora ni moderadora) no puede borrarlo.
        assert (
            _req(client, "DELETE", f"/api/social/comments/{c1['id']}").status_code
            == 403
        )
        # Ocultar sin permiso: 403.
        assert (
            _req(client, "POST", f"/api/social/comments/{c1['id']}/hide").status_code
            == 403
        )
        assert (
            _req(client, "POST", f"/api/social/comments/{c1['id']}/unhide").status_code
            == 403
        )
        # Denunciar un comentario borrado → 404.
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        assert (
            _req(client, "DELETE", f"/api/social/comments/{c2['id']}").status_code
            == 200
        )
    with central_client(cfg, principal(steam64=CAROL), clock=lambda: clock[0]) as client:
        gone = _req(
            client,
            "POST",
            "/api/social/reports",
            {"comment_id": c2["id"], "reason": "x"},
        )
        assert gone.status_code == 404

    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        queue = client.get("/api/social/reports").json()["reports"]
        assert len(queue) == 1
        assert queue[0]["kind"] == "comment"
        assert queue[0]["comment"]["deleted"] is False
        # Borrar el comentario denunciado: la cola lo refleja y no lo filtra a
        # terceros (solo moderadores leen la cola).
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        assert (
            _req(client, "DELETE", f"/api/social/comments/{c1['id']}").status_code
            == 200
        )
        assert client.get("/api/social/posts/9999/comments").status_code == 404
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        queue = client.get("/api/social/reports").json()["reports"]
        assert queue[0]["comment"]["deleted"] is True
        assert (
            client.get("/api/social/reports").status_code == 200
        )
    # Ocultar/mostrar/borrar comentarios inexistentes → 404.
    with central_client(
        cfg, principal("social.moderate", steam64=MOD), clock=lambda: clock[0]
    ) as client:
        for method, path in (
            ("POST", "/api/social/comments/9999/hide"),
            ("POST", "/api/social/comments/9999/unhide"),
            ("POST", f"/api/social/comments/{c1['id']}/hide"),
        ):
            assert _req(client, method, path).status_code == 404, path


# -- ritmo, CSRF y puertas ----------------------------------------------------


def test_comment_rate_limit_and_new_writes_csrf(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    clock = [T0]
    _profile(cfg, ALICE, "Alice")
    _profile(cfg, BOB, "Bob")
    with central_client(cfg, principal(steam64=ALICE), clock=lambda: clock[0]) as client:
        post_id = _create_post(client, body="post").json()["id"]
    with central_client(cfg, principal(steam64=BOB), clock=lambda: clock[0]) as client:
        comment_id = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "uno"},
        ).json()["id"]
        for index in range(59):
            response = _req(
                client,
                "POST",
                f"/api/social/posts/{post_id}/comments",
                {"body": f"comentario {index}"},
            )
            assert response.status_code == 201, response.text
        limited = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "uno más"},
        )
        assert limited.status_code == 429
        assert (
            limited.json()["detail"]
            == "demasiados comentarios (máximo 60 por hora)"
        )
        clock[0] = T0 + 3601
        allowed = _req(
            client,
            "POST",
            f"/api/social/posts/{post_id}/comments",
            {"body": "tras la hora"},
        )
        assert allowed.status_code == 201, allowed.text

    # CSRF en todas las escrituras nuevas.
    with central_client(
        cfg, principal(owner=True, steam64=OWNER), clock=lambda: clock[0]
    ) as client:
        checks = [
            ("POST", f"/api/social/posts/{post_id}/comments", {"body": "x"}),
            ("DELETE", f"/api/social/comments/{comment_id}", {}),
            ("POST", f"/api/social/comments/{comment_id}/hide", {}),
            ("POST", f"/api/social/comments/{comment_id}/unhide", {}),
            ("POST", f"/api/social/posts/{post_id}/repost", {}),
            ("DELETE", f"/api/social/posts/{post_id}/repost", {}),
            ("POST", "/api/social/alerts/read", {"all": True}),
            ("POST", "/api/social/alerts/read", {"ids": [1]}),
        ]
        for method, path, payload in checks:
            response = _req(client, method, path, payload, csrf=False)
            assert response.status_code == 403, (method, path, response.text)
            assert "CSRF" in response.json()["detail"]


# -- migración ----------------------------------------------------------------


PHASE1_SCHEMA = """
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
CREATE TABLE IF NOT EXISTS social_post_media (
    post_id  INTEGER NOT NULL,
    media_id INTEGER NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (post_id, media_id)
);
CREATE TABLE IF NOT EXISTS social_likes (
    post_id    INTEGER NOT NULL,
    steam64    TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (post_id, steam64)
);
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


def test_phase1_database_migrates_without_losing_data_and_init_twice(
    tmp_path: Path,
) -> None:
    cfg = make_central_config(tmp_path)
    audit.init_db(cfg.db_path)
    conn = audit.connect(cfg.db_path)
    try:
        conn.executescript(PHASE1_SCHEMA)
        conn.execute(
            "INSERT INTO social_profiles (steam64, handle, display_name, bio, created_at) "
            "VALUES ('u1', 'alice', 'Alice', 'bio vieja', 100)"
        )
        conn.execute(
            "INSERT INTO social_profiles (steam64, handle, display_name, bio, created_at) "
            "VALUES ('u2', 'bob', 'Bob', '', 100)"
        )
        cursor = conn.execute(
            "INSERT INTO social_posts (author, body, created_at, like_count, comment_count) "
            "VALUES ('u1', 'post de la fase 1', 100, 3, 0)"
        )
        old_post_id = int(cursor.lastrowid or 0)
        conn.execute(
            "INSERT INTO social_reports (post_id, reporter, reason, created_at) "
            "VALUES (?, 'u2', 'spam viejo', 150)",
            (old_post_id,),
        )
        conn.commit()
    finally:
        conn.close()

    # Abrir con el código de la fase 2 migra columnas, tablas e índice.
    store = SocialStore(cfg.db_path)
    conn = audit.connect(cfg.db_path)
    try:
        post_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(social_posts)")
        }
        assert {"mentions", "quote_count"} <= post_columns
        report_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(social_reports)")
        }
        assert "comment_id" in report_columns
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {
            "social_comments",
            "social_reposts",
            "social_hashtags",
            "social_alerts",
        } <= tables
        index_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' "
            "AND name = 'idx_social_reports_open'"
        ).fetchone()["sql"]
        assert "comment_id" in index_sql
    finally:
        conn.close()

    # No se ha perdido nada: el post viejo y la denuncia vieja siguen ahí.
    old_post = store.get_post(old_post_id, ("u1", False))
    assert old_post is not None
    assert old_post["body"] == "post de la fase 1"
    assert old_post["like_count"] == 3
    assert old_post["quote_count"] == 0
    assert old_post["comment_count"] == 0
    assert old_post["repost_count"] == 0
    assert old_post["mentions"] == []
    assert old_post["hashtags"] == []
    assert old_post["quote"] is None
    reports = store.list_reports("open")
    assert len(reports) == 1
    assert reports[0]["post_id"] == old_post_id
    assert reports[0]["reason"] == "spam viejo"
    assert reports[0]["kind"] == "post"
    assert reports[0]["comment"] is None

    # El índice nuevo separa denuncia de post y de comentario.
    raised = False
    try:
        store.create_report(old_post_id, "u2", "otra")
    except ReportExists:
        raised = True
    assert raised
    comment = store.create_comment(old_post_id, "u2", body="de bob", at=T0)
    assert comment is not None
    comment_report = store.create_report(
        old_post_id, "u2", "comentario", comment_id=comment["id"]
    )
    assert comment_report["kind"] == "comment"
    assert comment_report["comment"]["id"] == comment["id"]
    raised = False
    try:
        store.create_report(old_post_id, "u2", "dup", comment_id=comment["id"])
    except ReportExists:
        raised = True
    assert raised

    # Abrir dos veces no falla y sigue sin perder datos.
    SocialStore(cfg.db_path)
    SocialStore(cfg.db_path)
    assert store.get_post(old_post_id, ("u1", False))["body"] == "post de la fase 1"

    # La API de la fase 2 lee la base migrada.
    with central_client(cfg, principal(steam64="u1"), clock=lambda: T0) as client:
        feed = client.get("/api/social/feed", params={"tab": "recent"})
        assert feed.status_code == 200, feed.text
        posts = feed.json()["posts"]
        assert [item["id"] for item in posts] == [old_post_id]
        assert posts[0]["comment_count"] == 1
        assert posts[0]["quote_count"] == 0
        comments = client.get(f"/api/social/posts/{old_post_id}/comments")
        assert comments.status_code == 200, comments.text
        assert comments.json()["comments"][0]["body"] == "de bob"
        me = client.get("/api/social/me")
        assert me.status_code == 200
        assert me.json()["handle"] == "alice"
        assert me.json()["bio"] == "bio vieja"
