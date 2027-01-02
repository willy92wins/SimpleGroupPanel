"""Exercise client-only window stacking and accessible slot-label formatting."""
from pathlib import Path
import os
import shutil
import subprocess

import pytest


def test_inventory_db_stack_and_slot_labels():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node not available")
    here = Path(__file__).resolve().parent
    static = here.parent / "sgpanel" / "static" / "inventory-db.js"
    subprocess.run(
        [node, "--test", str(here / "test_inventory_db_194_195.cjs")],
        env=dict(os.environ, INVENTORY_DB_JS=str(static)),
        text=True, encoding="utf-8", capture_output=True, check=True, timeout=15,
    )
