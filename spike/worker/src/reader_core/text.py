"""Turn source HTML into plain text, and URLs into duplicate keys."""

from __future__ import annotations

import re
import html.parser
from urllib.parse import parse_qsl, urlencode, urlsplit

from .safety import check_public_url

_SKIP = {"script", "style", "template", "noscript", "svg", "iframe", "object", "head"}
_BLOCK = {"p", "div", "br", "li", "ul", "ol", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "figure", "figcaption", "section", "article", "hr"}
MAX_AUTHOR = 300
MAX_HTML = 1_000_000  # characters of a post that are read. Its start is all that is kept
MAX_TAG = 20_000  # characters. Python's parser can need 200 times a tag's size in memory. A longer one can hold a picture, but nothing that is read here
_TAG = getattr(html.parser, "locatetagend", None) or re.compile(html.parser.locatestarttagend_tolerant.pattern.replace("<", "", 1), re.VERBOSE)
_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid)$", re.I)


class BoundedParser(html.parser.HTMLParser):
    """For HTML from strangers. Leaves out tags that are too long, before they fill the memory."""

    def parse_starttag(self, i):
        end = self._end_if_too_long(i + 1)
        return super().parse_starttag(i) if end is None else end

    def parse_endtag(self, i):
        end = self._end_if_too_long(i + 2) if self.rawdata[i + 2 : i + 3].isalpha() else None
        return super().parse_endtag(i) if end is None else end

    def _end_if_too_long(self, name: int) -> int | None:
        found = _TAG.match(self.rawdata, name, name + MAX_TAG)
        if found is None or self.rawdata[found.end() - 1] == ">" or name + MAX_TAG >= len(self.rawdata):
            return None
        return self.rawdata.find(">", found.end()) + 1 or len(self.rawdata)


class _Text(BoundedParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.quotes = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag in _BLOCK:
            self.quotes += tag == "blockquote"
            self._newline()

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(self.skip - 1, 0)
        elif tag in _BLOCK:
            if tag == "blockquote":
                self.quotes = max(self.quotes - 1, 0)
            self._newline()

    def _newline(self):
        # Mark quoted lines, so a reply isn't credited with the text it quotes.
        self.out.append("\n" + ("> " if self.quotes else ""))

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data.replace("\n", " "))


def html_to_text(value: str | None) -> str:
    """The author's own words with markup removed. Never rewritten."""
    if not value:
        return ""
    p = _Text()
    p.feed(value[:MAX_HTML])
    p.close()
    return tidy("".join(p.out))


def tidy(value: str) -> str:
    lines = (re.sub(r"[^\S\n]+", " ", line).strip() for line in value.split("\n"))
    return "\n".join(line for line in lines if line not in ("", ">"))


def name_only(author: str | None) -> str:
    """The name in a feed's author line, without the email or web address that may be added. Empty if there is no name in it."""
    author = re.sub(r" <[^<>]*>$", "", author or "")[:MAX_AUTHOR]  # the search below takes far longer on a long text
    name = " ".join(re.sub(r"[\s(<]*[^\s()<>]+@[^\s()<>]+[)>]*", " ", author).split())
    return re.sub(r"^\(([^()]*)\)$", r"\1", name).strip()


def excerpt(text: str, limit: int) -> str:
    """The opening of the text, cut at a word, with an ellipsis if anything was dropped."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if not text[limit].isspace() and " " in cut:
        cut = cut.rsplit(None, 1)[0]
    return cut.rstrip(" ,;:\n") + "…"


def site_of(url: str) -> str | None:
    """The host name without "www.", or None for an address that isn't an ordinary public web page."""
    try:
        p = urlsplit(url)
        odd = p.scheme not in ("http", "https") or p.username is not None or p.port is not None
    except ValueError:  # a malformed address
        return None
    return None if odd or check_public_url(url) else p.hostname.removeprefix("www.")


def url_key(url: str) -> str:
    """Same page, same key: ignores scheme, www, trailing slash, fragment and tracking parameters."""
    p = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)])
    host = p.netloc.lower().removeprefix("www.")
    return f"{host}{p.path.rstrip('/')}" + (f"?{query}" if query else "")
