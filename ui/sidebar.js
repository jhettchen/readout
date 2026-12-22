/* Readout — the sidebar.
 *
 * Two lists down the left of a document: small pictures of its pages, and its
 * table of contents. A PDF can have both; a book or a Word file has only the
 * contents. This draws the lists and reports what is chosen. Where each entry
 * leads, and which one is current, is worked out by app.js.
 */

const THUMB = 116; // CSS pixels across
const AT_ONCE = 2; // pictures being fetched; the page being read comes first

export class Sidebar {
  constructor({ root, tabs, fetchPage, onPage, onEntry }) {
    this.root = root;
    this.tabs = tabs; // { pages, contents }, the buttons
    this.lists = {
      pages: root.querySelector(".thumbs"),
      contents: root.querySelector(".toc"),
    };
    this.fetchPage = fetchPage; // (page, pixelWidth) -> Promise<Blob>
    this.current = { pages: -1, contents: -1 };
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

    for (const [name, choose] of [["pages", onPage], ["contents", onEntry]]) {
      const list = this.lists[name];
      list.addEventListener("click", (e) => {
        const node = e.target.closest("button");
        // A click made with the keyboard has no detail; focus stays put then,
        // so the arrows can carry on from there.
        if (node) choose(Number(node.dataset.n), { keyboard: e.detail === 0 });
      });
      list.addEventListener("keydown", (e) => this.arrow(e, list));
      tabs[name].addEventListener("click", () => {
        localStorage.setItem("readout.side.tab", name);
        this.showTab(name);
      });
    }
  }

  /** Fill in for a document. Returns whether there is anything to show. */
  open({ pages, entries }) {
    this.close();
    const has = { pages: pages.length > 1, contents: entries.length > 1 };
    if (has.pages) this.fillPages(pages);
    if (has.contents) this.fillContents(entries);
    this.root.querySelector(".side-head").hidden = !(has.pages && has.contents);
    const wanted = localStorage.getItem("readout.side.tab") || "pages";
    this.showTab(has[wanted] ? wanted : has.pages ? "pages" : "contents");
    return has.pages || has.contents;
  }

  close() {
    this.epoch++;
    this.observer.disconnect();
    this.thumbs.forEach((t) => this.release(t));
    this.thumbs = [];
    this.waiting = [];
    this.current = { pages: -1, contents: -1 };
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
    this.lists.contents.append(...entries.map((entry, n) => {
      const node = this.button(n, "entry");
      node.style.setProperty("--level", Math.min(entry.level, 4));
      node.textContent = entry.title;
      node.title = entry.title;
      return node;
    }));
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
    this.lists.pages.append(...this.thumbs.map((t) => t.node));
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
    const { children } = this.lists[name];
    children[this.current[name]]?.removeAttribute("aria-current");
    this.current[name] = n;
    const node = children[n];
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
    const node = list.children[this.current[name]];
    if (!node || !list.clientHeight) return;
    const box = list.getBoundingClientRect();
    const at = node.getBoundingClientRect();
    if (at.top >= box.top && at.bottom <= box.bottom) return;
    list.scrollTop += at.top - box.top - (box.height - at.height) / 2;
  }

  arrow(e, list) {
    const all = list.children;
    const at = Number(e.target.dataset.n);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[e.key];
    if (to === undefined || !all[to]) return;
    e.preventDefault();
    all[at].tabIndex = -1;
    all[to].tabIndex = 0;
    all[to].focus();
  }
}
