"""HTML as the text a person would see (mail filing, AI research)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import unquote, urldefrag, urljoin

_BLOCK_TAGS = frozenset(
    "address article aside blockquote br dd div dl dt footer h1 h2 h3 h4 h5 h6 header hr li "
    "main nav ol p pre section table tr ul".split()
)
_SKIPPED_TAGS = frozenset({"script", "style", "title"})
# Also apart on the screen: a label and the value in the next cell must not be read
# as one word. Only for pages; mail text is as it was.
_PAGE_BLOCK_TAGS = frozenset({"td", "th", "option", "figcaption"})
# A page is not trusted: without these a small one fills the memory, as every link
# is joined to the base, which can be as long as the page.
MAX_LINK_LENGTH = 2048
MAX_LINKS = 500
MAX_LINK_TEXT_LENGTH = 200


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping = max(self._skipping - 1, 0)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            # Line breaks in the source are not line breaks on the screen.
            self.parts.append(re.sub(r"\s+", " ", data))

    def text(self) -> str:
        # Split and joined, not matched by a pattern around the line breaks: that
        # takes quadratic time on a long run of spaces.
        text = "\n".join(" ".join(line.split()) for line in "".join(self.parts).split("\n"))
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def html_to_text(html: str) -> str:
    parser = _PlainText()
    parser.feed(html)
    parser.close()
    return parser.text()


def _web_link(base_url: str, href: str) -> str | None:
    """`href` as an absolute http(s) URL without its fragment, or None, also for
    one longer than MAX_LINK_LENGTH."""
    href = href.strip()
    if len(href) > MAX_LINK_LENGTH:
        return None
    try:
        url = urldefrag(urljoin(base_url, href)).url
    except ValueError:
        return None
    if len(url) > MAX_LINK_LENGTH:
        return None
    return url if url.lower().startswith(("https://", "http://")) else None


class _Page(_PlainText):
    """Also the title, the links, and what `tel:` and `mailto:` links point at."""

    def __init__(self, base_url: str) -> None:
        super().__init__()
        # The first links and the last ones, by URL: the imprint is in the footer.
        self._first: dict[str, str] = {}
        self._last: dict[str, str] = {}
        self._own_url = urldefrag(base_url).url
        self._base_url = base_url
        self._based = False
        self._title: list[str] = []
        self._in_title = False
        self._titled = False
        self._link: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        super().handle_starttag(tag, attrs)
        if tag in _PAGE_BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "base" and not self._based:
            if href := (dict(attrs).get("href") or "").strip():
                self._based = True
                # One too long or unusable leaves the page's own URL as the base.
                self._base_url = _web_link(self._base_url, href) or self._base_url
        if tag == "title" and not self._titled:
            self._in_title = True
        elif tag == "a":
            self._close_link()
            href = dict(attrs).get("href") or ""
            scheme, _, target = href.strip().partition(":")
            if scheme.lower() in ("tel", "mailto"):
                value = unquote(target.partition("?")[0]).strip()
                # A line of its own, so that it joins no number next to it.
                self.parts.append(f"\n{' '.join(value.split())}\n")
            elif href:
                self._link = _web_link(self._base_url, href)

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if tag in _PAGE_BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "title" and self._in_title:
            self._in_title, self._titled = False, True
        elif tag == "a":
            self._close_link()

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self._in_title:
            self._title.append(data)
        if self._link is not None:
            self._link_text.append(data)

    def _close_link(self) -> None:
        if self._link is not None and self._link != self._own_url:
            text = " ".join("".join(self._link_text).split())
            self._keep_link(self._link, text[:MAX_LINK_TEXT_LENGTH])
        self._link, self._link_text = None, []

    def _keep_link(self, url: str, text: str) -> None:
        """Each URL once, with its first text: a logo's link has none."""
        for kept in (self._first, self._last):
            if url in kept:
                kept[url] = kept[url] or text
                return
        if len(self._first) < MAX_LINKS // 2:
            self._first[url] = text
            return
        self._last[url] = text
        if len(self._last) > MAX_LINKS - MAX_LINKS // 2:
            del self._last[next(iter(self._last))]

    @property
    def links(self) -> tuple[tuple[str, str], ...]:
        return (*self._first.items(), *self._last.items())

    def close(self) -> None:
        super().close()
        self._close_link()

    @property
    def title(self) -> str:
        return " ".join("".join(self._title).split())


@dataclass(frozen=True)
class ReadPage:
    text: str
    title: str
    # (absolute URL, link text)
    links: tuple[tuple[str, str], ...]


def read_page(html: str, base_url: str) -> ReadPage:
    parser = _Page(base_url)
    parser.feed(html)
    parser.close()
    return ReadPage(parser.text(), parser.title, parser.links)
