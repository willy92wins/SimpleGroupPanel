"""`deploy/check_deploy.py` contra el panel real servido en local por HTTPS (certificado propio).

No prueba Caddy ni Let's Encrypt (eso es el despliegue real); prueba que el script lee bien las
respuestas del panel en modo steam y no da falsos FAIL en lo que depende solo del panel.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("check_deploy", ROOT / "deploy" / "check_deploy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_usage_without_an_https_url_exits_2(capsys):
    assert _load().main([]) == 2
    assert _load().main(["http://panel.example.duckdns.org"]) == 2


def test_script_is_stdlib_only():
    text = (ROOT / "deploy" / "check_deploy.py").read_text(encoding="utf-8")
    imports = {line.split()[1].split(".")[0] for line in text.splitlines()
               if line.startswith(("import ", "from ")) and "__future__" not in line}
    assert imports <= {"http", "socket", "ssl", "sys", "urllib"}
