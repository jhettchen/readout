/* Readout — frontend.
 *
 * Talks to the Python sidecar over loopback HTTP. Requests go through the
 * Tauri HTTP plugin rather than the WebView's own fetch: WKWebView's App
 * Transport Security refuses plain HTTP even to 127.0.0.1, and the plugin's
 * permission is scoped to loopback, so page code cannot reach anything else.
 *
 * Phase 3 covers loading and rendering. The player bar is built here but
 * its audio arrives in phase 4; every sentence is already wrapped in a span
 * carrying its index, which is the handle the highlight will use.
 */

const T = window.__TAURI__;
const { invoke } = T.core;
const http = T.http;

const $ = (id) => document.getElementById(id);

const el = {
  scroll: $("scroll"),
  start: $("start"),
  article: $("article"),
  docTitle: $("doc-title"),
  paste: $("paste"),
  pasteHint: $("paste-hint"),
  url: $("url"),
  btnRead: $("btn-read"),
  btnFetch: $("btn-fetch"),
  btnOpen: $("btn-open"),
  btnClip: $("btn-clip"),
  btnNew: $("btn-new"),
  btnTheme: $("btn-theme"),
  player: $("player"),
  status: $("status"),
  drop: $("drop"),
  engine: $("engine"),
  voice: $("voice"),
  speed: $("speed"),
  now: $("now"),
};

/** Current document, as the sidecar structured it. */
let article = null;
let sidecar = null;
let settings = { engine: "kokoro", voices: {}, speed: 1.0 };

/* ---- sidecar ---------------------------------------------------------- */

async function api(path, { method = "GET", body, raw = false } = {}) {
  const res = await http.fetch(`http://127.0.0.1:${sidecar.port}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${sidecar.token}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  if (!res.ok) {
    // The sidecar reports its own failures as {"error": "..."}; prefer that
    // wording over a bare status code, since it is written for a person.
    let message = `Request failed (${res.status})`;
    try {
      const j = await res.json();
      if (j && j.error) message = j.error;
    } catch { /* not JSON; keep the status line */ }
    throw new Error(message);
  }
  return raw ? res : res.json();
}

/* ---- status ----------------------------------------------------------- */

let statusTimer = null;
function say(message, { error = false, sticky = false } = {}) {
  clearTimeout(statusTimer);
  el.status.textContent = message;
  el.status.classList.toggle("error", error);
  el.status.classList.add("show");
  if (!sticky) {
    statusTimer = setTimeout(() => el.status.classList.remove("show"), error ? 6000 : 2600);
  }
}
function hideStatus() {
  clearTimeout(statusTimer);
  el.status.classList.remove("show");
}

/* ---- theme ------------------------------------------------------------ */

const SUN = "M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10zM12 1v2M12 21v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M1 12h2M21 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4";
const MOON = "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z";

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $("icon-theme").innerHTML = `<path d="${theme === "dark" ? SUN : MOON}" />`;
  el.btnTheme.title = theme === "dark" ? "Switch to light" : "Switch to dark";

  // The frameless title bar is painted by the window, not by CSS, so it has
  // to be told the colour separately or it stays dark in light mode.
  const hex = getComputedStyle(document.documentElement)
    .getPropertyValue("--bg").trim();
  const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
  if (m) {
    invoke("set_window_background", {
      r: parseInt(m[1], 16), g: parseInt(m[2], 16), b: parseInt(m[3], 16),
    }).catch(() => { /* cosmetic only */ });
  }
}

function initTheme() {
  const saved = localStorage.getItem("readout.theme");
  const system = matchMedia("(prefers-color-scheme: dark)");
  applyTheme(saved || (system.matches ? "dark" : "light"));
  // Follow the system until the user picks a side themselves.
  system.addEventListener("change", (e) => {
    if (!localStorage.getItem("readout.theme")) applyTheme(e.matches ? "dark" : "light");
  });
  el.btnTheme.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    localStorage.setItem("readout.theme", next);
    applyTheme(next);
  });
}

/* ---- rendering -------------------------------------------------------- */

const TAG = { heading: "h2", paragraph: "p", quote: "blockquote", list_item: "li" };

/** Wrap each sentence in a span carrying its index, keeping the text between
 *  spans intact so spacing and punctuation survive. */
function renderBlock(block) {
  const tag = block.kind === "heading"
    ? `h${Math.min(Math.max(block.level || 2, 1), 3)}`
    : TAG[block.kind] || "p";
  const node = document.createElement(tag);

  let cursor = 0;
  for (const span of block.spans) {
    if (span.start > cursor) {
      node.append(document.createTextNode(block.text.slice(cursor, span.start)));
    }
    const s = document.createElement("span");
    s.className = "s";
    s.dataset.i = span.index;
    s.textContent = block.text.slice(span.start, span.end);
    node.append(s);
    cursor = span.end;
  }
  if (cursor < block.text.length) {
    node.append(document.createTextNode(block.text.slice(cursor)));
  }
  return node;
}

function render(doc) {
  article = doc;
  el.article.replaceChildren();

  const head = document.createElement("div");
  head.className = "doc-head";
  const words = doc.word_count.toLocaleString();
  const mins = Math.max(1, Math.round(doc.word_count / 200));
  head.textContent = `${doc.kind} · ${words} words · about ${mins} min`;
  el.article.append(head);

  // Consecutive list items share one <ul>, so they read as a list.
  let list = null;
  for (const block of doc.blocks) {
    const node = renderBlock(block);
    if (block.kind === "list_item") {
      if (!list) { list = document.createElement("ul"); el.article.append(list); }
      list.append(node);
    } else {
      list = null;
      el.article.append(node);
    }
  }

  el.docTitle.textContent = doc.title;
  el.start.style.display = "none";
  el.article.classList.add("visible");
  el.player.classList.add("visible");
  el.scroll.classList.add("has-player");
  el.btnNew.hidden = false;
  el.scroll.scrollTop = 0;
  el.now.textContent = `${doc.sentence_count} sentences`;
  updateTransport();
}

function showStart() {
  article = null;
  el.article.classList.remove("visible");
  el.player.classList.remove("visible");
  el.scroll.classList.remove("has-player");
  el.start.style.display = "";
  el.btnNew.hidden = true;
  el.docTitle.textContent = "";
  hideStatus();
}

/* ---- loading ---------------------------------------------------------- */

let loading = false;

async function load(source, label) {
  if (loading) return;
  loading = true;
  const buttons = [el.btnRead, el.btnFetch, el.btnOpen, el.btnClip];
  buttons.forEach((b) => (b.disabled = true));
  say(label, { sticky: true });
  try {
    render(await api("/document", { method: "POST", body: source }));
    hideStatus();
  } catch (e) {
    say(String(e.message || e), { error: true });
  } finally {
    loading = false;
    buttons.forEach((b) => (b.disabled = false));
    syncInputs();
  }
}

const loadText = () => load({ text: el.paste.value }, "Preparing…");
const loadUrl = () => load({ url: el.url.value.trim() }, "Fetching the article…");
const loadPath = (path) => load({ path }, "Reading the document…");

/* ---- inputs ----------------------------------------------------------- */

function syncInputs() {
  const text = el.paste.value.trim();
  el.btnRead.disabled = loading || text.length === 0;
  el.btnFetch.disabled = loading || el.url.value.trim().length === 0;
  const words = text ? text.split(/\s+/).length : 0;
  el.pasteHint.textContent = words ? `${words.toLocaleString()} words` : "";
}

async function openFile() {
  const path = await T.dialog.open({
    multiple: false,
    filters: [{
      name: "Documents",
      extensions: ["pdf", "epub", "docx", "html", "htm", "md", "markdown", "txt", "text", "rtf"],
    }],
  });
  if (path) loadPath(typeof path === "string" ? path : path.path);
}

async function readClipboard() {
  try {
    const text = await T.clipboardManager.readText();
    if (!text || !text.trim()) return say("The clipboard is empty.");
    el.paste.value = text;
    syncInputs();
    el.paste.focus();
  } catch (e) {
    say(`Could not read the clipboard: ${e}`, { error: true });
  }
}

/* ---- player (chrome only until phase 4) ------------------------------- */

function updateTransport() {
  const ready = Boolean(article);
  for (const id of ["play", "btn-back", "btn-fwd"]) $(id).disabled = !ready;
}

async function loadEngines() {
  const info = await api("/engines");
  settings.speed = 1.0;

  el.engine.replaceChildren();
  for (const e of info.engines) {
    el.engine.append(new Option(e.label, e.id));
  }
  el.speed.replaceChildren();
  for (const s of info.speeds) {
    el.speed.append(new Option(`${s}×`, String(s)));
  }
  el.speed.value = "1";

  try {
    const saved = await api("/config");
    if (saved.engine) settings.engine = saved.engine;
    if (saved.voices) settings.voices = saved.voices;
    if (saved.speed) { settings.speed = saved.speed; el.speed.value = String(saved.speed); }
  } catch { /* defaults are fine */ }

  el.engine.value = settings.engine;
  await loadVoices();
}

async function loadVoices() {
  const engine = el.engine.value;
  el.voice.replaceChildren(new Option("Loading…", ""));
  el.voice.disabled = true;
  try {
    const { voices } = await api(`/voices?engine=${encodeURIComponent(engine)}`);
    el.voice.replaceChildren();
    for (const v of voices) el.voice.append(new Option(v, v));
    // Each engine remembers its own voice; they share no naming at all.
    const want = settings.voices[engine];
    if (want && voices.includes(want)) el.voice.value = want;
    el.voice.disabled = false;
  } catch (e) {
    el.voice.replaceChildren(new Option("unavailable", ""));
    say(`Could not list voices: ${e.message || e}`, { error: true });
  }
}

async function saveSettings() {
  settings.engine = el.engine.value;
  settings.voices[el.engine.value] = el.voice.value;
  settings.speed = parseFloat(el.speed.value);
  try {
    await api("/config", { method: "POST", body: settings });
  } catch { /* a failed save is not worth interrupting reading for */ }
}

/* ---- drag and drop ---------------------------------------------------- */

function initDragDrop() {
  const w = T.webview.getCurrentWebview();
  w.onDragDropEvent(({ payload }) => {
    if (payload.type === "over") el.drop.classList.add("visible");
    else if (payload.type === "leave") el.drop.classList.remove("visible");
    else if (payload.type === "drop") {
      el.drop.classList.remove("visible");
      const path = payload.paths && payload.paths[0];
      if (path) loadPath(path);
    }
  });
}

/* ---- boot ------------------------------------------------------------- */

function initEvents() {
  el.paste.addEventListener("input", syncInputs);
  el.url.addEventListener("input", syncInputs);
  el.btnRead.addEventListener("click", loadText);
  el.btnFetch.addEventListener("click", loadUrl);
  el.btnOpen.addEventListener("click", openFile);
  el.btnClip.addEventListener("click", readClipboard);
  el.btnNew.addEventListener("click", showStart);

  el.url.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && el.url.value.trim()) loadUrl();
  });
  el.paste.addEventListener("keydown", (e) => {
    // ⌘↩ reads without reaching for the button.
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && el.paste.value.trim()) loadText();
  });

  el.engine.addEventListener("change", async () => { await loadVoices(); saveSettings(); });
  el.voice.addEventListener("change", saveSettings);
  el.speed.addEventListener("change", saveSettings);

  // The global hotkey summons the window; read whatever is on the clipboard,
  // which is what it was always for.
  T.event.listen("readout://hotkey", async () => {
    if (!article) { showStart(); await readClipboard(); }
  });
}

async function boot() {
  initTheme();
  initEvents();
  try {
    sidecar = await invoke("sidecar_info");
    await loadEngines();
    initDragDrop();
    const hk = await invoke("hotkey_status");
    if (!hk.registered) {
      say(`Another app is holding ${hk.accelerator}, so the hotkey is off.`,
          { error: true });
    }
  } catch (e) {
    say(`Could not reach the speech backend: ${e.message || e}`,
        { error: true, sticky: true });
  }
  syncInputs();
}

boot();
