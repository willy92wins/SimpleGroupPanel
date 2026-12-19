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
            assert response.headers["cache-control"] == "no-store"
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
    assert 'if (name === "social") return !!server;' in APP
    assert 'id !== "social" &&' in APP  # El agrupador del central respeta «Cuenta».
    assert 'if (name === "social") return window.Social?.load(force);' in APP
    assert 'if (name !== "social") window.Social?.stop();' in APP
    assert 'id="tab-social" class="view" role="tabpanel" aria-labelledby="nav-social" hidden' in HTML
    assert '<script src="/static/social.js" defer></script>' in HTML
    assert HTML.index("/static/app.js") < HTML.index("/static/social.js")
    assert '<link rel="stylesheet" href="/static/social.css">' in HTML


def test_social_uses_panel_requests_and_both_feeds():
    for path in ("feed", "posts", "profiles/", "follow/", "reports", "me", "mute/"):
        assert f'"/api/social/{path}' in SOCIAL
    for action in ("/like", "/hide", "/unhide", "/resolve"):
        assert f'"{action}"' in SOCIAL
    assert 'data-feed="following"' in HTML and 'data-feed="recent"' in HTML
    assert "next_cursor" in SOCIAL and "encodeURIComponent(cursor)" in SOCIAL
    assert "request(" in SOCIAL and "fetch(" not in SOCIAL
    assert "window.Social?.validReceipt(path, method, payload)" in APP
    assert "can_participate" in SOCIAL and "participate_reason" in SOCIAL
    assert "Vas demasiado rápido" in SOCIAL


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
    assert "await request(path)" in view and "viewPhotos(fullPost.media, 0, button)" in view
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
    assert 'perm !== "social.moderate"' in APP.split("function panelPermissions()", 1)[1].split("}", 1)[0]
    assert 'has("social.moderate")' in SOCIAL
    assert "post.can_moderate" in SOCIAL and "post.can_delete" in SOCIAL
    assert '"/api/social/reports?state=open"' in SOCIAL
    assert 'data-queue="resolved"' in HTML
    assert 'name="resolution" maxlength="300" required' in SOCIAL


def test_social_audit_matches_central_actions_and_own_posts_cannot_be_reported():
    routes = (STATIC.parent / "central" / "social_routes.py").read_text(encoding="utf-8")
    recorded = set(re.findall(r'_audit\(\s*request,\s*principal,\s*"(social_\w+)"', routes))
    actions = APP.split("Object.assign(auditActions, {", 1)[1].split("});", 1)[0]
    named = set(re.findall(r'\b(social_\w+): "[^"]+"', actions))
    assert len(recorded) == 9 and named == recorded
    options = APP.split('put($("#audit-action-list")', 1)[1].split(".map(", 1)[0]
    assert re.search(r'server \? [^:]+:\s*[^:]+!key\.startsWith\("social_"\)', options)
    card = SOCIAL.split("function postCard(", 1)[1].split("function profileCard(", 1)[0]
    assert card.count('data-action="report"') == 1
    assert '!mine(author) ? `<button data-action="report"' in card


def test_social_escapes_text_in_cards_and_forms():
    assert "innerHTML" not in SOCIAL and "insertAdjacentHTML" not in SOCIAL
    for field in ("post.body", "author.display_name", "person.display_name", "person.bio",
                  "me.display_name", "me.bio", "report.reason", "report.resolution", "photo.alt"):
        assert f"esc({field})" in SOCIAL
    assert not re.search(r"\$\{\s*\w+\.(body|display_name|bio|reason|resolution|alt)\s*\}", SOCIAL)
    assert "white-space: pre-wrap" in (STATIC / "social.css").read_text(encoding="utf-8")
