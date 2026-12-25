"""Herramientas de Chatty en NexoBot: publicación y gate por permiso (25-26)."""

from __future__ import annotations

import json
from pathlib import Path

from sgpanel import audit
from sgpanel.central import nexobot as nexobot_mod
from sgpanel.central.nexobot import CHATTY_RESULT_MAX_BYTES, CHATTY_TOOLS, tools_for

from .central_helpers import (
    OTHER,
    OWNER,
    PLAYER,
    T0,
    central_client,
    make_central_config,
    principal,
)
from .chatty_helpers import Clock


def _grant(cfg, steam64: str, perm: str) -> None:
    conn = audit.connect(cfg.db_path)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO grants (steam64, perm, granted_by, granted_at) "
            "VALUES (?, ?, 'test', 1.0)",
            (steam64, perm),
        )
        conn.commit()
    finally:
        conn.close()


def test_las_herramientas_solo_se_publican_con_chatty_activo(tmp_path: Path):
    base = {item["function"]["name"] for item in tools_for(False)}
    with_chatty = {item["function"]["name"] for item in tools_for(True)}
    assert not any(name.startswith("chatty_") for name in base)
    assert {
        "chatty_channels",
        "chatty_present",
        "chatty_search",
        "chatty_player_watch",
        "chatty_present_at",
        "chatty_cross_deaths",
    } <= with_chatty
    assert len(with_chatty) == len(base) + len(CHATTY_TOOLS)
    # Con `[central.chatty] enabled = false` el bot ni siquiera las conoce.
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": False}})
    with central_client(cfg, principal(owner=True)) as client:
        assert client.app.state.central.nexobot.chatty_enabled is False
    cfg_on = make_central_config(tmp_path / "on", central={"chatty": {"enabled": True}})
    with central_client(cfg_on, principal(owner=True)) as client:
        assert client.app.state.central.nexobot.chatty_enabled is True


def test_run_tool_sin_chatty_view_del_autor_da_error(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True)) as client:
        bot = client.app.state.central.nexobot
        bot._author = PLAYER
        for name, args in (
            ("chatty_channels", {}),
            ("chatty_present", {"channel": "canal_demo"}),
            ("chatty_search", {}),
            ("chatty_cross_deaths", {"since": "1", "until": "2"}),
        ):
            result = bot.run_tool(name, args)
            assert "error" in result
            assert "chatty.view" in result["error"]


def test_con_permiso_devuelve_datos_y_el_autor_del_bot_no_vale(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        central = client.app.state.central
        channel = central.chatty_store.add_channel(login="canal_demo")
        central.chatty_store.add_events(
            [
                {
                    "channel_id": channel["id"],
                    "at": clock(),
                    "kind": "message",
                    "user_login": "sniperjoe",
                    "user_name": "SniperJoe",
                    "text": "hola",
                    "source": "irc",
                    "dedup": "irc:1",
                }
            ]
        )
        central.chatty_store.open_presence(channel["id"], "sniperjoe", at=clock())
        bot = central.nexobot
        # El dueño lo tiene implícito.
        bot._author = OWNER
        channels = bot.run_tool("chatty_channels", {})
        assert channels["approximate"] is True
        assert channels["channels"][0]["login"] == "canal_demo"
        present = bot.run_tool("chatty_present", {"channel": "canal_demo"})
        assert present["total"] == 1 and present["approximate"] is True
        found = bot.run_tool("chatty_search", {"channel": "canal_demo", "q": "hola"})
        assert found["matched"] == 1
        assert found["events"][0]["user"] == "sniperjoe"
        at = bot.run_tool(
            "chatty_present_at", {"channel": "canal_demo", "at": str(int(clock()))}
        )
        assert at["approximate"] is True and at["total"] == 1
        # El propio bot no tiene permisos: una mención suya no abre la puerta.
        bot._author = nexobot_mod.BOT_ID
        assert "error" in bot.run_tool("chatty_channels", {})
        # Sin autor conocido tampoco.
        bot._author = ""
        assert "error" in bot.run_tool("chatty_channels", {})


def test_un_autor_deshabilitado_no_abre_la_puerta(tmp_path: Path):
    """La baja cierra sesiones pero conserva permisos: el gate mira la ficha."""
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True)) as client:
        central = client.app.state.central
        _grant(cfg, OTHER, "chatty.view")
        bot = central.nexobot
        bot._author = OTHER
        # Con el permiso concedido y la cuenta viva, la herramienta responde.
        assert "channels" in bot.run_tool("chatty_channels", {})
        # Mención encolada + baja de la cuenta antes de ejecutar la herramienta.
        conn = audit.connect(cfg.db_path)
        try:
            conn.execute(
                "INSERT INTO users (steam64, name, first_seen, last_login, disabled) "
                "VALUES (?, 'Otro', 1.0, 1.0, 1)",
                (OTHER,),
            )
            conn.commit()
        finally:
            conn.close()
        result = bot.run_tool("chatty_channels", {})
        assert "error" in result
        assert "deshabilitada" in result["error"]
        assert "channels" not in result


def test_chatty_view_solo_no_basta_para_cross_deaths(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True)) as client:
        central = client.app.state.central
        _grant(cfg, OTHER, "chatty.view")
        bot = central.nexobot
        bot._author = OTHER
        # Con `chatty.view` concedido, las herramientas de lectura funcionan.
        assert "channels" in bot.run_tool("chatty_channels", {})
        result = bot.run_tool("chatty_cross_deaths", {"since": "1800000000", "until": "1800000100"})
        assert "map.view" in result["error"]
        # Con el dueño, el cruce se ejecuta (sin datos devuelve lista vacía).
        bot._author = OWNER
        ok = bot.run_tool(
            "chatty_cross_deaths",
            {"since": "1800000000", "until": "1800000100", "steam64": PLAYER},
        )
        assert ok["deaths"] == []


def test_player_watch_por_steam64(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        central = client.app.state.central
        channel = central.chatty_store.add_channel(login="canal_demo")
        central.chatty_store.upsert_match(
            channel_id=channel["id"],
            steam64=PLAYER,
            viewer_login="sniperjoe",
            player_name="Sn1per Joe",
            name_source="steam_current",
            score=1.0,
            at=clock(),
        )
        central.chatty_store.open_presence(channel["id"], "sniperjoe", at=clock())
        bot = central.nexobot
        bot._author = OWNER
        result = bot.run_tool("chatty_player_watch", {"steam64": PLAYER, "hours": 24})
        assert result["steam64s"] == [PLAYER]
        assert result["matches"][0]["present_now"] is True
        assert bot.run_tool("chatty_player_watch", {"steam64": "123"})["error"] == "steam64 inválido"


def test_player_watch_lee_las_presencias_una_vez_por_canal(tmp_path: Path, monkeypatch):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    clock = Clock(T0)
    with central_client(cfg, principal(owner=True), clock=clock) as client:
        central = client.app.state.central
        store = central.chatty_store
        channel = store.add_channel(login="canal_demo")
        for login in ("uno", "dos", "tres"):
            store.open_presence(channel["id"], login, at=clock())
        for index, login in enumerate(("uno", "dos", "fuera")):
            store.upsert_match(
                channel_id=channel["id"],
                steam64=PLAYER,
                viewer_login=login,
                player_name="Sn1per Joe",
                name_source="steam_current",
                score=1.0,
                at=clock() + index,
            )
        calls: list[int] = []
        original = store.open_presence_rows

        def counted(channel_id=None):
            calls.append(1)
            return original(channel_id=channel_id)

        monkeypatch.setattr(store, "open_presence_rows", counted)
        bot = central.nexobot
        bot._author = OWNER
        result = bot.run_tool("chatty_player_watch", {"steam64": PLAYER, "hours": 24})
        assert len(calls) == 1
        assert {item["viewer_login"]: item["present_now"] for item in result["matches"]} == {
            "uno": True,
            "dos": True,
            "fuera": False,
        }


def test_el_resultado_se_recorta_a_32_kib(tmp_path: Path):
    events = [
        {
            "at": T0 + index,
            "channel": "canal_demo",
            "kind": "message",
            "user": "ana",
            "name": "Ana",
            "text": "x" * 300,
        }
        for index in range(500)
    ]
    result = {"events": events, "matched": 500, "kinds": {"message": 500}}
    trimmed = nexobot_mod.NexoBot._trim_chatty_result("chatty_search", result)
    assert trimmed["truncated"] is True
    assert len(trimmed["events"]) < 500
    size = len(json.dumps(trimmed, ensure_ascii=False).encode("utf-8"))
    assert size <= CHATTY_RESULT_MAX_BYTES
    # Las herramientas que no son de Chatty no se tocan.
    other = {"events": events}
    assert nexobot_mod.NexoBot._trim_chatty_result("list_servers", other) is other


def test_la_herramienta_nunca_devuelve_tokens(tmp_path: Path):
    from cryptography.fernet import Fernet

    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True)) as client:
        central = client.app.state.central
        central.chatty_accounts.reconfigure(
            env={
                "SGPANEL_TWITCH_CLIENT_ID": "cid",
                "SGPANEL_CHATTY_KEY": Fernet.generate_key().decode(),
            }
        )
        central.chatty_accounts._write_tokens(
            user_id="77",
            login="cuenta_bot",
            display_name="CuentaBot",
            scopes="chat:read",
            access="access-token-secreto",
            refresh="refresh-token-secreto",
            expires_at=T0 + 3600,
            validated_at=T0,
            now=T0,
        )
        bot = central.nexobot
        bot._author = OWNER
        text = json.dumps(bot.run_tool("chatty_channels", {}), ensure_ascii=False)
        assert "access-token-secreto" not in text
        assert "refresh-token-secreto" not in text


# -- muertes cruzadas (ronda de arreglos 1) ---------------------------------


def _death(store, server_id: str, at: float, steam64: str, name: str, text: str) -> None:
    """Inserta una muerte como la deja el agente (`server_events`)."""
    conn = audit.connect(store.db_path)
    try:
        payload = {"t": at, "category": "death", "steam64": steam64, "name": name, "text": text}
        conn.execute(
            "INSERT OR IGNORE INTO server_events "
            "(server_id, cursor, at, category, payload, received_at) "
            "VALUES (?, ?, ?, 'death', ?, ?)",
            (
                server_id,
                f"{steam64}:{at}",
                float(at),
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                float(at),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_filtros_de_chatty_por_varios_logins_sin_mezclar_streamers(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True), clock=Clock(T0)) as client:
        central = client.app.state.central
        bot = central.nexobot
        bot._author = OWNER
        for i, (login, steam) in enumerate((("alba", PLAYER), ("bruno", OTHER), ("carla", OWNER))):
            channel = central.chatty_store.add_channel(login=login, streamer_steam64=steam)
            central.chatty_store.open_presence(channel["id"], "ana", at=T0 + i)
            central.chatty_store.add_events([{
                "at": T0 + i, "channel_id": channel["id"], "kind": "message",
                "text": "hola", "user_login": "ana", "dedup": login,
            }])
            _death(central.store, "nexo-1", T0 + i, steam, login, "Murió.")

        period = {"since": T0 - 1, "until": T0 + 5}
        for value in ("alba,carla", ["ALBA", "carla"], ["alba,carla", "alba"]):
            present = bot.run_tool("chatty_present", {"channel": value, "q": "ana", "limit": 1})
            assert present["channels"] == ["alba", "carla"] and present["total"] == 2
            assert [row["channel_login"] for row in present["viewers"]] == ["alba"]
            assert "mode" not in present and "live" not in present
            found = bot.run_tool("chatty_search", {"channel": value, "q": "hola"})
            assert [row["channel"] for row in found["events"]] == ["carla", "alba"]
            crossed = bot.run_tool("chatty_cross_deaths", {"channel": value, **period})
            assert [
                (death["victim"]["steam64"], [row["channel"] for row in death["channels"]])
                for death in crossed["deaths"]
            ] == [(PLAYER, ["alba"]), (OWNER, ["carla"])]
        assert "error" in bot.run_tool("chatty_present", {"channel": []})
        single = bot.run_tool("chatty_present", {"channel": "alba"})
        assert single["channel"] == "alba" and "mode" in single and "live" in single
        for tool in ("chatty_present", "chatty_search", "chatty_cross_deaths"):
            assert "desconocido" in bot.run_tool(tool, {**period, "channel": "alba,otro"})["error"]
            assert "50" in bot.run_tool(tool, {**period, "channel": ["alba"] * 51})["error"]


def test_cross_deaths_filtra_la_victima_en_sqlite_antes_del_limite(tmp_path: Path):
    """1 000 muertes de otro jugador no pueden tapar la del jugador consultado."""
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True)) as client:
        central = client.app.state.central
        store = central.store
        innocent = "76561190000000009"
        _death(store, "nexo-1", T0, PLAYER, "Pepe", 'Pepe murió. Asesinado por "Ana" .')
        for index in range(1000):
            _death(store, "nexo-1", T0 + 1 + index * 0.001, innocent, "Otro", "Otro murió.")
        bot = central.nexobot
        bot._author = OWNER
        result = bot.run_tool(
            "chatty_cross_deaths",
            {
                "since": str(int(T0 - 10)),
                "until": str(int(T0 + 60)),
                "steam64": PLAYER,
            },
        )
        assert [item["victim"]["steam64"] for item in result["deaths"]] == [PLAYER]
        assert result["truncated"] is False


def test_cross_deaths_marca_truncado_si_quedan_muertes(tmp_path: Path):
    """Con más muertes que el límite, la herramienta lo dice."""
    cfg = make_central_config(tmp_path, central={"chatty": {"enabled": True}})
    with central_client(cfg, principal(owner=True)) as client:
        central = client.app.state.central
        store = central.store
        for index in range(1001):
            _death(store, "nexo-1", T0 + index * 0.001, PLAYER, "Pepe", "Pepe murió.")
        bot = central.nexobot
        bot._author = OWNER
        body = bot._chatty_cross_deaths(
            {
                "since": str(int(T0 - 10)),
                "until": str(int(T0 + 60)),
                "steam64": PLAYER,
            }
        )
        assert body["truncated"] is True
        assert len(body["deaths"]) == 1000

