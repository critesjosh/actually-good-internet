"""Deleting for good what nobody needs any more, and pages that are made to be too much."""

import json
import time
import tracemalloc

import pytest

from reader_core import store, upkeep
from reader_core.limits import ALLOWED, OWNER, PerDay
from reader_core.localdb import SqliteDatabase
from reader_core.models import Item
from reader_core.people import parse_page_links
from reader_core.store import EditionStore, _ago
from reader_core.text import html_to_text
from reader_core.upkeep import FORGOTTEN_KEPT_FOR, POSTS_KEPT_FOR, REMOVED_KEPT, REMOVED_KEPT_FOR, expect_leftovers, forget_account, forget_deleted_accounts, forget_leftovers, forget_old_posts, forget_removed_topics

from .test_accounts import MINE, SECRET, THEIRS, everything, fill

DAY = "2026-12-23"


@pytest.fixture
def db():
    return SqliteDatabase()


def named(topic, n):
    return topic.model_copy(update={"id": n, "name": n})


def post(n, text="words", source="https://g.example/feed", links=()):
    return Item(provider="rss", external_id=n, canonical_url=f"https://g.example/{n}", title=n, content=text, source_url=source, links=list(links))


async def test_a_deleted_account_leaves_nothing_but_nameless_counts(db):
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    await fill(owner, MINE, "mine")
    kept = await everything(db)
    await fill(bob, THEIRS, SECRET)
    await db.run("INSERT INTO account_limits (account, topics) VALUES ('bob', 5)")
    await db.run("DELETE FROM account_usage")
    await db.run("INSERT INTO account_usage (day, what, account, amount) VALUES ('d', 'tokens', 'bob', 7), ('d', 'tokens', '', 3)")
    for _ in range(2):
        await forget_account(db, "bob")
    left = await everything(db)
    assert [json.loads(r)["amount"] for r in left.pop("account_usage")] == [10]  # signing up again doesn't give the day's total back
    kept.pop("account_usage"), left.pop("forgotten_topics"), kept.pop("forgotten_topics")
    assert {t: r for t, r in left.items() if t != "posts"} == {t: r for t, r in kept.items() if t != "posts"}


@pytest.mark.parametrize("account", [OWNER, ""])
async def test_some_accounts_stay(db, account):
    with pytest.raises(ValueError):
        await forget_account(db, account)


async def test_what_a_late_build_wrote_for_a_deleted_topic_goes_too(db):
    bob = EditionStore(db, "bob")
    await fill(bob, MINE, "late")
    await forget_account(db, "bob")
    await bob.save_run("run", "mine", DAY, "llm", {}, {})
    await bob.save_run("run:s", "mine:suggestions", DAY, "suggestions", {}, {})
    await db.run("INSERT INTO judgments (feed_id, spec_hash, post_id, score, exploratory, reason, judged_at) VALUES ('mine', 'h', 'late-post', 1, 0, '', '')")
    await forget_leftovers(db)
    assert not await db.all("SELECT * FROM judgments") and not await db.all("SELECT * FROM edition_runs")
    assert await db.all("SELECT * FROM forgotten_topics")  # a build may still be running
    await db.run("UPDATE forgotten_topics SET forgotten_at = ?", _ago(FORGOTTEN_KEPT_FOR * 2))
    await forget_leftovers(db)
    assert not await db.all("SELECT * FROM forgotten_topics")


async def test_what_a_late_request_wrote_for_a_deleted_account_goes_too(db):
    bob, eve = EditionStore(db, "bob"), EditionStore(db, "eve")
    for account in (bob, eve):  # Eve's deletion failed halfway, so she still has a login
        await expect_leftovers(db, account.account)
        await forget_account(db, account.account)
        await fill(account, named(MINE, account.account), account.account)

    async def gone(ids):
        assert set(ids) == {"bob", "eve"}
        return ["bob"]

    async def down(ids):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        await forget_deleted_accounts(db, down)
    assert await bob.topics() and len(await db.all("SELECT * FROM forgotten_accounts")) == 2
    await forget_deleted_accounts(db, gone)
    assert not await bob.topics() and not (await bob.profile()).text and not await bob.saved()
    assert await eve.topics() and (await eve.profile()).text and await eve.saved()
    await db.run("UPDATE forgotten_accounts SET forgotten_at = ?", _ago(FORGOTTEN_KEPT_FOR * 2))
    await forget_deleted_accounts(db, gone)
    assert not await db.all("SELECT * FROM forgotten_accounts")


async def test_removed_topics_go_after_a_while_but_not_the_owners(db):
    for account in (OWNER, "bob", "eve"):
        store = EditionStore(db, account)
        for n in ("old", "new", "live"):
            assert await store.add_topic(named(MINE, f"{account}-{n}"))
            if n != "live":
                await store.set_topic_removed(f"{account}-{n}", True)
        await db.run("UPDATE topics SET removed_at = ? WHERE id = ?", _ago(REMOVED_KEPT_FOR * 1.1), f"{account}-old")
    await forget_removed_topics(db, "bob")
    ids = {r["id"] for r in await db.all("SELECT id FROM topics")}
    assert "bob-old" not in ids and len(ids) == 8
    await forget_removed_topics(db)
    ids = {r["id"] for r in await db.all("SELECT id FROM topics")}
    assert "eve-old" not in ids and {"owner-old", "bob-new", "bob-live", "eve-new", "eve-live"} <= ids and len(ids) == 7


async def test_removing_topics_over_and_over_does_not_fill_the_database(db):
    bob = EditionStore(db, "bob")
    for n in range(REMOVED_KEPT + 5):
        assert await bob.add_topic(named(MINE, f"t{n}"))
        await bob.set_topic_removed(f"t{n}", True)
        await forget_removed_topics(db, "bob")
    left = [t.id for t in await bob.topics(removed=True)]
    assert len(left) == REMOVED_KEPT and f"t{REMOVED_KEPT + 4}" in left and "t0" not in left


async def test_old_posts_go_unless_someone_was_shown_or_kept_them(db):
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    await fill(bob, MINE, "used")
    await owner.add_topic(named(MINE, "owners"))
    await owner.save_posts([post(n) for n in ("unused", "judged", "owner-judged", "recent")])
    judged = lambda n: [{"id": n, "score": 0.1, "exploratory": 0, "reason": ""}]
    await bob.save_judgments("mine", "h", judged("judged"))
    await owner.save_judgments("owners", "h", judged("owner-judged"))
    await db.run("UPDATE posts SET fetched_at = ? WHERE id <> 'recent'", _ago(POSTS_KEPT_FOR * 1.1))
    await forget_old_posts(db)
    assert {r["id"] for r in await db.all("SELECT id FROM posts")} == {"used-post", "owner-judged", "recent"}
    assert {r["post_id"] for r in await db.all("SELECT post_id FROM judgments")} == {"used-post", "owner-judged"}


async def test_a_day_clears_more_than_one_statement_does_and_keeps_out_removed_posts(db, monkeypatch):
    monkeypatch.setattr(upkeep, "AT_ONCE", 2)
    owner = EditionStore(db, OWNER)
    await owner.save_posts([post(str(n)) for n in range(7)])
    await EditionStore(db, "bob").add_topic(MINE)
    await EditionStore(db, "bob").save_judgments("mine", "h", [{"id": "3", "score": 0.1, "exploratory": 0, "reason": ""}])
    await db.run("UPDATE posts SET fetched_at = ?, removed_at = CASE id WHEN '3' THEN 't' END", _ago(POSTS_KEPT_FOR * 1.1))
    await forget_old_posts(db)
    assert [r["id"] for r in await db.all("SELECT id FROM posts")] == ["3"] and not await db.all("SELECT * FROM judgments")
    await owner.save_posts([post("3", "an old copy")])
    assert [r["body"] for r in await db.all("SELECT body FROM posts")] == ["words"]  # not overwritten


async def test_an_account_stores_only_so_much_a_day(db, monkeypatch):
    monkeypatch.setitem(ALLOWED, "storage", PerDay(10, 10, 15))
    monkeypatch.setattr(store, "BODY_CHARS", 100_000)
    bob, eve, owner = EditionStore(db, "bob"), EditionStore(db, "eve"), EditionStore(db, OWNER)
    assert await bob.save_posts([post("a", "x" * 6000)])
    assert not await bob.save_posts([post("a", "short"), post("b", "x" * 6000)])  # what is known is still refreshed
    assert [(r["id"], r["body"]) for r in await db.all("SELECT id, body FROM posts")] == [("a", "short")]
    assert not await bob.save_posts([post("a", "x" * 9000)])  # nor can small posts grow later
    assert not await bob.save_posts([post("a", "x", links=[f"https://x{n}.example/{'a' * 400}" for n in range(20)])])  # in any part
    monkeypatch.setitem(ALLOWED, "storage", PerDay(0, 0, 0))
    assert await owner.save_posts([post("n", "x", links=["https://x.example/" + "é" * 300])])
    assert not await bob.save_posts([post("n", "x" * 100, links=["https://x.example/" + "é" * 300])])  # links are measured as they are stored
    monkeypatch.setitem(ALLOWED, "storage", PerDay(10, 10, 15))
    assert await bob.save_posts([post("a", "short")]) and await bob.save_posts([post("a", "short")])  # the same again takes nothing
    assert await eve.save_posts([post("c", "x" * 6000)])
    assert not await eve.save_posts([post("d", "x" * 3000)])  # all of them together have a limit too
    assert await owner.save_posts([post("e", "x" * 50_000)])


N = 400_000
HOSTILE = {
    "attributes": "<a" + " b" * (N // 2) + ">", "values": "<a " + "b=c " * (N // 4) + ">", "tags without an end": "<a " * (N // 3), "tags": "<p>" * (N // 3),
    "a quoted end": '<a x=">"' + " b" * (N // 2) + ">", "nested quotes": '<a =" b=">"' + " c" * (N // 2) + ">", "a long end tag": "</a" + " b" * (N // 2) + ">", "groups of tags": ("<a " * 4990 + "<>") * (N // 15_000),
    "one long tag": "<a " + "b" * N, "quotes": "<a b='" * (N // 6), "comments": "<!--" * (N // 4), "declarations": "<!" * (N // 2), "ampersands": "&" * N, "less than": "<" * N, "script": "<script>" * (N // 8),
}


@pytest.mark.parametrize("html", HOSTILE.values(), ids=HOSTILE)
def test_no_page_takes_much_memory_or_time(html):
    """A Worker has 128 MB, and what others are reading meanwhile is in there too."""
    for read in (html_to_text, lambda h: parse_page_links(h, "https://e.example/")):
        tracemalloc.start()
        began = time.perf_counter()
        try:
            read(html)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 12_000_000 and time.perf_counter() - began < 10


def test_an_ordinary_big_page_is_read_as_before():
    script = "<script>" + "if(a<b){c=1};" * 20_000 + "var d='" + "x" * 1_500_000 + "'</script>"
    page = parse_page_links(f'<html>{script}<link rel="alternate" type="application/rss+xml" href="/feed"><a href="/about">x</a>', "https://e.example/")
    assert page.feeds == [("https://e.example/feed", None)] and page.anchors == ["https://e.example/about"]
    picture = f'<img src="data:image/png;base64,{"A" * 900_000}">'
    assert html_to_text(f"<p>before</p>{picture}<p>after</p>").split() == ["before", "after"]
