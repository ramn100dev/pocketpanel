// Archivos: navegar, seleccionar, portapapeles (copiar/cortar → pegar en otra carpeta), subir, descargar y un
// visor/editor sencillo. La ruta va en el hash (#files/<ruta>) para que «atrás» del móvil suba de carpeta.
//
// Con ratón: clic selecciona (Ctrl/⌘ suma, Mayús un rango), doble clic abre y el clic derecho saca el menú (en una
// fila: lo de esa fila o de la selección; en el hueco: lo de la carpeta). Con el dedo: tocar abre, mantener pulsado
// (o tocar el icono) selecciona y, con algo seleccionado, tocar suma o quita. Teclado: Ctrl+A/C/X/V, Alt+Mayús+C
// (copiar la ruta), Supr, F2, Intro, Retroceso, Esc y la tecla de menú (o Mayús+F10).
//
// Compartir: 🔗 (arriba) enciende los enlaces públicos y los lista; con uno seleccionado, «Compartir» crea un enlace
// permanente o con caducidad. Los enlaces los sirve el panel en otro puerto (ver share.py).
import { api, copyText, el, fmtBytes, has, toast } from "/js/api.js";
import { watchJob } from "/js/ui.js";

const $ = (id) => document.getElementById(id);
const fine = matchMedia("(pointer: fine)");
// ¿ratón? Lo dice cada clic (pointerType); si no lo trae (un click() de teclado/lector), el puntero principal
const mouse = (ev) => (ev.pointerType ? ev.pointerType === "mouse" : fine.matches);
const CLIP_KEY = "fm-clip";
const HIDDEN_KEY = "fm-hidden";

let roots = [];
let cur = null;          // lo último de /api/files/list
let items = [];          // lo que se ve (filtrado)
const sel = new Set();   // nombres seleccionados
let anchor = null;       // para Mayús+clic
let clip = load(CLIP_KEY, null);  // { op: "copy" | "cut", paths, from }
let showHidden = load(HIDDEN_KEY, false);
let busy = false;
let shares = null;       // lo último de /api/files/shares

function load(k, d) { try { return JSON.parse(sessionStorage.getItem(k)) ?? d; } catch { return d; } }
function store(k, v) { try { sessionStorage.setItem(k, JSON.stringify(v)); } catch { /* sin almacenamiento */ } }

const join = (d, n) => `${d.replace(/\/$/, "")}/${n}`;
const url = (path, inline) => `/api/files/download?path=${encodeURIComponent(path)}${inline ? "&inline=1" : ""}`;
const go = (path) => { location.hash = `#files/${encodeURIComponent(path)}`; };
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

// --- iconos -----------------------------------------------------------------------------------------------
const KINDS = {
  image: /\.(jpe?g|png|gif|webp|avif|bmp|svg|heic|tiff?)$/i,
  video: /\.(mp4|mkv|webm|mov|avi|m4v|ts|wmv)$/i,
  audio: /\.(mp3|flac|ogg|opus|m4a|wav|aac)$/i,
  archive: /\.(zip|tar|gz|tgz|bz2|xz|zst|7z|rar|iso|deb)$/i,
  pdf: /\.pdf$/i,
  text: /(\.(txt|md|log|ya?ml|json|toml|ini|conf|cfg|env|sh|py|js|mjs|ts|css|html?|xml|csv|srt|sub|nfo|service|timer|sql|go|rs|c|h|cpp|java|php|rb|lua|properties)|^\.?[a-z]*rc|^dockerfile|^makefile|^readme|^license|^\.gitignore|^\.env.*)$/i,
};
function kind(e) {
  if (e.dir) return "dir";
  for (const [k, re] of Object.entries(KINDS)) if (re.test(e.name)) return k;
  return "file";
}
const NS = "http://www.w3.org/2000/svg";
function icon(k) {
  const s = document.createElementNS(NS, "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(NS, "path");
  p.setAttribute("d", k === "dir"
    ? "M3 6.5A1.5 1.5 0 0 1 4.5 5h4.6l2 2h8.4A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z"
    : "M6.5 3h7.5l4.5 4.5v12a1.5 1.5 0 0 1-1.5 1.5h-10.5a1.5 1.5 0 0 1-1.5-1.5v-15a1.5 1.5 0 0 1 1.5-1.5zM14 3v4.5h4.5");
  s.append(p);
  return el("span", { class: `fm-ico ico-${k}` }, s,
    k !== "dir" && k !== "file" ? el("b", {}, { image: "IMG", video: "VID", audio: "AUD", archive: "ZIP", pdf: "PDF", text: "TXT" }[k]) : null);
}

function when(t) {
  if (!t) return "";
  const d = new Date(t * 1000), now = new Date();
  if (d.toDateString() === now.toDateString()) return `hoy ${d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" })}`;
  return d.toLocaleDateString("es-ES", { day: "numeric", month: "short", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" });
}

// --- listado -----------------------------------------------------------------------------------------------
async function open(path, keepSel = false) {
  if (!roots.length) {
    try {
      roots = (await api("/api/files/roots")).roots;
    } catch (e) {
      return fail(e);
    }
    $("fm-root").replaceChildren(...roots.map((r) => el("option", { value: r.path }, r.name === "Inicio" ? `Inicio (${r.path})` : r.path)));
    if (!roots.length) return fail(new Error("ninguna carpeta de inicio existe: revísalas en Módulos → Archivos"));
  }
  path ||= cur?.path || roots[0].path;
  try {
    const d = await api(`/api/files/list?path=${encodeURIComponent(path)}`);
    if (!keepSel || d.path !== cur?.path) { sel.clear(); anchor = null; $("fm-filter").value = ""; }
    if (d.path !== cur?.path) $("fm-wrap").scrollTop = 0;
    cur = d;
    for (const n of [...sel]) if (!d.items.some((e) => e.name === n)) sel.delete(n);
    render();
  } catch (e) {
    if (cur && path !== cur.path) { toast(e.message, true); go(cur.path); return; }
    if (path !== roots[0].path) { toast(e.message, true); go(roots[0].path); return; }
    fail(e);
  }
}

function fail(e) {
  if (e.message === "no autenticado") return;
  $("fm-list").replaceChildren(el("li", { class: "fm-empty form-error" }, e.message));
}

function render() {
  const q = $("fm-filter").value.trim().toLowerCase();
  items = cur.items.filter((e) => (showHidden || !e.name.startsWith(".")) && (!q || e.name.toLowerCase().includes(q)));
  $("fm-root").value = cur.root;
  $("fm-up").disabled = !cur.parent;
  crumbs();
  $("fm-list").replaceChildren(...(items.length ? items.map(row)
    : [el("li", { class: "fm-empty muted" }, q ? "Nada coincide con el filtro." : "Carpeta vacía.")]));
  const hiddenN = cur.items.filter((e) => e.name.startsWith(".")).length;
  $("fm-info").textContent = [plural(items.length, "elemento", "elementos"),
    !showHidden && hiddenN ? `${hiddenN} ocultos` : null,
    cur.truncated ? "solo los 5000 primeros" : null,
    cur.free ? `${fmtBytes(cur.free.free)} libres` : null].filter(Boolean).join(" · ");
  bars();
}

function crumbs() {
  const root = cur.root, rel = cur.path.slice(root.length).split("/").filter(Boolean);
  const rootName = roots.find((r) => r.path === root)?.name || root;
  const parts = [[rootName, root]];
  rel.forEach((p, i) => parts.push([p, join(root, rel.slice(0, i + 1).join("/"))]));
  const nav = $("fm-crumbs");
  nav.replaceChildren(...parts.flatMap(([name, p], i) => [
    i && parts[i - 1][1] !== "/" ? el("span", { class: "fm-sep", "aria-hidden": "true" }, "/") : null,  // «/ home», no «/ / home»
    el("a", { href: `#files/${encodeURIComponent(p)}`, class: i === parts.length - 1 ? "on" : null }, name),
  ].filter(Boolean)));
  nav.scrollLeft = nav.scrollWidth;
}

function row(e) {
  const k = kind(e);
  const cut = clip?.op === "cut" && clip.paths.includes(join(cur.path, e.name));
  const li = el("li", { class: `fm-row${sel.has(e.name) ? " sel" : ""}${cut ? " cut" : ""}`, role: "option",
    "aria-selected": sel.has(e.name) ? "true" : "false", "data-name": e.name },
  el("button", { class: "fm-check", type: "button", "aria-label": `Seleccionar ${e.name}`, tabindex: "-1" }, icon(k)),
  el("span", { class: "fm-name" }, e.name, e.link ? el("span", { class: "muted" }, " ↪") : null),
  el("span", { class: "fm-meta mono" }, e.dir ? "" : fmtBytes(e.size)),
  el("span", { class: "fm-date" }, when(e.mtime)));
  return li;
}

function bars() {
  const n = sel.size;
  $("fm-selbar").hidden = !n;
  $("fm-sel-count").textContent = plural(n, "seleccionado", "seleccionados");
  $("fm-selbar").querySelector('[data-act="rename"]').disabled = n !== 1;
  const sh = $("fm-selbar").querySelector('[data-act="share"]');
  sh.hidden = !shareOn();
  sh.disabled = n !== 1;
  $("fm-clipbar").hidden = !!n || !clip;
  if (clip) {
    $("fm-clip-text").replaceChildren(`${plural(clip.paths.length, "elemento", "elementos")} para ${clip.op === "cut" ? "mover" : "copiar"}`,
      el("span", { class: "muted" }, clip.from === cur.path ? " · ve a la carpeta de destino" : ""));
    $("fm-paste").disabled = busy;
  }
  $("fm-list").classList.toggle("selecting", n > 0);
}

function select(name, how) {
  const names = items.map((e) => e.name);
  if (how === "only") { sel.clear(); sel.add(name); anchor = name; }
  else if (how === "toggle") { sel.has(name) ? sel.delete(name) : sel.add(name); anchor = name; }
  else if (how === "range" && anchor && names.includes(anchor)) {
    const [a, b] = [names.indexOf(anchor), names.indexOf(name)].sort((x, y) => x - y);
    sel.clear();
    names.slice(a, b + 1).forEach((x) => sel.add(x));
  }
  for (const li of $("fm-list").children) {
    const on = sel.has(li.dataset.name);
    li.classList.toggle("sel", on);
    li.setAttribute("aria-selected", on ? "true" : "false");
  }
  bars();
}

const entry = (name) => cur.items.find((e) => e.name === name);
const selected = () => [...sel].map((n) => join(cur.path, n));

// --- abrir -------------------------------------------------------------------------------------------------
function activate(name) {
  const e = entry(name);
  if (!e) return;
  const p = join(cur.path, e.name);
  if (e.dir) return go(p);
  const k = kind(e);
  if (k === "image" && !/\.(svg|heic|tiff?)$/i.test(e.name)) {
    return sheet(e.name, fmtBytes(e.size), el("div", { class: "fm-preview" }, el("img", { src: url(p, true), alt: e.name })), fileButtons(p));
  }
  if (k === "video" || k === "audio") {
    const media = el(k, { src: url(p, true), controls: true, preload: "metadata", class: "fm-media" });
    return sheet(e.name, fmtBytes(e.size), el("div", { class: "fm-preview" }, media,
      el("p", { class: "muted small" }, "Si no se reproduce, el navegador no conoce ese formato: descárgalo.")), fileButtons(p));
  }
  if (k === "pdf") return window.open(url(p, true), "_blank", "noopener");
  if (k === "text" || (k === "file" && e.size <= 256 * 1024)) return editor(p, e);
  location.href = url(p);
}

function fileButtons(p) {
  return el("div", { class: "btn-row" },
    el("a", { class: "btn btn-sm", href: url(p), download: "" }, "Descargar"),
    el("a", { class: "btn btn-sm", href: url(p, true), target: "_blank", rel: "noopener" }, "Abrir en otra pestaña"));
}

async function editor(p, e) {
  let d;
  try {
    d = await api(`/api/files/text?path=${encodeURIComponent(p)}`);
  } catch (ex) {
    if (/no parece|demasiado grande/.test(ex.message)) { location.href = url(p); return; }
    return toast(ex.message, true);
  }
  let mtime = d.mtime;
  const ta = el("textarea", { class: "fm-text mono", spellcheck: "false", autocapitalize: "off", autocomplete: "off" });
  ta.value = d.content;
  const status = el("span", { class: "muted small" }, "");
  const save = el("button", { class: "btn btn-sm btn-primary", type: "button", disabled: true, onclick: async () => {
    save.disabled = true;
    try {
      mtime = (await api("/api/files/text", { method: "PUT", body: { path: p, content: ta.value, mtime } })).mtime;
      status.textContent = "Guardado";
      original = ta.value;
      open(cur.path, true);
    } catch (ex) {
      toast(ex.message, true);
      save.disabled = false;
    }
  } }, "Guardar");
  let original = d.content;
  ta.addEventListener("input", () => { save.disabled = ta.value === original; status.textContent = save.disabled ? "" : "Sin guardar"; });
  ta.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "s") { ev.preventDefault(); if (!save.disabled) save.click(); }
  });
  sheet(e.name, `${fmtBytes(e.size)} · ${p}`, ta, el("div", { class: "fm-edit-bar" }, status,
    el("a", { class: "btn btn-sm", href: url(p), download: "" }, "Descargar"), save));
  sheetGuard = () => ta.value === original || confirm("Hay cambios sin guardar. ¿Cerrar igualmente?");
  ta.focus();
}

let sheetGuard = null;
function sheet(title, sub, ...body) {
  $("fm-sh-title").textContent = title;
  $("fm-sh-sub").textContent = sub || "";
  $("fm-sh-body").replaceChildren(...body);
  sheetGuard = null;
  $("fm-sheet").classList.remove("fm-fit", "fm-fit-wide");
  $("fm-sheet").hidden = false;
}
/** La última ventana, centrada y del tamaño de lo que lleva (no la grande de la vista previa); wide: la guía de 🔗. */
function fit(wide = false) {
  $("fm-sheet").classList.add("fm-fit");
  $("fm-sheet").classList.toggle("fm-fit-wide", wide);
}
function closeSheet(force = false) {
  if ($("fm-sheet").hidden) return;
  if (!force && sheetGuard && !sheetGuard()) return;
  $("fm-sheet").hidden = true;
  $("fm-sh-body").replaceChildren();  // para el vídeo/audio
}

// --- acciones ----------------------------------------------------------------------------------------------
function ask(title, label, value, okText, onok) {
  const input = el("input", { value: value || "", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
  const err = el("p", { class: "form-error" });
  const form = el("form", { class: "form fm-ask" }, el("label", {}, label, input), err,
    el("button", { class: "btn btn-primary" }, okText));
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    err.textContent = "";
    try {
      await onok(input.value.trim());
      closeSheet(true);
    } catch (ex) {
      err.textContent = ex.message;
    }
  };
  sheet(title, cur.path, form);
  input.focus();
  const dot = value?.lastIndexOf(".");
  input.setSelectionRange(0, dot > 0 ? dot : (value || "").length);  // sin la extensión, como en el escritorio
}

const newDir = () => ask("Nueva carpeta", "Nombre", "", "Crear", async (name) => {
  await api("/api/files/new", { method: "POST", body: { path: cur.path, name, dir: true } });
  await open(cur.path);
  select(name, "only");
});
const newFile = () => ask("Nuevo archivo de texto", "Nombre", "nuevo.txt", "Crear", async (name) => {
  await api("/api/files/new", { method: "POST", body: { path: cur.path, name, dir: false } });
  await open(cur.path);
  activate(name);
});

function newItem() {
  sheet("Nuevo", cur.path, el("div", { class: "btn-row fm-new" },
    el("button", { class: "btn", type: "button", onclick: newDir }, "Carpeta"),
    el("button", { class: "btn", type: "button", onclick: newFile }, "Archivo de texto"),
    el("button", { class: "btn", type: "button", onclick: () => { closeSheet(true); $("fm-upload").click(); } }, "Subir archivos")));
}

function selectAll() {
  items.forEach((e) => sel.add(e.name));
  select(null, "none");
}

async function copyPaths(paths) {
  const text = paths.join("\n");
  if (await copyText(text)) return toast(paths.length === 1 ? "Ruta copiada" : `${paths.length} rutas copiadas`);
  // el navegador no deja: que se pueda copiar a mano
  const ta = el("textarea", { class: "fm-text mono", readonly: "" });
  ta.value = text;
  sheet(paths.length === 1 ? "Ruta" : "Rutas", "No se ha podido copiar sola: selecciónala y cópiala a mano", ta);
  ta.select();
}

function rename() {
  if (sel.size !== 1) return;
  const [name] = sel;
  ask("Renombrar", "Nuevo nombre", name, "Renombrar", async (to) => {
    if (to === name) return;
    await api("/api/files/rename", { method: "POST", body: { path: join(cur.path, name), name: to } });
    await open(cur.path);
    select(to, "only");
  });
}

function toClip(op) {
  if (!sel.size) return;
  clip = { op, paths: selected(), from: cur.path };
  store(CLIP_KEY, clip);
  sel.clear();
  render();
}

async function paste() {
  if (!clip || busy) return;
  const move = clip.op === "cut";
  try {
    const j = await api("/api/files/paste", { method: "POST", body: { sources: clip.paths, dest: cur.path, move } });
    if (move) { clip = null; store(CLIP_KEY, null); }
    follow(j, move ? "Moviendo" : "Copiando");
  } catch (e) {
    toast(e.message, true);
  }
}

async function remove() {
  if (!sel.size) return;
  const names = [...sel];
  const what = names.length === 1 ? `«${names[0]}»` : plural(names.length, "elemento", "elementos");
  const dirs = names.filter((n) => entry(n)?.dir).length;
  if (!confirm(`¿Borrar ${what}${dirs ? " (las carpetas, con todo lo que tienen dentro)" : ""}? No hay papelera: no se puede deshacer.`)) return;
  try {
    follow(await api("/api/files/delete", { method: "POST", body: { paths: selected() } }), "Borrando");
  } catch (e) {
    toast(e.message, true);
  }
}

function download() {
  for (const p of selected()) {
    const a = el("a", { href: url(p), download: "" });
    document.body.append(a);
    a.click();
    a.remove();
  }
}

/** Sigue una tarea del servidor en la barra de progreso; al acabar, recarga. */
function follow({ job, title }, verb) {
  busy = true;
  bars();
  const jobUrl = `/api/files/jobs/${job}`;
  progress(`${verb}…`, null, () => watchJob(jobUrl, title, { ok: ["Hecho", true], failed: ["Ha fallado", false] }));
  const poll = async () => {
    let j;
    try {
      j = await api(jobUrl);
    } catch (e) {
      if (e.message === "no autenticado") return;
      return setTimeout(poll, 2000);
    }
    if (j.status === "running") {
      const last = j.lines.at(-1)?.replace(/^\S+\s+/, "") || "";
      progress(`${verb}… ${last}`, null, () => watchJob(jobUrl, title, { ok: ["Hecho", true], failed: ["Ha fallado", false] }));
      return setTimeout(poll, document.hidden ? 5000 : 1000);  // con el móvil bloqueado, sin prisa
    }
    busy = false;
    progress(null);
    if (j.status === "failed") toast(j.lines.at(-1)?.replace(/^\S+\s+/, "") || "Ha fallado", true);
    else toast({ Copiando: "Copiado", Moviendo: "Movido", Borrando: "Borrado" }[verb] || "Hecho");
    sel.clear();
    open(cur.path, true);
  };
  setTimeout(poll, 400);
}

function progress(text, pct = null, onlog = null) {
  const box = $("fm-progress");
  box.hidden = !text;
  if (!text) return;
  $("fm-progress-text").textContent = text;
  box.classList.toggle("indet", pct == null);
  $("fm-progress-bar").style.width = pct == null ? "" : `${pct}%`;
  $("fm-progress-log").hidden = !onlog;
  $("fm-progress-log").onclick = onlog;
}

// --- compartir ---------------------------------------------------------------------------------------------
const MAX_DAYS = 3650;  // lo que acepta el servidor: 10 años
const shareOn = () => !!(shares?.settings.enabled && shares.settings.url);

let sharesError = "";
const REOPEN_KEY = "fm-reopen-shares";
let npmConn = null;  // la sesión con Nginx Proxy Manager (paso 3): solo en memoria, se pierde al recargar
let npmDraft = {};  // lo escrito en el formulario de NPM (sin la contraseña), para no perderlo al volver a pintar
const openShares = async () => { await loadShares(true); sharesSheet(); };
async function loadShares(guide = false) {
  try {
    shares = await api(`/api/files/shares${guide ? "?guide=1" : ""}`);  // la guía (Docker, ufw) solo al abrir 🔗
    sharesError = "";
  } catch (e) {
    sharesError = e.message;
    if (e.message !== "no autenticado" && !guide) toast(e.message, true);
  }
  if (cur) bars();
  return shares;
}

function until(l) {
  if (l.expired) return "Caducado";
  if (!l.expires) return "Permanente";
  const d = new Date(l.expires * 1000);
  return `Hasta el ${d.toLocaleDateString("es-ES", { day: "numeric", month: "short" })} ${d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" })}`;
}

/** El botón dice «¡Copiado!» un momento y vuelve a lo que ponía. */
function copied(btn) {
  const was = btn.dataset.was || btn.textContent;
  btn.dataset.was = was;
  btn.textContent = "¡Copiado!";
  btn.classList.add("fm-copied");
  clearTimeout(btn._t);
  btn._t = setTimeout(() => { btn.textContent = was; btn.classList.remove("fm-copied"); }, 1800);
}

function linkBox(url, auto = false) {
  const input = el("input", { class: "fm-link mono", readonly: true, value: url, onfocus: (ev) => ev.target.select() });
  const copy = el("button", { class: "btn btn-sm", type: "button", onclick: async () => {
    if (await copyText(url)) return copied(copy);
    input.focus();
    toast("Cópialo a mano: ya está seleccionado", true);
  } }, "Copiar");
  if (auto) copyText(url).then((ok) => ok && copied(copy));  // recién creado: ya va copiado
  return el("div", { class: "fm-linkrow" }, input, copy);
}

function shareSelected() {
  const e = sel.size === 1 ? entry([...sel][0]) : null;
  if (e) shareDialog(join(cur.path, e.name), e);
}

function shareDialog(p, e) {
  if (!shareOn()) return openShares();
  const days = el("input", { type: "number", min: 1, max: MAX_DAYS, step: 1, value: 7, inputmode: "numeric", class: "fm-days" });
  const daysRow = el("label", { class: "fm-days-row" }, "Días", days);
  const opt = (value, title) => el("label", { class: "fm-opt" },
    el("input", { type: "radio", name: "fm-exp", value, checked: value === "temp", onchange: () => {
      daysRow.hidden = value !== "temp";  // los días, solo con «Temporal»
      if (value === "temp") days.focus();
    } }), title);
  const pw = el("input", { type: "text", autocomplete: "off", autocapitalize: "off", autocorrect: "off", spellcheck: "false",
    placeholder: "Sin contraseña", maxlength: 200, class: "mono" });
  const err = el("p", { class: "form-error" });
  const btn = el("button", { class: "btn btn-primary" }, "Crear enlace");
  const form = el("form", { class: "form fm-ask" },
    el("fieldset", { class: "fm-exp" }, el("legend", {}, "Duración"),
      el("div", { class: "fm-opts" }, opt("temp", "Temporal"), opt("perm", "Permanente")), daysRow),
    el("label", {}, "Contraseña (opcional)", pw,
      el("span", { class: "muted small" }, "Se ve al escribirla: tendrás que pasársela a quien le mandes el enlace.")),
    el("p", { class: "muted small" }, e.dir
      ? "Quien tenga el enlace verá lo que hay dentro de la carpeta (sin archivos ocultos ni enlaces simbólicos) y podrá bajarla en .zip."
      : "Quien tenga el enlace podrá ver y descargar este archivo."),
    err, btn);
  form.noValidate = true;  // los días se comprueban abajo (y con «Permanente» no cuentan)
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    err.textContent = "";
    const temp = form.querySelector("input[name=fm-exp]:checked").value === "temp";
    const n = Number(days.value);
    if (temp && !(Number.isInteger(n) && n >= 1 && n <= MAX_DAYS)) {
      err.textContent = `Pon un número de días entero, de 1 a ${MAX_DAYS}.`;
      return days.focus();
    }
    btn.disabled = true;
    try {
      const l = await api("/api/files/shares", { method: "POST",
        body: { path: p, expires: temp ? n * 86400 : null, password: pw.value.trim() || null } });
      await loadShares();
      shareCreated(l, pw.value.trim());
    } catch (ex) {
      err.textContent = ex.message;
      btn.disabled = false;
    }
  };
  sheet(`Compartir ${e.name}`, p, form);
  fit();
}

function shareCreated(l, password = "") {
  sheet(`Enlace de ${l.name}`, `${until(l)}${l.password ? " · con contraseña" : ""}`, linkBox(l.url, true),
    ...(password ? [el("p", { class: "muted small" }, "Contraseña (apúntala: después ya no se puede ver):"), linkBox(password)] : []),
    el("div", { class: "btn-row" }, el("button", { class: "btn btn-sm", type: "button", onclick: openShares }, "Ver todos los enlaces")));
  fit();
}

// La ventana de 🔗: una guía por pasos (cada uno dice si está hecho) y, debajo, los enlaces.
function stepBox(n, title, state, ...body) {
  const mark = { ok: "✓", bad: "✗", skip: "–", todo: String(n) }[state];
  return el("section", { class: `fm-step ${state}` },
    el("header", {}, el("span", { class: "fm-step-n" }, mark), el("b", {}, title)),
    ...body);
}

function cmdBox(text, terminal = false) {
  return el("div", { class: "fm-cmdbox" },
    el("code", { class: "fm-cmd mono" }, text),
    el("div", { class: "btn-row" },
      el("button", { class: "btn btn-sm", type: "button", onclick: async (ev) => {
        const b = ev.currentTarget;
        if (await copyText(text)) copied(b); else toast("No se ha podido copiar: selecciónalo a mano", true);
      } }, "Copiar"),
      terminal && has("terminal") ? el("button", { class: "btn btn-sm", type: "button", onclick: () => {
        sessionStorage.setItem("term-type", text);  // por aquí y no en la URL: un enlace de fuera no puede
        sessionStorage.setItem(REOPEN_KEY, String(Date.now()));  // al volver a Archivos, 🔗 se abre solo y vuelve a comprobar
        closeSheet(true);
        location.hash = "#terminal/type";
      } }, "Abrir en la Terminal") : null));
}

const note = (...t) => el("p", { class: "muted small" }, ...t);

/** Guarda ajustes y vuelve a pintar la guía; un error sale en el paso `step`. */
async function saveShareSettings(body, step) {
  try {
    shares = await api("/api/files/shares/settings", { method: "PUT", body });
    if (cur) bars();
    return true;
  } catch (ex) {
    sharesSheet({ [step]: ex.message });
    return false;
  }
}

/** La cuenta de NPM del panel (la misma que Clientes) en el paso 3: si no hay (o se está cambiando), correo y
 *  contraseña. creds() da lo que hay que mandar con la comprobación para que se guarde. */
function npmAccount(g) {
  const acct = g.npm_account;
  const ask = !acct || npmDraft.other;
  const apiIn = el("input", { value: npmDraft.api || acct?.api || g.npm.api, autocomplete: "off", spellcheck: "false" });
  const email = el("input", { type: "email", autocomplete: "username", value: npmDraft.email || acct?.email || "" });
  const pw = el("input", { type: "password", autocomplete: "current-password" });
  const nodes = ask ? [
    note(acct ? `Otra cuenta de NPM: sustituye a la de ahora en todo el panel${has("clientes") ? " (también en Clientes)" : ""}.`
      : `Tu cuenta de NPM (con la que entras en su web), por si hay que cambiar algo allí. Se comprueba y se guarda en el panel para todos los módulos${has("clientes") ? ": también la usa Clientes" : ""}.`),
    el("label", { class: "fm-field" }, "Correo de NPM", email),
    el("label", { class: "fm-field" }, "Contraseña de NPM", pw),
    el("details", { class: "fm-howto" }, el("summary", {}, "Dirección de NPM"), el("label", { class: "fm-field" }, "API (el puerto de administración)", apiIn)),
  ] : [note(`Si hace falta, lo cambia en NPM con la cuenta del panel: ${acct.email}${has("clientes") ? " (la misma que usa Clientes)" : ""}.`)];
  const swap = acct ? (keep) => el("button", { class: "btn btn-sm", type: "button", onclick: () => {
    npmDraft = { ...npmDraft, ...keep(), other: !npmDraft.other };
    sharesSheet();
  } }, npmDraft.other ? "Usar la de siempre" : "Usar otra cuenta") : null;
  return { nodes, swap, remember: () => { npmDraft = { ...npmDraft, api: apiIn.value.trim(), email: email.value }; },
    creds: () => (ask ? { api: apiIn.value.trim(), email: email.value, password: pw.value } : {}) };
}

/** Lo que el panel haría en NPM para que la dirección llegue aquí, y el botón para hacerlo. */
function npmPlan(c, err) {
  const h = c.host;
  const same = h && h.forward === c.forward;
  const cert = el("select", {},
    ...c.certs.map((x) => el("option", { value: String(x.id) }, `${x.name}${x.expires ? ` · hasta ${x.expires}` : ""}${x.match ? " · vale para este dominio" : ""}`)),
    el("option", { value: "new" }, "Pedir uno nuevo a Let's Encrypt"));
  const pick = h && c.certs.some((x) => x.id === h.cert) ? h.cert : c.certs.find((x) => x.match)?.id;
  cert.value = pick ? String(pick) : "new";
  const what = [];
  if (!h) what.push(`Crear el host ${c.domain} → ${c.forward}, con HTTPS forzado.`);
  else if (same) what.push(`${c.domain} ya reenvía a ${c.forward}: solo se asegura el HTTPS.`);
  else what.push(`${c.domain} ya existe y ahora va a ${h.forward}. Pasará a ${c.forward}: lo que sirve ahora dejará de verse en ese dominio.`);
  if (h?.access_list) what.push("Se le quita la lista de acceso: el enlace lo tiene que poder abrir cualquiera.");
  if (h?.advanced) what.push("Tiene configuración avanzada (Advanced): se deja como está.");
  if (h && !h.enabled) what.push("Está desactivado: se activa.");
  const blocked = h?.others?.length;
  const doIt = el("button", { class: "btn btn-primary btn-sm", type: "button", disabled: !!blocked, onclick: async () => {
    if (h && !same && !confirm(`${c.domain} dejará de ir a ${h.forward} y servirá tus enlaces. ¿Seguro?`)) return;
    doIt.disabled = true;
    doIt.textContent = cert.value === "new" ? "Pidiendo el certificado…" : "Aplicando…";
    try {
      shares = await api("/api/files/shares/npm/apply", { method: "POST",
        body: { domain: c.domain, cert: cert.value === "new" ? "new" : Number(cert.value), replace: h?.id ?? null } });
      npmConn = null;
      if (cur) bars();
      toast(shares.check?.ok ? "Hecho: ya funciona" : "Hecho en NPM, pero aún no llega: mira el paso 3", !shares.check?.ok);
      sharesSheet();
    } catch (ex) {
      if (/sesión de NPM|cuenta de NPM|correo y contraseña/.test(ex.message)) npmConn = null;
      sharesSheet({ 3: ex.message });
    }
  } }, h ? "Cambiarlo en NPM" : "Crearlo en NPM");
  return el("div", { class: "fm-npm" },
    note(`En Nginx Proxy Manager (${c.account?.email || "tu cuenta"}) el panel haría esto para que llegue:`),
    el("ul", { class: "small" }, ...what.map((t) => el("li", {}, t))),
    blocked ? el("p", { class: "form-error" }, `Ese host también lleva ${h.others.join(", ")}: cambiarlo los rompería. Usa otra dirección o sepáralo a mano en NPM.`) : null,
    el("label", { class: "fm-field" }, "Certificado", cert),
    note("«Pedir uno nuevo» necesita que el dominio ya apunte a tu IP pública y que el puerto 80 llegue a NPM."),
    err,
    el("div", { class: "btn-row" }, doIt,
      el("button", { class: "btn btn-sm", type: "button", onclick: () => { npmConn = null; sharesSheet(); } }, "Ahora no")));
}

function sharesSheet(errors = {}) {
  if (!shares?.settings) {  // sin datos no se enseña nada que se pueda guardar encima de lo que hay
    return sheet("Compartir", "Enlaces públicos a archivos y carpetas", el("p", { class: "form-error" },
      `No se ha podido cargar: ${sharesError || "error desconocido"}`),
    el("div", { class: "btn-row" }, el("button", { class: "btn btn-sm", type: "button", onclick: async () => {
      await loadShares(true);
      sharesSheet();
    } }, "Reintentar"))), fit(true);
  }
  const s = shares.settings;
  const st = shares.status || {};
  const g = shares.guide || {};
  const chk = shares.check;
  const same = !!chk && chk.url === s.url && chk.listen === s.listen;
  const checked = same && chk.ok;

  // 1 · encender y dónde escucha
  const on = el("input", { type: "checkbox", role: "switch", checked: s.enabled });
  const listen = el("input", { value: s.listen || g.suggest_listen || "", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
  const err1 = el("p", { class: "form-error", role: "alert" }, errors[1] || "");
  const save1 = el("button", { class: "btn btn-primary btn-sm", type: "button", onclick: async () => {
    save1.disabled = true;
    save1.textContent = "Guardando…";
    if (await saveShareSettings({ enabled: on.checked, listen: listen.value.trim() }, 1)) sharesSheet();
  } }, "Guardar");
  const st1 = st.error ? "bad" : st.running ? "ok" : "todo";
  const proxy = g.proxies?.[0];
  const step1 = stepBox(1, "Encender y elegir dónde escucha", st1,
    note("El panel sirve los enlaces en un puerto aparte que solo sabe enseñar lo que compartas: nada más del panel (ni login, ni terminal, ni el resto de archivos)."),
    el("div", { class: "switch-row" }, el("b", {}, "Enlaces públicos"), el("span", { class: "switch" }, on, el("span", {}))),
    el("label", { class: "fm-field" }, "Escuchar en (IP:puerto)", listen),
    note(proxy
      ? `Recomendado: ${g.suggest_listen}, la red de Docker de tu proxy (${proxy.name}). Así ni tu red local lo ve: solo el proxy.`
      : "Por ejemplo 0.0.0.0:9301 (todas las IPs del servidor) o la IP concreta que alcance tu proxy. No lo abras en el router: lo publica tu proxy."),
    st.error ? el("p", { class: "form-error" }, st.error)
      : st.running ? note(el("span", { class: "fm-dot on" }), ` Escuchando en ${st.listen}`)
        : note(el("span", { class: "fm-dot" }), " Apagado"),
    err1, el("div", { class: "btn-row" }, save1));

  // 2 · cortafuegos: el panel lo comprueba desde dentro del contenedor del proxy
  const reach = g.reach;
  const names = (g.proxies || []).map((p) => p.name).join(", ");
  const recheck = el("button", { class: "btn btn-sm", type: "button", onclick: async () => {
    recheck.disabled = true;
    recheck.textContent = "Comprobando…";
    await loadShares(true);
    sharesSheet();
  } }, "Comprobar otra vez");
  let step2;
  if (!s.listen || !st.running) {
    step2 = stepBox(2, "Dejar pasar a tu proxy por el cortafuegos", "todo",
      note("Primero el paso 1: con los enlaces apagados no hay nada que comprobar."));
  } else if (reach?.ok) {
    step2 = stepBox(2, "Dejar pasar a tu proxy por el cortafuegos", "ok",
      note(`Comprobado: tu proxy (${names}) ya llega a ${reach.target}.`));
  } else if (g.firewall || reach?.ok === false) {
    step2 = stepBox(2, "Dejar pasar a tu proxy por el cortafuegos", reach?.ok === false ? "bad" : "todo",
      reach?.ok === false
        ? el("p", { class: "form-error" }, `✗ Tu proxy (${names}) aún no llega a ${reach.target}.`)
        : note("No he podido comprobar si tu proxy llega (no tiene curl ni wget dentro): el paso 3 lo dirá."),
      g.firewall ? note(`Este servidor tiene ufw activo y tu proxy va en Docker (${g.firewall.proxies.map((p) => `${p.name}, ${p.ip}`).join("; ")}). Esta regla abre el puerto ${g.firewall.port} solo a ese contenedor:`)
        : note("Algo corta el paso entre tu proxy y este puerto: revisa el cortafuegos del servidor."),
      g.firewall ? cmdBox(g.firewall.command, true) : null,
      g.firewall ? note("Pulsa «Abrir en la Terminal» y luego Intro (te pedirá la contraseña de sudo). El panel no puede hacerlo él: no tiene root, y mejor así. Al volver a Archivos esta ventana se abre sola y lo vuelve a comprobar.") : null,
      el("div", { class: "btn-row" }, recheck));
  } else {
    step2 = stepBox(2, "Dejar pasar a tu proxy por el cortafuegos", "skip",
      note(g.ufw ? "ufw está activo pero no veo tu proxy en Docker: si va en otra máquina, deja pasar su IP a este puerto."
        : "No hace falta: este servidor no tiene ufw activo."));
  }

  // 3 · la dirección pública: se comprueba de verdad; si no llega y el proxy es NPM, el panel enseña qué cambiaría allí
  const fwd = g.forward || "http://<IP>:<puerto>";
  const manual = [
    note("En tu proxy inverso crea un sitio para tu dirección (p. ej. archivos.tudominio.com) que reenvíe a:"),
    cmdBox(fwd),
    el("details", { class: "fm-howto" }, el("summary", {}, "Nginx Proxy Manager"),
      el("ol", { class: "small" },
        el("li", {}, "Hosts → Proxy Hosts → Add Proxy Host."),
        el("li", {}, "Domain Names: tu dominio. Scheme: http. Forward Hostname/IP y Port: los de arriba."),
        el("li", {}, "Pestaña SSL: Request a new SSL Certificate, Force SSL y HTTP/2. Guardar."),
        el("li", {}, "Sin Access List: el enlace lo tiene que poder abrir cualquiera."))),
    el("details", { class: "fm-howto" }, el("summary", {}, "Caddy"),
      cmdBox(`archivos.tudominio.com {\n  reverse_proxy ${fwd.replace(/^http:\/\//, "")}\n}`)),
    note("El dominio tiene que apuntar (DNS) a tu IP pública y el router llevar el 443 a tu proxy, como cualquier web que ya publiques.")];
  if (npmConn && npmConn.listen !== s.listen) npmConn = null;  // otro «Escuchar en»: otro reenvío, a mirar otra vez
  const viaNpm = !!g.npm && !!st.running;
  const addr = el("input", { value: npmDraft.url ?? s.url.replace(/^https:\/\//, ""), placeholder: "archivos.tudominio.com",
    autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
  const acct = viaNpm && !npmConn && !checked ? npmAccount(g) : null;
  const err3 = el("p", { class: "form-error", role: "alert" }, errors[3] || "");
  const test = el("button", { class: "btn btn-primary btn-sm", type: "button", onclick: async () => {
    test.disabled = true;  // hasta que se vuelva a pintar: una comprobación cada vez
    test.textContent = "Comprobando…";
    const typed = addr.value.trim().replace(/\/+$/, "");
    const url = !typed || /^https?:\/\//i.test(typed) ? typed : `https://${typed}`;
    npmDraft = { ...npmDraft, url: typed };  // si falla, sigue escrito
    acct?.remember();
    npmConn = null;
    if (url !== s.url && !await saveShareSettings({ url }, 3)) return;
    try {
      shares = await api("/api/files/shares/check", { method: "POST" });
      if (cur) bars();
      if (!shares.check?.ok && viaNpm) {  // no llega: lo que haría el panel en NPM para que llegue
        const plan = await api("/api/files/shares/npm/connect", { method: "POST", body: { domain: url, ...(acct?.creds() || {}) } });
        npmConn = { listen: s.listen, ...plan };
        npmDraft = { ...npmDraft, other: false };
        if (shares.guide) shares.guide.npm_account = plan.account;
        if (plan.warnings?.length) toast(`Cuenta guardada en el panel, pero no en otro módulo: ${plan.warnings.join("; ")}`, true);
      } else {
        toast(shares.check?.ok ? "Funciona" : "No llega: mira el paso 3", !shares.check?.ok);
      }
      sharesSheet();
    } catch (ex) {
      sharesSheet({ 3: ex.message });
    }
  } }, checked ? "Comprobar otra vez" : "Comprobar");
  const result = same
    ? el("p", { class: chk.ok ? "muted small" : "form-error" }, `${chk.ok ? "✓" : "✗"} ${chk.detail} · ${when(chk.at)}`)
    : note(viaNpm
      ? `El panel abre tu dirección como lo haría cualquiera. Si no llega, como tu proxy es Nginx Proxy Manager (${g.npm.name}), te enseña qué cambiaría allí y lo hace por ti.`
      : "El panel abre tu dirección como lo haría cualquiera y comprueba que llega aquí (DNS, certificado, proxy y cortafuegos).");
  const step3 = stepBox(3, "Tu dirección pública, con HTTPS", checked ? "ok" : same ? "bad" : "todo",
    g.npm && !st.running ? note("Primero el paso 1: después el panel podrá hacerlo él en Nginx Proxy Manager.") : null,
    !viaNpm && !checked ? manual : null,
    el("label", { class: "fm-field" }, "Dirección pública (el dominio, con HTTPS)", addr),
    result,
    acct ? acct.nodes : null,
    npmConn ? null : err3,
    el("div", { class: "btn-row" }, test, acct?.swap?.(() => ({ url: addr.value.trim() }))),
    npmConn ? npmPlan(npmConn, err3) : null,
    viaNpm || checked ? el("details", { class: "fm-howto" }, el("summary", {}, "Hacerlo a mano u otro proxy"), ...manual) : null);

  // 4 · compartir
  const step4 = stepBox(4, "Compartir", checked ? "ok" : "todo",
    note(checked
      ? "Listo. Selecciona un archivo o una carpeta y pulsa «Compartir» (o clic derecho → Compartir…): permanente o con caducidad, con contraseña si quieres."
      : "Cuando el paso 3 salga bien: selecciona un archivo o una carpeta y pulsa «Compartir»."));

  // los enlaces
  const links = shares?.links || [];
  const list = links.length ? el("ul", { class: "fm-shares" }, ...links.map((l) => el("li", { class: l.expired ? "off" : null },
    el("div", { class: "fm-share-main" },
      el("b", { class: "ellipsis" }, `${l.dir ? "📁" : "📄"} ${l.name}`),
      el("a", { class: "fm-share-url mono small", href: l.url, target: "_blank", rel: "noopener noreferrer" }, l.url),
      el("span", { class: "muted small ellipsis" }, l.path),
      el("span", { class: "muted small" }, [until(l), l.password ? "🔒 contraseña" : "", `${l.hits} ${l.hits === 1 ? "descarga" : "descargas"}`].filter(Boolean).join(" · "))),
    el("div", { class: "fm-share-btns" },
      l.expired ? null : el("button", { class: "btn btn-sm", type: "button", onclick: async (ev) => {
        const b = ev.currentTarget;  // después del await ya no está
        if (await copyText(l.url)) copied(b); else shareCreated(l);
      } }, "Copiar"),
      el("button", { class: "btn btn-sm fm-danger", type: "button", onclick: async () => {
        if (!confirm(`¿Quitar el enlace de «${l.name}»? Dejará de funcionar para quien lo tenga.`)) return;
        try {
          await api(`/api/files/shares/${encodeURIComponent(l.token)}`, { method: "DELETE" });
        } catch (ex) {
          return toast(ex.message, true);
        }
        await loadShares(true);
        sharesSheet();
      } }, "Quitar")))))
    : note("Aún no hay enlaces.");
  sheet("Compartir", "Enlaces públicos a archivos y carpetas, paso a paso",
    el("div", { class: "fm-steps" }, step1, step2, step3, step4),
    el("h3", { class: "fm-sub" }, "Enlaces"), list);
  fit(true);
}

// --- menú (clic derecho) -----------------------------------------------------------------------------------
let menuEl = null;
function closeMenu() {
  menuEl?.remove();
  menuEl = null;
}

/** entries: { label, fn, key?, danger? }, "-" para una raya, o algo falso para lo que no toca. */
function menu(x, y, entries) {
  closeMenu();
  const list = [];
  for (const e of entries) if (e && !(e === "-" && (!list.length || list.at(-1) === "-"))) list.push(e);
  if (list.at(-1) === "-") list.pop();
  menuEl = el("div", { class: "fm-menu", role: "menu" }, ...list.map((e) => (e === "-" ? el("hr") :
    el("button", { type: "button", role: "menuitem", class: e.danger ? "fm-danger" : null, onclick: () => { closeMenu(); e.fn(); } },
      el("span", {}, e.label), e.key ? el("kbd", {}, e.key) : null))));
  document.body.append(menuEl);
  const r = menuEl.getBoundingClientRect();  // que no se salga de la pantalla
  menuEl.style.left = `${Math.max(8, Math.min(x, innerWidth - r.width - 8))}px`;
  menuEl.style.top = `${y + r.height > innerHeight - 8 ? Math.max(8, y - r.height) : y}px`;
  menuEl.querySelector("button")?.focus({ preventScroll: true });
}

function itemMenu(x, y) {
  const n = sel.size, one = n === 1 ? entry([...sel][0]) : null;
  menu(x, y, [
    one && { label: "Abrir", fn: () => activate(one.name), key: "Intro" },
    "-",
    { label: "Copiar", fn: () => toClip("copy"), key: "Ctrl+C" },
    { label: "Cortar", fn: () => toClip("cut"), key: "Ctrl+X" },
    clip && !busy && { label: "Pegar aquí", fn: paste, key: "Ctrl+V" },
    { label: n === 1 ? "Copiar ruta" : `Copiar ${n} rutas`, fn: () => copyPaths(selected()), key: "Alt+Mayús+C" },
    "-",
    one && { label: "Renombrar", fn: rename, key: "F2" },
    { label: "Descargar", fn: download },
    one && shareOn() && { label: "Compartir…", fn: shareSelected },
    "-",
    { label: "Borrar", fn: remove, key: "Supr", danger: true },
  ]);
}

function folderMenu(x, y) {
  menu(x, y, [
    { label: "Nueva carpeta", fn: newDir },
    { label: "Nuevo archivo de texto", fn: newFile },
    { label: "Subir archivos", fn: () => $("fm-upload").click() },
    clip && !busy && { label: "Pegar aquí", fn: paste, key: "Ctrl+V" },
    "-",
    { label: "Copiar la ruta de esta carpeta", fn: () => copyPaths([cur.path]), key: "Alt+Mayús+C" },
    items.length > 0 && { label: "Seleccionar todo", fn: selectAll, key: "Ctrl+A" },
  ]);
}

/** El menú desde el teclado: junto a la fila seleccionada o, sin selección, arriba de la lista. */
function keyMenu() {
  const li = anchor != null && sel.has(anchor) && $("fm-list").querySelector(`[data-name="${CSS.escape(anchor)}"]`);
  const r = (li || $("fm-wrap")).getBoundingClientRect();
  sel.size ? itemMenu(r.left + 48, li ? r.bottom : r.top + 8) : folderMenu(r.left + 48, r.top + 8);
}

function menuKey(ev) {
  if (ev.key === "Escape") { ev.preventDefault(); closeMenu(); return; }
  if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;  // Intro y Tab, lo suyo
  ev.preventDefault();
  const bs = [...menuEl.querySelectorAll("button")];
  const i = bs.indexOf(document.activeElement);
  bs[(i + (ev.key === "ArrowDown" ? 1 : -1) + bs.length) % bs.length]?.focus();
}

// --- subir -------------------------------------------------------------------------------------------------
function put(dir, file, onprogress) {
  return new Promise((ok, bad) => {
    const x = new XMLHttpRequest();
    x.open("PUT", `/api/files/upload?path=${encodeURIComponent(dir)}&name=${encodeURIComponent(file.name)}`);
    x.upload.onprogress = (ev) => ev.lengthComputable && onprogress(ev.loaded / ev.total);
    x.onload = () => {
      let d = {};
      try { d = JSON.parse(x.responseText); } catch { /* vacío */ }
      x.status < 300 ? ok(d) : bad(new Error(d.detail || `error ${x.status}`));
    };
    x.onerror = () => bad(new Error("se cortó la conexión"));
    x.send(file);
  });
}

async function upload(files) {
  files = [...files].filter((f) => f.size || f.type);  // las carpetas arrastradas llegan como archivos vacíos sin tipo
  if (!files.length || busy) return;
  busy = true;
  bars();
  const dir = cur.path, total = files.reduce((a, f) => a + f.size, 0) || 1;
  let done = 0, ok = 0;
  for (const [i, f] of files.entries()) {
    try {
      await put(dir, f, (r) => progress(`Subiendo ${f.name} (${i + 1}/${files.length})`, ((done + f.size * r) / total) * 100));
      ok++;
    } catch (e) {
      toast(`${f.name}: ${e.message}`, true);
    }
    done += f.size;
  }
  busy = false;
  progress(null);
  if (ok) toast(`${plural(ok, "archivo subido", "archivos subidos")}`);
  if (cur.path === dir) open(dir, true);
  bars();
}

// --- eventos -----------------------------------------------------------------------------------------------
function wireList() {
  const list = $("fm-list");
  let press = null, pressed = false, byMouse = false;
  const nameOf = (ev) => ev.target.closest(".fm-row")?.dataset.name;

  list.addEventListener("click", (ev) => {
    const name = nameOf(ev);
    if (name == null) return;
    if (pressed) { pressed = false; return; }  // acaba de seleccionarse con una pulsación larga
    byMouse = mouse(ev);
    if (ev.target.closest(".fm-check")) return select(name, "toggle");
    if (byMouse) {
      if (ev.shiftKey) return select(name, "range");
      if (ev.ctrlKey || ev.metaKey) return select(name, "toggle");
      return select(name, "only");
    }
    if (sel.size) return select(name, "toggle");
    activate(name);
  });
  list.addEventListener("dblclick", (ev) => {
    const name = nameOf(ev);
    if (name != null && byMouse && !ev.target.closest(".fm-check")) activate(name);  // con el dedo ya abre el clic
  });
  // pulsación larga = seleccionar (en el móvil)
  list.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType === "mouse") return;
    const name = nameOf(ev);
    if (name == null) return;
    pressed = false;
    press = setTimeout(() => {
      pressed = true;
      navigator.vibrate?.(15);
      select(name, sel.has(name) ? "toggle" : sel.size ? "toggle" : "only");
    }, 450);
  });
  for (const t of ["pointerup", "pointercancel", "pointermove"]) {
    list.addEventListener(t, (ev) => { if (t !== "pointermove" || Math.abs(ev.movementY) > 4) clearTimeout(press); });
  }
  const wrap = $("fm-wrap");
  wrap.addEventListener("contextmenu", (ev) => {
    const name = nameOf(ev);
    if (!mouse(ev)) { if (name != null) ev.preventDefault(); return; }  // con el dedo, mantener pulsado selecciona
    ev.preventDefault();
    if (name == null) {  // en el hueco: lo de la carpeta
      sel.clear();
      select(null, "none");
      return folderMenu(ev.clientX, ev.clientY);
    }
    if (!sel.has(name)) select(name, "only");  // sobre algo seleccionado: para toda la selección
    itemMenu(ev.clientX, ev.clientY);
  });
  wrap.addEventListener("scroll", closeMenu, { passive: true });
  // clic en el hueco: quitar la selección
  wrap.addEventListener("click", (ev) => {
    if (ev.target.id === "fm-wrap" || ev.target.id === "fm-list") { sel.clear(); select(null, "none"); }
  });
}

function wireDrop() {
  const view = $("view-files"), drop = $("fm-drop");
  let depth = 0;
  const isFiles = (ev) => [...(ev.dataTransfer?.types || [])].includes("Files");
  view.addEventListener("dragenter", (ev) => { if (!isFiles(ev)) return; ev.preventDefault(); depth++; drop.hidden = false; });
  view.addEventListener("dragover", (ev) => { if (isFiles(ev)) ev.preventDefault(); });
  view.addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; drop.hidden = true; } });
  view.addEventListener("drop", (ev) => {
    if (!isFiles(ev)) return;
    ev.preventDefault();
    depth = 0;
    drop.hidden = true;
    upload(ev.dataTransfer.files);
  });
}

function onKey(ev) {
  if ($("view-files").hidden) return;
  if (menuEl) return menuKey(ev);
  if (!$("fm-sheet").hidden) { if (ev.key === "Escape") closeSheet(); return; }
  const t = ev.target instanceof Element ? ev.target : document.body;
  const typing = t.matches("input, textarea, select");
  const mod = ev.ctrlKey || ev.metaKey;
  if (typing) { if (ev.key === "Escape") t.blur(); return; }
  if (ev.key === "Enter" && t.closest("button, a")) return;  // que haga lo suyo el botón
  const k = ev.key.toLowerCase();
  if (ev.altKey && ev.shiftKey && ev.code === "KeyC") { ev.preventDefault(); copyPaths(sel.size ? selected() : [cur.path]); }
  else if (ev.key === "ContextMenu" || (ev.shiftKey && ev.key === "F10")) { ev.preventDefault(); keyMenu(); }
  else if (mod && k === "a") { ev.preventDefault(); selectAll(); }
  else if (mod && k === "c") toClip("copy");
  else if (mod && k === "x") toClip("cut");
  else if (mod && k === "v") paste();
  else if (ev.key === "Delete") remove();
  else if (ev.key === "F2") rename();
  else if (ev.key === "Enter" && sel.size === 1) activate([...sel][0]);
  else if (ev.key === "Backspace" && cur?.parent) go(cur.parent);
  else if (ev.key === "Escape") { sel.clear(); select(null, "none"); }
  else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
    ev.preventDefault();
    const names = items.map((e) => e.name);
    const i = names.indexOf(anchor);
    const n = names[Math.max(0, Math.min(names.length - 1, i < 0 ? 0 : i + (ev.key === "ArrowDown" ? 1 : -1)))];
    if (n == null) return;
    select(n, ev.shiftKey ? "toggle" : "only");
    $("fm-list").querySelector(`[data-name="${CSS.escape(n)}"]`)?.scrollIntoView({ block: "nearest" });
  }
}

export function init() {
  wireList();
  wireDrop();
  $("fm-show-hidden").checked = showHidden;
  $("fm-show-hidden").onchange = (ev) => { showHidden = ev.target.checked; store(HIDDEN_KEY, showHidden); render(); };
  $("fm-filter").oninput = () => cur && render();
  $("fm-root").onchange = (ev) => go(ev.target.value);
  $("fm-up").onclick = () => cur?.parent && go(cur.parent);
  $("fm-new").onclick = () => cur && newItem();
  $("fm-shares").onclick = openShares;
  $("fm-upload-btn").onclick = () => $("fm-upload").click();
  $("fm-upload").onchange = (ev) => { upload(ev.target.files); ev.target.value = ""; };
  $("fm-sel-clear").onclick = () => { sel.clear(); select(null, "none"); };
  $("fm-clip-clear").onclick = () => { clip = null; store(CLIP_KEY, null); render(); };
  $("fm-paste").onclick = paste;
  const acts = { copy: () => toClip("copy"), cut: () => toClip("cut"), path: () => copyPaths(selected()), rename, download,
    share: shareSelected, delete: remove };
  for (const b of $("fm-selbar").querySelectorAll("[data-act]")) b.onclick = acts[b.dataset.act];
  $("fm-sh-close").onclick = () => closeSheet();
  $("fm-sheet").addEventListener("click", (ev) => { if (ev.target.id === "fm-sheet") closeSheet(); });
  document.addEventListener("keydown", onKey);
  // el menú se cierra al tocar fuera, al cambiar el tamaño o al irse a otra ventana
  document.addEventListener("pointerdown", (ev) => { if (menuEl && !menuEl.contains(ev.target)) closeMenu(); }, true);
  window.addEventListener("resize", closeMenu);
  window.addEventListener("blur", closeMenu);
  loadShares();
}

export function show(args = []) {
  const since = Date.now() - Number(sessionStorage.getItem(REOPEN_KEY) || 0);
  sessionStorage.removeItem(REOPEN_KEY);
  if (since < 15 * 60e3) openShares();  // vuelta de la Terminal tras pegar la regla: no días después
  const path = args[0] ? decodeURIComponent(args.join("/")) : null;
  if (path && path === cur?.path) return;  // volver a la pestaña: tal cual estaba
  open(path || cur?.path);
}

export function hide() {
  closeMenu();
  closeSheet(true);
}
