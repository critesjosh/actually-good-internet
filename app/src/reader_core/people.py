"""Turn whatever an RSS feed or a web page tells us about an author into profile links.

RSS rarely names a usable account. The rules, in priority order:

1. A Bluesky account the author has published themselves (rel="me" link, a
   bsky.app profile URL on their site, or a Bluesky handle that *is* their
   domain). This is the only kind of link that lets the user actually talk to them.
2. The author's personal site: the feed's home page link, or an Atom <author><uri>.
3. A Substack publication (or a substack.com/@handle profile when the page links one).

We never guess a Bluesky account from a matching display name.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from .models import ProfileLink, ProfileLinkKind
from .text import BoundedParser

_KIND_ORDER = [
    ProfileLinkKind.BLUESKY,
    ProfileLinkKind.PERSONAL_SITE,
    ProfileLinkKind.SUBSTACK,
    ProfileLinkKind.MASTODON,
    ProfileLinkKind.OTHER,
]

_BSKY_PROFILE = re.compile(r"^https://bsky\.app/profile/([^/?#]+)/?$", re.I)
_SUBSTACK_PROFILE = re.compile(r"^https://substack\.com/@([A-Za-z0-9_\-]+)/?$", re.I)
_MASTODON_PROFILE = re.compile(r"^https://[^/]+/@[A-Za-z0-9_]+/?$")


def normalize_url(url: str) -> str:
    """Lower-case scheme/host, drop fragments and trailing slash. Used as a person key."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower() or "https", parts.netloc.lower(), path, parts.query, ""))


def is_substack_host(url: str) -> bool:
    host = urlsplit(url).netloc.lower()
    return host == "substack.com" or host.endswith(".substack.com")


def looks_like_substack_feed(feed_url: str, generator: str | None, image_url: str | None) -> bool:
    """Substack publications on custom domains still announce themselves."""
    if is_substack_host(feed_url):
        return True
    if generator and "substack" in generator.lower():
        return True
    return bool(image_url and "substackcdn.com" in image_url)


def classify(url: str) -> ProfileLinkKind:
    if _BSKY_PROFILE.match(url):
        return ProfileLinkKind.BLUESKY
    if _SUBSTACK_PROFILE.match(url) or is_substack_host(url):
        return ProfileLinkKind.SUBSTACK
    if _MASTODON_PROFILE.match(url):
        return ProfileLinkKind.MASTODON
    return ProfileLinkKind.OTHER


def rank_links(links: list[ProfileLink]) -> list[ProfileLink]:
    """Dedupe by URL and sort best-first."""
    seen: dict[str, ProfileLink] = {}
    for link in links:
        key = normalize_url(str(link.url))
        if key not in seen:
            seen[key] = link
    return sorted(seen.values(), key=lambda l: _KIND_ORDER.index(l.kind))


def bluesky_handle_is_domain_of(handle: str, site_url: str) -> bool:
    """A handle like ``jay.example.com`` proves ownership of that domain via DNS/.well-known."""
    host = urlsplit(site_url).netloc.lower().removeprefix("www.")
    h = handle.lower().lstrip("@")
    return not h.endswith(".bsky.social") and (host == h or host.endswith("." + h))


# Untrusted pages: enough for any real one, and a page of tiny links can't fill the memory.
MAX_LINKS_READ = 1000  # of each kind
MAX_URL_CHARS = 2000


class _LinkParser(BoundedParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.rel_me: list[str] = []
        self.feeds: list[tuple[str, str | None]] = []  # (url, title)
        self.anchors: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in ("a", "link") or (tag == "a" and len(self.anchors) >= MAX_LINKS_READ):
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        rel = set(a.get("rel", "").lower().split())
        href = a.get("href")
        if not href:
            return
        try:
            absolute = urljoin(self.base_url, href)
        except ValueError:  # one malformed link must not lose the page's others
            return
        if len(absolute) > MAX_URL_CHARS or not absolute.startswith(("http://", "https://")):
            return
        if "me" in rel and len(self.rel_me) < MAX_LINKS_READ:
            self.rel_me.append(absolute)
        if tag == "link" and "alternate" in rel and len(self.feeds) < MAX_LINKS_READ:
            typ = a.get("type", "").lower()
            if typ in ("application/rss+xml", "application/atom+xml", "application/feed+json"):
                self.feeds.append((absolute, a.get("title") or None))
        if tag == "a":
            self.anchors.append(absolute)


def parse_page_links(html: str, base_url: str) -> _LinkParser:
    p = _LinkParser(base_url)
    p.feed(html)
    return p


def links_from_personal_page(html: str, page_url: str) -> list[ProfileLink]:
    """Profile links an author publishes about themselves on their own page.

    rel="me" links are explicit identity claims. Plain anchors to a bsky.app or
    substack.com/@ profile are accepted too, but marked as weaker evidence.
    """
    parsed = parse_page_links(html, page_url)
    links: list[ProfileLink] = [
        ProfileLink(kind=ProfileLinkKind.PERSONAL_SITE, url=page_url, evidence="feed home page")
    ]
    for url in parsed.rel_me:
        links.append(ProfileLink(kind=classify(url), url=url, evidence='rel="me" on author site'))
    for url in parsed.anchors:
        kind = classify(url)
        if kind in (ProfileLinkKind.BLUESKY,) or _SUBSTACK_PROFILE.match(url):
            links.append(ProfileLink(kind=kind, url=url, evidence="profile link on author site"))
    return rank_links(links)
