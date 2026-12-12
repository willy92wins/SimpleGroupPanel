"""Modo central del panel 2.0 (F1).

El central no lee ficheros de DayZ ni habla RCon: recibe fotos de los agentes
(`api_agent`), las guarda por servidor (`store`), encola órdenes (`commands`) y
las sirve a la interfaz (`routes`). La autenticación, los usuarios, los
permisos, las sesiones y la auditoría son los globales del panel.
"""

from .config import AgentSpec, CentralSpec, CftoolsConfig, ServerSpec, load
from .state import Central

__all__ = ["AgentSpec", "Central", "CentralSpec", "CftoolsConfig", "ServerSpec", "load"]
