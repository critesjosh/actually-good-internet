"""Feeds on social networks for a topic being drafted: Mastodon hashtags, Lemmy communities and YouTube channels.

All three publish ordinary feeds that need no account, so a topic keeps them
under Feeds like any other. The names come from the topic, never from a list of
ours, and ``suggest.starting_feeds`` checks and judges what they lead to.
Bluesky isn't here, since topics search it directly.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode, urlsplit

from .discovery import autodiscover_feeds
from .http import Fetcher
from .models import Item
from .safety import check_public_url
from .text import site_of

MASTODON = "https://mastodon.social"  # the largest server, so its hashtag pages have the most posts
LEMMY = "https://lemmy.world"  # likewise. Its search also covers communities on other servers
YOUTUBE = "https://www.youtube.com"

MAX_HASHTAGS, MAX_COMMUNITIES, MAX_CHANNELS = 3, 3, 6
MIN_ACTIVE = 20  # people a month in a community. Most that a search finds are abandoned
SEARCH_SECONDS = 6

# Anyone can start a hashtag, and many hold a handful of old posts.
MIN_TAG_POSTS, TAG_POSTS_WITHIN = 5, timedelta(days=60)

_TAG = re.compile(r"\w{2,60}")
_COMMUNITY = re.compile(r"[A-Za-z0-9_]{2,60}")
_HANDLE = re.compile(r"[\w.\-·]{3,60}")
_CHANNEL_PATH = re.compile(r"/(?:@([^/]+)|channel/(UC[\w-]{22}))(?:/.*)?")
_CHANNEL_FEED = re.compile(r"https://www\.youtube\.com/feeds/videos\.xml\?channel_id=UC[\w-]{22}")


def _lead(network: str, home: str, feed_url: str | None) -> dict:
    """As in ``suggest``, but it names its feed. Without one, ``channel_feed`` finds it."""
    return {"site": site_of(home), "url": home, "found_in": [], "network": network, "feed_url": feed_url}


def hashtags(names: list[str]) -> list[dict]:
    tags = dict.fromkeys(t.casefold() for n in names if _TAG.fullmatch(t := n.lstrip("#").replace(" ", "")))
    return [_lead("Mastodon", f"{MASTODON}/tags/{quote(t)}", f"{MASTODON}/tags/{quote(t)}.rss") for t in list(tags)[:MAX_HASHTAGS]]


def in_use(items: list[Item]) -> bool:
    """Whether enough of a hashtag's posts are recent."""
    since = datetime.now(timezone.utc) - TAG_POSTS_WITHIN
    return sum(1 for i in items if i.published_at and i.published_at > since) >= MIN_TAG_POSTS


def channel(address: str) -> dict | None:
    """The YouTube channel at an address, or None if it isn't a channel's."""
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc not in ("www.youtube.com", "youtube.com", "m.youtube.com") or not (m := _CHANNEL_PATH.fullmatch(parts.path)):
        return None
    if m[2]:
        return _lead("YouTube", f"{YOUTUBE}/channel/{m[2]}", f"{YOUTUBE}/feeds/videos.xml?channel_id={m[2]}")
    return _lead("YouTube", f"{YOUTUBE}/@{m[1]}", None)


def channels(addresses: list[str], handles: list[str]) -> list[dict]:
    """Channels that a web search found, then those the model named."""
    named = [f"{YOUTUBE}/@{quote(h)}" for n in handles if _HANDLE.fullmatch(h := n.strip().lstrip("@"))]
    found = {c["url"].casefold(): c for a in addresses + named if (c := channel(a))}
    return list(found.values())[:MAX_CHANNELS]


async def channel_feed(fetcher: Fetcher, lead: dict) -> str | None:
    """The feed that a channel's page names, far down in a very long page."""
    resp = await fetcher.request("GET", lead["url"], headers={"Accept": "text/html"}, cut=True)
    if resp.status != 200:
        return None
    return next((f.feed_url for f in autodiscover_feeds(resp.body.decode("utf-8", "replace"), YOUTUBE) if _CHANNEL_FEED.fullmatch(f.feed_url)), None)


def _active(found, name: str) -> list[tuple[bool, int, str]]:
    """(whether the name is the same, people active in a month, address) of the communities in a search reply that may be used.
    The search also matches descriptions, so the name has to be alike: "space" finds a Star Trek joke community too."""
    out = []
    for c in found.get("communities") or [] if isinstance(found, dict) else []:
        try:
            info, people = c["community"], c["counts"]["users_active_month"]
            url = info["actor_id"]
            ok = not (info["nsfw"] or info["removed"] or info["deleted"]) and isinstance(people, int) and people >= MIN_ACTIVE
            parts = urlsplit(url)
            own = parts.path.removeprefix("/c/").lower()
            # PieFed servers are found too, but keep their feeds elsewhere. "Porn" in a name also marks photo and joke communities, which aren't for everyone either.
            ok = ok and (name in own or own in name) and "piefed" not in parts.netloc and "porn" not in own
            if ok and parts.scheme == "https" and site_of(url) and not check_public_url(url) and re.fullmatch(r"/c/[A-Za-z0-9_]+", parts.path) and not parts.query:
                out.append((own == name, people, f"https://{parts.netloc}{parts.path}"))
        except (KeyError, TypeError, ValueError, AttributeError):  # one odd entry, or another server's version of the reply
            continue
    return out


async def communities(names: list[str], fetcher: Fetcher) -> list[dict]:
    """Lemmy communities with these names, or else similar ones, the busiest first and one from each name in turn."""
    async def search(name: str) -> list[tuple[bool, int, str]]:
        query = urlencode({"q": name, "type_": "Communities", "sort": "TopAll", "limit": 20})
        resp = await fetcher.request("GET", f"{LEMMY}/api/v3/search?{query}", headers={"Accept": "application/json"})
        return sorted(_active(resp.json(), name), reverse=True) if resp.status == 200 else []

    names = list(dict.fromkeys(c.lower() for n in names if _COMMUNITY.fullmatch(c := n.replace(" ", ""))))[:MAX_COMMUNITIES]
    answers = await asyncio.gather(*(asyncio.wait_for(search(n), SEARCH_SECONDS) for n in names), return_exceptions=True)
    urls: dict[str, None] = {}
    for turn in range(MAX_COMMUNITIES):
        for a in answers:
            if isinstance(a, list) and turn < len(a):
                urls.setdefault(a[turn][2])
    # The newest posts: the week's best would be none at all in a small community's quiet week.
    return [_lead("Lemmy", u, u.replace("/c/", "/feeds/c/", 1) + ".xml?sort=New") for u in list(urls)[:MAX_COMMUNITIES]]
