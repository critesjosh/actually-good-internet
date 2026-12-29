"""RSS/Atom adapter: parse a fetched feed into normalized items and an author Person."""

from __future__ import annotations

import codecs
import hashlib
import html
import io
import re
from datetime import datetime, timezone

import feedparser
from feedparser.encodings import convert_to_utf8
from feedparser.html import _BaseHTMLProcessor
from feedparser.mixin import _FeedParserMixin
from feedparser.sanitizer import _HTMLSanitizer
from feedparser.sgml import EndBracketMatch, sgmllib
from pydantic import HttpUrl, TypeAdapter, ValidationError

from .http import Fetcher, ResponseTooLarge, UnsafeRedirect
from .models import (
    Item,
    Person,
    ProfileLink,
    ProfileLinkKind,
    RetrievalRequest,
    RetrievalResult,
    SourceError,
    Usage,
)
from .people import looks_like_substack_feed, normalize_url, rank_links
from .safety import check_public_url
from .source_type import SourceType
from .text import html_to_text

MAX_ENTRIES = 5000  # a small file can hold a huge number of empty entries, which would fill the memory
_FEED_ROOT = re.compile(rb"<([\w.-]+:)?(rss|feed|rdf|channel)[\s/>]", re.I)
_ENTRY = re.compile(rb"<([\w.-]+:)?(item|entry)[\s/>]", re.I)
# Markup is what takes feedparser its time, and comments that never end take it the square of their number.
# A large ordinary feed has a tag for every 40 bytes or so.
MAX_DECLARATION = 1000  # bytes
# How a feed starts in an encoding with more than one byte to a letter. The longer ones first, since they start like the others.
_WIDE = [(codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"), (b"<\0\0\0", "utf-32-le"), (b"\0\0\0<", "utf-32-be"),
         (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"), (b"<\0", "utf-16-le"), (b"\0<", "utf-16-be")]
MAX_HEAD_STEPS = 100_000_000  # before the first tag, where feedparser looks for a DOCTYPE from every line and declaration. Half a second
MAX_TAGS, MAX_ENTITIES = 200_000, 300_000
MAX_REPEATED = 10_000  # comments, or declarations of a namespace, which each make the next ones slower
MAX_NAME = 1000  # characters of an author
MAX_NAME_WITH_ADDRESS = 200  # finding the email address takes the square of its length
MAX_CATEGORIES = 1000  # of a post
MAX_DEPTH = 1000  # tags in tags
LONG_TAG, MAX_ATTRIBUTES = 20_000, 5000  # an image can be in its tag, so only a long one with many attributes is too much
_TAG = re.compile(rb"""<[^\s<>"'!?/](?:[^<>"']++|"[^<"]*+"|'[^<']*+')*+""")
_QUOTED = re.compile(rb"""=\s*["']""")
_ATTRIBUTE = re.compile(r"""\s\b|=|["']\b""")
MAX_NOTED_TITLE = 1000  # characters; Blygger cuts titles far shorter


def _dt(struct) -> datetime | None:
    if not struct:
        return None
    return datetime(*struct[:6], tzinfo=timezone.utc)


def _feed_person(parsed, feed_url: str) -> Person | None:
    """The publication-level author. Links go to their site/Substack, not an account."""
    feed = parsed.feed
    home = feed.get("link")
    image = (feed.get("image") or {}).get("href") or (feed.get("image") or {}).get("url")
    is_substack = looks_like_substack_feed(feed_url, feed.get("generator"), image)

    links: list[ProfileLink] = []
    author_detail = feed.get("author_detail") or {}
    if author_detail.get("href"):
        links.append(
            ProfileLink(
                kind=ProfileLinkKind.PERSONAL_SITE,
                url=author_detail["href"],
                evidence="Atom <author><uri>",
            )
        )
    if home:
        links.append(
            ProfileLink(
                kind=ProfileLinkKind.SUBSTACK if is_substack else ProfileLinkKind.PERSONAL_SITE,
                url=home,
                evidence="Substack publication home" if is_substack else "feed home page",
            )
        )
    if not links:
        return None
    try:
        return _make_person(feed, home, feed_url, is_substack, links)
    except ValidationError:
        return None  # a malformed publisher link must not drop the feed's items


def _make_person(feed, home, feed_url, is_substack, links) -> Person:
    return Person(
        provider="substack" if is_substack else "rss",
        external_id=normalize_url(home or feed_url),
        display_name=feed.get("author") or feed.get("title"),
        bio=feed.get("subtitle") or None,
        links=rank_links(links),
    )


def _xml_content_type(value: str | None) -> str:
    """Keep the server's type when it's XML-ish (it may carry a charset), else a neutral XML default."""
    if value and any(t in value.lower() for t in ("xml", "rss", "atom")):
        return value
    return "application/xml"


def item_id(source: str, guid: str | None, link: str) -> str:
    """Stable item ID, always scoped to the feed, so one feed can't replace
    another's post by reusing its GUID. The same article from two feeds is
    recognized separately, by canonical URL."""
    # Blygger gives every revision its own GUID ("blyg:<id>:v3"). They are one
    # post, so drop the version and let the newest text replace the old.
    key = re.sub(r"^(blyg:[^:]+):v\d+$", r"\1", guid or link)
    return hashlib.sha256(f"{source}#{key}".encode()).hexdigest()[:32]


def without_revision_note(title: str | None, guid: str | None, body: str | None) -> str | None:
    """Blygger puts the revision note before the title: "fixed typos — The title".

    First versions can carry a note too. Drop it only when what follows really is
    how a line of the post starts, so a title with its own dash is left alone.
    The earliest line that matches decides, since posts open with their title.
    """
    if not title or not re.match(r"^blyg:[^:]+:v\d+$", guid or ""):
        return title
    parts = " ".join(title.split()).split(" — ")
    if len(parts) == 1 or len(title) > MAX_NOTED_TITLE:
        return title
    # The whole title first: if it opens the line, there is no note.
    candidates = [" — ".join(parts[n:]).strip() for n in range(len(parts))]
    # "…" marks a cut title and "[image]" stands for a picture; neither is in the text.
    prefixes = [re.sub(r"(\s*(…|\[image\]))+$", "", c) for c in candidates]
    lines = [line for line in html_to_text(body).split("\n") if not line.startswith("> ")][:50]
    for n in range(len(lines)):
        opening = ""
        for line in lines[n:]:  # headings run together in the title, so join lines up to its length
            opening = f"{opening} {line[:MAX_NOTED_TITLE]}".strip()
            if len(opening) >= len(prefixes[0]):
                break
        for k, prefix in enumerate(prefixes):
            if prefix and opening.startswith(prefix):
                return title if k == 0 else candidates[k]
    return title


def _is_html(parsed, detail: dict | None) -> bool:
    """Atom says when a field is plain text. RSS doesn't, so treat its fields as HTML."""
    return not (parsed.version.startswith("atom") and (detail or {}).get("type") == "text/plain")


def _byline(parsed, entry) -> str | None:
    """Who the feed says wrote this very entry. In Atom that is the feed's author when the entry names none and
    isn't copied from another feed (RFC 4287, 4.2.1). RSS has no such rule, so an unsigned item there is nobody's.

    An address given for the author follows the name, since two writers can share a name.
    """
    by = entry if entry.get("author") or not parsed.version.startswith("atom") or "source" in entry else parsed.feed
    name, address = by.get("author"), (by.get("author_detail") or {}).get("href")
    return f"{name} <{address}>" if name and address else name or None


class TooMuch(Exception):
    """This feed would take the parser too long, or too much memory."""


_find_email_address, _start_tag, _add_tag, _feed_html = _FeedParserMixin._sync_author_detail, _FeedParserMixin.unknown_starttag, _FeedParserMixin._add_tag, _BaseHTMLProcessor.feed
# As feedparser's, but each part keeps what it matched, so that Python doesn't remember every step of a long tag.
_TAG_END = re.compile(r"""((?:[^'"<>]++|"[^"]*+"(?=>|/|\s|\w+=)|'[^']*+'(?=>|/|\s|\w+=))*+(?=[<>])|.*?(?=[<>]))""")


class _TagEnd:
    """Where a tag ends, for the parser of HTML."""

    def search(self, text: str, start: int = 0) -> EndBracketMatch | None:
        found = _TAG_END.match(text, start)
        if found and found.end() - start > LONG_TAG and len(_ATTRIBUTE.findall(text, start, found.end())) > MAX_ATTRIBUTES:
            raise TooMuch
        return EndBracketMatch(found) if found else None


def _sync_author_detail(self, key: str = "author") -> None:
    context = self._get_context()
    name = context.get(key) or ""
    limit = MAX_NAME_WITH_ADDRESS if "@" in name else MAX_NAME
    if len(name) > limit:
        name = context[key] = name[:limit]
    if name and "@" not in name and not context.get(f"{key}s", [{}])[-1]:
        context.setdefault(f"{key}s", [feedparser.FeedParserDict()])[-1]["name"] = name  # there is no address to look for
        context.setdefault(f"{key}_detail", context[f"{key}s"][-1])
        return
    _find_email_address(self, key)


def _unknown_starttag(self, tag, attrs):
    if len(self.elementstack) > MAX_DEPTH:
        raise TooMuch
    return _start_tag(self, tag, attrs)


def _add_category(self, term, scheme, label) -> None:
    if len(self._get_context().get("tags", ())) < MAX_CATEGORIES:  # each is compared with all before it
        _add_tag(self, term, scheme, label)


def _check_and_feed(self, data: str) -> None:
    """All HTML and broken XML comes by here, decoded."""
    if data.count("<") > MAX_TAGS or data.count("&") > MAX_ENTITIES or data.count("<!--") > MAX_REPEATED:
        raise TooMuch
    _feed_html(self, data)


def _parse_comment(self, i: int, report: int = 1) -> int:
    """As feedparser's, which searches the rest of the text for an end again for every comment, and from every "--" in one."""
    if getattr(self, "unclosed_in", None) is not self.rawdata:
        end = super(_HTMLSanitizer, self).parse_comment(i, report)
        if end >= 0:
            return end
        self.unclosed_in = self.rawdata  # so no later comment ends either
    dashes = self.rawdata.find("--", i + 4)
    close = self.rawdata.find(">", dashes + 2) if dashes >= 0 else -1
    return close + 1 if close >= 0 else len(self.rawdata)


# feedparser has no settings for these.
sgmllib.endbracket = _TagEnd()
_BaseHTMLProcessor.feed = _check_and_feed
_FeedParserMixin._sync_author_detail = _sync_author_detail
_FeedParserMixin.unknown_starttag = _unknown_starttag
_FeedParserMixin._add_tag = _add_category
_HTMLSanitizer.parse_comment = _parse_comment
_HTMLSanitizer.sanitize_style = lambda self, style: ""  # slow on a long one, and only the text of a post is used


def _decode(body: bytes, content_type: str) -> bytes:
    """The feed as UTF-8, in the encoding that feedparser would choose."""
    if wide := next((name for start, name in _WIDE if body.startswith(start)), None):
        text = body.decode(wide, "replace").removeprefix("\ufeff")
        body, content_type = re.sub(r"^<\?xml[^>]*>", "", text).encode("utf-8", "replace"), "application/xml; charset=utf-8"
    # feedparser looks for the encoding again from every quote in the first line, so that line has to end soon.
    start = body[:MAX_DECLARATION].removeprefix(codecs.BOM_UTF8)
    if start.startswith(b"<?"):
        end = body.find(b">", 0, MAX_DECLARATION) + 1
        if not end:
            raise TooMuch
        body = body[:end] + b"\n" + body[end:]
    return convert_to_utf8({"content-type": content_type}, body, {})


def _check_size(text: bytes) -> None:
    """Refuse what would take too long before it is parsed. ``text`` is UTF-8."""
    if text.count(b"<") > MAX_TAGS or sum(1 for _ in _ENTRY.finditer(text)) > MAX_ENTRIES:
        raise TooMuch
    first = re.search(rb"<\w", text)
    head = text[:first.start()] if first else text
    if sum(len(m[0]) ** 2 for m in re.finditer(rb"\s{2,}", head)) + head.count(b"<!") * len(head) > MAX_HEAD_STEPS:
        raise TooMuch
    if any(m.end() - m.start() > LONG_TAG and len(_QUOTED.findall(m[0])) > MAX_ATTRIBUTES for m in _TAG.finditer(text)):
        raise TooMuch
    if text.count(b"&") > 2 * MAX_ENTITIES:  # escaped HTML has two or more to a tag, and undoing them takes memory
        raise TooMuch
    markup = html.unescape(text.decode("utf-8", "replace"))
    if markup.count("<") > MAX_TAGS or markup.count("<!--") > MAX_REPEATED or markup.count("xmlns") > MAX_REPEATED:
        raise TooMuch


def parse_feed(body: bytes, feed_url: str, *, source: str | None = None, max_items: int = 50, content_type: str | None = None) -> RetrievalResult:
    """``feed_url`` is where the body came from, after redirects. ``source`` is the
    configured URL that posts are filed under, so a feed that moves keeps its posts."""
    source = source or feed_url
    # Many sites answer any address with an ordinary web page, and feedparser needs a lot of memory for a big one.
    plain = body.replace(b"\0", b"") if b"\0" in body else body  # UTF-16 has a zero in every letter
    if not _FEED_ROOT.search(plain):
        return RetrievalResult(errors=[SourceError(provider="rss", message="unparseable feed: not RSS or Atom")])
    if sum(1 for _ in _ENTRY.finditer(body)) > MAX_ENTRIES:
        return RetrievalResult(errors=[SourceError(provider="rss", message=f"feed has more than {MAX_ENTRIES} entries")])
    # Decoded first, as feedparser would, since an encoding can hide what is in a feed.
    try:
        text = _decode(body, _xml_content_type(content_type))
        _check_size(text)
        # Pass a stream, never raw bytes: feedparser may treat a bytes/str argument
        # as a filename or URL. Content-Location gives relative links a base URL.
        parsed = feedparser.parse(
            io.BytesIO(text),
            sanitize_html=True,
            resolve_relative_uris=True,
            response_headers={"content-location": feed_url, "content-type": "application/xml; charset=utf-8"},
        )
    except TooMuch:
        return RetrievalResult(errors=[SourceError(provider="rss", message="feed has far more markup than an ordinary one")])
    if parsed.bozo and not parsed.entries:
        return RetrievalResult(
            errors=[SourceError(provider="rss", message=f"unparseable feed: {parsed.bozo_exception!r}")]
        )
    publisher = _feed_person(parsed, feed_url)
    items: list[Item] = []
    skipped = 0
    for entry in parsed.entries[:max_items]:
        link = entry.get("link")
        if not link:
            continue
        # Per-entry author: keep the name, but reuse the publication's links.
        # A multi-author blog shares one home page; never invent per-author accounts.
        author = publisher
        if entry.get("author") and publisher and entry.get("author") != publisher.display_name:
            author = publisher.model_copy(update={"display_name": entry["author"]})
        detail = entry["content"][0] if entry.get("content") else None
        if not detail or not detail.get("value"):
            detail = entry.get("summary_detail")
        content = detail.get("value") if detail else entry.get("summary")
        try:
            item = Item(
                provider=publisher.provider if publisher else "rss",
                external_id=item_id(source, entry.get("id"), link),
                canonical_url=link,
                title=without_revision_note(entry.get("title"), entry.get("id"), content),
                content=content,
                title_is_html=_is_html(parsed, entry.get("title_detail")),
                content_is_html=_is_html(parsed, detail),
                published_at=_dt(entry.get("published_parsed") or entry.get("updated_parsed")),
                author=author,
                byline=_byline(parsed, entry),
                source_url=source,
            )
        except ValidationError:
            skipped += 1  # e.g. a mailto: or javascript: link; skip the entry, keep the feed
            continue
        items.append(item)
    errors = [SourceError(provider="rss", message=f"{feed_url}: skipped {skipped} entries with invalid links")] if skipped else []
    return RetrievalResult(items=items, people=[publisher] if publisher else [], errors=errors, feed_title=" ".join(html_to_text(parsed.feed.get("title")).split()) or None)


class RssAdapter:
    provider = "rss"
    capabilities = {"poll_feed"}

    def __init__(self, fetcher: Fetcher):
        self.fetcher = fetcher

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        if not request.source:
            return RetrievalResult(errors=[SourceError(provider="rss", message="no feed URL")])
        problem = check_public_url(request.source)
        if problem:
            return RetrievalResult(errors=[SourceError(provider="rss", message=problem)])
        try:
            resp = await self.fetcher.request("GET", request.source, headers={"Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"})
        except Exception as exc:  # network errors are source errors, not crashes
            return RetrievalResult(
                errors=[SourceError(provider="rss", message=str(exc) or type(exc).__name__, retryable=not isinstance(exc, (ResponseTooLarge, UnsafeRedirect)))],
                usage=Usage(requests=1),
            )
        if resp.status >= 400:
            return RetrievalResult(
                errors=[SourceError(provider="rss", message=f"HTTP {resp.status}", retryable=resp.status >= 500)],
                usage=Usage(requests=1),
            )
        try:
            result = parse_feed(resp.body, resp.url or request.source, source=request.source, max_items=request.max_results, content_type=resp.headers.get("content-type"))
        except Exception as exc:  # one bad feed must not abort an edition
            return RetrievalResult(
                errors=[SourceError(provider="rss", message=f"{request.source}: could not normalize feed: {exc!r}"[:300])],
                usage=Usage(requests=1),
            )
        result.usage = Usage(requests=1)
        return result


_URL = TypeAdapter(HttpUrl)


def feed_address(line: str) -> str:
    """The address as it is saved. Raises ValueError if it can't be one."""
    url = line if "://" in line else f"https://{line}"
    try:
        url = str(_URL.validate_python(url))
    except ValidationError:
        raise ValueError(f"“{url}” isn’t a web address.") from None
    if check_public_url(url):
        raise ValueError(f"“{url}” can’t be used, because it isn’t a public web address.")
    return url


RSS = SourceType(
    name="rss", connect=lambda fetcher, settings: RssAdapter(fetcher),
    field="rss", label="Feeds", hint="RSS or Atom feed addresses, one per line.", rows=8, limit=40, clean=feed_address,
    kept_as=lambda urls: urls,
)
