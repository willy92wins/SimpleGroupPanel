"""Arranque del panel y utilidades de línea de comandos.

- `sgpanel` / `sgpanel-server` — sirve el panel (o el agente con `[role] mode = "agent"`).
- `sgpanel set-password` — genera un hash argon2 interactivamente.
- `sgpanel hash-stdin` — lee una línea de stdin e imprime el hash argon2 (instalador).
- `sgpanel check-config --config X` — carga y valida `panel.toml` sin arrancar (`--json`: qué dice, sin claves).
- `sgpanel emergency-link --config X` — enlace de un solo uso para entrar sin Steam (V3 §12).
- `sgpanel map-from-game --out mapa.png` — PNG del mapa desde el DayZ local.
- `sgpanel map-loot-tiers` — zonas de botín del mapa desde la misión de su servidor o un proyecto de CE Tool.
- `sgpanel agent-token` — token nuevo del agente (32 bytes) y su sha256.
"""

from __future__ import annotations

import argparse
import errno
import getpass
import hashlib
import json
import secrets
import socket
import sys
import time

from . import __version__, audit, emergency, tls
from .auth import hash_password
from .config import Config, ConfigError, _is_loopback, load_config


def _report_config_error(exc: ConfigError) -> None:
    print("ERROR de configuración — el panel NO arranca:", file=sys.stderr)
    for line in str(exc).splitlines():
        print(f"  - {line}", file=sys.stderr)


def _port_taken(host: str, port: int) -> bool:
    """¿Ya hay otro en marcha en ese puerto?

    Se mira antes que nada. Uvicorn coge el puerto lo último, y para entonces el arranque ya ha cerrado en la base lo
    que quedó a medias: si hay otro panel, es lo que él tiene abierto.
    """
    try:
        socket.create_server((host, port), family=socket.AF_INET6 if ":" in host else socket.AF_INET).close()
    except OSError as exc:
        return exc.errno == errno.EADDRINUSE
    return False


def _ssl_args(cfg) -> dict[str, str]:
    """Argumentos TLS de uvicorn: certificado propio con `tls = "self"`, ninguno con `tls = "proxy"`."""
    if (cfg.server.tls or "self").strip().lower() == "proxy":
        return {}
    cert = tls.ensure_cert(cfg.data_dir)
    return {"ssl_certfile": str(cert.cert_path), "ssl_keyfile": str(cert.key_path)}


def _serve(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m sgpanel", description="SimpleGroup Panel")
    parser.add_argument("--config", default="panel.toml", help="ruta de panel.toml")
    parser.add_argument("--host", default=None, help="sobrescribe server.bind")
    parser.add_argument("--port", type=int, default=None, help="sobrescribe server.port")
    args = parser.parse_args(argv)

    # Todos los arranques van al mismo log, y la tarea lo arranca otra vez si se cae: así se ve cuándo.
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} SimpleGroup Panel v{__version__}", flush=True)
    try:
        cfg = load_config(args.config)
        # §2: la comprobación del bind se hace sobre el valor EFECTIVO, después
        # de aplicar `--host`/`--port`; validar antes dejaba pasar un
        # `tls = "proxy"` con `--host 0.0.0.0`.
        host = args.host or cfg.server.bind
        port = args.port or cfg.server.port
        cfg.validate(effective_bind=host)
    except ConfigError as exc:
        _report_config_error(exc)
        return 2
    if _port_taken(host, port):
        print(f"ERROR: {host}:{port} ya está en uso, ¿hay otro en marcha? Este no arranca.", file=sys.stderr)
        return 1

    cfg.ensure_dirs()
    if cfg.role == "agent":
        return _serve_agent(cfg, host, port)
    try:
        ssl_args = _ssl_args(cfg)
    except Exception as exc:  # certificado imposible: no se sirve en claro
        print(f"ERROR: no se pudo preparar el certificado TLS: {exc}", file=sys.stderr)
        return 2

    print(f"  Config: {cfg.path}")
    if ssl_args:
        cert = tls.ensure_cert(cfg.data_dir)
        print(f"  HTTPS: https://{host}:{port}")
        print(f"  Certificado: {cert.cert_path} (autofirmado, EC P-256)")
        print(f"  SHA-256 fingerprint: {cert.fingerprint}")
        print(f"  Huella guardada en: {cfg.data_dir / tls.FINGERPRINT_FILE}", flush=True)
    else:
        # V3 §1: el TLS lo pone el proxy (Caddy); el panel solo escucha en loopback (validate() lo exige).
        print(f"  HTTP en loopback detrás del proxy: http://{host}:{port}")
        print(f"  Público: {cfg.server.public_url}", flush=True)

    import uvicorn

    from .app import create_app

    uvicorn.run(
        create_app(cfg),
        host=host,
        port=port,
        log_level="info",
        # Revisión de Sol, hallazgo 2 (P1): el log de acceso de Uvicorn escribe la URI
        # completa y la query de `GET /auth/steam/return` (el `state`) o de
        # `GET /auth/emergency` (el token de un solo uso) es una credencial que sigue
        # valiendo si la petición muere antes del handler (un 429 del middleware). Caddy
        # ya registra el acceso con esas dos rutas excluidas (`log_skip` en el Caddyfile).
        access_log=False,
        proxy_headers=False,  # la IP real la decide netguard con trusted_proxies, no uvicorn
        # Revisión de Sol R2 (P0): sin `limit_concurrency`. El cupo global de Uvicorn
        # contaba conexiones y tareas antes de `NetGate`, así que una IP sin cuenta podía
        # dejar al panel respondiendo 503 a todos con subidas lentas. El tope de subidas
        # pendientes es ahora por IP dentro de `NetGate` y los plazos de Caddy y del
        # propio middleware acotan cada petición.
        **ssl_args,
    )
    return 0


def _serve_agent(cfg, host: str, port: int) -> int:
    """Modo agente (SPEC-F1): sin interfaz ni TLS propio, solo `/healthz` en loopback."""
    from .agent.app import create_agent_app
    from .agent.config import load_agent_config

    try:
        agent_cfg = load_agent_config(cfg)
    except ConfigError as exc:
        _report_config_error(exc)
        return 2

    print(f"  Config: {cfg.path}")
    print(f"  Agente: {agent_cfg.id} (servidor {agent_cfg.server_id})")
    print(f"  Central: {agent_cfg.central_url}")
    print(f"  healthz: http://{host}:{port}/healthz", flush=True)

    import uvicorn

    uvicorn.run(
        create_agent_app(cfg, agent_cfg),
        host=host,
        port=port,
        log_level="info",
        access_log=False,
        proxy_headers=False,
    )
    return 0


def _set_password(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m sgpanel set-password")
    parser.add_argument("--config", default=None, help="opcional: comprobar el fichero")
    args = parser.parse_args(argv)

    first = getpass.getpass("Nueva contraseña del panel: ")
    if not first:
        print("ERROR: contraseña vacía", file=sys.stderr)
        return 2
    second = getpass.getpass("Repite la contraseña: ")
    if first != second:
        print("ERROR: las contraseñas no coinciden", file=sys.stderr)
        return 2

    print()
    print("Copia este hash en panel.toml, sección [auth]:")
    print()
    print(f'password_hash = "{hash_password(first)}"')
    print()
    print("Después arranca con: python -m sgpanel --config panel.toml")
    if args.config:
        try:
            cfg = load_config(args.config)
            print(f"(config actual: {cfg.path})")
        except ConfigError as exc:
            print(f"AVISO: {exc}", file=sys.stderr)
    return 0


def _hash_stdin(argv: list[str]) -> int:
    """Lee una línea de stdin y escribe el hash argon2 (la contraseña no va en argv)."""
    parser = argparse.ArgumentParser(prog="sgpanel hash-stdin")
    parser.parse_args(argv)

    line = sys.stdin.readline()
    password = line.rstrip("\r\n")
    if not password:
        print("ERROR: contraseña vacía", file=sys.stderr)
        return 2
    print(hash_password(password))
    return 0


def _config_summary(cfg: Config) -> dict[str, object]:
    """Lo que leen los instaladores para actualizar sin reescribir `panel.toml`. Sin claves."""
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(cfg.server.bind, cfg.server.bind)
    scheme = "http" if cfg.role == "agent" or cfg.server.tls == "proxy" else "https"
    return {
        "role": cfg.role,
        "url": f"{scheme}://{f'[{host}]' if ':' in host else host}:{cfg.server.port}",
        "port": cfg.server.port,
        "loopback": _is_loopback(cfg.server.bind),
        "tls": cfg.server.tls,
        "public_url": cfg.server.public_url,
        "data_dir": str(cfg.data_dir),
        "dayz": [str(path) for path in (cfg.dayz.server_dir, cfg.dayz.profile_dir, cfg.dayz.players_db) if path],
    }


def _check_config(argv: list[str]) -> int:
    """Carga y valida la configuración; mismos mensajes y códigos que el arranque."""
    parser = argparse.ArgumentParser(prog="sgpanel check-config")
    parser.add_argument("--config", default="panel.toml", help="ruta de panel.toml")
    parser.add_argument("--json", action="store_true", help="imprime lo que dice, sin claves (instaladores)")
    args = parser.parse_args(argv)

    agent: dict[str, object] = {}
    try:
        cfg = load_config(args.config)
        cfg.validate()
        if cfg.role == "agent":
            # El modo agente además exige [agent] y su token: `check-config`
            # debe avisar de lo mismo que impediría arrancar.
            from .agent.config import load_agent_config

            loaded = load_agent_config(cfg)
            agent = {
                "agent_id": loaded.id,
                "server_id": loaded.server_id,
                "token_file": str(loaded.token_file) if loaded.token_file else None,
                "token_sha256": hashlib.sha256(loaded.token.encode("utf-8")).hexdigest(),
            }
        elif cfg.role == "central":
            # Igual para el central: [central], [[servers]] y [[agents]].
            from .central import config as central_config

            central_config.load(cfg)
    except ConfigError as exc:
        _report_config_error(exc)
        return 2
    if args.json:
        # Solo ASCII: PowerShell 5.1 lee la salida con la página de códigos de la consola.
        print(json.dumps({**_config_summary(cfg), **agent}))
    else:
        print(f"config válida: {cfg.path}")
    return 0


def _emergency_link(argv: list[str]) -> int:
    """Crea un enlace de emergencia de un solo uso e imprime la URL (§12).

    Exige `auth.emergency_link = true`: la configuración es la que decide si el
    servidor admite este acceso. El token no se audita (la auditoría guarda solo
    que se creó un enlace y cuándo caduca).
    """
    parser = argparse.ArgumentParser(prog="sgpanel emergency-link")
    parser.add_argument("--config", default="panel.toml", help="ruta de panel.toml")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        _report_config_error(exc)
        return 2

    if not cfg.auth.emergency_link:
        print(
            "ERROR: el acceso de emergencia está desactivado "
            "(auth.emergency_link = false en la configuración)",
            file=sys.stderr,
        )
        return 2

    public_url = (cfg.server.public_url or "").strip().rstrip("/")
    if not public_url:
        print(
            "ERROR: falta server.public_url (el enlace se construye con ella)",
            file=sys.stderr,
        )
        return 2

    now = time.time()
    token = emergency.create_link(cfg.db_path, now)
    audit.log_v3(
        cfg.db_path,
        "emergency_link_created",
        target="emergency",
        detail=f"expires_at={now + emergency.LINK_TTL_S:.0f}",
        at=now,
    )
    print(f"{public_url}/auth/emergency?t={token}")
    return 0


def _agent_token(argv: list[str]) -> int:
    """Imprime un token nuevo (32 bytes) y su sha256, sin más datos.

    El token va a `SGPANEL_AGENT_TOKEN` (o a `token_file`, con permisos
    restringidos); el hash (64 hex) va a `[[agents]] token_sha256` del central.
    """
    parser = argparse.ArgumentParser(prog="sgpanel agent-token")
    parser.parse_args(argv)
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    print(f"token: {token}")
    print(f"sha256: {digest}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "set-password":
        return _set_password(args[1:])
    if args and args[0] == "agent-token":
        return _agent_token(args[1:])
    if args and args[0] == "hash-stdin":
        return _hash_stdin(args[1:])
    if args and args[0] == "check-config":
        return _check_config(args[1:])
    if args and args[0] == "emergency-link":
        return _emergency_link(args[1:])
    if args and args[0] == "map-from-game":
        from .gamemap import cli_main as _map_cli

        return _map_cli(args[1:])
    if args and args[0] == "map-loot-tiers":
        from .loottiers import cli_main as _loot_tiers_cli

        return _loot_tiers_cli(args[1:])
    return _serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
