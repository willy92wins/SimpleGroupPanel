#!/usr/bin/env python3
"""Prueba en vivo (E2E) del canal de admin panel -> mod (V1.5).

Uso:

    python tools/e2e_admin_live.py --profile-dir <carpeta -profiles=> \\
        --plan <plan.json> [--timeout 120] [--report <salida.json>]

Arranca el panel real (`python -m sgpanel`) por HTTPS con una configuración
temporal (data_dir, certificado y contraseña propios), inicia sesión como un
navegador (cookie de sesión + token CSRF), ejecuta los pasos del plan y
comprueba el estado final de `groups.json` y la auditoría del panel.

Códigos de salida:

    0  todo casa (pasos, grupos finales y auditoría)
    1  algo no casa (o el canal no está vivo)
    2  no se pudo ni arrancar el panel ni iniciar sesión

El plan es JSON:

    {"steps": [
        {"op": "remove", "group_id": "grp_x", "steam64": "7656119...", "expect": "ok"},
        {"op": "dissolve", "group_id": "grp_y", "confirm_name": "Nombre", "expect": "ok"},
        {"op": "remove", "group_id": "grp_x", "steam64": "7656119...", "expect_http": 404}
    ],
     "final_groups": {"grp_x": ["7656119..."], "grp_y": null}}

`expect` es el `status` final de `GET /api/orders/{id}` (`ok`, `error`, ...);
si se da `expect_result`, además el `m_Result`. `expect_http` comprueba solo el
código del POST (no sondea). `final_groups` se relee del `groups.json` real con
el lector del panel; `null` = el grupo ya no existe.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # permite `import sgpanel` aunque se lance por ruta
    sys.path.insert(0, str(ROOT))

from sgpanel.auth import hash_password  # noqa: E402
from sgpanel.sources import groups as groups_source  # noqa: E402

POLL_INTERVAL = 1.0
STARTUP_TIMEOUT = 40.0
REQUEST_TIMEOUT = 15.0
SESSION_COOKIE = "sgp_session"
CSRF_COOKIE = "sgp_csrf"

# Estados de `GET /api/orders/{id}` que ya no cambian para esta prueba.
FINAL_STATES = ("ok", "error", "cancelled", "unknown")


class E2EError(Exception):
    """Fallo que aborta la prueba con un código de salida concreto."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


# -- HTTP mínimo (urllib + ssl sin verificar, certificado local autofirmado) ---


class _Response:
    __slots__ = ("status", "body", "headers")

    def __init__(self, status: int, body: bytes, headers: dict[str, str]):
        self.status = status
        self.body = body
        self.headers = headers

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise E2EError(f"respuesta no es JSON: {exc}") from exc


class Browser:
    """Cliente HTTP con cookies y CSRF, como un navegador contra el panel."""

    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPCookieProcessor(self.jar),
        )

    def cookie(self, name: str) -> str:
        for item in self.jar:
            if item.name == name:
                return item.value or ""
        return ""

    def request(
        self,
        method: str,
        path: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = REQUEST_TIMEOUT,
    ) -> _Response:
        url = self.base + path
        request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                return _Response(response.status, response.read(), dict(response.headers))
        except urllib.error.HTTPError as exc:  # 4xx/5xx: es una respuesta, no un fallo de red
            return _Response(exc.code, exc.read(), dict(exc.headers))
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise E2EError(f"{method} {path}: {reason}") from exc

    def get_json(self, path: str) -> tuple[_Response, Any]:
        response = self.request("GET", path)
        if response.status != 200:
            raise E2EError(f"GET {path}: HTTP {response.status}: {_snippet(response.body)}")
        return response, response.json()

    def post_json(self, path: str, payload: dict[str, Any]) -> _Response:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-CSRF-Token": self.cookie(CSRF_COOKIE)}
        return self.request("POST", path, data=data, headers=headers)


def _snippet(raw: bytes, limit: int = 300) -> str:
    try:
        text = raw.decode("utf-8", errors="replace").strip()
    except Exception:  # pragma: no cover - defensivo
        return repr(raw[:limit])
    return text[:limit]


# -- arranque del panel ------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _write_panel_toml(
    path: Path, *, port: int, data_dir: Path, profile_dir: Path, password_hash: str
) -> None:
    lines = [
        "[server]",
        'bind = "127.0.0.1"',
        f"port = {port}",
        f'data_dir = "{data_dir.as_posix()}"',
        "",
        "[auth]",
        f'password_hash = "{password_hash}"',
        "max_failures = 5",
        "lockout_minutes = 15",
        "session_hours = 12",
        "",
        "[dayz]",
        f'profile_dir = "{profile_dir.as_posix()}"',
        'adm_glob = "*.ADM"',
        "",
        "[rcon]",
        # RCon no se usa en esta prueba: puerto sin servidor y timeout corto para
        # que /api/state no se demore. Que no impida arrancar.
        'host = "127.0.0.1"',
        "port = 1",
        'password = "e2e-not-used"',
        "timeout = 0.2",
        "",
        "[reset]",
        'mode = "pending"',
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def _tail(path: Path, lines: int = 40) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(sin log)"
    return "\n".join(text.splitlines()[-lines:])


def _wait_startup(proc: subprocess.Popen, port: int, log_path: Path) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise E2EError(
                f"el panel terminó durante el arranque (código {proc.returncode}):\n{_tail(log_path)}",
                2,
            )
        if _port_open(port):
            return
        time.sleep(0.1)
    raise E2EError(f"el panel no abrió 127.0.0.1:{port} en {STARTUP_TIMEOUT:.0f} s", 2)


def _stop(proc: subprocess.Popen | None) -> bool:
    """Para el panel sí o sí. True si al volver no queda vivo."""
    if proc is None:
        return True
    if proc.poll() is not None:
        return True
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - sistema raro
            return proc.poll() is not None
    return True


# -- sesión ------------------------------------------------------------------


def _login(browser: Browser, password: str) -> None:
    browser.request("GET", "/login")
    csrf = browser.cookie(CSRF_COOKIE)
    if not csrf:
        raise E2EError("GET /login no entregó la cookie CSRF", 2)
    body = urllib.parse.urlencode({"password": password, "csrf_token": csrf}).encode("utf-8")
    response = browser.request(
        "POST",
        "/login",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    if not browser.cookie(SESSION_COOKIE):
        raise E2EError(f"login falló (HTTP {response.status}): {_snippet(response.body, 200)}", 2)


def _check_channel(browser: Browser, report: dict[str, Any]) -> None:
    _response, state = browser.get_json("/api/state")
    channel = state.get("admin_channel") if isinstance(state, dict) else None
    if not isinstance(channel, dict):
        raise E2EError("/api/state no trae admin_channel")
    report["channel"] = channel
    if not channel.get("alive"):
        reason = channel.get("reason") or "(sin motivo)"
        raise E2EError(f"canal de admin no vivo: {reason}", 1)


# -- pasos -------------------------------------------------------------------


def _step_path(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    op = raw.get("op")
    group_id = str(raw.get("group_id") or "")
    quoted_group = urllib.parse.quote(group_id, safe="")
    if op == "remove":
        steam = urllib.parse.quote(str(raw.get("steam64") or ""), safe="")
        return f"/api/groups/{quoted_group}/members/{steam}/remove", {}
    if op == "dissolve":
        return f"/api/groups/{quoted_group}/dissolve", {"confirm_name": raw.get("confirm_name")}
    raise E2EError(f"op desconocida: {op!r} (usa 'remove' o 'dissolve')")


def _poll_order(
    browser: Browser, order_id: str, timeout: float, step: dict[str, Any]
) -> tuple[dict[str, Any], bool]:
    """Sondea `GET /api/orders/{id}` cada segundo hasta estado final o `timeout`."""
    started = time.monotonic()
    deadline = started + timeout
    polls = 0
    while True:
        polls += 1
        _response, doc = browser.get_json(f"/api/orders/{order_id}")
        if not isinstance(doc, dict):
            raise E2EError(f"GET /api/orders/{order_id} no devolvió un objeto")
        status = doc.get("status")
        if status in FINAL_STATES:
            step["polls"] = polls
            step["timings"]["poll_seconds"] = round(time.monotonic() - started, 3)
            return doc, False
        if time.monotonic() >= deadline:
            step["polls"] = polls
            step["timings"]["poll_seconds"] = round(time.monotonic() - started, 3)
            return doc, True
        time.sleep(POLL_INTERVAL)


def _execute_step(
    browser: Browser, raw: dict[str, Any], timeout: float, step: dict[str, Any]
) -> None:
    path, payload = _step_path(raw)
    step["request"] = {"method": "POST", "path": path, "body": payload}

    posted = time.monotonic()
    response = browser.post_json(path, payload)
    step["timings"]["post_seconds"] = round(time.monotonic() - posted, 3)
    step["http_status"] = response.status

    if "expect_http" in raw:
        expected = int(raw["expect_http"])
        step["expect_http"] = expected
        step["passed"] = response.status == expected
        if not step["passed"]:
            step["error"] = f"HTTP {response.status}, se esperaba {expected}: {_snippet(response.body, 200)}"
        return

    if response.status != 202:
        step["passed"] = False
        step["error"] = f"HTTP {response.status} al encolar: {_snippet(response.body, 200)}"
        return

    queued = response.json()
    order_id = str(queued.get("order_id") or "")
    if not order_id:
        step["passed"] = False
        step["error"] = "el POST 202 no devolvió order_id"
        return
    step["order_id"] = order_id

    final, timed_out = _poll_order(browser, order_id, timeout, step)
    step["final"] = {
        "status": final.get("status"),
        "result": final.get("result"),
        "detail": final.get("detail"),
    }
    expect = raw.get("expect", "ok")
    expect_result = raw.get("expect_result")
    step["expect"] = expect
    if expect_result is not None:
        step["expect_result"] = expect_result

    matches = final.get("status") == expect and (
        expect_result is None or final.get("result") == expect_result
    )
    if timed_out:
        step["error"] = (
            f"timeout de {timeout:.0f} s esperando estado final (último: {final.get('status')!r})"
        )
    elif not matches:
        step["error"] = (
            f"estado {final.get('status')!r} (m_Result {final.get('result')!r}), "
            f"se esperaba {expect!r}"
            + (f" / {expect_result!r}" if expect_result is not None else "")
        )
    step["passed"] = bool(matches and not timed_out)


def _run_steps(
    browser: Browser, plan: dict[str, Any], timeout: float, report: dict[str, Any]
) -> list[str]:
    accepted: list[str] = []
    for index, raw in enumerate(plan.get("steps", []), start=1):
        step: dict[str, Any] = {
            "index": index,
            "op": raw.get("op") if isinstance(raw, dict) else None,
            "passed": False,
            "timings": {},
        }
        started = time.monotonic()
        try:
            if not isinstance(raw, dict):
                raise E2EError(f"paso {index} no es un objeto JSON")
            _execute_step(browser, raw, timeout, step)
        except E2EError as exc:
            step["passed"] = False
            step["error"] = str(exc)
        step["timings"]["total_seconds"] = round(time.monotonic() - started, 3)
        report["steps"].append(step)
        if step.get("order_id"):
            accepted.append(str(step["order_id"]))
    return accepted


# -- comprobaciones finales ---------------------------------------------------


def _check_final_groups(
    profile_dir: Path, expected: Any, report: dict[str, Any]
) -> bool:
    entry: dict[str, Any] = {"expected": expected, "checks": [], "passed": True}
    coherence = groups_source.read_groups(profile_dir)
    if not coherence.readable:
        entry["passed"] = False
        entry["error"] = f"groups.json no legible: {coherence.error}"
        report["final_groups"] = entry
        return False

    actual: dict[str, list[str]] = {}
    for group in coherence.groups:
        actual[group.id] = [member.uid for member in group.members]

    if isinstance(expected, dict):
        for group_id, wanted in expected.items():
            have = actual.get(group_id)
            if wanted is None:
                matches = have is None
            elif not isinstance(wanted, list) or have is None:
                matches = False
            else:
                matches = sorted(str(uid) for uid in wanted) == sorted(have)
            entry["checks"].append(
                {"group_id": group_id, "expected": wanted, "actual": have, "passed": matches}
            )
            if not matches:
                entry["passed"] = False
    else:
        entry["passed"] = False
        entry["error"] = "final_groups del plan no es un objeto"

    report["final_groups"] = entry
    return bool(entry["passed"])


def _check_audit(browser: Browser, accepted: list[str], report: dict[str, Any]) -> bool:
    _response, doc = browser.get_json("/api/audit?limit=1000")
    entries = doc.get("entries") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        raise E2EError("/api/audit no devolvió 'entries'")

    checks: list[dict[str, Any]] = []
    for order_id in accepted:
        closed = [
            item
            for item in entries
            if isinstance(item, dict)
            and order_id in str(item.get("detail") or "")
            and str(item.get("result") or "") != "pending"
        ]
        checks.append({"order_id": order_id, "closed": len(closed), "passed": len(closed) == 1})
    entry = {"checks": checks, "passed": all(check["passed"] for check in checks)}
    report["audit"] = entry
    return bool(entry["passed"])


# -- informe -----------------------------------------------------------------


def _print_report(report: dict[str, Any], code: int) -> None:
    print("E2E canal de admin panel -> mod (V1.5)")
    print(f"  perfil: {report.get('profile_dir')}")
    panel = report.get("panel") or {}
    if panel.get("url"):
        state = "arrancado" if panel.get("started") else "no arrancó"
        print(f"  panel:  pid={panel.get('pid')} {panel.get('url')} ({state})")
    channel = report.get("channel")
    if isinstance(channel, dict):
        if channel.get("alive"):
            print(f"  canal:  vivo (sondeo cada {channel.get('poll_seconds')} s)")
        else:
            print(f"  canal:  NO vivo: {channel.get('reason') or '(sin motivo)'}")

    for step in report.get("steps", []):
        request = step.get("request") or {}
        head = f"  [{step.get('index')}] {request.get('method', '?')} {request.get('path', '?')}"
        if step.get("order_id"):
            head += f" orden={step.get('order_id')}"
        if "http_status" in step:
            head += f" -> HTTP {step.get('http_status')}"
        if step.get("final"):
            final = step["final"]
            head += f" status={final.get('status')} m_Result={final.get('result')}"
        head += " OK" if step.get("passed") else " FALLA"
        print(head)
        if step.get("error"):
            print(f"        {step['error']}")

    groups = report.get("final_groups")
    if isinstance(groups, dict):
        print("  grupos finales: " + ("OK" if groups.get("passed") else "NO CASA"))
        for check in groups.get("checks", []):
            if not check.get("passed"):
                print(
                    f"        {check.get('group_id')}: esperado {check.get('expected')}, "
                    f"hay {check.get('actual')}"
                )
        if groups.get("error"):
            print(f"        {groups['error']}")

    audit = report.get("audit")
    if isinstance(audit, dict):
        print(
            f"  auditoría: " + ("OK" if audit.get("passed") else "NO CASA")
            + f" ({len(audit.get('checks', []))} orden(es) aceptada(s))"
        )
        for check in audit.get("checks", []):
            if not check.get("passed"):
                print(
                    f"        orden {check.get('order_id')}: "
                    f"{check.get('closed')} entrada(s) cerrada(s)"
                )

    if report.get("error"):
        print(f"  ERROR: {report['error']}")
    if report.get("work_dir"):
        print(f"  carpeta de trabajo (se conserva por el fallo): {report['work_dir']}")
    print(f"  RESULTADO: {'OK' if code == 0 else 'FALLO'} (salida {code})")


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


# -- flujo principal ---------------------------------------------------------


def _load_plan(path: Path) -> dict[str, Any]:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise E2EError(f"no se puede leer el plan {path}: {exc}", 2) from exc
    except json.JSONDecodeError as exc:
        raise E2EError(f"plan JSON inválido en {path}: {exc}", 2) from exc
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
        raise E2EError("el plan debe ser un objeto con 'steps' (lista)", 2)
    return plan


def run(args: argparse.Namespace, report: dict[str, Any]) -> int:
    profile_dir = Path(args.profile_dir).expanduser()
    if not profile_dir.is_dir():
        raise E2EError(f"--profile-dir no es un directorio: {profile_dir}", 2)
    profile_dir = profile_dir.resolve()

    plan_path = Path(args.plan).expanduser()
    if not plan_path.is_file():
        raise E2EError(f"no existe el plan: {plan_path}", 2)
    plan = _load_plan(plan_path)
    report["profile_dir"] = str(profile_dir)
    report["plan"] = str(plan_path)

    work = Path(tempfile.mkdtemp(prefix="sgpanel-e2e-"))
    port = _free_port()
    password = secrets.token_urlsafe(18)
    cfg_path = work / "panel.toml"
    data_dir = work / "data"
    log_path = work / "panel.log"
    _write_panel_toml(
        cfg_path,
        port=port,
        data_dir=data_dir,
        profile_dir=profile_dir,
        password_hash=hash_password(password),
    )

    report["work_dir"] = str(work)
    report["panel"] = {
        "pid": None,
        "port": port,
        "url": f"https://127.0.0.1:{port}",
        "config": str(cfg_path),
        "data_dir": str(data_dir),
        "log": str(log_path),
        "started": False,
        "terminated": False,
    }

    proc: subprocess.Popen | None = None
    log_handle = open(log_path, "wb")  # noqa: SIM115 - se cierra en el finally
    exit_code = 1
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "sgpanel", "--config", str(cfg_path)],
            cwd=str(ROOT),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
        report["panel"]["pid"] = proc.pid
        _wait_startup(proc, port, log_path)
        report["panel"]["started"] = True

        browser = Browser(f"https://127.0.0.1:{port}")
        _login(browser, password)
        _check_channel(browser, report)

        accepted = _run_steps(browser, plan, float(args.timeout), report)
        groups_ok = _check_final_groups(profile_dir, plan.get("final_groups"), report)
        audit_ok = _check_audit(browser, accepted, report)
        steps_ok = all(step.get("passed") for step in report["steps"])

        exit_code = 0 if (steps_ok and groups_ok and audit_ok) else 1
    finally:
        report["panel"]["terminated"] = _stop(proc)
        log_handle.close()
        if exit_code == 0:
            shutil.rmtree(work, ignore_errors=True)
            report["work_dir"] = None
        else:
            report["panel"]["log_tail"] = _tail(log_path)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="e2e_admin_live",
        description="Prueba en vivo del canal de admin panel -> mod (V1.5)",
    )
    parser.add_argument("--profile-dir", required=True, help="carpeta -profiles= del servidor")
    parser.add_argument("--plan", required=True, help="plan.json con los pasos")
    parser.add_argument("--timeout", type=float, default=120.0, help="segundos máx. por orden")
    parser.add_argument("--report", default=None, help="escribe aquí el informe JSON")
    args = parser.parse_args(argv)

    report: dict[str, Any] = {
        "ok": False,
        "exit_code": 2,
        "profile_dir": None,
        "plan": None,
        "panel": {},
        "work_dir": None,
        "steps": [],
        "error": None,
    }
    started = time.monotonic()
    code = 2
    try:
        code = run(args, report)
    except E2EError as exc:
        report["error"] = str(exc)
        code = exc.code
    except Exception as exc:  # noqa: BLE001 - el informe debe salir igual
        report["error"] = f"error inesperado: {exc!r}"
        code = 1
    finally:
        code = int(code)
        report["exit_code"] = code
        report["ok"] = code == 0
        report["duration_seconds"] = round(time.monotonic() - started, 3)
        _print_report(report, code)
        if args.report:
            try:
                _write_report(Path(args.report).expanduser(), report)
            except OSError as exc:
                print(f"AVISO: no se pudo escribir el informe: {exc}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
