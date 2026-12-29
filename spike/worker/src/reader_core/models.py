"""Normalized schema shared by every source adapter."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl


class ProfileLinkKind(StrEnum):
    """What a link to a person points at, best first (see ``people.rank_links``)."""

    BLUESKY = "bluesky"          # a real account you can follow and talk to
    PERSONAL_SITE = "personal_site"  # the author's own site or blog home page
    SUBSTACK = "substack"        # Substack publication or @profile page
    MASTODON = "mastodon"
    OTHER = "other"


class ProfileLink(BaseModel):
    kind: ProfileLinkKind
    url: HttpUrl
    # Where the link came from, so the People view can show evidence.
    evidence: str


class Person(BaseModel):
    """A public author. Never merged with another person on name alone."""

    provider: str
    # Stable id inside the provider: a Bluesky DID, or a normalized site URL.
    external_id: str
    display_name: str | None = None
    handle: str | None = None
    bio: str | None = None
    links: list[ProfileLink] = Field(default_factory=list)

    @property
    def primary_link(self) -> ProfileLink | None:
        return self.links[0] if self.links else None


class Item(BaseModel):
    """One original post or article. ``content`` is the source's own text, never rewritten."""

    provider: str
    external_id: str
    canonical_url: HttpUrl
    title: str | None = None
    content: str | None = None  # source-provided text or excerpt, sanitized before display
    title_is_html: bool = False  # otherwise "<" in the text is the author's own character
    content_is_html: bool = False
    published_at: datetime | None = None
    author: Person | None = None
    byline: str | None = None  # who the feed says wrote this very post; ``author`` can be a stand-in
    linked_url: HttpUrl | None = None  # page a social post links to
    linked_title: str | None = None
    links: list[str] = Field(default_factory=list)  # other addresses the source marks as links in the text
    source_url: str | None = None  # feed URL, search query, or API endpoint it came from
    discovery: Literal["subscription", "search", "web_search", "directory"] = "subscription"


class RetrievalRequest(BaseModel):
    query: str | None = None
    source: str | None = None
    cursor: str | None = None
    max_results: int = Field(default=25, ge=1, le=100)
    since: datetime | None = None
    language: str | None = None


class SourceError(BaseModel):
    provider: str
    message: str
    retryable: bool = False


class Usage(BaseModel):
    requests: int = 0
    estimated_cost_usd: float = 0.0


class RetrievalResult(BaseModel):
    items: list[Item] = Field(default_factory=list)
    people: list[Person] = Field(default_factory=list)
    feed_title: str | None = None  # what a polled feed calls itself
    next_cursor: str | None = None
    errors: list[SourceError] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
