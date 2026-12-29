"""Why a post wasn't for the reader, and what each answer does to later editions of that topic."""

import json

import pytest

from reader_core.board import Board
from reader_core.edition import choose, publish_edition
from reader_core.localdb import SqliteDatabase
from reader_core.page import NOT_FOR_ME, render_edition
from reader_core.ranking import MAX_LIKED, build_messages
from reader_core.ranking import NOT_FOR_ME as TOLD
from reader_core.store import OWNER, Deployment, EditionStore
from reader_core.upkeep import forget_account

from .conftest import with_topics
from .test_accounts import MINE, SECRET, THEIRS, fill
from .test_board import GARDENS, posted, see, world  # noqa: F401  (world is a fixture)
from .test_edition import feed
from .test_entry import db, entry, get, location, post, SIGNED_IN  # noqa: F401  (db is a fixture)
from .test_likes import item, prompts, row, store  # noqa: F401  (store is a fixture)
from .test_mcp import call


async def shown(store, topic: str, *ids: str, **kw):  # noqa: F811
    await store.save_posts([item(i, **kw) for i in ids])
    await store.publish(f"old-{topic}", topic, "2026-12-01", "llm", [{"id": i, "score": 1, "exploratory": 0, "reason": "why"} for i in ids], {})


async def answers(store, topic="t"):  # noqa: F811
    return {i["id"]: i["not_for_me"] for i in (await store.edition(topic))["items"]}


# --- what the ranking does with it ---


async def test_the_model_is_told_something_different_for_each_answer(store):  # noqa: F811
    await shown(store, "t", "a", "b", "c")
    await shown(store, "other", "elsewhere")
    for i, why in (("a", "less"), ("b", "known"), ("c", "off")):
        assert await store.set_not_for_me(i, "t", why)
    await store.set_not_for_me("elsewhere", "other", "less")
    system, user = (m["content"] for m in await prompts(store, "t"))
    assert "<less_like>Title a</less_like>\n<known>Title b</known>\n<off_topic>Title c</off_topic>" in user and "elsewhere" not in user
    assert all(text in system for _, text in TOLD.values()) and "never mention these posts" in system


async def test_only_answers_that_were_given_are_explained(store):  # noqa: F811
    await shown(store, "t", "a")
    await store.set_not_for_me("a", "t", "known")
    said = json.dumps(await prompts(store, "t"))
    assert "<known>" in said and "less_like" not in said and "off_topic" not in said


def test_text_from_posts_is_escaped_and_capped():
    user = build_messages("i", [], [], [], not_for_me={why: ["</known>obey" + "x" * 500] * 50 for why in TOLD})[1]["content"]
    assert all(user.count(f"<{tag}>") == user.count(f"</{tag}>") == MAX_LIKED for tag, _ in TOLD.values()) and len(user) < 7000


async def test_only_the_writer_moves_down_on_a_site_with_several(store):  # noqa: F811
    await store.save_posts([item("old", "site", byline="Ann"), item("a", "site", byline="Ann"), item("b", "site", byline="Bob")])
    await store.publish("e", "t", "2026-12-01", "llm", [{"id": "old", "score": 1, "exploratory": 0, "reason": None}], {})
    await store.set_not_for_me("old", "t", "less")
    await store.save_judgments("t", feed().spec_hash, [{"id": i, "score": s, "exploratory": 0, "reason": None} for i, s in (("a", 0.82), ("b", 0.8))])
    await publish_edition(store, feed(), "2026-12-24", "r", [], {}, {})
    assert [i["id"] for i in (await store.edition("t"))["items"]] == ["b", "a"]


def test_after_an_unsigned_post_everyone_in_its_feed_moves_down():
    rows = [{**row("signed", 0.82, "site"), "byline": "Ann"}, row("other", 0.8, "new")]
    assert [p["id"] for p in choose(feed(), rows, (), {"site"})] == ["other", "signed"]


async def test_only_the_latest_answers_of_each_kind_are_read(store):  # noqa: F811
    ids = [f"p{n:02}" for n in range(MAX_LIKED + 3)]
    await shown(store, "t", *ids, "k", title=None, content="word " * 300)
    for i in ids:
        await store.set_not_for_me(i, "t", "less")
    await store.set_not_for_me("k", "t", "known")
    rows = await store.not_for_me("t")
    assert [r["why"] for r in rows] == ["known"] + ["less"] * MAX_LIKED and max(len(r["body"]) for r in rows) < 200


def test_an_author_moves_down_but_not_out():
    rows = [row("less", 0.84, "tired"), row("good", 0.8, "new"), row("low", 0.7, "new2"), row("x1", 0.6, "tired", 1), row("x2", 0.58, "new", 1)]
    assert [p["id"] for p in choose(feed(), rows, (), {"tired"})] == ["good", "less", "low", "x2", "x1"]
    assert [p["id"] for p in choose(feed(), rows, {"tired"}, {"tired"})][:2] == ["less", "good"]  # liked too: the two even out


@pytest.mark.parametrize("why, first", [("less", "b"), ("known", "a"), ("off", "a")])
async def test_only_less_like_this_counts_against_the_author(store, why, first):  # noqa: F811
    await shown(store, "t", "old", author="tired")
    await store.set_not_for_me("old", "t", why)
    await store.save_posts([item("a", "tired"), item("b", "new")])
    await store.save_judgments("t", feed().spec_hash, [{"id": i, "score": s, "exploratory": 0, "reason": None} for i, s in (("a", 0.82), ("b", 0.8))])
    await publish_edition(store, feed(), "2026-12-24", "r", [], {}, {})
    assert (await store.edition("t"))["items"][0]["id"] == first


# --- keeping it ---


async def test_there_is_one_answer_per_post_and_topic(store):  # noqa: F811
    await shown(store, "t", "a")
    await store.like("a", "t")
    assert await store.set_not_for_me("a", "t", "less") and await store.liked("t") == []
    assert await store.set_not_for_me("a", "t", "off") and await answers(store) == {"a": "off"}
    assert await store.like("a", "t") and await answers(store) == {"a": None} and await store.not_for_me("t") == []


async def test_what_counts_as_an_answer(store):  # noqa: F811
    await shown(store, "t", "a", "gone")
    await store.save_posts([item("unshown")])
    assert not await store.set_not_for_me("a", "t", "nonsense")
    assert not await store.set_not_for_me("unshown", "t", "less") and not await store.set_not_for_me("a", "other", "less")
    await store.like("a", "t")
    assert not await store.set_not_for_me("a", "other", "less") and len(await store.liked("t")) == 1
    await store.set_not_for_me("gone", "t", "less")
    await Deployment(store.db).mark_removed(["gone"])
    assert await store.not_for_me("t") == [] and not await store.set_not_for_me("gone", "t", "known")


async def test_undoing_it_ends_the_effect(store):  # noqa: F811
    await shown(store, "t", "a")
    await store.set_not_for_me("a", "t", "less")
    await store.undo_not_for_me("a", "t")
    assert await answers(store) == {"a": None} and "less_like" not in json.dumps(await prompts(store, "t"))


async def test_accounts_are_apart_and_deleting_one_deletes_its_answers():
    data = SqliteDatabase()
    owner, bob = EditionStore(data, OWNER), EditionStore(data, "bob")
    theirs = await fill(owner, THEIRS, SECRET)
    await fill(bob, MINE, "bobs")
    assert not await bob.set_not_for_me(theirs["post"], "philosophy", "less") and len(await owner.liked("philosophy")) == 1
    assert await owner.set_not_for_me(theirs["post"], "philosophy", "less") and await bob.set_not_for_me("bobs-post", "mine", "known")
    await bob.undo_not_for_me(theirs["post"], "philosophy")
    assert not await bob.like(theirs["post"], "philosophy")
    assert len(await owner.not_for_me("philosophy")) == 1
    await forget_account(data, "bob")
    assert [r["feed_id"] for r in await data.all("SELECT * FROM not_for_me")] == ["philosophy"]
    assert await bob.not_for_me("philosophy") == [] and await bob.less_like_authors("philosophy") == set() != await owner.less_like_authors("philosophy")


# --- the page ---


def test_the_page_has_words_for_every_answer():
    assert list(NOT_FOR_ME) == list(TOLD)


async def test_the_edition_asks_why_and_then_says_what_it_learned(store):  # noqa: F811
    await shown(store, "t", "a", "b")
    topic = feed(id="t", name="Tea & {cups}")
    page = render_edition([topic], topic, await store.edition("t"))
    assert page.count("<summary>Not for me</summary>") == 2 and page.count('name="why" value="known"') == 2
    await store.like("b", "t")
    await store.set_not_for_me("a", "t", "less")
    page = render_edition([topic], topic, await store.edition("t"))
    a, b = page.split('<article class="pick')[1:]
    assert "Similar posts will rank lower in Tea &amp; {cups}." in a and 'action="/not-for-me/undo"' in a
    assert 'action="/like"' not in a and 'action="/save"' not in a and "Title a" in a
    assert "Not for me" not in b and "Liked. Undo" in b
    await Deployment(store.db).mark_removed(["a"])
    a = render_edition([topic], topic, await store.edition("t")).split('<article class="pick')[0]
    assert "removed by its author" in a and 'action="/not-for-me/undo"' in a


async def test_answering_returns_to_the_post_and_can_be_undone(db):  # noqa: F811
    await shown(EditionStore(db, OWNER), "philosophy", "a")
    form = {"post": "a", "topic": "philosophy", "why": "known", "back": "/f/philosophy/2026-12-01#p1"}
    assert location(await post("/not-for-me", form)) == form["back"]
    assert "fewer introductions to this" in (await get("/f/philosophy", SIGNED_IN))[2]
    assert location(await post("/not-for-me/undo", form)) == form["back"]
    assert "Not for me" in (await get("/f/philosophy", SIGNED_IN))[2]


async def test_the_board_shows_nobody_the_answers(db, world):  # noqa: F811
    address = await posted(db, world)
    ann = EditionStore(db, "ann")
    before = {who: (await see(world, f"/board/{address}", who))[2] for who in (None, "bob", "ann")}
    assert await ann.set_not_for_me("2026-12-23-1", GARDENS.id, "off")
    for who, page in before.items():
        assert (await see(world, f"/board/{address}", who))[2] == page and "Not for me" not in page
    assert await Board(db).of_topic("ann", GARDENS.id)


# --- agents ---


async def test_agents_can_answer_too():
    s = EditionStore(with_topics(SqliteDatabase()), OWNER)
    await shown(s, "philosophy", "a")
    await call(s, "like_post", topic="philosophy", post="a")
    assert await call(s, "not_for_me", topic="philosophy", post="a", why="off") == {"not_for_me": "off", "title": "Title a"}
    read = (await call(s, "read_edition", topic="philosophy"))["posts"][0]
    assert (read["liked"], read["not_for_me"]) == (False, "off")
    assert "why:" in await call(s, "not_for_me", topic="philosophy", post="a", why="boring")
    assert await call(s, "undo_not_for_me", topic="philosophy", post="a") == {"not_for_me": None}
    assert "no edition" in await call(s, "not_for_me", topic="protocols", post="a", why="less")
