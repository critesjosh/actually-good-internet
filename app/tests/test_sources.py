"""A new kind of source works everywhere once it is listed in sources.py."""

from datetime import datetime, timezone

import pytest

from reader_core.edition import Llm, check_removed, source_groups
from reader_core.edition_cli import build
from reader_core.feeds import FeedSpec, Source
from reader_core.models import Item, RetrievalResult
from reader_core.page import render_topic_form
from reader_core.source_type import SourceType, search_words
from reader_core.sources import SOURCES
from reader_core.store import Deployment
from reader_core.topic_form import form_values, read_topic

from .test_edition import DAY, SETTINGS, World, feed, store  # noqa: F401  (store is a fixture)


class Notes:
    """An adapter that needs a key and can tell which posts are gone."""

    gone: list[str] = []

    def __init__(self, key):
        self.key = key

    async def retrieve(self, request):
        assert self.key == "k"
        return RetrievalResult(items=[
            Item(external_id=f"note:{request.query}", provider="notes", canonical_url=f"https://notes.example/{request.query}", title=f"Note {request.query}", content="evals " * 60,
                 published_at=datetime(2026, 12, 20, tzinfo=timezone.utc), source_url=f"notes:{request.query}")])

    async def missing(self, ids):
        return ids, [i for i in ids if i in self.gone]


NOTES = SourceType(
    name="notes", connect=lambda fetcher, settings: Notes(settings("NOTES_KEY")),
    field="notes", label="Note searches", hint="One per line.", rows=2, limit=3, clean=search_words,
    kept_as=lambda lines: [f"notes:{line}" for line in lines], searches=True, per_step=2, finds_removed=True,
)


@pytest.fixture
def notes(monkeypatch):
    monkeypatch.setitem(SOURCES, "notes", NOTES)


async def run(store, f, world):
    return await build(store, f, DAY, world, lambda name: "k" if name == "NOTES_KEY" else SETTINGS(name), Llm(world, "K", "m"))


def with_notes(*lines: str) -> FeedSpec:
    f = feed()
    return f.model_copy(update={"sources": [*f.sources, *(Source(type="notes", value=line) for line in lines)]})


async def test_a_new_type_is_fetched_ranked_published_and_checked(store, notes, monkeypatch):
    f = with_notes("one", "two", "three")
    assert source_groups(f)[-2:] == [("notes", ["one", "two"]), ("notes", ["three"])]
    await run(store, f, World(a=1, b=1, posts=1))
    items = (await store.edition("t", DAY))["items"]
    assert {"notes:one", "notes:two", "notes:three", "https://a.example/feed", "app.bsky.feed.searchPosts"} <= {i["source"] for i in items}
    monkeypatch.setattr(Notes, "gone", ["note:one"])
    assert await check_removed(Deployment(store.db), World(), lambda name: "k") == 1
    assert [bool(r["removed_at"]) for r in await store.posts(["note:one", "note:two"])] == [True, False]


async def test_one_type_failing_its_check_does_not_stop_the_others(store, notes, monkeypatch):
    await run(store, with_notes("one"), World(posts=1))

    async def down(self, ids):
        raise ConnectionError("offline")

    monkeypatch.setattr("reader_core.bluesky.BlueskyAdapter.missing", down)
    monkeypatch.setattr(Notes, "gone", ["note:one"])
    with pytest.raises(ConnectionError):
        await check_removed(Deployment(store.db), World(), lambda name: "k")
    assert (await store.posts(["note:one"]))[0]["removed_at"]


def test_a_new_type_gets_its_own_box_in_the_form(notes):
    f = with_notes("one")
    values = form_values(f)
    assert values["notes"] == "one" and "Note searches" in render_topic_form([], values, topic=f)
    assert read_topic(values, f.model_dump(), set()) == (f, [])
    assert "Note searches: use at most 3 lines." in read_topic({**values, "notes": "a\nb\nc\nd"}, f.model_dump(), set())[1]
    only, problems = read_topic({"name": "N", "intention": "notes", "notes": "a"}, {"id": "n"}, set())
    assert not problems and [s.type for s in only.sources] == ["notes"]


@pytest.mark.parametrize("alone", [False, True])
def test_sources_of_a_type_we_do_not_have_are_kept_and_skipped(alone):
    f = with_notes("one")
    f.sources[-1].favorite = True
    if alone:
        f.sources = f.sources[-1:]
    assert "notes" not in dict(source_groups(f)) and "notes:one" not in f.kept_as and f.favorites_kept_as == []
    assert read_topic(form_values(f), f.model_dump(), set()) == (f, [])


def test_a_favorite_of_a_new_type_stays_one(notes):
    f = with_notes("one", "two")
    f.sources[-1].favorite = True
    assert f.favorites_kept_as == ["notes:two"]
    assert read_topic(form_values(f), f.model_dump(), set()) == (f, [])


async def test_a_type_that_cannot_start_only_costs_its_own_sources(store, notes, monkeypatch):
    def broken(self, key):
        raise RuntimeError("no key")

    monkeypatch.setattr(Notes, "__init__", broken)
    got = await run(store, with_notes("one", "two"), World(posts=1))
    assert got["state"] == "published" and [e.split(":")[0] for e in got["source_errors"]] == ["one", "two"]


def test_a_bad_address_does_not_stop_a_saved_topic_from_being_read():
    f = FeedSpec(id="t", name="T", intention="xxx", sources=[Source(type="rss", value="http://localhost/feed"), Source(type="rss", value="https://a.example")])
    assert f.listed("rss") == ["http://localhost/feed", "https://a.example/"]
    assert read_topic(form_values(f), f.model_dump(), set())[0] is None
