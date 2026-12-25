"""Vista «Chatty»: estáticos, pestaña y enganches (lane front, PLAN-FINAL §4.E).

Lo que aquí se congela es la frontera del front, no el back: los dos ficheros
nuevos se sirven con sesión (como `app.js`/`app.css`), la pestaña existe en
`index.html` y cuelga justo de Chat en `app.js`, y `chatty.js` pinta todo lo que
viene del servidor escapado.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from sgpanel.app import create_app

from .conftest import logged_client, make_config

STATIC = Path(__file__).resolve().parents[1] / "sgpanel" / "static"


def test_chatty_static_files_need_a_session(tmp_path: Path):
    """Sin sesión, un redirect a /login (como el resto de estáticos); con sesión, 200."""
    cfg = make_config(tmp_path)
    with logged_client(cfg) as client:
        for name, media in (("chatty.js", "application/javascript"), ("chatty.css", "text/css")):
            response = client.get(f"/static/{name}")
            assert response.status_code == 200, response.text
            assert response.headers["content-type"].startswith(media)
            assert response.content
            assert response.headers["cache-control"] == "private, no-cache"
    # Y sin la cookie de sesión no se sirve nada.
    with TestClient(create_app(cfg), base_url="https://testserver") as client:
        for name in ("chatty.js", "chatty.css"):
            response = client.get(f"/static/{name}", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"] == "/login"


def test_index_has_the_chatty_view_and_loads_it(tmp_path: Path):
    with logged_client(make_config(tmp_path)) as client:
        html = client.get("/").text
    assert 'id="tab-chatty"' in html
    assert 'aria-labelledby="nav-chatty"' in html
    assert "/static/chatty.js" in html
    assert "/static/chatty.css" in html
    # Los identificadores que usa chatty.js existen en la plantilla.
    for element in (
        "chatty-channels",
        "chatty-channel-form",
        "chatty-accounts-card",
        "chatty-present-body",
        "chatty-feed-body",
        "chatty-feed-more",
        "chatty-matches-kind",
        "chatty-matches-body",
        "chatty-download-csv",
        "chatty-device-code",
    ):
        assert f'id="{element}"' in html, f"falta #{element} en index.html"
    # El aviso fijo de aproximación (PLAN-BASE §2) está en el HTML, no lo pinta el JS.
    assert "no aparece. Una coincidencia de nick no prueba nada" in html


def test_the_match_history_is_the_second_block():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    view = html.split('id="tab-chatty"', 1)[1].split("</section>", 1)[0]
    assert re.findall(r'<article[^>]* aria-labelledby="chatty-([a-z]+)-title"', view) == [
        "channels",
        "matches",
        "accounts",
        "present",
        "feed",
    ]


def test_app_js_registers_chatty_right_after_chat():
    source = (STATIC / "app.js").read_text(encoding="utf-8")
    lines = source.splitlines()
    chat = next(index for index, line in enumerate(lines) if line.strip().startswith('["chat", "Chat",'))
    entry = lines[chat + 1].strip()
    assert re.fullmatch(r'\["chatty", "Chatty", "[a-z]+", "chatty\.view", "Administración"\],', entry), entry
    assert 'chatty: "t"' in source
    assert 'if (name === "chatty") return window.Chatty?.load(force);' in source
    assert 'if (name !== "chatty") window.Chatty?.stop();' in source
    assert 'stream_sniping_suspect: "Stream sniping (mismo servidor)"' in source
    assert 'stream_sniping_possible: "Posible stream sniping (silenciosa)"' in source


def test_chatty_js_escapes_what_the_server_sends():
    """Comprobación razonable por grep: sin `innerHTML` y sin interpolaciones crudas."""
    source = (STATIC / "chatty.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source, "chatty.js debe pintar con put()/textContent"
    # Ningún dato del servidor se interpola sin escapar. Se congelan los campos
    # que llegan de /api/chatty/*: logins, nombres, textos y errores.
    raw = [
        "${c.login}", "${channel.login}", "${viewer.login}", "${v.login}",
        "${account.login}", "${match.player_name}", "${match.viewer_login}",
        "${entry.text}", "${event.text}", "${user.name}", "${error}",
        "${status.error}", "${match.server_id}",
    ]
    for pattern in raw:
        assert pattern not in source, f"interpolación sin esc(): {pattern}"
    assert source.count("esc(") >= 25
    assert "put(" in source and "textContent" in source
    # El token CSRF se manda con el mismo helper que el resto de app.js.
    assert 'options.headers["X-CSRF-Token"] = csrfToken();' in source


def test_chatty_js_conecta_por_capabilities_y_sondea_con_post():
    """El botón de conectar depende de `capabilities.accounts`, no del HTTP 200."""
    source = (STATIC / "chatty.js").read_text(encoding="utf-8")
    assert "function accountsAvailable()" in source
    assert "state.capabilities.accounts === true" in source
    assert "missingEnvText()" in source
    assert "Array.isArray(data?.missing_env) ? data.missing_env : []" in source
    # El sondeo del device flow es POST (canjea y persiste: va con CSRF).
    assert 'encodeURIComponent(flow.id), "POST"' in source


def test_chatty_js_invalida_la_carga_anterior_al_cambiar_el_filtro():
    """Filas, cursor y descarga salen de la misma búsqueda (contador propio)."""
    source = (STATIC / "chatty.js").read_text(encoding="utf-8")
    assert "feedSeq: 0" in source
    assert "const seq = ++state.feedSeq;" in source
    assert "if (seq !== state.feedSeq) return;" in source
    assert "syncDownloads(page.query);" in source
    # Ya no queda ninguna llamada al feed con el contador global.
    assert "loadFeed(-1" not in source
    assert "loadFeed(seq" not in source


def test_chatty_js_parses_with_node():
    node = shutil.which("node")
    if not node:
        import pytest

        pytest.skip("node no está instalado: no se puede comprobar la sintaxis")
    result = subprocess.run(
        [node, "--check", str(STATIC / "chatty.js")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr or result.stdout
