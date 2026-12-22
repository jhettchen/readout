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

import { PageView } from "./pages.js";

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
  scheme: $("scheme"),
  player: $("player"),
  status: $("status"),
  drop: $("drop"),
  engine: $("engine"),
  voice: $("voice"),
  speed: $("speed"),
  now: $("now"),
  pagebar: $("pagebar"),
  pageNumber: $("page-number"),
  follow: $("follow"),
};

/** Current document, as the sidecar structured it. */
let article = null;
/** Its sentences in reading order; spans[i].index === i. */
let spans = [];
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

/* ---- colour schemes --------------------------------------------------- */

/* Order is deliberate: the two one-bit schemes first, then the ones that are
   comfortable to read for an hour, then the ones that are a mood. */
const SCHEMES = [
  ["bw", "Black & white"],
  ["reverse", "Reverse"],
  ["platinum", "Platinum"],
  ["sepia", "Sepia"],
  ["forest", "Forest"],
  ["green", "Green screen"],
  ["amber", "Amber"],
  ["dmg", "Game Boy"],
];

const SCHEME_IDS = new Set(SCHEMES.map(([id]) => id));

function applyTheme(scheme) {
  if (!SCHEME_IDS.has(scheme)) scheme = "bw";
  document.documentElement.dataset.theme = scheme;
  if (el.scheme.value !== scheme) el.scheme.value = scheme;

  // The frameless title bar is painted by the window, not by CSS, so it has
  // to be told the colour separately or it keeps the previous scheme's.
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
  el.scheme.innerHTML = SCHEMES
    .map(([id, label]) => `<option value="${id}">${label}</option>`)
    .join("");

  const saved = localStorage.getItem("readout.theme");
  const system = matchMedia("(prefers-color-scheme: dark)");
  // Before the user has chosen, the two one-bit schemes stand in for light
  // and dark; once they choose, the system stops having an opinion.
  applyTheme(saved || (system.matches ? "reverse" : "bw"));
  system.addEventListener("change", (e) => {
    if (!localStorage.getItem("readout.theme")) {
      applyTheme(e.matches ? "reverse" : "bw");
    }
  });

  el.scheme.addEventListener("change", () => {
    localStorage.setItem("readout.theme", el.scheme.value);
    applyTheme(el.scheme.value);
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
  const at = block.spans[0]?.rects[0];
  if (at) node.dataset.page = at[0];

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
  spans = doc.blocks.flatMap((b) => b.spans);
  el.article.replaceChildren();

  const head = document.createElement("div");
  head.className = "doc-head";
  const words = doc.word_count.toLocaleString();
  const mins = Math.max(1, Math.round(doc.word_count / 200));
  const extent = doc.pages.length
    ? `${doc.pages.length} ${doc.pages.length === 1 ? "page" : "pages"} · ` : "";
  head.textContent = `${doc.kind} · ${extent}${words} words · about ${mins} min`;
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
  el.player.classList.add("visible");
  el.scroll.classList.add("has-player");
  el.btnNew.hidden = false;
  resetPlayer();
  if (doc.pages.length) pages.open(doc, spans);
  else pages.close();
  setView(doc.pages.length ? localStorage.getItem("readout.view") || "page" : "text");
  el.scroll.scrollTo({ top: 0, behavior: "instant" });
  el.scroll.focus({ preventScroll: true });
  updateNow();
  updateTransport();
  prefetch(0); // start rendering before the user reaches for play
}

function showStart() {
  resetPlayer();
  article = null;
  spans = [];
  pages.close();
  pages.show(false);
  el.pagebar.hidden = true;
  el.scroll.classList.remove("paged");
  el.article.classList.remove("visible");
  el.player.classList.remove("visible");
  el.scroll.classList.remove("has-player");
  el.start.style.display = "";
  el.btnNew.hidden = true;
  el.docTitle.textContent = "Readout";
  hideStatus();
}

/* ---- page view -------------------------------------------------------- */
/*
 * A paginated document has two views of the same sentences: its own pages,
 * and the text alone. Both use the player's sentence numbers, so switching
 * never loses the place.
 */

let view = "text"; // page | text

const pages = new PageView({
  root: $("pages"),
  scroller: el.scroll,
  fetchPage: async (n, width) => {
    const res = await api(`/page?doc=${article.doc_id}&n=${n}&w=${width}`, { raw: true });
    return new Blob([await res.arrayBuffer()], { type: res.headers.get("content-type") });
  },
  onSentence: readFrom,
  onChange: updatePagebar,
});

function setView(next) {
  view = next;
  const paged = Boolean(article && article.pages.length);
  el.article.classList.toggle("visible", view === "text");
  el.pagebar.hidden = !paged;
  el.scroll.classList.toggle("paged", paged);
  pages.show(paged && view === "page");
  $("zoom").style.visibility = view === "page" ? "" : "hidden";
  $("view-page").setAttribute("aria-pressed", view === "page");
  $("view-text").setAttribute("aria-pressed", view === "text");
  updatePagebar();
}

function switchView(next) {
  if (next === view) return;
  const page = currentPage();
  localStorage.setItem("readout.view", next);
  setView(next);
  // Land on the sentence being read, if it was in sight, or the same page.
  const reading = player.state !== "idle" && spans[player.index].rects[0]?.[0] === page;
  if (!reading) return goToPage(page);
  if (view === "page") pages.reveal(player.index, false);
  else sentenceNode(player.index)?.scrollIntoView({ block: "center", behavior: "instant" });
}

/** The page in view, counted from 0. The text view knows it by its blocks. */
function currentPage() {
  if (view === "page") return pages.current;
  let page = 0;
  for (const node of el.article.children) {
    const first = node.dataset.page === undefined ? node.firstElementChild : node;
    if (first?.dataset.page === undefined) continue;
    if (node.getBoundingClientRect().top > window.innerHeight * 0.4) break;
    page = Number(first.dataset.page);
  }
  return page;
}

function goToPage(n) {
  if (view === "page") return pages.goTo(n);
  // A page can hold nothing but a figure; the text view has the next best.
  const node = [...el.article.querySelectorAll("[data-page]")]
    .find((b) => Number(b.dataset.page) >= n);
  if (!node) return;
  el.scroll.scrollTo({
    top: el.scroll.scrollTop + node.getBoundingClientRect().top - 96, behavior: "instant",
  });
}

function updatePagebar() {
  if (!article || !article.pages.length) { el.follow.hidden = true; return; }
  const page = currentPage();
  const last = article.pages.length - 1;
  if (document.activeElement !== el.pageNumber) el.pageNumber.value = page + 1;
  $("page-count").textContent = `of ${article.pages.length}`;
  $("page-prev").disabled = page <= 0;
  $("page-next").disabled = page >= last;
  $("zoom-level").textContent = `${pages.percent}%`;
  el.follow.hidden = view !== "page" || player.state === "idle"
    || pages.isVisible(player.index);
}

function initPages() {
  $("view-page").addEventListener("click", () => switchView("page"));
  $("view-text").addEventListener("click", () => switchView("text"));
  $("page-prev").addEventListener("click", () => goToPage(currentPage() - 1));
  $("page-next").addEventListener("click", () => goToPage(currentPage() + 1));
  $("zoom-in").addEventListener("click", () => pages.zoomBy(1.2));
  $("zoom-out").addEventListener("click", () => pages.zoomBy(1 / 1.2));
  $("zoom-fit").addEventListener("click", () => pages.zoomFit());
  el.follow.addEventListener("click", () => pages.reveal(player.index));

  // Select on click, not on focus: WebKit drops a selection made on focus
  // when the mouse comes up, and typing then adds to the old number.
  el.pageNumber.addEventListener("click", () => el.pageNumber.select());
  el.pageNumber.addEventListener("blur", updatePagebar);
  el.pageNumber.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const n = parseInt(el.pageNumber.value, 10);
      if (n >= 1) goToPage(Math.min(n, article.pages.length) - 1);
      el.scroll.focus({ preventScroll: true });
    } else if (e.key === "Escape") {
      e.stopPropagation();
      el.scroll.focus({ preventScroll: true });
    }
  });

  let queued = false;
  el.scroll.addEventListener("scroll", () => {
    if (queued || view === "page" || !article || !article.pages.length) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; updatePagebar(); });
  });

  document.addEventListener("keydown", (e) => {
    if (!e.metaKey || !pages.shown) return;
    if (e.key === "=" || e.key === "+") pages.zoomBy(1.2);
    else if (e.key === "-") pages.zoomBy(1 / 1.2);
    else if (e.key === "0") pages.zoomFit();
    else return;
    e.preventDefault();
  });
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

/* ---- player ----------------------------------------------------------- */
/*
 * Audio is synthesized one sentence at a time and played through Web Audio.
 * That is what makes the highlight exact on every engine: Kokoro and `say`
 * report no timing data at all, so with a whole-document render the UI would
 * be guessing where the voice is. Here the sentence being played *is* the
 * sentence being highlighted -- no timing math, nothing to drift.
 *
 * It also makes skip and click-to-read-here land on sentence boundaries,
 * rather than the 200 ms audio chunks the old player could seek by.
 */

const PLAY_ICON = "M7 4l13 8-13 8z";
const PAUSE_ICON = "M6 4h4v16H6zM14 4h4v16h-4z";
const PREFETCH = 3;

/* Sentence counters are zero-padded to the width of the total, so the
   readout keeps its width as the index climbs instead of nudging the
   controls beside it. */
const pad = (n) => String(n).padStart(3, "0"); // sentences rendered ahead, so playback stays gapless

let audio = null;
const player = {
  state: "idle", // idle | playing | paused
  index: 0,
  source: null,
  startedAt: 0, // audio-clock time the current sentence began
  offset: 0, // seconds into the current sentence, for resume
  cache: new Map(), // index -> AudioBuffer
  inflight: new Map(), // index -> Promise<AudioBuffer>
  epoch: 0, // bumped to orphan callbacks from superseded playback
};

function audioContext() {
  if (!audio) audio = new AudioContext();
  return audio;
}

/** Render one sentence to an AudioBuffer, reusing work already done. */
function synth(index) {
  if (player.cache.has(index)) return Promise.resolve(player.cache.get(index));
  if (player.inflight.has(index)) return player.inflight.get(index);

  const span = spans[index];
  if (!span) return Promise.reject(new Error("No such sentence"));

  const task = (async () => {
    const res = await api("/synthesize", {
      method: "POST",
      raw: true,
      body: {
        text: span.text,
        engine: el.engine.value,
        voice: el.voice.value,
        speed: parseFloat(el.speed.value),
        index,
      },
    });
    const bytes = await res.arrayBuffer();
    const buffer = await audioContext().decodeAudioData(bytes);
    player.cache.set(index, buffer);
    player.inflight.delete(index);
    return buffer;
  })();

  player.inflight.set(index, task);
  task.catch(() => player.inflight.delete(index));
  return task;
}

function prefetch(from) {
  if (!article) return;
  for (let i = from; i < Math.min(from + PREFETCH, article.sentence_count); i++) {
    // Failures here are not worth reporting: the sentence will be retried
    // when playback actually reaches it.
    synth(i).catch(() => {});
  }
}

function stopSource() {
  if (player.source) {
    player.source.onended = null;
    try { player.source.stop(); } catch { /* already finished */ }
    player.source = null;
  }
}

async function playCurrent({ advancing = false } = {}) {
  if (!article) return;
  const epoch = ++player.epoch;
  const index = player.index;

  setPlayIcon(true);
  highlight(index, { advancing });
  prefetch(index + 1);

  let buffer;
  try {
    buffer = await synth(index);
  } catch (e) {
    say(`Could not read sentence ${index + 1}: ${e.message || e}`, { error: true });
    setState("idle");
    return;
  }
  if (epoch !== player.epoch) return; // superseded while we were synthesizing

  const ctx = audioContext();
  if (ctx.state === "suspended") await ctx.resume();

  stopSource();
  const source = ctx.createBufferSource();
  source.buffer = buffer;
  source.connect(ctx.destination);
  source.onended = () => {
    if (epoch !== player.epoch) return;
    player.offset = 0;
    if (player.index + 1 >= article.sentence_count) {
      setState("idle");
      player.index = 0;
      highlight(-1);
      say("Finished.");
      return;
    }
    player.index += 1;
    playCurrent({ advancing: true });
  };
  source.start(0, Math.min(player.offset, buffer.duration));
  player.source = source;
  player.startedAt = ctx.currentTime - player.offset;
  setState("playing");
}

function setState(state) {
  player.state = state;
  setPlayIcon(state === "playing");
  if (state !== "playing") stopTicking();
  else startTicking();
  updatePagebar();
}

function setPlayIcon(playing) {
  $("icon-play").innerHTML = `<path d="${playing ? PAUSE_ICON : PLAY_ICON}" />`;
  $("play").title = playing ? "Pause" : "Play";
}

async function toggle() {
  if (!article) return;
  if (!(await ensureKokoro())) return;
  if (player.state === "playing") {
    player.offset = audioContext().currentTime - player.startedAt;
    player.epoch++; // so the stopped source's onended cannot advance us
    stopSource();
    setState("paused");
  } else {
    // Nothing read yet and a later page on screen: start with what is being
    // looked at, not with the title page.
    if (player.state === "idle" && player.index === 0 && view === "page"
        && pages.current > 0) {
      player.index = Math.max(0, pages.firstSentence(pages.current));
    }
    playCurrent();
  }
}

function seek(index) {
  if (!article) return;
  const target = Math.max(0, Math.min(index, article.sentence_count - 1));
  player.epoch++;
  stopSource();
  player.index = target;
  player.offset = 0;
  if (player.state === "playing") playCurrent();
  else { highlight(target); updateNow(); }
}

/** Start reading at a sentence, as clicking one does. */
async function readFrom(index) {
  const wasPlaying = player.state === "playing";
  seek(index);
  if (!wasPlaying && await ensureKokoro()) playCurrent();
}

/* ---- highlight -------------------------------------------------------- */

let activeNode = null;

const sentenceNode = (index) => el.article.querySelector(`.s[data-i="${index}"]`);

/** Mark a sentence and bring it into view. When the voice merely `advancing`
 *  finds you have scrolled off to look at something else, the page view stays
 *  put and offers a way back instead of pulling you along. */
function highlight(index, { advancing = false } = {}) {
  if (activeNode) activeNode.classList.remove("active");
  activeNode = index < 0 ? null : sentenceNode(index);
  if (activeNode) activeNode.classList.add("active");

  if (pages.shown) {
    const following = !advancing || pages.isVisible(pages.active);
    pages.mark(index);
    if (following && index >= 0) pages.reveal(index);
    updateNow();
    updatePagebar();
    return;
  }
  pages.mark(index);
  if (!activeNode) { updateNow(); return; }

  // Keep the spoken line in the comfortable middle of the window rather than
  // letting it ride the bottom edge above the player bar.
  const box = activeNode.getBoundingClientRect();
  const topLimit = 96;
  const bottomLimit = window.innerHeight - 76 - 80;
  if (box.top < topLimit || box.bottom > bottomLimit) {
    el.scroll.scrollTop += box.top - window.innerHeight * 0.38;
  }
  updateNow();
}

function updateNow() {
  if (!article) return;
  el.now.textContent =
    `${pad(player.index + 1)} / ${pad(article.sentence_count)}`;
}

/* ---- progress --------------------------------------------------------- */

let ticker = null;
const fill = document.querySelector("#progress .fill");

function startTicking() {
  stopTicking();
  ticker = setInterval(() => {
    if (!article || player.state !== "playing") return;
    const buffer = player.cache.get(player.index);
    const within = buffer
      ? Math.min(1, (audioContext().currentTime - player.startedAt) / buffer.duration)
      : 0;
    const done = (player.index + within) / article.sentence_count;
    fill.style.width = `${(done * 100).toFixed(2)}%`;
  }, 200);
}

function stopTicking() {
  clearInterval(ticker);
  ticker = null;
}

/** A new voice, engine or speed makes every rendered sentence stale. */
function invalidateAudio() {
  player.cache.clear();
  player.inflight.clear();
  const wasPlaying = player.state === "playing";
  player.epoch++;
  stopSource();
  player.offset = 0;
  if (wasPlaying) playCurrent();
  else setState("idle");
}

function resetPlayer() {
  player.epoch++;
  stopSource();
  stopTicking();
  player.cache.clear();
  player.inflight.clear();
  player.index = 0;
  player.offset = 0;
  activeNode = null;
  fill.style.width = "0%";
  setState("idle");
}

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

/* ---- Kokoro model download -------------------------------------------- */

const MB = 1 << 20;
let modelPoll = null;

function showModelPrompt(show) {
  $("models").classList.toggle("visible", show);
  if (!show) $("models").classList.remove("busy");
}

/** Is Kokoro usable? If not, offer the download rather than failing later. */
async function ensureKokoro() {
  if (el.engine.value !== "kokoro") return true;
  try {
    const status = await api("/models");
    if (status.ready) return true;
    showModelPrompt(true);
    return false;
  } catch {
    return true; // if we cannot tell, let the synth attempt report it
  }
}

async function startModelDownload() {
  $("models").classList.add("busy");
  $("models-progress").textContent = "Starting…";
  try {
    await api("/models/download", { method: "POST", body: {} });
  } catch (e) {
    $("models-progress").textContent = `Could not start: ${e.message || e}`;
    $("models").classList.remove("busy");
    return;
  }
  clearInterval(modelPoll);
  modelPoll = setInterval(pollModels, 700);
}

async function pollModels() {
  let s;
  try {
    s = await api("/models");
  } catch {
    return; // transient; the next tick will try again
  }
  if (s.state === "error") {
    clearInterval(modelPoll);
    $("models").classList.remove("busy");
    $("models-progress").textContent = s.error;
    return;
  }
  if (s.state === "done" || s.ready) {
    clearInterval(modelPoll);
    showModelPrompt(false);
    say("Kokoro is ready.");
    invalidateAudio();
    return;
  }
  const pct = s.total ? Math.min(100, (s.received / s.total) * 100) : 0;
  $("models-fill").style.width = `${pct.toFixed(1)}%`;
  $("models-progress").textContent =
    s.state === "verifying"
      ? "Checking the download…"
      : `${(s.received / MB).toFixed(0)} of ${(s.total / MB).toFixed(0)} MB`;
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

  $("play").addEventListener("click", toggle);
  $("btn-back").addEventListener("click", () => seek(player.index - 1));
  $("btn-fwd").addEventListener("click", () => seek(player.index + 1));

  // Click any sentence to read from there.
  el.article.addEventListener("click", (e) => {
    const span = e.target.closest(".s");
    if (!span) return;
    readFrom(Number(span.dataset.i));
  });

  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA)$/.test(e.target.tagName);
    if (typing || !article) return;
    if (e.code === "Space") { e.preventDefault(); toggle(); }
    else if (e.code === "ArrowRight") seek(player.index + 1);
    else if (e.code === "ArrowLeft") seek(player.index - 1);
    // Escape leaves the document, matching the control's own label.
    else if (e.code === "Escape") showStart();
  });

  el.engine.addEventListener("change", async () => {
    await loadVoices();
    saveSettings();
    invalidateAudio();
    ensureKokoro();
  });

  $("models-go").addEventListener("click", startModelDownload);
  $("models-cancel").addEventListener("click", () => {
    showModelPrompt(false);
    // Fall back to a voice that works right now rather than leaving the
    // user on an engine that cannot speak.
    el.engine.value = "edge";
    loadVoices().then(saveSettings);
  });
  el.voice.addEventListener("change", () => { saveSettings(); invalidateAudio(); });
  el.speed.addEventListener("change", () => { saveSettings(); invalidateAudio(); });

  // The global hotkey summons the window and brings text with it: whatever
  // is selected in the app you came from, or failing that the clipboard.
  T.event.listen("readout://hotkey", async () => {
    showStart();
    try {
      const sel = await api("/selection");
      if (sel.found) {
        el.paste.value = sel.text;
        syncInputs();
        return loadText();
      }
    } catch { /* fall through to the clipboard */ }
    await readClipboard();
  });
}

async function boot() {
  initTheme();
  initPages();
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
