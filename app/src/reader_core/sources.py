"""The kinds of source a topic can have. A new one goes in this list, and nowhere else."""

from __future__ import annotations

from .bluesky import BLUESKY
from .rss import RSS
from .source_type import SourceType
from .text import name_only

SOURCES: dict[str, SourceType] = {t.name: t for t in (RSS, BLUESKY)}  # in the order of the topic form


def network(provider: str) -> str | None:
    """The social network a post is from, if it is from one."""
    return SOURCES[provider].network if provider in SOURCES else None


def author_shown(post: dict) -> str:
    """The author's name for people to read. Empty if there is none. On a social network it is what they call themselves, whatever is in it."""
    return (post["author_name"] or "") if network(post["provider"]) else name_only(post["author_name"])
