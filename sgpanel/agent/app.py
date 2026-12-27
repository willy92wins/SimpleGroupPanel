"""App ASGI del agente: `GET /healthz` en loopback y los bucles locales.

Con `[role] mode = "agent"` el proceso no sirve ninguna ruta de interfaz ni de
login (`docs/AGENT-PROTOCOL.md`): solo `GET /healthz`, que responde
`{"ok": true, "last_publish": …, "last_error": …}`. Todo lo demás sale del
proceso hacia el central (snapshot y long poll de órdenes).

Siguen los bucles locales del panel 1.x: el sondeo del `.ADM` (lo dispara el
`build_state` de cada snapshot), el motor de incidencias y el poller de órdenes
del mod (`inventory.queued_poller`).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .. import audit, inventory, incidents
from ..app import Panel
from .config import AgentConfig, load_agent_config
from .runner import AgentRunner


def create_agent_app(
    cfg,
    agent: AgentConfig | None = None,
    *,
    panel: Panel | None = None,
    runner: Any | None = None,
    local_loops: bool = True,
) -> FastAPI:
    """App mínima del agente. `runner`/`panel`/`local_loops` son para tests."""
    agent = agent if agent is not None else load_agent_config(cfg)
    panel = panel if panel is not None else Panel(cfg)
    runner = runner if runner is not None else AgentRunner(cfg, agent, panel)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks: list[asyncio.Task[None]] = []
        try:
            if local_loops:
                # Un ciclo de reglas al arrancar y luego el poller de siempre.
                try:
                    await asyncio.to_thread(panel.evaluate_incidents)
                except Exception:  # noqa: BLE001 - una BD rota no impide publicar
                    pass
                interval = cfg.incidents.interval_seconds
                if interval is not None and interval > 0:
                    tasks.append(
                        asyncio.create_task(incidents.evaluate_poller(panel.incidents, interval))
                    )
                tasks.append(asyncio.create_task(inventory.queued_poller(cfg)))
            runner.start()
            yield
        finally:
            runner.stop()
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            # El panel del agente lee y escribe la BD con el pool de `audit`.
            audit.close_pool()

    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        title="SimpleGroup Panel agent",
        lifespan=lifespan,
    )
    app.state.panel = panel
    app.state.config = cfg
    app.state.agent = agent
    app.state.runner = runner

    @app.get("/healthz")
    async def healthz():
        # La guía lo mira con PowerShell 5.1, que sin la codificación enseña «Ã³rdenes».
        return JSONResponse(runner.status.as_dict(), media_type="application/json; charset=utf-8")

    return app
