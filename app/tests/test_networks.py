"""Feeds on social networks for a new topic: which names are used, what is fetched, and what a draft gets."""

import asyncio
import re
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from reader_core.http import HttpResponse
from reader_core.networks import channel, channel_feed, channels, communities, hashtags
from reader_core.rss import parse_feed
from reader_core.store import EditionStore, item_to_row
from reader_core.feeds import FeedSpec
from reader_core.suggest import HASHTAG_NOTE, sites_to_check, starting_feeds

from .conftest import FakeFetcher, json_resp
from .test_edition import rss
from .test_suggest import FEED, HTML, blog, linking, model, page, store, verdict  # noqa: F401

ID = "UC" + "a" * 22
CHANNEL_FEED = f"https://www.youtube.com/feeds/videos.xml?channel_id={ID}"
SEARCH = "https://lemmy.world/api/v3/search"


def tagged(n: int, days_ago: int = 1) -> bytes:
    """A hashtag's feed with ``n`` posts of that age."""
    when = format_datetime(datetime.now(timezone.utc) - timedelta(days=days_ago))
    return re.sub(rb"<pubDate>.*?</pubDate>", f"<pubDate>{when}</pubDate>".encode(), rss("t.example", n))


def found(*rows, **odd):
    return json_resp({"communities": [
        {"community": {"actor_id": url, "nsfw": False, "removed": False, "deleted": False, **odd}, "counts": {"users_active_month": people}} for url, people in rows
    ]})


def test_hashtags_are_one_word_each():
    leads = hashtags(["#Sourdough", "sour dough", "a/b", "x", "Käse", "bread", "more"])
    assert [l["feed_url"] for l in leads] == [f"https://mastodon.social/tags/{t}.rss" for t in ("sourdough", "k%C3%A4se", "bread")]


@pytest.mark.parametrize("address,feed", [
    (f"https://www.youtube.com/channel/{ID}/videos", CHANNEL_FEED), ("https://youtube.com/@some.one", None),
])
def test_a_channel_is_known_by_its_address(address, feed):
    assert channel(address)["feed_url"] == feed


@pytest.mark.parametrize("address", ["https://www.youtube.com/watch?v=x", "https://www.youtube.com/", "https://youtube.com.evil.example/@a", "http://[bad", "soil.example"])
def test_other_addresses_are_no_channel(address):
    assert channel(address) is None


def test_channels_that_a_search_found_come_first_and_once():
    leads = channels(["https://blog.example/", "https://www.youtube.com/@Soil/videos"], ["@soil", "Worms", "not a handle", "../x"])
    assert [l["url"] for l in leads] == ["https://www.youtube.com/@soil", "https://www.youtube.com/@Worms"]


async def test_only_a_channels_own_feed_is_taken_from_its_page():
    page = '<link rel="alternate" type="application/rss+xml" href="https://evil.example/feed">' + "x" * 900_000 + f'<link rel="alternate" type="application/rss+xml" href="{CHANNEL_FEED}">'
    lead = channel("https://www.youtube.com/@soil")
    assert await channel_feed(FakeFetcher({lead["url"]: HttpResponse(200, page.encode(), HTML)}), lead) == CHANNEL_FEED
    assert await channel_feed(FakeFetcher({}), lead) is None


async def test_the_busiest_communities_are_used_wherever_they_live():
    fetcher = FakeFetcher({f"{SEARCH}?q=football": found(("https://lemmy.world/c/football", 2), ("https://sopuli.xyz/c/football", 218), ("https://a.example/c/cfb", 104), ("https://piefed.social/c/football", 99), ("https://c.example/c/AmericanFootball", 500), ("https://c.example/c/footballporn", 900)), f"{SEARCH}?q=soccer": found(("https://b.example/c/soccer", 30))})
    leads = await communities(["football", "Soccer", "no/such"], fetcher)
    assert [l["feed_url"] for l in leads] == [f"https://{x}.xml?sort=New" for x in ("sopuli.xyz/feeds/c/football", "b.example/feeds/c/soccer", "c.example/feeds/c/AmericanFootball")]
    assert len(fetcher.calls) == 2


@pytest.mark.parametrize("reply", [
    found(("https://x.example/c/a", 99), nsfw=True), found(("https://10.0.0.1/c/a", 99)), found(("http://x.example/c/a", 99)), found(("https://x.example/c/a?b", 99)), found((7, 99)),
    json_resp({"communities": [None, {}, {"community": 1, "counts": 2}]}), json_resp({"communities": 7}), json_resp([]), HttpResponse(200, b"<html>"), json_resp({}, 503),
])
async def test_an_unusable_answer_costs_only_the_communities(reply):
    good = found(("https://b.example/c/soil", 30))
    fetcher = FakeFetcher({f"{SEARCH}?q=worms": reply, f"{SEARCH}?q=soil": good})
    assert [l["url"] for l in await communities(["worms", "soil"], fetcher)] == ["https://b.example/c/soil"] and len(fetcher.calls) == 2


async def test_a_slow_search_is_given_up(monkeypatch):
    asked = []

    class Slow:
        async def request(self, *a, **k):
            asked.append(1)
            await asyncio.sleep(30)

    monkeypatch.setattr("reader_core.networks.SEARCH_SECONDS", 0.01)
    assert await communities(["soil"], Slow()) == [] and asked == [1]


async def test_a_draft_mixes_networks_and_sites_without_one_taking_over():
    tags = hashtags(["one", "two", "three"])
    fetcher = FakeFetcher({**{l["feed_url"]: HttpResponse(200, tagged(6)) for l in tags}, **blog("b.example")})
    feeds = await starting_feeds(FEED, ["b.example"], fetcher, model([verdict(1, 0.6), verdict(2, 0.7), verdict(3, 0.9), verdict(4, 0.8)]), tags)
    assert [f["feed_url"] for f in feeds] == [tags[1]["feed_url"], "https://b.example/feed"]
    assert feeds[0]["home"] == "https://mastodon.social/tags/two" and feeds[0]["title"].endswith(" on Mastodon")
    assert feeds[1]["home"] == "https://b.example/"


async def test_an_abandoned_hashtag_is_left_out():
    tags = hashtags(["busy", "thin", "old"])
    bodies = tagged(6), tagged(3), tagged(6, days_ago=90)
    fetcher = FakeFetcher({l["feed_url"]: HttpResponse(200, b) for l, b in zip(tags, bodies)})
    assert [f["feed_url"] for f in await starting_feeds(FEED, [], fetcher, model([verdict(1, 0.8)]), tags)] == [tags[0]["feed_url"]]


async def test_a_network_that_is_down_costs_only_its_own_feeds():
    class Down(FakeFetcher):
        async def request(self, method, url, **kw):
            if "youtube" in url:
                raise OSError("reset")
            return await super().request(method, url, **kw)

    feeds = await starting_feeds(FEED, ["b.example"], Down(blog("b.example")), model([verdict(1, 0.8)]), channels([], ["soil"]))
    assert [f["site"] for f in feeds] == ["b.example"]


def test_a_video_is_read_with_its_description():
    body = f"""<feed xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom"><title>Soil</title><entry><id>yt:video:x</id><title>Worms</title>
      <link rel="alternate" href="https://www.youtube.com/watch?v=x"/><published>2026-12-20T00:00:00+00:00</published>
      <media:group><media:title>Worms</media:title><media:description>All about worms</media:description></media:group></entry></feed>""".encode()
    item, = parse_feed(body, CHANNEL_FEED).items
    assert (item_to_row(item)["title"], item_to_row(item)["body"]) == ("Worms", "All about worms")


async def test_mentions_and_hashtags_in_a_post_are_no_lead(store):  # noqa: F811
    links = "https://social.example/@someone", "https://social.example/tags/soil", "https://b.example/post"
    tag = "https://mastodon.social/tags/soil.rss"
    topic = FEED.model_copy(update={"sources": FeedSpec(id="t", name="Test", intention="learn", rss=[tag, "https://a.example/feed"]).sources})
    for source, sites in ((tag, ["b.example"]), ("https://a.example/feed", ["social.example", "b.example"])):
        store.db.conn.execute("DELETE FROM posts")
        await store.save_posts([linking("1", *links, source_url=source)])
        await store.save_judgments("t", topic.spec_hash, [{"id": "1", "score": 0.9, "exploratory": 0, "reason": None}])
        assert [s["site"] for s in await sites_to_check(store, topic, [])] == sites


async def test_the_model_is_told_about_hashtags_in_our_own_words_only():
    async def prompt(leads, *sites):
        llm = model([verdict(1, 0.8)])
        await starting_feeds(FEED, sites, FakeFetcher({**{l["feed_url"]: HttpResponse(200, tagged(6)) for l in leads}, **blog("b.example")}), llm, leads)
        return [m["content"] for m in llm.fetcher.calls[0][3]["messages"]]

    system, user = await prompt(hashtags(["soil"]))
    assert HASHTAG_NOTE in system and "whole hashtag" in user and "t.example post 0: evals text 0" in user
    assert HASHTAG_NOTE not in (await prompt([], "b.example"))[0]


async def test_only_a_short_title_is_judged_with_its_text():
    lead = channel(f"https://www.youtube.com/channel/{ID}")
    body = tagged(8).replace(b"evals text", b"word " * 60).replace(b"<title>t.example post 1<", b"<title>A title that says enough by itself<")
    llm = model([verdict(1, 0.8)])
    await starting_feeds(FEED, [], FakeFetcher({CHANNEL_FEED: HttpResponse(200, body)}), llm, [lead])
    prompt = llm.fetcher.calls[0][3]["messages"][1]["content"]
    assert "t.example post 0: word word" in prompt and "by itself\n" in prompt and "t.example post 7: word word" in prompt  # all eight fit


async def test_a_feed_that_a_website_names_too_still_counts_for_its_network():
    tags = hashtags(["one", "two", "three"])
    routes = {l["feed_url"]: HttpResponse(200, tagged(6)) for l in tags} | {"https://b.example/": page(tags[0]["feed_url"])}
    feeds = await starting_feeds(FEED, ["b.example"], FakeFetcher(routes), model([verdict(n, 0.8) for n in (1, 2, 3)]), tags)
    assert len(feeds) == 1 and feeds[0]["network"] == "Mastodon"


async def test_slow_networks_do_not_keep_websites_waiting(monkeypatch):
    class Slow(FakeFetcher):
        async def request(self, method, url, **kw):
            if "mastodon" in url:
                await asyncio.sleep(30)
            return await super().request(method, url, **kw)

    monkeypatch.setattr("reader_core.suggest.START_SECONDS", 0.2)
    monkeypatch.setattr("reader_core.suggest.START_AT_ONCE", 2)
    feeds = await starting_feeds(FEED, ["b.example"], Slow(blog("b.example")), model([verdict(1, 0.8)]), hashtags(["one", "two", "three"]))
    assert [f["site"] for f in feeds] == ["b.example"]
