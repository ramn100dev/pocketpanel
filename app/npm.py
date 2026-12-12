"""Nginx Proxy Manager: la cuenta del panel (una para todos los módulos) y un cliente de su API.

La cuenta (correo y contraseña de NPM) se guarda en data/secrets.json, sección «npm», y nunca sale por la API. Un módulo
puede aportar una de donde ya la tuviera (`sources`, p. ej. Clientes desde el host) y enterarse cuando se cambia
(`on_save`, p. ej. Clientes la copia para sus scripts)."""
import ipaddress
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from .secrets import load_secrets, save_secrets

log = logging.getLogger(__name__)
DEFAULT_API = "http://127.0.0.1:81"

DOMAIN_RE = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
NPM_IMAGE_RE = re.compile(r"nginx-proxy-manager", re.I)
# Lo que se añade a un host nuevo: descargas grandes sin pasar por el disco del proxy
# Lo que lleva el host que crea el panel: la IP del visitante es la de la conexión (NPM, si no, se fía de X-Real-IP si
# llega de la LAN, de Docker o de una CDN, y cualquiera de ahí podría hacerse pasar por otra IP ante el límite de
# intentos de las contraseñas) y descargas grandes sin cortes ni búfer.
ADVANCED = ("set_real_ip_from 127.0.0.1/32;\n"
            "proxy_buffering off;\nproxy_read_timeout 3600s;\nproxy_send_timeout 3600s;")


class NPMError(ValueError):
    """Algo que decirle al usuario (la API contesta 400 con el mensaje)."""


def npm_hint(containers: list) -> dict | None:
    """El contenedor de Nginx Proxy Manager en marcha y la dirección de su API (el puerto de administración, el 81)."""
    for c in containers:
        if c.get("State") != "running" or not NPM_IMAGE_RE.search(c.get("Image") or ""):
            continue
        name = ((c.get("Names") or ["?"])[0]).lstrip("/")
        pub = next((p.get("PublicPort") for p in c.get("Ports") or [] if p.get("PrivatePort") == 81 and p.get("PublicPort")), None)
        if pub:
            return {"name": name, "api": f"http://127.0.0.1:{pub}"}
        ip = next((n.get("IPAddress") for n in ((c.get("NetworkSettings") or {}).get("Networks") or {}).values()
                   if n.get("IPAddress")), "")
        return {"name": name, "api": f"http://{ip}:81" if ip else ""}
    return None


def domain_of(v) -> str:
    d = str(v or "").strip().lower().removeprefix("https://").removeprefix("http://").rstrip("/")
    if not DOMAIN_RE.fullmatch(d):
        raise NPMError("dominio no válido: pon solo el nombre, p. ej. archivos.tudominio.com")
    return d


def api_of(v) -> str:
    u = urlsplit(str(v or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname or u.path.strip("/") not in ("", "api") or u.query:
        raise NPMError("dirección de NPM no válida: p. ej. http://127.0.0.1:81")
    return f"{u.scheme}://{u.netloc}/api"


def _expired(c: dict, now: datetime) -> bool:
    try:
        return datetime.strptime(str(c.get("expires_on"))[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc) <= now
    except ValueError:
        return False


def covers(c: dict, domain: str) -> bool:
    names = c.get("domain_names") or []
    return domain in names or f"*.{domain.split('.', 1)[1]}" in names


class NPM:
    def __init__(self, api: str, client: httpx.AsyncClient | None = None):
        self.api = api_of(api)
        self.client = client

    async def _req(self, method: str, path: str, token: str | None = None, body=None, timeout: float = 20):
        h = {"Authorization": f"Bearer {token}"} if token else {}
        own = self.client is None
        c = self.client or httpx.AsyncClient(timeout=timeout)
        try:
            r = await c.request(method, self.api + path, json=body, headers=h, timeout=timeout)
        except httpx.TimeoutException:
            raise NPMError("NPM no contesta a tiempo") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise NPMError(f"no conecta con NPM en {self.api.removesuffix('/api')}: revisa la dirección") from None
        finally:
            if own:
                await c.aclose()
        if r.status_code == 401:
            raise NPMError("NPM no acepta ese correo y contraseña" if path == "/tokens"
                           else "la sesión de NPM ha caducado: vuelve a conectar")
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                msg = f"error {r.status_code}"
            raise NPMError(f"NPM: {str(msg)[:300]}")
        try:
            return r.json() if r.content.strip() else None
        except ValueError:
            raise NPMError("eso no parece la API de Nginx Proxy Manager") from None

    async def login(self, email, password) -> str:
        if not isinstance(email, str) or not email.strip() or not isinstance(password, str) or not password:
            raise NPMError("faltan el correo o la contraseña de NPM")
        res = await self._req("POST", "/tokens", body={"identity": email.strip(), "secret": password})
        if not isinstance(res, dict) or not isinstance(res.get("token"), str):
            raise NPMError("eso no parece la API de Nginx Proxy Manager")
        return res["token"]

    async def _host(self, token: str, domain: str) -> dict | None:
        hosts = await self._req("GET", "/nginx/proxy-hosts", token)
        return next((h for h in hosts or [] if domain in (h.get("domain_names") or [])), None)

    async def plan(self, token: str, domain: str) -> dict:
        """Lo que hay ahora en NPM para ese dominio y los certificados que se pueden usar."""
        now = datetime.now(timezone.utc)
        certs = [{"id": c["id"], "name": c.get("nice_name") or ", ".join(c.get("domain_names") or []),
                  "provider": c.get("provider"), "expires": str(c.get("expires_on") or "")[:10], "match": covers(c, domain)}
                 for c in await self._req("GET", "/nginx/certificates", token) or [] if not _expired(c, now)]
        certs.sort(key=lambda c: not c["match"])
        h = await self._host(token, domain)
        host = None
        if h:
            host = {"id": h["id"], "forward": f"{h.get('forward_scheme')}://{h.get('forward_host')}:{h.get('forward_port')}",
                    "others": [d for d in h["domain_names"] if d != domain], "cert": h.get("certificate_id") or 0,
                    "access_list": bool(h.get("access_list_id")), "advanced": bool((h.get("advanced_config") or "").strip()),
                    "enabled": bool(h.get("enabled", True))}
        return {"domain": domain, "certs": certs, "host": host}

    async def apply(self, token: str, domain: str, forward: str, cert, replace=None, protect_ports=()) -> dict:
        """Deja el host de `domain` reenviando a `forward` con HTTPS. cert: id de un certificado o "new" (Let's Encrypt).
        Un host que ya reenvía a otra cosa solo se cambia con replace = su id (lo que se vio en el plan y se confirmó);
        uno que reenvía a un puerto de protect_ports (el del panel), nunca."""
        try:
            u = urlsplit(forward)
            ipaddress.ip_address(u.hostname or "")
            if u.scheme != "http" or not u.port:
                raise ValueError
        except ValueError:
            raise NPMError("primero el paso 1: no sé a qué IP reenviar (pon en «Escuchar en» una IP concreta)") from None
        h = await self._host(token, domain)
        if h and [d for d in h["domain_names"] if d != domain]:
            raise NPMError(f"ese host de NPM también lleva {', '.join(d for d in h['domain_names'] if d != domain)}: "
                           "cambiarlo los rompería; usa otro dominio o sepáralo a mano en NPM")
        if h and h.get("forward_port") in protect_ports:
            raise NPMError(f"{domain} lleva al propio panel: para los enlaces usa otro dominio")
        if h and (h.get("forward_host"), h.get("forward_port")) != (u.hostname, u.port) and replace != h["id"]:
            raise NPMError(f"{domain} ya sirve otra cosa en NPM: pulsa «Comprobar» para ver qué cambiaría y confírmalo")
        if cert == "new":
            c = await self._req("POST", "/nginx/certificates", token, timeout=300, body={
                "provider": "letsencrypt", "nice_name": domain, "domain_names": [domain], "meta": {"dns_challenge": False}})
            cert_id = c["id"]
        elif isinstance(cert, int) and not isinstance(cert, bool) and cert > 0:
            cert_id = cert
        else:
            raise NPMError("elige un certificado")
        body = {"forward_scheme": "http", "forward_host": u.hostname, "forward_port": u.port, "certificate_id": cert_id,
                "ssl_forced": True, "access_list_id": 0, "enabled": True}
        if h:
            await self._req("PUT", f"/nginx/proxy-hosts/{h['id']}", token, body=body)
            return {"id": h["id"], "created": False}
        new = await self._req("POST", "/nginx/proxy-hosts", token, body={
            **body, "domain_names": [domain], "http2_support": True, "block_exploits": True, "allow_websocket_upgrade": False,
            "caching_enabled": False, "hsts_enabled": False, "hsts_subdomains": False, "advanced_config": ADVANCED,
            "meta": {}, "locations": []})
        return {"id": new["id"], "created": True}


class NPMAccount:
    """La cuenta de NPM del panel: la usa cualquier módulo que cree hosts en NPM."""

    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.sources: list = []  # async () -> {"email", "password"} o None: de dónde sacarla si aún no hay
        self.on_save: list = []  # async (email, password): cuando se guarda una nueva
        self.make = NPM  # (api) -> NPM; los tests ponen uno falso

    def saved(self) -> dict | None:
        s = load_secrets(self.data_dir).get("npm")
        if not isinstance(s, dict):
            return None
        return s if isinstance(s.get("email"), str) and isinstance(s.get("password"), str) and s["password"] else None

    def store(self, email: str, password: str, api: str | None = None) -> None:
        """La guarda tal cual (ya comprobada por quien llama). api: None deja la que hubiera; "" vuelve a la de siempre."""
        save_secrets(self.data_dir, "npm", {"email": email, "password": password, "api": api or ""},
                     clear=("api",) if api == "" else ())

    async def get(self) -> dict | None:
        """La guardada; si no hay, la primera que aporte un módulo (y se queda guardada)."""
        if s := self.saved():
            return s
        for src in self.sources:
            try:
                found = await src()
            except Exception as e:  # noqa: BLE001  (un módulo que no puede no impide nada)
                log.warning("cuenta de NPM: %s", e)
                continue
            if found and found.get("email") and found.get("password"):
                self.store(found["email"], found["password"])
                return self.saved()
        return None

    async def info(self) -> dict | None:
        """Lo que se puede enseñar: el correo y la dirección, nunca la contraseña."""
        s = await self.get()
        return {"email": s["email"], "api": s.get("api") or ""} if s else None

    async def save(self, email, password, api: str = "") -> list[str]:
        """Comprueba con NPM que vale, la guarda para todo el panel y avisa a los módulos. Devuelve los avisos de los
        módulos que no la han podido recibir (la del panel ya está guardada)."""
        if not isinstance(email, str) or not email.strip() or not isinstance(password, str) or not password \
                or len(email) > 200 or len(password) > 200 or any(c in email + password for c in "\r\n\0"):
            raise NPMError("faltan el correo o la contraseña de NPM")
        api = api_of(api or DEFAULT_API).removesuffix("/api")
        await self.make(api).login(email.strip(), password)
        self.store(email.strip(), password, "" if api == DEFAULT_API else api)
        warnings = []
        for hook in self.on_save:
            try:
                await hook(email.strip(), password)
            except Exception as e:  # noqa: BLE001
                log.warning("cuenta de NPM: no se ha podido pasar a un módulo: %s", e)
                warnings.append(str(e) or type(e).__name__)
        return warnings

    async def session(self) -> tuple["NPM", str]:
        """Un cliente con sesión abierta, siempre contra la dirección guardada con la cuenta (la contraseña no va a
        ninguna otra: para otra dirección, se vuelve a poner la cuenta)."""
        s = await self.get()
        if not s:
            raise NPMError("pon el correo y la contraseña de Nginx Proxy Manager: el panel los necesita para cambiarlo allí")
        npm = self.make(s.get("api") or DEFAULT_API)
        try:
            return npm, await npm.login(s["email"], s["password"])
        except NPMError as e:
            if "correo y contraseña" in str(e):
                raise NPMError("la cuenta de NPM guardada ya no vale (¿cambiaste la contraseña?): "
                               "pulsa «Usar otra cuenta» y ponla de nuevo") from None
            raise
