# pocketpanel

Your home server in your pocket: a small, self-hosted phone app (PWA) to keep an eye on a Linux + Docker
server and fix things from the couch. Lightweight (FastAPI + vanilla JS, one container), private by default
(listens only on `127.0.0.1`, meant to be reached over [Tailscale](https://tailscale.com)) and modular: turn on
only what you use.

> 🇪🇸 La interfaz está en español. [Instrucciones en español más abajo](#en-español).

<p align="center">
  <img src="docs/screenshots/phone.png" alt="pocketpanel on a phone: status, containers, AI assistant chat and terminal" width="100%">
</p>

<p align="center">
  <a href="docs/screenshots/trailer.mp4"><img src="docs/screenshots/trailer-poster.png" alt="Watch the 30-second trailer" width="70%"></a><br>
  <sub>▶ <a href="docs/screenshots/trailer.mp4">Watch the 30-second trailer</a> · screenshots use demo data</sub>
</p>

## Features

Always on:

- **Status**: CPU, RAM, temperature, disks, uptime and 1 h / 24 h / 7 d history charts.
- **Disk health** (SMART): a light per disk, alerts when something gets worse (bad sectors, cable errors, heat, a
  failed self-test) and scheduled self-tests. Needs passwordless `sudo smartctl`; it never wakes a sleeping disk.
- **Tailscale**: if the server has Tailscale, a widget with your tailnet's devices, a light for online/offline, their
  IP and when they were last seen. Read-only (`tailscale status`); hide it from Estado's ✎ if you don't want it.
- **Containers and system services**: list, start / stop / restart, live logs, open button for each web UI. Below
  the containers, the systemd services you installed or that are running (not the OS plumbing), and any failed one.
- **Push alerts** (Web Push): a container stops, a disk fills up, a module reports a problem.
- PIN login with rate limiting, installable as an app on Android / iOS.

Optional modules, turned on and configured from the app itself (**Status → ⚙ Modules**):

| Module | What it does | Needs on the host |
|---|---|---|
| `terminal` (on) | Full terminal (bash, tmux) on the host over SSH, several sessions in tabs or side by side (split), copy/paste on desktop and phone | `tmux` for tmux mode |
| `actions` (on) | One-tap buttons that run your own commands (`actions.yml`) | – |
| `updates` (on) | Daily check for newer images, one-tap update with automatic rollback if the new container doesn't come up | – |
| `packages` | System packages (apt) waiting for an update, with security ones and a pending reboot flagged; check and upgrade from Estado. The upgrade runs detached on the host, so it survives the panel restarting (e.g. when Docker itself is upgraded) | passwordless `sudo apt update` and `sudo apt upgrade -y` (`user ALL=(root) NOPASSWD: /usr/bin/apt update, /usr/bin/apt upgrade -y`) |
| `asistente` | Chat with the AI on your server: [Claude Code](https://claude.com/claude-code), Google Antigravity's `agy` or [OpenCode](https://opencode.ai) (any provider, or a local model with Ollama; Codex coming), several conversations at once, attach files, a 🩺 diagnosis button and a daily health report by push | at least one of them installed on the server (you log in from the panel) |
| `backups` | Nightly incremental backups (rsync + hardlinks) of a folder to another machine over SSH, restore one app's folder from the container sheet | `rsync` on both ends |
| `raid` | mdadm RAID state + SMART (local or on another box over SSH) | `mdadm`, `smartctl` |
| `files` | Lightweight file manager over SFTP (the same SSH connection): browse, multi-select, copy/cut and paste between folders, rename, delete, upload (drag and drop), download (folders as `.tar`), preview images/video/audio/PDF and edit text files. Limited to the folders you list. Optional public share links (see below) | – |
| `servidores` | Several pocketpanels in one: totals of every server (CPU weighted by cores, RAM, local disks, containers), a card per server with its containers (start / stop / restart with a "see and touch" key) and a button to open its own panel. Push when one stops answering and when it's back | the other panels must listen on the network (`PANEL_BIND`) |
| `sites` | Checks that your websites answer and how many days their TLS certificate has left; push alert when one goes down, comes back or is about to expire | – |
| `ntfy` | Messages from one or more [ntfy](https://ntfy.sh) topics in an Estado widget (filter by topic, priority, links and attachments). Subscribe from the widget itself; the panel polls (no open connection): on opening Estado and every 10 min in the background so nothing expires unseen, or every 30 s with the optional push for each new message. ntfy.sh or your own server, with an access token for protected topics | – |
| `downloads` | qBittorrent (pause/resume, speeds, ETA), Sonarr/Radarr queue and what airs in the next 7 days; push when a download finishes or *arr reports a problem | qBittorrent / Sonarr / Radarr |
| `jellyfin` | Manage Jellyfin accounts and invites through [jfa-go](https://github.com/hrfee/jfa-go) | jfa-go |
| `stocks` | Stock and crypto portfolio: prices, rule-based buy/hold/sell verdicts (RSI, MACD, Bollinger, ATR stops, entry zones), watchlist, a "discover" scan of ~50 large caps, a top 10/20 of the largest cryptocurrencies by market cap (in euros, 24/7, technical verdict only, no stablecoins), a «Top ETFs» of 16 UCITS ETFs in euros (world, S&P 500, Nasdaq 100, emerging, Europe, some sectors) whose verdict combines the ETF's own technicals with its top 10 holdings weighted by weight (and says so when those cover too little: then it is technical only), and Telegram/push alerts when a verdict changes. Under «Todo», a single «Mejores entradas ahora» list mixes the real candidates of the three kinds (buy zone or possible entry only, at most 5 per kind, no filler) with a common score: signal level, then what backs it beyond the chart (analysts for a stock, its companies for an ETF, nothing for crypto), then timing, with ETF > stock > crypto only as a tie-break. What you hold or watch never appears in any discovery list and comes back when you drop it. Crypto and ETF cards look different, a Todo/Acciones/ETFs/Cripto filter shows each kind's own list, and adding by symbol or name (BTC, bitcoin, VWCE, world, s&p) finds the coin or ETF, listing the coin first when a stock or ETF shares the ticker. ETFs share the stocks' position limit; crypto has its own and records the exact amount you received. It only records what you do at your broker or exchange | downloads `curl_cffi` (~38 MB) when enabled |
| `cobros` | What your clients owe you (for freelancers): programs with yearly plans, subscribers per plan (green = paid until the next date, red = overdue), loose debts, staged payments for projects and recent payments. When a client charge is fully paid its invoice is made by filling your own `.xlsx` template, and saved in `data/cobros/facturas/<year>/`. Push at 9:00 for new and overdue charges | – |

On a wide screen it switches to a sidebar layout:

![pocketpanel desktop layout](docs/screenshots/desktop.png)

## Install (Ubuntu / Debian + Docker + Tailscale)

Requirements: Docker with the compose plugin (your user in the `docker` group), `openssh-server`, `python3`.

```sh
git clone https://github.com/dromerCode/pocketpanel.git ~/pocketpanel
cd ~/pocketpanel
./install.sh                 # run as your normal user, not root
```

That's the only command. The installer builds the image, creates an SSH key that the panel uses to reach the
host (restricted to `from="127.0.0.1"`), offers to publish the panel on your tailnet with HTTPS
(`tailscale serve`, needed for the installable app and push notifications) and prints a **QR code**.

Scan it with your phone: it opens a **setup wizard** (server name, time zone, PIN, which modules you want with
their options and a live requirements check, notifications, adding it to your home screen) and finishes with a
short **guided tour**. No files to edit.

<p align="center"><img src="docs/screenshots/setup.png" alt="Setup wizard and guided tour" width="100%"></p>

### Configure

Open **Status → ⚙** in the app: a "module store" where you switch modules on and off, fill in their options,
run a requirements check on the server (is `rsync` there? can it SSH into the backup box? is `claude` installed?)
and save. The panel rewrites `config.yml` (keeping your comments) and restarts itself in a couple of seconds.

<p align="center"><img src="docs/screenshots/modules.png" alt="Modules screen" width="320"></p>

You can still edit `config.yml` by hand (every option is commented) and apply with
`docker compose up -d --force-recreate`. Passwords entered in the app (jfa-go) are stored in `data/secrets.json`
(0600), not in `config.yml`. Change the PIN with `./install.sh NEWPIN`. Update with `git pull && ./install.sh`.

### Backups as root (optional)

By default backups and restores run as your user, so files only root can read are skipped (the panel tells
you which ones) and those backups can't be restored. To copy everything:

```sh
sudo ./install-root.sh        # again after changing modules.backups; --remove to undo
```

It copies `backup.sh` / `restore.sh` to `/etc/pocketpanel` (owned by root, source and destination fixed from your
config) and adds a sudoers rule that lets your user run **only those two scripts** as root.

## Without Tailscale

Tailscale is optional. To reach the panel directly on a port of your server, add to `.env`:

```sh
PANEL_BIND=0.0.0.0   # or one IP of the server, e.g. its LAN address
PANEL_PORT=9300
```

and run `docker compose up -d --force-recreate` (answer *n* if `./install.sh` offers `tailscale serve`).
Open `http://<server>:9300`. Over plain HTTP everything works except push notifications and installing it as an
app, which browsers only allow over HTTPS: put it behind your reverse proxy (NPM, Caddy, Traefik…, with
WebSockets on) and set `PANEL_TRUSTED_PROXIES` to the proxy's IP (CIDR allowed, e.g. `172.16.0.0/12` for a
proxy in Docker) so the panel sees the real client IP for the login limit. If the proxy gives it a domain, add it
to `PANEL_ALLOWED_HOSTS` (comma-separated): the panel only answers to IP addresses, names without a dot,
`*.ts.net`, `*.local` and the names listed there, so a web page can't point its own domain at the panel (DNS
rebinding). Changes and WebSockets are only accepted from the panel's own page: other sites, even other ports of
the same IP or sibling subdomains, can't act through your browser.

## Share links (files module)

Share a file or a folder with someone who isn't on your tailnet, without exposing the panel. **❐ Archivos → 🔗**
walks you through it step by step, and shows ✓ or ✗ on each step:

1. **Turn it on and choose where it listens** (`IP:port`). The panel serves *only* the links there, on a separate
   listener: no login, API, terminal or files outside the links. With your proxy in Docker it suggests the gateway
   of the proxy's network (e.g. `172.17.0.1:9301`), so not even your LAN sees it.
2. **Firewall**, only when needed. With ufw on and a proxy container running, it shows the exact rule that lets
   only that container in, with «Copiar» and «Abrir en la Terminal». The terminal opens with the command typed
   but not run: the panel never changes the firewall itself. The panel then checks from inside the proxy
   container (`docker exec` + curl) that it gets through.
3. **Your public address, with HTTPS.** One field (the domain) and **Comprobar**: the panel opens your URL like
   anyone would, with a one-time code only it can answer, and tells you whether it works or where it stops (DNS,
   certificate, proxy can't reach the port, access list, or the domain points somewhere else). If it doesn't work
   and your proxy is Nginx Proxy Manager, the same button shows what the panel would change there (create the host,
   or repoint an existing one) and «Crearlo/Cambiarlo en NPM» does it, with an existing or new Let's Encrypt
   certificate, and checks again. It uses the panel's NPM account: one for every module, kept in
   `data/secrets.json` and never sent back by the API. The `clientes` module shares it both ways. With other
   proxies it shows the address to forward to and a Caddy snippet.
4. **Share.** Select one file or folder → **Compartir**: permanent or for as many days as you choose, optionally
   with a password (visible while you type it and shown once with the new link; only its hash is kept). The
   list shows each exact link.

Folders show their contents as a list or as a grid (thumbnails, the file type in the corner and the name below),
with a toggle between the two. Photos, videos and audio open on their own page with previous/next. No hidden files
or symlinks are shown and nothing outside the folder is ever served. Folders download as a `.zip`. 🔗 also lists every link with its downloads and lets you remove it. Links and settings live in
`data/shares.json`; expired links are cleaned up a week later. If the proxy isn't on `127.0.0.1` or in Docker
(`172.16.0.0/12`), set `PANEL_SHARE_TRUSTED_PROXIES` in `.env` so the password retry limit sees real client IPs.

## Several servers in one panel

Install pocketpanel on each machine and turn on the `servidores` module on all of them. One of them (the one you
open from your phone) becomes the main panel and shows every server: totals, a card per server and a button to
open each one's own panel.

1. On every **other** server, let the main panel reach it: `PANEL_BIND=0.0.0.0` (or its LAN address) and
   `PANEL_PORT` in `.env`, then `docker compose up -d --force-recreate`. The module's requirement check warns
   you if it still listens only on `127.0.0.1`.
2. On that server: **⧉ Servidores → ⚙ → «Dejar que otro panel vea este»**, name the key and choose *Solo ver*
   (see only) or *Ver y tocar* (also start / stop / restart containers). The key is shown once: copy it.
3. On the main panel: **⧉ Servidores → Conectar un servidor** with `http://<its address>:<port>` and the key.
   «Probar» tells you straight away if it answers. Optionally, a different address for the ↗ button (e.g. its
   HTTPS / Tailscale name).

A link key only opens `/api/node/*` (a resource summary and container start / stop / restart): no terminal,
files or settings, and the PIN still protects everything else. Revoke it from the same screen and the main panel
loses access at once. Over plain HTTP the key travels unencrypted on your LAN: if that network isn't trusted,
use Tailscale or an HTTPS reverse proxy for the URL.

## Security notes

- By default the backend binds to `127.0.0.1` with host networking: it is not reachable from your LAN, only
  through `tailscale serve` or a reverse proxy. `PANEL_BIND` changes that (see above).
- Anyone with the PIN gets a shell as your user and access to the Docker socket, which is root-equivalent.
  Use a long PIN and keep it on your tailnet.
- The panel's SSH key only works from `127.0.0.1`.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest pytest-asyncio
.venv/bin/pytest
```

Backend in `app/`, frontend in `web/` (no build step). Each optional module is a self-contained folder in
`app/modules/<name>/` (manifest, API, checks and its own interface) that is only loaded when enabled; adding a
module means adding a folder. See [Writing a module](docs/modules.md).

---

## En español

**pocketpanel** es una app para el móvil (PWA) con la que controlas tu servidor casero: estado, contenedores,
terminal, avisos push y, si quieres, un asistente IA (Claude Code, agy u OpenCode), backups, RAID y usuarios de Jellyfin. Va en un solo contenedor,
escucha solo en `127.0.0.1` y se abre desde el móvil por Tailscale.

### Instalación rápida

**Antes de empezar**, en el servidor necesitas:

```sh
sudo apt install openssh-server tmux rsync     # rsync solo si vas a usar backups
sudo usermod -aG docker $USER                  # y cierra sesión y vuelve a entrar
```

(Docker con el plugin de compose y Tailscale ya instalados y con sesión iniciada.)

**1. Instalar** (como tu usuario, no con sudo):

```sh
git clone https://github.com/dromerCode/pocketpanel.git ~/pocketpanel
cd ~/pocketpanel
./install.sh
```

Si tienes Tailscale, te pregunta si lo publica en tu tailnet (te pedirá la contraseña de sudo) y al final saca
un **código QR**. Escanéalo con el móvil (conectado a tu tailnet): se abre un **asistente** que te pide el nombre
del servidor, la zona horaria, tu **PIN** y qué módulos quieres (con sus opciones y comprobando en el servidor que
tienes lo necesario), y termina con un **tutorial** de la app. No hay que editar ningún archivo.

Si no te sale el QR, abre la dirección que te enseña y mete el **código de instalación** que aparece debajo.
Para tenerla como una app: menú del navegador → **"Instalar aplicación"** / "Añadir a pantalla de inicio".

**2. Cambiar cosas más tarde** (opcional): en la app, **Estado → ⚙**. Es una "tienda" con todos los módulos (backups,
RAID, asistente IA, usuarios de Jellyfin…): tocas uno, lo activas, rellenas sus opciones, pulsas **Comprobar requisitos**
(mira en el servidor si tienes lo necesario) y **Guardar y reiniciar**. El panel se reinicia solo en un par de
segundos. En "Ajustes generales" cambias el nombre del servidor, los discos que se ven, etc.

**Con el Asistente IA** (Claude Code, `agy` —la CLI de Google Antigravity— u OpenCode, instalados en el servidor): actívalo en
⚙ y, en su ficha, enciende los motores que tengas (los cambios se guardan solos). Si alguno no tiene la sesión
iniciada, «Iniciar sesión» te da el enlace para entrar con tu cuenta y una caja para pegar el código, sin salir de
la ficha. Cada motor tiene sus permisos (🔒 solo mirar, ✏️ editar archivos o ⚠️ todo) porque el chat
no puede preguntarte antes de hacer algo. **OpenCode** funciona sin cuenta con sus modelos gratis (en su ficha
hay un enlace opcional para conectar la de un proveedor); si tienes Ollama, «¿Tienes IA local con Ollama?» lo busca
y añade tus modelos a OpenCode (o te explica cómo instalarlo). En OpenCode, «editar» deja crear y cambiar archivos
pero no ejecutar comandos. En la pestaña ✦ Asistente eliges con quién hablas (proveedor, modelo y
esfuerzo), puedes tener varias conversaciones a la vez y hay un resumen diario por push que configuras en la misma
ficha (a qué hora, qué revisa y con qué motor). Si tenías el módulo de Claude, tu `config.yml` se pasa solo al
nuevo (deja una copia en `config.yml.bak-asistente`, junto a él o, con Docker, en `data/`).

Si prefieres, todo sigue estando en `~/pocketpanel/config.yml` (comentado) para editarlo a mano y aplicar con
`docker compose up -d --force-recreate`. Los botones de acciones rápidas se editan en `actions.yml`.

**Otras cosas:**

- Cambiar el PIN: `./install.sh NUEVOPIN`
- Actualizar a la última versión: `git pull && ./install.sh`
- Si algo no va: `docker logs pocketpanel`
- Sin Tailscale: pon `PANEL_BIND=0.0.0.0` y `PANEL_PORT=<puerto>` en el `.env` y
  `docker compose up -d --force-recreate`; se abre en `http://<servidor>:<puerto>`. Los avisos y la app
  instalable necesitan HTTPS (ponlo detrás de tu proxy inverso). Detalles en *Without Tailscale*, arriba.
- Varios servidores en un panel: instala pocketpanel en cada uno y activa el módulo **Servidores** en todos.
  En los demás pon `PANEL_BIND` (su IP de la red local) y `PANEL_PORT` en el `.env`, y en su pestaña ⧉ → ⚙ crea
  una **clave de enlace** (*Solo ver* o *Ver y tocar*). En el principal, ⧉ → **Conectar un servidor** con
  `http://<ip>:<puerto>` y esa clave. La clave solo deja ver recursos y arrancar/parar/reiniciar contenedores.
- Compartir archivos o carpetas con un enlace público: ❐ Archivos → 🔗 te guía paso a paso (dónde escucha,
  cortafuegos, tu proxy con HTTPS y una comprobación de que funciona). Luego selecciona algo → **Compartir**
  (permanente o con caducidad, con contraseña si quieres). Detalles en *Share links*.
- Ojo: con el PIN se puede usar la terminal y Docker de tu servidor. No lo compartas y no lo expongas a
  internet.

## License

[MIT](LICENSE)
