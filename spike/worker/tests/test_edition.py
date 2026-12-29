"""Daily editions: gathering, ranking, selection, publishing and the reading page."""

import json
import re
import tracemalloc
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlsplit

import pytest

from reader_core.bluesky import BlueskyAdapter, post_to_item
from reader_core.edition import Llm, TransientRankingError, choose, gather, latest_versions, publish_edition, rank_batch, shortlist, source_groups
from reader_core.edition_cli import build, write_pages
from reader_core.feeds import FEEDS, FeedSpec
from reader_core.http import HttpResponse
from reader_core.localdb import SqliteDatabase
from reader_core.models import Item, Person, RetrievalRequest
from reader_core.page import AI_LABEL, LABEL_CHARS, render_edition, render_empty, render_saved
from reader_core.rss import RssAdapter, parse_feed, without_revision_note
from reader_core.store import OWNER, Deployment, EditionStore
from reader_core.text import excerpt, html_to_text, url_key

from .conftest import json_resp, with_topics

DAY = "2026-12-23"
SETTINGS = {"BLUESKY_HANDLE": "me", "BLUESKY_APP_PASSWORD": "pw"}.get


def feed(**kw) -> FeedSpec:
    base = dict(id="t", name="Test feed", intention="learn about agent evals", focus=["evals"],
                rss=["https://a.example/feed", "https://b.example/feed"], bluesky_queries=["agent evals"], max_per_author=30)
    return FeedSpec(**{**base, **kw})


def rss(site: str, n: int, start: int = 0) -> bytes:
    items = "".join(
        f"<item><title>{site} post {i}</title><link>https://{site}/{i}</link><guid>{i}</guid>"
        f"<description>&lt;p&gt;evals text {i}&lt;/p&gt;</description><pubDate>Tue, 0{i % 9 + 1} Dec 2026 10:00:00 GMT</pubDate></item>"
        for i in range(start, start + n))
    return f'<rss version="2.0"><channel><title>{site}</title><link>https://{site}/</link>{items}</channel></rss>'.encode()


def bsky(n: int, text: str = "evals are hard", **record) -> dict:
    return {"uri": f"at://did:plc:u{n}/app.bsky.feed.post/{n}",
            "author": {"did": f"did:plc:u{n}", "handle": f"u{n}.bsky.social", "displayName": f"User {n}"},
            "record": {"text": text, "createdAt": "2026-12-20T00:00:00Z", **record}}


class World:
    """Fake internet: two feeds, Bluesky and a model that scores every candidate."""

    def __init__(self, a=20, b=20, posts=5, score=0.9, explore_every=3):
        self.feeds = {"a.example": rss("a.example", a), "b.example": rss("b.example", b)}
        self.posts = [bsky(i) for i in range(posts)]
        self.deleted: set[str] = set()
        self.score, self.explore_every = score, explore_every
        self.llm_status, self.llm_calls, self.prompts = 200, 0, []

    async def request(self, method, url, *, headers=None, json_body=None):
        parts = urlsplit(url)
        if parts.netloc in self.feeds:
            body = self.feeds[parts.netloc]
            return HttpResponse(200, body) if body else HttpResponse(503, b"")
        if "createSession" in url:
            return json_resp({"accessJwt": "J"})
        if "searchPosts" in url:
            return json_resp({"posts": self.posts})
        if "getPosts" in url:
            return json_resp({"posts": [{"uri": u} for _, u in parse_qsl(parts.query) if u not in self.deleted]})
        if parts.netloc == "openrouter.ai":
            self.llm_calls += 1
            prompt = json_body["messages"][1]["content"]
            self.prompts.append(prompt)
            if self.llm_status != 200:
                return json_resp({"error": "x"}, status=self.llm_status)
            n = prompt.count("<candidate ")
            ranked = [{"id": f"c{i}", "relevance": self.score, "usefulness": self.score, "exploratory": i % self.explore_every == 0, "reason": f"fits {i}"} for i in range(1, n + 1)]
            return json_resp({"choices": [{"message": {"content": json.dumps({"ranked": ranked})}}], "usage": {"prompt_tokens": 100, "completion_tokens": 10, "cost": 0.001}})
        raise ConnectionError(url)


@pytest.fixture
def store():
    return EditionStore(with_topics(SqliteDatabase(), feed()), OWNER)


def post(id: str, url: str | None = None, source: str = "https://a.example/feed", **kw) -> Item:
    return Item(**{"provider": "rss", "external_id": id, "canonical_url": url or f"https://x.example/{id}", "title": id, "source_url": source, **kw})


async def run(store, f, world, day=DAY):
    return await build(store, f, day, world, SETTINGS, Llm(world, "K", "m"))


# --- the whole run ---

async def test_edition_fills_ten_focused_and_five_exploratory(store):
    result = await run(store, feed(), World())
    ed = await store.edition("t")
    assert result["state"] == "published" and ed["ranker"] == "llm"
    assert [i["exploratory"] for i in ed["items"]] == [0] * 10 + [1] * 5
    assert {i["provider"] for i in ed["items"]} == {"rss", "bluesky"}
    assert result["usage"]["prompt_tokens"] == 200  # 45 candidates, 2 batches


async def test_second_run_the_same_day_changes_nothing(store):
    world = World()
    await run(store, feed(), world)
    before, calls = await store.edition("t"), world.llm_calls
    assert (await run(store, feed(), world))["state"] == "already_published"
    assert await store.edition("t") == before and world.llm_calls == calls


async def test_next_day_shows_new_posts_without_paying_to_rank_them_again(store):
    world = World()
    await run(store, feed(), world)
    calls = world.llm_calls
    await run(store, feed(), world, "2026-12-24")
    first, second = await store.edition("t", DAY), await store.edition("t", "2026-12-24")
    assert second["items"] and not {i["id"] for i in first["items"]} & {i["id"] for i in second["items"]}
    assert world.llm_calls == calls  # everything was judged on day one
    assert await store.neighbours("t", "2026-12-24") == (DAY, None)


async def test_a_dead_source_does_not_stop_the_edition(store):
    world = World()
    world.feeds["a.example"] = b""
    result = await run(store, feed(), world)
    assert result["state"] == "published"
    assert result["source_errors"] == ["https://a.example/feed: HTTP 503"]


async def test_switching_off_bluesky_leaves_an_rss_edition(store):
    await run(store, feed(sources=["rss"]), World())
    assert {i["provider"] for i in (await store.edition("t"))["items"]} == {"rss"}


async def test_nothing_good_enough_publishes_nothing_and_the_day_stays_open(store):
    world = World(score=0.1)
    assert (await run(store, feed(), world))["state"] == "empty"
    assert await store.edition("t") is None
    world.feeds["a.example"], world.score = rss("a.example", 5, start=50), 0.9
    assert (await run(store, feed(), world))["state"] == "published"


async def test_model_outage_falls_back_to_keywords_and_keeps_posts_for_later(store):
    world = World()
    world.llm_status = 503
    await run(store, feed(), world)
    ed = await store.edition("t")
    assert ed["ranker"] == "keyword" and ed["items"]
    page = render_edition([feed()], feed(), ed)
    assert "matching words only" in page and AI_LABEL not in page
    assert page.count("<p>Matches ") == len(ed["items"]) == sum(bool(i["reason"].removeprefix("Matches ")) for i in ed["items"])
    world.llm_status = 200
    assert (await run(store, feed(), world, "2026-12-24"))["ranker"] == "llm"


# --- stages ---

async def test_shortlist_takes_turns_between_sources(store):
    f, world = feed(), World(a=30, b=3, posts=2)
    got = [await gather(store, f, p, s, world, SETTINGS) for p, s in source_groups(f)]
    ids = await shortlist(store, f, [s for g in got for s in g.sources], limit=9)
    rows = await store.posts(ids)
    assert [urlsplit(r["url"]).netloc for r in rows[:3]] == ["a.example", "b.example", "bsky.app"]
    assert len(ids) == 9 and sum(r["url"].startswith("https://b.") for r in rows) == 3


async def test_same_page_from_two_sources_is_one_candidate(store):
    items = [Item(provider="rss", external_id=i, canonical_url=u, title="x") for i, u in
             [("1", "https://www.x.example/p/?utm_source=rss"), ("2", "http://x.example/p")]]
    await store.save_posts(items)
    assert await shortlist(store, feed(), [["1"], ["2"]]) == ["1"]


async def test_busy_model_asks_for_a_retry_and_bad_output_does_not(store):
    world = World()
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="x")])
    world.llm_status = 429
    with pytest.raises(TransientRankingError):
        await rank_batch(store, feed(), ["1"], Llm(world, "K", "m"))
    world.llm_status = 400
    assert "HTTP 400" in (await rank_batch(store, feed(), ["1"], Llm(world, "K", "m")))["note"]
    assert await shortlist(store, feed(), [["1"]]) == ["1"]  # still unranked


async def test_dropped_connection_asks_for_a_retry(store):
    class Down:
        async def request(self, *a, **k):
            raise ConnectionError("reset")

    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="x")])
    with pytest.raises(TransientRankingError):
        await rank_batch(store, feed(), ["1"], Llm(Down(), "K", "m"))


async def test_model_sees_short_ids(store):
    world = World(posts=1)
    await store.save_posts([post_to_item(world.posts[0])])
    await rank_batch(store, feed(), [world.posts[0]["uri"]], Llm(world, "K", "m"))
    assert "at://" not in world.prompts[0] and 'id="c1"' in world.prompts[0]


def test_choose_limits_authors_and_respects_the_floor():
    rows = [{"id": str(n), "url_key": f"k{n}", "author_key": "same", "score": 0.9, "exploratory": 0, "reason": ""} for n in range(4)]
    rows += [{"id": "low", "url_key": "low", "author_key": "x", "score": 0.45, "exploratory": 0, "reason": ""},
             {"id": "near", "url_key": "near", "author_key": "y", "score": 0.45, "exploratory": 1, "reason": ""}]
    assert [p["id"] for p in choose(feed(max_per_author=2), rows)] == ["0", "1", "near"]


async def test_losing_a_race_leaves_the_first_edition(store):
    await store.save_posts([Item(provider="rss", external_id=i, canonical_url=f"https://x.example/{i}", title=i) for i in "ab"])
    pick = lambda i: [{"id": i, "score": 1, "exploratory": 0, "reason": None}]
    assert await store.publish("one", "t", DAY, "llm", pick("a"), {})
    assert not await store.publish("two", "t", DAY, "llm", pick("b"), {})
    assert await store.publish("one", "t", DAY, "llm", pick("a"), {})  # a retried step
    assert [i["id"] for i in (await store.edition("t"))["items"]] == ["a"]
    # "b" was only in the losing run, so it can still be shown
    assert [r["id"] for r in await store.unseen(feed(), ["a", "b"])] == ["b"]


async def test_deleted_bluesky_posts_disappear(store):
    world = World(a=0, b=0, posts=3)
    f = feed()
    await run(store, f, world)
    world.deleted = {world.posts[0]["uri"]}
    adapter = BlueskyAdapter(world, "me", "pw")
    checked, gone = await adapter.missing(await Deployment(store.db).posts_to_check("bluesky"))
    assert len(checked) == 3
    await Deployment(store.db).mark_removed(gone)
    page = render_edition([f], f, await store.edition("t"))
    assert page.count("removed by its author") == 1 and "User 0" not in page and "User 1" in page


async def test_bluesky_outage_hides_nothing():
    class Down:
        async def request(self, *a, **k):
            return HttpResponse(502, b"")

    assert await BlueskyAdapter(Down()).missing(["at://x/y/z"]) == ([], [])


@pytest.mark.parametrize("limited,ok", [(1, True), (9, False)])
async def test_a_rate_limited_search_is_tried_again(monkeypatch, limited, ok):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    class Limited(World):
        async def request(self, method, url, **k):
            if "searchPosts" in url and len(waits) < limited:
                return json_resp({"error": "RateLimitExceeded"}, status=429)
            return await super().request(method, url, **k)

    monkeypatch.setattr("reader_core.bluesky.asyncio.sleep", sleep)
    result = await BlueskyAdapter(Limited(), "me", "pw").retrieve(RetrievalRequest(query="q"))
    assert bool(result.items) == ok and waits == ([5] if ok else [5, 15])


async def test_rejected_bluesky_login_is_reported_and_tried_once():
    class Rejects:
        logins = 0

        async def request(self, method, url, **k):
            self.logins += "createSession" in url
            return json_resp({"error": "AuthenticationRequired"}, status=401 if "createSession" in url else 403)

    f, s = Rejects(), EditionStore(SqliteDatabase(), OWNER)
    got = await gather(s, feed(), "bluesky", ["one", "two"], f, SETTINGS)
    assert f.logins == 1 and all("login was rejected with HTTP 401" in e for e in got.errors)


async def test_bluesky_replies_are_skipped_and_link_cards_kept(store):
    card = {"$type": "app.bsky.embed.external", "external": {"uri": "https://x.example/essay", "title": "An essay"}}
    world = World()
    world.posts = [bsky(1, reply={"parent": {}}), bsky(2, embed=card), bsky(3, embed={"media": card})]
    await gather(store, feed(), "bluesky", ["q"], world, SETTINGS)
    rows = await store.posts([p["uri"] for p in world.posts])
    assert [r["linked_title"] for r in rows] == ["An essay", "An essay"]


# --- what may be published ---

async def test_posts_from_a_source_that_is_now_off_are_not_published(store):
    world = World()
    await run(store, feed(), world)  # leaves judged posts from every source for later
    await run(store, feed(sources=["rss"], rss=["https://a.example/feed"]), world, "2026-12-24")
    assert {i["source"] for i in (await store.edition("t", "2026-12-24"))["items"]} == {"https://a.example/feed"}


async def test_a_retried_publish_keeps_the_edition_and_its_run(store):
    f = feed()
    await store.save_posts([post(str(n)) for n in range(4)])
    await store.save_judgments("t", f.spec_hash, [{"id": str(n), "score": 0.9, "exploratory": 0, "reason": None} for n in range(4)])
    first = await publish_edition(store, f, DAY, "r", [], {}, {})
    before = await store.edition("t")
    await store.save_posts([post("late")])
    await store.save_judgments("t", f.spec_hash, [{"id": "late", "score": 1, "exploratory": 0, "reason": None}])
    assert await publish_edition(store, f, DAY, "r", [], {}, {}) == first
    assert first["state"] == "published" and first["items"] == 4 and await store.edition("t") == before


async def test_a_failed_publish_leaves_nothing_behind(store):
    await store.save_posts([post("a")])
    await store.db.run("DROP TABLE edition_runs")
    with pytest.raises(Exception):
        await store.publish("r", "t", DAY, "llm", [{"id": "a", "score": 1, "exploratory": 0, "reason": None}], {})
    assert not await store.has_edition("t", DAY)
    assert await store.db.all("SELECT * FROM edition_items") == []


async def test_keywords_never_bring_back_a_post_the_model_rejected(store):
    f = feed()
    await store.save_posts([post("rejected", title="evals"), post("unjudged", title="evals too")])
    await store.save_judgments("t", f.spec_hash, [{"id": "rejected", "score": 0, "exploratory": 0, "reason": None}])
    await publish_edition(store, f, DAY, "r", ["rejected", "unjudged"], {}, {"ranking_problems": ["batch 1 failed"]})
    ed = await store.edition("t")
    assert ed["ranker"] == "keyword" and [i["id"] for i in ed["items"]] == ["unjudged"]


async def test_a_page_judged_under_one_source_is_not_ranked_again_under_another(store):
    f = feed()
    await store.save_posts([post("1", "https://x.example/p"), post("2", "https://x.example/p", source="https://b.example/feed")])
    await store.save_judgments("t", f.spec_hash, [{"id": "1", "score": 0.2, "exploratory": 0, "reason": None}])
    assert await store.unseen(f, ["2"]) == []
    without_a = feed(rss=["https://b.example/feed"])
    assert [r["id"] for r in await store.unseen(without_a, ["2"])] == ["2"]


async def test_a_feed_cannot_replace_another_feeds_post(store):
    def body(link):
        return f'<rss version="2.0"><channel><title>x</title><link>https://x.example/</link><item><title>t</title><guid>https://a.example/1</guid><link>{link}</link></item></channel></rss>'.encode()

    mine = parse_feed(body("https://a.example/1"), "https://a.example/feed").items
    theirs = parse_feed(body("https://evil.example/"), "https://b.example/feed").items
    await store.save_posts(mine)
    await store.save_posts(theirs)
    assert (await store.posts([mine[0].external_id]))[0]["url"] == "https://a.example/1"


async def test_a_redirected_feed_keeps_its_configured_address(store):
    class Moved(World):
        async def request(self, *a, **k):
            r = await super().request(*a, **k)
            return HttpResponse(r.status, r.body, url="https://moved.example/feed.xml")

    f = feed(favorites=["https://b.example/feed"], sources=["rss"])
    got = await gather(store, f, "rss", f.listed("rss"), Moved(), SETTINGS)
    rows = await store.posts(await shortlist(store, f, got.sources, limit=5))
    assert [r["source"] for r in rows] == ["https://a.example/feed"] + ["https://b.example/feed"] * 4


async def test_a_late_fetch_does_not_bring_back_a_removed_post(store):
    await store.save_posts([post("a", content="text")])
    await Deployment(store.db).mark_removed(["a"])
    await store.save_posts([post("a", content="text")])
    row = (await store.posts(["a"]))[0]
    assert row["removed_at"] and not row["body"]


async def test_deletion_checks_reach_every_post_in_turn(store):
    await store.save_posts([post(i, provider="bluesky") for i in "abc"])
    await store.save_judgments("t", "h", [{"id": i, "score": 1, "exploratory": 0, "reason": None} for i in "abc"])
    seen = []
    for _ in range(3):
        ids = await Deployment(store.db).posts_to_check("bluesky", limit=1)
        await Deployment(store.db).mark_checked(ids)
        seen += ids
    assert sorted(seen) == ["a", "b", "c"]


async def test_plain_text_atom_fields_keep_their_markup(store):
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>f</title><link href="https://a.example/"/>
      <entry><id>1</id><link href="https://a.example/1"/><title>Use &lt;article&gt; in HTML</title><content type="text">if a &lt;b&gt; c</content></entry>
      <entry><id>2</id><link href="https://a.example/2"/><title type="html">Use &lt;b&gt;bold&lt;/b&gt;</title><content type="html">&lt;p&gt;one&lt;/p&gt;</content></entry></feed>"""
    items = parse_feed(atom, "https://a.example/feed").items
    await store.save_posts(items)
    assert [(r["title"], r["body"]) for r in await store.posts([i.external_id for i in items])] == [("Use <article> in HTML", "if a <b> c"), ("Use bold", "one")]


async def test_local_pages_link_to_each_other(store, tmp_path):
    with_topics(store.db)
    await store.save_posts([post("a")])
    for f in ("ai-agents", "protocols"):
        await store.publish(f, f, DAY, "llm", [{"id": "a", "score": 1, "exploratory": 0, "reason": None}], {})
    pages = await write_pages(store, tmp_path, DAY)
    assert [p.name for p in pages] == [f"ai-agents-{DAY}.html", f"protocols-{DAY}.html"]
    html = pages[0].read_text()
    assert f'href="protocols-{DAY}.html"' in html and 'href="/f/' not in html and "Philosophy" not in html


# --- Blygger ---

def test_blygger_revisions_are_one_post():
    def item(v, title):
        return f'<item><guid isPermaLink="false">blyg:abc:v{v}</guid><link>https://b.example/f/abc/</link><title>{title}</title></item>'

    body = f'<rss version="2.0"><channel><title>b</title><link>https://b.example/</link>{item(3, "new")}{item(2, "old")}</channel></rss>'.encode()
    items = parse_feed(body, "https://b.example/feed.xml").items
    assert items[0].external_id == items[1].external_id
    assert [i.title for i in latest_versions(items)] == ["new"]


@pytest.mark.parametrize("guid,title,body,expected", [
    ("blyg:a:v3", "Figures added. — III. The thicket 11. Between dark fo…", "<h2>III. The thicket</h2><h3>11. Between dark forests</h3>", "III. The thicket 11. Between dark fo…"),
    ("blyg:a:v2", "Revised. — RFC-10 — Unbundled origins", "<h1>RFC-10 — Unbundled origins</h1>", "RFC-10 — Unbundled origins"),
    ("blyg:a:v2", "Fixed transclusion — Reader re-checks: The rea…", "<p>In response to X</p><blockquote>theirs</blockquote><p>Reader re-checks: The reader</p>", "Reader re-checks: The rea…"),
    ("blyg:a:v2", "Protocols — a history", "<p>Long ago</p>", "Protocols — a history"),
    ("blyg:a:v1", "Studio 0.83.0 released. — Blygger Studio 0.83.0: fas…", "<p>Blygger Studio 0.83.0: faster</p>", "Blygger Studio 0.83.0: fas…"),
    ("blyg:a:v1", "RFC-9 — Mentions", "<h1>RFC-9 — Mentions</h1><h2>Mentions</h2>", "RFC-9 — Mentions"),
    ("https://x.example/1", "Note — Long ago", "<p>Long ago</p>", "Note — Long ago"),
    ("blyg:a:v1", "RFC-9 —  Mentions", "<h1>RFC-9 —  Mentions</h1><h2>Mentions</h2>", "RFC-9 —  Mentions"),
    ("blyg:a:v2", "Updated for v2 — Getting started", "<h1>Getting started</h1><p>Updated for v2 — Getting started</p>", "Getting started"),
    ("blyg:a:v3", "minor: Added a subtitle. — In an alternate universe: checks [image]", "<p>In response to X</p><p>In an alternate universe: checks</p>", "In an alternate universe: checks [image]"),
    ("blyg:a:v1", "Something — …", "<p>Long ago</p>", "Something — …"),
])
def test_blygger_revision_notes_are_not_part_of_the_title(guid, title, body, expected):
    assert without_revision_note(title, guid, body) == expected


def test_matching_a_title_does_not_copy_a_long_post():
    body = "<p>" + "</p><p>".join(["word " * 12_000] * 50) + "</p>"
    tracemalloc.start()
    without_revision_note("A note — A title", "blyg:a:v1", body)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 8 * len(body)  # parsing alone takes a few copies; the old code took 50


async def test_a_timed_out_source_says_so():
    class Slow:
        async def request(self, *args, **kw):
            raise TimeoutError()

    result = await RssAdapter(Slow()).retrieve(RetrievalRequest(source="https://a.example/feed"))
    assert result.errors[0].message == "TimeoutError"


async def test_essays_are_ranked_before_one_line_notes(store):
    texts = {"note": "short", "reply": "<blockquote>" + "their words " * 60 + "</blockquote>ok", "essay": "my own words " * 60}
    await store.save_posts([Item(provider="rss", external_id=i, canonical_url=f"https://x.example/{i}", title=i, content=t, content_is_html=True) for i, t in texts.items()])
    assert await shortlist(store, feed(), [list(texts)]) == ["essay", "note", "reply"]


async def test_favorites_get_more_posts_ranked(store):
    f, world = feed(favorites=["https://b.example/feed"], sources=["rss"]), World()
    got = await gather(store, f, "rss", f.listed("rss"), world, SETTINGS)
    rows = await store.posts(await shortlist(store, f, got.sources, limit=10))
    assert [urlsplit(r["url"]).netloc[0] for r in rows] == list("abbbbabbbb")


# --- text ---

def test_html_becomes_plain_text_with_quotes_marked():
    assert html_to_text("<p>One <b>two</b>\nthree</p><script>x()</script><blockquote><p>theirs</p></blockquote><p>mine &lt;3</p>") == "One two three\n> theirs\nmine <3"


def test_excerpt_cuts_at_a_word():
    assert excerpt("alpha beta gamma", 12) == "alpha beta…"
    assert excerpt("alpha beta", 10) == "alpha beta"


def test_url_key_ignores_noise_but_not_the_page():
    assert url_key("https://www.X.example/a/?utm_source=q&id=1#top") == url_key("http://x.example/a?id=1")
    assert url_key("https://x.example/a?id=1") != url_key("https://x.example/a?id=2")


# --- page ---

async def test_page_escapes_everything_from_sources(store):
    evil = '<script>alert(1)</script>"\'><img src=x>'
    await store.save_posts([Item(
        provider="bluesky", external_id="1", canonical_url="https://bsky.app/profile/x/post/1", content=evil,
        author=Person(provider="bluesky", external_id="d", display_name=evil), linked_url='https://x.example/"onclick="x', linked_title=evil,
        published_at=datetime(2026, 1, 2, tzinfo=timezone.utc))])
    await store.publish("e", "t", DAY, "llm", [{"id": "1", "score": 1, "exploratory": 0, "reason": evil}], {"source_errors": [evil], "sources_ok": 1})
    page = render_edition([feed()], feed(), await store.edition("t"))
    assert page.count("<script") == 1 and "<script>alert" not in page and "<img" not in page and '"onclick' not in page
    assert "2 January 2026" in page


async def test_only_links_to_other_sites_open_a_new_tab(store):
    author = Person(provider="bluesky", external_id="d", display_name="A", links=[{"kind": "bluesky", "url": "https://bsky.app/profile/a", "evidence": "x"}])
    await store.save_posts([post("a", provider="bluesky", author=author, linked_url="https://y.example/essay")])
    await store.publish("e", "t", DAY, "llm", [{"id": "a", "score": 1, "exploratory": 0, "reason": None}], {})
    page = render_edition([feed()], feed(), await store.edition("t"), older="2026-12-22")
    links = re.findall(r'<a href="([^"]*)"([^>]*)>', page)
    outside = [attrs for href, attrs in links if href.startswith("http")]
    # The one exception is the sign-in link, which must not leave a page with typed text.
    assert len(outside) == 2 and all('target="_blank" rel="noopener noreferrer"' in a for a in outside)
    assert [href for href, attrs in links if "_blank" in attrs and href.startswith("/")] == ["/topics"] and len(links) > 3


async def test_an_edition_shows_titles_and_reasons_but_no_post_text(store):
    await store.save_posts([
        post("a", title="A title", content="Opening words. " * 60),
        post("b", provider="bluesky", title=None, content="\nFirst line of a post\nSecond line", linked_url="https://y.example/essay", linked_title="An essay"),
        post("c", provider="bluesky", title=None, content="", linked_url="https://y.example/other", linked_title="Another essay"),
        post("d", title=None, content="word " * 100),
    ])
    await store.publish("e", "t", DAY, "llm", [{"id": i, "score": 1, "exploratory": 0, "reason": f"because {i}"} for i in "abcd"], {})
    page = render_edition([feed()], feed(), await store.edition("t"))
    titles = re.findall(r"<h3><a [^>]*>([^<]*)</a></h3>", page)
    assert titles[:3] == ["A title", "First line of a post", "Another essay"] and titles[3].endswith("word…") and len(titles[3]) <= LABEL_CHARS + 1
    assert all(f"<p>{AI_LABEL}because {i}</p>" in page for i in "abcd")
    assert "Opening words" not in page and "Second line" not in page
    await store.save("a")
    assert "Opening words" in render_saved([feed()], await store.saved())  # kept posts still show their text


def test_page_before_the_first_edition():
    assert "after the next daily run" in render_empty([feed()], feed(), None)


# --- configuration ---

def test_configured_feeds():
    assert [f.id for f in FEEDS] == ["ai-agents", "philosophy", "protocols"]
    for f in FEEDS:
        feeds = f.listed("rss")
        assert feeds and f.listed("bluesky") and len(set(feeds)) == len(feeds)
    assert "https://venkateshrao.com/blyg/feed.xml" in [s.value for s in FEEDS[2].sources if s.favorite]
