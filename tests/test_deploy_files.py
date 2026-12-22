"""Receta de despliegue: Caddyfile, DEPLOY.md y script de cuenta de servicio.

Comprueba lo que el despliegue no puede comprobarse solo (SPEC-V3 §1, §2, §11 y §12):
que el Caddyfile apunta al loopback y al puerto de `panel.example.toml`, que las
cabeceras no pisan la CSP del panel, que la documentación no lleva datos
personales y que los `.ps1` no hacen nada al importarse.

Sin red, sin relojes y sin tocar el sistema: el script de cuenta de servicio se
prueba con `-DryRun` y por dot-sourcing, nunca creando una cuenta de verdad.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from sgpanel.config import load_config

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
CADDYFILE = DEPLOY / "Caddyfile"
DEPLOY_MD = DEPLOY / "DEPLOY.md"
SERVICE_PS1 = DEPLOY / "New-PanelServiceAccount.ps1"
EXAMPLE_TOML = ROOT / "panel.example.toml"

#: Windows PowerShell 5.1 (obligatorio para el instalador del servidor) o PowerShell 7.
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(POWERSHELL is None, reason="hace falta PowerShell")

#: Steam64 sintéticos permitidos en un repo público (SPEC-V3 §15).
SYNTHETIC_STEAM64 = re.compile(r"^7656119000000000\d$")
STEAM64_ANY = re.compile(r"\b\d{17}\b")
PERSONAL_PATH = re.compile(r"[A-Za-z]:[\\/]Users[\\/]|/home/|/Users/")

SITE = "panel.example.duckdns.org"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _without_comments(text: str) -> str:
    """Solo las líneas activas (sin comentarios `#`): lo que Caddy analiza."""
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))


def _example_config() -> dict:
    return tomllib.loads(_read(EXAMPLE_TOML))


def _powershell(script: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    executable = POWERSHELL
    assert executable is not None, "hace falta PowerShell"
    return subprocess.run(
        [executable, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )


# -- Caddyfile ---------------------------------------------------------------


def test_caddyfile_proxies_to_loopback_on_the_port_of_panel_example_toml():
    """El upstream es loopback y el mismo puerto que sirve panel.example.toml."""
    port = _example_config()["server"]["port"]
    caddyfile = _read(CADDYFILE)

    upstreams = re.findall(r"(?m)^\s*reverse_proxy\s+(\S+)", caddyfile)
    assert upstreams == [f"127.0.0.1:{port}"], upstreams
    # Y que no se cuele una escucha pública del panel por otro sitio.
    assert "0.0.0.0" not in caddyfile
    assert "[::]" not in caddyfile


def test_caddyfile_serves_the_example_domain_with_lets_encrypt():
    """Dominio de ejemplo como dirección del vhost y certificado automático."""
    caddyfile = _read(CADDYFILE)

    site_lines = [line.strip() for line in caddyfile.splitlines() if re.match(rf"^{re.escape(SITE)}\s*\{{", line)]
    assert site_lines == [f"{SITE} {{"]
    # Caddy pide el certificado a Let's Encrypt por defecto: nada de `tls internal`
    # (certificado propio) ni de un ACME distinto.
    assert not re.search(r"(?m)^\s*tls\s+internal\b", caddyfile)
    assert "acme_ca" not in caddyfile
    # El dominio también es el public_url documentado en el ejemplo.
    assert SITE in _read(EXAMPLE_TOML)


def test_caddyfile_sends_forwarded_for_and_never_overrides_the_panel_csp():
    """X-Forwarded-For, cabeceras de seguridad y la CSP del panel intacta."""
    caddyfile = _read(CADDYFILE)

    assert "header_up X-Forwarded-For {http.request.remote.host}" in caddyfile
    assert "Permissions-Policy" in caddyfile
    # La CSP la pone el panel (sgpanel/app.py:423); Caddy no debe fijarla ni borrarla.
    assert not re.search(r"(?mi)^\s*[-+?]?\s*Content-Security-Policy\b", caddyfile)
    # Las cabeceras que el panel ya emite se ponen solo si faltan («?»), para no
    # rebajar lo que decide el panel (p. ej. su HSTS de dos años).
    for header in (
        "Strict-Transport-Security",
        "X-Content-Type-Options",
        "X-Frame-Options",
        "Referrer-Policy",
    ):
        assert re.search(rf"(?m)^\s*\?{header}\b", caddyfile), header
    assert re.search(r"(?m)^\s*-Server\s*$", caddyfile)


# -- DEPLOY.md ---------------------------------------------------------------


def test_caddyfile_does_not_log_the_auth_queries_with_credentials():
    """Sol #2: `/auth/steam/return` (state) y `/auth/emergency` (token) no se registran.

    Redactar la query no basta: `openid.return_to` lleva el `state` dentro de su
    valor, así que la petición entera se excluye del log de acceso.
    """
    caddyfile = _read(CADDYFILE)

    # `log_skip` solo tiene efecto si el vhost tiene `log` (aviso de Caddy).
    assert re.search(r"(?m)^\s*log\s*\{", caddyfile), "falta el bloque log del vhost"
    matcher = re.search(r"(?m)^\s*@(\w+)\s+path\s+(.+?)\s*$", caddyfile)
    assert matcher is not None, "falta el matcher `path` de las rutas de autenticación"
    paths = set(matcher.group(2).split())
    assert {"/auth/steam/return", "/auth/emergency"} <= paths, paths
    assert re.search(rf"(?m)^\s*log_skip\s+@{matcher.group(1)}\s*$", caddyfile), "falta log_skip"


def test_caddyfile_sets_the_server_read_timeouts():
    """Sol R2 P2: plazos válidos en Caddy 2.8 (`read_body` existe; `read_body_idle` no)."""
    caddyfile = _read(CADDYFILE)

    block = re.search(r"(?ms)^\s*timeouts\s*\{(.*?)^\s*\}", caddyfile)
    assert block is not None, "falta el bloque `timeouts` del servidor en las opciones globales"
    body = block.group(1)
    for key in ("read_header", "read_body", "idle"):
        found = re.search(rf"(?m)^\s*{key}\s+(\S+)", body)
        assert found is not None, f"falta {key} en los timeouts del servidor"
        assert re.fullmatch(r"\d+(?:\.\d+)?(?:ms|s|m|h)", found.group(1)), found.group(1)
    assert "read_body_idle" not in _without_comments(caddyfile), "Caddy 2.8.4 rechaza `read_body_idle`"
    # `timeouts` cuelga de `servers`, no del vhost.
    assert re.search(r"(?ms)^\s*servers\s*\{.*?^\s*timeouts\s*\{", caddyfile)


def test_caddyfile_redacts_the_query_in_the_http_error_log():
    """Sol R2 P1: un 502 del proxy tampoco escribe el `state` ni el token.

    `log_skip` solo actúa sobre el log de acceso. El error HTTP de Caddy se anota
    en el logger `default` con `request.uri` completo; un `format filter` que
    recorte la query de esas dos rutas con `regexp` tapa ese camino. Se usa
    `regexp` y no `query` porque en Caddy 2.8 `query` exige un parámetro concreto
    y no borra la query entera (el `state` viaja también dentro de
    `openid.return_to`).
    """
    caddyfile = _read(CADDYFILE)

    assert re.search(r"(?m)^\s*log\s+default\s*\{", caddyfile), "falta el logger `default`"
    assert re.search(r"(?m)^\s*format\s+filter\s*\{", caddyfile), "falta `format filter`"
    assert re.search(r"(?m)^\s*wrap\s+console\s*$", caddyfile), "wrap del codificador"
    rule = re.search(r"(?m)^\s*request>uri\s+regexp\s+(\S+)\s+(\S+)\s*$", caddyfile)
    assert rule is not None, "falta el filtro `regexp` sobre `request>uri`"
    pattern, replacement = rule.groups()
    assert "/auth/steam/return" in pattern and "/auth/emergency" in pattern, pattern
    assert replacement == "$1", replacement
    # El logger de errores escribe en un fichero propio, no en stderr del servicio.
    assert re.search(r"(?m)^\s*output\s+file\s+\S*error\.log\s*\{", caddyfile)


def test_deploy_md_documents_the_timeouts_and_the_per_ip_upload_cap():
    """Sol R2 P0/P2: la receta explica los plazos y el tope de subidas POR IP (ya no global)."""
    text = _read(DEPLOY_MD).lower()

    for needed in (
        "read_body",
        "read_header",
        "timeouts",
        "log_skip",
        "caddy ≥ 2.8",
        "por ip",
        "subidas",
        "log de errores",
    ):
        assert needed in text, needed
    assert "max_concurrent_requests" not in text, "la constante del cupo global ya no existe"


def test_deploy_docs_have_no_personal_paths_nor_real_steam64():
    """Repo público: ni rutas de una máquina concreta ni Steam64 de verdad."""
    for path in (DEPLOY_MD, CADDYFILE, SERVICE_PS1):
        text = _read(path)
        assert not PERSONAL_PATH.search(text), f"{path.name}: ruta personal"
        for found in STEAM64_ANY.findall(text):
            assert SYNTHETIC_STEAM64.match(found), f"{path.name}: Steam64 no sintético {found}"


def test_deploy_md_documents_the_whole_recipe():
    """Los pasos que pide el encargo están, con sus datos clave."""
    text = _read(DEPLOY_MD).lower()

    for needed in (
        "localport 80",
        "localport 443",
        "duckdns",
        "actualizador",
        "sc.exe create caddy",
        "public_url",
        "trusted_proxies",
        'tls = "proxy"',
        "svc-sgpanel",
        "new-panelserviceaccount.ps1",
        "s4u",
        "system",
        "emergency-link",
        "panel.db",
        'mode = "password"',
        "x-forwarded-for",
        "steamcommunity.com",
        "let's encrypt",
        "caddyfile",
    ):
        assert needed in text, needed


def test_deploy_md_and_caddyfile_agree_on_the_upstream_port():
    """Documentación y Caddyfile no pueden contradecir a panel.example.toml."""
    port = str(_example_config()["server"]["port"])
    documented = set(re.findall(r"reverse_proxy 127\.0\.0\.1:(\d+)", _read(DEPLOY_MD)))
    in_caddyfile = set(re.findall(r"reverse_proxy 127\.0\.0\.1:(\d+)", _read(CADDYFILE)))

    assert documented == {port}
    assert in_caddyfile == {port}


def test_example_config_carries_the_v3_keys_the_recipe_tells_you_to_set():
    """Las claves que DEPLOY.md manda rellenar existen y se leen como se espera."""
    cfg = load_config(EXAMPLE_TOML)

    assert cfg.server.port == _example_config()["server"]["port"]
    assert cfg.server.public_url == ""
    assert cfg.server.trusted_proxies == ("127.0.0.1/32", "::1/128")
    assert cfg.auth_mode == "password"  # el ejemplo es V2; la receta lo cambia a steam
    assert cfg.auth.owner_steam64 == ()
    # 30 días: la receta ya no cierra la sesión a la media hora sin actividad.
    assert cfg.auth.idle_minutes == 43200
    assert cfg.auth.absolute_hours == 720
    assert cfg.auth.emergency_link is False


# -- Scripts PowerShell ------------------------------------------------------


def test_service_account_script_ends_with_the_dot_source_guard():
    """Última línea ejecutable: la guarda que impide que se ejecute al importarse."""
    lines = [line.strip() for line in _read(SERVICE_PS1).splitlines() if line.strip()]
    assert lines[-1] == 'if ($MyInvocation.InvocationName -ne ".") { Invoke-Main }'


@needs_powershell
def test_service_account_script_defines_only_functions_and_a_guarded_main():
    """El AST del script no tiene nada ejecutable en el nivel superior salvo la guarda."""
    script = (
        "$tokens = $null; $errors = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{SERVICE_PS1.as_posix()}', "
        "[ref]$tokens, [ref]$errors); "
        "if ($errors.Count -gt 0) { 'PARSE_ERROR'; exit 2 }; "
        "foreach ($statement in $ast.EndBlock.Statements) { $statement.GetType().Name }"
    )
    result = _powershell(script)

    assert result.returncode == 0, result.stdout + result.stderr
    statements = result.stdout.split()
    assert statements, "el parser no devolvió sentencias"
    assert statements[:-1] and set(statements[:-1]) == {"FunctionDefinitionAst"}, statements
    assert statements[-1] == "IfStatementAst", statements


@needs_powershell
def test_service_account_script_does_nothing_when_dot_sourced():
    """Dot-sourcing define funciones y no ejecuta ningún paso del despliegue."""
    result = _powershell(
        f". '{SERVICE_PS1.as_posix()}'; Write-Output 'IMPORTED'; "
        "Write-Output ('funciones=' + (Get-Command -CommandType Function | "
        "Where-Object { $_.Name -in @('Invoke-Main', 'Grant-PathAcl', 'Register-PanelTask') } | "
        "Measure-Object).Count)"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "IMPORTED" in result.stdout
    assert "==>" not in result.stdout  # ninguna línea de Write-Step: no se ejecutó nada
    assert "ERROR" not in result.stdout  # ni siquiera se llegó a pedir administrador
    assert "funciones=3" in result.stdout


@needs_powershell
def test_service_account_script_dry_run_prints_the_plan_without_touching_anything(tmp_path: Path):
    """`-DryRun` se puede ejecutar sin ser administrador y solo describe el plan."""
    install = tmp_path / "panel"
    install.mkdir()
    profile = tmp_path / "profiles"
    profile.mkdir()
    players_db = tmp_path / "storage_1" / "players.db"
    players_db.parent.mkdir()
    players_db.write_bytes(b"")

    result = _powershell(
        f"& '{SERVICE_PS1.as_posix()}' -DryRun -InstallDir '{install.as_posix()}' "
        f"-ProfileDir '{profile.as_posix()}' -PlayersDb '{players_db.as_posix()}'"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "DryRun" in result.stdout
    assert "svc-sgpanel" in result.stdout
    assert "SeBatchLogonRight" in result.stdout
    assert "SimpleGroup\\admin" in result.stdout
    # Nada se ha creado ni modificado.
    assert list(install.iterdir()) == []
    assert list(profile.iterdir()) == []
    assert players_db.read_bytes() == b""


def test_install_agent_script_is_bundled_and_parses_on_windows_powershell():
    """install-agent.ps1 va en el zip y lleva BOM: PowerShell 5.1 lee como ANSI un UTF-8 sin BOM
    y una raya «—» (0x94 en cp1252 es una comilla tipográfica) rompe las cadenas."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = root / "deploy" / "install-agent.ps1"
    assert script.read_bytes().startswith(b"\xef\xbb\xbf")
    build = (root / "build" / "build.ps1").read_text(encoding="utf-8")
    assert "deploy\\install-agent.ps1" in build
    assert "docs\\INSTALAR-2.0.md" in build


def test_the_loot_zones_named_in_the_example_config_are_in_the_zip():
    """panel.example.toml va en el zip y apunta a `maps/`: sin esa carpeta, quien quite la almohadilla se queda sin panel."""
    root = Path(__file__).resolve().parents[1]
    build = (root / "build" / "build.ps1").read_text(encoding="utf-8")
    named = set(re.findall(r'"(maps/[^"]+)"', (root / "panel.example.toml").read_text(encoding="utf-8")))
    assert "maps/chernarus-loot/loot-tiers.json" in named
    assert (root / "maps/chernarus-loot/loot-tiers.json").is_file()
    assert "maps\\chernarus-loot" in build
    # Que el instalador la deje junto a panel.toml se prueba en test_installers_repeat.py.
