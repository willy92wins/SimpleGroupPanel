"""Modo agente del panel 2.0 (SPEC-F1, `docs/AGENT-PROTOCOL.md`).

El agente lee DayZ como el panel 1.x, no tiene interfaz ni usuarios y abre
todas sus conexiones **hacia fuera** al central. Paquete:

- `config`: parseo y validación fail-closed de `[agent]` (y del token).
- `snapshot`: cuerpo de `POST /agent/v1/snapshot`.
- `commands`: validación y ejecución de las órdenes del contrato.
- `runner`: bucles de publicación y long-poll, con backoff.
- `app`: app ASGI mínima (`GET /healthz` en loopback) y arranque de los bucles.
"""
