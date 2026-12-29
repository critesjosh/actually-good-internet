"""Suggest people for a topic, each backed by posts of their own.

    find_people -> judge_people -> the People page, where the reader decides

People come from the authors of the topic's good posts and from Bluesky profile
searches. This only reads public posts and profiles: nobody is followed or contacted.
A feed's author is linked by the site their posts are on, never by an account: which
account is whose can't be told safely from a web page.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable
from datetime import datetime, timedelta, timezone
from itertools import chain, zip_longest

from .bluesky import BlueskyAdapter
from .edition import ask_model
from .feeds import FeedSpec
from .models import Item, Person, RetrievalResult
from .openrouter import Llm
from .ranking import telling_words
from .store import author_of, Deployment, EditionStore, exact_now
from .text import excerpt, name_only, site_of
from .who_writes import kinds_of

MAX_FEED_AUTHORS = 3  # looked at per topic per run
MAX_BLUESKY_AUTHORS = 3
MAX_FROM_SEARCH = 3
MAX_TRIES = 8  # Bluesky accounts read to find those; many don't post about the topic
MIN_SCORE = 0.6  # higher than for a post: this list is short, and a person takes more of the reader's attention
MIN_POSTS = 2  # one good post can be luck
MIN_WORDS = 2  # of the topic's own words in a post, for it to count as being on the topic
QUIET_AFTER = timedelta(days=365)  # an account with nothing newer isn't worth following
MAX_POSTS = 5  # shown to the model; the page shows fewer
SEARCH_SIZE = 10  # profiles per search
MAX_SECONDS = 240  # for all lookups, well within a Workflow step's 10 minutes
PROFILES_PER_CALL = 25  # Bluesky's limit

PROMPT = (
    " Each candidate here is a person: their profile text and some of their own posts. "
    "Judge whether the reader would want to follow this person's work for the intention, by what the posts say and not by popularity. "
    "The reason names what they write about that fits, in at most 20 words. It claims no more than the posts show, and rests on them alone: the profile text only helps to tell who or what this is, so repeat nothing from it. "
    "Only individual people belong here. Omit any candidate that is or speaks for a company, product, project, publication, event calendar, bot or group, "
    "however well its posts fit. A blog written by one person may go by its title. "
    "Also omit accounts that mostly share job ads or links to other people's work. "
    "Don't say or imply that a person wants to be contacted."
)

_ROLES = {"admin", "administrator", "author", "contributor", "editor", "editors", "guest", "guest author", "staff", "team", "the editors", "webmaster"}


def person_name(author: str) -> str | None:
    """The name in a byline, without the email or web address that may be added. None for a role like "Editor"."""
    name = name_only(author)
    return None if not name or name.casefold() in _ROLES else name


class BlueskyDown(Exception):
    """Bluesky can't answer now, so nothing can be concluded about anyone on it."""


async def _ask(call: Awaitable[RetrievalResult]) -> RetrievalResult:
    """An answer from Bluesky. One about a single account that says no, such as "not found", is an answer too."""
    try:
        result = await call
    except Exception as exc:  # no connection
        raise BlueskyDown(repr(exc)[:200]) from exc
    if any(e.retryable for e in result.errors):
        raise BlueskyDown(result.errors[0].message)
    return result


async def _profiles(bluesky: BlueskyAdapter, dids: list[str]) -> dict[str, Person]:
    """Full profiles by DID, without accounts that are gone or don't want to be shown elsewhere."""
    if not dids:
        return {}
    result = await _ask(bluesky.profiles(dids))
    found = {p.external_id: p for p in result.people}
    if result.errors or set(found) - set(dids):
        raise BlueskyDown("no answer to what was asked")  # so nobody counts as gone
    return found


class NoRoom(Exception):
    """The account can't store more posts today."""


async def _bluesky_person(store: EditionStore, feed: FeedSpec, bluesky: BlueskyAdapter, person: Person, good: list[str], queries: list[str] = []) -> dict | None:
    """A Bluesky account with its good posts, filled up with recent ones on the topic. None without enough of them."""
    result = await _ask(bluesky.author_feed(person.external_id))
    since = datetime.now(timezone.utc) - QUIET_AFTER
    recent = [i for i in result.items if i.published_at and i.published_at > since]
    if not recent:
        return None
    items = {i.external_id: i for i in recent if i.external_id not in good}
    words = telling_words(feed.intention, *feed.focus, *queries)
    matches = {i: len(words & telling_words(item.content or "")) for i, item in items.items()}
    enough = max(min(MIN_WORDS, len(words)), 1)  # a topic can come down to a single word
    phrases = [q.casefold() for q in queries or feed.listed("bluesky")]
    for i, item in items.items():  # a whole search phrase counts too, also in languages written without spaces
        if any(q in (item.content or "").casefold() for q in phrases):
            matches[i] = max(matches[i], enough)
    fitting = [i for i in sorted(matches, key=matches.get, reverse=True) if matches[i] >= enough][: max(MAX_POSTS - len(good), 0)]
    if len(good) + len(fitting) < MIN_POSTS:
        return None
    if not await store.save_posts([items[i] for i in fitting]):
        raise NoRoom
    posts = [p for p in await store.posts([*good, *fitting][:MAX_POSTS]) if not p["removed_at"]]
    if len(posts) < MIN_POSTS:
        return None
    return {"person_key": person.external_id, "name": _name(person), "posts": [p["id"] for p in posts]}


def _name(person: Person) -> str:
    return person.display_name or person.handle or ""


async def _from_search(feed: FeedSpec, bluesky: BlueskyAdapter, known: set[str]) -> dict[str, list[str]]:
    """DIDs of new accounts for the topic's Bluesky searches, one from each search in turn, with the searches that found them."""
    found = []
    for query in feed.listed("bluesky"):
        result = await _ask(bluesky.search_people(query, SEARCH_SIZE))
        if result.errors:
            raise BlueskyDown(result.errors[0].message)
        found.append([(p.external_id, query) for p in result.people if p.external_id not in known])
    queries: dict[str, list[str]] = {}
    for did, query in (x for x in chain.from_iterable(zip_longest(*found)) if x):
        queries.setdefault(did, []).append(query)
    return dict(list(queries.items())[:MAX_TRIES])


async def find_people(store: EditionStore, feed: FeedSpec, bluesky: BlueskyAdapter) -> list[dict]:
    """People not looked at before, with their links and posts. Ones without enough posts are noted, so they aren't fetched daily."""
    known = await store.known_people(feed)
    authors = [a for a in await store.good_authors(feed) if a["key"] not in known]
    writers = [a for a in authors if a["provider"] != "bluesky" and len(a["posts"]) >= MIN_POSTS][:MAX_FEED_AUTHORS]
    posters = {a["key"]: a["posts"][:MAX_POSTS] for a in [a for a in authors if a["provider"] == "bluesky"][:MAX_TRIES]}
    me = (bluesky.handle or "").lower()
    found: list[dict] = []
    nothing: list[dict] = []

    def add(key: str, person: dict | None, opted_out: bool = False) -> None:
        if person:
            found.append(person)
        else:
            nothing.append({"person_key": key, "state": "none", "hidden": int(opted_out)})  # too little to go by

    async def read_accounts(dids: list[str], good: dict[str, list[str]], queries: dict[str, list[str]], most: int) -> None:
        # Full profiles first: only they reliably say that someone doesn't want to be shown elsewhere.
        profiles = await _profiles(bluesky, dids)
        stop = len(found) + most
        for did in dids:
            if len(found) == stop:
                break
            p = profiles.get(did)
            try:
                add(did, await _bluesky_person(store, feed, bluesky, p, good.get(did, []), queries.get(did, [])) if p and p.handle != me else None, opted_out=p is None)
            except NoRoom:  # which says nothing about the person, so another day
                continue

    async def look() -> None:
        for a in writers:
            name = person_name(a["byline"])
            add(a["key"], {"person_key": a["key"], "name": name, "posts": a["posts"][:MAX_POSTS]} if name else None)
        await read_accounts(list(posters), posters, {}, MAX_BLUESKY_AUTHORS)
        searched = await _from_search(feed, bluesky, known | {a["key"] for a in authors})
        await read_accounts(list(searched), {}, searched, MAX_FROM_SEARCH)

    try:
        await asyncio.wait_for(look(), MAX_SECONDS)
    except (BlueskyDown, TimeoutError) as exc:  # keep what was found; the rest wait for the next run
        print(f"people for {feed.id}: stopped early: {exc!r}")
    await store.save_people(feed, nothing)
    return found


def _line(post: dict) -> str:
    """What the model sees of a post. A link card is named, so sharing can be told from writing."""
    card = post["linked_title"] or site_of(post["linked_url"] or "")
    return f"- {excerpt(' '.join(f'{excerpt(post["title"] or "", 60)} {post["body"]}'.split()), 135)}" + (f" [links to: {excerpt(card, 45)}]" if card else "")


async def recheck_people(store: Deployment, bluesky: BlueskyAdapter) -> int:
    """Bring listed people's names up to date with Bluesky, and hide those that are gone or no longer
    want to be shown elsewhere. Returns how many are hidden.

    Raises BlueskyDown in an outage, which changes nothing for those not yet read.
    """
    dids = await store.listed_accounts()
    hidden = 0
    for n in range(0, len(dids), PROFILES_PER_CALL):
        chunk, seen = dids[n : n + PROFILES_PER_CALL], exact_now()
        found = await _profiles(bluesky, chunk)
        await store.update_accounts([{"person_key": d, "seen": seen, "name": _name(found[d]), "hidden": 0} if d in found else {"person_key": d, "seen": seen, "hidden": 1} for d in chunk])
        hidden += len(chunk) - len(found)
    return hidden


async def _still_fit(store: EditionStore, bluesky: BlueskyAdapter, found: list[dict]) -> list[dict]:
    """The people found, as they are now: without posts that are gone or turned out to be someone else's,
    and without anyone who then has too few, or whose account is gone or no longer wants to be shown.

    ``bio`` is for the model only. It is never stored, so it can't outlive the profile.
    """
    try:
        profiles = await _profiles(bluesky, [f["person_key"] for f in found if f["person_key"].startswith("did:")])
    except BlueskyDown as exc:  # those on Bluesky wait for the next run
        print(f"people on Bluesky not judged: {exc}")
        profiles = {}
    out = []
    for f in found:
        key, profile = f["person_key"], profiles.get(f["person_key"])
        posts = [p for p in await store.posts(f["posts"]) if not p["removed_at"] and author_of(p) == key]
        if len(posts) >= MIN_POSTS and (profile or not key.startswith("did:")):
            out.append({"person_key": key, "name": _name(profile) if profile else f["name"], "bio": (profile.bio if profile else "") or "", "posts": posts})
    return out


async def judge_people(store: EditionStore, feed: FeedSpec, found: list[dict], llm: Llm, bluesky: BlueskyAdapter) -> dict:
    """Have the model score people by their posts, and suggest those that suit the topic and really are people.

    Raises TransientRankingError when a retry may help. After any other failure
    nothing is noted, so a later run tries the same people again.
    """
    seen = exact_now()
    found = await _still_fit(store, bluesky, found)
    if not found:
        return {"suggested": 0, "usage": {}, "note": "nobody left to judge"}
    items = []
    for n, f in enumerate(found):
        lines = [f"Profile: {excerpt(' '.join(f['bio'].split()), 160) or '-'}", "Posts:", *map(_line, f["posts"])]
        items.append(Item(provider="person", external_id=f"c{n + 1}", canonical_url=f["posts"][0]["url"], title=f["name"], content="\n".join(lines)))
    run, usage = await ask_model(feed, items, llm, note=PROMPT)
    if run.report.schema_error:
        return {"suggested": 0, "usage": usage, "note": run.report.schema_error[:200]}
    kept = {c.id: c for c in run.report.accepted}
    rows, fitting = [], []
    for item, f in zip(items, found):
        c = kept.get(item.external_id)
        score = round((c.relevance + c.usefulness) / 2, 3) if c else 0
        if c and score >= MIN_SCORE:
            fitting.append({**f, "score": score, "reason": c.reason})
        else:
            rows.append({"person_key": f["person_key"], "state": "none"})
    note = None
    if fitting:
        kinds, more, note = await kinds_of(fitting, llm)
        usage = {k: usage[k] + more[k] for k in usage}
        for f, kind in zip(fitting, kinds):
            if kind == "person":
                rows.append({"person_key": f["person_key"], "state": "pending", "name": f["name"], "posts": [p["id"] for p in f["posts"]], "score": f["score"], "reason": f["reason"]})
            elif kind:
                rows.append({"person_key": f["person_key"], "state": "none"})  # without an answer, they are looked at again next time
    if not await store.save_people(feed, rows, seen):
        return {"suggested": 0, "usage": usage, "note": "the topic changed meanwhile"}
    return {"suggested": sum(r["state"] == "pending" for r in rows), "usage": usage, "note": note}
