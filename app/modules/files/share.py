"""Compartir archivos y carpetas con un enlace: permanente o con caducidad, y con contraseña si se quiere.

El panel sigue siendo solo tuyo. Los enlaces se sirven en OTRO puerto (ShareServer) con una app aparte que solo
sabe contestar a /s/<código>: ni login, ni API, ni nada más del panel. Delante se pone el proxy con HTTPS (Nginx
Proxy Manager, Caddy…) y el dominio público; el panel puede seguir escuchando solo en la VPN.

Ajustes (encendido, URL pública, dónde escuchar) y enlaces van en data/shares.json. Lo que se comparte tiene que
estar dentro de las carpetas de inicio de Archivos, y lo que hay dentro de una carpeta compartida se comprueba en
cada petición (sin «..», sin ocultos y sin enlaces que se salgan de ella)."""
import asyncio
import base64
import contextlib
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import posixpath
import re
import secrets
import socket
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import auth
from ...ssh import SSHError
from .files import inside
from .fs import FilesError, NotFound
from .respond import can_inline, disposition, mime_of, send_file

log = logging.getLogger("pocketpanel.share")

FILE = "shares.json"
DEFAULTS = {"enabled": False, "url": "", "listen": ""}
# Quién puede decir la IP real del visitante (X-Forwarded-For): el proxy en el mismo equipo o en un contenedor
PROXIES = os.environ.get("PANEL_SHARE_TRUSTED_PROXIES", "127.0.0.1,::1,172.16.0.0/12")
MAX_LINKS = 1000
MAX_EXPIRES = 10 * 365 * 86400
KEEP_EXPIRED = 7 * 86400     # los caducados se ven en la lista una semana y luego se borran solos
MAX_ZIP_ENTRIES = 50000
MAX_ZIPS = 3                 # .zip a la vez: cada uno recorre la carpeta por el SSH del panel
MAX_REL, MAX_DEPTH = 2048, 64  # lo más largo y hondo que se acepta en ?p= de un enlace
MAX_ITEMS = 5000             # por carpeta en la página
COOKIE = "pp_share"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


PROXY_RE = re.compile(r"nginx-?proxy|proxy-?manager|\bnpm\b|caddy|traefik|swag|haproxy", re.I)
UFW_ON = "grep -qs '^ENABLED=yes' /etc/ufw/ufw.conf && command -v ufw >/dev/null && echo on; true"


def proxies_in_docker(containers: list) -> list[dict]:
    """Los contenedores en marcha que parecen un proxy inverso (NPM, Caddy, Traefik…), con su IP en Docker."""
    out = []
    for c in containers:
        name = ((c.get("Names") or ["?"])[0]).lstrip("/")
        if c.get("State") != "running" or not PROXY_RE.search(f"{name} {c.get('Image') or ''}"):
            continue
        nets = [n for n in ((c.get("NetworkSettings") or {}).get("Networks") or {}).values() if n.get("IPAddress")]
        if nets:
            web = any(p.get("PublicPort") in (80, 443) for p in c.get("Ports") or [])
            out.append({"name": name, "ip": nets[0]["IPAddress"], "gateway": nets[0].get("Gateway") or "", "web": web})
    # un proxy de verdad publica el 80 o el 443: si alguno lo hace, solo esos (un «npm» cualquiera no cuenta)
    if any(p["web"] for p in out):
        out = [p for p in out if p["web"]]
    return [{k: v for k, v in p.items() if k != "web"} for p in out]


def forward_target(listen: str, proxies: list[dict]) -> str:
    """Adónde tiene que reenviar el proxy: la IP de «Escuchar en» o, si escucha en todas, la que ve el proxy."""
    try:
        host, port = parse_listen(listen)
    except ShareError:
        return ""
    if host in ("0.0.0.0", "::"):
        gw = next((p["gateway"] for p in proxies if p.get("gateway")), "")
        host = gw or "<IP de este servidor>"
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def firewall_hint(ufw_on: bool, proxies: list[dict], listen: str) -> dict | None:
    """Con ufw activo, un proxy en Docker no llega a un puerto del host que no publique Docker: la regla que lo deja
    pasar, solo desde ese proxy. El panel no la ejecuta (no tiene root): la enseña para que la ejecutes tú."""
    if not ufw_on or not proxies or not listen:
        return None
    try:
        _, port = parse_listen(listen)
    except ShareError:
        return None
    cmds = [f"sudo ufw allow from {p['ip']} to any port {port} proto tcp comment 'PocketPanel: enlaces ({p['name']})'"
            for p in proxies]
    return {"proxies": proxies, "port": port, "command": " && ".join(cmds)}


# Paso 2: desde dentro del contenedor del proxy, ¿llega a «Escuchar en»? (lo único que dice si el cortafuegos deja)
PROBE = ('if command -v curl >/dev/null 2>&1; then curl -s -m 4 "$1"; '
         'elif command -v wget >/dev/null 2>&1; then wget -q -T 4 -O - "$1"; else printf sin-cliente; fi')


async def probe_proxies(shares: "Shares", docker, proxies: list[dict], listen: str) -> dict | None:
    """Pide desde cada proxy en Docker una dirección de un solo uso del servidor de enlaces. {ok: True} si todos
    llegan, False si alguno no, None si no se puede saber (sin curl/wget en el contenedor, sin Docker…)."""
    if not proxies or not listen:
        return None
    target = forward_target(listen, proxies)
    if not target or "<" in target:
        return None
    code = secrets.token_urlsafe(24)
    shares.challenges.add(code)
    try:
        async def one(p):
            try:
                rc, out = await asyncio.wait_for(docker.exec_run(
                    p["name"], ["sh", "-c", PROBE, "sh", f"{target}/.well-known/pocketpanel-share/{code}"], timeout=6), 7)
            except Exception:  # noqa: BLE001  (Docker no deja o tarda: no se sabe)
                return {"name": p["name"], "ok": None}
            if out.strip() == b"sin-cliente":
                return {"name": p["name"], "ok": None}
            return {"name": p["name"], "ok": out.strip() == b"ok"}
        res = await asyncio.gather(*(one(p) for p in proxies))
    finally:
        shares.challenges.discard(code)
    ok = False if any(r["ok"] is False for r in res) else None if any(r["ok"] is None for r in res) else True
    return {"ok": ok, "target": target, "proxies": res}


class ShareError(ValueError):
    """Algo mal pedido (la API contesta 400 con el mensaje)."""


def parse_listen(v: str) -> tuple[str, int]:
    """«0.0.0.0:9301», «192.0.2.10:9301» o «[::]:9301» → (host, puerto)."""
    m = re.fullmatch(r"\[([0-9a-fA-F:.]+)\]:(\d{1,5})|([0-9.]+):(\d{1,5})", str(v or "").strip())
    if not m:
        raise ShareError("listen: pon IP:puerto, p. ej. 0.0.0.0:9301")
    host, port = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    try:
        ipaddress.ip_address(host)
    except ValueError:
        raise ShareError(f"listen: {host} no es una IP") from None
    if not 1 <= int(port) <= 65535:
        raise ShareError("listen: puerto fuera de rango")
    return host, int(port)


def _url(v) -> str:
    v = str(v or "").strip().rstrip("/")
    m = re.fullmatch(r"https?://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::(\d{1,5}))?", v) if v else None
    if v and (not m or (m.group(2) and not 1 <= int(m.group(2)) <= 65535)):
        raise ShareError("url: pon la dirección pública, sin ruta, p. ej. https://archivos.midominio.com")
    return v


class Shares:
    """Los ajustes y los enlaces, en data/shares.json."""

    def __init__(self, data_dir: str, clock=time.time, reserved_ports=()):
        self.path = Path(data_dir) / FILE
        self.clock = clock
        self.reserved = set(reserved_ports)  # el del panel: si los enlaces lo cogieran antes, el panel no arrancaría
        try:
            d = json.loads(self.path.read_text())
        except FileNotFoundError:
            d = {}
        except (OSError, ValueError) as e:
            log.warning("%s no se puede leer (%s): se empieza de cero", self.path, e)
            d = {}
        d = d if isinstance(d, dict) else {}
        settings = d.get("settings") if isinstance(d.get("settings"), dict) else {}
        links = d.get("links") if isinstance(d.get("links"), dict) else {}
        self.settings = {**DEFAULTS, **{k: v for k, v in settings.items() if k in DEFAULTS}}
        self.check = d.get("check") if isinstance(d.get("check"), dict) else None  # la última comprobación (paso 3)
        self.challenges: set[str] = set()  # los códigos de un solo uso de las comprobaciones en marcha
        self.links: dict[str, dict] = {k: v for k, v in links.items() if TOKEN_RE.match(k) and isinstance(v, dict)
                                       and isinstance(v.get("path"), str) and isinstance(v.get("created"), int)}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"settings": self.settings, "links": self.links, "check": self.check}, f, indent=1,
                      ensure_ascii=False)
        os.replace(tmp, self.path)

    # --- ajustes ----------------------------------------------------------------------------------------------
    def set_settings(self, b: dict) -> bool:
        """Cambia los ajustes; devuelve si hay que reiniciar el servidor público (encendido o dirección)."""
        if not isinstance(b, dict):
            raise ShareError("ajustes no válidos")
        new = dict(self.settings)
        if "enabled" in b:
            new["enabled"] = bool(b["enabled"])
        if "url" in b:
            new["url"] = _url(b["url"])
        if "listen" in b:
            v = str(b["listen"] or "").strip()
            if v:
                host, port = parse_listen(v)
                if port in self.reserved:
                    raise ShareError(f"listen: el {port} es el puerto del panel; elige otro (p. ej. 9301)")
                v = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
            new["listen"] = v
        if new["enabled"] and not new["listen"]:
            raise ShareError("listen: falta dónde escuchar (IP:puerto) para poder encenderlo")
        restart = (new["enabled"], new["listen"]) != (self.settings["enabled"], self.settings["listen"])
        if new != self.settings:
            self.check = None  # otra dirección u otra URL: hay que volver a comprobar
        self.settings = new
        self.save()
        return restart

    # --- enlaces ----------------------------------------------------------------------------------------------
    def expired(self, link: dict) -> bool:
        return link.get("expires") is not None and link["expires"] <= self.clock()

    def get(self, token: str) -> dict | None:
        """El enlace si existe y no ha caducado."""
        link = self.links.get(token) if isinstance(token, str) else None
        return link if link and not self.expired(link) else None

    def create(self, path: str, is_dir: bool, expires=None, password=None) -> dict:
        if not self.settings["url"]:
            raise ShareError("falta la dirección pública: paso 3 en 🔗 (arriba)")
        if expires is not None:
            if isinstance(expires, bool) or not isinstance(expires, int) or not 60 <= expires <= MAX_EXPIRES:
                raise ShareError("caducidad no válida")
        if password is not None and (not isinstance(password, str) or len(password) > 200):
            raise ShareError("contraseña no válida")
        password = password or ""
        self.prune()
        if len(self.links) >= MAX_LINKS:
            raise ShareError(f"hay demasiados enlaces ({MAX_LINKS}): quita alguno")
        token = secrets.token_urlsafe(18)
        now = self.clock()
        self.links[token] = {"path": path, "name": posixpath.basename(path) or "/", "dir": bool(is_dir),
                             "created": int(now), "expires": int(now + expires) if expires else None,
                             "password": auth.hash_pin(password.strip()) if password.strip() else None,
                             "hits": 0, "last": None}
        self.save()
        return self.view(token)

    def remove(self, token: str) -> None:
        if self.links.pop(token, None) is None:
            raise KeyError(token)
        self.save()

    def hit(self, token: str) -> None:
        if link := self.links.get(token):
            link["hits"] = link.get("hits", 0) + 1
            link["last"] = int(self.clock())
            try:
                self.save()
            except OSError as e:  # contar es lo de menos: la descarga sigue
                log.warning("compartir: no se puede guardar %s: %s", self.path, e)

    def prune(self) -> None:
        old = [t for t, l in self.links.items() if l.get("expires") and l["expires"] + KEEP_EXPIRED < self.clock()]
        for t in old:
            del self.links[t]
        if old:
            self.save()

    def url(self, token: str) -> str:
        return f"{self.settings['url']}/s/{token}" if self.settings["url"] else f"/s/{token}"

    def view(self, token: str) -> dict:
        link = self.links[token]
        return {"token": token, "url": self.url(token), "path": link["path"], "name": link["name"], "dir": link["dir"],
                "created": link["created"], "expires": link["expires"], "expired": self.expired(link),
                "password": bool(link.get("password")), "hits": link.get("hits", 0), "last": link.get("last")}

    def list(self) -> list[dict]:
        self.prune()
        return sorted((self.view(t) for t in self.links), key=lambda v: -v["created"])

    # --- contraseña -------------------------------------------------------------------------------------------
    @staticmethod
    def pass_cookie(token: str, link: dict, secret: str) -> str:
        """Lo que guarda el navegador tras acertar: cambia si se cambia la contraseña o se quita el enlace."""
        return hmac.new(secret.encode(), f"share:{token}:{link.get('password')}".encode(), hashlib.sha256).hexdigest()


# --- la web pública ---------------------------------------------------------------------------------------------
# «Mostrar» la contraseña en la página del enlace: el único script, permitido por su hash y nada más
SHOW_PW = ('document.getElementById("ver").onclick=function(){var i=document.getElementById("pw"),'
           'o=i.type==="password";i.type=o?"text":"password";this.textContent=o?"Ocultar":"Mostrar";i.focus()};')
CSP = ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; form-action 'self'; "
       f"script-src 'sha256-{base64.b64encode(hashlib.sha256(SHOW_PW.encode()).digest()).decode()}'; "
       "frame-ancestors 'none'; base-uri 'none'")
HEADERS = {"Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow", "X-Frame-Options": "DENY",
           "X-Content-Type-Options": "nosniff"}
STYLE = """
:root { color-scheme: light dark; --bg: #f6f7f5; --card: #fff; --line: #e2e5df; --text: #1d211b; --muted: #6b7266;
  --accent: #4f8a2b; }
@media (prefers-color-scheme: dark) { :root { --bg: #121411; --card: #1b1e19; --line: #2b3027; --text: #e7eae4;
  --muted: #9aa294; --accent: #8fd15a; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); font: 15px/1.45 system-ui, -apple-system, "Segoe UI",
  Roboto, sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 24px 16px 48px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 18px; }
h1 { font-size: 19px; margin: 0 0 4px; word-break: break-word; }
.muted { color: var(--muted); font-size: 13px; }
.btn { display: inline-block; padding: 9px 16px; border-radius: 10px; border: 1px solid var(--line);
  background: var(--card); color: var(--text); text-decoration: none; font: inherit; cursor: pointer; }
.btn.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }
@media (prefers-color-scheme: dark) { .btn.primary { color: #10140d; } }
.row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 14px; }
.preview { margin-top: 14px; text-align: center; }
.preview img, .preview video { max-width: 100%; max-height: 70vh; border-radius: 10px; }
.preview audio { width: 100%; }
nav { margin: 10px 0 0; font-size: 14px; word-break: break-word; }
nav a { color: var(--accent); text-decoration: none; }
ul { list-style: none; margin: 14px 0 0; padding: 0; border-top: 1px solid var(--line); }
li { display: flex; gap: 10px; align-items: center; padding: 10px 2px; border-bottom: 1px solid var(--line); }
li a { flex: 1; min-width: 0; color: var(--text); text-decoration: none; overflow-wrap: anywhere; }
li a:hover { color: var(--accent); }
li .muted { flex: none; text-align: right; }
.ico { flex: none; width: 22px; text-align: center; }
.views { margin-left: auto; display: inline-flex; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
.views a { display: grid; place-items: center; width: 42px; height: 38px; color: var(--muted); }
.views a + a { border-left: 1px solid var(--line); }
.views a.on { background: var(--accent); color: #fff; }
@media (prefers-color-scheme: dark) { .views a.on { color: #10140d; } }
.views a:not(.on):hover { color: var(--text); }
.grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-top: 14px; }
@media (max-width: 560px) { .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.tile { display: flex; flex-direction: column; gap: 6px; min-width: 0; color: var(--text); text-decoration: none; }
.thumb { position: relative; display: grid; place-items: center; aspect-ratio: 1; border-radius: 10px;
  overflow: hidden; background: var(--bg); border: 1px solid var(--line); }
.thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
.thumb .big { font-size: 42px; }
.type { position: absolute; top: 6px; right: 6px; padding: 2px 6px; border-radius: 6px; background: rgb(0 0 0 / .62);
  color: #fff; font-size: 10.5px; font-weight: 700; letter-spacing: .03em; }
.tile .name { font-size: 13px; line-height: 1.3; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tile:hover .thumb { border-color: var(--accent); }
.tile:hover .name { color: var(--accent); }
input { font: inherit; padding: 9px 12px; border-radius: 10px; border: 1px solid var(--line); background: var(--bg);
  color: var(--text); width: 100%; max-width: 320px; }
.error { color: #d24a3c; }
"""


def fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return ""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (f'<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" '
           f'content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">'
           f'<title>{html.escape(title)}</title><style>{STYLE}</style></head><body><main>{body}</main></body></html>')
    return HTMLResponse(doc, status_code=status, headers={**HEADERS, "Content-Security-Policy": CSP,
                                                          "Cache-Control": "no-store"})


def _gone() -> HTMLResponse:
    return page("Enlace no disponible", '<div class="card"><h1>Este enlace no existe o ha caducado</h1>'
                '<p class="muted">Pide a quien te lo pasó uno nuevo.</p></div>', 404)


class _Zip:
    """Donde escribe zipfile: lo va guardando hasta que se manda. Sin seek, así que zipfile escribe en streaming."""

    def __init__(self):
        self.buf, self.pos = bytearray(), 0

    def write(self, b) -> int:
        self.buf += b
        self.pos += len(b)
        return len(b)

    def tell(self) -> int:
        return self.pos

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        out = bytes(self.buf)
        self.buf.clear()
        return out


def _zip_info(name: str, mtime: int, is_dir: bool = False) -> zipfile.ZipInfo:
    t = time.localtime(max(mtime or 0, 315532800 + 86400))[:6]  # zip no sabe de antes de 1980
    zi = zipfile.ZipInfo(name + ("/" if is_dir else ""), date_time=t)
    zi.compress_type = zipfile.ZIP_STORED  # fotos y vídeos no comprimen: mejor no gastar CPU
    zi.external_attr = ((0o40755 if is_dir else 0o100644) << 16) | (0x10 if is_dir else 0)
    return zi


async def walk(fs, root: str):
    """(ruta, relativa, entrada) de todo lo que hay bajo `root` (carpetas primero), sin ocultos ni enlaces."""
    stack = [(root, "")]
    n = 0
    while stack:
        d, rel = stack.pop()
        try:
            if d != root and not inside(await fs.realpath(d), root):  # cambiada por un enlace desde que se listó
                continue
            entries = await fs.listdir(d)
        except FilesError as e:
            log.info("compartir: no se puede leer %s: %s", d, e)
            continue
        for e in sorted(entries, key=lambda e: e["name"]):
            if e["name"].startswith(".") or e["link"]:
                continue
            n += 1
            if n > MAX_ZIP_ENTRIES:
                raise FilesError(f"más de {MAX_ZIP_ENTRIES} elementos")
            p, r = posixpath.join(d, e["name"]), posixpath.join(rel, e["name"]) if rel else e["name"]
            yield p, r, e
            if e["dir"]:
                stack.append((p, r))


async def zip_stream(fs, root: str, name: str):
    """La carpeta `root` como .zip, a trozos, sin pasar por el disco."""
    sink = _Zip()
    zf = zipfile.ZipFile(sink, "w", allowZip64=True)
    zf.writestr(_zip_info(name, 0, True), b"")
    yield sink.take()
    async for p, rel, e in walk(fs, root):
        arc = f"{name}/{rel}"
        if e["dir"]:
            zf.writestr(_zip_info(arc, e["mtime"], True), b"")
            yield sink.take()
            continue
        chunks = fs.read(p).__aiter__()
        try:
            first = await chunks.__anext__()
        except StopAsyncIteration:
            first = b""
        except FilesError as ex:  # p. ej. sin permiso: se salta ese archivo y sigue
            log.info("compartir: %s se queda fuera del zip: %s", p, ex)
            continue
        try:
            with zf.open(_zip_info(arc, e["mtime"]), "w", force_zip64=e["size"] > (1 << 30)) as w:
                w.write(first)
                yield sink.take()
                async for c in chunks:
                    w.write(c)
                    yield sink.take()
        finally:
            await chunks.aclose()
        yield sink.take()
    zf.close()
    yield sink.take()


def _when(ts: int, tz) -> str:
    d = datetime.fromtimestamp(ts, tz)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}, {d:%H:%M}"


ICON_LIST = ('<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true"><path d="M3 5h14M3 10h14M3 15h14" '
             'stroke="currentColor" stroke-width="2" stroke-linecap="round" fill="none"/></svg>')
ICON_GRID = ('<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true" fill="currentColor">'
             '<rect x="2.5" y="2.5" width="6.5" height="6.5" rx="1.5"/><rect x="11" y="2.5" width="6.5" height="6.5" rx="1.5"/>'
             '<rect x="2.5" y="11" width="6.5" height="6.5" rx="1.5"/><rect x="11" y="11" width="6.5" height="6.5" rx="1.5"/></svg>')


def sorted_entries(entries: list) -> list:
    """Lo que enseña una carpeta compartida: sin ocultos ni enlaces simbólicos, carpetas primero."""
    return sorted((e for e in entries if not e["name"].startswith(".") and not e["link"]),
                  key=lambda e: (not e["dir"], e["name"].casefold()))


def media(name: str) -> bool:
    """Se ve en el navegador (foto, vídeo, audio): se abre en su página en vez de descargarse."""
    return can_inline(name) and mime_of(name).startswith(("image/", "video/", "audio/"))


def public_app(files, shares: Shares, secret: str, tz=None) -> FastAPI:
    """Solo /s/<código>: la página del enlace, la descarga, el .zip de una carpeta y la contraseña."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    limiter = auth.LoginLimiter(max_all=0)  # por IP y enlace…
    per_link = auth.LoginLimiter(max_fails=30, window=900, max_all=0)  # …y por enlace, venga de donde venga
    zips = {"n": 0}

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request, exc):
        if exc.status_code == 416:
            return PlainTextResponse(str(exc.detail), 416, headers={**HEADERS, **(exc.headers or {})})
        if exc.status_code == 503:
            return page("No disponible", '<div class="card"><h1>Ahora mismo no se puede abrir</h1>'
                        '<p class="muted">Prueba otra vez en un rato.</p></div>', 503)
        return _gone()

    @app.exception_handler(RequestValidationError)
    async def _bad_request(request, exc):
        return _gone()

    def link_of(token: str) -> dict:
        link = shares.get(token) if TOKEN_RE.match(token) else None
        if not link:
            raise HTTPException(404)
        return link

    def unlocked(request: Request, token: str, link: dict) -> bool:
        if not link.get("password"):
            return True
        got = request.cookies.get(COOKIE, "").encode("utf-8", "replace")
        return hmac.compare_digest(got, Shares.pass_cookie(token, link, secret).encode())

    async def target(link: dict, rel: str) -> tuple[str, str, dict]:
        """(ruta real, relativa limpia, stat) de lo que se pide dentro del enlace."""
        parts = [x for x in (rel or "").split("/") if x]
        if len(rel or "") > MAX_REL or len(parts) > MAX_DEPTH:  # nada real es tan largo: ni se mira
            raise HTTPException(404)
        if "\0" in (rel or "") or any(x in (".", "..") or x.startswith(".") for x in parts):
            raise HTTPException(404)
        if parts and not link["dir"]:
            raise HTTPException(404)
        try:
            base = await files.resolve(link["path"])  # sigue dentro de las carpetas de inicio
            p = await files.resolve(posixpath.join(base, *parts)) if parts else base
            if not inside(p, base):  # un enlace de dentro que apunta fuera de lo compartido
                raise HTTPException(404)
            if any(x.startswith(".") for x in p[len(base):].split("/")):  # …o a algo oculto de dentro
                raise HTTPException(404)
            st = await files.fs.stat(p)
        except FilesError:  # también NotFound: fuera de las carpetas permitidas, sin permiso o ya no existe
            raise HTTPException(404) from None
        except SSHError:
            raise HTTPException(503) from None
        if not st or (not parts and st["dir"] != link["dir"]):
            raise HTTPException(404)
        return p, "/".join(parts), st

    def expiry(link: dict) -> str:
        return f"Disponible hasta el {_when(link['expires'], tz)}" if link.get("expires") else ""

    def lock_page(token: str, link: dict, error: str = "", status: int = 200) -> HTMLResponse:
        err = f'<p class="error">{html.escape(error)}</p>' if error else ""
        return page(link["name"], f'<div class="card"><h1>{html.escape(link["name"])}</h1>'
                    f'<p class="muted">Este enlace tiene contraseña.</p>{err}'
                    f'<form method="post" action="/s/{token}" class="row">'
                    # autocomplete off: la contraseña del enlace no es la de nadie; que el navegador no rellene otra
                    f'<input type="password" id="pw" name="password" autocomplete="off" autocapitalize="off" '
                    f'autocorrect="off" spellcheck="false" required autofocus aria-label="Contraseña" '
                    f'placeholder="Contraseña">'
                    f'<button type="button" class="btn" id="ver">Mostrar</button>'
                    f'<button class="btn primary">Entrar</button></form><script>{SHOW_PW}</script></div>', status)

    @app.get("/.well-known/pocketpanel-share/{code}")
    async def check_answer(code: str):
        # Solo contesta al código de la comprobación en marcha: a cualquier otro, lo mismo que un enlace que no existe
        if not any(hmac.compare_digest(code.encode(), c.encode()) for c in list(shares.challenges)):
            raise HTTPException(404)
        return PlainTextResponse("ok", headers=HEADERS)

    @app.get("/robots.txt")
    async def robots():
        return PlainTextResponse("User-agent: *\nDisallow: /\n", headers=HEADERS)

    @app.get("/s/{token}")
    async def show(token: str, request: Request, p: str = "", v: str = ""):
        link = link_of(token)
        if not unlocked(request, token, link):
            return lock_page(token, link)
        path, rel, st = await target(link, p)
        grid = v == "grid"  # la vista de la carpeta va en la dirección: se mantiene al entrar y al volver

        def at(r: str, view: bool = grid) -> str:
            q = "&".join(x for x in (f"p={quote(r)}" if r else "", "v=grid" if view else "") if x)
            return f"/s/{token}" + (f"?{q}" if q else "")

        dl = f"/s/{token}/dl?p={quote(rel)}"
        parts = rel.split("/") if rel else []
        crumbs = [f'<a href="{at("")}">{html.escape(link["name"])}</a>']
        for i, x in enumerate(parts[:-1] if not st["dir"] else parts):
            crumbs.append(f'<a href="{at("/".join(parts[:i + 1]))}">{html.escape(x)}</a>')
        if not st["dir"]:
            name = html.escape(posixpath.basename(path))
            mime = mime_of(path)
            preview = nav = ""
            if can_inline(path) and not mime.startswith(("application/", "text/")):
                src = dl + "&inline=1"
                tag = mime.split("/")[0]
                preview = (f'<div class="preview"><img src="{src}" alt="{name}"></div>' if tag == "image" else
                           f'<div class="preview"><{tag} src="{src}" controls preload="metadata"></{tag}></div>')
            if parts:  # dentro de una carpeta compartida: volver a ella y pasar a la foto de al lado
                folder = "/".join(parts[:-1])
                nav = f'<nav>{" / ".join(crumbs)}</nav>'
                if preview:
                    try:
                        near = [e["name"] for e in sorted_entries(await files.fs.listdir(posixpath.dirname(path)))
                                if not e["dir"] and media(e["name"])]
                    except (FilesError, SSHError):
                        near = []
                    if parts[-1] in near:
                        i = near.index(parts[-1])
                        hrefs = [at(posixpath.join(folder, n) if folder else n) for n in near]
                        prev = f'<a class="btn" href="{hrefs[i - 1]}">← Anterior</a>' if i > 0 else ""
                        nxt = f'<a class="btn" href="{hrefs[i + 1]}">Siguiente →</a>' if i + 1 < len(near) else ""
                        nav += f'<div class="row">{prev}{nxt}<span class="muted">{i + 1} de {len(near)}</span></div>'
            return page(posixpath.basename(path), f'<div class="card"><h1>{name}</h1>'
                        f'<p class="muted">{fmt_bytes(st["size"])} {("· " + expiry(link)) if expiry(link) else ""}</p>'
                        f'{nav}{preview}<div class="row"><a class="btn primary" href="{dl}">Descargar</a></div></div>')
        try:
            entries = await files.fs.listdir(path)
        except FilesError:
            raise HTTPException(404) from None
        except SSHError:
            raise HTTPException(503) from None
        entries = sorted_entries(entries)
        more = len(entries) > MAX_ITEMS
        entries = entries[:MAX_ITEMS]
        items = []
        for e in entries:
            r = f"{rel}/{e['name']}" if rel else e["name"]
            n = html.escape(e["name"])
            # carpetas, fotos, vídeos y audio se abren en su página (se ven sin bajarlos); lo demás, se descarga
            href = at(r) if e["dir"] or media(e["name"]) else f"/s/{token}/dl?p={quote(r)}"
            mime = "" if e["dir"] else mime_of(e["name"])
            ico = "📁" if e["dir"] else {"image": "🖼️", "video": "🎬", "audio": "🎵"}.get(mime.split("/")[0], "📄")
            if grid:
                ext = posixpath.splitext(e["name"])[1][1:5].upper()
                pic = (f'<img src="/s/{token}/dl?p={quote(r)}&inline=1" alt="" loading="lazy" decoding="async">'
                       if mime.startswith("image/") and can_inline(e["name"]) else f'<span class="big">{ico}</span>')
                badge = f'<span class="type">{html.escape(ext)}</span>' if ext and not e["dir"] else ""
                items.append(f'<a class="tile" href="{href}" title="{n}"><span class="thumb">{pic}{badge}</span>'
                             f'<span class="name">{n}</span></a>')
            else:
                meta = "" if e["dir"] else fmt_bytes(e["size"])
                items.append(f'<li><span class="ico">{ico}</span><a href="{href}">{n}</a>'
                             f'<span class="muted">{meta}</span></li>')
        if more:
            items.append(f'<p class="muted">Y más: aquí salen los {MAX_ITEMS} primeros. Bájala en .zip.</p>' if grid else
                         f'<li><span class="muted">Y más: aquí salen los {MAX_ITEMS} primeros. Bájala en .zip.</span></li>')
        if not entries:
            body = '<ul><li><span class="muted">Carpeta vacía</span></li></ul>'
        else:
            body = f'<div class="grid">{"".join(items)}</div>' if grid else f'<ul>{"".join(items)}</ul>'
        def view(on: bool, label: str, icon: str, href: str) -> str:
            cur = ' class="on" aria-current="true"' if on else ""
            return f'<a href="{href}"{cur} title="{label}" aria-label="{label}">{icon}</a>'
        views = ('<div class="views" role="group" aria-label="Vista">'
                 + view(not grid, "Lista", ICON_LIST, at(rel, False)) + view(grid, "Cuadrícula", ICON_GRID, at(rel, True))
                 + "</div>")
        title = posixpath.basename(path) or link["name"]
        return page(title, f'<div class="card"><h1>{html.escape(title)}</h1>'
                    f'<p class="muted">{len(entries)} elemento{"s" * (len(entries) != 1)}'
                    f'{(" · " + expiry(link)) if expiry(link) else ""}</p>'
                    f'<nav>{" / ".join(crumbs)}</nav>'
                    f'<div class="row"><a class="btn primary" href="/s/{token}/zip?p={quote(rel)}">'
                    f'Descargar todo (.zip)</a>{views}</div>{body}</div>')

    @app.post("/s/{token}")
    async def unlock(token: str, request: Request):
        link = link_of(token)
        if not link.get("password"):
            return RedirectResponse(f"/s/{token}", 303)
        ip = f"{request.client.host if request.client else '?'}|{token}"  # por enlace: uno no bloquea los demás
        body = b""
        async for chunk in request.stream():  # primero el cuerpo: entre mirar el límite y apuntar el intento, nada de await
            body += chunk
            if len(body) > 4096:
                return lock_page(token, link, "Contraseña demasiado larga.", 413)
        if not per_link.allowed(token) or not limiter.attempt(ip):
            return lock_page(token, link, "Demasiados intentos: espera unos minutos.", 429)
        per_link.fail(token)  # cuenta ya; si acierta, se perdona
        body = body.decode(errors="replace")
        pw = (parse_qs(body).get("password") or [""])[0]
        good = await auth.verify_pin_async(pw, link["password"])
        if not good and pw != pw.strip():
            good = await auth.verify_pin_async(pw.strip(), link["password"])
        if not good:
            return lock_page(token, link, "Contraseña incorrecta.", 401)  # el intento ya contó
        limiter.ok(ip)
        per_link.forgive(token)  # solo el suyo: acertar no le da más intentos a otro
        r = RedirectResponse(f"/s/{token}", 303)
        age = int(link["expires"] - shares.clock()) if link.get("expires") else 30 * 86400
        r.set_cookie(COOKIE, Shares.pass_cookie(token, link, secret), max_age=max(60, min(age, 30 * 86400)),
                     path=f"/s/{token}", httponly=True, samesite="lax", secure=request.url.scheme == "https")
        return r

    @app.get("/s/{token}/dl")
    async def download(token: str, request: Request, p: str = "", inline: bool = False):
        link = link_of(token)
        if not unlocked(request, token, link):
            return RedirectResponse(f"/s/{token}", 303)
        path, _, st = await target(link, p)
        if st["dir"]:
            return RedirectResponse(f"/s/{token}/zip?p={quote(p)}", 303)
        rng = request.headers.get("range", "")
        if not inline and not rng:
            shares.hit(token)
        # lo que se ve en la página (galería, foto, vídeo) se queda en ese navegador un rato: volver no lo baja otra vez
        cache = {"Cache-Control": "private, max-age=3600"} if inline else {}
        return send_file(files.fs, path, st, rng, inline, extra={**HEADERS, **cache})

    @app.get("/s/{token}/zip")
    async def download_zip(token: str, request: Request, p: str = ""):
        link = link_of(token)
        if not unlocked(request, token, link):
            return RedirectResponse(f"/s/{token}", 303)
        path, _, st = await target(link, p)
        if not st["dir"]:
            raise HTTPException(404)
        if zips["n"] >= MAX_ZIPS:
            return page("Ocupado", '<div class="card"><h1>Ahora mismo se están bajando otras carpetas</h1>'
                        '<p class="muted">Prueba otra vez en un rato.</p></div>', 503)
        shares.hit(token)
        name = posixpath.basename(path) or "carpeta"

        async def counted():
            zips["n"] += 1
            try:
                async for c in zip_stream(files.fs, path, name):
                    yield c
            finally:
                zips["n"] -= 1
        return StreamingResponse(counted(), media_type="application/zip",
                                 headers={**HEADERS, "Content-Security-Policy": "sandbox", "Cache-Control": "no-store",
                                          "Content-Disposition": disposition("attachment", f"{name}.zip")})

    return app


async def check_public(shares: Shares, client=None) -> dict:
    """Paso 3: pide a la URL pública una dirección que solo este panel sabe contestar ahora mismo. Si contesta, el
    DNS, el certificado, el proxy y el cortafuegos están bien; si no, dice en qué se ha quedado."""
    s = dict(shares.settings)  # lo que se comprueba: si cambia mientras tanto, el resultado no vale
    if not s["enabled"] or not s["url"]:
        raise ShareError("primero enciéndelo (paso 1) y pon la dirección pública (paso 3)")
    code = secrets.token_urlsafe(24)
    shares.challenges.add(code)
    url = f"{s['url']}/.well-known/pocketpanel-share/{code}"
    ok, detail = False, ""
    try:
        own = client is None
        client = client or httpx.AsyncClient(timeout=12, follow_redirects=True, max_redirects=3)
        try:
            r = await client.get(url)
        finally:
            if own:
                await client.aclose()
        if r.status_code == 200 and r.content[:16].strip() == b"ok":
            ok, detail = True, f"{s['url']} llega a los enlaces de este panel"
        elif r.status_code in (502, 503, 504):
            detail = (f"tu proxy contesta ({r.status_code}) pero no llega a «Escuchar en»: revisa el cortafuegos "
                      "(paso 2) y que reenvíe a la dirección que dice el paso 3")
        elif r.status_code in (401, 403):
            detail = f"tu proxy no deja pasar ({r.status_code}): quita la lista de acceso o la contraseña de ese host"
        else:
            detail = (f"el dominio contesta otra cosa ({r.status_code}): no lleva a los enlaces de este panel "
                      "(¿sigue apuntando a otro servicio? Revisa el reenvío del paso 3)")
    except httpx.TimeoutException:
        detail = ("no contesta a tiempo: lo normal es que el proxy no llegue a «Escuchar en» (cortafuegos, paso 2) "
                  "o que el puerto 443 no llegue a tu proxy")
    except httpx.ConnectError as e:
        msg = str(e)
        if "Name or service not known" in msg or "nodename nor servname" in msg or "No address associated" in msg \
                or "Temporary failure in name resolution" in msg:
            detail = "el dominio no existe en el DNS: crea el registro (A/CNAME) que apunte a tu IP pública"
        elif "CERTIFICATE" in msg.upper() or "SSL" in msg.upper():
            detail = "el certificado no vale para ese dominio: pide uno en tu proxy (Let's Encrypt) y fuerza HTTPS"
        else:
            detail = "no conecta con tu proxy: ¿apunta el dominio a tu IP pública y llega el puerto 443 al proxy?"
    except (httpx.HTTPError, httpx.InvalidURL):
        detail = "no se ha podido comprobar esa URL: revisa que esté bien escrita"
    finally:
        shares.challenges.discard(code)
    result = {"ok": ok, "at": int(shares.clock()), "detail": detail, "url": s["url"], "listen": s["listen"]}
    if shares.settings == s:  # si se cambió algo mientras, este resultado ya no dice nada
        shares.check = result
        shares.save()
    return result


# --- el servidor en su puerto ----------------------------------------------------------------------------------
class _Config(uvicorn.Config):
    def configure_logging(self) -> None:
        pass  # el registro es el del panel: no se toca


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):
        yield  # las señales son del panel: este servidor se para cuando el panel lo dice (stop)


class _HideTokens(logging.Filter):
    """En el registro de accesos, /s/<código> sale como /s/…: el código es la llave del enlace."""

    def filter(self, record):
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and args[2].startswith("/s/"):
            record.args = (*args[:2], re.sub(r"^/s/[^/?]+", "/s/…", args[2]), *args[3:])
        return True


class ShareServer:
    """Sirve `app` en la dirección de los ajustes mientras compartir esté encendido."""

    def __init__(self, app, shares: Shares, proxies: str = PROXIES):
        self.app, self.shares, self.proxies = app, shares, proxies
        self.server = self.task = None
        self.error = None
        self.listening = ""
        access = logging.getLogger("uvicorn.access")
        if not any(isinstance(f, _HideTokens) for f in access.filters):
            access.addFilter(_HideTokens())

    def status(self) -> dict:
        return {"running": bool(self.task and not self.task.done()), "listen": self.listening, "error": self.error}

    async def start(self) -> None:
        s = self.shares.settings
        self.error = None
        if not s["enabled"] or not s["listen"]:
            return
        try:
            host, port = parse_listen(s["listen"])
            if port in self.shares.reserved:
                raise ShareError(f"el {port} es el puerto del panel: elige otro en «Escuchar en»")
        except ShareError as e:
            self.error = str(e)
            return
        sock = None
        try:
            sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))  # aquí y no en uvicorn: si falla, uvicorn haría sys.exit y tiraría el panel
        except OSError as e:
            if sock:
                sock.close()
            self.error = f"no se puede escuchar en {s['listen']}: {e.strerror or e}"
            log.warning("compartir: %s", self.error)
            return
        cfg = _Config(self.app, lifespan="off", log_config=None, proxy_headers=True, forwarded_allow_ips=self.proxies,
                      server_header=False, timeout_graceful_shutdown=3)
        self.server = _Server(cfg)
        self.listening = s["listen"]
        self.task = asyncio.create_task(self._run(self.server, sock))
        await asyncio.sleep(0)

    async def _run(self, server, sock) -> None:
        try:
            await server.serve(sockets=[sock])
        except Exception as e:  # noqa: BLE001
            self.error = f"el servidor de enlaces se ha parado: {e}"
            log.exception("compartir")
        finally:
            sock.close()

    async def stop(self) -> None:
        task, server = self.task, self.server
        self.task = self.server = None
        self.listening = ""
        if not task:
            return
        server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(task), 8)
        except asyncio.TimeoutError:
            server.force_exit = True
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    async def reload(self) -> None:
        await self.stop()
        await self.start()
