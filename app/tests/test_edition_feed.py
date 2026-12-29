"""Editions as RSS: a normal feed reader can read it, and it holds nothing it shouldn't."""

from datetime import datetime, timezone
from html import escape

import pytest

from reader_core import board_page
from reader_core.bluesky import post_to_item
from reader_core.edition_feed import to_rss
from reader_core.models import Item, Person
from reader_core.page import render_edition, render_saved
from reader_core.rss import parse_feed
from reader_core.store import Deployment
from reader_core.text import MAX_AUTHOR, name_only

from .test_edition import bsky, feed, store  # noqa: F401  (store is a fixture)

HOME = "https://reader.example/f/t"


async def edition(store, day: str, items: list[Item]) -> None:  # noqa: F811
    await store.save_posts(items)
    await store.publish(day, "t", day, "llm", [{"id": i.external_id, "score": 1, "exploratory": 0, "reason": "because you are a SPY"} for i in items], {})


def article(n: str, **kw) -> Item:
    return Item(**{"provider": "rss", "external_id": n, "canonical_url": f"https://a.example/{n}", "title": f"Post {n}", "content": "Some <b> & text", "source_url": "https://a.example/feed", **kw})


async def test_a_feed_reader_can_read_it(store):  # noqa: F811
    await edition(store, "2026-12-22", [article("1")])
    await edition(store, "2026-12-23", [article("2", title="A & <i>B</i>\x07"), article("3", title=None)])
    items = parse_feed(to_rss(feed(name="Me & you"), await store.latest_items("t", 7), HOME).encode(), "https://reader.example/feeds/x").items
    assert [i.title for i in items] == ["A & <i>B</i>", "Some <b> & text", "Post 1"]
    assert str(items[0].canonical_url) == "https://a.example/2" and items[0].published_at.date() == datetime.now(timezone.utc).date()
    assert [r["id"] for r in await store.latest_items("t", 1)] == ["2", "3"]


async def test_what_the_feed_leaves_out(store):  # noqa: F811
    card = {"$type": "app.bsky.embed.external", "external": {"uri": "https://x.example/essay", "title": "An essay"}}
    await edition(store, "2026-12-23", [
        article("paid", source_url="https://p.example/feed?token=x"), article("gone"), post_to_item(bsky(1, "PRIVATE WORDS", embed=card)), article("kept")])
    await Deployment(store.db).mark_removed(["gone"])
    text = to_rss(feed(), await store.latest_items("t", 7), HOME)
    assert "Post kept" in text and "User 1 on Bluesky" in text and "Links to x.example" in text
    assert not any(x in text for x in ("SPY", "Post paid", "Post gone", "PRIVATE WORDS", "An essay"))


async def test_a_post_in_two_editions_is_there_once_with_its_first_date(store):  # noqa: F811
    rows = [{**(await edition_rows(store))[0], "edition_at": f"2026-12-2{n}T11:00:00+00:00"} for n in (4, 3)]
    text = to_rss(feed(), rows, HOME)
    assert text.count("<item>") == 1 and "Wed, 23 Dec 2026" in text


async def edition_rows(store) -> list[dict]:  # noqa: F811
    await edition(store, "2026-12-23", [article("1")])
    return await store.latest_items("t", 7)


@pytest.mark.parametrize("given, shown", [
    ("Ann Braun (noreply@blogger.com)", "Ann Braun"), ("noreply@blogger.com (Ann Braun)", "Ann Braun"), ("Ann Braun <ann@a.example>", "Ann Braun"),
    ("Ann Braun <https://a.example/ann>", "Ann Braun"), ("Ann (she/her) (ann@a.example)", "Ann (she/her)"), ("Ann Braun", "Ann Braun"), ("Bob @ Acme", "Bob @ Acme"),
    ("ann@a.example", "a.example"), (None, "a.example"),
])
async def test_authors_go_by_their_name_everywhere(store, given, shown):  # noqa: F811
    """Also in posts that were stored with an address. One that is only an address gives way to the site's name."""
    await edition(store, "2026-12-23", [article("1", author=Person(provider="rss", external_id="a.example", display_name=given))])
    await store.save("1")
    ed = await store.edition("t")
    public = {**ed["items"][0], "by_ai": True}
    pages = [render_edition([feed()], feed(), ed), render_saved([feed()], await store.saved()), board_page._article(public, None)]
    assert all(p.count(f">{escape(shown)}</p>" if shown == "a.example" else f">{escape(shown)} · a.example</p>") == 1 for p in pages[:2])
    assert (escape(shown) in pages[2]) and pages[2].count('"meta">') == 1
    text = to_rss(feed(), await store.latest_items("t", 7), HOME)
    assert f"creator>{shown}</" in text
    assert "@a.example" not in "".join(pages) + text and "noreply" not in "".join(pages) + text
    assert (await store.posts(["1"]))[0]["author_name"] == given  # kept as the feed has it


async def test_a_name_on_a_social_network_stays_as_chosen(store):  # noqa: F811
    post = post_to_item(bsky(1, "words"))
    await edition(store, "2026-12-23", [post.model_copy(update={"author": post.author.model_copy(update={"display_name": "Alice@Work"})})])
    assert "Alice@Work on Bluesky" in to_rss(feed(), await store.latest_items("t", 7), HOME)


def test_a_very_long_author_is_cut():
    assert len(name_only("x" * 10**6)) == MAX_AUTHOR
