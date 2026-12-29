"""Feeds suggested from links in good posts: which links count, what is fetched, and what is kept."""

import asyncio
import json
import re
import tracemalloc
from datetime import datetime, timedelta, timezone

import pytest

from reader_core.bluesky import post_to_item
from reader_core.edition import Llm, TransientRankingError
from reader_core.feeds import FeedSpec
from reader_core.http import HttpResponse
from reader_core.localdb import SqliteDatabase
from reader_core.models import Item, Person
from reader_core.rss import parse_feed
from reader_core.store import OWNER, Deployment, EditionStore, outside_links
from reader_core.suggest import GUESSES, MAX_FEEDS, MAX_SITES, find_feeds, judge_feeds, search_sites, sites_to_check, starting_feeds
from reader_core.web_search import TavilySearchAdapter
from reader_core.text import site_of

from .conftest import FakeFetcher, json_resp, with_topics
from .test_edition import bsky, rss

FEED = FeedSpec(id="t", name="Test", intention="learn about evals", rss=["https://a.example/feed"], bluesky_queries=["evals"])
HTML = {"content-type": "text/html; charset=utf-8"}


@pytest.fixture
def store():
    return EditionStore(with_topics(SqliteDatabase(), FEED), OWNER)


def linking(id: str, *urls: str, author: str = "", **kw) -> Item:
    content = "".join(f'<a href="{u}">x</a>' for u in urls)
    person = Person(provider="rss", external_id=author) if author else None
    return Item(**{"provider": "rss", "external_id": id, "canonical_url": f"https://a.example/{id}", "title": id, "content": content,
                   "content_is_html": True, "source_url": "https://a.example/feed", "author": person, **kw})


async def ranked(store, *posts: Item, score: float = 0.9):
    await store.save_posts(list(posts))
    await store.save_judgments("t", FEED.spec_hash, [{"id": p.external_id, "score": score, "exploratory": 0, "reason": None} for p in posts])


def page(*feeds: str) -> HttpResponse:
    return HttpResponse(200, "".join(f'<link rel="alternate" type="application/rss+xml" href="{f}">' for f in feeds).encode(), HTML)


def blog(site: str) -> dict[str, HttpResponse]:
    return {f"https://{site}/feed": HttpResponse(200, rss(site, 3)), f"https://{site}/": page("/comments/feed", "/feed")}


def model(ranked: list[dict], status: int = 200) -> Llm:
    reply = json_resp({"choices": [{"message": {"content": json.dumps({"ranked": ranked})}}], "usage": {"prompt_tokens": 9, "completion_tokens": 1}}, status)
    return Llm(FakeFetcher({"https://openrouter.ai": reply}), "K", "m")


def verdict(n: int, score: float, exploratory: bool = False) -> dict:
    return {"id": f"c{n}", "relevance": score, "usefulness": score, "exploratory": exploratory, "reason": "fits"}


# --- links ---

def test_links_to_other_sites_are_kept_with_the_post():
    item = linking("1", "https://b.example/x", "/about", "https://www.a.example/y", "https://b.example/x", "mailto:me@b.example",
                   "http://[bad", "http://127.0.0.1/", "https://u:p@c.example/", "https://c.example:8443/", "https://c.example/")
    assert outside_links(item) == ["https://b.example/x", "https://c.example/"]
    assert outside_links(linking("1", content="see https://b.example", content_is_html=False, linked_url="https://b.example/x")) == ["https://b.example/x"]


@pytest.mark.parametrize("url", ["ftp://b.example/", "http://localhost/", "http://10.0.0.1/", "http://[::1", "https://b.example:99999/", "javascript:alert(1)", ""])
def test_odd_addresses_have_no_site(url):
    assert site_of(url) is None


async def test_links_go_with_a_removed_post(store):
    await ranked(store, linking("1", "https://b.example/x"))
    await Deployment(store.db).mark_removed(["1"])
    assert (await store.posts(["1"]))[0]["links"] == "[]"


# --- looking ---

async def test_a_linked_blog_is_found_by_its_main_feed(store):
    await ranked(store, linking("1", "https://b.example/post?token=secret#top"))
    fetcher = FakeFetcher(blog("b.example"))
    found, = await find_feeds(store, FEED, fetcher)
    assert (found["site"], found["feed_url"], found["title"], found["found_in"]) == ("b.example", "https://b.example/feed", "b.example", ["1"])
    assert found["recent"][0] == "b.example post 2" and found["latest_at"].startswith("2026-12-03")
    assert [c[1] for c in fetcher.calls] == ["https://b.example/", "https://b.example/feed"]


async def test_the_linked_page_is_tried_after_the_home_page_without_its_query(store):
    await ranked(store, linking("1", "https://b.example/~al/post?token=secret#top"))
    fetcher = FakeFetcher({"https://b.example/~al/feed": HttpResponse(200, rss("b.example", 3)), "https://b.example/~al/post": page("/~al/feed")})
    assert len(await find_feeds(store, FEED, fetcher)) == 1
    assert [c[1] for c in fetcher.calls] == ["https://b.example/", "https://b.example/~al/post", "https://b.example/~al/feed"]


async def test_one_post_full_of_links_does_not_fill_the_run(store):
    await ranked(store, linking("1", *(f"https://s{n}.example/" for n in range(MAX_SITES))))
    await ranked(store, linking("2", "https://b.example/"), score=0.6)
    sites = [s["site"] for s in await sites_to_check(store, FEED, [])]
    assert sites[:2] == ["s0.example", "b.example"] and len(sites) == MAX_SITES


async def test_a_blog_that_went_quiet_is_not_suggested(store):
    await ranked(store, linking("1", "https://b.example/"))
    old = {**blog("b.example"), "https://b.example/feed": HttpResponse(200, rss("b.example", 3).replace(b"Dec 2026", b"Dec 2024"))}
    assert await find_feeds(store, FEED, FakeFetcher(old)) == []


async def test_only_good_posts_and_new_ordinary_sites_count(store):
    await ranked(store, linking("1", "https://a.example/own", "https://www.youtube.com/@b", "https://gist.github.com/x", "https://substack.com/@b"))
    await ranked(store, linking("2", "https://b.example/"), score=0.3)
    fetcher = FakeFetcher(blog("b.example"))
    assert await find_feeds(store, FEED, fetcher) == [] and fetcher.calls == []


async def test_sites_more_authors_link_to_go_first(store):
    await ranked(store, linking("1", "https://b.example/", author="x"), *(linking(i, "https://c.example/", author=i) for i in "23"))
    first, second = await sites_to_check(store, FEED, [])
    assert (first["site"], first["found_in"], second["site"]) == ("c.example", ["2", "3"], "b.example")


async def test_the_number_of_feeds_is_limited(store):
    many = [f"s{n}.example" for n in range(MAX_FEEDS + 3)]
    await ranked(store, linking("1", *(f"https://{s}/" for s in many)))
    assert len(await find_feeds(store, FEED, FakeFetcher({k: v for s in many for k, v in blog(s).items()}))) == MAX_FEEDS


async def test_a_site_without_a_new_feed_is_not_fetched_every_day(store):
    followed = {"https://c.example/": page("https://a.example/feed/")}  # the topic's own feed, under another host
    await ranked(store, linking("1", "https://b.example/", "https://c.example/"))
    fetcher = FakeFetcher(followed)
    assert await find_feeds(store, FEED, fetcher) == []
    calls = len(fetcher.calls)
    assert await find_feeds(store, FEED, fetcher) == [] and len(fetcher.calls) == calls


@pytest.mark.parametrize("href", ["http://169.254.169.254/latest", "http://localhost/feed", "https://u:p@b.example/feed", "http://[bad"])
async def test_a_page_cannot_point_us_at_a_private_address(store, href):
    await ranked(store, linking("1", "https://b.example/"))
    fetcher = FakeFetcher({"https://b.example/": page(href)})
    assert await find_feeds(store, FEED, fetcher) == []
    assert {c[1] for c in fetcher.calls} == {"https://b.example/", *(f"https://b.example/{g}" for g in GUESSES)}


async def test_two_sites_with_one_feed_are_suggested_once(store):
    await ranked(store, linking("1", "https://b.example/", "https://c.example/"))
    found = await find_feeds(store, FEED, FakeFetcher({**blog("b.example"), "https://c.example/": page("https://b.example/feed")}))
    assert [f["site"] for f in found] == ["b.example"]


async def test_sites_without_a_feed_do_not_use_up_the_places_for_feeds(store):
    await ranked(store, linking("1", *(f"https://s{n}.example/" for n in range(MAX_FEEDS + 3)), "https://b.example/"))
    assert [f["site"] for f in await find_feeds(store, FEED, FakeFetcher(blog("b.example")))] == ["b.example"]


async def test_the_number_of_visits_is_limited(store):
    await ranked(store, linking("1", *(f"https://s{n}.example/" for n in range(MAX_SITES + 3))))
    fetcher = FakeFetcher({})
    assert await find_feeds(store, FEED, fetcher) == [] and len(fetcher.calls) == MAX_SITES * (1 + len(GUESSES))


async def test_the_best_posts_come_first_and_files_and_big_sites_are_skipped(store):
    await ranked(store, linking("1", "https://b.example/", author="x"), linking("2", "https://b.example/", author="y"), score=0.6)
    await ranked(store, linking("3", "https://c.example/", "https://files.example/a.PDF?x=1", "https://www.nytimes.com/x", "https://academic.oup.com/y"))
    found = await find_feeds(store, FEED, FakeFetcher({**blog("b.example"), **blog("c.example"), **blog("files.example")}))
    assert [f["site"] for f in found] == ["c.example", "b.example"]


@pytest.mark.parametrize("routes,again", [
    ({"https://b.example/": HttpResponse(503, b"")}, True),
    ({"https://b.example/feed": HttpResponse(503, b""), "https://b.example/": page("/feed")}, True),
    ({"https://b.example/feed": HttpResponse(503, b""), "https://b.example/": HttpResponse(200, b"<html>Hello", HTML)}, True),
    ({"https://b.example/": HttpResponse(403, b"")}, False),
])
async def test_a_site_that_was_down_is_tried_again_sooner(store, monkeypatch, routes, again):
    await ranked(store, linking("1", "https://b.example/"))
    assert await find_feeds(store, FEED, FakeFetcher(routes)) == []
    await store.db.run("UPDATE feed_suggestions SET checked_at = ?", (datetime.now(timezone.utc) - timedelta(days=4)).isoformat(timespec="seconds"))
    assert bool(await find_feeds(store, FEED, FakeFetcher(blog("b.example")))) == again


async def test_a_followed_blog_at_another_address_is_not_suggested(store):
    own = [linking(f"own{n}", title=f"b.example post {n}") for n in range(2)]  # 2 of its 3 posts
    await ranked(store, linking("1", "https://b.example/"), *own)
    assert await find_feeds(store, FEED, FakeFetcher(blog("b.example"))) == []


async def test_a_hostile_page_cannot_fill_the_memory(store):
    await ranked(store, linking("1", "https://b.example/"))
    deep = "https://b.example/" + "x" * 1900
    crowded = HttpResponse(200, b"<a href=y>" * 50_000, HTML, deep)
    tracemalloc.start()
    assert await find_feeds(store, FEED, FakeFetcher({"https://b.example/": crowded})) == []
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 20_000_000


@pytest.mark.parametrize("feed", [b"<rss><channel>" + b"<item/>" * 6000 + b"</channel></rss>", b"<a:feed>" + b"<a:entry/>" * 6000 + b"</a:feed>"])
async def test_a_feed_of_countless_entries_is_refused(store, feed):
    await ranked(store, linking("1", "https://b.example/"))
    assert await find_feeds(store, FEED, FakeFetcher({"https://b.example/feed": HttpResponse(200, feed), "https://b.example/": page("/feed")})) == []


async def test_an_overlong_feed_address_does_not_spoil_the_others(store):
    await ranked(store, linking("1", "https://c.example/", "https://b.example/"))
    long = "/x?" + "x" * 2100
    found = await find_feeds(store, FEED, FakeFetcher({"https://c.example/x": HttpResponse(200, rss("c.example", 3)), "https://c.example/": page(long), **blog("b.example")}))
    assert [f["site"] for f in found] == ["b.example"]
    assert (await judge_feeds(store, FEED, found, model([verdict(1, 0.8)])))["suggested"] == 1


async def test_a_site_that_names_no_feed_is_tried_at_the_usual_addresses(store):
    await ranked(store, linking("1", "https://b.example/post"))
    fetcher = FakeFetcher({"https://b.example/rss.xml": HttpResponse(200, rss("b.example", 3)), "https://b.example/": HttpResponse(200, b"<html>Hello", HTML)})
    assert [f["feed_url"] for f in await find_feeds(store, FEED, fetcher)] == ["https://b.example/rss.xml"]
    assert fetcher.calls[-2][1] == "https://b.example/feed"  # answered with a web page, which is no feed


@pytest.mark.parametrize("named", [True, False])
async def test_a_quiet_feed_does_not_hide_an_active_one(store, named):
    await ranked(store, linking("1", "https://b.example/"))
    quiet = HttpResponse(200, rss("b.example", 3).replace(b"Dec 2026", b"Dec 2024"))
    home = page("/feed", "/rss.xml") if named else HttpResponse(200, b"<html>Hello", HTML)
    routes = {"https://b.example/feed": quiet, "https://b.example/rss.xml": HttpResponse(200, rss("b.example", 3)), "https://b.example/": home}
    assert [f["feed_url"] for f in await find_feeds(store, FEED, FakeFetcher(routes))] == ["https://b.example/rss.xml"]


async def test_the_next_feed_is_tried_when_the_first_cannot_be_read(store):
    await ranked(store, linking("1", "https://b.example/"))
    routes = {"https://b.example/x.json": json_resp({"items": []}), **blog("b.example"), "https://b.example/": page("/old.xml", "/x.json", "/feed")}
    assert [f["feed_url"] for f in await find_feeds(store, FEED, FakeFetcher(routes))] == ["https://b.example/feed"]


async def test_a_slow_site_is_cut_off_at_the_deadline(store, monkeypatch):
    class Slow:
        async def request(self, *a, **k):
            await asyncio.sleep(30)

    monkeypatch.setattr("reader_core.suggest.MAX_SECONDS", 0.05)
    await ranked(store, linking("1", "https://b.example/", "https://c.example/"))
    assert await find_feeds(store, FEED, Slow()) == []
    assert [(r["site"], r["state"]) for r in await store.db.all("SELECT * FROM feed_suggestions")] == [("b.example", "failed")]


async def test_links_in_bluesky_text_and_exploratory_posts_count(store):
    facets = [{"features": [{"$type": "app.bsky.richtext.facet#link", "uri": "https://b.example/x"}, {"tag": "t"}]}, None, {"features": 7}]
    item = post_to_item(bsky(1, facets=facets))
    await store.save_posts([item])
    await store.save_judgments("t", FEED.spec_hash, [{"id": item.external_id, "score": 0.45, "exploratory": 1, "reason": None}])
    assert [s["site"] for s in await sites_to_check(store, FEED, [])] == ["b.example"]


# --- judging ---

async def test_only_feeds_that_suit_the_topic_are_suggested(store):
    await ranked(store, linking("1", *(f"https://{s}.example/" for s in "bcde")))
    found = await find_feeds(store, FEED, FakeFetcher({k: v for s in "bcde" for k, v in blog(f"{s}.example").items()}))
    llm = model([verdict(1, 0.8), verdict(2, 0.35), verdict(3, 0.45)])  # the fourth is left out
    out = await judge_feeds(store, FEED, found, llm)
    assert out["suggested"] == 2 and out["usage"]["prompt_tokens"] == 9
    first, second = await store.suggestions()
    assert (first["site"], second["site"]) == ("b.example", "d.example")
    assert first["reason"] == "fits" and [p["id"] for p in first["found_in"]] == ["1"]
    assert "b.example post 0" in llm.fetcher.calls[0][3]["messages"][1]["content"]
    assert await find_feeds(store, FEED, FakeFetcher({})) == []  # all four have been looked at
    turned_down = await store.db.all("SELECT * FROM feed_suggestions WHERE state = 'none' ORDER BY site")
    assert [(r["site"], r["title"], r["score"], r["reason"]) for r in turned_down] == [("c.example", "c.example", 0.35, "fits"), ("e.example", "e.example", 0, None)]


async def test_a_failed_judgment_leaves_the_feeds_for_a_later_run(store):
    await ranked(store, linking("1", "https://b.example/"))
    found = await find_feeds(store, FEED, FakeFetcher(blog("b.example")))
    with pytest.raises(TransientRankingError):
        await judge_feeds(store, FEED, found, model([], status=503))
    assert (await judge_feeds(store, FEED, found, model([], status=400)))["note"]
    assert len(await find_feeds(store, FEED, FakeFetcher(blog("b.example")))) == 1


# --- feeds for a new topic ---

async def test_a_new_topic_starts_with_the_feeds_that_work_and_fit():
    fetcher = FakeFetcher({k: v for s in "bcd" for k, v in blog(f"{s}.example").items()})
    llm = model([verdict(1, 0.5), verdict(2, 0.9), verdict(3, 0.2)])
    named = ["b.example", "https://c.example/blog", "www.b.example", "madeup.example", "d.example", "reddit.com", "http://10.0.0.1", "not a site", "http://[bad"]
    assert [f["feed_url"] for f in await starting_feeds(FEED, named, fetcher, llm)] == ["https://c.example/feed", "https://b.example/feed"]
    assert not any("reddit" in c[1] or "10.0" in c[1] for c in fetcher.calls)


async def test_no_working_feed_costs_no_judging():
    llm = model([])
    assert await starting_feeds(FEED, [], FakeFetcher({}), llm) == [] == await starting_feeds(FEED, ["madeup.example"], FakeFetcher({}), llm)
    assert llm.fetcher.calls == []


@pytest.mark.parametrize("limit", ["START_SECONDS", "START_SITE_SECONDS"])
async def test_a_slow_or_broken_site_does_not_hold_up_a_new_topic(monkeypatch, limit):
    class Mixed(FakeFetcher):
        async def request(self, method, url, **kw):
            if "slow" in url:
                await asyncio.sleep(30)
            if "broken" in url:
                raise OSError("reset")
            return await super().request(method, url, **kw)

    monkeypatch.setattr(f"reader_core.suggest.{limit}", 0.2)
    found = await starting_feeds(FEED, ["slow.example", "broken.example", "b.example"], Mixed(blog("b.example")), model([verdict(1, 0.8)]))
    assert [f["site"] for f in found] == ["b.example"]


async def test_a_bare_address_is_visited_once():
    fetcher = FakeFetcher({"https://b.example": page("/feed")})
    assert await starting_feeds(FEED, ["b.example"], fetcher, model([])) == []
    assert [c[1] for c in fetcher.calls] == ["https://b.example/", "https://b.example/feed"]


async def test_web_searches_take_turns_and_may_fail():
    class Search(FakeFetcher):
        async def request(self, method, url, **kw):
            q = kw["json_body"]["query"]
            return json_resp({"results": [{"url": f"https://{q}{n}.example/x"} for n in range(2)]}, 500 if q == "bad" else 200) if q != "null" else json_resp(None)

    found = await search_sites(["a", "bad", "null", "b"], TavilySearchAdapter(Search({}), "K"))
    assert found == ["https://a0.example/x", "https://b0.example/x", "https://a1.example/x", "https://b1.example/x"]
    assert await search_sites([], TavilySearchAdapter(Search({}), "K")) == []


async def test_an_undated_feed_is_left_out_of_a_new_topic():
    undated = re.sub(rb"<pubDate>.*?</pubDate>", b"", rss("b.example", 3))
    routes = {"https://b.example/feed": HttpResponse(200, undated), "https://b.example/": page("/feed", "/rss.xml")}
    assert await starting_feeds(FEED, ["b.example"], FakeFetcher(routes), model([verdict(1, 0.9)])) == []
    routes = {"https://b.example/rss.xml": HttpResponse(200, rss("b.example", 3)), **routes}
    found, = await starting_feeds(FEED, ["b.example"], FakeFetcher(routes), model([verdict(1, 0.9)]))
    assert found["feed_url"] == "https://b.example/rss.xml"


async def test_giving_up_on_a_draft_stops_its_visits():
    stopped = []

    class Slow:
        async def request(self, method, url, **kw):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                stopped.append(url)
                raise

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(starting_feeds(FEED, ["b.example", "c.example"], Slow(), model([])), 0.05)
    assert len(stopped) == 2


@pytest.mark.parametrize("body", [
    b"<?xml version='1.0'?><!--" + b"x" * 30_000 + b"--><rss version='2.0'><channel><item><link>https://b.example/1</link></item></channel></rss>",
    b'<my-atom:feed xmlns:my-atom="http://www.w3.org/2005/Atom"><my-atom:entry><my-atom:link href="https://b.example/1"/></my-atom:entry></my-atom:feed>',
    "<?xml version='1.0' encoding='utf-16'?><rss version='2.0'><channel><item><link>https://b.example/1</link></item></channel></rss>".encode("utf-16"),
])
def test_an_unusual_feed_is_still_read_as_one(body):
    assert len(parse_feed(body, "https://b.example/feed").items) == 1
