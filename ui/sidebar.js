/* Readout — the sidebar.
 *
 * Three lists down the left of a document: small pictures of its pages, its
 * table of contents, and the bookmarks in it. A PDF can have them all; a book
 * or a Word file has no pages. This draws the lists and reports what is
 * chosen. Where each entry leads, and which one is current, is worked out by
 * app.js.
 */

const THUMB = 116; // CSS pixels across
const AT_ONCE = 2; // pictures being fetched; the page being read comes first

export class Sidebar {
  constructor({ root, tabs, fetchPage, onPage, onEntry, onBookmark, onRemove }) {
    this.root = root;
    this.tabs = tabs; // { pages, contents, bookmarks }, the buttons
    this.lists = {
      pages: root.querySelector(".thumbs"),
      contents: root.querySelector(".toc"),
      bookmarks: root.querySelector(".bookmarks"),
    };
    this.onRemove = onRemove;
    this.fetchPage = fetchPage; // (page, pixelWidth) -> Promise<Blob>
    this.reset();
    this.thumbs = [];
    this.waiting = [];
    this.busy = 0;
    this.epoch = 0;

    this.observer = new IntersectionObserver((entries) => {
      for (const e of entries) {
        const thumb = this.thumbs[Number(e.target.dataset.n)];
        if (!thumb || thumb.node !== e.target) continue;
        thumb.near = e.isIntersecting;
        if (!thumb.near) this.release(thumb);
        else if (!thumb.url) this.waiting.push(thumb);
      }
      this.pump();
    }, { root: this.lists.pages, rootMargin: "60% 0px" });

    for (const [name, choose] of [
      ["pages", onPage], ["contents", onEntry], ["bookmarks", onBookmark],
    ]) {
      const list = this.lists[name];
      list.addEventListener("click", (e) => {
        const node = e.target.closest("[data-n]");
        // A click made with the keyboard has no detail; focus stays put then,
        // so the arrows can carry on from there.
        if (node) choose(Number(node.dataset.n), { keyboard: e.detail === 0 });
      });
      list.addEventListener("keydown", (e) => this.key(e, name));
      tabs[name].addEventListener("click", () => {
        localStorage.setItem("readout.side.tab", name);
        this.showTab(name);
      });
    }
  }

  /** The buttons in each list, and which of them is current. */
  reset() {
    this.items = { pages: [], contents: [], bookmarks: [] };
    this.current = { pages: -1, contents: -1, bookmarks: -1 };
  }

  /** Fill in for a document. Returns whether there is anything to show.
   *  `bookmarks` is null for one that cannot have any. */
  open({ pages, entries, bookmarks }) {
    this.close();
    if (pages.length > 1) this.fillPages(pages);
    if (entries.length > 1) this.fillContents(entries);
    if (bookmarks) this.fillBookmarks(bookmarks);
    const useful = this.offer(Boolean(bookmarks));
    const wanted = localStorage.getItem("readout.side.tab");
    this.showTab([wanted, "pages", "contents"].find((t) => this.items[t]?.length)
      || "bookmarks");
    return useful;
  }

  /** Show the tabs there is a use for. Bookmarks is offered while empty, to
   *  say how to add one, but is not worth a sidebar all to itself then. */
  offer(canBookmark) {
    const { pages, contents, bookmarks } = this.items;
    const has = { pages: pages.length > 0, contents: contents.length > 0,
                  bookmarks: canBookmark };
    for (const [name, tab] of Object.entries(this.tabs)) tab.hidden = !has[name];
    this.root.querySelector(".side-head").hidden =
      Object.values(has).filter(Boolean).length < 2;
    return has.pages || has.contents || bookmarks.length > 0;
  }

  /** The bookmarks have changed. Returns as open() does. */
  setBookmarks(bookmarks) {
    const list = this.lists.bookmarks;
    const at = this.items.bookmarks.indexOf(document.activeElement);
    const top = list.scrollTop;
    this.fillBookmarks(bookmarks);
    list.scrollTop = top;
    // Removing one with the keyboard leaves you on the next.
    if (at >= 0) this.items.bookmarks[Math.min(at, bookmarks.length - 1)]?.focus();
    return this.offer(true);
  }

  close() {
    this.epoch++;
    this.observer.disconnect();
    this.thumbs.forEach((t) => this.release(t));
    this.thumbs = [];
    this.waiting = [];
    this.reset();
    for (const list of Object.values(this.lists)) {
      list.replaceChildren();
      list.scrollTop = 0;
    }
  }

  showTab(name) {
    this.tab = name;
    for (const [key, list] of Object.entries(this.lists)) {
      list.hidden = key !== name;
      this.tabs[key].setAttribute("aria-pressed", key === name);
    }
    this.follow(name);
  }

  button(n, className) {
    const node = document.createElement("button");
    node.className = className;
    node.dataset.n = n;
    node.tabIndex = n === 0 ? 0 : -1; // one stop for Tab; arrows do the rest
    return node;
  }

  fillContents(entries) {
    this.items.contents = entries.map((entry, n) => {
      const node = this.button(n, "entry");
      node.style.setProperty("--level", Math.min(entry.level, 4));
      node.textContent = entry.title;
      node.title = entry.title;
      return node;
    });
    this.lists.contents.append(...this.items.contents);
  }

  fillBookmarks(bookmarks) {
    this.items.bookmarks = [];
    this.current.bookmarks = -1;
    const rows = bookmarks.map(({ text, where }, n) => {
      const node = this.button(n, "entry");
      node.title = text;
      const words = document.createElement("span");
      words.className = "words";
      words.textContent = text;
      const place = document.createElement("span");
      place.className = "where";
      place.textContent = where;
      node.append(words, place);
      this.items.bookmarks.push(node);

      const remove = document.createElement("button");
      remove.className = "remove";
      remove.tabIndex = -1; // Delete does it from the keyboard
      remove.title = "Remove this bookmark";
      remove.setAttribute("aria-label", `Remove the bookmark at “${text}”`);
      remove.textContent = "×";
      remove.addEventListener("click", () => this.onRemove(n));

      const row = document.createElement("div");
      row.className = "row";
      row.append(node, remove);
      return row;
    });
    if (!rows.length) {
      const none = document.createElement("p");
      none.className = "none";
      none.textContent = "No bookmarks yet. ⌘D adds one where you are.";
      rows.push(none);
    }
    this.lists.bookmarks.replaceChildren(...rows);
  }

  fillPages(pages) {
    this.thumbs = pages.map(([w, h], n) => {
      const node = this.button(n, "thumb");
      node.setAttribute("aria-label", `Page ${n + 1}`);
      const sheet = document.createElement("span");
      sheet.className = "sheet";
      sheet.style.aspectRatio = `${w} / ${h}`;
      const number = document.createElement("span");
      number.className = "number";
      number.textContent = n + 1;
      node.append(sheet, number);
      return { n, node, sheet, near: false, url: null };
    });
    this.items.pages = this.thumbs.map((t) => t.node);
    this.lists.pages.append(...this.items.pages);
    this.thumbs.forEach((t) => this.observer.observe(t.node));
  }

  /* ---- pictures ---- */

  pump() {
    while (this.busy < AT_ONCE && this.waiting.length) {
      const thumb = this.waiting.shift();
      if (thumb.near && !thumb.url && !thumb.loading) this.load(thumb);
    }
  }

  async load(thumb) {
    const epoch = this.epoch;
    this.busy++;
    thumb.loading = true;
    let url = null;
    try {
      const width = Math.round(THUMB * (window.devicePixelRatio || 1));
      url = URL.createObjectURL(await this.fetchPage(thumb.n, width));
      const img = new Image();
      img.alt = "";
      img.draggable = false;
      img.src = url;
      await img.decode();
      if (epoch === this.epoch && thumb.near) {
        thumb.url = url;
        thumb.sheet.replaceChildren(img);
        url = null;
      }
    } catch { /* a blank sheet with its number still works */ } finally {
      if (url) URL.revokeObjectURL(url);
      thumb.loading = false;
      this.busy--;
      this.pump();
    }
  }

  release(thumb) {
    thumb.near = false;
    if (thumb.url) URL.revokeObjectURL(thumb.url);
    thumb.url = null;
    thumb.sheet.replaceChildren();
  }

  /* ---- where you are ---- */

  /** Mark the current page or entry; -1 for none. */
  mark(name, n) {
    if (this.current[name] === n) return;
    const items = this.items[name];
    items[this.current[name]]?.removeAttribute("aria-current");
    this.current[name] = n;
    const node = items[n];
    if (node) {
      node.setAttribute("aria-current", "true");
      this.lists[name].querySelector('[tabindex="0"]')?.setAttribute("tabindex", "-1");
      node.tabIndex = 0;
    }
    // Not while it is being looked through.
    if (!this.lists[name].matches(":hover, :focus-within")) this.follow(name);
  }

  /** Bring the current one into view. */
  follow(name) {
    const list = this.lists[name];
    const node = this.items[name][this.current[name]];
    if (!node || !list.clientHeight) return;
    const box = list.getBoundingClientRect();
    const at = node.getBoundingClientRect();
    if (at.top >= box.top && at.bottom <= box.bottom) return;
    list.scrollTop += at.top - box.top - (box.height - at.height) / 2;
  }

  key(e, name) {
    const all = this.items[name];
    const at = all.indexOf(e.target);
    if (at < 0) return;
    if (name === "bookmarks" && (e.key === "Backspace" || e.key === "Delete")) {
      e.preventDefault();
      this.onRemove(at);
      return;
    }
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[e.key];
    if (to === undefined || !all[to]) return;
    e.preventDefault();
    all[at].tabIndex = -1;
    all[to].tabIndex = 0;
    all[to].focus();
  }
}
