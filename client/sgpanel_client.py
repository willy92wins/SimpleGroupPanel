"""Cliente portable de SimpleGroup Panel (solo librería estándar).

Qué hace
--------
Puente local entre el navegador y el panel HTTPS del servidor DayZ. El
certificado del panel es autofirmado, así que en lugar de enseñarle al
navegador a ignorar los avisos, el cliente hace TOFU (trust on first use):

1. En el primer arranque pide host, puerto y muestra la huella SHA-256 que
   presenta el servidor. El admin la compara con la que le dio el dueño.
2. Arranca un proxy en 127.0.0.1 que reenvía cada petición al servidor por
   HTTPS comprobando, en **cada conexión**, que la huella del certificado
   coincide con la guardada. Si no coincide no se reenvía nada.

Uso
---
    sgpanel-client.exe                     # ventana tkinter
    sgpanel-client.exe --selftest --host 127.0.0.1 --port 18610 \
        --fingerprint "AA:BB:..."
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import http.server
import json
import logging
import os
import queue
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

APP_NAME = "SGPanelClient"
CONFIG_NAME = "sgpanel-client.json"
LOG_NAME = "sgpanel-client.log"
EDGE_PROFILE_DIR = "edge-profile"
MAP_NAME = "map.png"
# Ruta local (no se reenvía nunca al servidor) con el mapa del mundo generado
# desde el DayZ de este equipo.
MAP_PATH = "/__client/map.png"

REQUEST_TIMEOUT = 20.0
DEFAULT_PORT = 8443

# Cabeceras hop-by-hop (RFC 7230 §6.1) y otras que no debe reenviar un proxy.
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "expect",
}
# En la respuesta se quitan además Server/Date (los pone BaseHTTPRequestHandler)
# y HSTS: el tramo navegador -> proxy es HTTP local, HSTS lo rompería.
DROP_RESPONSE_HEADERS = HOP_BY_HOP | {"server", "date", "strict-transport-security"}

log = logging.getLogger("sgpanel.client")


# ---------------------------------------------------------------------------
# Huellas
# ---------------------------------------------------------------------------
def fingerprint_der(der: bytes) -> str:
    """SHA-256 del DER del certificado en formato openssl (`AA:BB:...`)."""
    digest = hashlib.sha256(der).digest()
    return ":".join(f"{byte:02X}" for byte in digest)


def normalize_fingerprint(value: str) -> str:
    """Compara solo los nibbles hex: tolera espacios, ':' o minúsculas."""
    return re.sub(r"[^0-9A-Fa-f]", "", value or "").upper()


def fetch_fingerprint(host: str, port: int, timeout: float = REQUEST_TIMEOUT) -> str:
    """Huella que presenta el servidor (sin verificar: es el paso TOFU)."""
    context = _client_tls_context()
    with socket.create_connection((host, int(port)), timeout=timeout) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls_sock:
            der = tls_sock.getpeercert(binary_form=True)
    if not der:
        raise ConnectionError("el servidor no presentó certificado")
    return fingerprint_der(der)


def _client_tls_context() -> ssl.SSLContext:
    # verify_mode=CERT_NONE es deliberado: la identidad se comprueba contra la
    # huella guardada en cada conexión (más abajo), no contra una CA.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


# ---------------------------------------------------------------------------
# Configuración y rutas
# ---------------------------------------------------------------------------
def app_dir() -> Path:
    """Carpeta del exe (congelado) o del módulo (desde el repo)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".sgp-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def data_dir() -> Path:
    """Junto al exe si se puede escribir; si no, %APPDATA%\\SGPanelClient."""
    local = app_dir()
    if _is_writable(local):
        return local
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    fallback = Path(appdata) / APP_NAME
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def config_path(explicit: str | None = None) -> Path:
    return Path(explicit) if explicit else data_dir() / CONFIG_NAME


@dataclass
class ClientConfig:
    host: str
    port: int
    fingerprint: str
    path: Path | None = None

    @classmethod
    def load(cls, path: Path) -> "ClientConfig | None":
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            host = str(doc["host"]).strip()
            port = int(doc["port"])
            fingerprint = str(doc["fingerprint"]).strip()
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not host or not (0 < port < 65536) or not normalize_fingerprint(fingerprint):
            return None
        return cls(host=host, port=port, fingerprint=fingerprint, path=path)

    def save(self, path: Path | None = None) -> Path:
        target = path or self.path or (data_dir() / CONFIG_NAME)
        target.write_text(
            json.dumps(
                {"host": self.host, "port": self.port, "fingerprint": self.fingerprint},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        self.path = target
        return target


# ---------------------------------------------------------------------------
# Proxy local
# ---------------------------------------------------------------------------
class ProxyError(Exception):
    """Fallo al hablar con el servidor; el proxy responde 502."""


class FingerprintMismatch(ProxyError):
    def __init__(self, expected: str, actual: str, host: str, port: int):
        self.expected = expected
        self.actual = actual
        self.host = host
        self.port = int(port)
        super().__init__(
            f"la huella del certificado no coincide ({host}:{port}): "
            f"esperada {expected}, recibida {actual}"
        )


class LocalProxy:
    """Proxy HTTP en 127.0.0.1 con pinning SHA-256 por conexión."""

    def __init__(
        self,
        host: str,
        port: int,
        fingerprint: str,
        *,
        timeout: float = REQUEST_TIMEOUT,
        on_mismatch: Callable[[str], None] | None = None,
        map_service: Any = None,
        map_pbo: str | os.PathLike[str] | None = None,
        map_cache: str | os.PathLike[str] | None = None,
        map_max_size: int = 2048,
    ):
        self.host = host
        self.port = int(port)
        self.fingerprint = fingerprint.strip()
        self.timeout = timeout
        self.on_mismatch = on_mismatch

        self.mismatch: tuple[str, str] | None = None
        self._mismatch_lock = threading.Lock()
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

        # Mapa generado en local: nunca se pide al servidor.
        self._map_lock = threading.Lock()
        self._map_service = map_service
        self._map_pbo = map_pbo
        self._map_cache = map_cache
        self._map_max_size = map_max_size

    @property
    def map_service(self):
        """Servicio perezoso de ``/__client/map.png`` (importa gamemap al usarlo)."""
        with self._map_lock:
            if self._map_service is None:
                from sgpanel.gamemap import MapService

                cache = Path(self._map_cache) if self._map_cache else data_dir() / MAP_NAME
                self._map_service = MapService(
                    cache, pbo_path=self._map_pbo, max_size=self._map_max_size
                )
            return self._map_service

    # -- ciclo de vida ----------------------------------------------------
    @property
    def local_port(self) -> int:
        if self._httpd is None:
            raise RuntimeError("proxy sin arrancar")
        return int(self._httpd.server_address[1])

    @property
    def local_url(self) -> str:
        return f"http://127.0.0.1:{self.local_port}/"

    def start(self) -> int:
        httpd = _ProxyServer(("127.0.0.1", 0), _ProxyHandler, self)
        httpd.daemon_threads = True
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="sgp-proxy", daemon=True)
        self._thread.start()
        log.info("proxy local en %s -> https://%s:%s", self.local_url, self.host, self.port)
        return self.local_port

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> "LocalProxy":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    # -- pinning ----------------------------------------------------------
    def report_mismatch(self, actual: str) -> None:
        with self._mismatch_lock:
            self.mismatch = (self.fingerprint, actual)
        log.error("HUELLA NO COINCIDE: esperada %s, recibida %s", self.fingerprint, actual)
        if self.on_mismatch is not None:
            try:
                self.on_mismatch(actual)
            except Exception:  # un callback de UI no debe tumbar el proxy
                log.exception("fallo en on_mismatch")

    def clear_mismatch(self) -> None:
        with self._mismatch_lock:
            self.mismatch = None

    def _connect_verified(self) -> ssl.SSLSocket:
        """Abre TLS y comprueba la huella. Sin coincidencia se cierra y se corta."""
        context = _client_tls_context()
        try:
            raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise ProxyError(f"no se puede conectar a {self.host}:{self.port}: {exc}") from exc
        try:
            tls_sock = context.wrap_socket(raw, server_hostname=self.host)
        except (OSError, ssl.SSLError) as exc:
            raw.close()
            raise ProxyError(f"TLS con {self.host}:{self.port} falló: {exc}") from exc

        der = tls_sock.getpeercert(binary_form=True)
        if not der:
            tls_sock.close()
            raise ProxyError(f"{self.host}:{self.port} no presentó certificado")
        actual = fingerprint_der(der)
        if normalize_fingerprint(actual) != normalize_fingerprint(self.fingerprint):
            tls_sock.close()
            raise FingerprintMismatch(self.fingerprint, actual, self.host, self.port)
        return tls_sock

    def forward(
        self,
        method: str,
        path: str,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        tls_sock = self._connect_verified()
        conn: http.client.HTTPConnection | None = None
        try:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            conn.sock = tls_sock  # ya conectado y verificado
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", self._host_header())
            for name, value in headers:
                lowered = name.lower()
                if lowered in HOP_BY_HOP or lowered in ("host", "content-length"):
                    continue
                conn.putheader(name, value)
            if body or method.upper() in ("POST", "PUT", "PATCH"):
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body if body else None)
            response = conn.getresponse()
            payload = response.read()
            return response.status, response.getheaders(), payload
        except (OSError, http.client.HTTPException) as exc:
            raise ProxyError(f"error hablando con {self.host}:{self.port}: {exc}") from exc
        finally:
            if conn is not None:
                conn.close()
            else:
                tls_sock.close()

    def _host_header(self) -> str:
        return self.host if self.port == 443 else f"{self.host}:{self.port}"


class _ProxyServer(http.server.ThreadingHTTPServer):
    """Servidor local con referencia al proxy que aplica el pinning."""

    proxy: "LocalProxy"

    def __init__(self, address: tuple[str, int], handler: type[http.server.BaseHTTPRequestHandler], proxy: "LocalProxy"):
        self.proxy = proxy
        super().__init__(address, handler)


class _ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SGPanelClient"
    sys_version = ""

    # Silencia el log por petición; queda el log propio en forward/errores.
    def log_message(self, format: str, *args: Any) -> None:
        log.debug("proxy: " + format, *args)

    def _handle(self) -> None:
        proxy: LocalProxy = self.server.proxy  # type: ignore[attr-defined]
        self.close_connection = True
        try:
            body = _read_body(self)
        except ValueError as exc:
            self._send_html(400, f"<p>Petición inválida: {_escape(str(exc))}</p>", "Petición inválida")
            return

        if self.command in ("GET", "HEAD") and self.path.split("?")[0] == MAP_PATH:
            self._serve_map(proxy)
            return

        try:
            status, headers, payload = proxy.forward(
                self.command, self.path, list(self.headers.items()), body
            )
        except FingerprintMismatch as exc:
            proxy.report_mismatch(exc.actual)
            self._mismatch_response(exc)
            return
        except ProxyError as exc:
            log.error("proxy: %s", exc)
            self._send_html(
                502,
                f"<p>No se pudo hablar con <b>{_escape(proxy.host)}:{proxy.port}</b>.</p>"
                f"<pre>{_escape(str(exc))}</pre>",
                "Servidor no disponible",
            )
            return

        self._relay(self.command, status, headers, payload)

    def _serve_map(self, proxy: LocalProxy) -> None:
        """Sirve el mapa local: 200 listo, 503 generándose, 404 sin juego."""
        try:
            service = proxy.map_service
        except Exception as exc:  # import roto en un empaquetado incompleto
            log.error("mapa: %s", exc)
            self._send_text(500, f"el cliente no puede generar el mapa: {exc}")
            return
        status, payload, retry_after = service.status()
        if status == 200 and payload is not None:
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD" and payload:
                self.wfile.write(payload)
            return
        if status == 503:
            body = (
                "<h1>Preparando el mapa</h1>"
                "<p>Se está generando la imagen del mundo desde tu DayZ. "
                "Vuelve a cargar en unos segundos.</p>"
            ).encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Retry-After", str(retry_after or 3))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        if status == 404:
            self._send_text(
                404,
                "No se encontró el mapa: este equipo no tiene DayZ instalado "
                "(o el PBO encontrado es el del servidor y solo trae stubs).",
            )
            return
        self._send_text(status, (payload or b"error").decode("utf-8", "replace"))

    def _send_text(self, status: int, message: str) -> None:
        body = message.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _relay(
        self,
        method: str,
        status: int,
        headers: list[tuple[str, str]],
        payload: bytes,
    ) -> None:
        has_body = method.upper() != "HEAD" and status not in (204, 304)
        self.send_response(status)
        forwarded_length = None
        for name, value in headers:
            lowered = name.lower()
            if lowered in DROP_RESPONSE_HEADERS:
                continue
            if lowered == "content-length":
                forwarded_length = value
                continue
            self.send_header(name, value)
        if has_body:
            self.send_header("Content-Length", str(len(payload)))
        elif forwarded_length is not None:
            # HEAD/304 conservan el tamaño anunciado por el servidor.
            self.send_header("Content-Length", forwarded_length)
        self.send_header("Connection", "close")
        self.end_headers()
        if has_body and payload:
            self.wfile.write(payload)

    def _mismatch_response(self, exc: FingerprintMismatch) -> None:
        html = f"""
<h1>Certificado no coincide</h1>
<p>El servidor <b>{_escape(exc.host)}:{exc.port}</b> presenta un certificado distinto
del que se guardó la primera vez.</p>
<table>
  <tr><th>Esperada</th><td><code>{_escape(exc.expected)}</code></td></tr>
  <tr><th>Recibida</th><td><code>{_escape(exc.actual)}</code></td></tr>
</table>
<p><b>No se ha reenviado ninguna petición.</b> Esto puede ser una suplantación
(servidor falso) o que el dueño haya regenerado el certificado. Cierra esta
pestaña y usa «Re-confiar» en la ventana del cliente solo si el dueño te ha
confirmado la huella nueva.</p>
"""
        self._send_html(502, html, "Certificado no coincide — petición bloqueada", alert=True)

    def _send_html(self, status: int, body: str, title: str, alert: bool = False) -> None:
        page = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><title>{_escape(title)}</title>
<style>
body{{font-family:system-ui,Segoe UI,sans-serif;background:#1b1b1f;color:#eee;margin:0;padding:2rem}}
main{{max-width:44rem;margin:auto;background:#25252b;border:1px solid #444;border-radius:8px;padding:1.5rem}}
h1{{color:{'#ff5c5c' if alert else '#ffb84d'};margin-top:0}}
table{{border-collapse:collapse;margin:1rem 0}}
th,td{{border:1px solid #444;padding:.4rem .6rem;text-align:left;font-size:.9rem}}
code{{background:#111;padding:.15rem .3rem;border-radius:3px;word-break:break-all}}
pre{{white-space:pre-wrap;background:#111;padding:.6rem;border-radius:4px}}
</style></head><body><main>{body}</main></body></html>"""
        data = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    do_GET = _handle
    do_HEAD = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_OPTIONS = _handle


def _read_body(handler: http.server.BaseHTTPRequestHandler) -> bytes:
    transfer_encoding = (handler.headers.get("Transfer-Encoding") or "").lower()
    if "chunked" in transfer_encoding:
        chunks: list[bytes] = []
        while True:
            line = handler.rfile.readline(65536).strip()
            if not line:
                break
            try:
                size = int(line.split(b";", 1)[0], 16)
            except ValueError as exc:
                raise ValueError("tamaño de chunk inválido") from exc
            if size == 0:
                while True:  # trailers
                    trailer = handler.rfile.readline(65536)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            chunks.append(handler.rfile.read(size))
            handler.rfile.read(2)  # CRLF del chunk
        return b"".join(chunks)
    length_text = handler.headers.get("Content-Length")
    if not length_text:
        return b""
    try:
        length = int(length_text)
    except ValueError as exc:
        raise ValueError("Content-Length inválido") from exc
    if length < 0:
        raise ValueError("Content-Length negativo")
    return handler.rfile.read(length)


def _escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ---------------------------------------------------------------------------
# Navegador
# ---------------------------------------------------------------------------
def find_edge() -> str | None:
    candidates = [
        shutil.which("msedge"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def open_panel(url: str) -> None:
    """Abre el panel con Edge en modo app; si no hay Edge, con el navegador por defecto."""
    edge = find_edge()
    if edge:
        profile_dir = data_dir() / EDGE_PROFILE_DIR
        profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(
                [edge, f"--app={url}", f"--user-data-dir={profile_dir}"],
                close_fds=True,
            )
            log.info("Edge en modo app: %s", url)
            return
        except OSError:
            log.exception("no se pudo lanzar Edge; abro el navegador por defecto")
    webbrowser.open(url)
    log.info("navegador por defecto: %s", url)


# ---------------------------------------------------------------------------
# Ventana tkinter
# ---------------------------------------------------------------------------
class ClientWindow:
    def __init__(self, store_path: Path):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.store_path = store_path
        self.proxy: LocalProxy | None = None
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.pending_fingerprint: str | None = None

        self.root = tk.Tk()
        self.root.title("SimpleGroup Panel — cliente")
        self.root.minsize(560, 300)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        frame = ttk.Frame(self.root, padding=14)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        self.host_var = tk.StringVar()
        self.port_var = tk.StringVar(value=str(DEFAULT_PORT))
        self.fp_var = tk.StringVar(value="(sin comprobar)")
        self.status_var = tk.StringVar(value="Introduce el host y el puerto del servidor.")

        ttk.Label(frame, text="Servidor").grid(row=0, column=0, sticky="w", pady=3)
        self.host_entry = ttk.Entry(frame, textvariable=self.host_var)
        self.host_entry.grid(row=0, column=1, columnspan=2, sticky="ew", pady=3)

        ttk.Label(frame, text="Puerto").grid(row=1, column=0, sticky="w", pady=3)
        self.port_entry = ttk.Entry(frame, textvariable=self.port_var, width=10)
        self.port_entry.grid(row=1, column=1, sticky="w", pady=3)

        self.check_btn = ttk.Button(frame, text="Comprobar certificado", command=self.check_fingerprint)
        self.check_btn.grid(row=1, column=2, sticky="e", pady=3)

        ttk.Label(frame, text="Huella SHA-256").grid(row=2, column=0, sticky="nw", pady=3)
        self.fp_label = ttk.Label(
            frame,
            textvariable=self.fp_var,
            wraplength=380,
            relief="sunken",
            padding=4,
            font=("Consolas", 8),
        )
        self.fp_label.grid(row=2, column=1, columnspan=2, sticky="ew", pady=3)

        self.trust_btn = ttk.Button(frame, text="Confiar y conectar", command=self.trust)
        self.trust_btn.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 3))

        self.status_label = ttk.Label(frame, textvariable=self.status_var, foreground="#555")
        self.status_label.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 3))

        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        buttons.columnconfigure(0, weight=1)
        self.open_btn = ttk.Button(buttons, text="Abrir panel", command=self.open_browser, state="disabled")
        self.open_btn.grid(row=0, column=1, padx=4)
        self.retrust_btn = ttk.Button(buttons, text="Re-confiar…", command=self.retrust, state="disabled")
        self.retrust_btn.grid(row=0, column=2, padx=4)
        ttk.Button(buttons, text="Salir", command=self.close).grid(row=0, column=3, padx=4)

        self.root.after(150, self._poll)

        saved = ClientConfig.load(store_path)
        if saved is not None:
            self.host_var.set(saved.host)
            self.port_var.set(str(saved.port))
            self.fp_var.set(saved.fingerprint)
            self.root.after(200, lambda: self.start_proxy(saved))
        else:
            self.host_entry.focus_set()

    # -- helpers ----------------------------------------------------------
    def _parse_target(self) -> tuple[str, int] | None:
        host = self.host_var.get().strip()
        try:
            port = int(self.port_var.get().strip())
        except ValueError:
            port = 0
        if not host or not (0 < port < 65536):
            self._set_status("Host o puerto inválidos.", error=True)
            return None
        return host, port

    def _set_status(self, text: str, error: bool = False) -> None:
        self.status_var.set(text)
        self.status_label.configure(foreground="#b00020" if error else "#2e7d32")

    def _worker(self, fn: Callable[[], Any], kind: str) -> None:
        def run() -> None:
            try:
                self.events.put((kind, fn()))
            except Exception as exc:  # se muestra en la UI
                self.events.put(("error", str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "fingerprint":
                    self._fingerprint_ready(str(payload))
                elif kind == "error":
                    self._set_status(f"Error: {payload}", error=True)
                    self.check_btn.configure(state="normal")
                elif kind == "mismatch":
                    self._mismatch(str(payload))
                elif kind == "refingerprint":
                    self._retrust_ready(str(payload))
        except queue.Empty:
            pass
        self.root.after(150, self._poll)

    # -- acciones ---------------------------------------------------------
    def check_fingerprint(self) -> None:
        target = self._parse_target()
        if target is None:
            return
        host, port = target
        self._set_status("Conectando para leer el certificado…")
        self.check_btn.configure(state="disabled")
        self._worker(lambda: fetch_fingerprint(host, port), "fingerprint")

    def _fingerprint_ready(self, fingerprint: str) -> None:
        self.check_btn.configure(state="normal")
        self.pending_fingerprint = fingerprint
        self.fp_var.set(fingerprint)
        self._set_status(
            "Compara esta huella con la que te dio el dueño. Si coincide, pulsa «Confiar y conectar»."
        )

    def trust(self) -> None:
        target = self._parse_target()
        if target is None:
            return
        host, port = target
        fingerprint = self.pending_fingerprint or self.fp_var.get().strip()
        if not normalize_fingerprint(fingerprint):
            self._set_status("Primero comprueba el certificado.", error=True)
            return
        config = ClientConfig(host=host, port=port, fingerprint=fingerprint, path=self.store_path)
        try:
            config.save(self.store_path)
        except OSError as exc:
            self._set_status(f"No se pudo guardar la configuración: {exc}", error=True)
            return
        self.start_proxy(config)

    def start_proxy(self, config: ClientConfig) -> None:
        if self.proxy is not None:
            self.proxy.stop()
            self.proxy = None
        proxy = LocalProxy(
            config.host,
            config.port,
            config.fingerprint,
            on_mismatch=lambda actual: self.events.put(("mismatch", actual)),
        )
        try:
            proxy.start()
        except OSError as exc:
            self._set_status(f"No se pudo abrir el proxy local: {exc}", error=True)
            return
        self.proxy = proxy
        self.fp_var.set(config.fingerprint)
        self.open_btn.configure(state="normal")
        self.retrust_btn.configure(state="disabled")
        self._set_status(
            f"Conectado a https://{config.host}:{config.port} — proxy {proxy.local_url}"
        )
        self.open_browser()

    def _mismatch(self, actual: str) -> None:
        self.open_btn.configure(state="disabled")
        self.retrust_btn.configure(state="normal")
        self._set_status(
            "CERTIFICADO NO COINCIDE: no se reenvía nada. Posible suplantación o "
            "certificado regenerado. Usa «Re-confiar…» solo si el dueño lo confirma.",
            error=True,
        )
        try:
            from tkinter import messagebox

            messagebox.showwarning(
                "Certificado no coincide",
                "El servidor presenta una huella distinta a la guardada.\n\n"
                f"Recibida: {actual}\n\nNo se ha reenviado ninguna petición.",
            )
        except Exception:
            pass

    def retrust(self) -> None:
        from tkinter import messagebox

        if not messagebox.askyesno(
            "Re-confiar",
            "Solo continúa si el dueño del servidor te ha confirmado que ha "
            "regenerado el certificado.\n\n¿Quieres leer la huella nueva?",
            icon="warning",
        ):
            return
        target = self._parse_target()
        if target is None:
            return
        host, port = target
        self._set_status("Leyendo la huella nueva…")
        self._worker(lambda: fetch_fingerprint(host, port), "refingerprint")

    def _retrust_ready(self, fingerprint: str) -> None:
        from tkinter import messagebox

        if not messagebox.askyesno(
            "Confirmar huella nueva",
            "Huella que presenta ahora el servidor:\n\n"
            f"{fingerprint}\n\n¿Coincide exactamente con la que te dio el dueño?",
            icon="warning",
        ):
            self._set_status("Re-confianza cancelada.", error=True)
            return
        config = ClientConfig(
            host=self.host_var.get().strip(),
            port=int(self.port_var.get().strip()),
            fingerprint=fingerprint,
            path=self.store_path,
        )
        try:
            config.save(self.store_path)
        except OSError as exc:
            self._set_status(f"No se pudo guardar la configuración: {exc}", error=True)
            return
        self.start_proxy(config)

    def open_browser(self) -> None:
        if self.proxy is None:
            return
        open_panel(self.proxy.local_url)

    def close(self) -> None:
        if self.proxy is not None:
            self.proxy.stop()
            self.proxy = None
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def run_gui(store_path: Path) -> int:
    try:
        window = ClientWindow(store_path)
    except ImportError:
        log.error("tkinter no está disponible en este equipo")
        return 2
    window.run()
    return 0


# ---------------------------------------------------------------------------
# Selftest (sin GUI)
# ---------------------------------------------------------------------------
def _say(line: str) -> None:
    log.info(line)
    try:
        if sys.stdout is not None:
            print(line, flush=True)
    except Exception:
        pass


def run_selftest(host: str, port: int, fingerprint: str) -> int:
    """Arranca el proxy, hace GET /login por él y sale 0 si llega un 200."""
    if not host or not (0 < int(port) < 65536) or not normalize_fingerprint(fingerprint):
        _say("SELFTEST ERROR: faltan --host, --port o --fingerprint")
        return 2

    proxy = LocalProxy(host, int(port), fingerprint)
    try:
        proxy.start()
    except OSError as exc:
        _say(f"SELFTEST ERROR: no se pudo abrir el proxy local: {exc}")
        return 2

    status = 0
    try:
        conn = http.client.HTTPConnection("127.0.0.1", proxy.local_port, timeout=REQUEST_TIMEOUT)
        try:
            conn.request("GET", "/login")
            response = conn.getresponse()
            body = response.read()
            status = response.status
            hsts = response.getheader("Strict-Transport-Security")
            _say(f"SELFTEST /login status={status} bytes={len(body)} hsts={hsts!r}")
            _say(f"SELFTEST proxy={proxy.local_url} servidor=https://{host}:{port}")
            _say(f"SELFTEST huella={fingerprint}")
        finally:
            conn.close()
    except OSError as exc:
        _say(f"SELFTEST ERROR: {exc}")
        return 2
    finally:
        proxy.stop()

    if proxy.mismatch is not None:
        expected, actual = proxy.mismatch
        _say(f"SELFTEST FALLO: huella esperada {expected}, recibida {actual}")
        return 1
    if status != 200:
        _say(f"SELFTEST FALLO: /login devolvió {status}")
        return 1
    _say("SELFTEST OK")
    return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def _setup_logging(directory: Path) -> None:
    handler: logging.Handler
    try:
        handler = logging.FileHandler(directory / LOG_NAME, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.handlers[:] = [handler]
    log.setLevel(logging.INFO)
    log.propagate = False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sgpanel-client", description="Cliente portable de SimpleGroup Panel")
    parser.add_argument("--selftest", action="store_true", help="sin GUI: proxy + GET /login y salir")
    parser.add_argument("--host", help="servidor (para --selftest)")
    parser.add_argument("--port", type=int, help="puerto del servidor (para --selftest)")
    parser.add_argument("--fingerprint", help="huella SHA-256 esperada (para --selftest)")
    parser.add_argument("--config", help="ruta alternativa de sgpanel-client.json")
    args = parser.parse_args(argv)

    _setup_logging(data_dir())

    if args.selftest:
        return run_selftest(args.host or "", args.port or 0, args.fingerprint or "")

    return run_gui(config_path(args.config))


if __name__ == "__main__":
    raise SystemExit(main())
