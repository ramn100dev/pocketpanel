"""Que solo la página del propio panel pueda usarlo (otras webs, aunque sean del mismo «sitio», no), que solo conteste a
nombres conocidos (DNS rebinding) y que el límite del PIN aguante muchos intentos a la vez."""
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth
from app.guard import allowed_host, host_name, parse_hosts
from app.main import app, limiter


@pytest.fixture
def client():
    limiter.fails.clear()
    c = TestClient(app)
    assert c.post("/api/login", json={"pin": "1234"}).status_code == 200
    return c


def test_hosts():
    extra = parse_hosts("panel.example.com, Otro.Example.org.")
    for h in ("100.64.0.7:9300", "127.0.0.1", "[fd7a:115c:a1e0::1]:9300", "localhost:9300", "servidor:9300",
              "servidor.tail1234.ts.net", "servidor.local", "panel.example.com", "otro.example.org", "testserver"):
        assert allowed_host(h, extra), h
    for h in ("", "evil.example", "panel.example.com.evil.net", "servidor.evil.net:9300", "x.ts.net.evil.com"):
        assert not allowed_host(h, extra), h
    assert host_name("[::1]:80") == "::1" and host_name("A.b:1") == "a.b"


def test_other_hosts_get_nothing(client):
    # una web que apunta su dominio a la IP del panel (DNS rebinding) no recibe ni la página ni puede entrar
    for path in ("/", "/api/me"):
        assert client.get(path, headers={"host": "rebind.evil.example:9300"}).status_code == 421
    r = client.post("/api/login", json={"pin": "1234"}, headers={"host": "rebind.evil.example"})
    assert r.status_code == 421 and "PANEL_ALLOWED_HOSTS" in r.json()["detail"] and "set-cookie" not in r.headers
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/term?mode=shell", headers={"host": "rebind.evil.example"}) as ws:
            ws.receive_text()


@pytest.mark.parametrize("headers", [
    {"sec-fetch-site": "cross-site"},
    {"sec-fetch-site": "same-site"},  # otro puerto de la misma IP, o un subdominio hermano
    {"origin": "http://testserver:8089"},
    {"origin": "http://evil.example"},
    {"origin": "null"},
])
def test_writes_from_other_pages_are_refused(client, headers):
    r = client.post("/api/files/new", json={"path": "/tmp/x", "dir": False}, headers=headers)
    assert r.status_code == 403
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/ws/term?mode=shell", headers=headers) as ws:
            ws.receive_text()
    assert e.value.code == 4403


def test_own_page_and_non_browsers_work(client):
    for headers in ({"sec-fetch-site": "same-origin"}, {"origin": "http://testserver"}, {}):
        assert client.post("/api/logout", headers=headers).status_code == 200
        assert client.post("/api/login", json={"pin": "1234"}, headers=headers).status_code == 200
    # leer no cambia nada: con otra web también se sirve (la cookie Strict ya no va), y no se puede enmarcar
    r = client.get("/api/me", headers={"sec-fetch-site": "cross-site"})
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_only_real_json(client):
    # un formulario o un text/plain de otra web no se toma por JSON
    r = client.post("/api/login", content=b'{"pin": "1234"}', headers={"content-type": "text/plain"})
    assert r.status_code == 415
    assert client.post("/api/login", content=b"[1]", headers={"content-type": "application/json"}).status_code == 400


def test_parallel_pin_guesses_count_before_checking():
    limiter.fails.clear()

    async def burst():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
            return await asyncio.gather(*(c.post("/api/login", json={"pin": f"{n:04d}"}) for n in range(30)))
    codes = [r.status_code for r in asyncio.run(burst())]
    assert codes.count(401) == auth.MAX_FAILS and codes.count(429) == 30 - auth.MAX_FAILS
    limiter.fails.clear()


def test_limiter_counts_everyone():
    t = [0.0]
    lim = auth.LoginLimiter(clock=lambda: t[0], max_fails=5, max_all=8)
    for i in range(8):
        assert lim.attempt(f"10.0.0.{i}")
    assert not lim.attempt("10.0.0.99")  # otra IP más: también espera
    t[0] += auth.LOCK_SECONDS + 1
    assert lim.attempt("10.0.0.99")
    lim.ok("10.0.0.99")  # acertar perdona ese intento, no los de los demás
    assert len(lim.fails[lim.ALL]) == 0 and "10.0.0.99" not in lim.fails
    lim.fail("a")
    lim.forgive("a")
    assert lim.fails["a"] == []
