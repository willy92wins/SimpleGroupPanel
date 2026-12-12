"""Órdenes `fs_*` del agente (BRIEF v2.1 §1): raíz, enlaces, secretos y límites.

Un test por comportamiento del contrato:

- la raíz es `[dayz] server_dir` y `path` siempre es relativo;
- ni `..` que salga, ni rutas absolutas, de unidad o UNC;
- ni enlaces simbólicos ni junctions en ningún punto del camino;
- los ficheros con secretos no se listan, no se buscan y no se leen;
- los topes de `fs_list`, `fs_search` y `fs_read`;
- sin `server_dir` las tres órdenes fallan con el `detail` del contrato;
- no se puede pedir `fs_*` desde la API de usuarios (400);
- los resultados no se persisten en `agent_command_results`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import os
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.requests import Request

from sgpanel.agent import commands as agent_commands
from sgpanel.agent import fsops
from sgpanel.agent.commands import CommandExecutor
from sgpanel.agent.snapshot import iso_z
from sgpanel.central import commands as central_commands
from sgpanel.central import routes as central_routes
from sgpanel.central.commands import InvalidCommand

from .central_helpers import central_client, make_central_config, principal
from .conftest import make_config

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 11, 18, 0, 0, tzinfo=UTC).timestamp()
ISSUER = "76561190000000001"

SECRET_TEXT = "SECRETO-NO-DEBE-SALIR"

BLOCKED_NAMES = (
    "BEServer_x64.cfg",
    "serverDZ.cfg",
    "agent.token",
    "otro.token",
    "panel.toml",
    "panel.db",
    "panel.db-wal",
    "panel.db-shm",
    "datos.sqlite",
    ".env",
    "clave.pem",
    "clave.key",
)


_IDS = itertools.count(1)


def _command(kind: str, args: dict, *, cid: str | None = None, expires_in: float = 60.0) -> dict:
    return {
        "id": cid or f"c_fs_{next(_IDS):04d}",
        "kind": kind,
        "args": args,
        "issued_by": ISSUER,
        "issued_at": iso_z(NOW),
        "expires_at": iso_z(NOW + expires_in),
    }


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    base = tmp_path / "dayz"
    (base / "sub").mkdir(parents=True)
    (base / "nota.txt").write_text("hola mundo\nsegunda linea\n", encoding="utf-8")
    (base / "sub" / "otra.txt").write_text("HOLA desde sub\n", encoding="utf-8")
    return base


@pytest.fixture()
def executor(tmp_path: Path, root: Path) -> CommandExecutor:
    cfg = make_config(tmp_path, rcon_port=1)
    cfg.dayz.server_dir = root
    return CommandExecutor(cfg, clock=lambda: NOW, groups_reader=lambda: None)


# -- listar ----------------------------------------------------------------


def test_fs_list_lists_root_and_subdir(executor: CommandExecutor) -> None:
    result = executor.handle(_command("fs_list", {"path": ""}))

    assert result["ok"] is True, result
    assert result["detail"] == ""
    entries = {entry["name"]: entry for entry in result["data"]["entries"]}
    assert set(entries) == {"nota.txt", "sub"}
    assert entries["sub"]["type"] == "dir"
    assert entries["nota.txt"]["type"] == "file"
    assert entries["nota.txt"]["size"] > 0
    assert entries["nota.txt"]["modified"] > 0
    assert result["data"]["truncated"] is False

    sub = executor.handle(_command("fs_list", {"path": "sub"}))
    assert [entry["name"] for entry in sub["data"]["entries"]] == ["otra.txt"]


def test_relative_dotdot_that_stays_inside_the_root_is_allowed(executor: CommandExecutor) -> None:
    result = executor.handle(_command("fs_read", {"path": "sub/../nota.txt"}))

    assert result["ok"] is True, result
    assert result["data"]["text"].startswith("hola mundo")
    assert result["data"]["path"] == "nota.txt"


# -- escapes ---------------------------------------------------------------


def test_paths_that_escape_the_root_are_rejected(tmp_path: Path, executor: CommandExecutor) -> None:
    outside = tmp_path / "secreto-fuera.txt"
    outside.write_text(SECRET_TEXT, encoding="utf-8")

    for path in (
        "../secreto-fuera.txt",
        str(outside),
        "/etc/passwd",
        "C:/Windows/win.ini",
        "C:secreto-fuera.txt",
        "//servidor/compartido/x.txt",
        "\\\\servidor\\compartido\\x.txt",
    ):
        result = executor.handle(_command("fs_list", {"path": path}))
        assert result["ok"] is False, path
        assert result["detail"] in (fsops.DETAIL_OUTSIDE, fsops.DETAIL_NOT_FOUND), (path, result)


def test_absolute_and_unc_are_rejected_by_fs_read_and_search(executor: CommandExecutor) -> None:
    for kind, args in (
        ("fs_read", {"path": "/etc/passwd"}),
        ("fs_search", {"path": "\\\\host\\share", "text": "x", "glob": "*"}),
    ):
        result = executor.handle(_command(kind, args))
        assert result["ok"] is False
        assert result["detail"] in (fsops.DETAIL_OUTSIDE, fsops.DETAIL_NOT_FOUND)


def _make_link_or_junction(link: Path, target: Path) -> str:
    """Crea un enlace (symlink o junction) o devuelve el motivo para `skip`."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except (OSError, NotImplementedError):
        pass
    if sys.platform.startswith("win"):
        try:
            completed = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            completed = None
        if completed is not None and completed.returncode == 0 and link.exists():
            return "junction"
    pytest.skip("el sistema no permite crear enlaces simbólicos ni junctions")
    raise AssertionError("inalcanzable")  # pragma: no cover


def test_symlink_or_junction_is_never_followed(tmp_path: Path, root: Path, executor: CommandExecutor) -> None:
    outside = tmp_path / "fuera"
    outside.mkdir()
    (outside / "secreto.txt").write_text(SECRET_TEXT, encoding="utf-8")
    link = root / "enlace"
    kind = _make_link_or_junction(link, outside)

    listed = executor.handle(_command("fs_list", {"path": ""}))
    assert listed["ok"] is True
    names = {entry["name"] for entry in listed["data"]["entries"]}
    assert "enlace" not in names, f"la junction/symlink ({kind}) apareció al listar"

    through = executor.handle(_command("fs_list", {"path": "enlace"}))
    assert through["ok"] is False
    assert through["detail"] == fsops.DETAIL_LINK

    read = executor.handle(_command("fs_read", {"path": "enlace/secreto.txt"}))
    assert read["ok"] is False
    assert read["detail"] in (fsops.DETAIL_LINK, fsops.DETAIL_OUTSIDE)
    assert SECRET_TEXT not in str(read)


# -- secretos --------------------------------------------------------------


def _write_blocked(root: Path) -> None:
    for name in BLOCKED_NAMES:
        (root / name).write_text(SECRET_TEXT, encoding="utf-8")
    nested = root / "sub"
    for name in ("BEServer_activo.cfg", "SERVERDZ_1.cfg", "panel.TOML", ".ENV"):
        (nested / name).write_text(SECRET_TEXT, encoding="utf-8")


def test_secrets_are_not_listed(root: Path, executor: CommandExecutor) -> None:
    _write_blocked(root)
    result = executor.handle(_command("fs_list", {"path": ""}))

    assert result["ok"] is True, result
    names = {entry["name"].lower() for entry in result["data"]["entries"]}
    for name in BLOCKED_NAMES:
        assert name.lower() not in names, name
    nested = executor.handle(_command("fs_list", {"path": "sub"}))
    nested_names = {entry["name"].lower() for entry in nested["data"]["entries"]}
    assert "beserver_activo.cfg" not in nested_names
    assert "serverdz_1.cfg" not in nested_names
    assert "panel.toml" not in nested_names
    assert ".env" not in nested_names


def test_secrets_are_not_found_by_search(root: Path, executor: CommandExecutor) -> None:
    _write_blocked(root)
    result = executor.handle(_command("fs_search", {"path": "", "text": SECRET_TEXT, "glob": "*"}))

    assert result["ok"] is True, result
    assert result["data"]["matches"] == []


def test_secrets_cannot_be_read(root: Path, executor: CommandExecutor) -> None:
    _write_blocked(root)
    for name in BLOCKED_NAMES:
        result = executor.handle(_command("fs_read", {"path": name}))
        assert result["ok"] is False, name
        assert result["detail"] == fsops.DETAIL_PROTECTED, (name, result)
    for name in ("sub/BEServer_activo.cfg", "sub/SERVERDZ_1.cfg", "sub/panel.TOML", "sub/.ENV"):
        result = executor.handle(_command("fs_read", {"path": name}))
        assert result["ok"] is False
        assert result["detail"] == fsops.DETAIL_PROTECTED, (name, result)


def test_blocked_patterns_are_case_insensitive() -> None:
    for name in ("BEServer_x64.cfg", "beserver_x64.cfg", "SERVERDZ.CFG", "Agent.Token", "PANEL.TOML"):
        assert fsops.is_blocked_name(name) is True, name
    # Los sufijos sobre una config protegida también se bloquean (copias).
    for name in ("beserver.cfg.txt", "panel.toml.example", "panel.toml.bak", ".env.local"):
        assert fsops.is_blocked_name(name) is True, name
    for name in ("nota.txt", "mapa.cfg", "server.cfg"):
        assert fsops.is_blocked_name(name) is False, name


def test_any_toml_config_is_blocked_not_only_panel_toml() -> None:
    # Un central de prueba o una copia (panel.test.toml, agente-2.toml) lleva la
    # contraseña de RCon igual que panel.toml; DayZ no usa TOML.
    for name in ("panel.test.toml", "panel-agent2.toml", "agente.TOML", "panel.toml.bak.toml"):
        assert fsops.is_blocked_name(name) is True, name

# -- límites ---------------------------------------------------------------


def test_fs_read_limits_and_continuation(tmp_path: Path, root: Path, executor: CommandExecutor) -> None:
    big = root / "grande.txt"
    big.write_text("x" * 100_000, encoding="utf-8")

    default = executor.handle(_command("fs_read", {"path": "grande.txt"}))
    assert default["ok"] is True, default
    assert len(default["data"]["text"]) == fsops.MAX_READ_BYTES == 65_536
    assert default["data"]["size"] == 100_000
    assert default["data"]["eof"] is False
    assert default["data"]["next_offset"] == 65_536

    rest = executor.handle(
        _command("fs_read", {"path": "grande.txt", "offset": 65_536, "limit": 65_536})
    )
    assert rest["ok"] is True, rest
    assert rest["data"]["eof"] is True
    assert len(rest["data"]["text"]) == 100_000 - 65_536

    too_much = executor.handle(_command("fs_read", {"path": "grande.txt", "limit": 65_537}))
    assert too_much["ok"] is False
    assert too_much["detail"] == "bad_args"
    zero = executor.handle(_command("fs_read", {"path": "grande.txt", "limit": 0}))
    assert zero["detail"] == "bad_args"


def test_fs_list_caps_at_500_entries(root: Path, executor: CommandExecutor) -> None:
    many = root / "muchos"
    many.mkdir()
    for index in range(fsops.MAX_LIST_ENTRIES + 1):
        (many / f"f{index:03d}.txt").write_text("", encoding="utf-8")

    result = executor.handle(_command("fs_list", {"path": "muchos"}))

    assert result["ok"] is True, result
    assert result["data"]["count"] == fsops.MAX_LIST_ENTRIES == 500
    assert result["data"]["truncated"] is True


def test_fs_search_caps_at_200_matches(root: Path, executor: CommandExecutor) -> None:
    lines = "\n".join(f"linea {index} needle" for index in range(250))
    (root / "muchas.txt").write_text(lines, encoding="utf-8")

    result = executor.handle(_command("fs_search", {"path": "", "text": "NEEDLE", "glob": "*.txt"}))

    assert result["ok"] is True, result
    assert result["data"]["count"] == fsops.MAX_SEARCH_MATCHES == 200
    assert result["data"]["truncated"] is True
    assert result["data"]["reason"] == "limit"
    first = result["data"]["matches"][0]
    assert first["path"] == "muchas.txt"
    assert first["line"] == 1
    assert "needle" in first["text"]


def test_fs_search_reports_timeout(root: Path, executor: CommandExecutor, monkeypatch) -> None:
    monkeypatch.setattr(fsops, "SEARCH_TIMEOUT_SECONDS", -1.0)
    (root / "algo.txt").write_text("needle\n", encoding="utf-8")

    result = executor.handle(_command("fs_search", {"path": "", "text": "needle"}))

    assert result["ok"] is True, result
    assert result["data"]["truncated"] is True
    assert result["data"]["reason"] == "timeout"


def test_fs_search_skips_binaries_big_files_and_other_globs(root: Path, executor: CommandExecutor, monkeypatch) -> None:
    (root / "binario.dat").write_bytes(b"\x00\x01needle\x00")
    (root / "enorme.log").write_text("needle\n" * 20, encoding="utf-8")
    (root / "texto.txt").write_text("needle\n", encoding="utf-8")
    monkeypatch.setattr(fsops, "MAX_SEARCH_FILE_BYTES", 10)

    result = executor.handle(_command("fs_search", {"path": "", "text": "needle", "glob": "*"}))

    assert result["ok"] is True, result
    paths = {match["path"] for match in result["data"]["matches"]}
    assert paths == {"texto.txt"}

    filtered = executor.handle(
        _command("fs_search", {"path": "", "text": "needle", "glob": "*.log"})
    )
    assert filtered["data"]["matches"] == []


# -- configuración y validación -------------------------------------------


def test_without_server_dir_all_three_fail(tmp_path: Path) -> None:
    cfg = make_config(tmp_path, rcon_port=1)
    cfg.dayz.server_dir = None
    executor = CommandExecutor(cfg, clock=lambda: NOW, groups_reader=lambda: None)

    for kind, args in (
        ("fs_list", {"path": ""}),
        ("fs_search", {"path": "", "text": "x"}),
        ("fs_read", {"path": "nota.txt"}),
    ):
        result = executor.handle(_command(kind, args))
        assert result["ok"] is False
        assert result["detail"] == "server_dir no configurado"


def test_optional_args_have_contract_defaults() -> None:
    search = central_commands.validate_args("fs_search", {"path": "", "text": "x"})
    assert search == {"path": "", "text": "x", "glob": "*"}
    read = central_commands.validate_args("fs_read", {"path": "a.txt"})
    assert read["offset"] == 0 and read["limit"] == 65536
    with pytest.raises(InvalidCommand):
        central_commands.validate_args("fs_read", {"path": "a.txt", "limit": 65_537})
    with pytest.raises(InvalidCommand):
        central_commands.validate_args("fs_search", {"path": "", "text": ""})


def test_check_config_validates_server_dir(tmp_path: Path, monkeypatch) -> None:
    from sgpanel.__main__ import main

    missing = tmp_path / "no-existe"
    text = (
        '[server]\nbind = "127.0.0.1"\ndata_dir = "./data"\n'
        '[auth]\npassword_hash = "$argon2id$v=19$m=1,t=1,p=1$x$y"\n'
        f'[dayz]\nprofile_dir = "."\nserver_dir = "{missing.as_posix()}"\n'
    )
    path = tmp_path / "panel.toml"
    path.write_text(text, encoding="utf-8")

    assert main(["check-config", "--config", str(path)]) == 2

    existing = tmp_path / "dayz"
    existing.mkdir()
    path.write_text(text.replace(missing.as_posix(), existing.as_posix()), encoding="utf-8")
    assert main(["check-config", "--config", str(path)]) == 0


# -- interfaz de usuarios y persistencia ----------------------------------


def test_fs_orders_cannot_be_requested_from_the_users_api(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    who = principal("players.kick", "players.ban", steam64="76561190000000001")

    with central_client(cfg, who) as client:
        app = client.app
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/servers/nexo-1/commands",
                "headers": [],
                "query_string": b"",
                "app": app,
            }
        )
        for kind, args in (
            ("fs_list", {"path": ""}),
            ("fs_search", {"path": "", "text": "x"}),
            ("fs_read", {"path": "a.txt"}),
        ):
            with pytest.raises(Exception) as caught:
                asyncio.run(central_routes._run_command(request, "nexo-1", kind, args, who))
            assert getattr(caught.value, "status_code", None) == 400, kind

        central = app.state.central
        assert central.commands._commands == {}, "la orden fs_* llegó a la cola del central"


def test_fs_results_are_not_persisted_but_are_deduplicated(
    tmp_path: Path, root: Path
) -> None:
    import sqlite3

    cfg = make_config(tmp_path, rcon_port=1)
    cfg.dayz.server_dir = root
    executor = CommandExecutor(cfg, clock=lambda: NOW, groups_reader=lambda: None)
    command = _command("fs_list", {"path": ""})

    first = executor.handle(command)
    assert first["ok"] is True, first

    conn = sqlite3.connect(str(cfg.db_path))
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'agent_command_results'"
        ).fetchone()
        rows = conn.execute("SELECT COUNT(*) FROM agent_command_results").fetchone()[0] if table else 0
    finally:
        conn.close()
    assert rows == 0, "un resultado de fs_* se persistió en agent_command_results"

    # El dedup en memoria sí vale: el fichero desaparece y la orden repetida devuelve lo mismo.
    (root / "nota.txt").unlink()
    second = executor.handle(command)
    assert second == first
    assert len(executor) == 1
    assert agent_commands.NO_PERSIST_KINDS == frozenset({"fs_list", "fs_search", "fs_read"})
