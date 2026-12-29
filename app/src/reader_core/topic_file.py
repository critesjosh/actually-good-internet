"""A topic as a file to keep, send to someone or open again, and its feeds as OPML for other feed readers.

Opening a file only fills in the topic form. Nothing is saved until the reader sends that.
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree as ET

from pydantic import ValidationError

from .feeds import TOPIC_VERSION, FeedSpec
from .rss import RSS
from .safe_json import read_json
from .sources import SOURCES
from .text import site_of
from .topic_form import form_values, new_id

MAX_FILE_BYTES = 200_000
MAX_LIST = 1000  # far more than a topic can hold, and little enough to read quickly
_KEY = re.compile(r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9]{20,}")  # a long run without the hyphens of a readable address
# What public feeds have after the "?": which kind of feed, or which part of a site. Never free text, or an agent could put what it read in there.
_HARMLESS = frozenset("alt atom author blog cat category cid feed format hl jc lang language limit locale max-results order orderby page paged post_type redirect rss section sort subject tag type utm_campaign utm_medium utm_source".split())
_PLAIN = re.compile(r"-?\d{1,6}|[A-Za-z_-]{0,20}\d{0,2}")  # a word or a short number
_CHANNEL = re.compile(r"UC[\w-]{22}", re.ASCII)  # a YouTube channel, which is as public as its page
NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_NOT_OURS = "This isn’t a topic file or an OPML file."
_IN_FORM = {"version", "id", "name", "intention", "focus", "deprioritize", "sources", "language"}


def file_id(topic: FeedSpec) -> str:
    """An ID from the name it has now, since the topic's own ID keeps its first name."""
    return new_id(topic.name, set())


def looks_private(url: str) -> bool:
    """Whether something in the address could be a key to a paid or private feed, like the one of our own
    edition feeds. Anything after a "?" could be one, unless it's known not to be. A guess: it can't tell a key that looks like words, or one the feed only redirects to."""
    parts = urlsplit(url)
    return bool(not _harmless(parts.hostname, parts.query) or parts.username or parts.password or any(_KEY.fullmatch(p.partition(".")[0]) for p in parts.path.split("/")))


def _harmless(host: str | None, query: str) -> bool:
    return all(
        name == "channel_id" and host in ("www.youtube.com", "youtube.com") and _CHANNEL.fullmatch(value) or name.lower() in _HARMLESS and _PLAIN.fullmatch(value)
        for name, value in parse_qsl(query, keep_blank_values=True)
    )


def maybe_private(topic: FeedSpec) -> list[str]:
    return [u for u in topic.listed(RSS.name) if looks_private(u)]


def to_json(topic: FeedSpec) -> str:
    """The shared topic format, as in docs/formats.md. It never holds the reader's profile."""
    return json.dumps({**topic.model_dump(mode="json"), "id": file_id(topic)}, indent=2, ensure_ascii=False) + "\n"


def to_opml(topic: FeedSpec) -> str:
    name = NOT_XML.sub("", topic.name)
    root = ET.Element("opml", version="2.0")
    ET.SubElement(ET.SubElement(root, "head"), "title").text = name
    group = ET.SubElement(ET.SubElement(root, "body"), "outline", text=name)
    for url in topic.listed(RSS.name):
        ET.SubElement(group, "outline", type="rss", text=site_of(url) or url, xmlUrl=url)
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"


def read_file(data: bytes) -> tuple[dict[str, str], str]:
    """What a file puts in the topic form, and a line to show above it. Raises ValueError with what is wrong."""
    try:
        text = data.decode(_encoding(data)).strip()
        values, note = _from_opml(text) if text.startswith("<") else _from_json(text)
        "".join(values.values()).encode()  # half a character, which JSON can hold, can't be shown on a page
    except (UnicodeError, LookupError):
        raise ValueError(_NOT_OURS) from None
    return values, note


def _encoding(data: bytes) -> str:
    """UTF-8 unless the file says otherwise, as XML files can."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    declared = re.match(rb"""\s*<\?xml[^>]*?encoding=["']([\w.-]+)["']""", data)
    name = declared[1].decode() if declared else "utf-8"
    return "utf-8-sig" if name.lower() in ("utf-8", "utf8") else name


def _from_json(text: str) -> tuple[dict[str, str], str]:
    try:
        raw = read_json(text)
    except ValueError:
        raise ValueError(_NOT_OURS) from None
    if not isinstance(raw, dict):
        raise ValueError(_NOT_OURS)
    if raw.get("version", 1) not in range(1, TOPIC_VERSION + 1):
        raise ValueError("This topic file is from a version of the app that this one can’t read.")
    if any(isinstance(v, list) and len(v) > MAX_LIST for v in raw.values()):
        raise ValueError("This topic file holds too much for one topic.")
    try:
        topic = FeedSpec.model_validate({**raw, "id": "file"})  # it gets its own ID when it is added
    except ValidationError as exc:
        where = ", ".join(dict.fromkeys(str(e["loc"][0]) if e["loc"] else "sources" for e in exc.errors()))
        raise ValueError(f"This topic file has a problem in: {where}.") from None
    except (TypeError, AttributeError):  # something else where a version 1 topic has a list
        raise ValueError(_NOT_OURS) from None
    note = "This is the topic from your file. Change anything, then add it."
    if unknown := sorted({s.type for s in topic.sources if s.type not in SOURCES}):
        note += f" Left out, because this app can’t read them: sources of type {', '.join(unknown)}."
    if topic.model_dump(exclude=_IN_FORM) != FeedSpec(id="file", name="x", intention="xxx").model_dump(exclude=_IN_FORM):
        note += " Settings that aren’t in the form, like the edition size, are not taken over."
    return form_values(topic), note


def _from_opml(text: str) -> tuple[dict[str, str], str]:
    if "<!DOCTYPE" in text or "<!ENTITY" in text:  # nothing OPML needs, and a way to make a small file huge
        raise ValueError(_NOT_OURS)
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, RecursionError):
        raise ValueError(_NOT_OURS) from None
    if root.tag != "opml":
        raise ValueError(_NOT_OURS)
    urls, bad = [], 0
    for outline in root.iter("outline"):
        if address := (outline.get("xmlUrl") or "").strip():
            try:
                urls.append(RSS.clean(address))
            except ValueError:
                bad += 1
    urls = list(dict.fromkeys(urls))
    if not urls:
        raise ValueError("There are no feeds in this file.")
    note = "These are the feeds from your file. Say what you want from them, then add the topic."
    if len(urls) > RSS.limit:
        note += f" A topic can have {RSS.limit} feeds, so only the first {RSS.limit} of {len(urls)} are here."
    if bad:
        note += f" {bad} left out, because the address can’t be used."
    title = " ".join((root.findtext("head/title") or "").split())[:80]
    return {"name": title, RSS.field: "\n".join(urls[: RSS.limit])}, note
