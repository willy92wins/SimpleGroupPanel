"""El editor de permisos de la interfaz ofrece todos los permisos que el backend conoce.

Si un permiso existe en ``sgpanel.perms.PERMISSIONS`` pero no en ``permissionNames``
de ``app.js``, el editor no lo muestra y la plantilla «Admin» (que se construye con
esa lista) no lo concede: nadie salvo un dueño puede tenerlo desde el panel. Le pasó
a ``chatty.view`` y ``chatty.manage``.
"""

from __future__ import annotations

import re
from pathlib import Path

from sgpanel.perms import PERMISSIONS

APP_JS = Path(__file__).resolve().parents[1] / "sgpanel" / "static" / "app.js"

#: Permisos del central pendientes de incorporar a la interfaz.
PENDING_UI: frozenset[str] = frozenset()


def _ui_permission_names() -> set[str]:
    text = APP_JS.read_text(encoding="utf-8")
    block = re.search(r"const permissionNames = \{(.*?)\n\};", text, re.S)
    assert block, "no se encontró permissionNames en app.js"
    return set(re.findall(r'"([a-z]+\.[a-z]+)":', block.group(1)))


def test_ui_lists_every_backend_permission() -> None:
    ui = _ui_permission_names()
    assert ui <= set(PERMISSIONS), f"permisos desconocidos en la interfaz: {ui - set(PERMISSIONS)}"
    missing = set(PERMISSIONS) - ui
    assert missing <= PENDING_UI, f"faltan permisos en la interfaz: {missing - PENDING_UI}"
