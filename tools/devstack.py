"""Local 2.0 dev stack: one central and two agents on this machine, with fixture data.

Usage:
    python tools/devstack.py <work_dir> [--port 18600]

Builds `<work_dir>/central`, `<work_dir>/agent-a` and `<work_dir>/agent-b`
(each agent gets its own copy of `tests/fixtures` as its DayZ profile, a fresh
StorageLogger heartbeat and storage counts), writes the three `panel.toml`
files and the agent tokens, starts the three processes and prints a one-time
emergency login link for the central. Ctrl+C stops everything.

RCon points at an unused port, so kick/ban answer with an RCon error: that is
the expected round trip for a dev stack. Nothing here is meant for production.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OWNER = "76561190000000001"
SERVERS = [("nexo-1", "Nexo Chernarus", "agent-a"), ("nexo-2", "Nexo Livonia", "agent-b")]


def _heartbeat(profile: Path, state: str = "running") -> None:
    (profile / "StorageLogger").mkdir(parents=True, exist_ok=True)
    (profile / "StorageLogger" / "status.json").write_text(json.dumps({
        "schema": 1, "state": state, "seq": 400, "ts_utc": "2099-01-01T00:00:00Z", "uptime_s": 14400,
        "fps_avg": 58.3, "fps_min": 41, "players": 1, "identities": 1, "world": "chernarusplus",
        "interval_s": 10}), encoding="utf-8")


def _inventory_photo(profile: Path, steam64: str) -> None:
    """Foto de inventario sembrada donde la lee el agente (StorageLogger primero).

    Es la misma foto realista de los tests (`tests.fakemod.realistic_inventory`):
    manos con arma y cargador, las seis ranuras y una mochila con carga. Sin
    `StorageLogger/admin/status.json` el canal no está disponible, así que los
    botones de refresco salen apagados (en el devstack no hay mod).
    """
    sys.path.insert(0, str(REPO))
    from tests.fakemod import realistic_inventory

    target = profile / "StorageLogger" / "admin" / "snapshots" / f"{steam64}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    photo = realistic_inventory(steam64, name="Dev")
    target.write_text(json.dumps(photo, ensure_ascii=False), encoding="utf-8")


def _agent(
    work: Path,
    server_id: str,
    agent_id: str,
    central_port: int,
    health_port: int,
    *,
    seed_inventory: bool = False,
) -> tuple[Path, str]:
    home = work / agent_id
    profile = home / "profile"
    shutil.copytree(REPO / "tests" / "fixtures", profile, ignore=shutil.ignore_patterns("agent"))
    _heartbeat(profile)
    if seed_inventory:
        _inventory_photo(profile, OWNER)
    token = secrets.token_urlsafe(32)
    (home / "agent.token").write_text(token, encoding="utf-8")
    (home / "panel.toml").write_text(f"""[role]
mode = "agent"

[server]
bind = "127.0.0.1"
port = {health_port}
data_dir = "{(home / 'data').as_posix()}"

[auth]
mode = "steam"
owner_steam64 = ["{OWNER}"]

[dayz]
profile_dir = "{profile.as_posix()}"
players_db = "{(profile / 'players.db').as_posix()}"
adm_glob = "*.ADM"
server_dir = "{profile.as_posix()}"

[rcon]
host = "127.0.0.1"
port = 1
password = "dev-not-real"

[agent]
id = "{agent_id}"
central_url = "http://127.0.0.1:{central_port}"
token_file = "agent.token"
server_id = "{server_id}"
publish_seconds = 5
""", encoding="utf-8")
    return home / "panel.toml", hashlib.sha256(token.encode()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("work")
    parser.add_argument("--port", type=int, default=18600)
    parser.add_argument("--nexobot-url", default="", help="endpoint OpenAI-compatible (…/v1/chat/completions)")
    parser.add_argument("--nexobot-model", default="")
    # CFTools real (opcional): las credenciales salen de las variables de entorno que se nombran.
    parser.add_argument("--cftools-server-api-id", default="", help="UUID de CFTools para nexo-1")
    parser.add_argument("--cftools-banlist-id", default="", help="UUID de la banlist de CFTools")
    parser.add_argument("--cftools-app-env", default="CFTOOLS_APPLICATIONID")
    parser.add_argument("--cftools-secret-env", default="CFTOOLS_APPSECRET")
    args = parser.parse_args()
    work = Path(args.work).resolve()
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    agents = []
    for index, (server_id, _name, agent_id) in enumerate(SERVERS):
        toml, digest = _agent(
            work,
            server_id,
            agent_id,
            args.port,
            args.port + 1 + index,
            # BRIEF §2: el dueño de prueba tiene inventario en nexo-1.
            seed_inventory=server_id == "nexo-1",
        )
        agents.append((toml, agent_id, server_id, digest))

    central = work / "central"
    central.mkdir()
    nexobot = ""
    if args.nexobot_url:
        nexobot = (f'\n[central.nexobot]\nenabled = true\nurl = "{args.nexobot_url}"\n'
                   f'model = "{args.nexobot_model}"\n')
    cftools = ""
    if args.cftools_server_api_id:
        cftools = (f'\n[central.cftools]\nenabled = true\napplication_id_env = "{args.cftools_app_env}"\n'
                   f'secret_env = "{args.cftools_secret_env}"\nbanlist_id = "{args.cftools_banlist_id}"\n')

    def cf_line(server_id: str) -> str:
        if args.cftools_server_api_id and server_id == "nexo-1":
            return f'cftools_server_api_id = "{args.cftools_server_api_id}"\n'
        return ""

    servers = "".join(f'\n[[servers]]\nid = "{s}"\nname = "{n}"\nmap = "chernarusplus"\n{cf_line(s)}'
                      for s, n, _ in SERVERS)
    agent_rows = "".join(f'\n[[agents]]\nid = "{a}"\ntoken_sha256 = "{d}"\nservers = ["{s}"]\n' for _, a, s, d in agents)
    (central / "panel.toml").write_text(f"""[role]
mode = "central"

[server]
bind = "127.0.0.1"
port = {args.port}
data_dir = "{(central / 'data').as_posix()}"
public_url = "https://localhost:{args.port}"
trusted_proxies = ["127.0.0.1/32", "::1/128"]
tls = "proxy"

[auth]
mode = "steam"
owner_steam64 = ["{OWNER}"]
emergency_link = true
password_hash = ""

[central]
agent_stale_seconds = 30
command_wait_seconds = 15
{nexobot}{cftools}{servers}{agent_rows}""", encoding="utf-8")

    py = sys.executable
    procs = [subprocess.Popen([py, "-m", "sgpanel", "--config", str(central / "panel.toml")], cwd=REPO)]
    time.sleep(3)
    for toml, *_ in agents:
        procs.append(subprocess.Popen([py, "-m", "sgpanel", "--config", str(toml)], cwd=REPO))
    time.sleep(2)
    link = subprocess.run([py, "-m", "sgpanel", "emergency-link", "--config", str(central / "panel.toml")],
                          cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace")
    url = (link.stdout.strip().splitlines() or [""])[-1].replace("https://", "http://")
    print(f"central: http://127.0.0.1:{args.port}", flush=True)
    print(f"login:   {url}", flush=True)
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
