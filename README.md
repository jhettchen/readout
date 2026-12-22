# Readout

A desktop app for macOS that opens PDFs, EPUBs, Word documents and web
articles, and reads them aloud. Documents keep their own look: PDFs show their
real pages, and books keep their chapters, pictures and formatting. Each
sentence is highlighted as it is spoken, and clicking any sentence starts
reading from there.

There is a library that reopens everything where you stopped, bookmarks, a
sidebar for finding your way around, and nine colour schemes.

Speech comes from one of three engines: a local neural one, macOS's own
voices, or Microsoft Edge's cloud voices. The first two work offline.

## How it works

Readout is a [Tauri](https://tauri.app) app: a small Rust shell around a
WebView, with the interface in plain HTML, CSS and JavaScript. Python runs
alongside it to open documents and produce the speech. Your documents stay on
your Mac unless you choose the Edge voices, which send the text to Microsoft to
be spoken.

## Design

The look is inspired by the Apple Lisa and the first Macs, and the reading
experience by Speechify. Where the period look and readability disagree,
readability wins.

## Supported formats

- **PDF**, shown as its original pages or as text alone
- **EPUB** and **Word** (`.docx`), with their headings, pictures and tables
- **Web articles**, from a link or a saved HTML file
- **Plain text** and Markdown, or anything you paste in

Scanned PDFs and copy-protected books can't be read.

## Engines

| Engine | Where it runs | Notes |
| --- | --- | --- |
| **Kokoro** | On your Mac | Natural-sounding. Needs a 337 MB download the first time. |
| **macOS `say`** | On your Mac | Built in, nothing to download. |
| **Edge TTS** | Microsoft's servers | Needs the internet. |

## Roadmap

- Search within a document
- Time left in the chapter and the whole document
- Media keys and AirPods controls
- A signed download, so it opens on any Apple silicon Mac
- Save a chapter or document as audio
- Scanned PDFs, using the Mac's own text recognition
- Custom pronunciations
- Sleep timer
- Word-level highlighting

## Credits

Readout was built with AI models. DeepSeek Pro wrote the original version, a
menu-bar app that read selected text and documents aloud; that is everything
in the first commit. Its speech engines and clipboard capture are still in use
nearly unchanged.

Claude has done the work since, through Claude Code (Opus 5 and 5.6).

(The first commit names Claude as co-author. That is a mistake: the code in it
is DeepSeek's.)

## Licence

Copyright (C) 2026 jhettchen. Readout is free software under the
[GNU Affero General Public License](LICENSE), version 3 or later: use it,
change it and share it, and if you pass on a changed version, share its source
under the same terms. It comes with no warranty.

PyMuPDF, which reads the PDFs, is under the AGPL as well.
