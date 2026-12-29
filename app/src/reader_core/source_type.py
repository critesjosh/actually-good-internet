"""What a kind of source has to say about itself, so the rest of the app needs to know nothing else about it.

To add one, write a file like rss.py: an adapter that turns whatever the source
gives into Items, and a SourceType that describes it. Then list that in sources.py.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from .http import Fetcher
from .models import RetrievalRequest, RetrievalResult

MAX_SEARCH_CHARS = 100

Settings = Callable[[str], str | None]  # looks up a key or other setting by name, None when it isn't set


class SourceAdapter(Protocol):
    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        """Posts for one line of a topic. Problems go in ``errors``; raising only costs that line.

        Each Item needs an ``external_id`` that no other source could use, and a ``source_url`` as in ``SourceType.kept_as``.
        """

    # Only for a type with ``finds_removed``:
    # async def missing(self, ids: list[str]) -> tuple[list[str], list[str]]: (posts it got an answer about, those of them that are gone)


def search_words(line: str) -> str:
    if len(line) > MAX_SEARCH_CHARS:
        raise ValueError(f"“{line[:40]}…” is too long. Use at most {MAX_SEARCH_CHARS} characters a line.")
    return line


@dataclass(frozen=True)
class SourceType:
    name: str  # as saved in topics. ``network`` and ``finds_removed`` cover posts with this as their Item.provider
    connect: Callable[[Fetcher, Settings], SourceAdapter]
    # The box in the topic form, with one source per line.
    field: str  # also what a topic change calls this list
    label: str
    hint: str
    rows: int
    limit: int  # lines per topic
    clean: Callable[[str], str]  # a line as it is saved. Raises ValueError with what to tell the reader
    # Item.source_url of the posts that count while these lines are in a topic. Others stop appearing.
    # No other type may use the same ones, so start them with the name of the type.
    kept_as: Callable[[Sequence[str]], Sequence[str]]
    searches: bool = False  # lines are words to search for, not addresses
    per_step: int | None = 5  # lines fetched in one Workflow step. None for all, when they share a login
    network: str | None = None  # name of a social network, whose posts are short and have no titles
    finds_removed: bool = False  # the adapter can tell which posts are gone
