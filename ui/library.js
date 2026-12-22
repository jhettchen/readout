/* Readout — the library on the start screen.
 *
 * A shelf of what has been opened, newest first. The sidecar keeps the list;
 * this draws it. One row shows until asked for the rest, so the boxes for
 * starting something new stay in sight.
 */

const KIND = { pdf: "PDF", epub: "Book", docx: "Word", url: "Article", html: "Web page" };

export class LibraryShelf {
  constructor({ root, grid, more, api, fetchImage, onOpen, onError, duration }) {
    Object.assign(this, { root, grid, more, api, fetchImage, onOpen, onError, duration });
    this.urls = [];
    this.epoch = 0;
    this.all = false;
    more.addEventListener("click", () => {
      this.all = !this.all;
      this.trim();
    });
    new ResizeObserver(() => this.trim()).observe(grid);
  }

  async refresh() {
    const epoch = ++this.epoch;
    let documents;
    try {
      ({ documents } = await this.api("/library"));
    } catch {
      return; // the boxes below still work; the backend reports its own trouble
    }
    if (epoch !== this.epoch) return;
    this.urls.forEach((u) => URL.revokeObjectURL(u));
    this.urls = [];
    this.root.hidden = documents.length === 0;
    this.grid.replaceChildren(...documents.map((d) => this.card(d)));
    this.trim();
  }

  card(doc) {
    const node = document.createElement("div");
    node.className = "card-doc";
    node.classList.toggle("missing", doc.missing);

    const open = document.createElement("button");
    open.className = "open";
    open.title = doc.missing ? `Not found: ${doc.source}` : doc.source;
    open.addEventListener("click", () => this.onOpen(doc));

    const cover = document.createElement("span");
    cover.className = "cover";
    this.drawnCover(cover, doc);
    if (doc.cover) this.loadCover(cover, doc.id);

    const done = doc.finished ? 1 : doc.index / Math.max(doc.sentences, 1);
    if (done > 0) {
      const bar = document.createElement("span");
      bar.className = "bar";
      const filled = document.createElement("span");
      filled.style.width = `${Math.max(done * 100, 3)}%`;
      bar.append(filled);
      cover.append(bar);
    }

    const title = document.createElement("span");
    title.className = "title";
    title.textContent = doc.title;
    const state = document.createElement("span");
    state.className = "state";
    state.textContent = this.state(doc, done);
    open.append(cover, title, state);

    const remove = document.createElement("button");
    remove.className = "remove";
    const kept = doc.bookmarks?.length;
    remove.title = `Remove from the library${
      kept ? `, with ${kept === 1 ? "its bookmark" : `its ${kept} bookmarks`}` : ""
    } (the document itself is not touched)`;
    remove.setAttribute("aria-label", `Remove ${doc.title} from the library`);
    remove.textContent = "×";
    remove.addEventListener("click", async () => {
      try {
        await this.api("/library/remove", { method: "POST", body: { id: doc.id } });
        await this.refresh();
      } catch (e) {
        this.onError(e);
      }
    });

    node.append(open, remove);
    return node;
  }

  /** What a document without a picture gets: a page with its title on. */
  drawnCover(cover, doc) {
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = doc.title;
    const kind = document.createElement("span");
    kind.className = "kind";
    kind.textContent = KIND[doc.kind] || "Text";
    cover.append(name, kind);
  }

  async loadCover(cover, id) {
    const epoch = this.epoch;
    try {
      const blob = await this.fetchImage(`/cover?id=${encodeURIComponent(id)}`);
      if (epoch !== this.epoch) return;
      const url = URL.createObjectURL(blob);
      this.urls.push(url);
      const img = new Image();
      img.alt = "";
      img.draggable = false;
      img.src = url;
      await img.decode();
      cover.prepend(img);
    } catch { /* the drawn cover stays */ }
  }

  state(doc, done) {
    if (doc.missing) return "File moved or deleted";
    if (doc.finished) return "Finished";
    if (done === 0) return this.duration(doc.words);
    // Never "100%" for something not finished, nor "0%" for one begun.
    const percent = Math.min(99, Math.max(1, Math.round(done * 100)));
    const left = this.duration(doc.words * (1 - done)).replace("about ", "");
    return `${percent}% · ${left} left`;
  }

  /** Keep to one row unless the whole shelf was asked for. */
  trim() {
    const cards = [...this.grid.children];
    if (!cards.length || !this.grid.clientWidth) return;
    const columns = getComputedStyle(this.grid).gridTemplateColumns.split(" ").length;
    cards.forEach((c, i) => { c.hidden = !this.all && i >= columns; });
    this.more.hidden = cards.length <= columns;
    this.more.textContent = this.all ? "Show fewer" : `Show all ${cards.length}`;
  }
}
