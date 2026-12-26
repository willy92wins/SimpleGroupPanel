"""Búsqueda en el chat: permiso, texto, orden, canales, excerpt y marks.

Todo se prueba por `GET /api/chat/search` con el `Principal` de test de
`tests/central_helpers.py`; solo se llama a `_excerpt` de forma indirecta.
Los nombres, textos y cuentas son inventados.
"""

from __future__ import annotations

import random
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

from sgpanel import audit
from sgpanel.central.chat import BOT_CHANNEL, BOT_ID, BOT_NAME, DEFAULT_CHANNEL

from .central_helpers import (
    OTHER,
    OWNER,
    PLAYER,
    T0,
    central_client,
    make_central_config,
    principal,
)


def _enable_nexobot(tmp_path: Path):
    """Config central con NexoBot encendido (el bot solo necesita existir)."""
    return make_central_config(
        tmp_path,
        central={
            "nexobot": {
                "enabled": True,
                "url": "http://127.0.0.1:9/v1/chat/completions",
                "model": "modelo-prueba",
            }
        },
    )


def _add(client, text: str, *, name: str = "Ana", author: str = OWNER, bot: bool = False,
         channel: str = DEFAULT_CHANNEL, at: float = T0) -> dict[str, Any]:
    return client.app.state.central.chat.add(
        author=author, author_name=name, text=text, bot=bot, channel=channel, at=at
    )


def _search(client, q: str, **params: Any):
    return client.get("/api/chat/search", params={"q": q, **params})


def _results(client, q: str, **params: Any) -> dict[str, Any]:
    response = _search(client, q, **params)
    assert response.status_code == 200, response.text
    return response.json()


def _ids(client, q: str, **params: Any) -> list[int]:
    return [item["id"] for item in _results(client, q, **params)["results"]]


def _fold(text: str) -> str:
    """Sin tildes ni mayúsculas, letra a letra: la versión lenta del contrato B3."""
    plain = unicodedata.normalize("NFKD", text)
    return "".join(char for char in plain if not unicodedata.combining(char)).casefold()


def _slow_scan(messages: list[dict[str, Any]], words: list[str]) -> list[int]:
    """Búsqueda simple y lenta: todas las palabras en el texto o en el nombre, de nuevo a viejo."""
    hits = []
    for message in sorted(messages, key=lambda item: item["id"], reverse=True):
        name = _fold(message["author_name"])
        text = _fold(message["text"])
        if all(word in text or word in name for word in words):
            hits.append(message["id"])
    return hits


def _slow_marks(excerpt: str, words: list[str]) -> list[list[int]]:
    """Todas las apariciones de cada palabra en el excerpt, fundidas en tramos [desde, hasta)."""
    folded = "".join(_fold(char) for char in excerpt)
    assert len(folded) == len(excerpt), "el vocabulario del test pliega letra a letra"
    covered = [False] * len(excerpt)
    for word in words:
        at = folded.find(word)
        while at >= 0:
            for index in range(at, at + len(word)):
                covered[index] = True
            at = folded.find(word, at + 1)
    runs: list[list[int]] = []
    for index, hit in enumerate(covered):
        if not hit:
            continue
        if runs and runs[-1][1] == index:
            runs[-1][1] = index + 1
        else:
            runs.append([index, index + 1])
    return runs


def _check_random_result(item: dict[str, Any], row: dict[str, Any], words: list[str]) -> None:
    """Comprueba excerpt y marks de un resultado contra la versión lenta del contrato."""
    raw = row["text"]
    line = " ".join((raw.replace("**", "") if row["bot"] else raw).split())
    excerpt = item["excerpt"]
    assert excerpt == line, (excerpt, line)
    folded = "".join(_fold(char) for char in excerpt)
    assert len(folded) == len(excerpt)
    marks = item["marks"]
    assert marks == _slow_marks(excerpt, words), (excerpt, words, marks)
    assert all(marks[index][1] <= marks[index + 1][0] for index in range(len(marks) - 1)), marks
    for start, stop in marks:
        assert 0 <= start < stop <= len(excerpt)
        piece = folded[start:stop]
        assert any(word in piece for word in words), (piece, words)
    # Lo que queda fuera de los tramos no contiene ninguna de las palabras.
    for word in words:
        at = folded.find(word)
        while at >= 0:
            assert any(start <= at and at + len(word) <= stop for start, stop in marks), (word, at, marks)
            at = folded.find(word, at + 1)


def _long_text(index: int) -> str:
    """2000 letras: 250 trozos de «relleno » con «aguja» en el hueco `index`."""
    chunks = ["relleno "] * 250
    chunks[index] = "aguja   "  # mismas 8 letras; los espacios de más se juntan en la línea
    return "".join(chunks)


def _dump_db(db_path: Path) -> list[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


# -- B1: permiso -----------------------------------------------------------


def test_b1_search_needs_chat_use_and_a_session(tmp_path: Path) -> None:
    with central_client(make_central_config(tmp_path / "a"), principal("players.view")) as client:
        assert _search(client, "hola").status_code == 403
        assert _search(client, "olvidé", channel="admins").status_code == 403
    with central_client(make_central_config(tmp_path / "b"), principal("chat.use", steam64=PLAYER)) as client:
        assert _search(client, "hola").status_code == 200
    with central_client(make_central_config(tmp_path / "c"), principal(owner=True)) as client:
        assert _search(client, "hola").status_code == 200
    with central_client(make_central_config(tmp_path / "d"), None) as client:
        assert _search(client, "hola").status_code == 401


# -- B2: qué encuentra -----------------------------------------------------


def test_b2_all_words_in_text_or_author_name_in_any_order(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        in_name = _add(client, "hola azul", name="Ana Camión", at=T0 + 1)
        both_text = _add(client, "el camión azul", name="Beto", at=T0 + 2)
        split = _add(client, "nada de azul", name="Camión", at=T0 + 3)
        almost = _add(client, "solo camión", name="Beto", at=T0 + 4)
        name_only = _add(client, "camión", name="Azul", at=T0 + 5)

        expected = [name_only["id"], split["id"], both_text["id"], in_name["id"]]
        assert _ids(client, "camion azul") == expected
        assert _ids(client, "azul camion") == expected
        assert almost["id"] not in expected


def test_b2_a_word_inside_another_word_matches(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        inside = _add(client, "El camionero llega", name="Beto")
        assert _ids(client, "camion") == [inside["id"]]
        assert _ids(client, "camion llega") == [inside["id"]]
        item = _results(client, "camion")["results"][0]
        assert item["excerpt"] == "El camionero llega"
        assert item["marks"] == [[3, 9]]


# -- B3: mayúsculas, tildes y signos --------------------------------------


def test_b3_case_and_accents_work_in_both_directions(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        accented = _add(client, "Camión", name="Uno", at=T0 + 1)
        plain = _add(client, "camion", name="Dos", at=T0 + 2)
        enye = _add(client, "Ñandú", name="Tres", at=T0 + 3)
        enye_plain = _add(client, "nandu", name="Cuatro", at=T0 + 4)
        eszett = _add(client, "Straße", name="Cinco", at=T0 + 5)
        eszett_plain = _add(client, "strasse", name="Seis", at=T0 + 6)
        decomposed = _add(client, "cafe\u0301", name="Siete", at=T0 + 7)
        precomposed = _add(client, "café", name="Ocho", at=T0 + 8)

        camion = [plain["id"], accented["id"]]
        assert _ids(client, "camion") == camion
        assert _ids(client, "CAMIÓN") == camion

        nandu = [enye_plain["id"], enye["id"]]
        assert _ids(client, "nandu") == nandu
        assert _ids(client, "ÑANDÚ") == nandu

        strasse = [eszett_plain["id"], eszett["id"]]
        assert _ids(client, "strasse") == strasse
        assert _ids(client, "STRASSE") == strasse
        assert _ids(client, "straße") == strasse

        cafe = [precomposed["id"], decomposed["id"]]
        assert _ids(client, "cafe") == cafe
        assert _ids(client, "café") == cafe
        assert _ids(client, "cafe\u0301") == cafe


def test_b3_special_letters_and_emoji_before_the_match(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        dotted = _add(client, "İstanbul", name="Uno", at=T0 + 1)
        dotted_plain = _add(client, "istanbul", name="Dos", at=T0 + 2)
        ligature = _add(client, "ﬁn", name="Tres", at=T0 + 3)
        ligature_plain = _add(client, "fin", name="Cuatro", at=T0 + 4)
        emoji = _add(client, "😀 camión", name="Cinco", at=T0 + 5)

        istanbul = [dotted_plain["id"], dotted["id"]]
        assert _ids(client, "istanbul") == istanbul
        assert _ids(client, "İSTANBUL") == istanbul

        fin = [ligature_plain["id"], ligature["id"]]
        assert _ids(client, "fin") == fin
        assert _ids(client, "ﬁn") == fin

        found = _results(client, "camion")["results"]
        assert [item["id"] for item in found] == [emoji["id"]]
        assert found[0]["excerpt"] == "😀 camión"
        # El emoji cuenta una letra: la tilde del original, también.
        assert found[0]["marks"] == [[2, 8]]
        assert found[0]["excerpt"][2:8] == "camión"

        again = _results(client, "istanbul")["results"]
        assert [item["marks"] for item in again] == [[[0, 8]], [[0, 8]]]


def test_b3_signs_and_null_are_searched_as_literal_text(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        percent = _add(client, "50% de descuento", name="Uno", at=T0 + 1)
        underscore = _add(client, "a_b y c_d", name="Dos", at=T0 + 2)
        backslash = _add(client, "c:\\dayz", name="Tres", at=T0 + 3)
        quote = _add(client, "dijo 'hola'", name="Cuatro", at=T0 + 4)
        double = _add(client, 'comillas "dobles"', name="Cinco", at=T0 + 5)
        null = _add(client, "NULL no es nada", name="Seis", at=T0 + 6)
        hour = _add(client, "a las 10:30", name="Siete", at=T0 + 7)
        _add(client, "100 por ciento abc hola dobles nada", name="Ocho", at=T0 + 8)

        assert _ids(client, "%") == [percent["id"]]
        assert _ids(client, "_") == [underscore["id"]]
        assert _ids(client, "'") == [quote["id"]]
        assert _ids(client, '"') == [double["id"]]
        assert _ids(client, "\\") == [backslash["id"]]
        assert _ids(client, "NULL") == [null["id"]]
        assert _ids(client, "10:30") == [hour["id"]]
        assert _ids(client, "c:\\dayz") == [backslash["id"]]


def test_b3_lone_accent_query_is_200_with_no_results(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        _add(client, "café con leche", name="Ana", at=T0 + 1)
        _add(client, "camión azul", name="Beto", at=T0 + 2)
        response = _search(client, "´")
        assert response.status_code == 200
        assert response.json() == {"results": [], "has_more": False}


# -- B4: orden, páginas y límite -------------------------------------------


def test_b4_newest_first_pages_with_before_id_cover_everything_once(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        hitting = []
        for index in range(7):
            _add(client, f"otro {index}", name="Beto", at=T0 + 2 * index)
            hitting.append(_add(client, f"aguja {index}", name="Ana", at=T0 + 2 * index + 1))

        got: list[int] = []
        before: int | None = None
        pages = 0
        while True:
            params: dict[str, Any] = {"limit": 3}
            if before is not None:
                params["before_id"] = before
            data = _results(client, "aguja", **params)
            ids = [item["id"] for item in data["results"]]
            pages += 1
            assert ids and ids == sorted(ids, reverse=True)
            if before is not None:
                assert max(ids) < before
            got.extend(ids)
            assert data["has_more"] is (len(got) < len(hitting))
            before = ids[-1]
            if not data["has_more"]:
                break
        assert pages == 3
        assert got == [item["id"] for item in reversed(hitting)]
        assert len(set(got)) == 7


def test_b4_has_more_is_false_when_the_last_page_is_exact(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        for index in range(6):
            _add(client, f"aguja {index}", at=T0 + index)
        first = _results(client, "aguja", limit=3)
        assert len(first["results"]) == 3 and first["has_more"] is True
        second = _results(client, "aguja", limit=3, before_id=first["results"][-1]["id"])
        assert len(second["results"]) == 3 and second["has_more"] is False


def test_b4_pages_of_one_message_walk_everything(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        ids = []
        for index in range(7):
            ids.append(_add(client, f"aguja {index}", at=T0 + index)["id"])
            _add(client, f"relleno {index}", at=T0 + index + 0.5)
        got: list[int] = []
        before: int | None = None
        while True:
            params: dict[str, Any] = {"limit": 1}
            if before is not None:
                params["before_id"] = before
            data = _results(client, "aguja", **params)
            ids_page = [item["id"] for item in data["results"]]
            assert len(ids_page) == 1
            got.extend(ids_page)
            assert data["has_more"] is (len(got) < len(ids))
            before = ids_page[-1]
            if not data["has_more"]:
                break
        assert got == list(reversed(ids))


def test_b4_limit_is_clipped_between_1_and_100(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        for index in range(105):
            _add(client, f"aguja {index}", at=T0 + index)
        for index in range(5):
            _add(client, f"relleno {index}", at=T0 + 200 + index)

        default = _results(client, "aguja")
        assert len(default["results"]) == 20 and default["has_more"] is True
        assert _ids(client, "aguja", limit=0) == [105]
        assert _ids(client, "aguja", limit=1) == [105]
        assert _ids(client, "aguja", limit=-3) == [105]
        top = _results(client, "aguja", limit=100)
        assert len(top["results"]) == 100 and top["has_more"] is True
        assert top["results"][0]["id"] == 105 and top["results"][-1]["id"] == 6
        huge = _results(client, "aguja", limit=1000)
        assert len(huge["results"]) == 100 and huge["has_more"] is True
        assert [item["id"] for item in huge["results"]] == [item["id"] for item in top["results"]]


# -- B5: canales -----------------------------------------------------------


def test_b5_channel_filters_when_nexobot_is_enabled(tmp_path: Path) -> None:
    cfg = _enable_nexobot(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        admins = _add(client, "hola de admins", name="Ana", at=T0 + 1)
        human = _add(client, "hola al bot", name="Beto", author=PLAYER, channel=BOT_CHANNEL, at=T0 + 2)
        bot = _add(client, "hola soy el bot", name=BOT_NAME, author=BOT_ID, bot=True,
                   channel=BOT_CHANNEL, at=T0 + 3)

        assert _ids(client, "hola") == [bot["id"], human["id"], admins["id"]]
        assert _ids(client, "hola", channel="admins") == [admins["id"]]
        assert _ids(client, "hola", channel="nexobot") == [bot["id"], human["id"]]
        for bad in ("otros", "", "ADMINS"):
            assert _search(client, "hola", channel=bad).status_code == 400, bad


def test_b5_nexobot_off_hides_its_messages_from_the_default_search(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        admins = _add(client, "hola de admins", name="Ana", at=T0 + 1)
        _add(client, "hola del bot", name=BOT_NAME, author=BOT_ID, bot=True, channel=BOT_CHANNEL, at=T0 + 2)
        _add(client, "hola a mano", name="Beto", author=PLAYER, channel=BOT_CHANNEL, at=T0 + 3)

        assert _ids(client, "hola") == [admins["id"]]
        assert _ids(client, "hola", channel="admins") == [admins["id"]]


# -- B6: peticiones malas --------------------------------------------------


def test_b6_bad_queries_are_400(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        assert client.get("/api/chat/search").status_code == 400
        for bad in ("", "   ", "\t\n "):
            assert _search(client, bad).status_code == 400, repr(bad)
        assert _search(client, "x" * 2001).status_code == 400
        assert _search(client, "x" * 2000).status_code == 200
        assert _search(client, "é" * 2000).status_code == 200


def test_b6_bad_before_ids_are_400(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        for index in range(3):
            _add(client, f"aguja {index}", at=T0 + index)
        for bad in ("²", "", "-1", "1" * 25, "9223372036854775808", "abc", "1.5"):
            assert _search(client, "aguja", before_id=bad).status_code == 400, bad
        for ok in ("0", "007", "9223372036854775807"):
            assert _search(client, "aguja", before_id=ok).status_code == 200, ok
        assert _ids(client, "aguja", before_id="0") == []
        assert len(_ids(client, "aguja", before_id="9223372036854775807")) == 3
        middle = _ids(client, "aguja")[1]
        assert _ids(client, "aguja", before_id=str(middle)) == [middle - 1]


# -- B7: respuesta ---------------------------------------------------------


def test_b7_result_shape_has_no_full_text(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        created = _add(client, "texto corto de prueba", name="Ana", at=T0 + 5.0)
        data = _results(client, "prueba")
        assert set(data) == {"results", "has_more"}
        item = data["results"][0]
        assert set(item) == {"id", "at", "author", "channel", "excerpt", "marks"}
        assert item["id"] == created["id"]
        assert isinstance(item["at"], (int, float)) and not isinstance(item["at"], bool)
        assert item["at"] == T0 + 5.0
        assert item["author"] == {"id": OWNER, "name": "Ana", "bot": False}
        assert item["channel"] == "admins"
        assert item["excerpt"] == "texto corto de prueba"
        assert item["marks"] == [[15, 21]]
        assert "text" not in item and "mentions" not in item

        listing = client.get("/api/chat/messages").json()["messages"]
        same = next(message for message in listing if message["id"] == created["id"])
        assert item["author"] == same["author"]


# -- B8: excerpt -----------------------------------------------------------


def test_b8_short_text_is_one_line(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        _add(client, "hola   mundo\n\n  camión\t\tazul  ", name="Ana")
        item = _results(client, "camion")["results"][0]
        assert item["excerpt"] == "hola mundo camión azul"
        assert item["marks"] == [[11, 17]]
        assert item["excerpt"][11:17] == "camión"


def test_b8_240_chars_stay_whole_and_241_are_cut(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        exact = "aguja " + "b" * 234
        longer = "aguja " + "b" * 235
        assert len(exact) == 240 and len(longer) == 241
        whole_message = _add(client, exact, at=T0 + 1)
        cut_message = _add(client, longer, at=T0 + 2)

        by_id = {item["id"]: item for item in _results(client, "aguja")["results"]}
        whole = by_id[whole_message["id"]]
        assert whole["excerpt"] == exact
        assert whole["marks"] == [[0, 5]]

        cut = by_id[cut_message["id"]]
        assert cut["excerpt"].endswith("…")
        assert not cut["excerpt"].startswith("…")
        body = cut["excerpt"][:-1]
        assert 0 < len(body) <= 240
        assert longer.startswith(body)
        assert cut["excerpt"][0:5] == "aguja"
        assert cut["marks"] == [[0, 5]]


def test_b8_long_text_first_match_at_start_middle_and_end(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        messages = {}
        for index in (0, 124, 249):
            text = _long_text(index)
            assert len(text) == 2000
            messages[index] = (_add(client, text, name=f"Autora {index}", at=T0 + index), text)

        by_id = {item["id"]: item for item in _results(client, "aguja")["results"]}
        for index, prefix, suffix in ((0, False, True), (124, True, True), (249, True, False)):
            created, text = messages[index]
            line = " ".join(text.split())
            item = by_id[created["id"]]
            excerpt = item["excerpt"]
            assert excerpt.startswith("…") is prefix, (index, excerpt[:10])
            assert excerpt.endswith("…") is suffix, (index, excerpt[-10:])
            body = excerpt[(1 if prefix else 0):len(excerpt) - (1 if suffix else 0)]
            assert 0 < len(body) <= 240, (index, len(body))
            assert "aguja" in body, index
            assert excerpt[item["marks"][0][0]:item["marks"][0][1]] == "aguja", index
            if index == 0:
                assert line.startswith(body)
            elif index == 249:
                assert line.endswith(body)
            else:
                assert body in line


def test_b8_name_only_match_shows_the_beginning_of_the_text(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        text = "relleno " * 250
        assert len(text) == 2000
        created = _add(client, text, name="Aguja")
        item = _results(client, "aguja")["results"][0]
        assert item["id"] == created["id"] and item["marks"] == []
        excerpt = item["excerpt"]
        line = " ".join(text.split())
        assert not excerpt.startswith("…") and excerpt.endswith("…")
        body = excerpt[:-1]
        assert 0 < len(body) <= 240
        assert line.startswith(body)


def test_b8_excerpt_holds_a_match_longer_than_240(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        word = "b" * 300
        surrounded = _add(client, "inicio " + word + " fin", at=T0 + 2)
        alone = _add(client, word, at=T0 + 1)
        by_id = {item["id"]: item for item in _results(client, word)["results"]}

        whole = by_id[alone["id"]]
        assert whole["excerpt"] == word
        assert whole["marks"] == [[0, 300]]

        cut_item = by_id[surrounded["id"]]
        assert cut_item["excerpt"] == "…" + word + "…"  # entera, y nada más
        assert cut_item["marks"] == [[1, 301]]


def test_b8_excerpt_body_is_at_most_240_when_the_match_is_not_longer(tmp_path: Path) -> None:
    """Regla B8: el trozo mide 240 como mucho salvo que lo encontrado sea más largo."""
    cfg = make_central_config(tmp_path)
    match = "d" * 200
    text = "x" * 60 + match + "y" * 100
    assert len(text) > 240
    with central_client(cfg, principal(owner=True)) as client:
        _add(client, text, name="Ana")
        item = _results(client, match)["results"][0]
        excerpt = item["excerpt"]
        start, stop = item["marks"][0]
        assert excerpt[start:stop] == match
        body = excerpt.strip("…")
        assert len(body) <= 240, f"el trozo mide {len(body)} letras y la coincidencia es de {len(match)}"


def test_b8_bot_bold_markers_are_removed(tmp_path: Path) -> None:
    cfg = _enable_nexobot(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        _add(client, "**Hola** **mundo**", name=BOT_NAME, author=BOT_ID, bot=True, channel=BOT_CHANNEL)

        hola = _results(client, "hola")["results"][0]
        assert hola["excerpt"] == "Hola mundo"
        assert hola["marks"] == [[0, 4]]
        world = _results(client, "mundo")["results"][0]
        assert world["excerpt"] == "Hola mundo"
        assert world["marks"] == [[5, 10]]
        both = _results(client, "hola mundo")["results"][0]
        assert both["excerpt"] == "Hola mundo"
        assert both["marks"] == [[0, 4], [5, 10]]


def test_b8_bot_tables_headings_and_code_read_as_plain_text(tmp_path: Path) -> None:
    cfg = _enable_nexobot(tmp_path)
    text = "## Resumen\n| Grupo | Quién |\n|---|:---:|\n| **Norte** | `Rayo` |\n\n---\n*fin*"
    with central_client(cfg, principal(owner=True)) as client:
        _add(client, text, name=BOT_NAME, author=BOT_ID, bot=True, channel=BOT_CHANNEL)
        _add(client, text, name="Ana")
        person, bot = _results(client, "rayo")["results"]

    assert bot["excerpt"] == "Resumen Grupo · Quién Norte · Rayo fin"
    assert [bot["excerpt"][start:stop] for start, stop in bot["marks"]] == ["Rayo"]
    # Lo que escribe una persona sale como lo escribió.
    assert person["excerpt"] == " ".join(text.split())


# -- B9: marks -------------------------------------------------------------


def test_b9_marks_cover_every_occurrence_with_original_accents(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        _add(client, "camión y CAMION y camionero", name="Ana")
        item = _results(client, "camion")["results"][0]
        assert item["excerpt"] == "camión y CAMION y camionero"
        assert item["marks"] == [[0, 6], [9, 15], [18, 24]]
        assert [item["excerpt"][start:stop] for start, stop in item["marks"]] == ["camión", "CAMION", "camion"]


def test_b9_touching_overlapping_and_repeated_words_make_one_span(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        overlapping = _add(client, "camion", name="Uno", at=T0 + 1)
        touching = _add(client, "portezuelo", name="Dos", at=T0 + 2)
        repeated = _add(client, "hola", name="Tres", at=T0 + 3)
        self_overlap = _add(client, "aaa", name="Cuatro", at=T0 + 4)

        overlap = _results(client, "cami mion")["results"]
        assert [item["id"] for item in overlap] == [overlapping["id"]]
        assert overlap[0]["marks"] == [[0, 6]]

        touch = _results(client, "porte zuelo")["results"]
        assert [item["id"] for item in touch] == [touching["id"]]
        assert touch[0]["marks"] == [[0, 10]]

        again = _results(client, "hola hola")
        assert [item["id"] for item in again["results"]] == [repeated["id"]]
        assert again["has_more"] is False
        assert again["results"][0]["marks"] == [[0, 4]]

        # La misma palabra dos veces pisándose: «aa» y «aa» en «aaa».
        twice = _results(client, "aa")["results"]
        assert [item["id"] for item in twice] == [self_overlap["id"]]
        assert twice[0]["marks"] == [[0, 3]]


def test_b9_marks_keep_the_original_form_of_each_accent(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        decomposed = _add(client, "cafe\u0301", name="Uno", at=T0 + 1)
        precomposed = _add(client, "café", name="Dos", at=T0 + 2)
        for query in ("cafe", "café", "cafe\u0301"):
            by_id = {item["id"]: item for item in _results(client, query)["results"]}
            first = by_id[decomposed["id"]]
            assert first["excerpt"] == "cafe\u0301" and len(first["excerpt"]) == 5
            assert first["marks"] == [[0, 5]]
            assert first["excerpt"][0:5] == "cafe\u0301"
            second = by_id[precomposed["id"]]
            assert second["excerpt"] == "café" and len(second["excerpt"]) == 4
            assert second["marks"] == [[0, 4]]
            assert second["excerpt"][0:4] == "café"


def test_b9_marks_are_empty_when_only_the_author_name_matches(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        _add(client, "texto sin la palabra", name="Aguja")
        item = _results(client, "aguja")["results"][0]
        assert item["excerpt"] == "texto sin la palabra"
        assert item["marks"] == []


# -- B10: no cambia nada ---------------------------------------------------


def test_b10_search_does_not_touch_unread_audit_or_the_database(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        chat = client.app.state.central.chat
        chat.add(author=OTHER, author_name="Beto", text="aguja uno", at=T0 + 1)
        chat.add(author=OTHER, author_name="Beto", text="aguja dos", at=T0 + 2)
        chat.add(author=OTHER, author_name="Beto", text="sin nada", at=T0 + 3)

        unread_before = client.get("/api/chat/unread").json()
        assert unread_before["unread"]["admins"] == 3
        audit_before = audit.query(cfg.db_path)
        dump_before = _dump_db(cfg.db_path)

        for params in (
            {"q": "aguja"},
            {"q": "beto"},
            {"q": "aguja dos", "channel": "admins"},
            {"q": "aguja", "limit": 1},
            {"q": "aguja", "channel": "nexobot"},
        ):
            response = client.get("/api/chat/search", params=params)
            assert response.status_code == 200, response.text
        page = _results(client, "aguja", limit=1)
        assert page["has_more"] is True
        older = _results(client, "aguja", limit=1, before_id=page["results"][-1]["id"])
        assert len(older["results"]) == 1 and older["has_more"] is False
        assert _search(client, "   ").status_code == 400

        assert client.get("/api/chat/unread").json() == unread_before
        assert audit.query(cfg.db_path) == audit_before
        assert _dump_db(cfg.db_path) == dump_before


# -- azar con semilla fija -------------------------------------------------


def test_b2_b3_b4_b8_b9_aleatorio_contra_una_busqueda_lenta(tmp_path: Path) -> None:
    """Semilla fija: juntando las páginas sale la búsqueda simple y lenta, con marks exactos."""
    rng = random.Random(20261226)
    vocabulary = [
        "camion", "camión", "CAMIÓN", "Camión",
        "nandu", "ñandu", "ÑANDÚ", "Nandú",
        "arbol", "árbol", "perro", "gato", "casa",
    ]
    separators = [" ", "  ", "\t", "\n", " \n\t "]
    authors = [
        (OWNER, "Ana"),
        (PLAYER, "Beto"),
        (OTHER, "Peña Muñoz"),
        (OWNER, "RAMÍREZ"),
        (PLAYER, "camionero"),
        (OTHER, "Nandú"),
    ]
    queries = [
        "camion", "Camión", "CAMIÓN", "nandu", "Ñandú", "arbol", "ÁRBOL",
        "perro", "gato", "casa", "camionero", "elefante",
        "CAMION perro", "casa nandu", "árbol gato", "muñoz", "peña", "camión casa",
    ]

    cfg = _enable_nexobot(tmp_path)
    # Las páginas de esta prueba pasan de 120 peticiones por minuto.
    cfg.ratelimit.per_ip_per_minute = 100_000
    cfg.ratelimit.login_per_ip_per_minute = 100_000
    with central_client(cfg, principal(owner=True)) as client:
        seeded: list[dict[str, Any]] = []
        for index in range(320):
            words = [rng.choice(vocabulary) for _ in range(rng.randint(1, 6))]
            bot = rng.random() < 0.25
            parts = list(words)
            if bot:
                bold = rng.randrange(len(parts))
                parts[bold] = "**" + parts[bold] + "**"
                author_id, author_name = BOT_ID, BOT_NAME
                channel = BOT_CHANNEL
            else:
                author_id, author_name = rng.choice(authors)
                channel = rng.choice([DEFAULT_CHANNEL, BOT_CHANNEL])
            text = parts[0]
            for part in parts[1:]:
                text += rng.choice(separators) + part
            created = _add(client, text, name=author_name, author=author_id, bot=bot,
                           channel=channel, at=T0 + index)
            seeded.append({"id": created["id"], "text": text, "bot": bot, "author_name": author_name})
        by_id = {row["id"]: row for row in seeded}

        for query in queries:
            words = _fold(query).split()
            expected = _slow_scan(seeded, words)
            got: list[int] = []
            before: int | None = None
            pages = 0
            while True:
                params: dict[str, Any] = {"limit": 13}
                if before is not None:
                    params["before_id"] = before
                data = _results(client, query, **params)
                ids = [item["id"] for item in data["results"]]
                pages += 1
                assert pages <= len(expected) + 2, (query, pages)
                assert all(ids[index] > ids[index + 1] for index in range(len(ids) - 1)), (query, ids)
                got.extend(ids)
                assert data["has_more"] == (len(got) < len(expected)), (query, len(got), len(expected))
                for item in data["results"]:
                    _check_random_result(item, by_id[item["id"]], words)
                if not data["has_more"]:
                    break
                assert ids, (query, before)
                before = ids[-1]
            assert got == expected, query
            assert len(set(got)) == len(got), query
