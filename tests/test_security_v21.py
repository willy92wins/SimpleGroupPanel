"""Hallazgos de la revisión de seguridad (BRIEF §A): P1-1…P1-4 y sospechas 5-11.

Cada test reproduce, sin depender de `_neon/`, uno de los fallos del informe:
antes del arreglo se pone en rojo y después en verde (ver `ENTREGA.md`).
"""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from sgpanel import audit, users
from sgpanel.agent import fsops
from sgpanel.central import commands as central_commands
from sgpanel.central import config as central_config
from sgpanel.central import nexobot as nexobot_mod
from sgpanel.central.chat import BOT_ID
from sgpanel.central.commands import CommandQueue
from sgpanel.central.nexobot import NexoBot, NexoBotError, UrllibNexoBotTransport
from sgpanel.central.state import Central

from .central_helpers import (
    CSRF,
    OWNER,
    PLAYER,
    T0,
    central_client,
    make_central_config,
    online_player,
    post,
    principal,
    snapshot_payload,
    wait_until,
)

#: Valor del arreglo (no existe en el código anterior: así el test falla por
#: comportamiento, no por un `ImportError` de colección, en la fase «en rojo»).
MAX_TOOL_CALLS_PER_ROUND = getattr(nexobot_mod, "MAX_TOOL_CALLS_PER_ROUND", 8)
PURGE_AFTER_SECONDS = getattr(central_commands, "PURGE_AFTER_SECONDS", 600.0)


# -- utilidades ------------------------------------------------------------


def _server_root(tmp_path: Path) -> Path:
    root = tmp_path / "server"
    root.mkdir()
    (root / "nota.txt").write_text("hola mundo\n", encoding="utf-8")
    return root


def _make_junction(link: Path, target: Path) -> None:
    """Crea una junction (Windows) o un symlink de carpeta; si no, se salta."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if sys.platform.startswith("win"):
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            timeout=15,
        )
        if completed.returncode == 0 and link.exists():
            return
    pytest.skip("el sistema no permite crear enlaces simbólicos ni junctions")


def _drop_junction(path: Path) -> None:
    """Borra una junction sin tocar su destino."""
    if path.exists() and fsops._is_reparse_point(path):
        subprocess.run(["cmd", "/c", "rmdir", str(path)], capture_output=True)


# -- P1-1: flujos alternativos NTFS ----------------------------------------


def test_p1_1_ntfs_alternate_streams_are_rejected(tmp_path: Path) -> None:
    root = _server_root(tmp_path)
    blocked = root / "BEServer_x64.cfg"
    blocked.write_text("RConPassword supersecret\n", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    if os.name == "nt":
        with open(f"{blocked}:Zone.Identifier", "w", encoding="utf-8") as handle:
            handle.write("[ZoneTransfer]\nZoneId=3\nHostUrl=https://internal.example/x\n")
        with open(f"{blocked}:backup", "w", encoding="utf-8") as handle:
            handle.write("RConPassword old_secret\n")
        with open(f"{sub}:meta", "w", encoding="utf-8") as handle:
            handle.write("HIDDEN_DIR_STREAM\n")

    reader = fsops.FsReader(root)
    for path in (
        "BEServer_x64.cfg",
        "BEServer_x64.cfg:Zone.Identifier",
        "BEServer_x64.cfg:backup",
        "BEServer_x64.cfg::$DATA",
        "sub:meta",
        "nota.txt:stream",
    ):
        with pytest.raises(fsops.FsError) as caught:
            reader.read(path)
        assert str(caught.value) in (fsops.DETAIL_OUTSIDE, fsops.DETAIL_PROTECTED), path
        assert "old_secret" not in str(caught.value)


# -- P1-2: carrera entre la comprobación y la apertura ----------------------


def test_p1_2_read_validates_the_opened_handle(tmp_path: Path) -> None:
    """Si la carpeta se cambia por una junction tras `resolve()`, no se lee fuera."""
    root = _server_root(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "target.txt").write_text("OUTSIDE_SECRET", encoding="utf-8")
    slot = root / "slot"
    slot.mkdir()
    target = slot / "target.txt"
    target.write_text("BENIGN_INSIDE", encoding="utf-8")
    junction = tmp_path / "junc"
    _make_junction(junction, outside)
    holder = tmp_path / "holder"

    swapped = {"done": False}
    original = Path.resolve

    def resolve(self, *args: Any, **kwargs: Any) -> Path:
        result = original(self, *args, **kwargs)
        # Ventana de la carrera: la ruta ya se comprobó, el fichero aún no se abrió.
        if not swapped["done"] and Path(self) == target:
            swapped["done"] = True
            os.rename(slot, holder)
            os.rename(junction, slot)
        return result

    reader = fsops.FsReader(root)
    Path.resolve = resolve  # type: ignore[method-assign, assignment]
    try:
        with pytest.raises(fsops.FsError):
            reader.read("slot/target.txt")
    finally:
        Path.resolve = original  # type: ignore[method-assign]
        _drop_junction(slot)
        if holder.exists():
            os.rename(holder, slot)


def test_p1_2_search_validates_the_opened_handle(tmp_path: Path) -> None:
    """`_search_file` no lee por ruta: el contenido lo da el handle validado."""
    root = _server_root(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.log").write_text("OUTSIDE_SECRET_LINE\n", encoding="utf-8")
    slot = root / "slot"
    slot.mkdir()
    target = slot / "secret.log"
    target.write_text("benign inside\n", encoding="utf-8")
    junction = tmp_path / "junc"
    _make_junction(junction, outside)
    holder = tmp_path / "holder"

    swapped = {"done": False}
    original = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if swapped["done"] or Path(self) != target:
            return original(self)
        # La carpeta pasa a ser una junction justo antes de leer y se restaura
        # justo después: la comprobación de la ruta posterior ya ve la ruta
        # buena, así que solo el handle abierto puede delatar el cambio.
        swapped["done"] = True
        os.rename(slot, holder)
        os.rename(junction, slot)
        try:
            return original(self)
        finally:
            os.rename(slot, junction)
            os.rename(holder, slot)

    reader = fsops.FsReader(root)
    Path.read_bytes = read_bytes  # type: ignore[method-assign, assignment]
    try:
        result = reader.search("", "OUTSIDE_SECRET_LINE")
    finally:
        Path.read_bytes = original  # type: ignore[method-assign]
        _drop_junction(slot)
        if holder.exists():
            os.rename(holder, slot)

    assert result["matches"] == []


# -- P1-3: límites de fs_search y fs_list ----------------------------------


def test_p1_3_search_honours_the_deadline_even_if_glob_never_matches(tmp_path: Path) -> None:
    root = tmp_path / "server"
    root.mkdir()
    for index in range(40):
        folder = root / f"mod_{index:04d}"
        folder.mkdir()
        for asset in range(3):
            (folder / f"asset_{asset}.pbo").write_bytes(b"\x00" * 32)

    calls = [0]

    def expired_clock() -> float:
        calls[0] += 1
        return 0.0 if calls[0] == 1 else 9999.0

    result = fsops.FsReader(root, clock=expired_clock).search("", "needle", glob="*.log")

    assert calls[0] > 1, "el plazo solo se consultó al principio"
    assert result["truncated"] is True
    assert result["reason"] == "timeout"


def test_p1_3_search_streams_instead_of_loading_the_whole_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "server"
    root.mkdir()
    big = root / "grande.log"
    with big.open("wb") as handle:
        handle.write(b"primera linea sin nada\n")
        handle.write(b"needle en medio\n")
        for _ in range(40):
            handle.write(b"relleno de linea sin la palabra buscada\n" * 100)
    (root / "binario.pbo").write_bytes(b"\x00\x01needle\x00")

    def forbidden(self: Path) -> bytes:
        raise AssertionError("fs_search cargó el fichero entero en memoria")

    monkeypatch.setattr(Path, "read_bytes", forbidden)
    result = fsops.FsReader(root).search("", "needle", glob="*.log")

    assert result["count"] == 1
    assert result["matches"][0]["path"] == "grande.log"
    assert result["matches"][0]["line"] == 2


def test_p1_3_list_dir_does_one_stat_per_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "server"
    root.mkdir()
    for index in range(5):
        (root / f"f{index}.txt").write_text("", encoding="utf-8")

    calls: list[str] = []
    real_lstat = os.lstat

    def counting_lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(fsops.os, "lstat", counting_lstat)
    result = fsops.FsReader(root).list_dir("")

    assert result["count"] == 5
    assert calls == [], "`list_dir` hizo un `lstat` de más por entrada"


def test_p1_3_list_dir_caps_entries_and_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "server"
    root.mkdir()
    for index in range(30):
        (root / f"f{index:03d}.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(fsops, "MAX_LIST_SCAN", 10)

    capped = fsops.FsReader(root).list_dir("")
    assert capped["count"] == 10
    assert capped["truncated"] is True

    calls = [0]

    def expired_clock() -> float:
        calls[0] += 1
        return 0.0 if calls[0] == 1 else 9999.0

    monkeypatch.setattr(fsops, "LIST_CHECK_EVERY", 1)
    timed = fsops.FsReader(root, clock=expired_clock).list_dir("")
    assert timed["truncated"] is True
    assert timed["count"] < 30


# -- item 5: rutas que salen de la raíz ------------------------------------


def test_resolve_never_leaves_the_root_and_gives_no_existence_oracle(tmp_path: Path) -> None:
    root = _server_root(tmp_path)
    (tmp_path / "existe_fuera.txt").write_text("SECRETO", encoding="utf-8")
    reader = fsops.FsReader(root)

    for path in (
        "../existe_fuera.txt",
        "../no_existe_999.txt",
        "..",
        "nota.txt/../../no_existe_999.txt",
    ):
        with pytest.raises(fsops.FsError) as caught:
            reader.read(path)
        # El mismo `detail` exista o no el destino: fuera de la raíz se rechaza
        # antes de tocar el disco.
        assert str(caught.value) == fsops.DETAIL_OUTSIDE, path


# -- items 6 y 7: nombres bloqueados en cualquier tramo y más patrones ------


def test_blocked_name_in_any_component_is_rejected(tmp_path: Path) -> None:
    root = _server_root(tmp_path)
    folder = root / "panel.toml"
    folder.mkdir()
    (folder / "inside.txt").write_text("SECRETO", encoding="utf-8")
    reader = fsops.FsReader(root)

    for call in (
        lambda: reader.read("panel.toml/inside.txt"),
        lambda: reader.list_dir("panel.toml"),
        lambda: reader.search("panel.toml", "SECRETO"),
    ):
        with pytest.raises(fsops.FsError) as caught:
            call()
        assert str(caught.value) == fsops.DETAIL_PROTECTED


@pytest.mark.parametrize(
    "name",
    [
        ".env.local",
        ".env.production",
        "datos.sqlite3",
        "datos.sqlite-wal",
        "datos.sqlite-shm",
        "certificado.pfx",
        "certificado.p12",
        "BEServer_x64.cfg.bak",
        "BEServer_activo.cfg.old",
        "SERVERDZ_1.cfg.2026-12-10",
        "panel.toml.bak",
        "agente.toml.example",
    ],
)
def test_more_blocked_patterns(name: str) -> None:
    assert fsops.is_blocked_name(name) is True, name


# -- P1-R2-2: carpeta protegida por 8.3 o punto final ----------------------

def _eight_three_name(path: Path) -> str:
    """Nombre 8.3 de `path` en Windows (`""` si el sistema no lo genera)."""
    if os.name != "nt":
        return ""
    try:
        import ctypes

        buffer = ctypes.create_unicode_buffer(1024)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    except (AttributeError, OSError):
        return ""
    return Path(buffer.value).name if length else ""


def _blocked_folder_probe(root: Path, folder: str, relative: str) -> None:
    """`list_dir` y `search` sobre `relative` no pueden ver el contenido interno."""
    target = root / folder
    (target / "sub").mkdir(parents=True)
    (target / "sub" / "secret.txt").write_text("SECRET_INSIDE\n", encoding="utf-8")
    reader = fsops.FsReader(root)

    for call in (
        lambda: reader.list_dir(relative),
        lambda: reader.search(relative, "SECRET"),
    ):
        with pytest.raises(fsops.FsError) as caught:
            call()
        assert str(caught.value) in (fsops.DETAIL_PROTECTED, fsops.DETAIL_NOT_FOUND)


def test_p1_r2_2_trailing_dot_does_not_bypass_a_blocked_folder(tmp_path: Path) -> None:
    root = _server_root(tmp_path)

    _blocked_folder_probe(root, "agent.token", "agent.token./sub")


def test_p1_r2_2_eight_three_name_does_not_bypass_a_blocked_folder(tmp_path: Path) -> None:
    root = _server_root(tmp_path)
    short = _eight_three_name(root / "panel.toml")
    if not short or short.lower() == "panel.toml":
        pytest.skip("el sistema no genera nombres 8.3")

    _blocked_folder_probe(root, "panel.toml", f"{short}/sub")


def test_p1_r2_2_resolved_short_name_is_checked_in_every_component(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8.3 sin depender del volumen: el sistema resuelve el nombre corto al largo."""
    root = _server_root(tmp_path)
    target = root / "panel.toml" / "sub"
    target.mkdir(parents=True)
    (target / "secret.txt").write_text("SECRET_INSIDE\n", encoding="utf-8")
    short_path = root / "PANEL~1.TOM" / "sub"
    real_resolve = Path.resolve

    def fake_resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
        if Path(self) == short_path:
            return target
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(fsops.FsError) as caught:
        fsops.FsReader(root).list_dir("PANEL~1.TOM/sub")
    assert str(caught.value) == fsops.DETAIL_PROTECTED


def test_p1_r2_2_search_keeps_paths_relative_to_the_requested_folder(tmp_path: Path) -> None:
    """Guard del contrato: la respuesta sigue siendo relativa a `path`."""
    root = _server_root(tmp_path)
    (root / "sub").mkdir()
    (root / "sub" / "nota.txt").write_text("needle\n", encoding="utf-8")

    result = fsops.FsReader(root).search("sub", "needle")

    assert result["path"] == "sub"
    assert [item["path"] for item in result["matches"]] == ["nota.txt"]


# -- item 8: dispositivos de Windows y S_ISREG -----------------------------


@pytest.mark.parametrize(
    "name",
    ["CON", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9", "CONIN$", "CONOUT$", "NUL.txt", "CON.tar.gz"],
)
def test_windows_device_names_are_rejected_by_shape(tmp_path: Path, name: str) -> None:
    root = _server_root(tmp_path)
    with pytest.raises(fsops.FsError) as caught:
        fsops.FsReader(root).read(name)
    # Se rechaza por la forma de la ruta antes de mirar el disco (en POSIX esos
    # nombres pueden existir como ficheros normales).
    assert str(caught.value) == fsops.DETAIL_OUTSIDE


@pytest.mark.skipif(os.name == "nt", reason="mkfifo no existe en Windows")
def test_open_checked_requires_a_regular_file(tmp_path: Path) -> None:
    root = _server_root(tmp_path)
    fifo = root / "tuberia.txt"
    os.mkfifo(fifo)

    with pytest.raises(fsops.FsError) as caught:
        fsops._open_checked(fifo, root.resolve(strict=True))
    assert str(caught.value) == fsops.DETAIL_NOT_FILE


# -- sospechas de la ronda 2: prefijo extendido y O_NONBLOCK --------------

@pytest.mark.skipif(os.name != "nt", reason="prefijo extendido de Windows")
def test_round2_server_dir_with_extended_prefix_is_usable(tmp_path: Path) -> None:
    root = _server_root(tmp_path)
    reader = fsops.FsReader("\\\\?\\" + str(root.resolve()))

    assert "hola mundo" in reader.read("nota.txt")["text"]
    assert reader.list_dir("")["path"] == ""
    assert reader.search("", "hola")["count"] == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\\\\?\\UNC\\filesrv\\dayz\\server", "\\\\filesrv\\dayz\\server"),
        ("\\\\?\\unc\\filesrv\\dayz\\server", "\\\\filesrv\\dayz\\server"),
        ("\\\\?\\Unc\\filesrv\\dayz\\server", "\\\\filesrv\\dayz\\server"),
        ("\\\\?\\C:\\DayZ\\server", "C:\\DayZ\\server"),
    ],
)
def test_round2_strip_windows_prefix_accepts_unc_in_any_case(text: str, expected: str) -> None:
    assert fsops._strip_windows_prefix(text) == expected


def test_round2_open_flags_include_o_nonblock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """En POSIX la apertura no puede bloquearse en una FIFO antes del `fstat`."""
    root = _server_root(tmp_path)
    monkeypatch.setattr(fsops.os, "O_NONBLOCK", 0o4000, raising=False)
    captured: list[int] = []

    def fake_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> Any:
        captured.append(flags)
        raise OSError("parada de prueba")

    monkeypatch.setattr(fsops.os, "open", fake_open)
    with pytest.raises(fsops.FsError):
        fsops._open_checked(root / "nota.txt", root.resolve(strict=True))

    assert captured, "no se intentó abrir el fichero"
    assert captured[0] & 0o4000, "faltó O_NONBLOCK en los flags de os.open"


# -- P1-4: NexoBot sin tope de llamadas ------------------------------------


class ScriptedTransport:
    """Transporte guionizado: devuelve respuestas en orden y guarda los cuerpos."""

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.payloads: list[dict[str, Any]] = []

    def post(self, url, payload, *, token="", timeout=120.0):  # noqa: ANN001 - firma del transporte
        self.payloads.append(payload)
        if not self.replies:
            return {"choices": [{"message": {"role": "assistant", "content": "fin"}}]}
        return self.replies.pop(0)


def _tool_calls(count: int) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"c{index}",
                            "type": "function",
                            "function": {"name": "list_servers", "arguments": "{}"},
                        }
                        for index in range(count)
                    ],
                }
            }
        ]
    }


def _bot(tmp_path: Path, transport: Any, **nexobot: Any) -> tuple[NexoBot, Central]:
    table: dict[str, Any] = {
        "enabled": True,
        "url": "http://127.0.0.1:9/v1/chat/completions",
        "model": "modelo-prueba",
        "timeout_seconds": 5,
    }
    table.update(nexobot)
    cfg = make_central_config(tmp_path / "central", central={"nexobot": table})
    central = Central(cfg, central_config.load(cfg))
    return NexoBot(cfg, central.spec, central, transport=transport), central


def test_p1_4_tool_calls_per_round_and_total_budget(tmp_path: Path) -> None:
    transport = ScriptedTransport([_tool_calls(50), {"choices": [{"message": {"content": "ok"}}]}])
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=2)
    executed = [0]
    original = bot.run_tool

    def spy(name: str, args: dict[str, Any]) -> dict[str, Any]:
        executed[0] += 1
        return original(name, args)

    bot.run_tool = spy  # type: ignore[method-assign]
    reply = bot.answer({"author": {"name": "Admin"}, "text": "@NexoBot hola"})

    assert reply == "ok"
    assert executed[0] == MAX_TOOL_CALLS_PER_ROUND == 8
    rejected = [
        json.loads(item["content"])
        for item in transport.payloads[1]["messages"]
        if item.get("role") == "tool" and "límite" in item.get("content", "")
    ]
    assert len(rejected) == 50 - MAX_TOOL_CALLS_PER_ROUND
    assert all("límite de llamadas" in item["error"] for item in rejected)


def test_p1_4_total_budget_is_max_tool_rounds_times_four(tmp_path: Path) -> None:
    transport = ScriptedTransport(
        [_tool_calls(8), _tool_calls(8), {"choices": [{"message": {"content": "fin"}}]}]
    )
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=2)
    executed = [0]
    original = bot.run_tool

    def spy(name: str, args: dict[str, Any]) -> dict[str, Any]:
        executed[0] += 1
        return original(name, args)

    bot.run_tool = spy  # type: ignore[method-assign]
    assert bot.answer({"author": {"name": "Admin"}, "text": "@NexoBot hola"}) == "fin"
    assert executed[0] == 2 * 4


def test_p1_4_tool_results_have_a_byte_cap(tmp_path: Path) -> None:
    transport = ScriptedTransport([_tool_calls(1) for _ in range(10)])
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=8)
    bot.run_tool = lambda name, args: {"blob": "x" * 200_000}  # type: ignore[method-assign]

    with pytest.raises(NexoBotError) as caught:
        bot.answer({"author": {"name": "Admin"}, "text": "@NexoBot hola"})
    assert "resultado de herramientas" in str(caught.value)


def test_round2_tool_message_growth_is_capped_with_tool_calls(tmp_path: Path) -> None:
    """El tope cuenta todo lo que crece `messages`, no solo el resultado."""
    huge = "H" * (200 * 1024)
    round_reply = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": huge,
                    "tool_calls": [
                        {
                            "id": "I" * 1024,
                            "type": "function",
                            "function": {"name": "list_servers", "arguments": "{}"},
                        }
                    ],
                }
            }
        ]
    }
    transport = ScriptedTransport(
        [round_reply for _ in range(8)] + [{"choices": [{"message": {"content": "fin"}}]}]
    )
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=8)

    with pytest.raises(NexoBotError) as caught:
        bot.answer({"author": {"name": "Admin"}, "text": "@NexoBot hola"})
    assert "resultado de herramientas" in str(caught.value)


# -- item 9: que el hilo de NexoBot no muera -------------------------------


def test_a9_publish_failure_does_not_kill_the_worker(tmp_path: Path) -> None:
    transport = ScriptedTransport([{"choices": [{"message": {"content": "hola"}}]}] * 5)
    bot, _central = _bot(tmp_path, transport)
    published: list[str] = []

    def flaky_publish(text: str) -> dict[str, Any]:
        published.append(text)
        if len(published) == 1:
            raise RuntimeError("database is locked")
        return {}

    bot.publish = flaky_publish  # type: ignore[method-assign]
    for index in ("uno", "dos"):
        bot.on_message(
            {"author": {"id": OWNER, "name": "Owner"}, "text": f"@NexoBot {index}", "mentions": [BOT_ID]}
        )

    assert wait_until(lambda: len(published) >= 2, timeout=10)
    assert bot._thread is not None and bot._thread.is_alive()
    assert wait_until(lambda: bot.busy is False, timeout=5)


def test_a9_agent_text_survives_a_non_utf8_file(tmp_path: Path) -> None:
    bot, _central = _bot(tmp_path, ScriptedTransport([]))
    agent_file = bot.config.agent_file
    assert agent_file is not None
    agent_file.write_bytes("Instrucciones en espa\xf1ol".encode("latin-1"))

    assert bot.agent_text() == nexobot_mod.DEFAULT_AGENT_TEXT


def test_a9_transport_rejects_oversized_responses() -> None:
    class HugeHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - nombre del protocolo
            length = int(self.headers.get("content-length") or 0)
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(b"x" * (nexobot_mod.MAX_HTTP_BYTES + 10))
            except OSError:  # el cliente corta al llegar al tope
                pass

        def log_message(self, *_args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), HugeHandler)
    thread = __import__("threading").Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        with pytest.raises(NexoBotError) as caught:
            UrllibNexoBotTransport().post(
                f"http://{host}:{port}/v1/chat/completions", {"x": 1}, timeout=10
            )
        assert "demasiado grande" in str(caught.value)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_a9_transport_catches_http_exceptions() -> None:
    transport = UrllibNexoBotTransport()

    class Broken:
        def open(self, *_args: Any, **_kwargs: Any) -> Any:
            raise http.client.BadStatusLine("basura")

    transport._opener = Broken()  # type: ignore[assignment]

    with pytest.raises(NexoBotError) as caught:
        transport.post("http://127.0.0.1:9/v1/chat/completions", {"x": 1}, timeout=1)
    assert "no se pudo conectar" in str(caught.value)


# -- item 10: la cola de órdenes del central -------------------------------


def test_command_queue_purges_settled_and_expired_commands(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    spec = central_config.load(cfg)
    now = [T0]
    queue = CommandQueue(spec, clock=lambda: now[0])

    done = queue.submit("nexo-1", "kick", {"steam64": PLAYER, "reason": "x"})
    queue.record_results("nexo-1", [{"id": done.id, "ok": True, "detail": "kicked"}])

    now[0] = T0 + PURGE_AFTER_SECONDS + 1
    fresh = queue.submit("nexo-1", "bans_list", {})
    assert [item["id"] for item in queue.wait_commands("nexo-1", 0)] == [fresh.id]
    assert done.id not in queue._commands
    assert fresh.id in queue._commands
    assert queue._pending["nexo-1"] == [fresh.id]

    # Una orden caducada también se purga, y ya no se puede consultar.
    expired = queue.submit("nexo-1", "bans_list", {})
    now[0] += float(spec.command_ttl_seconds) + PURGE_AFTER_SECONDS + 1
    assert queue.get(expired.id) is None
    assert expired.id not in queue._commands


def test_bot_only_commands_are_404_in_the_users_api(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("chat.use", "players.kick")) as client:
        central = client.app.state.central
        fs_command = central.commands.submit("nexo-1", "fs_read", {"path": "nota.txt"})
        central.commands.record_results(
            "nexo-1", [{"id": fs_command.id, "ok": True, "detail": "", "data": {"text": "SECRETO"}}]
        )
        hidden = client.get(f"/api/servers/nexo-1/commands/{fs_command.id}")
        assert hidden.status_code == 404
        assert "SECRETO" not in hidden.text

        kick = central.commands.submit("nexo-1", "kick", {"steam64": PLAYER, "reason": "x"})
        assert client.get(f"/api/servers/nexo-1/commands/{kick.id}").status_code == 200


# -- item 11: chat ---------------------------------------------------------


@pytest.mark.parametrize("value", ["\u00b2", "\u2075", 10**23, -1])
def test_chat_read_rejects_bad_ids_with_400(tmp_path: Path, value: Any) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        response = post(client, "/api/chat/read", {"last_id": value})
        assert response.status_code == 400


@pytest.mark.parametrize("field", ["after_id", "before_id"])
@pytest.mark.parametrize("value", ["\u00b2", 10**23])
def test_chat_messages_rejects_bad_ids_with_400(tmp_path: Path, field: str, value: Any) -> None:
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal(owner=True)) as client:
        response = client.get("/api/chat/messages", params={field: value})
        assert response.status_code == 400


def test_p1_r2_3_chat_messages_rejects_more_than_4300_digits(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    huge = "9" * 4301
    with central_client(cfg, principal(owner=True)) as client:
        for field in ("after_id", "before_id"):
            response = client.get("/api/chat/messages", params={field: huge})
            assert response.status_code == 400, (field, response.status_code)
            assert "64 bits" in response.json()["detail"]
        # Los ceros a la izquierda no cuentan para el tope de 64 bits.
        padded = client.get("/api/chat/messages", params={"after_id": "0" * 4301 + "7"})
        assert padded.status_code == 200


def test_p1_r2_3_chat_read_rejects_more_than_4300_digits(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    huge = "9" * 4301
    with central_client(cfg, principal(owner=True)) as client:
        as_json = post(client, "/api/chat/read", {"last_id": huge})
        assert as_json.status_code == 400
        assert "64 bits" in as_json.json()["detail"]
        as_form = client.post(
            "/api/chat/read",
            content=f"last_id={huge}",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-CSRF-Token": CSRF,
            },
        )
        assert as_form.status_code == 400
        assert "64 bits" in as_form.json()["detail"]
        # Como número JSON también revienta antes de `_chat_id`: es 400.
        as_number = client.post(
            "/api/chat/read",
            content='{"last_id": ' + huge + "}",
            headers={"Content-Type": "application/json", "X-CSRF-Token": CSRF},
        )
        assert as_number.status_code == 400


def test_a_human_named_nexobot_cannot_hijack_the_mention(tmp_path: Path) -> None:
    cfg = make_central_config(
        tmp_path,
        central={
            "nexobot": {
                "enabled": True,
                "url": "http://127.0.0.1:9/v1/chat/completions",
                "model": "modelo-prueba",
                "timeout_seconds": 1,
            }
        },
    )
    audit.init_db(cfg.db_path)
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, PLAYER, "NexoBot", T0)
    from sgpanel.auditmodel import Actor

    users.grant(
        cfg.db_path, PLAYER, "chat.use", Actor(steam64=OWNER, session_id="", ip=""), T0, audit.writer,
        by_owner=True,
    )
    with central_client(cfg, principal(owner=True)) as client:
        client.app.state.central.store.apply_snapshot(
            snapshot_payload("nexo-1", players=[online_player(PLAYER, name="NexoBot")])
        )
        participants = client.get("/api/chat/participants").json()["participants"]
        assert participants[0]["id"] == BOT_ID

        message = post(client, "/api/chat/messages", {"text": "@NexoBot hola"}).json()["message"]
        assert message["mentions"] == [BOT_ID]
