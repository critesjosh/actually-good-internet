"""What a topic ("feed") is, and the topics of the local command.

The site keeps its topics in the database, where they are edited, and never shows
FEEDS: only the local command (edition_cli) and the tests use them. The examples
that a new reader sees are in setup.py.

Changing the intention, focus or deprioritize list re-ranks posts for that feed,
and changing the reader's profile does for every feed. Changing sources does not.
"""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, Field, model_validator

from .sources import SOURCES

TOPIC_VERSION = 2  # of the format below. formats.py says when to raise it


class Source(BaseModel):
    """One place a topic gets posts from: one feed, or one search."""

    type: str = Field(pattern=r"^[a-z][a-z0-9-]*$")  # a name in SOURCES. Ones we don't have are kept and skipped
    value: str = Field(min_length=1)
    favorite: bool = False  # more of its posts are ranked


def _from_version_1(old: dict) -> list[dict]:
    """Version 1 had a list for each type, and ``sources`` said which of them were on."""
    favorites = {str(u) for u in old.get("favorites") or []}
    on = old.get("sources", ["rss", "bluesky"])
    return [{"type": name, "value": str(v), "favorite": name == "rss" and str(v) in favorites}
            for name, key in (("rss", "rss"), ("bluesky", "bluesky_queries")) if name in on for v in old.get(key) or [] if str(v).strip()]


class FeedSpec(BaseModel):
    version: int = TOPIC_VERSION
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    name: str = Field(min_length=1, max_length=80)
    intention: str = Field(min_length=3, max_length=500)
    focus: list[str] = Field(default_factory=list, max_length=10)
    deprioritize: list[str] = Field(default_factory=list, max_length=10)
    sources: list[Source] = Field(default_factory=list)
    language: str = "en"  # of the posts that searches look for
    edition_size: int = Field(default=15, ge=1, le=30)
    exploration_ratio: float = Field(default=1 / 3, ge=0, le=1)
    max_per_author: int = Field(default=2, ge=1)
    # Below these the slot stays empty. Starting points, to tune on real editions.
    min_score: float = 0.5
    min_exploratory_score: float = 0.4
    # The reader's profile as text, filled in for a run. Left out of every dump, so
    # it is never saved with a topic or shared as part of one.
    about_reader: str = Field(default="", exclude=True, repr=False)

    @model_validator(mode="before")
    @classmethod
    def _read_version_1(cls, data):
        if isinstance(data, dict) and (data.keys() & {"rss", "bluesky_queries", "favorites"} or any(isinstance(s, str) for s in data.get("sources") or [])):
            return {**{k: v for k, v in data.items() if k not in ("rss", "bluesky_queries", "favorites")}, "version": TOPIC_VERSION, "sources": _from_version_1(data)}
        return data

    @model_validator(mode="after")
    def _tidy_sources(self):
        """Spell each source as posts from it are kept. A bad one stays as it is, so it can't keep a saved topic from
        being read: the form refuses it, and fetching it fails by itself."""
        for s in self.sources:
            if s.type in SOURCES:
                try:
                    s.value = SOURCES[s.type].clean(s.value)
                except ValueError:
                    pass
        return self

    def listed(self, source_type: str) -> list[str]:
        return [s.value for s in self.sources if s.type == source_type]

    def lines(self, field: str) -> list[str]:
        """One of the lists that the form and topic changes work on, by the name they use for it."""
        name = next((t.name for t in SOURCES.values() if t.field == field), None)
        return self.listed(name) if name else getattr(self, field)

    @property
    def kept_as(self) -> list[str]:
        """Item.source_url of the posts that this topic can use."""
        return [k for t in SOURCES.values() for k in t.kept_as(self.listed(t.name))]

    @property
    def favorites_kept_as(self) -> list[str]:
        return [k for s in self.sources if s.favorite and s.type in SOURCES for k in SOURCES[s.type].kept_as([s.value])]

    @property
    def topic_hash(self) -> str:
        """Identifies the topic by what it asks for, whatever the profile says."""
        return self.model_copy(update={"about_reader": ""}).spec_hash

    @property
    def spec_hash(self) -> str:
        """Identifies what the model is asked to rank for: the topic, and the profile if there is one."""
        key = json.dumps([self.intention, self.focus, self.deprioritize] + ([self.about_reader] if self.about_reader else []))
        return hashlib.sha256(key.encode()).hexdigest()[:16]


def _feeds(*urls: str, favorites: tuple[str, ...] = ()) -> list[Source]:
    return [Source(type="rss", value=u, favorite=u in favorites) for u in urls]


def _bluesky(*searches: str) -> list[Source]:
    return [Source(type="bluesky", value=s) for s in searches]


FEEDS: list[FeedSpec] = [
    FeedSpec(
        id="ai-agents",
        name="Building AI agents",
        intention="Learn how to build production-grade AI agents, and find other developers doing this work",
        focus=["production case studies", "agent evaluations", "observability", "lessons from real deployments"],
        deprioritize=["generic hype", "vendor marketing and SEO roundups", "framework launch announcements"],
        sources=_feeds(
            "https://simonwillison.net/atom/everything/",
            "https://hamel.dev/index.xml",
            "https://eugeneyan.com/rss/",
            "https://huyenchip.com/feed.xml",
            "https://www.dbreunig.com/feed.xml",
            "https://ghuntley.com/rss/",
            "https://steipete.me/rss.xml",
            "https://lethain.com/feeds/",
            "https://sebastianraschka.com/rss_feed.xml",
            "https://lilianweng.github.io/index.xml",
            "https://www.latent.space/feed",
            "https://www.geoffreylitt.com/feed.xml",
            # From the Blygger directory (https://blygger.com/)
            "https://fieldnotes.rbgriggs.com/feed.xml",
            "https://thinking.drwip.com/blyg/feed.xml",
            "https://botference.com/blyg/feed.xml",
        ) + _bluesky("agent evals", "LLM observability", "AI agents in production", "building coding agents"),
    ),
    FeedSpec(
        id="philosophy",
        name="Philosophy",
        intention="Read thoughtful philosophy essays and long-running blogs, where an older post can be as good as a new one",
        focus=["original arguments", "close reading of primary texts", "history of philosophy", "ethics and philosophy of mind"],
        deprioritize=["self-help", "quote listicles", "academic job market and profession news", "event announcements"],
        sources=_feeds(
            "https://schwitzsplinters.blogspot.com/feeds/posts/default",
            "https://alexanderpruss.blogspot.com/feeds/posts/default",
            "https://branemrys.blogspot.com/feeds/posts/default",
            "https://loveofallwisdom.com/feed/",
            "https://indianphilosophyblog.org/feed/",
            "https://irishphilosophy.com/feed/",
            "https://joecarlsmith.com/rss.xml",
            "https://ksetiya.substack.com/feed",
            "https://axdouglas.substack.com/feed",
            "https://digressionsimpressions.substack.com/feed",
            "https://www.goodthoughts.blog/feed",
            "https://www.the-hinternet.com/feed",
            # From the Blygger directory (https://blygger.com/)
            "https://blyg.daveomeara.com/feed.xml",
        ) + _bluesky("philosophy essay", "philosophy of mind", "history of philosophy", "moral philosophy"),
    ),
    FeedSpec(
        id="protocols",
        name="Protocols",
        intention="Follow thinking about protocols: how shared rules and standards coordinate people, organizations and software, including the Blygger publishing protocol and its community",
        focus=["protocol design and governance", "protocols in society and institutions", "open and decentralized publishing", "essays about Blygger and where it is heading"],
        deprioritize=["routine release notes", "personal updates and photos", "bug reports", "cryptocurrency prices"],
        sources=_feeds(
            # Blygs, from the directory at https://blygger.com/
            "https://venkateshrao.com/blyg/feed.xml",  # creator of the Blygger protocol
            "https://blyg.blygger.org/feed.xml",  # the project itself: RFCs and design posts
            "https://blyg.protocol-institute.org/feed.xml",
            "https://protocolsforbusiness.com/blyg/feed.xml",
            "https://www.msweet.net/notes/feed.xml",  # long essays on protocols
            "https://blyg.aneeshsathe.com/feed.xml",  # maker of the Burrow client
            "https://blyg.bricolage.io/feed.xml",  # Kyle Mathews: verification, local-first sync
            "https://blyg.florianlohse.com/feed.xml",  # contributor to Blygger RFCs
            # Magazine
            "https://protocolized.summerofprotocols.com/feed",
            favorites=("https://venkateshrao.com/blyg/feed.xml",),
        ) + _bluesky("protocol design", "open protocols", "decentralized publishing", "AT Protocol governance"),
    ),
]
