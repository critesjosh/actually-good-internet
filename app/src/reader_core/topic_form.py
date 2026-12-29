"""The topic form: read what was typed into a FeedSpec, or say what to fix."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import NamedTuple

from pydantic import ValidationError

from .feeds import FeedSpec
from .ranking import MAX_TERM_CHARS
from .rss import RSS
from .source_type import SourceType
from .sources import SOURCES


class Box(NamedTuple):
    """One box of the form. The names of the first four are FeedSpec's."""

    name: str
    label: str
    hint: str
    rows: int  # 0 for a one-line box


def boxes() -> list[Box]:
    """The form from top to bottom, with a box for each type of source."""
    favorites = Box("favorites", "Favorite feeds", "Optional. Repeat any of the feeds above here to have more of their posts considered.", 2)
    sources = [box for t in SOURCES.values() for box in [Box(t.field, t.label, t.hint, t.rows), *([favorites] if t is RSS else [])]]
    return [
        Box("name", "Name", "Shown as the tab.", 0),
        Box("intention", "What you want from it", "In your own words. Posts are ranked against this.", 3),
        Box("focus", "Look for", "Optional, one per line. For example: step-by-step guides", 4),
        Box("deprioritize", "Avoid", "Optional, one per line. For example: product ads", 4),
        *sources,
        Box("language", "Language of those posts", "Two-letter code, like en or es. The searches find only posts marked with it. Leave it empty for any language.", 0),
    ]


def label_of(field: str) -> str:
    return next((b.label for b in boxes() if b.name == field), field)


LANGUAGE = r"[a-z]{2}"  # what Bluesky filters its searches by


def new_id(name: str, taken: set[str]) -> str:
    """A short ID for the topic's address. It stays the same when the name changes."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:36].strip("-") or "topic"
    n, topic_id = 1, base
    while topic_id in taken:
        n += 1
        topic_id = f"{base}-{n}"
    return topic_id


def version_of(topic: FeedSpec) -> str:
    """Changes with anything in the topic, so a form can tell that it was opened before another edit."""
    return hashlib.sha256(topic.model_dump_json().encode()).hexdigest()[:16]


def form_values(topic: FeedSpec) -> dict[str, str]:
    """The topic as form fields, with lists one entry per line."""
    return {
        "name": topic.name, "intention": topic.intention, "language": topic.language,
        **{k: "\n".join(topic.lines(k)) for k in ("focus", "deprioritize", *(t.field for t in SOURCES.values()))},
        "favorites": "\n".join(s.value for s in topic.sources if s.favorite and s.type == RSS.name),
    }


def _lines(text: str) -> list[str]:
    return list(dict.fromkeys(line for raw in text.splitlines() if (line := " ".join(raw.split()))))


def _message(error: dict) -> str:
    field = error["loc"][0]
    label, limit = label_of(str(field)), error.get("ctx") or {}
    if error["type"] == "too_long":
        return f"{label}: use at most {limit['max_length']} lines."
    if error["type"] == "string_too_long":
        return f"{label}: use at most {limit['max_length']} characters."
    if error["type"] == "string_too_short":
        return f"{label}: this can’t be empty." if not error["input"] else f"{label}: write at least {limit['min_length']} characters."
    return f"{label}: {error['msg']}."


def read_topic(values: dict[str, str], base: dict, other_names: set[str]) -> tuple[FeedSpec | None, list[str]]:
    """The topic, or None and what to fix.

    ``base`` holds what the form doesn't show: the ID, and an existing topic's
    other settings, including sources of a type
    we don't have. A source type with nothing listed is switched off, so its older
    posts stop appearing too.
    """
    name = " ".join(values.get("name", "").split())
    wants = {k: _lines(values.get(k, "")) for k in ("focus", "deprioritize")}
    problems: list[str] = []

    def clean(t: SourceType, label: str, field: str) -> list[str]:
        out = []
        for line in _lines(values.get(field, "")):
            try:
                out.append(t.clean(line))
            except ValueError as exc:
                problems.append(f"{label}: {exc}")
        return list(dict.fromkeys(out))

    sources: list[dict] = []
    before = base.get("sources", [])
    for t in SOURCES.values():
        lines = clean(t, t.label, t.field)
        if len(lines) > t.limit:
            problems.append(f"{t.label}: use at most {t.limit} lines.")
        favorites = clean(t, label_of("favorites"), "favorites") if t is RSS else [s["value"] for s in before if s["type"] == t.name and s["favorite"]]
        problems += [f"Favorite feeds: “{u}” isn’t in the Feeds list. Add it there too." for u in favorites if t is RSS and u not in lines]
        sources += [{"type": t.name, "value": line, "favorite": line in favorites} for line in lines]
    unknown = [s for s in before if s["type"] not in SOURCES]
    if not unknown and not any(_lines(values.get(t.field, "")) for t in SOURCES.values()):
        problems.append("Add at least one feed or one search, so there is somewhere to find posts.")
    sources += unknown
    if "language" in values:
        base = {**base, "language": values["language"].strip().lower()}
        if base["language"] and not re.fullmatch(LANGUAGE, base["language"], re.ASCII):
            problems.append(f"{label_of('language')}: use a two-letter code like en or es, or leave it empty.")
    try:
        topic = FeedSpec.model_validate({**base, "name": name, "intention": " ".join(values.get("intention", "").split()), **wants, "sources": sources})
    except ValidationError as exc:
        topic, problems = None, problems + [_message(e) for e in exc.errors()]
    if name.casefold() in {n.casefold() for n in other_names}:
        problems.append(f"Name: you already have a topic called “{name}”.")
    for k, lines in wants.items():
        problems += [f"{label_of(k)}: “{line[:40]}…” is too long. Use at most {MAX_TERM_CHARS} characters a line." for line in lines if len(line) > MAX_TERM_CHARS]
    return (None, problems) if problems else (topic, [])
