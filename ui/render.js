/* Readout — blocks to page.
 *
 * The sidecar describes a document as blocks of text plus offsets: which
 * stretch is a sentence, which is italic, which is a table cell. This turns
 * them into elements, creating every one by name, so nothing in a document
 * can bring markup of its own.
 *
 * A sentence is one or more `.s` spans sharing a data-i. Usually it is one;
 * a sentence that is a whole table row has a piece in every cell, and one cut
 * in two by a footnote has a piece on either side.
 */

const TAG = {
  paragraph: "p", quote: "blockquote", list_item: "li", caption: "p",
  code: "pre", note: "p",
};
const MARK_TAG = {
  strong: "strong", em: "em", code: "code", sup: "sup", sub: "sub",
  strike: "s", noteref: "sup",
};

/** Append block.text[from, to] with its styling, as nested inline elements. */
function styled(parent, block, from, to) {
  const marks = block.marks.filter(([a, b]) => a < to && b > from);
  const cuts = [...new Set([from, to, ...marks.flatMap(([a, b]) => [a, b])])]
    .filter((n) => n >= from && n <= to)
    .sort((a, b) => a - b);
  for (let i = 0; i + 1 < cuts.length; i++) {
    let node = document.createTextNode(block.text.slice(cuts[i], cuts[i + 1]));
    const names = new Set(marks
      .filter(([a, b]) => a <= cuts[i] && b >= cuts[i + 1])
      .map(([, , name]) => MARK_TAG[name]));
    for (const name of names) {
      if (!name) continue;
      const wrap = document.createElement(name);
      wrap.append(node);
      node = wrap;
    }
    parent.append(node);
  }
}

/** Append block.text[from, to], wrapping each sentence so it can be lit and
 *  clicked, and leaving what lies between sentences as plain text. */
function fill(parent, block, from, to) {
  let cursor = from;
  // The rest of a sentence from before a footnote lights up along with it.
  const [start, end, index] = block.carry;
  const carried = block.carry.length ? [{ start, end, index }] : [];
  for (const span of [...carried, ...block.spans]) {
    const a = Math.max(span.start, from);
    const b = Math.min(span.end, to);
    if (a >= b) continue;
    if (a > cursor) styled(parent, block, cursor, a);
    const s = document.createElement("span");
    s.className = "s";
    s.dataset.i = span.index;
    styled(s, block, a, b);
    parent.append(s);
    cursor = b;
  }
  if (cursor < to) styled(parent, block, cursor, to);
}

function table(block) {
  const node = document.createElement("table");
  for (const row of block.rows) {
    const tr = document.createElement("tr");
    for (const [from, to, colspan] of row.cells) {
      const cell = document.createElement(row.header ? "th" : "td");
      if (colspan > 1) cell.colSpan = colspan;
      const text = block.text.slice(from, to).trim();
      if (/^[-+−(]?[$€£¥]?[\d.,]+\s?%?\)?$/.test(text)) cell.className = "num";
      fill(cell, block, from, to);
      tr.append(cell);
    }
    node.append(tr);
  }
  // Wide tables scroll on their own instead of stretching the page.
  const frame = document.createElement("div");
  frame.className = "table";
  frame.append(node);
  return frame;
}

function picture(block) {
  const node = document.createElement("figure");
  const img = document.createElement("img");
  // The description waits until there is a picture: a browser draws an empty
  // image that has one as a line of text, losing the space held for it.
  img.dataset.alt = block.alt;
  if (block.width && block.height) {
    img.width = block.width;
    img.height = block.height;
    img.style.aspectRatio = `${block.width} / ${block.height}`;
    img.style.width = `calc(${block.width}px * var(--t))`; // grows with the text
    img.style.maxWidth = `min(100%, ${(85 * block.width) / block.height}vh)`;
  }
  img.dataset.image = block.image;
  node.append(img);
  return node;
}

function renderBlock(block) {
  if (block.kind === "rule") return document.createElement("hr");
  if (block.kind === "table") return table(block);
  if (block.kind === "image") return picture(block);

  const heading = block.kind === "heading";
  const node = document.createElement(
    heading ? `h${Math.min(Math.max(block.level || 2, 1), 3)}` : TAG[block.kind] || "p");
  if (block.kind === "caption" || block.kind === "note") node.className = block.kind;
  if (block.align === "center") node.classList.add("center");
  // The PDF text view finds its page by this.
  const at = block.spans[0]?.rects[0];
  if (at) node.dataset.page = at[0];

  if (block.kind === "list_item") {
    node.style.setProperty("--depth", Math.max(block.level - 1, 0));
    const label = document.createElement("span");
    label.className = "marker";
    // null: the source knows it is a list but not how it was labelled.
    label.textContent = block.marker ?? "•";
    node.append(label);
  }
  fill(node, block, 0, block.text.length);
  return node;
}

/** Render every block into root. Returns the element made for each one. */
export function renderBlocks(root, { kind, blocks, chapters }) {
  // Books get room above a chapter; a Word document is one continuous piece.
  const starts = new Set(kind !== "epub" ? []
    : chapters.filter((c) => c.level === 0).map((c) => c.block));
  // Consecutive list items share one list, so they read as one.
  let list = null;
  return blocks.map((block, n) => {
    const node = renderBlock(block);
    if (block.kind === "list_item") {
      if (!list) {
        list = document.createElement("ul");
        root.append(list);
      }
      list.append(node);
    } else {
      list = null;
      if (n > 0 && starts.has(n)) node.classList.add("chapter-start");
      root.append(node);
    }
    return node;
  });
}

/** Loads a document's pictures as they come near the window. */
export class Pictures {
  constructor({ scroller, fetchImage }) {
    this.fetchImage = fetchImage; // id -> Promise<Blob>
    this.urls = [];
    this.epoch = 0;
    this.observer = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        this.observer.unobserve(e.target);
        this.load(e.target);
      }
    }, { root: scroller, rootMargin: "150% 0px" });
  }

  watch(root) {
    for (const img of root.querySelectorAll("img[data-image]")) this.observer.observe(img);
  }

  async load(img) {
    const epoch = this.epoch;
    try {
      const url = URL.createObjectURL(await this.fetchImage(img.dataset.image));
      if (epoch !== this.epoch) { URL.revokeObjectURL(url); return; }
      this.urls.push(url);
      img.src = url;
      img.alt = img.dataset.alt;
    } catch {
      img.closest("figure")?.classList.add("failed");
    }
  }

  clear() {
    this.epoch++;
    this.observer.disconnect();
    this.urls.forEach((u) => URL.revokeObjectURL(u));
    this.urls = [];
  }
}
