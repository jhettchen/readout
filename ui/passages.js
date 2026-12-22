/* Readout — what to read in one breath.
 *
 * The voice is asked for a passage at a time: a few sentences of one
 * paragraph, spoken together, so each follows on from the last as it would
 * from a person. The sidecar says when every sentence starts, which is what
 * the highlight, skipping and click-to-read go by.
 *
 * A passage never runs past its paragraph, and stops where a sentence does.
 * The first one after pressing play is short, because nothing is heard until
 * it is ready. They get longer as there is more to listen to in the meantime.
 */

const FIRST = 160; // characters
const LONGEST = 640;
const AHEAD = 900; // characters to have ready past the one being read
const KEEP = 6; // passages kept behind the one being read, and twice that ahead

const ENDS = /[.!?:;…]["'”’)\]]*$/;

export class Passages {
  /** render(texts, urgent) -> Promise<{buffer, starts}>. An urgent one may
   *  interrupt another, which then fails with a status of 409. */
  constructor(render) {
    this.render = render;
    this.whole = false;
    this.open([]);
  }

  open(blocks) {
    this.spans = blocks.flatMap((b) => b.spans);
    // Sentences that begin a paragraph. One that only finishes a sentence
    // from before a footnote carries on the same paragraph.
    this.opens = new Set(blocks.filter((b) => b.spans.length && !b.carry.length)
      .map((b) => b.spans[0].index));
    this.clear();
  }

  /** Forget everything rendered: a new document, voice or speed. */
  clear() {
    this.made = new Map(); // first sentence -> passage
    this.running = 0;
    this.epoch = (this.epoch || 0) + 1;
    this.wanted = null;
  }

  /** The passage a sentence is in, laid out now if need be. */
  at(index, budget = FIRST, run = 0) {
    for (const p of this.made.values()) if (p.from <= index && index < p.to) return p;
    let to = index + 1;
    let size = this.spans[index].text.length;
    while (this.whole && to < this.spans.length && !this.opens.has(to) && !this.made.has(to)) {
      const more = this.spans[to].text.length;
      // A long sentence is several entries, and is not left halfway unless
      // somebody is waiting for the first of it. Lists and indexes can go on
      // for pages without a full stop.
      const whole = budget === FIRST || ENDS.test(this.spans[to - 1].text);
      const limit = whole ? budget : LONGEST * 2;
      if (size + more > limit) break;
      size += more;
      to += 1;
    }
    const passage = { from: index, to, size, run: run + size, buffer: null, starts: null,
                      task: null, opens: this.opens.has(index) };
    this.made.set(index, passage);
    return passage;
  }

  after(passage) {
    if (passage.to >= this.spans.length) return null;
    const budget = Math.max(FIRST, Math.min(LONGEST, passage.run * 2));
    return this.at(passage.to, budget, passage.run);
  }

  /** Have the passage ready, ahead of any other work. */
  async need(passage) {
    this.wanted = passage;
    try {
      await this.start(passage, true);
    } catch (e) {
      // Interrupted by a passage that is itself no longer wanted.
      if (e.status !== 409 || this.wanted !== passage) throw e;
      await this.start(passage, true);
    }
    this.fill();
  }

  start(p, urgent = false) {
    if (p.task) return p.task;
    const { epoch } = this;
    this.running += 1;
    p.task = this.render(this.spans.slice(p.from, p.to).map((s) => s.text), urgent)
      .then(({ buffer, starts }) => {
        p.buffer = buffer;
        p.starts = starts;
        return p;
      })
      .catch((e) => {
        p.task = null; // tried again if playback gets there
        p.failed = e.status !== 409;
        throw e;
      })
      .finally(() => {
        if (epoch !== this.epoch) return;
        this.running -= 1;
        this.fill();
      });
    return p.task;
  }

  /** Render what comes next, a little at a time. Kokoro uses the whole
   *  processor for one passage, so a second would only slow the first. */
  fill() {
    if (!this.wanted) return;
    const most = this.whole ? 1 : 3;
    let ahead = 0;
    let p = this.wanted;
    while (p && this.running < most && (ahead < AHEAD || p === this.wanted)) {
      if (!p.task && !p.failed) this.start(p).catch(() => {});
      if (p !== this.wanted) ahead += p.size;
      p = this.after(p);
    }
    // Audio is large. Keep what is near, for going back and forth.
    const { from } = this.wanted;
    const others = [...this.made.values()].filter((q) => q !== this.wanted);
    const spare = [
      ...others.filter((q) => q.from < from).sort((a, b) => b.from - a.from).slice(KEEP),
      ...others.filter((q) => q.from > from).sort((a, b) => a.from - b.from).slice(KEEP * 2),
    ];
    for (const q of spare) this.made.delete(q.from);
  }

  /** The sentence being said this many seconds into a passage. */
  static sentenceAt(passage, seconds) {
    let n = 0;
    while (n + 1 < passage.starts.length && passage.starts[n + 1] <= seconds) n += 1;
    return passage.from + n;
  }
}
