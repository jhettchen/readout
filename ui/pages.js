/* Readout — the page view.
 *
 * Shows a PDF as its own pages and draws the spoken sentence over them. Pages
 * are images rendered by the sidecar at the size they are shown; sentences
 * arrive with their boxes in points, so a highlight is placed as a percentage
 * of the page and never has to be recomputed when the zoom changes.
 *
 * Only pages near the viewport hold an image. The rest are empty boxes of the
 * right shape, which keeps the scrollbar honest and a long book cheap.
 */

const FULL_SIZE = 96 / 72; // CSS pixels per point at 100%
const ZOOM_MIN = 0.3 * FULL_SIZE;
const ZOOM_MAX = 4 * FULL_SIZE;
const FIT_MAX = 2; // past this, fitting the width of a big window is too large

const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, n));

export class PageView {
  constructor({ root, scroller, fetchPage, onSentence, onChange }) {
    this.root = root;
    this.scroller = scroller;
    this.fetchPage = fetchPage; // (page, pixelWidth) -> Promise<Blob>
    this.onSentence = onSentence;
    this.onChange = onChange; // page, zoom or scroll position moved
    this.pages = [];
    this.spans = [];
    this.active = -1;
    this.hovered = -1;
    this.current = 0;
    this.scale = FULL_SIZE;
    this.fit = true;

    // One screenful of margin either side, so scrolling meets finished pages.
    this.observer = new IntersectionObserver((entries) => {
      for (const e of entries) {
        const page = this.pages[Number(e.target.dataset.page)];
        if (!page || page.node !== e.target) continue;
        page.near = e.isIntersecting;
        if (page.near) this.request(page);
        else this.release(page);
      }
    }, { root: scroller, rootMargin: "100% 0px" });

    root.addEventListener("click", (e) => {
      const hit = this.hit(e);
      if (hit >= 0) this.onSentence(hit);
    });
    root.addEventListener("mousemove", (e) => this.hover(this.hit(e)));
    root.addEventListener("mouseleave", () => this.hover(-1));

    let queued = false;
    scroller.addEventListener("scroll", () => {
      if (queued || !this.shown) return;
      queued = true;
      requestAnimationFrame(() => { queued = false; this.track(); });
    });
    new ResizeObserver(() => {
      // By now the pages have already changed size, so go by where the middle
      // of the window was before they did.
      if (this.shown && this.fit) this.rescale(this.fitScale(), this.held);
    }).observe(scroller);

    // Trackpad pinch. WebKit reports it as gesture events, scale relative to
    // where the pinch began.
    let from = 1;
    scroller.addEventListener("gesturestart", (e) => {
      if (!this.shown) return;
      e.preventDefault();
      from = this.scale;
    });
    scroller.addEventListener("gesturechange", (e) => {
      if (!this.shown) return;
      e.preventDefault();
      this.zoomTo(from * e.scale);
    });
  }

  /** The part of the window the pages are seen through. */
  get frame() { return this.scroller.getBoundingClientRect(); }

  get shown() { return this.pages.length > 0 && !this.root.hidden; }

  open(doc, spans) {
    this.close();
    this.spans = spans;
    this.pages = doc.pages.map(([w, h], n) => {
      const node = document.createElement("div");
      node.className = "page";
      node.dataset.page = n;
      node.style.setProperty("--w", w);
      node.style.setProperty("--h", h);
      node.setAttribute("role", "img");
      node.setAttribute("aria-label", `Page ${n + 1}`);
      const layer = (name) => {
        const d = document.createElement("div");
        d.className = `marks ${name}`;
        node.append(d);
        return d;
      };
      return { n, w, h, node, hover: layer("hovered"), mark: layer("spoken"),
               flags: layer("flags"), boxes: [], img: null, width: 0, near: false };
    });
    for (const span of spans) {
      for (const [n, x0, y0, x1, y1] of span.rects) {
        this.pages[n].boxes.push({ i: span.index, x0, y0, x1, y1 });
      }
    }
    // Fit to the usual page, not to the one fold-out in the middle.
    const widths = new Map();
    for (const p of this.pages) widths.set(p.w, (widths.get(p.w) || 0) + 1);
    this.usual = [...widths].sort((a, b) => b[1] - a[1])[0][0];

    this.root.append(...this.pages.map((p) => p.node));
    for (const p of this.pages) this.observer.observe(p.node);
  }

  close() {
    this.observer.disconnect();
    clearTimeout(this.sharpen);
    for (const p of this.pages) this.release(p);
    this.pages = [];
    this.spans = [];
    this.root.replaceChildren();
    this.active = this.hovered = -1;
    this.current = 0;
    this.pin = this.held = null;
  }

  show(visible) {
    this.root.hidden = !visible;
    if (visible) this.rescale(this.fit ? this.fitScale() : this.scale);
  }

  /* ---- images ---- */

  pixelWidth(page) {
    return Math.round(page.node.clientWidth * (window.devicePixelRatio || 1));
  }

  request(page) {
    clearTimeout(page.timer);
    // A page flicked past is not worth rendering.
    page.timer = setTimeout(() => this.load(page), 60);
  }

  async load(page) {
    const width = this.pixelWidth(page);
    if (!page.near || !width || page.loading === width) return;
    if (page.img && Math.abs(page.width - width) < 3) return;
    page.loading = width;
    let url = null;
    try {
      const blob = await this.fetchPage(page.n, width);
      url = URL.createObjectURL(blob);
      const img = new Image();
      img.alt = "";
      img.draggable = false;
      img.src = url;
      await img.decode();
      // Scrolled away, closed, or zoomed again while this was in flight.
      if (!page.near || page.loading !== width) return;
      this.drop(page);
      page.img = img;
      page.url = url;
      page.width = width;
      url = null;
      page.node.classList.remove("failed");
      page.node.classList.toggle("dark", isDark(img));
      page.node.prepend(img);
    } catch {
      if (page.near && !page.img) page.node.classList.add("failed");
    } finally {
      if (url) URL.revokeObjectURL(url);
      if (page.loading === width) page.loading = 0;
    }
  }

  drop(page) {
    if (page.img) page.img.remove();
    if (page.url) URL.revokeObjectURL(page.url);
    page.img = page.url = null;
    page.width = 0;
  }

  release(page) {
    clearTimeout(page.timer);
    page.near = false;
    page.loading = 0;
    this.drop(page);
  }

  /* ---- zoom ---- */

  fitScale() {
    const room = this.scroller.clientWidth - 48;
    return clamp(room / this.usual, ZOOM_MIN, FIT_MAX);
  }

  get percent() { return Math.round((this.scale / FULL_SIZE) * 100); }

  zoomFit() { this.fit = true; this.rescale(this.fitScale()); }
  zoomBy(factor) { this.zoomTo(this.scale * factor); }
  zoomTo(scale) { this.fit = false; this.rescale(clamp(scale, ZOOM_MIN, ZOOM_MAX)); }

  /** What is at the middle of the window: a page, and how far down it. */
  middle() {
    const { top, height } = this.frame;
    const y = top + height / 2;
    const page = this.pageAt(y);
    const r = page.node.getBoundingClientRect();
    return { page, part: (y - r.top) / r.height };
  }

  rescale(scale, held = this.middle()) {
    // Hold whatever is at the middle of the window where it is.
    const { page, part } = held || this.middle();
    const { top, height } = this.frame;

    // Only now: this changes page sizes too, and would spoil the measurement.
    this.root.classList.toggle("fit", this.fit);
    this.scale = scale;
    this.root.style.setProperty("--k", scale);

    const after = page.node.getBoundingClientRect();
    this.scroller.scrollTo({
      top: this.scroller.scrollTop + after.top + part * after.height - top - height / 2,
      left: (this.scroller.scrollWidth - this.scroller.clientWidth) / 2,
      behavior: "instant",
    });

    // The old image stretches for the moment; sharpen it once zooming stops.
    clearTimeout(this.sharpen);
    this.sharpen = setTimeout(() => {
      for (const p of this.pages) if (p.near) this.load(p);
    }, 180);
    this.track();
  }

  /* ---- position ---- */

  jump(top) { this.scroller.scrollTo({ top, behavior: "instant" }); }

  /** The page crossing a height in the window, or the nearest one to it. */
  pageAt(y) {
    let lo = 0;
    let hi = this.pages.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.pages[mid].node.getBoundingClientRect().bottom < y) lo = mid + 1;
      else hi = mid;
    }
    return this.pages[lo];
  }

  track() {
    const { top, height } = this.frame;
    // A page that was asked for stays current until something moves, even if
    // it was too near the end to come all the way up.
    if (this.pin && Math.abs(this.scroller.scrollTop - this.pin.top) > 2) this.pin = null;
    this.current = this.pin ? this.pin.n : this.pageAt(top + height * 0.35).n;
    this.held = this.middle();
    this.onChange();
  }

  /** Go to a page, or to a height on it given in points. */
  goTo(n, y = 0) {
    const page = this.pages[clamp(n, 0, this.pages.length - 1)];
    this.jump(this.scroller.scrollTop + this.heightOf(page.n, y)
      - this.frame.top - (y ? 24 : 12));
    this.pin = { n: page.n, top: this.scroller.scrollTop };
    this.track();
  }

  /** Where a height on a page is in the window. */
  heightOf(n, y = 0) {
    const r = this.pages[n].node.getBoundingClientRect();
    return r.top + (y / this.pages[n].h) * r.height;
  }

  /** The first sentence on a page, or on the next page that has one. */
  firstSentence(n) {
    const page = this.pages.slice(n).find((p) => p.boxes.length);
    return page ? Math.min(...page.boxes.map((b) => b.i)) : -1;
  }

  /** Go to the page a sentence opens, or failing that the one it is on. */
  showSentence(index) {
    const page = this.pages.find((p) => p.boxes.length && this.firstSentence(p.n) === index)
      || this.pages.find((p) => p.boxes.some((b) => b.i === index));
    if (page) this.goTo(page.n);
  }

  /* ---- sentences ---- */

  hit(event) {
    const node = event.target.closest(".page");
    const page = node && this.pages[Number(node.dataset.page)];
    if (!page) return -1;
    const r = node.getBoundingClientRect();
    const x = ((event.clientX - r.left) / r.width) * page.w;
    const y = ((event.clientY - r.top) / r.height) * page.h;
    const near = (b, slack) => x >= b.x0 - slack && x <= b.x1 + slack
      && y >= b.y0 - slack && y <= b.y1 + slack;
    const box = page.boxes.find((b) => near(b, 0)) || page.boxes.find((b) => near(b, 3));
    return box ? box.i : -1;
  }

  draw(layer, index) {
    for (const [n, x0, y0, x1, y1] of this.spans[index]?.rects || []) {
      const { w, h, [layer]: target } = this.pages[n];
      const d = document.createElement("div");
      d.style.left = `${((x0 - 1.5) / w) * 100}%`;
      d.style.top = `${(y0 / h) * 100}%`;
      d.style.width = `${((x1 - x0 + 3) / w) * 100}%`;
      d.style.height = `${((y1 - y0) / h) * 100}%`;
      target.append(d);
    }
  }

  erase(layer, index) {
    for (const [n] of this.spans[index]?.rects || []) this.pages[n][layer].replaceChildren();
  }

  hover(index) {
    if (index === this.hovered) return;
    this.erase("hover", this.hovered);
    this.hovered = index;
    this.root.style.cursor = index >= 0 ? "pointer" : "";
    if (index !== this.active) this.draw("hover", index);
  }

  mark(index) {
    this.erase("mark", this.active);
    this.active = index;
    if (index === this.hovered) this.erase("hover", index);
    this.draw("mark", index);
  }

  /** Put a ribbon beside the line each of these sentences starts on. */
  flag(indices) {
    for (const p of this.pages) p.flags.replaceChildren();
    for (const index of indices) {
      const first = this.spans[index]?.rects[0];
      if (!first) continue;
      const [n, x0, y0, , y1] = first;
      const page = this.pages[n];
      // A sentence can start mid-line. Follow the words before it back to the
      // margin, but not across the gap between two columns.
      const middle = (y0 + y1) / 2;
      const line = page.boxes.filter((b) => b.y0 < middle && b.y1 > middle)
        .sort((a, b) => b.x0 - a.x0);
      let left = x0;
      for (const b of line) if (b.x0 < left && b.x1 > left - 9) left = b.x0;
      const d = document.createElement("div");
      d.style.left = `${(left / page.w) * 100}%`;
      d.style.top = `${(y0 / page.h) * 100}%`;
      page.flags.append(d);
    }
  }

  /** Where a sentence is in the window: {top, bottom, left, right}. */
  place(index) {
    const rects = this.spans[index]?.rects;
    if (!rects || !rects.length) return null;
    const n = rects[0][0];
    const own = rects.filter((r) => r[0] === n);
    const page = this.pages[n];
    const r = page.node.getBoundingClientRect();
    const k = r.width / page.w;
    return {
      top: r.top + Math.min(...own.map((b) => b[2])) * k,
      bottom: r.top + Math.max(...own.map((b) => b[4])) * k,
      left: r.left + Math.min(...own.map((b) => b[1])) * k,
      right: r.left + Math.max(...own.map((b) => b[3])) * k,
    };
  }

  isVisible(index) {
    const at = this.place(index);
    const { top, bottom } = this.frame;
    return Boolean(at) && at.bottom > top && at.top < bottom;
  }

  /** Scroll a sentence into the comfortable part of the window. */
  reveal(index, smooth = true) {
    const at = this.place(index);
    if (!at) return;
    const s = this.scroller;
    const { top, bottom, height, left } = this.frame;
    const behavior = smooth ? "smooth" : "instant";
    if (at.top < top + 24 || at.bottom > bottom - 80) {
      const delta = at.top - top - height * 0.3;
      // Gliding past fifty pages is a blur; only glide when it is close.
      s.scrollBy({ top: delta,
                   behavior: Math.abs(delta) > 2 * height ? "instant" : behavior });
    }
    if (at.left < left || at.right > left + s.clientWidth) {
      s.scrollBy({ left: at.left - left - 24, behavior: "instant" });
    }
  }
}

/** Whether a page is light type on a dark ground, as slides often are. */
function isDark(img) {
  const c = document.createElement("canvas");
  c.width = c.height = 16;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(img, 0, 0, 16, 16);
  const px = ctx.getImageData(0, 0, 16, 16).data;
  let sum = 0;
  for (let i = 0; i < px.length; i += 4) sum += px[i] + px[i + 1] + px[i + 2];
  return sum / (px.length / 4) / 3 < 100;
}
