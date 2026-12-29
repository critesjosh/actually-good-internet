"""The five formats that the app's parts share. docs/formats.md explains them.

A part can be replaced as long as it reads and writes these. Topics and posts
are the models the code already uses. The other three describe rows as the
database returns them, column by column, and tests/test_formats.py checks them against what the app really writes.

    uv run python -m reader_core.formats > ../../docs/formats.schema.json
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

from .feeds import TOPIC_VERSION, FeedSpec
from .models import Item


Flag = Literal[0, 1]  # SQLite has no booleans


class Score(BaseModel):
    """How well one post fits one topic, and what said so. A row of `judgments`."""

    feed_id: str  # the topic
    spec_hash: str  # what the topic (and the profile) asked for at the time
    post_id: str
    score: float = Field(ge=0, le=1)
    exploratory: Flag
    reason: str | None
    model: str  # as asked for; empty for scores from before this was kept
    prompt: str  # ranking.prompt_id; empty likewise
    judged_at: str


class EditionItem(BaseModel):
    """A row of `edition_items`."""

    edition_id: str
    rank: int = Field(ge=1)
    post_id: str
    exploratory: Flag
    score: float  # above 1 is possible in keyword editions
    reason: str | None


class Edition(BaseModel):
    """One topic's posts for one day, in order. The choice and order never change once published. A row of `editions` with its items."""

    id: str
    feed_id: str
    edition_date: str  # UTC
    published_at: str
    ranker: Literal["llm", "keyword"]
    notes: dict  # sources that failed and other problems, for the foot of the page
    items: list[EditionItem] = Field(min_length=1)


class TopicChange(BaseModel):
    """One line to put in or take out of a topic, and what the reader decided. A row of `topic_changes`."""

    id: str
    feed_id: str
    comment: str
    field: Literal["focus", "deprioritize", "bluesky_queries"]
    old: str  # line to take out, or ""
    new: str  # line to put in, or ""
    position: int  # where the line taken out was, so undoing puts it back there
    why: str
    state: Literal["pending", "accepted", "dismissed", "undone"]
    accepted_nr: int  # order of accepting, since undoing depends on it; 0 until then
    created_at: str
    decided_at: str


# Raise a version when something that reads the old shape would break: a field
# removed, renamed or given another meaning. A new optional field doesn't need it.
FORMATS: dict[str, tuple[int, type[BaseModel]]] = {
    "topic": (TOPIC_VERSION, FeedSpec),
    "post": (1, Item),
    "score": (1, Score),
    "edition": (1, Edition),
    "topic_change": (1, TopicChange),
}


def schemas() -> dict:
    """Every format as JSON Schema, with its version."""
    out = {name: {"version": version, "schema": model.model_json_schema()} for name, (version, model) in FORMATS.items()}
    out["topic"]["schema"]["properties"].pop("about_reader")  # the profile, filled in for a run and never part of a topic
    return out


if __name__ == "__main__":
    print(json.dumps(schemas(), indent=2, ensure_ascii=False))
