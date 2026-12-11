"""Comprobación del despliegue V3 desde FUERA del servidor (solo biblioteca estándar).

Se lanza desde otro equipo con Python, contra el dominio público, cuando Caddy y el panel ya
están arrancados (`deploy/DEPLOY.md` §1-§6). No inicia sesión ni toca datos: solo comprueba lo
que cualquiera puede ver desde internet. Lo que necesita una persona (login con Steam real,
ficha, alerta) está en `docs/PRUEBA-DESPLIEGUE-V3.md`.

    python deploy/check_deploy.py https://panel.example.duckdns.org

Sale 0 si todo pasa. Una línea por comprobación: OK / FAIL / AVISO.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import sys
import urllib.parse

TIMEOUT = 15
results: list[tuple[str, str]] = []


def report(state: str, name: str, detail: str = "") -> None:
    results.append((state, name))
    print(f"{state:<5} {name}" + (f" -- {detail}" if detail else ""), flush=True)


def check(name: str, ok: bool, detail: str = "") -> None:
    report("OK" if ok else "FAIL", name, detail)


def request(base: urllib.parse.SplitResult, method: str, path: str, *, body: bytes | None = None,
            headers: dict[str, str] | None = None, https: bool = True):
    if https:
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            base.hostname, base.port or 443, timeout=TIMEOUT, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(base.hostname, 80, timeout=TIMEOUT)
    conn.request(method, path, body=body, headers=headers or {})
    response = conn.getresponse()
    pairs = response.getheaders()
    found = {k.lower(): v for k, v in pairs}
    found["set-cookie"] = " || ".join(v for k, v in pairs if k.lower() == "set-cookie")
    return response.status, found, response.read().decode("utf-8", "replace")


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0].startswith("https://"):
        print(__doc__)
        return 2
    public = argv[0].rstrip("/")
    base = urllib.parse.urlsplit(public)
    host = base.hostname or ""

    # 1. DNS y certificado de confianza (Let's Encrypt): la verificación por defecto de Python.
    try:
        addresses = sorted({info[4][0] for info in socket.getaddrinfo(host, 443)})
        check("el dominio resuelve", bool(addresses), ", ".join(addresses))
    except OSError as exc:
        check("el dominio resuelve", False, str(exc))
        return 1
    try:
        status, headers, body = request(base, "GET", "/login")
        check("HTTPS con certificado de confianza y /login responde", status == 200, str(status))
    except ssl.SSLError as exc:
        check("HTTPS con certificado de confianza", False, str(exc))
        return 1
    except OSError as exc:
        check("HTTPS responde", False, str(exc))
        return 1

    # 2. Página de login en modo Steam y cabeceras de Caddy.
    check("la página ofrece «Entrar con Steam»", "Entrar con Steam" in body)
    hsts = headers.get("strict-transport-security", "")
    check("HSTS activo", "max-age=" in hsts, hsts)
    check("sin cabecera Server (Caddy la quita)", "server" not in headers, headers.get("server", ""))
    check("CSP presente", "content-security-policy" in headers, headers.get("content-security-policy", "")[:60])

    # 3. HTTP redirige a HTTPS (y el 80 sigue abierto para Let's Encrypt).
    try:
        status, headers_http, _ = request(base, "GET", "/login", https=False)
        location = headers_http.get("location", "")
        check("HTTP redirige a HTTPS", status in (301, 302, 307, 308) and location.startswith("https://"),
              f"{status} {location}")
    except OSError as exc:
        check("HTTP (puerto 80) responde con redirección", False, str(exc))

    # 4. El puerto del panel no llega desde fuera.
    try:
        with socket.create_connection((host, 8443), timeout=5):
            check("el puerto 8443 del panel NO es accesible desde fuera", False, "conecta: cierra la regla del router/firewall")
    except OSError:
        check("el puerto 8443 del panel NO es accesible desde fuera", True)

    # 5. Login con Steam: redirección con return_to y realm del dominio público.
    status, headers, _ = request(base, "GET", "/auth/steam")
    location = headers.get("location", "")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    return_to = query.get("openid.return_to", [""])[0]
    check("/auth/steam redirige a Steam", status in (302, 303, 307)
          and location.startswith("https://steamcommunity.com/openid/login"), f"{status} {location[:70]}")
    check("return_to apunta a este dominio (public_url correcta)",
          return_to.startswith(public + "/auth/steam/return"), return_to[:90])
    check("realm es este dominio", query.get("openid.realm", [""])[0].rstrip("/") == public,
          query.get("openid.realm", [""])[0])
    check("la cookie de estado de OpenID es Secure y HttpOnly",
          "Secure" in headers["set-cookie"] and "HttpOnly" in headers["set-cookie"], headers["set-cookie"][:90])

    # 6. Sin sesión, nada de datos; retornos falsos y cuerpos grandes rechazados.
    for path in ("/api/state", "/api/me", "/api/users"):
        status, _, _ = request(base, "GET", path)
        check(f"{path} sin sesión es 401", status == 401, str(status))
    status, _, _ = request(base, "POST", "/login", body=b"password=x",
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
    check("POST /login es 404 en modo steam", status == 404, str(status))
    status, _, _ = request(base, "GET", "/auth/steam/return?openid.mode=id_res")
    check("un retorno de Steam falsificado es 403", status == 403, str(status))
    status, _, _ = request(base, "POST", "/api/session/touch", body=b"x" * 70_000,
                           headers={"Content-Type": "application/json"})
    check("un cuerpo de 70 KB es 413", status == 413, str(status))
    status, _, _ = request(base, "GET", "/auth/emergency?t=token-inventado")
    check("un enlace de emergencia inventado no abre sesión", status in (403, 404), str(status))

    # 7. IP real: un X-Forwarded-For falso no debe colarse (lo confirma la auditoría, ver guion).
    request(base, "GET", "/auth/steam/return?openid.mode=id_res", headers={"X-Forwarded-For": "198.51.100.77"})
    report("AVISO", "mira en Auditoría el último login_failed: su IP debe ser la tuya, no 198.51.100.77")

    failed = [name for state, name in results if state == "FAIL"]
    print(f"\n{len([1 for s, _ in results if s == 'OK'])} OK, {len(failed)} FAIL")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
