import asyncio
import base64
import hashlib
import hmac
import os
import time
import weakref

from fastapi import HTTPException, Request, WebSocket
from itsdangerous import BadSignature, TimestampSigner

COOKIE = "panel"
TOKEN_MAX_AGE = 30 * 24 * 3600
MAX_FAILS = 5
LOCK_SECONDS = 300
MAX_FAILS_ALL = 30  # entre todas las IPs: aunque alguien pueda cambiar de IP (o falsearla), no más que esto

_SCRYPT = dict(n=2**14, r=8, p=1, dklen=32)


def hash_pin(pin: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(pin.encode(), salt=salt, **_SCRYPT)
    return "scrypt:" + base64.b64encode(salt).decode() + ":" + base64.b64encode(dk).decode()


def verify_pin(pin: str, stored: str) -> bool:
    try:
        _, salt, dk = stored.split(":")
        got = hashlib.scrypt(pin.encode(), salt=base64.b64decode(salt), **_SCRYPT)
        return hmac.compare_digest(got, base64.b64decode(dk))
    except Exception:
        return False


def make_token(secret: str) -> str:
    return TimestampSigner(secret).sign(b"ok").decode()


def check_token(token: str, secret: str) -> bool:
    if not token:
        return False
    try:
        TimestampSigner(secret).unsign(token, max_age=TOKEN_MAX_AGE)
        return True
    except BadSignature:
        return False


class LoginLimiter:
    """Intentos fallidos por clave (la IP) y, con max_all, entre todas. Para que muchos intentos a la vez no se cuelen
    todos antes de que cuente el primer fallo, usa attempt(): mira y apunta el intento en el mismo paso (sin await
    entre medias) como fallido, y ok() lo perdona si sale bien."""

    ALL = "\0all"

    def __init__(self, clock=time.monotonic, max_fails=MAX_FAILS, window=LOCK_SECONDS, max_all=MAX_FAILS_ALL):
        self.clock, self.max_fails, self.window, self.max_all = clock, max_fails, window, max_all
        self.fails: dict[str, list[float]] = {}

    def _recent(self, key: str) -> list[float]:
        now = self.clock()
        recent = [t for t in self.fails.get(key, []) if now - t < self.window]
        if recent:
            self.fails[key] = recent
        else:
            self.fails.pop(key, None)
        return recent

    def allowed(self, ip: str) -> bool:
        if len(self.fails) > 10000:  # que no crezca sin límite con IPs que no vuelven
            for k in list(self.fails):
                self._recent(k)
        return len(self._recent(ip)) < self.max_fails and (
            not self.max_all or len(self._recent(self.ALL)) < self.max_all)

    def fail(self, ip: str) -> None:
        now = self.clock()
        self.fails.setdefault(ip, []).append(now)
        if self.max_all:
            self.fails.setdefault(self.ALL, []).append(now)

    def attempt(self, ip: str) -> bool:
        """¿Puede intentarlo? Si sí, ya cuenta como fallo hasta que ok() diga lo contrario."""
        if not self.allowed(ip):
            return False
        self.fail(ip)
        return True

    def forgive(self, key: str) -> None:
        """Quita un intento (el que salió bien), sin perdonar los demás."""
        mine = self.fails.get(key)
        if mine:
            mine.pop()

    def ok(self, ip: str) -> None:
        self.fails.pop(ip, None)
        mine = self.fails.get(self.ALL)
        if mine:
            mine.pop()  # el intento que salió bien no cuenta entre todos


_checks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # un semáforo por bucle de asyncio


async def verify_pin_async(pin: str, stored: str) -> bool:
    """verify_pin en un hilo (scrypt tarda): el panel sigue contestando mientras. Como mucho 4 a la vez."""
    loop = asyncio.get_running_loop()
    sem = _checks.get(loop)
    if sem is None:
        sem = _checks[loop] = asyncio.Semaphore(4)
    async with sem:
        return await asyncio.to_thread(verify_pin, pin, stored)


def require_auth(request: Request) -> None:
    if not check_token(request.cookies.get(COOKIE, ""), request.app.state.cfg.secret):
        raise HTTPException(401, "no autenticado")


async def ws_authed(ws: WebSocket) -> bool:
    if check_token(ws.cookies.get(COOKIE, ""), ws.app.state.cfg.secret):
        return True
    await ws.close(code=4401)
    return False
