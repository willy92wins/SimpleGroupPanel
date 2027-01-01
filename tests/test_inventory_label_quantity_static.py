"""Exercise the inventory accessibility quantity label in Node, without a server."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_quantity_label_formats_once():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node not available")
    subprocess.run([node, str(Path(__file__).with_name("test_inventory_label_quantity.cjs"))],
                   text=True, encoding="utf-8", capture_output=True, check=True, timeout=15)
