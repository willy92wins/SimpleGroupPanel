"""Arranque del panel y utilidades de línea de comandos.

- `sgpanel` / `sgpanel-server` — sirve el panel.
- `sgpanel set-password` — genera un hash argon2 interactivamente.
- `sgpanel hash-stdin` — lee una línea de stdin e imprime el hash argon2 (instalador).
- `sgpanel check-config --config X` — carga y valida `panel.toml` sin arrancar.
- `sgpanel map-from-game --out mapa.png` — PNG del mapa desde el DayZ local.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from . import __version__, tls
from .auth import hash_password
from .config import ConfigError, load_config


def _report_config_error(exc: ConfigError) -> None:
    print("ERROR de configuración — el panel NO arranca:", file=sys.stderr)
    for line in str(exc).splitlines():
        print(f"  - {line}", file=sys.stderr)


def _serve(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m sgpanel", description="SimpleGroup Panel")
    parser.add_argument("--config", default="panel.toml", help="ruta de panel.toml")
    parser.add_argument("--host", default=None, help="sobrescribe server.bind")
    parser.add_argument("--port", type=int, default=None, help="sobrescribe server.port")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config)
        cfg.validate()
    except ConfigError as exc:
        _report_config_error(exc)
        return 2

    try:
        cert = tls.ensure_cert(cfg.data_dir)
    except Exception as exc:  # certificado imposible: no se sirve en claro
        print(f"ERROR: no se pudo preparar el certificado TLS: {exc}", file=sys.stderr)
        return 2

    cfg.ensure_dirs()
    host = args.host or cfg.server.bind
    port = args.port or cfg.server.port

    print(f"SimpleGroup Panel v{__version__}")
    print(f"  HTTPS: https://{host}:{port}")
    print(f"  Config: {cfg.path}")
    print(f"  Certificado: {cert.cert_path} (autofirmado, EC P-256)")
    print(f"  SHA-256 fingerprint: {cert.fingerprint}")
    print(f"  Huella guardada en: {cfg.data_dir / tls.FINGERPRINT_FILE}", flush=True)

    import uvicorn

    from .app import create_app

    uvicorn.run(
        create_app(cfg),
        host=host,
        port=port,
        ssl_certfile=str(cert.cert_path),
        ssl_keyfile=str(cert.key_path),
        log_level="info",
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


def _check_config(argv: list[str]) -> int:
    """Carga y valida la configuración; mismos mensajes y códigos que el arranque."""
    parser = argparse.ArgumentParser(prog="sgpanel check-config")
    parser.add_argument("--config", default="panel.toml", help="ruta de panel.toml")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config)
        cfg.validate()
    except ConfigError as exc:
        _report_config_error(exc)
        return 2
    print(f"config válida: {cfg.path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "set-password":
        return _set_password(args[1:])
    if args and args[0] == "hash-stdin":
        return _hash_stdin(args[1:])
    if args and args[0] == "check-config":
        return _check_config(args[1:])
    if args and args[0] == "map-from-game":
        from .gamemap import cli_main as _map_cli

        return _map_cli(args[1:])
    return _serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
