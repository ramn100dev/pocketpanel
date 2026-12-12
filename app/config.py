"""Configuración: `.env` (cableado con el host y secretos, lo escribe install.sh) + `config.yml` (lo edita el usuario)."""
import copy
import io
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

import yaml

from .modules import REGISTRY
from .secrets import load_secrets


def _load_auth(data_dir: str) -> dict:
    import json
    try:
        return json.loads((Path(data_dir) / "auth.json").read_text())
    except (OSError, ValueError):
        return {}


log = logging.getLogger("pocketpanel.config")


class ConfigError(Exception):
    pass


TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Valores por defecto de cada módulo, sacados de su manifiesto (app/modules/<nombre>/__init__.py)
MODULE_DEFAULTS: dict[str, dict] = {name: m.defaults() for name, m in REGISTRY.items()}
# Módulos que ya no lo son: un config.yml que aún los tenga tiene que seguir arrancando
RETIRED_MODULES = {"tailscale", "claude"}

TOP_DEFAULTS = {"name": "servidor", "timezone": "Europe/Madrid", "disks": [], "disk_alert_percent": 90,
                "host_env": {}, "push_contact": "mailto:admin@example.com", "services": {}}
TOP_TYPES = {"name": str, "timezone": str, "disks": list, "disk_alert_percent": int, "host_env": dict,
             "push_contact": str, "services": dict}


@dataclass
class Config:
    name: str
    timezone: str
    disks: list
    disk_alert_percent: int
    host_env: dict
    push_contact: str
    services: dict
    modules: dict  # solo los activos, con sus valores por defecto
    pin_hash: str = ""
    secret: str = ""
    setup_code: str = ""
    ssh_host: str = "127.0.0.1"
    ssh_port: int = 22
    ssh_user: str = "root"
    ssh_key: str = "/ssh/id_ed25519"
    known_hosts: str = "/ssh/known_hosts"
    docker_sock: str = "/var/run/docker.sock"
    web_dir: str = ""
    data_dir: str = "/data"
    uploads_dir: str = "/uploads"
    actions_file: str = "/config/actions.yml"
    host_dir: str = ""
    claude_home: str = ""
    claude_cwd: str = ""
    jfa_user: str = ""
    jfa_pass: str = ""
    config_path: str = ""
    allowed_hosts: str = ""  # PANEL_ALLOWED_HOSTS: nombres con punto a los que contesta (el dominio del proxy)
    panel_port: int = 9300  # PANEL_PORT: el del panel (los enlaces no pueden escuchar en él)
    extra: dict = field(default_factory=dict)

    def enabled(self, name: str) -> bool:
        return name in self.modules

    def mod(self, name: str) -> dict:
        return self.modules.get(name) or copy.deepcopy(MODULE_DEFAULTS[name])


def _modules(raw) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("modules: tiene que ser un diccionario")
    out = {}
    for name, defaults in MODULE_DEFAULTS.items():
        given = raw.get(name)
        if given is None:
            given = {}
        if not isinstance(given, dict):
            raise ConfigError(f"modules.{name}: tiene que ser un diccionario")
        for k in given:
            if k not in defaults:
                raise ConfigError(f"modules.{name}.{k}: opción desconocida")
        m = {**copy.deepcopy(defaults), **given}
        if not isinstance(m["enabled"], bool):
            raise ConfigError(f"modules.{name}.enabled: tiene que ser true o false")
        if not m["enabled"]:
            continue
        for k, v in m.items():
            f = REGISTRY[name].field(k)
            if f and f["type"] == "time":
                if v is None and f.get("nullable"):
                    continue
                if not isinstance(v, str) or not TIME_RE.match(v):
                    raise ConfigError(f"modules.{name}.{k}: hora no válida (formato HH:MM)")
            elif f and f["type"] == "choice" and v not in f["choices"]:
                raise ConfigError(f"modules.{name}.{k}: tiene que ser uno de {', '.join(c for c in f['choices'] if c)}")
            elif type(defaults[k]) is not type(v):
                raise ConfigError(f"modules.{name}.{k}: tipo no válido (se esperaba {type(defaults[k]).__name__})")
        for f in REGISTRY[name].fields:
            if f.get("required") and not m[f["key"]]:
                raise ConfigError(f"modules.{name}.{f['key']}: obligatorio")
        if REGISTRY[name].validate:
            try:
                m = REGISTRY[name].validate(m)
            except ValueError as e:
                raise ConfigError(f"modules.{name}.{e}") from e
        out[name] = m
    for name in raw:
        if name not in MODULE_DEFAULTS and name not in RETIRED_MODULES:
            raise ConfigError(f"modules.{name}: módulo desconocido")
    return out


def yaml_safe(v):
    """Pone comillas a los textos que PyYAML leería como otra cosa (21:30 es 1290 en YAML 1.1, «yes» es True…):
    ruamel escribe en YAML 1.2 y no los entrecomilla."""
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString
    if isinstance(v, dict):
        return {k: yaml_safe(x) for k, x in v.items()}
    if isinstance(v, list):
        return [yaml_safe(x) for x in v]
    if isinstance(v, str) and not isinstance(v, DoubleQuotedScalarString):
        try:
            same = yaml.safe_load(v) == v
        except yaml.YAMLError:
            same = False
        return v if same else DoubleQuotedScalarString(v)
    return v


def migrate_claude(path: Path, raw: dict, data_dir: str = "/data") -> dict:
    """config.yml de antes del Asistente IA: modules.claude → modules.asistente. Se hace una vez: reescribe el
    fichero (conservando comentarios) y deja la copia en <config>.bak-asistente, o en la carpeta de datos si la del
    config no se puede escribir (en Docker config.yml va montado suelto)."""
    mods = raw.get("modules")
    if not isinstance(mods, dict) or "claude" not in mods:
        return raw
    from .modules.asistente import from_claude
    old = mods.get("claude") if isinstance(mods.get("claude"), dict) else {}
    new = None if "asistente" in mods else from_claude(old)
    try:
        from ruamel.yaml import YAML
        y = YAML()
        y.preserve_quotes = True
        y.indent(mapping=2, sequence=4, offset=2)
        text = path.read_text()
        data = y.load(text)
        m = data["modules"]
        if new is not None:
            m.insert(list(m.keys()).index("claude"), "asistente", yaml_safe(new))
        del m["claude"]
        buf = io.StringIO()
        y.dump(data, buf)
        bak = Path(f"{path}.bak-asistente")
        try:
            bak.write_text(text)
        except OSError:
            bak = Path(data_dir) / bak.name
            bak.write_text(text)
        with open(path, "w") as fh:  # in situ: suele ser un bind mount de un fichero
            fh.write(buf.getvalue())
        log.info("config.yml: modules.claude pasa a modules.asistente (copia en %s)", bak)
    except Exception as e:  # noqa: BLE001 — sin poder escribir, se migra solo en memoria
        log.warning("config.yml: no se pudo reescribir para el Asistente IA (%s); migrado solo en memoria", e)
    mods = {k: v for k, v in mods.items() if k != "claude"}
    if new is not None:
        mods["asistente"] = new
    return {**raw, "modules": mods}


def load_config(path: str | None = None, env: Mapping | None = None) -> Config:
    env = os.environ if env is None else env
    path = path or env.get("PANEL_CONFIG", "/config/config.yml")
    raw = {}
    p = Path(path)
    if p.exists():
        try:
            raw = yaml.safe_load(p.read_text()) or {}
        except yaml.YAMLError as e:
            raise ConfigError(f"config.yml no es YAML válido: {e}") from e
        if not isinstance(raw, dict):
            raise ConfigError("config.yml: tiene que ser un diccionario")
        raw = migrate_claude(p, raw, env.get("PANEL_DATA", "/data"))
    top = {}
    for k, d in TOP_DEFAULTS.items():
        v = raw.get(k, d)
        if v is None:
            v = copy.deepcopy(d)
        if not isinstance(v, TOP_TYPES[k]):
            raise ConfigError(f"{k}: tipo no válido (se esperaba {TOP_TYPES[k].__name__})")
        top[k] = v
    unknown = set(raw) - set(TOP_DEFAULTS) - {"modules"}
    if unknown:
        raise ConfigError(f"{sorted(unknown)[0]}: opción desconocida")
    top["host_env"] = {str(k): str(v) for k, v in top["host_env"].items()}
    top["disks"] = [str(d) for d in top["disks"]]

    e = env.get
    root = Path(__file__).resolve().parent.parent
    data_dir = e("PANEL_DATA", "/data")
    jfa = load_secrets(data_dir).get("jellyfin", {})
    stored = _load_auth(data_dir)
    claude_home = e("CLAUDE_HOME", "")
    try:
        ssh_port = int(e("PANEL_SSH_PORT", "22"))
    except ValueError as ex:
        raise ConfigError("PANEL_SSH_PORT: tiene que ser un número") from ex
    try:
        panel_port = int(e("PANEL_PORT", "9300"))
    except ValueError as ex:
        raise ConfigError("PANEL_PORT: tiene que ser un número") from ex
    return Config(
        **top,
        modules=_modules(raw.get("modules")),
        pin_hash=stored.get("pin_hash") or e("PANEL_PIN_HASH", ""),
        secret=e("PANEL_SECRET", "") or stored.get("secret", ""),
        setup_code=e("PANEL_SETUP_CODE", ""),
        ssh_host=e("PANEL_SSH_HOST", "127.0.0.1"),
        ssh_port=ssh_port,
        ssh_user=e("PANEL_HOST_USER", "root"),
        ssh_key=e("PANEL_SSH_KEY", "/ssh/id_ed25519"),
        known_hosts=e("PANEL_KNOWN_HOSTS", "/ssh/known_hosts"),
        docker_sock=e("PANEL_DOCKER_SOCK", "/var/run/docker.sock"),
        web_dir=e("PANEL_WEB", str(root / "web")),
        data_dir=data_dir,
        uploads_dir=e("PANEL_UPLOADS", "/uploads"),
        actions_file=e("PANEL_ACTIONS", "/config/actions.yml"),
        host_dir=e("PANEL_HOST_DIR", ""),
        claude_home=claude_home,
        claude_cwd=e("CLAUDE_CWD", "") or claude_home,
        jfa_user=jfa.get("jfa_user") or e("PANEL_JFA_USER", ""),
        jfa_pass=jfa.get("jfa_pass") or e("PANEL_JFA_PASS", ""),
        config_path=str(path),
        allowed_hosts=e("PANEL_ALLOWED_HOSTS", ""),
        panel_port=panel_port,
    )


def saved_values(path: str, name: str) -> dict:
    """Opciones de un módulo tal como están en config.yml (aunque esté apagado), con los valores por defecto."""
    try:
        raw = yaml.safe_load(Path(path).read_text()) or {}
        given = ((raw.get("modules") or {}).get(name)) or {}
    except (OSError, yaml.YAMLError, AttributeError):
        given = {}
    out = {k: v for k, v in copy.deepcopy(MODULE_DEFAULTS[name]).items() if k != "enabled"}
    out.update({k: v for k, v in given.items() if k in out} if isinstance(given, dict) else {})
    return out


settings = load_config()
