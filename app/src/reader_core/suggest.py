"""Suggest new feeds for a topic, found through links in its good posts.

    find_feeds -> judge_feeds -> the Suggested page, where the reader decides

Nothing is subscribed to here. Links in posts are untrusted, so only a few
sites are looked at per run, only by GET, without the link's query string, and
only at public addresses; the fetcher checks every redirect and caps the size.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from urllib.parse import urlsplit

from pydantic import HttpUrl, TypeAdapter, ValidationError

from .discovery import autodiscover_feeds
from .edition import Llm, ask_model
from .feeds import FeedSpec
from .http import Fetcher, ResponseTooLarge, UnsafeRedirect
from .models import Item, RetrievalRequest, RetrievalResult
from .networks import MASTODON, channel_feed, in_use
from .rss import RssAdapter
from .safety import check_public_url
from .store import EditionStore, item_to_row
from .text import excerpt, site_of, url_key
from .web_search import TavilySearchAdapter

MAX_FEEDS = 6  # judged per topic per run
MAX_SITES = 20  # visited per topic per run to find them; many have no feed
MAX_SECONDS = 240  # for all those visits, well within a Workflow step's 10 minutes
QUIET_AFTER = timedelta(days=365)  # a blog with nothing newer isn't worth following
MAX_RECENT = 8  # latest posts the model judges a feed by
MAX_TRIES = 3  # feeds tried per page
MAX_PAGE_BYTES = 500_000  # of a page, read to find its feed; the address is in the head
START_SECONDS = 20  # to visit the sites named for a new topic, while someone waits
START_SITE_SECONDS = 8  # for one of them, so a dead site doesn't make everyone wait
START_SITES = 40  # visited for a new topic
START_AT_ONCE = 6  # each may hold a feed of the fetcher's full size in memory
MAX_RESULTS = 8  # of each web search for a new topic
MAX_START = 8  # feeds a drafted topic starts with
MAX_PER_NETWORK = 2  # of those, so that one network can't crowd out the rest
MAX_HASHTAGS_KEPT = 1  # fewer, since anyone can post under a hashtag
DETAIL_CHARS = 130  # of a post on a network, title included, to judge it by. All MAX_RECENT must fit in what the ranker reads of a candidate
SHORT_TITLE = 20
GUESSES = ("feed", "rss.xml", "atom.xml", "index.xml")  # tried when a site names no feed
MAX_FOUND_IN = 3  # linking posts shown with a suggestion

# Places that host everyone, sell things, or are too broad to follow for one topic.
# Good posts link to these all the time, so they would crowd out the blogs.
_SKIP = set("""
    amazon.com amzn.to apple.com archive.org arxiv.org bit.ly bsky.app discord.com discord.gg doi.org facebook.com github.com gitlab.com
    google.com goodreads.com huggingface.co imgur.com instagram.com linkedin.com npmjs.com patreon.com pypi.org reddit.com spotify.com
    stackoverflow.com substackcdn.com t.co threads.net tiktok.com twitter.com vimeo.com wikimedia.org wikipedia.org x.com ycombinator.com
    youtu.be youtube.com
    anthropic.com aws.com blog.google claude.com databricks.com microsoft.com nvidia.com openai.com
    apnews.com bbc.co.uk bbc.com bloomberg.com cnn.com economist.com forbes.com ft.com newyorker.com nytimes.com reuters.com
    theatlantic.com theguardian.com theverge.com washingtonpost.com wired.com wsj.com
    cambridge.org gutenberg.org jstor.org nature.com oup.com philpapers.org plato.stanford.edu press.princeton.edu sciencedirect.com
    springer.com ssrn.com tandfonline.com wiley.com
    bookshop.org dukeupress.edu fourthwall.com google.co.uk hbr.org luma.com maven.com muse.jhu.edu politico.eu press.uchicago.edu salon.com
    share.google uber.com wikisource.org
    amazon.co.uk barnesandnoble.com guinnessworldrecords.com harpercollins.co.uk huffpost.com imdb.com jlcpcb.com mastodon.social
    penguin.com.au penguinrandomhouse.com
    europa.eu gov gov.uk mil
""".split())
# Here only the front door is skipped: each author has a subdomain.
_SKIP_EXACT = {"substack.com", "open.substack.com", "medium.com", "wordpress.com", "blogger.com", "tumblr.com"}
# Too broad for a suggestion, and good posts link to it all the time. For a new topic the model may still find that it suits.
_START_OK = {"news.ycombinator.com"}
_ADDRESS = TypeAdapter(HttpUrl)
# Added to our own instructions, since the model ignores any that stand inside a candidate.
HASHTAG_NOTE = (
    " A candidate that is a hashtag holds posts by anyone who used it. Count how many of its posts would each serve the intention on their own. "
    "Ads, links to a shop or the poster's own products, lists of bare links, one-line teasers for the poster's own page, automated messages such as sensor readings, and posts about something else don't. "
    "Omit the hashtag unless most of its posts do."
)
# Someone's profile or a hashtag on a Mastodon server. A post found there links to one for every mention and hashtag in it.
_MENTION = re.compile(r"/(@|tags/)")
_FILE = re.compile(r"\.(pdf|epub|zip|gz|png|jpe?g|gif|webp|avif|svg|mp[34]|webm|mov|wav|m4a|csv|json|docx?|pptx?|xlsx?)$", re.I)


class SiteDown(Exception):
    """The site may well have a feed, but can't be reached now."""


def _worth_a_look(site: str) -> bool:
    parts = site.split(".")
    return site not in _SKIP_EXACT and not any(".".join(parts[n:]) in _SKIP for n in range(len(parts)))


async def sites_to_check(store: EditionStore, feed: FeedSpec, known: list[dict]) -> list[dict]:
    """Sites that the topic's good posts link to and that haven't been looked at,
    one from each post in turn, the best posts first. So one post full of links can't fill a run."""
    skip = {site_of(u) for u in feed.listed("rss")} | {k["site"] for k in known if k["current"]}
    sites: dict[str, dict] = {}
    for post in await store.linking_posts(feed):  # best first
        turn = 0  # how many sites this post has brought in
        for url in json.loads(post["links"]):
            site = site_of(url)
            if not site or site in skip or not _worth_a_look(site) or _FILE.search(path := urlsplit(url).path) or (post["source"].startswith(MASTODON) and _MENTION.match(path)):
                continue
            if site not in sites:
                sites[site] = {"site": site, "url": url, "found_in": [], "authors": set(), "score": post["score"], "turn": turn}
                turn += 1
            s = sites[site]
            if post["id"] not in s["found_in"]:
                s["found_in"].append(post["id"])
            s["authors"].add(post["author_key"] or post["source"])
    best = sorted(sites.values(), key=lambda s: (s["turn"], -s["score"], -len(s["authors"])))[:MAX_SITES]
    return [{"site": s["site"], "url": s["url"], "found_in": s["found_in"][:MAX_FOUND_IN]} for s in best]


async def _advertised_feeds(fetcher: Fetcher, page_url: str) -> list[str]:
    """The feeds a page names in its head, leaving out feeds of comments. Raises SiteDown when a later try may help."""
    if check_public_url(page_url):
        return []
    try:
        resp = await fetcher.request("GET", page_url, headers={"Accept": "text/html"})
        if resp.status == 429 or resp.status >= 500:
            raise SiteDown(f"HTTP {resp.status}")
        if resp.status >= 400 or "html" not in resp.headers.get("content-type", "text/html").lower():
            return []
        feeds = autodiscover_feeds(resp.body[:MAX_PAGE_BYTES].decode("utf-8", "replace"), resp.url or page_url)
    except (ResponseTooLarge, UnsafeRedirect):
        return []
    except Exception as exc:  # whatever a stranger's page does, it only costs us the suggestion
        raise SiteDown(f"{exc!r}"[:200]) from exc
    urls = dict.fromkeys(f.feed_url for f in feeds if "comment" not in f"{f.feed_url} {f.title}".lower())
    return [u for u in urls if _usable(u)][:MAX_TRIES]


def _usable(feed_url: str) -> bool:
    try:
        return bool(site_of(feed_url) and _ADDRESS.validate_python(feed_url))
    except ValidationError:  # longer than a topic can store, for one
        return False


async def _look_up(fetcher: Fetcher, lead: dict, dated: bool = False) -> dict | None:
    """The site's feed and its latest posts, or None if it has no working feed (``dated``: none whose posts have dates). Raises SiteDown when a later try may help."""
    parts = urlsplit(lead["url"])
    home = f"{parts.scheme}://{parts.netloc}/"
    # The home page first: a deeper one may name the feed of a single tag.
    # Without the query, so a link that carries a token or triggers something is never followed as is.
    down, tried, none_named = None, set(), True
    for page_url in dict.fromkeys((home, f"{parts.scheme}://{parts.netloc}{parts.path or '/'}")):
        try:
            feed_urls = await _advertised_feeds(fetcher, page_url)
        except SiteDown as exc:
            down = exc
            continue
        none_named = none_named and not feed_urls
        for feed_url in feed_urls:  # the first may be out of date, or in a format we can't read
            if feed_url in tried:
                continue
            tried.add(feed_url)
            result = await RssAdapter(fetcher).retrieve(RetrievalRequest(source=feed_url, max_results=MAX_RECENT))
            if (found := _describe(lead, str(_ADDRESS.validate_python(feed_url)), result)) and (found["latest_at"] or not dated):
                return found
            if any(e.retryable for e in result.errors):
                down = SiteDown(result.errors[0].message)
    for path in GUESSES if none_named and not down else ():
        result = await RssAdapter(fetcher).retrieve(RetrievalRequest(source=home + path, max_results=MAX_RECENT))
        if (found := _describe(lead, home + path, result)) and (found["latest_at"] or not dated):
            return found
        if any(e.retryable for e in result.errors):
            down = SiteDown(result.errors[0].message)
    if down:
        raise down
    return None


def _describe(lead: dict, feed_url: str, result: RetrievalResult) -> dict | None:
    """What the model and the reader see of a feed, or None if there is nothing to judge or it has gone quiet."""
    rows = sorted((item_to_row(i) for i in result.items), key=lambda r: r["published_at"] or "", reverse=True)
    recent = [t for r in rows if (t := excerpt(r["title"] or " ".join(r["body"].split()), 100))]
    if not recent:
        return None
    dates = [r["published_at"] for r in rows if r["published_at"]]
    if dates and max(dates) < (datetime.now(timezone.utc) - QUIET_AFTER).isoformat():
        return None
    return {
        "site": lead["site"], "found_in": lead["found_in"], "feed_url": feed_url, "recent": recent,
        "title": excerpt(result.feed_title or "", 100) or site_of(feed_url), "latest_at": max(dates, default=None),
        "titles": [r["title"] for r in rows if r["title"]],
    }


async def find_feeds(store: EditionStore, feed: FeedSpec, fetcher: Fetcher) -> list[dict]:
    """Feeds of newly linked sites. Sites without one are noted, so they aren't fetched daily."""
    stop = time.monotonic() + MAX_SECONDS
    known = await store.known_suggestions(feed.id)
    have = {url_key(u) for u in feed.listed("rss")} | {url_key(k["feed_url"]) for k in known if k["feed_url"]}
    found, nothing = [], []
    for lead in await sites_to_check(store, feed, known):
        left = stop - time.monotonic()
        if len(found) == MAX_FEEDS or left <= 0:
            break  # the rest wait for the next run
        try:
            got = await asyncio.wait_for(_look_up(fetcher, lead), left)
        except (SiteDown, TimeoutError):
            nothing.append({"site": lead["site"], "state": "failed"})
            continue
        # A blog the topic already follows at another address is nothing new. Its posts give it away.
        titles = got.pop("titles") if got else []
        if got and url_key(got["feed_url"]) not in have and await store.count_followed(feed, titles) * 2 <= len(titles):
            have.add(url_key(got["feed_url"]))
            found.append(got)
        else:
            nothing.append({"site": lead["site"], "state": "none"})
    await store.save_suggestions(feed.id, nothing)
    return found


async def _judge(feed: FeedSpec, found: list[dict], llm: Llm) -> tuple[list[dict], dict, str | None]:
    """The feeds with the model's ``score`` and ``reason``, what that cost, and what went wrong if anything.
    A score of 0 means that the model left the feed out. Raises TransientRankingError when a retry may help."""
    items = [
        Item(provider="rss", external_id=f"c{n + 1}", canonical_url=f["feed_url"], title=f["title"], published_at=f["latest_at"],
             content=f"This candidate is a whole {'hashtag' if f.get('network') == 'Mastodon' else 'source: a blog, newsletter, forum, community or channel'}. Judge it by its latest posts:\n" + "\n".join(f"- {t}" for t in f.get("details") or f["recent"]))
        for n, f in enumerate(found)
    ]
    run, usage = await ask_model(feed, items, llm, note=HASHTAG_NOTE if any(f.get("network") == "Mastodon" for f in found) else "")
    if run.report.schema_error:
        return [], usage, run.report.schema_error[:200]
    kept = {c.id: c for c in run.report.accepted}
    judged = []
    for item, f in zip(items, found):
        c = kept.get(item.external_id)
        judged.append({**f, "score": round((c.relevance + c.usefulness) / 2, 3) if c else 0, "reason": c.reason if c else None})
    return judged, usage, None


def _good_enough(feed: FeedSpec, judged: dict) -> bool:
    """The lower limit for all, because the reader still decides and the same feed's score varies from one time to the next."""
    return judged["score"] >= feed.min_exploratory_score


async def judge_feeds(store: EditionStore, feed: FeedSpec, found: list[dict], llm: Llm) -> dict:
    """Have the model score the feeds by their latest posts, and suggest those that suit the topic.

    Raises TransientRankingError when a retry may help. After any other failure
    nothing is noted, so a later run tries the same feeds again.
    """
    judged, usage, problem = await _judge(feed, found, llm)
    if problem:
        return {"suggested": 0, "usage": usage, "note": problem}
    # The score and reason are kept for the others too, to see later why a site was turned down.
    rows = [{**f, "state": "pending"} if _good_enough(feed, f) else {k: f[k] for k in ("site", "title", "score", "reason")} | {"state": "none"} for f in judged]
    await store.save_suggestions(feed.id, rows)
    return {"suggested": sum(r["state"] == "pending" for r in rows), "usage": usage, "note": None}


async def search_sites(searches: list[str], search: TavilySearchAdapter) -> list[str]:
    """Pages that a web search finds, taking one from each search in turn. They only say where to look:
    the search provider's terms don't allow keeping what it returns."""
    results = await asyncio.gather(*(search.retrieve(RetrievalRequest(query=q, max_results=MAX_RESULTS)) for q in searches), return_exceptions=True)
    for r in results:
        for problem in [type(r).__name__] if isinstance(r, BaseException) else [e.message for e in r.errors]:
            print(f"web search for a draft failed: {problem}")
    results = [r for r in results if not isinstance(r, BaseException)]  # the sites the model named are still worth a visit
    return [str(item.canonical_url) for turn in zip_longest(*(r.items for r in results)) for item in turn if item]


async def _look_at_network(fetcher: Fetcher, lead: dict) -> dict | None:
    """As ``_look_up``, for a lead from ``networks``."""
    try:
        feed_url = lead["feed_url"] or await channel_feed(fetcher, lead)
    except Exception as exc:
        raise SiteDown(f"{exc!r}"[:200]) from exc
    if not feed_url:
        return None
    result = await RssAdapter(fetcher).retrieve(RetrievalRequest(source=feed_url, max_results=MAX_RECENT))
    if lead["network"] == "Mastodon" and not in_use(result.items):
        return None
    found = _describe(lead, str(_ADDRESS.validate_python(feed_url)), result)
    # A title like "Episode 7" says too little, so the model also sees how the text starts. Not otherwise: video descriptions tend to open with ads.
    details = []
    for r in map(item_to_row, result.items):
        title, body = r["title"] or "", " ".join(r["body"].split())
        details.append(excerpt(title if len(title) >= SHORT_TITLE else f"{title}: {body}" if title else body, DETAIL_CHARS))
    return found and found["latest_at"] and {**found, "title": f"{found['title']} on {lead['network']}", "details": details, "network": lead["network"], "home": lead["url"]} or None


async def starting_feeds(feed: FeedSpec, addresses: list[str], fetcher: Fetcher, llm: Llm, social: list[dict] = ()) -> list[dict]:
    """Feeds for a topic being drafted, best first, out of sites that a web search found or the model named from memory,
    and of ``social``, the leads from ``networks``.

    Only what was fetched just now counts: a site must exist, have a feed with
    recent posts, and suit the topic by those posts. Nothing is stored.
    """
    leads: dict[str, dict] = {}
    for address in addresses:
        url = address if "://" in address else f"https://{address}"
        site = site_of(url)
        if site and (_worth_a_look(site) or site in _START_OK):
            leads.setdefault(site, {"site": site, "url": url, "found_in": []})
    # In turn, so that a slow network can't keep the websites waiting, nor the other way round.
    look_at = [lead for pair in zip_longest(social, list(leads.values())[:START_SITES]) for lead in pair if lead]
    at_once = asyncio.Semaphore(START_AT_ONCE)

    async def look(lead: dict) -> dict | None:
        async with at_once:
            try:
                # A feed without dates can't show that its posts are recent, and the reader hasn't asked for it.
                found = await asyncio.wait_for(_look_at_network(fetcher, lead) if "network" in lead else _look_up(fetcher, lead, dated=True), START_SITE_SECONDS)
                return found and {"home": "{0.scheme}://{0.netloc}/".format(urlsplit(lead["url"])), **found}
            except (SiteDown, TimeoutError):
                return None

    tasks = [asyncio.create_task(look(lead)) for lead in look_at]
    if not tasks:
        return []
    try:
        await asyncio.wait(tasks, timeout=START_SECONDS)
    finally:  # also when the whole draft is given up
        for t in tasks:
            t.cancel()  # does nothing to those that are done
        results = await asyncio.gather(*tasks, return_exceptions=True)
    found = {url_key(f["feed_url"]): f for f in sorted((r for r in results if isinstance(r, dict)), key=lambda f: "network" in f)}  # a website may name a network's feed too
    if not found:
        return []
    judged, _, problem = await _judge(feed, list(found.values()), llm)
    if problem:
        print(f"judging feeds for a draft failed: {problem}")
    picked, taken = [], Counter()
    for f in sorted((f for f in judged if _good_enough(feed, f)), key=lambda f: -f["score"]):
        network = f.get("network")
        if not network or taken[network] < (MAX_HASHTAGS_KEPT if network == "Mastodon" else MAX_PER_NETWORK):
            taken[network] += 1
            picked.append(f)
    return picked[:MAX_START]
