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
import { LibraryShelf } from "./library.js";
import { Pictures, renderBlocks } from "./render.js";
import { Sidebar } from "./sidebar.js";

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
  chapterbar: $("chapterbar"),
  chapter: $("chapter"),
};

/** Current document, as the sidecar structured it. */
let article = null;
/** Its sentences in reading order; spans[i].index === i. */
let spans = [];
/** The element each block became, for finding chapters. */
let nodes = [];
let sidecar = null;
let settings = { engine: "say", voices: {}, speed: 1.0 };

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
  ["forest", "Forest floor"],
  ["pink", "Pastel pink"],
  ["green", "Green screen"],
  ["amber", "Amber"],
  ["dmg", "Game Boy"],
];

const SCHEME_IDS = new Set(SCHEMES.map(([id]) => id));

function applyTheme(scheme) {
  if (!SCHEME_IDS.has(scheme)) scheme = "bw";
  document.documentElement.dataset.theme = scheme;
  if (el.scheme.value !== scheme) el.scheme.value = scheme;

  // The window has a colour of its own, which shows for a moment at the edges
  // while it is being resized, so it has to be told as well.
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

/** "about 12 min", "about 9 hr 40 min": minutes alone stop meaning much. */
function duration(words) {
  const mins = Math.max(1, Math.round(words / 200));
  if (mins < 90) return `about ${mins} min`;
  const left = Math.round((mins % 60) / 10) * 10;
  const hours = Math.floor(mins / 60) + (left === 60 ? 1 : 0);
  return `about ${hours} hr${left % 60 ? ` ${left} min` : ""}`;
}

const pictures = new Pictures({
  scroller: el.scroll,
  fetchImage: (id) => image(`/image?doc=${article.doc_id}&id=${encodeURIComponent(id)}`),
});

const shelf = new LibraryShelf({
  root: $("library"),
  grid: $("library-grid"),
  more: $("library-more"),
  api,
  fetchImage: image,
  duration,
  onOpen: (doc) => load({ library: doc.id }, `Opening ${doc.title}…`),
  onError: (e) => say(String(e.message || e), { error: true }),
});

/* ---- keeping your place ------------------------------------------------ */
/*
 * The place is the sentence last read or clicked. Until there is one it is
 * whatever is on screen, so reading a document silently counts too, and goes
 * on counting the next time it is opened.
 */

let placed = {}; // what the sidecar has
let placeTimer = null;

async function sendPlace(next) {
  if (Object.keys(next).every((k) => next[k] === placed[k])) return;
  placed = next;
  try {
    await api("/library/place", { method: "POST", body: next });
  } catch { /* the next sentence tries again */ }
}

/** The place now, or null if there is nothing to save. */
function currentPlace(finished = false) {
  if (!article || !article.library_id) return null;
  const heard = finished || player.state !== "idle" || player.index > 0;
  // Looking back over something finished does not make it unfinished.
  if (!heard && placed.finished) return null;
  return { id: article.library_id, index: heard ? player.index : firstInView(),
           heard, finished };
}

function keepPlace({ finished = false, now = false, wait = 300 } = {}) {
  clearTimeout(placeTimer);
  const save = () => {
    const next = currentPlace(finished);
    return next ? sendPlace(next) : Promise.resolve();
  };
  if (now) return save();
  // Arrowing or scrolling comes in bursts; only where it ends matters.
  placeTimer = setTimeout(save, wait);
  return Promise.resolve();
}

/** Go back to where a document was left, ready to carry on. */
function resume(doc) {
  clearTimeout(placeTimer);
  placed = { id: doc.library_id, index: doc.resume, heard: doc.heard,
             finished: doc.finished };
  if (!doc.resume) return;
  if (!doc.heard) return showAtTop(doc.resume);
  player.index = doc.resume;
  setState("paused");
  highlight(doc.resume, { instant: true });
  updateTransport();
}

/** An image from the sidecar. An <img> cannot send the token itself. */
async function image(path) {
  const res = await api(path, { raw: true });
  return new Blob([await res.arrayBuffer()], { type: res.headers.get("content-type") });
}

function render(doc) {
  keepPlace({ now: true }); // of whatever this replaces
  article = doc;
  spans = doc.blocks.flatMap((b) => b.spans);
  bookmarks = doc.bookmarks;
  el.article.replaceChildren();
  pictures.clear();

  const head = document.createElement("div");
  head.className = "doc-head";
  const words = doc.word_count.toLocaleString();
  const extent = doc.pages.length
    ? `${doc.pages.length} ${doc.pages.length === 1 ? "page" : "pages"} · ` : "";
  const author = doc.author ? `${doc.author} · ` : "";
  head.textContent =
    `${doc.kind} · ${author}${extent}${words} words · ${duration(doc.word_count)}`;
  el.article.append(head);

  nodes = renderBlocks(el.article, doc);
  pictures.watch(el.article);
  fillContents();

  el.docTitle.textContent = doc.title;
  el.start.style.display = "none";
  el.player.classList.add("visible");
  el.scroll.classList.add("has-player");
  el.btnNew.hidden = false;
  resetPlayer();
  if (doc.pages.length) pages.open(doc, spans);
  else pages.close();
  sideUseful = side.open({
    pages: doc.pages, entries: contents,
    bookmarks: doc.library_id ? bookmarks.map(describe) : null,
  });
  $("btn-mark").hidden = !doc.library_id;
  drawFlags();
  $("btn-side").hidden = !sideUseful;
  showSide(sideWanted());
  setView(doc.pages.length ? localStorage.getItem("readout.view") || "page" : "text");
  el.scroll.scrollTo({ top: 0, behavior: "instant" });
  el.scroll.focus({ preventScroll: true });
  resume(doc);
  updateNow();
  updateTransport();
  prefetch(player.index || doc.resume); // start rendering before the user reaches for play
}

async function showStart() {
  // Saved first, so the shelf shows the place just left.
  const saved = keepPlace({ now: true });
  resetPlayer();
  article = null;
  spans = [];
  nodes = [];
  contents = inOrder = [];
  bookmarks = [];
  pinned = null;
  side.close();
  sideUseful = false;
  showSide(false);
  $("btn-side").hidden = true;
  $("btn-mark").hidden = true;
  pictures.clear();
  pages.close();
  pages.show(false);
  el.pagebar.hidden = true;
  el.chapterbar.hidden = true;
  el.scroll.classList.remove("has-bar");
  el.article.classList.remove("visible");
  el.player.classList.remove("visible");
  el.scroll.classList.remove("has-player");
  el.start.style.display = "";
  el.btnNew.hidden = true;
  el.docTitle.textContent = "Readout";
  hideStatus();
  el.scroll.scrollTo({ top: 0, behavior: "instant" });
  await saved;
  if (!article) await shelf.refresh();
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
  fetchPage: (n, width) => image(`/page?doc=${article.doc_id}&n=${n}&w=${width}`),
  onSentence: readFrom,
  onChange: () => { updatePagebar(); updateContents(); },
});

function setView(next) {
  view = next;
  const paged = Boolean(article && article.pages.length);
  el.article.classList.toggle("visible", view === "text");
  const chaptered = !paged && Boolean(article && article.chapters.length > 1);
  el.pagebar.hidden = !paged;
  el.chapterbar.hidden = !chaptered;
  el.scroll.classList.toggle("has-bar", paged || chaptered);
  pages.show(paged && view === "page");
  $("view-page").setAttribute("aria-pressed", view === "page");
  $("view-text").setAttribute("aria-pressed", view === "text");
  pinned = null;
  updatePagebar();
  updateContents();
  updateZoom();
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
  else sentenceNodes(player.index)[0]?.scrollIntoView({ block: "center", behavior: "instant" });
}

/** The page in view, counted from 0. The text view knows it by its blocks. */
function currentPage() {
  if (view === "page") return pages.current;
  if (stillPinned() && pinned.page !== undefined) return pinned.page;
  let page = 0;
  for (const node of el.article.children) {
    const first = node.dataset.page === undefined ? node.firstElementChild : node;
    if (first?.dataset.page === undefined) continue;
    if (node.getBoundingClientRect().top > readingLine()) break;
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
  scrollToTop(node);
  pin({ page: Number(node.dataset.page) });
  updatePagebar();
  updateContents();
}

/** Height in the window that counts as "where you are". */
function readingLine() {
  const { top, height } = el.scroll.getBoundingClientRect();
  return top + height * 0.35;
}

function scrollToTop(node, margin = 24) {
  el.scroll.scrollTo({
    top: el.scroll.scrollTop + node.getBoundingClientRect().top
      - el.scroll.getBoundingClientRect().top - margin,
    behavior: "instant",
  });
}

/** Put a sentence where firstInView() finds it again, so that opening and
 *  closing a document over and over does not creep up the page. */
function showAtTop(index) {
  if (pages.shown) return pages.showSentence(index);
  const node = el.article.querySelector(`.s[data-i="${index}"]`);
  if (node) scrollToTop(node, 6);
}

function sentenceVisible(index) {
  if (pages.shown) return pages.isVisible(index);
  const all = sentenceNodes(index);
  if (!all.length) return false;
  const { top, bottom } = el.scroll.getBoundingClientRect();
  return all[0].getBoundingClientRect().top < bottom
    && all[all.length - 1].getBoundingClientRect().bottom > top;
}

function updateFollow() {
  el.follow.hidden = !article || player.state === "idle" || sentenceVisible(player.index);
}

function updatePagebar() {
  updateFollow();
  updateBookmark();
  if (!article || !article.pages.length) return;
  const page = currentPage();
  const last = article.pages.length - 1;
  if (document.activeElement !== el.pageNumber) el.pageNumber.value = page + 1;
  side.mark("pages", page);
  $("page-count").textContent = `of ${article.pages.length}`;
  $("page-prev").disabled = page <= 0;
  $("page-next").disabled = page >= last;
  updateZoom();
}

/* ---- contents ---------------------------------------------------------- */
/*
 * One list, from a book's chapters or a PDF's outline. The sidebar shows it,
 * and the chapter bar too for books. Every entry has a block, and an outline's
 * also has a page and a height on it, which the page view goes by.
 */

let contents = [];
/** The entries' numbers in the order they come in the document. */
let inOrder = [];

/**
 * What was last jumped to, and the scroll position that gave. It counts as
 * where you are until something moves. Otherwise a chapter whose first
 * sub-heading is just below would give way to it at once, and one too near
 * the end to reach the top would never be current at all.
 */
let pinned = null;
const pin = (what) => { pinned = { ...what, top: el.scroll.scrollTop }; };
const stillPinned = () => pinned !== null
  && Math.abs(el.scroll.scrollTop - pinned.top) <= 2;

function fillContents() {
  contents = article.pages.length ? article.outline.map(withBlock) : article.chapters;
  const place = (c) => [c.page ?? 0, c.y ?? 0, c.block];
  inOrder = contents.map((_, i) => i).sort((i, j) => {
    const [a, b] = [place(contents[i]), place(contents[j])];
    return a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || i - j;
  });

  el.chapter.replaceChildren(...article.chapters.map((c, i) => {
    const option = document.createElement("option");
    option.value = i;
    // A menu cannot indent, so nesting is drawn with spaces that hold.
    option.textContent = "\u2003".repeat(Math.min(c.level, 3)) + c.title;
    return option;
  }));
}

/** An outline entry with the block it leads to, for the text view. */
function withBlock(entry) {
  const plain = (t) => t.toLowerCase().normalize("NFKC").replace(/[^\p{L}\p{N}]/gu, "");
  const at = (b) => b.spans[0]?.rects[0] || [-1];
  const title = plain(entry.title);
  const own = article.blocks.filter((b) => at(b)[0] === entry.page);
  const block = own.find((b) => title && plain(b.text).startsWith(title))
    || own.find((b) => at(b)[4] > entry.y)
    || article.blocks.find((b) => at(b)[0] > entry.page)
    || article.blocks[article.blocks.length - 1];
  return { ...entry, block: article.blocks.indexOf(block) };
}

/** The entry in view, or -1 above the first one. */
function currentEntry() {
  if (stillPinned() && pinned.entry !== undefined) return pinned.entry;
  const line = readingLine();
  const top = ({ page, y, block }) => (pages.shown
    ? pages.heightOf(page, y) : nodes[block].getBoundingClientRect().top);
  let lo = 0;
  let hi = inOrder.length; // first entry that starts below the line
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (top(contents[inOrder[mid]]) <= line) lo = mid + 1;
    else hi = mid;
  }
  return lo ? inOrder[lo - 1] : -1;
}

function goToEntry(n) {
  n = Math.max(0, Math.min(n, contents.length - 1));
  const { page, y, block } = contents[n];
  if (pages.shown) pages.goTo(page, y);
  else scrollToTop(nodes[block]);
  pin({ entry: n, page });
  updatePagebar();
  updateContents();
}

function updateContents() {
  if (!article || !contents.length) return;
  const n = currentEntry();
  side.mark("contents", n);
  if (el.chapterbar.hidden) return;
  const last = contents.length - 1;
  el.chapter.value = Math.max(n, 0);
  $("chapter-count").textContent = `${Math.max(n, 0) + 1} of ${last + 1}`;
  $("chapter-prev").disabled = n <= 0;
  $("chapter-next").disabled = n >= last;
}

function initChapters() {
  const shown = () => Number(el.chapter.value);
  $("chapter-prev").addEventListener("click", () => goToEntry(shown() - 1));
  $("chapter-next").addEventListener("click", () => goToEntry(shown() + 1));
  el.chapter.addEventListener("change", () => {
    goToEntry(shown());
    el.scroll.focus({ preventScroll: true }); // so Space plays again
  });
}

/* ---- bookmarks --------------------------------------------------------- */
/*
 * A bookmark is a sentence's number. The library keeps them, and finds the
 * sentences again if the document is edited.
 */

let bookmarks = []; // sentence numbers, in order

/** The sentence a bookmark would go on: the one being read if it is in sight,
 *  and otherwise the first one on screen. */
function placeNow() {
  const reading = player.state !== "idle" || player.index > 0;
  return reading && sentenceVisible(player.index) ? player.index : firstInView();
}

/** What the sidebar says about one: its words, and roughly where it is. */
function describe(index) {
  const span = spans[index];
  let where = `${Math.round((index / spans.length) * 100)}% through`;
  if (span.rects.length) where = `Page ${span.rects[0][0] + 1}`;
  else if (article.chapters.length > 1) {
    const block = article.blocks.findIndex((b) => b.spans.includes(span));
    where = article.chapters.findLast((c) => c.block <= block)?.title || where;
  }
  return { text: span.text, where };
}

function drawFlags() {
  for (const n of el.article.querySelectorAll(".s.kept")) n.classList.remove("kept");
  for (const index of bookmarks) sentenceNodes(index)[0]?.classList.add("kept");
  pages.flag(bookmarks);
}

function updateBookmark() {
  // Working out the place takes measuring, so only when it could matter.
  const n = article && bookmarks.length ? bookmarks.indexOf(placeNow()) : -1;
  side.mark("bookmarks", n);
  const button = $("btn-mark");
  button.setAttribute("aria-pressed", n >= 0);
  button.title = n >= 0 ? "Remove this bookmark (⌘D)" : "Bookmark this place (⌘D)";
}

async function setBookmark(index, on) {
  const doc = article;
  const show = (add) => {
    const others = bookmarks.filter((i) => i !== index);
    bookmarks = add ? [...others, index].sort((a, b) => a - b) : others;
    drawFlags();
    const was = sideUseful;
    sideUseful = side.setBookmarks(bookmarks.map(describe));
    $("btn-side").hidden = !sideUseful;
    // For a document with nothing else to list, the first one brings the
    // sidebar and the last one takes it away.
    if (sideUseful !== was) showSide(sideWanted());
    updateBookmark();
  };
  show(on);
  say(on ? "Bookmark added." : "Bookmark removed.");
  try {
    await api("/library/bookmark", {
      method: "POST", body: { id: doc.library_id, index, on },
    });
  } catch (e) {
    if (article === doc) show(!on);
    say(`Could not save the bookmark: ${e.message || e}`, { error: true });
  }
}

function toggleBookmark() {
  if (!article || !spans.length) return;
  if (!article.library_id) return say("Pasted text is not kept, so it cannot have bookmarks.");
  const index = placeNow();
  setBookmark(index, !bookmarks.includes(index));
}

/** Go to a bookmark, ready to read from it. The voice comes too if it is
 *  already reading, as it does when a sentence is clicked. */
function goToBookmark(n) {
  if (player.state === "idle") setState("paused");
  seek(bookmarks[n]);
}

function initBookmarks() {
  $("btn-mark").addEventListener("click", () => {
    toggleBookmark();
    el.scroll.focus({ preventScroll: true }); // so Space plays
  });
  document.addEventListener("keydown", (e) => {
    if (e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && e.key === "d") {
      e.preventDefault();
      if (!e.repeat) toggleBookmark();
    }
  });
}

/* ---- size -------------------------------------------------------------- */
/*
 * One control for whatever is on screen. PDF pages zoom; everything else has
 * a text size, which the start screen shares. Both are remembered.
 */

const TEXT_SIZES = [0.7, 0.8, 0.9, 1, 1.15, 1.3, 1.5, 1.75, 2, 2.5, 3];
let textSize = 1;

/** Do something that rewraps the text, without moving the line being read.
 *  The page view looks after itself. */
function holdingLine(change) {
  // At the very top there is nothing above to make up for.
  const hold = article && !pages.shown && el.scroll.scrollTop > 2;
  const reading = hold && player.state !== "idle" && sentenceVisible(player.index);
  const node = hold ? sentenceNodes(reading ? player.index : firstInView())[0] : null;
  const before = node?.getBoundingClientRect().top;
  const was = pinned;
  const kept = stillPinned();
  change();
  if (node) {
    el.scroll.scrollBy({ top: node.getBoundingClientRect().top - before, behavior: "instant" });
  }
  if (kept) pin(was);
}

function setTextSize(size) {
  textSize = size;
  localStorage.setItem("readout.text", size);
  holdingLine(() => document.documentElement.style.setProperty("--t", size));
  updateZoom();
  updateContents();
  updateFollow();
  // Where no bar shows the size, say it.
  if (el.pagebar.hidden && el.chapterbar.hidden) say(`Text size ${percent(size)}`);
}

const percent = (n) => `${Math.round(n * 100)}%`;

/** how: "in", "out", or "fit" for back to normal. */
function zoom(how) {
  if (pages.shown) {
    if (how === "fit") pages.zoomFit();
    else pages.zoomBy(how === "in" ? 1.2 : 1 / 1.2);
    return;
  }
  const next = how === "fit" ? 1
    : how === "in" ? TEXT_SIZES.find((s) => s > textSize)
    : TEXT_SIZES.findLast((s) => s < textSize);
  if (next) setTextSize(next);
}

function updateZoom() {
  const paged = pages.shown;
  for (const node of document.querySelectorAll(".zoom-level")) {
    node.textContent = paged ? `${pages.percent}%` : percent(textSize);
  }
  for (const node of document.querySelectorAll(".zoom-fit")) {
    node.textContent = paged ? "Fit" : "Reset";
    node.title = paged ? "Fit to the window width (⌘0)" : "Back to the normal size (⌘0)";
  }
  if (paged) localStorage.setItem("readout.zoom", pages.fit ? "fit" : pages.scale);
}

function initZoom() {
  const size = Number(localStorage.getItem("readout.text"));
  if (TEXT_SIZES.includes(size)) {
    textSize = size;
    document.documentElement.style.setProperty("--t", size);
  }
  const scale = Number(localStorage.getItem("readout.zoom"));
  if (scale > 0) Object.assign(pages, { fit: false, scale });

  for (const node of document.querySelectorAll("[data-zoom]")) {
    node.addEventListener("click", () => zoom(node.dataset.zoom));
  }
  document.addEventListener("keydown", (e) => {
    if (!e.metaKey || e.ctrlKey || e.altKey) return;
    const how = { "=": "in", "+": "in", "-": "out", _: "out", 0: "fit" }[e.key];
    if (!how) return;
    e.preventDefault();
    zoom(how);
  });
}

/* ---- sidebar ----------------------------------------------------------- */

const side = new Sidebar({
  root: $("side"),
  tabs: { pages: $("side-pages"), contents: $("side-contents"),
          bookmarks: $("side-bookmarks") },
  fetchPage: (n, width) => image(`/page?doc=${article.doc_id}&n=${n}&w=${width}`),
  onPage: (n, how) => { goToPage(n); chosen(how); },
  onEntry: (n, how) => { goToEntry(n); chosen(how); },
  onBookmark: (n, how) => { goToBookmark(n); chosen(how); },
  onRemove: (n) => setBookmark(bookmarks[n], false),
});

/** Too narrow to share: the sidebar covers the text, and leaves once used. */
const narrow = window.matchMedia("(max-width: 719px)");
let sideUseful = false; // the document has something to put in it

const sideOpen = () => !$("side").hidden;
const sideWanted = () => sideUseful && !narrow.matches
  && localStorage.getItem("readout.side") !== "closed";

function showSide(open) {
  if (open === sideOpen()) return;
  holdingLine(() => {
    $("side").hidden = !open;
    document.body.classList.toggle("has-side", open);
  });
  $("btn-side").setAttribute("aria-pressed", open);
  if (open) side.follow(side.tab);
}

function toggleSide() {
  if (!sideUseful) return;
  const open = !sideOpen();
  showSide(open);
  if (!narrow.matches) localStorage.setItem("readout.side", open ? "open" : "closed");
}

function chosen({ keyboard }) {
  if (narrow.matches) showSide(false);
  if (narrow.matches || !keyboard) el.scroll.focus({ preventScroll: true }); // so Space plays
}

function initSide() {
  $("btn-side").addEventListener("click", toggleSide);
  narrow.addEventListener("change", () => { if (article) showSide(sideWanted()); });
  document.addEventListener("keydown", (e) => {
    // By code: Option turns the S into another letter.
    if (e.metaKey && e.altKey && e.code === "KeyS") { e.preventDefault(); toggleSide(); }
  });
}

function initPages() {
  $("view-page").addEventListener("click", () => switchView("page"));
  $("view-text").addEventListener("click", () => switchView("text"));
  $("page-prev").addEventListener("click", () => goToPage(currentPage() - 1));
  $("page-next").addEventListener("click", () => goToPage(currentPage() + 1));
  el.follow.addEventListener("click", () => reveal(player.index));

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

  el.scroll.addEventListener("scroll", () => {
    if (article && player.state === "idle" && player.index === 0) keepPlace({ wait: 600 });
  });

  let queued = false;
  el.scroll.addEventListener("scroll", () => {
    if (queued || view === "page" || !article) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      if (!article) return;
      updatePagebar();
      updateContents();
    });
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
      extensions: ["pdf", "epub", "docx", "html", "htm", "md", "markdown", "txt", "text"],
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
      keepPlace({ finished: true, now: true });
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
    if (player.state === "idle" && player.index === 0) player.index = firstInView();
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

/** The sentence to begin with, given what is on screen. */
function firstInView() {
  if (pages.shown) {
    return pages.current > 0 ? Math.max(0, pages.firstSentence(pages.current)) : 0;
  }
  if (sentenceVisible(0)) return 0;
  const { top } = el.scroll.getBoundingClientRect();
  const all = el.article.querySelectorAll(".s");
  let lo = 0;
  let hi = all.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (all[mid].getBoundingClientRect().top < top) lo = mid + 1;
    else hi = mid;
  }
  return all.length ? Number(all[lo].dataset.i) : 0;
}

/** Start reading at a sentence, as clicking one does. */
async function readFrom(index) {
  const wasPlaying = player.state === "playing";
  seek(index);
  if (!wasPlaying && await ensureKokoro()) playCurrent();
}

/* ---- highlight -------------------------------------------------------- */

let activeNodes = [];

/** Every piece of a sentence. More than one when it is a table row. */
const sentenceNodes = (index) => [...el.article.querySelectorAll(`.s[data-i="${index}"]`)];

/** Mark a sentence and bring it into view. When the voice merely `advancing`
 *  finds you have scrolled off to look at something else, the page stays put
 *  and offers a way back instead of pulling you along. */
function highlight(index, { advancing = false, instant = false } = {}) {
  const following = !advancing || !activeNodes.length || sentenceVisible(index - 1);
  for (const n of activeNodes) n.classList.remove("active");
  activeNodes = index < 0 ? [] : sentenceNodes(index);
  for (const n of activeNodes) n.classList.add("active");
  pages.mark(index);
  if (following && index >= 0) reveal(index, !instant);
  if (index >= 0 && !instant) keepPlace();
  updateNow();
  updatePagebar();
}

/** Bring a sentence into the comfortable middle of the window, rather than
 *  letting it ride the bottom edge above the player bar. */
function reveal(index, smooth = true) {
  if (pages.shown) return pages.reveal(index, smooth);
  const all = sentenceNodes(index);
  if (!all.length) return;
  const { top, bottom, height } = el.scroll.getBoundingClientRect();
  const first = all[0].getBoundingClientRect();
  const last = all[all.length - 1].getBoundingClientRect();
  if (first.top >= top + 24 && last.bottom <= bottom - 80) return;
  const delta = first.top - top - height * 0.3;
  el.scroll.scrollBy({
    top: delta, behavior: smooth && Math.abs(delta) <= 2 * height ? "smooth" : "instant",
  });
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
  activeNodes = [];
  fill.style.width = "0%";
  setState("idle");
}

function updateTransport() {
  const ready = Boolean(article);
  for (const id of ["play", "btn-back", "btn-fwd"]) $(id).disabled = !ready;
}

async function loadEngines() {
  const info = await api("/engines");
  settings.engine = info.default_engine;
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
    const { voices, default: first } = await api(`/voices?engine=${encodeURIComponent(engine)}`);
    el.voice.replaceChildren();
    for (const v of voices) el.voice.append(new Option(v, v));
    // Each engine remembers its own voice; they share no naming at all.
    const want = settings.voices[engine];
    el.voice.value = voices.includes(want) ? want : first;
    el.voice.disabled = false;
  } catch (e) {
    el.voice.replaceChildren(new Option("unavailable", ""));
    say(`Could not list voices: ${e.message || e}`, { error: true });
  }
}

async function saveSettings() {
  settings.engine = el.engine.value;
  if (el.voice.value) settings.voices[el.engine.value] = el.voice.value;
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
    await loadVoices();
    saveSettings();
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

/* ---- window ----------------------------------------------------------- */

/** The top bar leaves room for the window's own buttons, except in full
 *  screen, where there are none. */
function initWindow() {
  const update = async () => {
    try {
      const full = await T.window.getCurrentWindow().isFullscreen();
      document.body.classList.toggle("fullscreen", full);
    } catch { /* only spacing */ }
  };
  let settled = null;
  window.addEventListener("resize", () => {
    clearTimeout(settled);
    settled = setTimeout(update, 120);
  });
  update();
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
    else if (e.code === "Escape") {
      if (narrow.matches && sideOpen()) showSide(false);
      else showStart();
    }
  });

  el.engine.addEventListener("change", async () => {
    // Until Kokoro is downloaded it has no voices to list, and is not worth
    // remembering as the choice: the prompt takes it from here.
    if (!(await ensureKokoro())) return;
    await loadVoices();
    saveSettings();
    invalidateAudio();
  });

  $("models-go").addEventListener("click", startModelDownload);
  $("models-cancel").addEventListener("click", () => {
    showModelPrompt(false);
    // Go back to what was speaking before, or to the Mac's own voices. Never
    // to Edge unasked: that would send the text to Microsoft.
    el.engine.value = settings.engine === "kokoro" ? "say" : settings.engine;
    loadVoices().then(() => { saveSettings(); invalidateAudio(); });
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
  initWindow();
  initPages();
  initZoom();
  initChapters();
  initSide();
  initBookmarks();
  initEvents();
  try {
    sidecar = await invoke("sidecar_info");
    await Promise.all([loadEngines(), shelf.refresh()]);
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
