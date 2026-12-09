"""Prueba en vivo de `tools/e2e_admin_live.py`.

El script se ejecuta como subproceso contra un perfil temporal (copia de los
fixtures con dos grupos) y un mod falso que sondea en un hilo, reutilizando el
`FakeMod` de `tests/fakemod.py`.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from sgpanel.sources.groups import adler32_digest

from .conftest import FIXTURES, ROOT
from .fakemod import FakeMod

TOOL = ROOT / "tools" / "e2e_admin_live.py"

GID_A = "grp_167104_167104_96732_000001"
GID_B = "grp_167104_167104_96732_000002"
STEAM_A = "76561190000000001"
STEAM_B = "76561190000000002"

HAPPY_STEPS = [
    {"op": "remove", "group_id": GID_A, "steam64": STEAM_A, "expect": "ok"},
    {"op": "dissolve", "group_id": GID_B, "confirm_name": "Beta", "expect": "ok"},
    # Después del remove, STEAM_A ya no es miembro: el panel debe rechazarlo con 404.
    {"op": "remove", "group_id": GID_A, "steam64": STEAM_A, "expect_http": 404},
]
HAPPY_FINAL = {GID_A: [], GID_B: None}


# -- groups.json v2 (lo que reescribe el mod) --------------------------------


def _groups_path(profile: Path) -> Path:
    nested = profile / "SimpleGroup"
    directory = nested if nested.is_dir() else profile
    return directory / "groups.json"


def write_groups(profile: Path, groups: dict[str, dict]) -> None:
    """Escribe `groups.json` en el formato v2 del mod (envelope + digest)."""

    def group_doc(group_id: str, spec: dict) -> dict:
        members = [
            {"m_PlayerUID": uid, "m_PlayerName": f"Jugador {uid[-2:]}", "m_JoinTimestamp": 167104}
            for uid in spec["members"]
        ]
        return {
            "m_GroupID": group_id,
            "m_GroupName": spec["name"],
            "m_LeaderUID": members[0]["m_PlayerUID"] if members else "",
            "m_Members": members,
            "m_Tier": 1,
            "m_DeployedCount": 0,
            "m_GardenPlotCount": 0,
            "m_FlagPosition": [0.0, 0.0, 0.0],
        }

    payload = json.dumps(
        {"m_Version": 1, "m_Groups": [group_doc(group_id, spec) for group_id, spec in groups.items()]},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    payload_bytes = payload.encode("utf-8")
    envelope = {
        "m_Version": 2,
        "m_ExpectedGroups": len(groups),
        "m_Digest": adler32_digest(payload_bytes),
        "m_PayloadBytes": len(payload_bytes),
        "m_PayloadParts": [payload],
    }
    path = _groups_path(profile)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(envelope, ensure_ascii=False, indent=4), encoding="utf-8")
    os.replace(temporary, path)


# -- mod falso sondeando en un hilo -----------------------------------------


class PersistingFakeMod(FakeMod):
    """El cambio queda en `groups.json` antes de publicar el outbox (como el mod)."""

    def _execute(self, path: Path, order_id: str) -> tuple[str, str, dict | None]:
        code, detail, data = super()._execute(path, order_id)
        write_groups(self.profile, self.groups)
        return code, detail, data


class ModLoop(threading.Thread):
    """Sondea el inbox cada `interval` segundos mientras el test lo deje vivo."""

    def __init__(self, profile: Path, groups: dict[str, dict], poll: int = 1, interval: float = 0.2):
        super().__init__(daemon=True)
        self.mod = PersistingFakeMod(profile, groups=groups, poll=poll)
        self.interval = interval
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.is_set():
            self.mod.poll_once()
            self._stop_event.wait(self.interval)

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=5)


# -- utilidades --------------------------------------------------------------


@pytest.fixture
def live_profile(tmp_path: Path) -> Path:
    """Copia de los fixtures con dos grupos controlados (nunca el original)."""
    profile = tmp_path / "profile"
    profile.mkdir()
    for name in ("groups.json", "vehicles.json", "config.json", "sample.ADM"):
        shutil.copy2(FIXTURES / name, profile / name)
    write_groups(
        profile,
        {
            GID_A: {"name": "Alfa", "members": [STEAM_A]},
            GID_B: {"name": "Beta", "members": [STEAM_B]},
        },
    )
    return profile


def write_plan(tmp_path: Path, steps: list[dict], final_groups: dict | None = None) -> Path:
    plan: dict = {"steps": steps}
    if final_groups is not None:
        plan["final_groups"] = final_groups
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return path


def run_tool(profile: Path, plan: Path, report: Path, *, timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--profile-dir",
            str(profile),
            "--plan",
            str(plan),
            "--timeout",
            str(timeout),
            "--report",
            str(report),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def assert_panel_stopped(port: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not _port_open(port):
            return
        time.sleep(0.1)
    raise AssertionError(f"el panel sigue escuchando en 127.0.0.1:{port}")


def inbox_files(profile: Path) -> list[Path]:
    directories = [profile / "admin" / "inbox", profile / "SimpleGroup" / "admin" / "inbox"]
    return [item for directory in directories if directory.is_dir() for item in directory.glob("*.json")]


def two_groups() -> dict[str, dict]:
    return {
        GID_A: {"name": "Alfa", "members": [STEAM_A]},
        GID_B: {"name": "Beta", "members": [STEAM_B]},
    }


# -- tests -------------------------------------------------------------------


def test_happy_plan_exit_zero(tmp_path: Path, live_profile: Path):
    loop = ModLoop(live_profile, two_groups())
    loop.start()
    try:
        plan = write_plan(tmp_path, HAPPY_STEPS, HAPPY_FINAL)
        report_path = tmp_path / "report.json"
        result = run_tool(live_profile, plan, report_path)

        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["ok"] is True and report["exit_code"] == 0
        assert report["channel"]["alive"] is True

        steps = report["steps"]
        assert [step["passed"] for step in steps] == [True, True, True], json.dumps(steps, indent=2)
        assert steps[0]["final"]["status"] == "ok" and steps[0]["final"]["result"] == "ok"
        assert steps[1]["final"]["status"] == "ok" and steps[1]["final"]["result"] == "ok"
        assert steps[2]["expect_http"] == 404 and steps[2]["http_status"] == 404
        assert steps[0]["order_id"] and steps[1]["order_id"]

        assert report["final_groups"]["passed"] is True
        assert report["audit"]["passed"] is True
        assert len(report["audit"]["checks"]) == 2
        assert all(check["closed"] == 1 for check in report["audit"]["checks"])

        # El panel no queda vivo y el inbox quedó vacío (el mod procesó todo).
        assert report["panel"]["terminated"] is True
        assert_panel_stopped(report["panel"]["port"])
        assert inbox_files(live_profile) == []
    finally:
        loop.stop()


def test_dead_channel_exits_nonzero_with_reason_and_no_inbox(tmp_path: Path, live_profile: Path):
    plan = write_plan(tmp_path, HAPPY_STEPS, HAPPY_FINAL)
    report_path = tmp_path / "report.json"
    result = run_tool(live_profile, plan, report_path)

    assert result.returncode in (1, 2), result.stdout + result.stderr
    combined = result.stdout + result.stderr
    assert "canal" in combined.lower()

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert report["channel"]["alive"] is False
    assert report["channel"]["reason"]
    assert "canal" in str(report["error"]).lower()
    assert inbox_files(live_profile) == []
    assert report["panel"]["terminated"] is True
    assert_panel_stopped(report["panel"]["port"])


def test_final_groups_mismatch_exit_one(tmp_path: Path, live_profile: Path):
    loop = ModLoop(live_profile, two_groups())
    loop.start()
    try:
        plan = write_plan(tmp_path, HAPPY_STEPS, {GID_A: [STEAM_B], GID_B: None})
        report_path = tmp_path / "report.json"
        result = run_tool(live_profile, plan, report_path)

        assert result.returncode == 1, result.stdout + result.stderr
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["ok"] is False
        assert all(step["passed"] for step in report["steps"])
        assert report["final_groups"]["passed"] is False
        mismatched = [check for check in report["final_groups"]["checks"] if not check["passed"]]
        assert mismatched and mismatched[0]["group_id"] == GID_A

        # También en el camino de fallo el panel se para.
        assert report["panel"]["terminated"] is True
        assert_panel_stopped(report["panel"]["port"])
    finally:
        loop.stop()


def test_panel_process_not_left_alive_after_run(tmp_path: Path, live_profile: Path):
    """Comprueba explícitamente que no queda panel vivo tras un fallo de canal."""
    plan = write_plan(tmp_path, HAPPY_STEPS, HAPPY_FINAL)
    report_path = tmp_path / "report.json"
    result = run_tool(live_profile, plan, report_path)
    assert result.returncode == 1

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["panel"]["started"] is True
    assert report["panel"]["pid"]
    assert report["panel"]["terminated"] is True
    assert_panel_stopped(report["panel"]["port"])
