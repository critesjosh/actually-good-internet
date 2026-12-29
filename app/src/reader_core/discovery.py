"""Source discovery helpers: OPML directories and feed autodiscovery."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .people import parse_page_links


@dataclass(frozen=True)
class SuggestedSource:
    feed_url: str
    title: str | None
    site_url: str | None
    provenance: str  # e.g. "opml:kagi-smallweb", "autodiscovery:https://..."


def parse_opml(xml_text: str, provenance: str) -> list[SuggestedSource]:
    """Parse OPML (Kagi Small Web, blogs.hn, Blygger, any reader export).

    ElementTree in CPython doesn't resolve external entities, so XXE is not a
    concern here; we still refuse DOCTYPEs to stay safe across runtimes.
    """
    if "<!DOCTYPE" in xml_text[:2048].upper():
        raise ValueError("OPML with DOCTYPE rejected")
    root = ET.fromstring(xml_text)
    out: list[SuggestedSource] = []
    for node in root.iter("outline"):
        url = node.get("xmlUrl")
        if url:
            out.append(
                SuggestedSource(
                    feed_url=url.strip(),
                    title=node.get("title") or node.get("text"),
                    site_url=node.get("htmlUrl"),
                    provenance=provenance,
                )
            )
    return out


def parse_feed_list(text: str, provenance: str) -> list[SuggestedSource]:
    """Plain one-URL-per-line lists, e.g. kagisearch/smallweb smallweb.txt."""
    return [
        SuggestedSource(feed_url=line.strip(), title=None, site_url=None, provenance=provenance)
        for line in text.splitlines()
        if line.strip().startswith(("http://", "https://"))
    ]


def autodiscover_feeds(html: str, page_url: str) -> list[SuggestedSource]:
    """<link rel="alternate" type="application/rss+xml"> on a page found by web search."""
    parsed = parse_page_links(html, page_url)
    return [
        SuggestedSource(feed_url=u, title=t, site_url=page_url, provenance=f"autodiscovery:{page_url}")
        for u, t in parsed.feeds
    ]
