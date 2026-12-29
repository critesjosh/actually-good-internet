"""A topic's latest editions as RSS, for any feed reader.

Whoever has the address can read it without signing in, so it holds less than the pages:
no "why it's here", which can give away the reader's profile, nothing from feeds that may be
private, and Bluesky posts only as links, since their authors may not want them shown elsewhere. That
goes for the title of a link card too, which the post's author can write.
"""

from __future__ import annotations

from datetime import datetime
from email.utils import format_datetime
from xml.etree import ElementTree as ET

from .feeds import FeedSpec
from .sources import author_shown, network
from .text import excerpt, site_of
from .topic_file import NOT_XML, looks_private
from .web_app import APP_NAME

EDITIONS = 7
EXCERPT_CHARS = 420  # of an article
_DC = "http://purl.org/dc/elements/1.1/"
ET.register_namespace("dc", _DC)


def _add(parent: ET.Element, tag: str, text: str, **attributes: str) -> None:
    ET.SubElement(parent, tag, attributes).text = NOT_XML.sub("", text)


def to_rss(topic: FeedSpec, items: list[dict], home: str) -> str:
    """``items`` are posts with the time their edition came out, newest first. ``home`` is the topic's page."""
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    _add(channel, "title", topic.name)
    _add(channel, "link", home)
    _add(channel, "description", f"Posts picked daily for “{topic.name}” by {APP_NAME}")
    first = {i["id"]: i for i in items}  # a post in two editions keeps its earlier date, so it isn't new again
    for i in items:
        if i is not first[i["id"]] or i["removed_at"] or looks_private(i["source"]):
            continue
        social, site = network(i["provider"]), site_of(i["url"]) or i["url"]
        author = author_shown(i) or site
        if social:
            title, text = f"{author} on {social}", f"Links to {site_of(i['linked_url']) or 'a page'}" if i["linked_url"] else ""
        else:
            title, text = i["title"] or excerpt(i["body"], 80) or site, excerpt(i["body"], EXCERPT_CHARS)
        item = ET.SubElement(channel, "item")
        _add(item, "title", title)
        _add(item, "link", i["url"])
        _add(item, "guid", i["id"], isPermaLink="false")
        _add(item, "pubDate", format_datetime(datetime.fromisoformat(i["edition_at"])))
        _add(item, f"{{{_DC}}}creator", author)
        if text:
            _add(item, "description", text.replace("&", "&amp;").replace("<", "&lt;"))  # readers take this as HTML
    return ET.tostring(root, encoding="unicode", xml_declaration=True)
