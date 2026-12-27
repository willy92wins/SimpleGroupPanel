"""Contrato de la vista Nexo y entrega de sus dos estáticos privados."""

import re
from pathlib import Path

from fastapi.testclient import TestClient

from sgpanel.app import create_app

from .conftest import logged_client, make_config

STATIC = Path(__file__).resolve().parents[1] / "sgpanel" / "static"
APP = (STATIC / "app.js").read_text(encoding="utf-8")
SOCIAL = (STATIC / "social.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")


def test_social_files_require_a_session(tmp_path: Path):
    cfg = make_config(tmp_path)
    files = {"social.js": "application/javascript", "social.css": "text/css"}
    with logged_client(cfg) as client:
        for name, mime in files.items():
            response = client.get(f"/static/{name}", follow_redirects=False)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith(mime)
            assert response.headers["cache-control"] == "private, no-cache"
            assert response.content == (STATIC / name).read_bytes()
    with TestClient(create_app(cfg), base_url="https://testserver") as client:
        for name in files:
            response = client.get(f"/static/{name}", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"] == "/login"


def test_social_follows_self_in_cuenta_on_central_only():
    lines = [line.strip() for line in APP.splitlines()]
    self_index = lines.index('["self", "Mi personaje", "user", "", "Cuenta"],')
    assert re.fullmatch(r'\["social", "Nexo", "[a-z]+", "", "Cuenta"\],', lines[self_index + 1])
    assert 'if (name === "social") return !!serverId;' in APP
    assert 'id !== "social" &&' in APP  # El agrupador del central respeta «Cuenta».
    assert 'if (name === "social") return window.Social?.load(force);' in APP
    assert 'if (name !== "social") window.Social?.stop();' in APP
    assert 'id="tab-social" class="view" role="tabpanel" aria-labelledby="nav-social" hidden' in HTML
    assert '<script src="/static/social.js" defer></script>' in HTML
    assert HTML.index("/static/app.js") < HTML.index("/static/social.js")
    assert '<link rel="stylesheet" href="/static/social.css">' in HTML


def test_social_uses_panel_requests_and_three_feeds():
    for path in ("feed", "posts", "profiles/", "follow/", "reports", "me", "mute/"):
        assert f'"/api/social/{path}' in SOCIAL
    for action in ("/like", "/hide", "/unhide", "/resolve"):
        assert f'"{action}"' in SOCIAL
    tabs = re.findall(r'data-feed="(\w+)" aria-pressed="(\w+)">([^<]+)', HTML)
    assert tabs == [("foryou", "true", "Para ti"), ("following", "false", "Siguiendo"), ("recent", "false", "Recientes")]
    links = SOCIAL.split("function readLink()", 1)[1].split("function marks(", 1)[0]
    assert 'feed = ["following", "recent"].includes(tab) ? tab : "foryou"' in links
    assert '"/api/social/feed?tab=" + (nextFeed || feed)' in SOCIAL and "batch.next_cursor" in SOCIAL
    assert "MAX_PAGES_WITHOUT_NEW = 5" in SOCIAL and "seen.has(row.id)" in SOCIAL
    assert "encodeURIComponent(after" in SOCIAL and "publishedHere.add(post.id)" in SOCIAL
    assert "post.pinned" in SOCIAL and "Fijado" in SOCIAL
    assert "request(" in SOCIAL and "fetch(" not in SOCIAL
    assert "window.Social?.validReceipt(path, method, payload, body)" in APP
    assert "can_participate" in SOCIAL and "participate_reason" in SOCIAL
    assert "Vas demasiado rápido" in SOCIAL


def test_social_official_account_and_author_marks():
    assert 'sessionStorage.setItem("nexo-account"' in SOCIAL and "localStorage" not in SOCIAL
    assert 'id="social-accounts" role="group"' in HTML and 'id="social-official-banner" role="status"' in HTML
    assert 'account.can_act_as_official ? account.official : null' in SOCIAL
    assert "official: account.acting_as_official === true" in SOCIAL
    assert "as=nexo" in SOCIAL and "error.status === 403" in SOCIAL and "losePermission()" in SOCIAL
    assert 'error.receipt?.detail === "no puedes usar la cuenta oficial"' in SOCIAL
    assert "officialDenied(error)" in SOCIAL and "if (code === 403) losePermission()" not in SOCIAL
    assert "actorPath(path, official)" in SOCIAL and "actorPath(url, official)" in SOCIAL
    assert 'person.official === true ? "/static/favicon.svg"' in SOCIAL
    assert "author.official === true" in SOCIAL and ">Oficial</span>" in SOCIAL
    assert "author.admin === true" in SOCIAL and ">Admin</span>" in SOCIAL
    for author in ("author", "sharer", "person", "actor", "parent.author"):
        assert f"marks({author})" in SOCIAL
    for verb in ("Publicar", "Comentar", "Citar"):
        assert f'"{verb} como Nexo"' in SOCIAL
    assert 'name="handle" readonly' in SOCIAL
    assert 'aria-describedby="social-handle-note"' in SOCIAL and "(@nexo) no se puede cambiar" in SOCIAL


def test_social_photos_are_reduced_before_upload():
    assert 'type="file" accept="image/*" multiple' in HTML
    assert 'maxlength="2000"' in HTML
    assert "const MAX_PHOTOS = 6;" in SOCIAL
    assert "MAX_PHOTOS - photos.length" in SOCIAL and "selection.slice(0, room)" in SOCIAL
    assert "ondrop" in SOCIAL and "onpaste" in SOCIAL
    assert 'imageOrientation: "from-image"' in SOCIAL
    assert "reducePhoto(file, 2048, 4)" in SOCIAL
    assert "reducePhoto(input.files[0], 512, 2)" in SOCIAL
    assert "drawImage(" in SOCIAL and "canvas.toBlob(resolve, type, quality)" in SOCIAL
    assert 'reader.result.split(",")[1]' in SOCIAL
    assert "alt.maxLength = 300" in SOCIAL and "Texto alternativo" in SOCIAL
    assert 'loading="lazy" alt="${esc(photo.alt)}"' in SOCIAL


def test_social_falls_back_to_jpeg_with_the_same_quality_and_size_limit():
    reduce = SOCIAL.split("async function reducePhoto(", 1)[1].split("function updateComposer(", 1)[0]
    assert 'let type = "image/webp"' in reduce
    loop = reduce.split("for (const quality of [0.85, 0.75, 0.65, 0.55, 0.45])", 1)[1]
    assert 'blob?.type !== "image/webp"' in loop
    webp, jpeg = loop.split('type = "image/jpeg"', 1)
    assert "await encode(type, quality)" in webp
    assert jpeg.index("await encode(type, quality)") < jpeg.index("blob?.type !== type")
    assert jpeg.index("blob.size > maxMiB * 1024 * 1024") < jpeg.index("reader.readAsDataURL(blob)")


def test_social_reports_fetch_the_post_for_the_viewer_unless_deleted():
    card = SOCIAL.split("function reportCard(", 1)[1].split('queue === "open"', 1)[0]
    assert 'post.deleted ? "" : \'<button class="button" data-action="view">Ver publicación' in card
    action = SOCIAL.split("function postAction(", 1)[1].split('action === "edit"', 1)[0]
    assert 'const path = "/api/social/posts/" + post.id' in action
    view = action.split('action === "view"', 1)[1]
    assert 'await actorRequest(path, undefined, "GET", false)' in view
    assert "viewPhotos(fullPost.media, 0, button, false)" in view
    assert "fullPost.media.length" in view and "no tiene fotos" in view


def test_social_optimistic_like_invalidates_the_list_cache_on_every_paint():
    assert "if (node.renderedHTML === html) return" in APP
    like = SOCIAL.split("async function like(", 1)[1].split("function updatePost(", 1)[0]
    paint = like.split("const paint =", 1)[1].split("};", 1)[0]
    assert "list.renderedHTML = null" in paint and 'button.setAttribute("aria-pressed"' in paint
    assert "paint(!liked," in like and "paint(liked, count)" in like


def test_social_resumes_initial_load_when_the_tab_becomes_visible():
    handler = SOCIAL.split('document.addEventListener("visibilitychange"', 1)[1].split("});", 1)[0]
    assert re.search(r"if \(!document\.hidden && active && !loaded[^)]*\) load\(true\)", handler)


def test_social_participation_reason_is_visible_outside_the_feed():
    assert HTML.count('id="social-reason"') == 1
    assert HTML.index('id="social-back"') < HTML.index('id="social-reason"') < HTML.index('id="social-feed"')
    assert "reason.hidden = me.can_participate || !!queue" in SOCIAL
    assert "reason.textContent = me.participate_reason" in SOCIAL


def test_social_moderation_is_named_and_restricted():
    assert '"social.moderate": "Moderar la red social"' in APP
    assert '!perm.startsWith("social.")' in APP.split("function panelPermissions()", 1)[1].split("}", 1)[0]
    assert 'has("social.moderate")' in SOCIAL
    menu = SOCIAL.split("function optionsMenu(", 1)[1].split("function postCard(", 1)[0]
    assert "item.can_moderate && moderate()" in menu and "item.can_delete" in menu
    assert 'if (!options) return ""' in menu
    assert "optionsMenu(post)" in SOCIAL and "optionsMenu(comment, true)" in SOCIAL
    assert '"/api/social/reports?state=open"' in SOCIAL
    assert 'data-queue="resolved"' in HTML
    assert 'name="resolution" maxlength="300" required' in SOCIAL


def test_social_manual_permissions_are_named_and_excluded_from_templates():
    names = APP.split("const permissionNames = {", 1)[1].split("};", 1)[0]
    assert '"social.official": "Usar la cuenta oficial Nexo"' in names
    assert '"social.badge": "Llevar la etiqueta Admin"' in names
    templates = APP.split("const roleTemplates = {", 1)[1].split("};", 1)[0]
    moderator, admin = templates.split("get Admin()", 1)
    assert "social.official" not in moderator and "social.badge" not in moderator
    assert '!["perms.grant", "social.official", "social.badge"].includes(perm)' in admin


def test_social_phase_two_routes_and_receipts():
    for path in ("tags/", "alerts", "alerts/count", "alerts/read", "handles?q=", "comments/"):
        assert f'"/api/social/{path}"' in SOCIAL
    for action in ("/comments", "/repost"):
        assert f'"{action}"' in SOCIAL
    for field in ("quote_of", "comment_id", "reposted_by_me", "comment_count", "quote_count"):
        assert field in SOCIAL
    for param in ("post", "tag", "alerts"):
        assert f'params.set("{param}"' in SOCIAL and f'params.get("{param}")' in SOCIAL
    receipts = SOCIAL.split("function validReceipt(", 1)[1].split("async function write(", 1)[0]
    for field in ("id", "post_id", "comment_id", "body", "unread", "reposted", "repost_count"):
        assert f"data.{field}" in receipts
    assert 'maxlength="1000"' in HTML
    assert "setupComposer(form, post)" in SOCIAL and "setupComposer(compose)" in SOCIAL
    assert "setupMentionOptions(" in SOCIAL and "setupHandles(commentBody," in SOCIAL


def test_social_alerts_share_the_header_without_requiring_tasks():
    assert 'if (allowedView("social")) window.Social?.startAlerts()' in APP
    assert "unreadCounts.tasks + unreadCounts.social" in APP
    assert 'updateHeaderCount("tasks", unread)' in APP
    assert 'updateHeaderCount("social", unread)' in SOCIAL
    assert "setInterval(checkAlerts, TASK_POLL_MS)" in SOCIAL
    assert 'if (!allowedView("social") || document.hidden' in SOCIAL
    assert "Avisos sin leer" in HTML and 'id="social-mentions-list"' in HTML and 'id="task-mentions-list"' in HTML
    assert "#nav-social-count" in SOCIAL and "#social-unread" in SOCIAL


def test_social_audit_matches_central_actions_and_own_posts_cannot_be_reported():
    routes = (STATIC.parent / "central" / "social_routes.py").read_text(encoding="utf-8")
    recorded = set(re.findall(r'_audit\(\s*request,\s*principal,\s*"(social_\w+)"', routes))
    actions = APP.split("Object.assign(auditActions, {", 1)[1].split("});", 1)[0]
    named = set(re.findall(r'\b(social_\w+): "[^"]+"', actions))
    assert len(recorded) == 22 and named == recorded
    for key, label in (("comment_delete", "Borrar comentario"), ("comment_hide", "Ocultar comentario"),
                       ("comment_unhide", "Mostrar comentario"), ("report", "Denunciar"),
                       ("like", "Dar me gusta"), ("unlike", "Quitar me gusta"),
                       ("repost", "Compartir"), ("unrepost", "Dejar de compartir"),
                       ("follow", "Seguir"), ("unfollow", "Dejar de seguir"),
                       ("comment_create", "Comentar"), ("profile_update", "Editar perfil"),
                       ("alerts_read", "Marcar avisos leídos"), ("mention_profile", "Preparar perfil para mención")):
        assert f'social_{key}: "{label}"' in actions
    audit = APP.split("function renderAudit(", 1)[1].split("function ", 1)[0]
    assert "officialAuditActions.has(e.action)" in audit and "as=nexo" in audit and '" como Nexo"' in audit
    official = APP.split("const officialAuditActions = new Set([", 1)[1].split("]);", 1)[0]
    assert set(re.findall(r'"(social_\w+)"', official)) == recorded - {
        "social_post_hide", "social_post_unhide", "social_comment_hide", "social_comment_unhide",
        "social_report", "social_report_resolve", "social_mute", "social_unmute",
    }
    options = APP.split('put($("#audit-action-list")', 1)[1].split(".map(", 1)[0]
    assert re.search(r'server \? [^:]+:\s*[^:]+!key\.startsWith\("social_"\)', options)
    menu = SOCIAL.split("function optionsMenu(", 1)[1].split("function postCard(", 1)[0]
    assert menu.count("reportOption(author)") == 1
    option = SOCIAL.split("function reportOption(", 1)[1].split("function authorLink(", 1)[0]
    assert 'if (mine(author) || author.steam64 === personal.steam64) return ""' in option
    assert 'data-action="report" ${participantAttrs(personal)}' in option


def test_social_escapes_text_in_cards_and_forms():
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", SOCIAL)
    linked = SOCIAL.split("function linkedText(", 1)[1].split("function photosHtml(", 1)[0]
    assert "esc(body.slice(start, match.index))" in linked and "esc(body.slice(start))" in linked
    assert "esc(word)" in linked and "esc(value)" in linked and "esc(label)" in linked
    assert "handles.get(written.toLowerCase())" in linked and "m.current_handle" in linked
    assert r"tags && hashtag && /\p{L}/u" in linked
    assert "linkedText(post, true)" in SOCIAL and "linkedText(comment)" in SOCIAL and "webLinks(quote.body)" in SOCIAL
    for field in ("post.body", "author.display_name", "person.display_name", "person.bio",
                  "me.display_name", "me.bio", "report.reason", "report.resolution", "photo.alt"):
        assert f"esc({field})" in SOCIAL
    assert not re.search(r"\$\{\s*\w+\.(body|display_name|bio|reason|resolution|alt)\s*\}", SOCIAL)
    assert "white-space: pre-wrap" in (STATIC / "social.css").read_text(encoding="utf-8")


def test_social_and_chat_share_external_links_and_lazy_players():
    links = APP.split("function webAnchor(", 1)[1].split("function botText(", 1)[0]
    assert 'href="${esc(url.href)}" title="${esc(label)}"' in links
    assert 'target="_blank" rel="noopener noreferrer nofollow ugc">${esc(label)}</a>' in links
    assert 'new URL(label)' in links and 'url.protocol !== "http:" && url.protocol !== "https:"' in links
    assert "webLinks(body," in SOCIAL and "webLinks(text," in APP.split("function chatText(", 1)[1]
    quote = SOCIAL.split("function quoteCard(", 1)[1].split("function optionsMenu(", 1)[0]
    assert "webLinks(quote.body)" in quote and "videoCards" not in quote and "linkedText" not in quote
    cards, click = links.split('document.addEventListener("click"', 1)
    assert "<iframe" not in cards and '<button type="button" data-video="${esc(video.href)}"' in cards
    assert 'loading="lazy" alt=""' in cards and "https://i.ytimg.com/vi/" in cards
    assert "https://www.youtube-nocookie.com/embed/" in cards
    assert '"&parent=" + encodeURIComponent(location.hostname)' in cards
    assert 'location.protocol !== "https:"' in click and ".width < 400" in click
    assert 'referrerpolicy="strict-origin-when-cross-origin"' in click
    assert '<iframe src="${esc(playerUrl(video))}" title="${esc(video.title)}"' in click
    assert 'allow="autoplay; encrypted-media; picture-in-picture; fullscreen"' in click
    assert "allowfullscreen" not in click.lower()
    for title in ("Vídeo de YouTube", "Clip de Twitch", "Vídeo de Twitch"):
        assert f'title: "{title}"' in cards
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|\s(?:onclick|style)=", links)


def test_social_mentions_create_a_profile_as_the_selected_actor():
    setup = SOCIAL.split("function setupHandles(", 1)[1].split("const composerTemplate", 1)[0]
    assert "person.has_profile === false" in setup and "esc(person.matched_name)" in setup
    assert "Aún no ha entrado en Nexo" in setup
    assert 'await actorRequest("/api/social/mention-profiles", { steam64: person.steam64 }, "POST")' in setup
    assert "showError(error)" in setup and "return profile.handle" in setup
    receipt = SOCIAL.split('route === "mention-profiles"', 1)[1].split("\n    }", 1)[0]
    assert 'method === "POST"' in receipt and "data.profile?.has_profile === true" in receipt
    assert "data.profile.steam64 === sent?.steam64" in receipt and "data.profile.handle" in receipt
