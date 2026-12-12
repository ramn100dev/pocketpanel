"""Que solo la propia página del panel pueda usarlo.

El panel tiene terminal y Docker: basta con que el navegador de quien ha entrado haga una petición por él para que
sea grave. La cookie es SameSite=Strict, que para las webs de otros sitios, pero no para las del mismo «sitio»: con
el panel en http://<IP>:9300, cualquier otro puerto de esa IP lo es (otra app, un contenedor de pruebas…); con un
dominio, cualquier subdominio hermano. Así que, además:

- Lo que cambia algo (todo lo que no es GET/HEAD/OPTIONS) y los WebSocket (la terminal) solo valen desde el mismo
  origen: Sec-Fetch-Site same-origin/none (lo manda todo navegador actual); si no viene, Origin tiene que ser el
  mismo host que la petición. Lo que no viene de un navegador (otro panel con su clave, curl) no manda ninguno.
- Solo se contesta a nombres conocidos (contra el DNS rebinding: una web que hace que su dominio apunte a la IP del
  panel): IPs, nombres sin punto (los de la red de casa o de Tailscale), *.ts.net, *.local, localhost y los de
  PANEL_ALLOWED_HOSTS (el dominio del proxy, si lo hay).
- Nadie puede meter el panel en un iframe.
"""
import ipaddress
import json
import logging
from urllib.parse import urlsplit

log = logging.getLogger("pocketpanel")

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SAFE_SITES = {b"same-origin", b"none"}
FRAME_HEADERS = [(b"x-frame-options", b"DENY"), (b"content-security-policy", b"frame-ancestors 'none'")]


def host_name(host: str) -> str:
    """El nombre de un Host (sin puerto ni corchetes), en minúsculas."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def allowed_host(host: str, extra: frozenset) -> bool:
    name = host_name(host).rstrip(".")
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True  # a una IP no se le puede cambiar el DNS
    except ValueError:
        pass
    return ("." not in name or name.endswith((".ts.net", ".local", ".localhost")) or name == "localhost"
            or name in extra)


def parse_hosts(v: str) -> frozenset:
    return frozenset(host_name(x).rstrip(".") for x in (v or "").replace(";", ",").split(",") if x.strip())


class SameOriginGuard:
    """Middleware ASGI: ver el docstring del módulo."""

    def __init__(self, app, allowed_hosts: str = ""):
        self.app = app
        self.extra = parse_hosts(allowed_hosts)
        self.warned: set = set()

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"").decode("latin-1")
        if not allowed_host(host, self.extra):
            name = host_name(host)
            if name not in self.warned and len(self.warned) < 50:
                self.warned.add(name)
                log.warning("petición con Host «%s» rechazada: si es tuyo, añádelo a PANEL_ALLOWED_HOSTS", name)
            return await self._deny(kind, scope, receive, send, 421,
                                    f"este panel no contesta a «{name}»: añádelo a PANEL_ALLOWED_HOSTS en el .env")
        if (kind == "websocket" or scope.get("method") not in SAFE_METHODS) and not self.same_origin(headers, host):
            return await self._deny(kind, scope, receive, send, 403, "petición de otra web: no")
        if kind == "http":
            async def framed(msg):
                if msg["type"] == "http.response.start":
                    have = {k.lower() for k, _ in msg.get("headers", [])}
                    msg["headers"] = list(msg.get("headers", [])) + [h for h in FRAME_HEADERS if h[0] not in have]
                await send(msg)
            return await self.app(scope, receive, framed)
        return await self.app(scope, receive, send)

    @staticmethod
    def same_origin(headers: dict, host: str) -> bool:
        site = headers.get(b"sec-fetch-site")
        if site is not None:
            return site in SAFE_SITES
        origin = headers.get(b"origin")
        if origin is None:
            return True  # no es un navegador (otro panel, curl): no lleva la cookie de nadie
        try:
            got = urlsplit(origin.decode("latin-1")).netloc.lower()
        except ValueError:
            return False
        return bool(got) and got == host.strip().lower()

    async def _deny(self, kind, scope, receive, send, status, text):
        if kind == "websocket":
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 4403})
            return
        body = json.dumps({"detail": text}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                *FRAME_HEADERS]})
        await send({"type": "http.response.body", "body": body})
