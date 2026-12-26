"""Rutas de Chatty: permisos, validación, eventos, descarga y apagado (tests 10-14)."""

from __future__ import annotations

import csv
import io
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sgpanel import audit, turns

from .central_helpers import CSRF, central_client, make_central_config, principal, post

VIEW_ONLY = {"chatty.view"}


def _central(tmp_path: Path, *, chatty: dict | None = None):
    cfg = make_central_config(tmp_path, central={"chatty": chatty or {"enabled": True}})
    return cfg


def _channel(client, login: str = "canal_demo", **extra):
    central = client.app.state.central
    return central.chatty_store.add_channel(login=login, **extra)


def _events(client, channel_id: int, count: int = 3, *, at: float = 1_800_000_000.0) -> None:
    store = client.app.state.central.chatty_store
    rows = [
        {
            "channel_id": channel_id,
            "at": at + index,
            "kind": "message" if index % 2 == 0 else "join",
            "user_login": "ana" if index % 2 == 0 else "bea",
            "user_name": "Ana" if index % 2 == 0 else "Bea",
            "text": "Pepe dice hola" if index == 0 else f"linea {index}",
            "extra": {"msg_id": f"m{index}"},
            "source": "irc",
            "dedup": f"irc:m{index}",
        }
        for index in range(count)
    ]
    store.add_events(rows, now=at)


# -- 10. permisos ------------------------------------------------------------


def test_sin_chatty_view_da_403(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal(owner=False)) as client:
        assert client.get("/api/chatty/channels").status_code == 403
        assert client.get("/api/chatty/events").status_code == 403
        assert client.get("/api/chatty/present").status_code == 403
        assert client.get("/api/chatty/accounts").status_code == 403
        assert client.get("/api/chatty/matches").status_code == 403


def test_sin_chatty_manage_no_se_puede_gestionar(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view")) as client:
        response = post(client, "/api/chatty/channels", {"login": "canal_demo"})
        assert response.status_code == 403
        _channel(client)
        channel_id = client.get("/api/chatty/channels").json()["channels"][0]["id"]
        removed = client.delete(
            f"/api/chatty/channels/{channel_id}", headers={"X-CSRF-Token": CSRF}
        )
        assert removed.status_code == 403


def _queue(count: int) -> None:
    """Espera a que haya `count` acciones detrás de la que está en marcha."""
    limit = time.monotonic() + 5
    while turns._THREAD._work_queue.qsize() < count:
        assert time.monotonic() < limit, "la acción no ha llegado a la cola"
        time.sleep(0.01)


def test_un_canal_quitado_mientras_se_esperaba_turno_no_se_cambia(tmp_path: Path):
    """Quitar y cambiar a la vez: el cambio va detrás y, cuando le toca, el canal ya no está."""
    cfg = _central(tmp_path)
    headers = {"X-CSRF-Token": CSRF}
    with central_client(cfg, principal("chatty.view", "chatty.manage", owner=True)) as client:
        channel_id = _channel(client)["id"]
        path = f"/api/chatty/channels/{channel_id}"
        busy = threading.Event()
        turns._THREAD.submit(busy.wait, 10)
        with ThreadPoolExecutor(2) as people:
            try:
                removed = people.submit(client.delete, path, headers=headers)
                _queue(1)
                changed = people.submit(client.patch, path, json={"streamer_steam64": "76561190000000009"}, headers=headers)
                _queue(2)
            finally:
                busy.set()
            assert removed.result(10).status_code == 200
            assert changed.result(10).status_code == 404
        assert client.app.state.central.chatty_store.channel(channel_id)["streamer_steam64"] == ""
        assert [r["action"] for r in audit.recent(cfg.db_path, 10) if r["action"].startswith("chatty_channel")] == ["chatty_channel_remove"]


def test_mientras_se_releen_los_canales_se_ven_los_de_antes(tmp_path: Path, monkeypatch):
    """La captura los relee desde el hilo de las acciones: quien mira en ese momento no los ve vacíos."""
    with central_client(_central(tmp_path), principal(owner=True)) as client:
        central = client.app.state.central
        channel_id = _channel(client)["id"]
        central.chatty.refresh()
        read, during = central.chatty_store.channels, []

        def channels(**kwargs):
            during.append(list(central.chatty._channels))
            return read(**kwargs)

        monkeypatch.setattr(central.chatty_store, "channels", channels)
        central.chatty.refresh()
        assert during == [[channel_id]]


def test_sin_csrf_no_escribe(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", "chatty.manage", owner=True)) as client:
        response = client.post("/api/chatty/channels", json={"login": "canal_demo"})
        assert response.status_code == 403
        assert client.get("/api/chatty/channels").json()["channels"] == []


def test_el_dueno_puede_gestionar(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        created = post(client, "/api/chatty/channels", {"login": "canal_demo"})
        assert created.status_code == 201
        channel = created.json()["channel"]
        assert channel["login"] == "canal_demo"
        assert channel["status"]["mode"] in ("irc", "down")
        removed = client.delete(
            f"/api/chatty/channels/{channel['id']}", headers={"X-CSRF-Token": CSRF}
        )
        assert removed.status_code == 200 and removed.json() == {"ok": True}
        actions = [row["action"] for row in audit.recent(cfg.db_path, limit=20)]
        assert "chatty_channel_add" in actions and "chatty_channel_remove" in actions


# -- 11. validación ----------------------------------------------------------


def test_validacion_de_canal(tmp_path: Path):
    cfg = _central(tmp_path, chatty={"enabled": True, "max_channels": 2})
    with central_client(cfg, principal(owner=True)) as client:
        assert post(client, "/api/chatty/channels", {"login": "ab"}).status_code == 400
        assert post(client, "/api/chatty/channels", {"login": "con espacio"}).status_code == 400
        assert (
            post(client, "/api/chatty/channels", {"login": "canal_demo", "platform": "kick"}).status_code
            == 400
        )
        assert (
            post(
                client,
                "/api/chatty/channels",
                {"login": "canal_demo", "streamer_steam64": "123"},
            ).status_code
            == 400
        )
        assert post(client, "/api/chatty/channels", {"login": "canal_uno"}).status_code == 201
        duplicate = post(client, "/api/chatty/channels", {"login": "canal_uno"})
        assert duplicate.status_code == 409
        assert duplicate.json()["ok"] is False
        assert post(client, "/api/chatty/channels", {"login": "canal_dos"}).status_code == 201
        limit = post(client, "/api/chatty/channels", {"login": "canal_tres"})
        assert limit.status_code == 400
        assert "límite" in limit.json()["error"]
        assert client.get("/api/chatty/channels").json()["max_channels"] == 2


def test_validacion_de_eventos(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        _events(client, channel["id"])
        assert client.get("/api/chatty/events", params={"q": "x" * 101}).status_code == 400
        assert client.get("/api/chatty/events", params={"kinds": "nope"}).status_code == 400
        assert client.get("/api/chatty/events", params={"before": "basura"}).status_code == 400
        assert client.get("/api/chatty/events", params={"limit": -1}).status_code == 400
        assert client.get("/api/chatty/events", params={"channel": "999"}).status_code == 400
        assert (
            client.get(f"/api/chatty/channels/{channel['id']}/present", params={"q": "x" * 101}).status_code
            == 400
        )
        assert (
            client.get(f"/api/chatty/channels/{channel['id']}/present", params={"limit": -5}).status_code
            == 400
        )
        assert client.get("/api/chatty/channels/999/present").status_code == 404
        assert client.delete("/api/chatty/channels/999", headers={"X-CSRF-Token": CSRF}).status_code == 404


# -- 12. eventos -------------------------------------------------------------


def test_events_busca_sin_distinguir_y_filtra(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        _events(client, channel["id"], 6)
        body = client.get("/api/chatty/events", params={"q": "pepe"}).json()
        assert body["matched"] == 1
        assert body["events"][0]["user"]["login"] == "ana"
        assert body["kinds"]["join"] == 3
        by_user = client.get("/api/chatty/events", params={"user": "bea"}).json()
        assert by_user["matched"] == 3
        by_kind = client.get("/api/chatty/events", params={"kinds": "join"}).json()
        assert by_kind["matched"] == 3
        ranged = client.get(
            "/api/chatty/events",
            params={"since": "1800000002", "until": "1800000003"},
        ).json()
        assert ranged["matched"] == 2


def test_before_recorre_todas_las_paginas_una_sola_vez(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        _events(client, channel["id"], 7)
        seen: list[int] = []
        # Sin filtro entraría la muestra de espectadores que el panel apunta a los 3 segundos.
        params = {"limit": 2, "kinds": "join,message"}
        for _ in range(10):
            body = client.get("/api/chatty/events", params=params).json()
            assert body["matched"] == 7
            seen.extend(event["id"] for event in body["events"])
            cursor = body["next_before"]
            if cursor is None:
                break
            params["before"] = cursor
        assert len(seen) == 7
        assert len(set(seen)) == 7


def test_presentes_marca_aproximado_y_coincidencias(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        store = client.app.state.central.chatty_store
        store.open_presence(channel["id"], "sniperjoe", at=1_800_000_000.0, source="irc")
        store.upsert_match(
            channel_id=channel["id"],
            steam64="76561190000000002",
            viewer_login="sniperjoe",
            player_name="Sniper Joe",
            name_source="steam_current",
            score=1.0,
            at=1_800_000_001.0,
        )
        body = client.get(f"/api/chatty/channels/{channel['id']}/present").json()
        assert body["approximate"] is True
        assert body["total"] == 1
        assert body["viewers"][0]["login"] == "sniperjoe"
        assert body["viewers"][0]["suspect"] is True
        filtered = client.get(
            f"/api/chatty/channels/{channel['id']}/present", params={"q": "sniper"}
        ).json()
        assert filtered["total"] == 1


def test_matches_filtra_por_canal_y_steam(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        store = client.app.state.central.chatty_store
        store.upsert_match(
            channel_id=channel["id"],
            steam64="76561190000000002",
            viewer_login="sniperjoe",
            player_name="Sniper Joe",
            name_source="steam_current",
            score=0.92,
            at=1_800_000_000.0,
            server_id="nexo-1",
        )
        body = client.get("/api/chatty/matches", params={"channel": channel["id"]}).json()
        assert len(body["matches"]) == 1
        assert body["matches"][0]["score"] == 0.92
        assert body["matches"][0]["server_id"] == "nexo-1"
        assert client.get("/api/chatty/matches", params={"steam64": "123"}).status_code == 400


def test_matches_resuelve_perfiles_locales_sin_duplicar_ni_perder_filas(tmp_path: Path):
    with central_client(_central(tmp_path), principal("chatty.view")) as client:
        central = client.app.state.central
        channel = _channel(client)["id"]
        known, unknown, invalid = ("76561190000000001", "76561190000000002", "76561190000000003")
        for i, steam in enumerate((known, unknown, invalid, "123", known)):
            central.chatty_store.upsert_match(
                channel_id=channel, steam64=steam, viewer_login=f"ana{i}", player_name="Ana",
                name_source="dayz", score=1.0, at=1_800_000_000.0 + i,
            )
        central.identities.record_lookup("a" * 24, known, now=2)
        central.identities.record_lookup("b" * 24, known, now=1)
        central.identities.record_lookup("c" * 24, "123", now=3)
        conn = audit.connect(central.identities.db_path)
        try:
            conn.execute(
                "INSERT INTO cftools_identities (cftools_id, steam64) VALUES (?, ?)",
                ("g" * 24, invalid),
            )
            conn.commit()
        finally:
            conn.close()
        rows = client.get("/api/chatty/matches").json()["matches"]
        assert [(row["viewer_login"], row["cftools_id"]) for row in rows] == [
            ("ana4", "a" * 24), ("ana3", None), ("ana2", None), ("ana1", None), ("ana0", "a" * 24),
        ]
        page = client.get("/api/chatty/matches", params={"limit": 2}).json()["matches"]
        assert page == rows[:2]


def test_presentes_sin_filtro_con_un_solo_canal_activo_conserva_insignias(tmp_path: Path):
    with central_client(_central(tmp_path), principal("chatty.view")) as client:
        channel_id = _channel(client)["id"]
        store = client.app.state.central.chatty_store
        store.open_presence(channel_id, "ana", at=1_800_000_000.0)
        explicit = client.get(f"/api/chatty/channels/{channel_id}/present").json()
        for login in ("otro", "tercero"):
            body = client.get("/api/chatty/present").json()
            for key in ("channel_id", "mode", "live", "viewer_count", "viewers", "total"):
                assert body[key] == explicit[key]
            other = _channel(client, login)["id"]
            aggregate = client.get("/api/chatty/present").json()
            assert "mode" not in aggregate and "live" not in aggregate
            store.remove_channel(other)


def test_has_channels_acepta_ids_repetidos_y_comprueba_todos(tmp_path: Path):
    with central_client(_central(tmp_path), principal("chatty.view")) as client:
        store = client.app.state.central.chatty_store
        a = _channel(client, "alba")["id"]
        b = _channel(client, "bruno")["id"]
        assert store.has_channels([a, a, b, b])
        assert not store.has_channels([a, a, b, 999])
        assert store.has_channels([])


def _four_channels(client):
    """Cuatro canales con datos intercalados y la misma cuenta en todos."""
    store = client.app.state.central.chatty_store
    ids = []
    for index, name in enumerate(("alba", "bruno", "carla", "diego")):
        channel_id = _channel(client, name)["id"]
        ids.append(channel_id)
        at = 1_800_000_000.0 + index
        store.add_events([{
            "channel_id": channel_id, "kind": "message", "at": at,
            "user_login": "ana", "text": f"hola {name}", "dedup": f"irc:{name}",
        }])
        store.open_presence(channel_id, "ana", at=at)
        store.upsert_match(
            channel_id=channel_id, steam64="76561190000000002", viewer_login="ana",
            player_name="Ana", name_source="steam_current", score=1.0, at=at,
        )
    return ids


def test_filtro_de_canales_en_eventos_coincidencias_y_presentes(tmp_path: Path):
    with central_client(_central(tmp_path), principal("chatty.view")) as client:
        a, b, c, d = _four_channels(client)
        for values, expected in (
            ([], [d, c, b, a]),
            ([str(b)], [b]),
            ([str(a), str(c)], [c, a]),
            ([f"{a}, {c}"], [c, a]),
            ([f"{c},{a}", f"{b},{a}"], [c, b, a]),
        ):
            params = [("channel", value) for value in values]
            feed = client.get("/api/chatty/events", params=params).json()
            assert [row["channel"]["id"] for row in feed["events"]] == expected
            assert feed["matched"] == feed["kinds"]["message"] == len(expected)
            matches = client.get("/api/chatty/matches", params=params).json()
            assert [row["channel"]["id"] for row in matches["matches"]] == expected
            present = client.get("/api/chatty/present", params=params).json()
            assert present["approximate"] and present["total"] == len(expected)
            assert [row["channel_id"] for row in present["viewers"]] == expected[::-1]
            logins = {a: "alba", b: "bruno", c: "carla", d: "diego"}
            assert [row["channel_login"] for row in present["viewers"]] == [
                logins[channel_id] for channel_id in expected[::-1]
            ]

        params = {"channel": [str(a), str(c)], "limit": 1}
        legacy = client.get("/api/chatty/matches", params={"channel": f"{a}.0"}).json()
        assert [row["channel"]["id"] for row in legacy["matches"]] == [a]
        first = client.get("/api/chatty/events", params=params).json()
        assert first["matched"] == 2 and first["events"][0]["channel"]["id"] == c
        second = client.get("/api/chatty/events", params={**params, "before": first["next_before"]}).json()
        assert second["next_before"] is None and second["events"][0]["channel"]["id"] == a
        matches = client.get("/api/chatty/matches", params={**params, "steam64": "76561190000000002"}).json()
        assert [row["channel"]["id"] for row in matches["matches"]] == [c]
        present = client.get("/api/chatty/present", params={**params, "q": "ANA", "offset": 1}).json()
        assert present["total"] == 2 and [row["channel_id"] for row in present["viewers"]] == [c]


def test_cada_canal_se_valida_y_el_tope_se_aplica_antes_de_deduplicar(tmp_path: Path):
    with central_client(_central(tmp_path), principal("chatty.view")) as client:
        value = str(_channel(client)["id"])
        fifty = ",".join([value] * 50)
        for route in ("events", "download", "matches", "present"):
            path = f"/api/chatty/{route}"
            events = route in ("events", "download")
            assert client.get(path, params={"channel": fifty}).status_code == 200
            for too_many in ([value] * 51, [f"{fifty},{value}"], [fifty, value]):
                assert client.get(path, params={"channel": too_many}).status_code == 422
            bad = client.get(path, params={"channel": ["abc", value]})
            assert bad.status_code == (400 if events else 422)
            for unknown in ("999", "9" * 30):
                missing = client.get(path, params={"channel": [f"{value},{unknown}", value]})
                assert missing.status_code == (400 if events else 404)


def test_filtro_rechaza_componentes_vacios_y_decimales_y_cuenta_todas_las_comas(tmp_path: Path):
    with central_client(_central(tmp_path), principal("chatty.view")) as client:
        value = str(_channel(client)["id"])
        for route in ("events", "download", "present", "matches"):
            path = f"/api/chatty/{route}"
            bad = 400 if route in ("events", "download") else 422
            for malformed in ("", " ", f"{value},", [value, ""], f"{value}, ,{value}", f"{value}.0,{value}"):
                assert client.get(path, params={"channel": malformed}).status_code == bad
            # Solo el antiguo Query(int) de matches admitía un único «1.0».
            status = 200 if route == "matches" else bad
            assert client.get(path, params={"channel": f"{value}.0"}).status_code == status
            for excessive in ("," * 50, [value, "," * 49], [""] * 51):
                assert client.get(path, params={"channel": excessive}).status_code == 422


# -- 13. descarga ------------------------------------------------------------


def test_descarga_multicanal_aplica_el_filtro_antes_del_tope(tmp_path: Path):
    cfg = _central(tmp_path, chatty={"enabled": True, "download_max_rows": 3})
    with central_client(cfg, principal("chatty.view")) as client:
        a, b, c, _ = _four_channels(client)
        assert client.get("/api/chatty/download").status_code == 413
        for values, expected in (
            ([str(a), str(c)], ["alba", "carla"]),
            ([f"{a},{b}", str(c)], ["alba", "bruno", "carla"]),
        ):
            params = {"channel": values, "q": "hola"}
            csv_file = client.get("/api/chatty/download", params={**params, "format": "csv"})
            assert csv_file.status_code == 200
            assert f"chatty-{len(expected)}-canales-" in csv_file.headers["content-disposition"]
            rows = csv.DictReader(io.StringIO(csv_file.content.decode("utf-8-sig")))
            assert [row["channel"] for row in rows] == expected
            jsonl = client.get("/api/chatty/download", params={**params, "format": "jsonl"})
            assert jsonl.status_code == 200
            assert [json.loads(line)["channel"]["login"] for line in jsonl.text.splitlines()] == expected


def test_descarga_csv_con_bom_y_escape_de_formulas(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        store = client.app.state.central.chatty_store
        store.add_events(
            [
                {
                    "channel_id": channel["id"],
                    "at": 1_800_000_000.0,
                    "kind": "message",
                    "user_login": "ana",
                    "user_name": "Ana",
                    "text": '=HYPERLINK("http://mal", "pincha")',
                    "source": "irc",
                    "dedup": "irc:1",
                }
            ]
        )
        response = client.get("/api/chatty/download")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")
        assert "attachment" in response.headers["content-disposition"]
        assert "chatty-all-" in response.headers["content-disposition"]
        by_channel = client.get(
            "/api/chatty/download", params={"channel": str(channel["id"])}
        )
        assert "chatty-canal_demo" in by_channel.headers["content-disposition"]
        text = response.content.decode("utf-8")
        assert text.startswith("\ufeff")
        assert "'=HYPERLINK" in text
        rows = [line for line in text.splitlines() if line.strip()]
        assert rows[0].lstrip("\ufeff").startswith("at_utc,channel,kind,user_login")
        # La auditoría guarda los filtros y el número de filas, nunca el contenido.
        recent = [row for row in audit.recent(cfg.db_path, limit=20) if row["action"] == "chatty_download"]
        assert recent and "HYPERLINK" not in recent[0]["detail"]
        assert "rows=1" in recent[0]["detail"]


def test_descarga_jsonl_y_tope_de_filas(tmp_path: Path):
    cfg = _central(tmp_path, chatty={"enabled": True, "download_max_rows": 2})
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        _events(client, channel["id"], 3)
        too_many = client.get("/api/chatty/download", params={"format": "jsonl"})
        assert too_many.status_code == 413
        scoped = client.get(
            "/api/chatty/download",
            params={"format": "jsonl", "kinds": "join", "until": "1800000004"},
        )
        assert scoped.status_code == 200
        lines = [line for line in scoped.text.splitlines() if line]
        for line in lines:
            doc = json.loads(line)
            assert doc["kind"] == "join"
        assert client.get("/api/chatty/download", params={"format": "xml"}).status_code == 400


# -- 14. enabled = false -----------------------------------------------------


def test_apagado_da_503_y_canales_vacio(tmp_path: Path):
    cfg = _central(tmp_path, chatty={"enabled": False})
    with central_client(cfg, principal(owner=True)) as client:
        channels = client.get("/api/chatty/channels")
        assert channels.status_code == 200
        assert channels.json() == {"enabled": False, "channels": []}
        assert client.get("/api/chatty/events").status_code == 503
        assert client.get("/api/chatty/present").status_code == 503
        assert client.get("/api/chatty/accounts").status_code == 503
        assert post(client, "/api/chatty/channels", {"login": "canal_demo"}).status_code == 503


# -- ronda de arreglos 1: CSV, sospechosos, JSONL, tope y bucle ------------


def test_el_csv_neutraliza_prefijos_de_formula_unicode_y_de_control(tmp_path: Path):
    """También `＝ ＋ － ＠` y los de control, no solo `= + - @`."""
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        dangerous = [
            '＝HYPERLINK("http://mal")',
            "＋1+1",
            "－2",
            "＠SUM(A1)",
            "\t=1",
            "\r=1",
            "=1+1",
            "@SUM(A1)",
            "-1+1",
            "+1+1",
        ]
        store = client.app.state.central.chatty_store
        store.add_events(
            [
                {
                    "channel_id": channel["id"],
                    "at": 1_800_000_000.0 + index,
                    "kind": "message",
                    "user_login": "ana",
                    "user_name": "Ana",
                    "text": text,
                    "source": "irc",
                    "dedup": f"irc:u{index}",
                }
                for index, text in enumerate(dangerous)
            ]
        )
        response = client.get("/api/chatty/download")
        assert response.status_code == 200
        text = response.content.decode("utf-8")
        parsed = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
        cells = [row[5] for row in parsed[1:]]
        for value in dangerous:
            assert "'" + value in cells, f"celda sin neutralizar: {value!r}"


def test_suspects_no_cuenta_ni_descarga_eventos_de_otro_canal(tmp_path: Path):
    """El `EXISTS` va con alias: la coincidencia es de un canal, no del login."""
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        store = client.app.state.central.chatty_store
        canal_a = store.add_channel(login="canal_a")
        canal_b = store.add_channel(login="canal_b")
        store.add_events(
            [
                {
                    "channel_id": canal_a["id"],
                    "at": 1_800_000_000.0,
                    "kind": "message",
                    "user_login": "sniperjoe",
                    "user_name": "SniperJoe",
                    "text": "hola",
                    "source": "irc",
                    "dedup": "irc:a1",
                },
                {
                    "channel_id": canal_b["id"],
                    "at": 1_800_000_001.0,
                    "kind": "message",
                    "user_login": "sniperjoe",
                    "user_name": "SniperJoe",
                    "text": "hola",
                    "source": "irc",
                    "dedup": "irc:b1",
                },
            ]
        )
        store.upsert_match(
            channel_id=canal_a["id"],
            steam64="76561190000000002",
            viewer_login="sniperjoe",
            player_name="Sniper Joe",
            name_source="steam_current",
            score=1.0,
            at=1_800_000_000.0,
        )
        body = client.get("/api/chatty/events", params={"suspects": "1"}).json()
        assert [event["channel"]["id"] for event in body["events"]] == [canal_a["id"]]
        assert body["matched"] == 1
        download = client.get("/api/chatty/download", params={"suspects": "1"}).text
        rows = [line for line in download.splitlines() if line.strip()]
        assert len(rows) == 2
        assert "canal_a" in rows[1]
        assert "canal_b" not in download


def test_la_descarga_jsonl_lleva_el_login_del_canal(tmp_path: Path):
    cfg = _central(tmp_path)
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        _events(client, channel["id"], 1)
        response = client.get(
            "/api/chatty/download",
            params={"format": "jsonl", "channel": str(channel["id"])},
        )
        assert response.status_code == 200
        doc = json.loads(response.text.splitlines()[0])
        assert doc["channel"] == {"id": channel["id"], "login": "canal_demo"}


def test_la_descarga_no_pasa_del_tope_si_entran_eventos_al_contar(tmp_path: Path):
    """El iterador lleva su propio tope: el recuento previo pudo quedarse corto."""
    cfg = _central(tmp_path, chatty={"enabled": True, "download_max_rows": 1})
    with central_client(cfg, principal("chatty.view", owner=True)) as client:
        channel = _channel(client)
        _events(client, channel["id"], 3)
        store = client.app.state.central.chatty_store
        original = store.matched_count
        store.matched_count = lambda **_kwargs: 0
        try:
            response = client.get("/api/chatty/download", params={"format": "jsonl"})
        finally:
            store.matched_count = original
        assert response.status_code == 200
        lines = [line for line in response.text.splitlines() if line]
        assert len(lines) == 1


def test_una_espera_de_twitch_no_bloquea_el_bucle(tmp_path: Path):
    """La ruta `async` saca la llamada bloqueante del bucle (otra tarea avanza)."""
    import asyncio

    import httpx
    from cryptography.fernet import Fernet

    from sgpanel import deps
    from sgpanel.app import create_app

    from .central_helpers import NoSteamGet, OfflineIrc, PrincipalMiddleware
    from .chatty_helpers import PausingHttp

    http = PausingHttp()
    http.pause("id.twitch.tv/oauth2/token")
    http.add(
        "POST",
        "id.twitch.tv/oauth2/device",
        200,
        {
            "device_code": "device-code",
            "user_code": "ABCD-1234",
            "verification_uri": "https://www.twitch.tv/activate",
            "interval": 5,
            "expires_in": 600,
        },
    )
    http.add("POST", "id.twitch.tv/oauth2/token", 400, {"message": "authorization_pending"})
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    app.state.steam_get = NoSteamGet()
    app.state.name_spawn = lambda job: job()
    app.state.chatty_irc_factory = OfflineIrc
    app.state.cftools_name_spawn = lambda job: None
    app.add_middleware(PrincipalMiddleware, who=principal(owner=True))
    app.state.central.chatty_accounts.reconfigure(
        env={
            "SGPANEL_TWITCH_CLIENT_ID": "cid",
            "SGPANEL_CHATTY_KEY": Fernet.generate_key().decode(),
        },
        http=http,
    )

    async def scenario() -> tuple[int, int]:
        transport = httpx.ASGITransport(app=app)
        cookies = {deps.CSRF_COOKIE: CSRF}
        async with httpx.AsyncClient(
            transport=transport, base_url="https://testserver", cookies=cookies
        ) as client:
            created = await client.post(
                "/api/chatty/accounts/device", headers={"X-CSRF-Token": CSRF}
            )
            assert created.status_code == 201, created.text
            flow_id = created.json()["flow_id"]
            ticks = 0
            running = True

            async def ticker() -> None:
                nonlocal ticks
                while running:
                    ticks += 1
                    await asyncio.sleep(0.01)

            async def releaser() -> None:
                await asyncio.sleep(0.2)
                http.release()

            task = asyncio.create_task(ticker())
            asyncio.create_task(releaser())
            before = ticks
            response = await client.post(
                f"/api/chatty/accounts/device/{flow_id}",
                headers={"X-CSRF-Token": CSRF},
            )
            during = ticks - before
            running = False
            task.cancel()
            return response.status_code, during

    status, during = asyncio.run(scenario())
    assert status == 200
    assert during >= 3, f"el bucle solo avanzó {during} veces durante la espera de Twitch"

