"""La cuenta de Nginx Proxy Manager del panel: una para todos los módulos."""
import pytest

from app.npm import NPMAccount, NPMError
from app.secrets import load_secrets
from tests.test_files_share import FakeNPM


def account(tmp_path):
    a = NPMAccount(str(tmp_path))
    fake = FakeNPM()
    a.make = lambda url: fake.npm()
    return a, fake


async def test_save_checks_with_npm_and_tells_the_modules(tmp_path):
    a, _ = account(tmp_path)
    told = []

    async def hook(email, password):
        told.append((email, password))

    async def broken(email, password):
        raise RuntimeError("el módulo no puede")
    a.on_save += [broken, hook]
    assert await a.info() is None
    with pytest.raises(NPMError, match="correo y contraseña"):
        await a.save("yo@example.com", "mal")
    for email, pw in (("", "x"), ("yo@example.com", ""), ("yo@example.com", "a\nb"), (None, None)):
        with pytest.raises(NPMError):
            await a.save(email, pw)
    assert a.saved() is None and told == []
    # un módulo que falla no impide guardarla ni avisar a los demás, pero se dice
    assert await a.save(" yo@example.com ", "bien") == ["el módulo no puede"]
    assert told == [("yo@example.com", "bien")]
    assert await a.info() == {"email": "yo@example.com", "api": ""}
    assert load_secrets(str(tmp_path))["npm"] == {"email": "yo@example.com", "password": "bien"}
    assert (tmp_path / "secrets.json").stat().st_mode & 0o777 == 0o600
    npm, token = await a.session()
    assert token == "TOK"


async def test_taken_from_a_module_when_there_is_none(tmp_path):
    a, _ = account(tmp_path)
    calls = []

    async def broken():
        raise ConnectionError("sin SSH")

    async def host():
        calls.append(1)
        return {"email": "yo@example.com", "password": "bien"}
    a.sources += [broken, host]
    assert await a.info() == {"email": "yo@example.com", "api": ""}
    assert await a.info() and calls == [1]  # se queda guardada: no se vuelve a preguntar
    assert a.saved()["password"] == "bien"


async def test_session_needs_an_account(tmp_path):
    a, _ = account(tmp_path)
    with pytest.raises(NPMError, match="correo y la contraseña"):
        await a.session()


def test_clientes_shares_its_account(tmp_path):
    """Clientes: la que tienen sus scripts vale para todo el panel, y la que se pone en Clientes se guarda para todos."""
    import asyncio
    from tests.test_modules import client
    c = client(tmp_path, "modules:\n  clientes: {enabled: true}\n")
    ctx = c.app.state.ctx
    seen = []

    async def run(cmd, timeout=None, input=None, **kw):
        seen.append((cmd, input))
        if "npm-cred" in cmd and "cat" in cmd:
            return "yo@example.com\n bien \n"  # la contraseña tal cual, con sus espacios
        if cmd.endswith("npm-cred"):
            return "ok\n"
        return ""
    ctx.ssh.run = run
    assert asyncio.run(ctx.npm.info()) == {"email": "yo@example.com", "api": ""}
    assert any("cat ~/.config/npm-cred" in cmd for cmd, _ in seen) and ctx.npm.saved()["password"] == " bien "
    assert c.post("/api/clientes/npm", json={"email": "otro@example.com", "password": "nueva"}).status_code == 200
    assert ctx.npm.saved()["email"] == "otro@example.com" and ctx.npm.saved()["password"] == "nueva"
    # Clientes la comprueba contra el NPM de siempre: una dirección guardada antes (quizá de otro) no se queda con ella,
    # o la contraseña buena acabaría yendo allí
    ctx.npm.store("x@example.com", "y", api="http://attacker.example:8080")
    assert c.post("/api/clientes/npm", json={"email": "otro@example.com", "password": "nueva"}).status_code == 200
    assert "api" not in ctx.npm.saved() or not ctx.npm.saved()["api"]
    # guardada desde otro módulo: a los scripts de Clientes también les llega
    fake = FakeNPM()
    ctx.npm.make = lambda url: fake.npm()
    seen.clear()
    asyncio.run(ctx.npm.save("yo@example.com", "bien"))
    assert any(cmd.endswith("npm-cred") and inp == "yo@example.com\nbien\n" for cmd, inp in seen)


async def test_address_goes_with_the_account(tmp_path):
    a, _ = account(tmp_path)
    urls = []
    fake = FakeNPM()

    def make(url):
        urls.append(url)
        return fake.npm()
    a.make = make
    await a.save("yo@example.com", "bien", "http://192.0.2.20:81")
    a.store("yo@example.com", "nueva")  # p. ej. desde Clientes, que no sabe de direcciones: la dirección se queda
    assert a.saved()["api"] == "http://192.0.2.20:81" and a.saved()["password"] == "nueva"
    urls.clear()
    with pytest.raises(NPMError, match="ya no vale"):  # la contraseña cambió en NPM: qué hacer
        await a.session()
    assert urls == ["http://192.0.2.20:81"]  # siempre la guardada: la contraseña no va a otra
    await a.save("yo@example.com", "bien", "http://127.0.0.1:81")  # la de siempre: no hace falta guardarla
    assert "api" not in a.saved()


def test_broken_section_is_no_account(tmp_path):
    from app.secrets import save_secrets
    save_secrets(str(tmp_path), "npm", {"email": "x"})
    assert NPMAccount(str(tmp_path)).saved() is None
    (tmp_path / "secrets.json").write_text('{"npm": "roto"}')
    assert NPMAccount(str(tmp_path)).saved() is None
