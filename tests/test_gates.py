"""Gates 3 y 5: fail-closed en arranque real y HTTPS con huella verificable."""

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

from sgpanel import tls
from sgpanel.auth import hash_password

from .conftest import FIXTURES, ROOT, free_port, wait_for_port

PASSWORD = "sgpanel-test-only"


def _write_cfg(tmp_path: Path, port: int, password_hash: str) -> Path:
    cfg = tmp_path / "panel.toml"
    cfg.write_text(
        "\n".join(
            [
                "[server]",
                'bind = "127.0.0.1"',
                f"port = {port}",
                f'data_dir = "{(tmp_path / "data").as_posix()}"',
                "",
                "[auth]",
                f'password_hash = "{password_hash}"',
                "max_failures = 5",
                "lockout_minutes = 15",
                "session_hours = 12",
                "",
                "[dayz]",
                f'profile_dir = "{FIXTURES.as_posix()}"',
                f'players_db = "{(FIXTURES / "players.db").as_posix()}"',
                'adm_glob = "*.ADM"',
                "",
                "[rcon]",
                'host = "127.0.0.1"',
                "port = 2306",
                'password = "test-rcon-not-real"',
                "",
                "[reset]",
                'mode = "pending"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    return cfg


def test_fail_closed_empty_password_hash_exit_nonzero(tmp_path: Path):
    cfg = _write_cfg(tmp_path, free_port(), "")
    proc = subprocess.run(
        [sys.executable, "-m", "sgpanel", "--config", str(cfg)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0  # gate 3: nunca sirve sin auth
    assert "password_hash" in proc.stderr


def test_real_https_startup_and_fingerprint(tmp_path: Path):
    port = free_port()
    cfg = _write_cfg(tmp_path, port, hash_password(PASSWORD))
    proc = subprocess.Popen(
        [sys.executable, "-m", "sgpanel", "--config", str(cfg)],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert wait_for_port(port, timeout=30), "el servidor no abrio el puerto"
        response = httpx.get(f"https://127.0.0.1:{port}/login", verify=False, timeout=10)
        assert response.status_code == 200  # gate 5: curl -k /login
        assert tls.cert_fingerprint(tmp_path / "data" / tls.CERT_FILE) in response.text
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate(timeout=15)
    match = re.search(r"SHA-256 fingerprint: ([0-9A-F:]+)", out)
    assert match, out
    # La huella impresa coincide con la del certificado (equivalente a openssl -fingerprint).
    assert match.group(1) == tls.cert_fingerprint(tmp_path / "data" / tls.CERT_FILE)
    assert (tmp_path / "data" / tls.FINGERPRINT_FILE).read_text().strip() == match.group(1)
    assert time.time()  # (marca de uso; el servidor ya esta cerrado)
