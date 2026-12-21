"""HTML file and URL extraction.

No test here touches the network: extract_url's fetch is monkeypatched, so
the suite stays fast and works offline.
"""

from __future__ import annotations

import pytest

from readout.sources import SourceError, from_file, from_url
from readout.sources import web

ARTICLE = """
<html>
  <head><title>A Fine Headline</title></head>
  <body>
    <nav><a href="/">Home</a><a href="/about">About</a></nav>
    <article>
      <h1>A Fine Headline</h1>
      <p>This is the first substantial paragraph of the article body, long
      enough that the extractor treats it as real content rather than
      boilerplate noise.</p>
      <p>A second paragraph continues the argument at similar length so the
      density heuristics have something to work with.</p>
    </article>
    <footer>Copyright notice and site links</footer>
  </body>
</html>
"""


def test_extracts_article_text_from_html_file(tmp_path):
    p = tmp_path / "article.html"
    p.write_text(ARTICLE, encoding="utf-8")
    text = web.extract_html(p)
    assert "first substantial paragraph" in text


def test_strips_navigation_and_footer(tmp_path):
    p = tmp_path / "article.html"
    p.write_text(ARTICLE, encoding="utf-8")
    text = web.extract_html(p)
    assert "Copyright notice" not in text


@pytest.mark.parametrize(
    "body",
    ["<html><body></body></html>", "<html><body>   </body></html>", "no markup here"],
)
def test_html_without_any_text_raises(tmp_path, body):
    p = tmp_path / "empty.html"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(SourceError, match="No readable article text"):
        web.extract_html(p)


def test_nav_only_page_falls_back_to_its_text(tmp_path):
    """Documents real trafilatura behavior rather than assuming it bails.

    With no article to find, trafilatura returns whatever text is present,
    so a menu-only page yields the menu. Readout passes that through; the
    "no readable text" guard only fires when nothing at all comes back.
    """
    p = tmp_path / "nav.html"
    p.write_text("<html><body><nav>just a menu</nav></body></html>", encoding="utf-8")
    assert web.extract_html(p) == "just a menu"


def test_from_file_routes_html(tmp_path):
    p = tmp_path / "page.html"
    p.write_text(ARTICLE, encoding="utf-8")
    doc = from_file(p)
    assert doc.kind == "html"
    assert doc.title == "page"


def test_from_file_routes_htm_too(tmp_path):
    p = tmp_path / "page.htm"
    p.write_text(ARTICLE, encoding="utf-8")
    assert from_file(p).kind == "html"


class TestExtractUrl:
    def test_returns_text_and_title(self, monkeypatch):
        monkeypatch.setattr(web.trafilatura, "fetch_url", lambda url: ARTICLE)
        text, title = web.extract_url("https://example.com/post")
        assert "first substantial paragraph" in text
        assert title == "A Fine Headline"

    def test_empty_response_raises(self, monkeypatch):
        monkeypatch.setattr(web.trafilatura, "fetch_url", lambda url: None)
        with pytest.raises(SourceError, match="empty response"):
            web.extract_url("https://example.com/gone")

    def test_fetch_failure_raises_sourceerror(self, monkeypatch):
        def boom(url):
            raise OSError("connection reset")

        monkeypatch.setattr(web.trafilatura, "fetch_url", boom)
        with pytest.raises(SourceError, match="Could not download URL"):
            web.extract_url("https://example.com/boom")

    def test_from_url_builds_document(self, monkeypatch):
        monkeypatch.setattr(web.trafilatura, "fetch_url", lambda url: ARTICLE)
        doc = from_url("https://example.com/post")
        assert doc.kind == "url"
        assert doc.source == "https://example.com/post"
        assert doc.title == "A Fine Headline"
        assert doc.word_count > 20
