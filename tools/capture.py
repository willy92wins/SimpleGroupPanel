"""Capture a local panel with headless Chrome or Edge and websockets.

Run from the checkout serving the panel, using its Python environment:
    python tools/capture.py --config work/panel.toml --base-url http://127.0.0.1:18600 \
        --out shots [--views login players groups map incidents bans sessions audit]

By default capture login and every visible navigation tab. Players also gets
a mobile PNG. The tool never sends moderation commands.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect


def browser_path() -> str:
    for name in ("chrome", "msedge", "google-chrome", "chromium"):
        if found := shutil.which(name):
            return found
    for folder in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for key in ("ProgramFiles", "ProgramFiles(x86)"):
            if key in os.environ and (path := Path(os.environ[key]) / folder).is_file():
                return str(path)
    raise RuntimeError("No se encontró Chrome ni Edge.")


class Page:
    def __init__(self, socket):
        self.socket = socket
        self.serial = 0

    def call(self, method, **params):
        self.serial += 1
        self.socket.send(json.dumps({"id": self.serial, "method": method, "params": params}))
        while True:
            reply = json.loads(self.socket.recv(timeout=20))
            if reply.get("method") == "Inspector.targetCrashed":
                raise RuntimeError("Se cerró la pestaña del navegador.")
            if reply.get("method") == "Runtime.exceptionThrown":
                line = reply["params"]["exceptionDetails"]["lineNumber"] + 1
                raise RuntimeError(f"Excepción de JavaScript en la página, línea {line}.")
            if reply.get("id") == self.serial:
                if "error" in reply:
                    raise RuntimeError(f"{method}: {reply['error']['message']}")
                return reply["result"]

    def js(self, expression):
        reply = self.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in reply:
            raise RuntimeError("Falló la evaluación en la página.")
        return reply["result"].get("value")

    def wait(self, expression, description, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.js(f"Boolean({expression})"):
                return
            time.sleep(0.1)
        raise TimeoutError(f"Tiempo agotado esperando {description}.")

    def navigate(self, url):
        if self.call("Page.navigate", url=url).get("errorText"):
            raise RuntimeError("No se pudo abrir el panel.")

    def viewport(self, mobile=False):
        width, height = (390, 844) if mobile else (1440, 900)
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                  deviceScaleFactor=1, mobile=mobile)

    def save(self, path):
        self.js("""(async () => {
            await document.fonts.ready;
            await Promise.all(document.getAnimations().filter(a =>
                a.effect.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {})));
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        })()""")
        png = self.call("Page.captureScreenshot", format="png")
        path.write_bytes(base64.b64decode(png["data"]))
        print(path.name, flush=True)


def page_socket(profile, process):
    port_file = Path(profile) / "DevToolsActivePort"
    for _ in range(150):
        if process.poll() is not None:
            raise RuntimeError("El navegador se cerró antes de abrir la pestaña.")
        if port_file.exists() and (lines := port_file.read_text().splitlines()):
            port = int(lines[0])
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
                for target in json.load(response):
                    if target["type"] == "page":
                        return target["webSocketDebuggerUrl"]
        time.sleep(0.1)
    raise TimeoutError("El navegador no abrió una pestaña de depuración.")


@contextmanager
def browser(executable=None):
    executable = executable or browser_path()
    # Chrome Headless Shell also runs in restricted Windows jobs without child renderers.
    flags = ["--single-process", "--disable-gpu"] if "headless-shell" in Path(executable).stem else []
    with tempfile.TemporaryDirectory(prefix="sgpanel-capture-", ignore_cleanup_errors=True) as profile:
        process = subprocess.Popen(
            [executable, *flags, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}",
             "--disable-background-networking", "--no-first-run", "--no-default-browser-check",
             "--lang=es-ES", "about:blank"],
            cwd=profile, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            with connect(page_socket(profile, process), max_size=None, proxy=None) as socket:
                page = Page(socket)
                try:
                    page.call("Runtime.enable")
                    page.viewport()
                    yield page
                finally:
                    with suppress(ConnectionClosed, TimeoutError):
                        page.call("Browser.close")
        finally:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def login(page, base, config):
    link = subprocess.run(
        [sys.executable, "-m", "sgpanel", "emergency-link", "--config", str(config)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=20,
    )
    if link.returncode or not link.stdout.strip():
        raise RuntimeError("No se pudo generar el enlace de emergencia. Revisa la configuración y el cwd.")
    # Keep the loopback origin used for the screenshots, even with an HTTPS public_url.
    url = urlsplit(link.stdout.strip().splitlines()[-1])
    if url.path != "/auth/emergency" or not url.query:
        raise RuntimeError("Enlace de emergencia inesperado.")
    page.navigate(base + url.path + "?" + url.query)
    page.wait("""location.pathname === '/' && document.readyState === 'complete' &&
        document.querySelector('.account:not([hidden])') &&
        document.querySelector('#refresh:not([aria-busy])')""", "el inicio de sesión y la primera foto")
    if page.js("document.querySelector('#state-error:not([hidden])') !== null"):
        raise RuntimeError("El panel no pudo cargar el estado inicial.")


def capture(page, base, config, out, views):
    if not views or "login" in views:
        page.navigate(base + "/login")
        page.wait("document.readyState === 'complete' && document.querySelector('#access-title')", "el acceso")
        page.save(out / "login.png")
        if views == ["login"]:
            return
    login(page, base, config)
    tabs = page.js("Array.from(document.querySelectorAll('.tabs [data-tab]:not([hidden])'), b => b.dataset.tab)")
    for name in views or tabs:
        if name == "login":
            continue
        if name not in tabs or not name.isidentifier():
            raise ValueError(f"Vista no disponible: {name}. Disponibles: login, {', '.join(tabs)}")
        page.js(f"document.getElementById('nav-{name}').click()")
        page.wait(f"document.querySelector('#tab-{name}:not([hidden]):not([aria-busy])')", name, timeout=120)
        if name == "map":
            page.wait("!document.querySelector('#map-source').textContent.startsWith('Cargando fondo')",
                      "el fondo del mapa")
        page.js("window.scrollTo(0, 0)")
        page.save(out / f"{name}.png")
        if name == "players":
            page.viewport(mobile=True)
            page.save(out / "players-mobile.png")
            page.viewport()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--browser", type=Path, help="Ruta opcional de Chrome, Edge o Chrome Headless Shell")
    parser.add_argument("--views", nargs="+", help="login y/o identificadores de pestaña separados por espacios")
    args = parser.parse_args()
    url = urlsplit(args.base_url)
    if (url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1")
            or url.username is not None or url.path.strip("/") or url.query or url.fragment):
        parser.error("--base-url debe ser el origen HTTP local del panel.")
    args.out.mkdir(parents=True, exist_ok=True)
    with browser(args.browser.resolve() if args.browser else None) as page:
        capture(page, args.base_url.rstrip("/"), args.config, args.out, args.views)
        if page.js("document.querySelector('#logout') !== null"):
            page.js("document.querySelector('#logout').click()")
            page.wait("location.pathname === '/login'", "el cierre de sesión")


if __name__ == "__main__":
    main()
