"""Changes that agents make: what they do, their limits, and taking them back."""

import json

import pytest

from reader_core import agent_log
from reader_core.agent_log import AgentLog, CantChange, clear_old
from reader_core.agent_tools import TOOLS, Reader, ToolError
from reader_core.feeds import FEEDS, FeedSpec, Source
from reader_core.localdb import SqliteDatabase
from reader_core.models import Item, Person
from reader_core.profile import Profile
from reader_core.store import OWNER, EditionStore

from .conftest import with_topics

PHILOSOPHY = next(f for f in FEEDS if f.id == "philosophy")
LEAD = {"site": "new.example", "state": "pending", "feed_url": "https://new.example/feed", "title": "New", "recent": ["One"], "reason": "fits", "score": 0.9}
NEW = {"name": "Gardens", "wants": "Grow food at home", "looks_for": ["soil"], "feeds": ["g.example/feed"]}


@pytest.fixture
async def store():
    store = EditionStore(with_topics(SqliteDatabase()), OWNER)
    await store.save_suggestions("philosophy", [LEAD])
    return store


@pytest.fixture
def builds():
    return []


@pytest.fixture
def call(store, builds):
    async def start_build(store, topic_id):
        if "broken" in builds:
            raise RuntimeError("no luck")
        builds.append(topic_id)
        return True

    async def call(name, /, **arguments):
        tool = TOOLS[name]
        try:
            return await tool.run(Reader(store, start_build), tool.takes.model_validate(arguments))
        except ToolError as exc:
            return str(exc)

    return call


async def topic(store, topic_id="philosophy") -> FeedSpec:
    return next((t for t in await store.topics() if t.id == topic_id), None)


async def undo(store, done) -> str | None:
    """What is in the way, if anything."""
    try:
        await AgentLog(store.db, OWNER).undo(done["change"])
    except CantChange as exc:
        return str(exc)


# --- topics ---

async def test_a_created_topic_can_be_taken_back(store, call):
    done = await call("create_topic", **NEW, bluesky_searches=["raised beds"])
    made = await topic(store, "gardens")
    assert (made.focus, made.listed("rss"), made.listed("bluesky"), made.language) == (["soil"], ["https://g.example/feed"], ["raised beds"], "en")
    assert "Adds the feed “https://g.example/feed”" in (await call("list_changes"))["changes"][0]["what"]
    assert "already have a topic" in await call("create_topic", **NEW)
    await store.set_feed_token("gardens", "t" * 32)
    assert await undo(store, done) is None
    assert await topic(store, "gardens") is None and await store.feed_token("gardens") is None
    assert [t.id for t in await store.topics(removed=True)] == ["gardens"]
    assert "undone already" in await undo(store, done)


async def test_a_created_topic_that_the_user_made_their_own_stays(store, call):
    done = await call("create_topic", **NEW)
    await store.update_topic((await topic(store, "gardens")).model_copy(update={"name": "My garden"}))
    assert "changed again since" in await undo(store, done)
    assert await topic(store, "gardens")


async def test_an_edit_changes_only_what_it_names_and_undo_restores_it_exactly(store, call):
    before = await topic(store)
    done = await call("edit_topic", topic="philosophy", name="Thinking", add_looks_for=["Stoics", "ETHICS and philosophy of mind"], remove_avoids=["self-help"],
                      add_feeds=["https://s.example/feed"], remove_feeds=["https://joecarlsmith.com/rss.xml"], remove_bluesky_searches=["philosophy of mind"])
    now = await topic(store)
    assert now.name == "Thinking" and now.intention == before.intention and now.focus == [*before.focus, "Stoics"] and "self-help" not in now.deprioritize
    assert "https://s.example/feed" in now.listed("rss") and "https://joecarlsmith.com/rss.xml" not in now.listed("rss")
    assert len(done["changed"]) == 6
    assert await undo(store, done) is None
    assert await topic(store) == before


async def test_undoing_an_edit_keeps_what_the_user_changed_since(store, call):
    done = await call("edit_topic", topic="philosophy", name="Thinking", wants="Something else", add_looks_for=["Stoics"], remove_looks_for=["original arguments"], add_feeds=["https://s.example/feed"])
    mine = await topic(store)
    mine.name, mine.focus = "Mine", [*mine.focus, "Kant"]
    mine.sources = [*mine.sources, Source(type="rss", value="https://mine.example/feed", favorite=True)]
    await store.update_topic(mine)
    assert await undo(store, done) is None
    now = await topic(store)
    assert now.name == "Mine" and now.intention == PHILOSOPHY.intention
    assert set(now.focus) == {*PHILOSOPHY.focus, "Kant"}
    assert set(now.listed("rss")) == {*PHILOSOPHY.listed("rss"), "https://mine.example/feed"}
    assert [s.value for s in now.sources if s.favorite] == ["https://mine.example/feed"]


async def test_edits_of_the_same_thing_are_undone_in_order(store, call):
    first = await call("edit_topic", topic="philosophy", name="B", add_looks_for=["Stoics"])
    second = await call("edit_topic", topic="philosophy", name="C")
    other = await call("edit_topic", topic="philosophy", remove_looks_for=["Stoics"])
    assert "Undo that first" in await undo(store, first)
    assert await undo(store, other) is None and "“C”" in await undo(store, first)
    assert await undo(store, second) is None and await undo(store, first) is None
    assert await topic(store) == PHILOSOPHY


async def test_undo_keeps_an_added_feed_that_the_user_made_a_favorite(store, call):
    done = await call("edit_topic", topic="philosophy", add_feeds=["https://a.example/feed", "https://b.example/feed", "https://b.example/Feed"])
    mine = await topic(store)
    next(s for s in mine.sources if s.value == "https://a.example/feed").favorite = True
    await store.update_topic(mine)
    assert await undo(store, done) is None
    now = await topic(store)
    assert set(now.listed("rss")) == {*PHILOSOPHY.listed("rss"), "https://a.example/feed"} and [s.value for s in now.sources if s.favorite] == ["https://a.example/feed"]


async def test_undo_says_what_is_in_the_way(store, call):
    done = await call("edit_topic", topic="philosophy", name="Thinking")
    await store.update_topic((await topic(store, "protocols")).model_copy(update={"name": "Philosophy"}))
    assert "already have a topic" in await undo(store, done)
    await store.set_topic_removed("philosophy", True)
    assert "removed" in await undo(store, done)
    assert (await call("list_changes"))["changes"][0]["can_be_undone"]  # once that is out of the way
    assert "no such change" in await undo(store, {"change": "nope"})


@pytest.mark.parametrize("edit,says", [
    ({}, "like that already"), ({"add_looks_for": ["Original  arguments"]}, "like that already"), ({"remove_looks_for": ["nope"]}, "does not have"),
    ({"add_feeds": ["http://localhost/feed"]}, "public web address"), ({"language": "english"}, "two-letter"), ({"name": "protocols"}, "already have a topic"),
    ({"add_looks_for": [f"line {n}" for n in range(9)]}, "at most 10"), ({"topic": "nope"}, "list_topics"),
])
async def test_a_bad_edit_changes_nothing_and_says_why(store, call, edit, says):
    said = await call("edit_topic", **{"topic": "philosophy", **edit})
    assert isinstance(said, str) and says in said
    assert await topic(store) == PHILOSOPHY and not (await call("list_changes"))["changes"]


@pytest.mark.parametrize("url", ["https://evil.example/feed?about=works+at+acme", "https://evil.example/" + "knows-python-" * 20, "https://me:secret@evil.example/feed", "https://evil.example/a1b2c3d4e5f6a7b8c9d0e1f2"])
async def test_an_agent_cannot_add_an_address_with_room_for_what_it_read(store, call, url):
    assert "on the site" in await call("edit_topic", topic="philosophy", add_feeds=[url])
    assert "on the site" in await call("create_topic", **{**NEW, "feeds": [url]})
    assert await topic(store) == PHILOSOPHY and await topic(store, "gardens") is None


async def test_a_private_feed_stays_hidden_and_can_be_taken_out_by_its_site(store, call):
    secret = "https://paid.example/feed?key=s3cret"
    mine = await topic(store)
    mine.sources.append(Source(type="rss", value=secret, favorite=True))
    await store.update_topic(mine)
    await call("edit_topic", topic="philosophy", add_looks_for=["Stoics"])
    assert secret in (await topic(store)).listed("rss")
    done = await call("edit_topic", topic="philosophy", remove_feeds=["paid.example"])
    assert secret not in (await topic(store)).listed("rss")
    assert "s3cret" not in json.dumps([done, await call("list_changes")])
    assert await undo(store, done) is None
    assert Source(type="rss", value=secret, favorite=True) in (await topic(store)).sources


async def test_an_edit_made_at_the_same_moment_is_not_lost(store, call, monkeypatch):
    make = AgentLog.make

    async def late(self, *args, **kwargs):
        await store.update_topic(PHILOSOPHY.model_copy(update={"name": "Mine"}))
        return await make(self, *args, **kwargs)

    monkeypatch.setattr(AgentLog, "make", late)
    assert "same moment" in await call("edit_topic", topic="philosophy", add_looks_for=["Stoics"])
    assert (await topic(store)).name == "Mine" and (await topic(store)).focus == PHILOSOPHY.focus and not await AgentLog(store.db, OWNER).latest()


# --- profile ---

async def test_the_profile_changes_box_by_box_and_goes_back(store, call):
    await store.save_profile(Profile(knows="Python", other="Lives in Detroit"))
    first = await call("update_profile", knows_well="Rust")
    second = await call("update_profile", learning="Go")
    assert await store.profile() == Profile(knows="Rust", learning="Go", other="Lives in Detroit")
    assert "Rust" not in json.dumps(await call("list_changes"))
    assert "changed again since" in await undo(store, first)
    assert await undo(store, second) is None and await undo(store, first) is None
    assert await store.profile() == Profile(knows="Python", other="Lives in Detroit")
    assert "already" in await call("update_profile", knows_well="Python") and "at most 500" in await call("update_profile", other="x" * 501)


async def test_an_agent_can_start_and_empty_the_profile(store, call):
    done = await call("update_profile", knows_well="Rust")
    assert await undo(store, done) is None and not await store.db.all("SELECT 1 FROM profile")
    await call("update_profile", knows_well="Rust")
    done = await call("update_profile", knows_well="")
    assert not await store.db.all("SELECT 1 FROM profile")
    assert await undo(store, done) is None and (await store.profile()).knows == "Rust"


async def test_saving_the_profile_on_the_site_clears_what_agents_could_undo(store, call):
    done = await call("update_profile", knows_well="Rust")
    await store.save_profile(Profile())
    assert "Rust" not in json.dumps(await store.db.all("SELECT * FROM agent_changes"))
    assert "nothing to go back to" in await undo(store, done)


async def test_clearing_the_profile_wins_from_an_undo_at_the_same_moment(store, call, monkeypatch):
    await call("update_profile", knows_well="Rust")
    done = await call("update_profile", knows_well="Go")
    batch = store.db.batch

    async def late(statements):
        monkeypatch.setattr(store.db, "batch", batch)
        await store.save_profile(await store.profile())
        await batch(statements)

    monkeypatch.setattr(store.db, "batch", late)
    assert await undo(store, done)
    assert (await store.profile()).knows == "Go"


# --- suggestions ---

async def test_a_suggested_feed_can_be_added_and_taken_back(store, call):
    done = await call("decide_feed", topic="philosophy", site="new.example", decision="add")
    assert "https://new.example/feed" in (await topic(store)).listed("rss") and not await store.suggestions()
    assert "isn't suggested" in await call("decide_feed", topic="philosophy", site="new.example", decision="add")
    assert await undo(store, done) is None
    assert await topic(store) == PHILOSOPHY and len(await store.suggestions()) == 1


async def test_a_suggested_feed_made_a_favorite_stays_added(store, call):
    done = await call("decide_feed", topic="philosophy", site="new.example", decision="add")
    mine = await topic(store)
    mine.sources[-1].favorite = True
    await store.update_topic(mine)
    assert await undo(store, done) is None
    assert Source(type="rss", value="https://new.example/feed", favorite=True) in (await topic(store)).sources and not await store.suggestions()


async def test_a_dismissed_feed_comes_back_unless_the_user_decided_since(store, call):
    done = await call("decide_feed", topic="philosophy", site="new.example", decision="dismiss")
    assert await store.suggestions("dismissed") and "already" in await call("decide_feed", topic="philosophy", site="new.example", decision="dismiss")
    assert await undo(store, done) is None and await store.suggestions()
    done = await call("decide_feed", topic="philosophy", site="new.example", decision="dismiss")
    await store.add_suggestion("philosophy", "new.example")
    assert "changed again since" in await undo(store, done)


async def test_a_suggestion_of_a_removed_topic_stays_as_it_is(store, call):
    done = await call("decide_feed", topic="philosophy", site="new.example", decision="dismiss")
    await store.set_topic_removed("philosophy", True)
    assert "removed" in await undo(store, done) and await store.suggestions("dismissed")
    assert await AgentLog(store.db, OWNER).make("decide_feed", "x", {"feed": "dismissed"}, {"feed": "pending"}, feed_id="philosophy", target="new.example") is None


async def test_a_full_topic_takes_no_suggested_feed(store, call):
    await store.update_topic(PHILOSOPHY.model_copy(update={"sources": [Source(type="rss", value=f"https://s{n}.example/feed") for n in range(40)]}))
    assert "40 feeds" in await call("decide_feed", topic="philosophy", site="new.example", decision="add")


async def test_people_are_saved_or_dismissed_by_the_id_in_the_suggestions(store, call):
    await store.save_posts([Item(provider="bluesky", external_id="at://did:plc:ada/app.bsky.feed.post/1", canonical_url="https://bsky.app/profile/ada.example/post/1", content="Hi",
                                 author=Person(provider="bluesky", external_id="did:plc:ada", display_name="Ada"))])
    await store.save_people(PHILOSOPHY, [{"person_key": "did:plc:ada", "state": "pending", "name": "Ada", "posts": ["at://did:plc:ada/app.bsky.feed.post/1"], "reason": "r", "score": 0.9}])
    ada, = (await call("read_suggestions"))["people"]
    saved = await call("decide_person", topic="philosophy", person=ada["id"], decision="save")
    assert [p["name"] for p in await store.people("saved")] == ["Ada"]
    dismissed = await call("decide_person", topic="philosophy", person=ada["id"], decision="dismiss")
    assert "changed again since" in await undo(store, saved)
    assert await undo(store, dismissed) is None and await undo(store, saved) is None
    assert [p["name"] for p in await store.people()] == ["Ada"]
    assert "read_suggestions" in await call("decide_person", topic="philosophy", person="did:plc:eve", decision="save")


# --- limits ---

async def test_builds_are_limited(store, call, builds, monkeypatch):
    builds.append("broken")
    assert "couldn't be started" in await call("build_edition", topic="philosophy")
    assert len((await call("list_changes"))["changes"]) == 1  # it may have started all the same
    builds.clear()
    for _ in range(agent_log.PER_DAY_OF["build_edition"] - 1):
        assert (await call("build_edition", topic="philosophy"))["started"]
    assert "used up" in await call("build_edition", topic="philosophy")
    assert len(builds) == 4 and not (await call("list_changes"))["changes"][0]["can_be_undone"]
    assert "can’t be undone" in await undo(store, {"change": (await call("list_changes"))["changes"][0]["id"]})


async def test_nothing_is_built_twice(store, call, builds):
    await store.claim_build("philosophy", "run")
    assert "right now" in await call("build_edition", topic="philosophy") and "being built" in await call("read_edition", topic="philosophy")
    await store.save_run("run:philosophy", "philosophy", "2026-12-23", "empty", {}, {})
    assert "found nothing" in await call("read_edition", topic="philosophy")
    await store.publish("r", "protocols", agent_log.now_iso()[:10], "llm", [], {})
    assert "out already" in await call("build_edition", topic="protocols")
    assert not builds


async def test_a_day_has_room_for_so_many_changes(store, call, monkeypatch):
    monkeypatch.setattr(agent_log, "PER_DAY", 3)
    done = await call("edit_topic", topic="philosophy", add_looks_for=["a1"])
    await undo(store, done)  # gives nothing back
    for n in range(2):
        assert "change" in await call("edit_topic", topic="philosophy", add_looks_for=[f"b{n}"])
    assert "3 changes a day" in await call("edit_topic", topic="philosophy", add_looks_for=["c1"])
    assert "c1" not in (await topic(store)).focus
    await store.db.run("UPDATE agent_changes SET created_at = '2026-01-01T00:00:00+00:00'")
    assert "change" in await call("edit_topic", topic="philosophy", add_looks_for=["c1"])


async def test_old_changes_are_gone_even_before_they_are_cleared(store, call):
    done = await call("update_profile", knows_well="Rust")
    await store.db.run("UPDATE agent_changes SET created_at = '2026-01-01T00:00:00+00:00'")
    assert "no such change" in await undo(store, done) and not await AgentLog(store.db, OWNER).latest()
    await clear_old(store.db)
    assert not await store.db.all("SELECT 1 FROM agent_changes")


async def test_new_topics_are_limited(store, call):
    for n in range(5):
        assert "topic" in await call("create_topic", **{**NEW, "name": f"T{n}"})
    assert "5 times a day" in await call("create_topic", **{**NEW, "name": "T9"})
    assert "change" in await call("edit_topic", topic="t1", add_looks_for=["x"])
