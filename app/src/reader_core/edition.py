"""Build one day's edition for one feed.

Four stages, each safe to retry, so the Worker can run every one as its own
Workflow step and the CLI can run them in a row:

    gather -> shortlist -> rank_batch (n times) -> publish_edition

Judgments are kept, so each day ranks only posts the feed hasn't seen, and a
good post that missed out can still appear later. A post is shown once per feed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence, Set
from dataclasses import dataclass, field
from itertools import chain, zip_longest

from .feeds import FeedSpec
from .http import Fetcher
from .models import Item, RetrievalRequest
from .openrouter import Llm, request_body
from .ranking import MAX_LIKED_CHARS, NOT_FOR_ME, RANKING_SCHEMA, LlmRun, Scored, allocate, build_messages, keyword_baseline, matching_words, max_completion_tokens, rank_with_openrouter
from .source_type import Settings
from .sources import SOURCES, network
from .store import Deployment, EditionStore, run_key, writer_of
from .text import excerpt, url_key

MAX_ITEMS_PER_SOURCE = 30
MAX_CANDIDATES = 75  # new posts ranked per feed per day
BATCH_SIZE = 25
RANK_CHARS = 1000
FAVORITE_TURNS = 4  # posts a favorite source offers for every one from the others
LIKED_AUTHOR_BOOST = 0.05  # added to a focused post's score, to order posts that are good enough anyway
LESS_LIKE_AUTHOR_DROP = 0.05  # taken off for the author of a post the reader wants fewer of, in the same way
SHORT_POST_CHARS = 280  # blog posts shorter than this wait behind longer ones


class TransientRankingError(Exception):
    """The model provider is busy or down: worth retrying."""


@dataclass
class Gathered:
    """Post IDs per source, best or newest first, and which sources failed."""

    sources: list[list[str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def source_groups(feed: FeedSpec) -> list[tuple[str, list[str]]]:
    """The topic's sources by type, in groups small enough for one Workflow step."""
    groups: list[tuple[str, list[str]]] = []
    for t in SOURCES.values():
        lines = feed.listed(t.name)
        size = t.per_step or len(lines) or 1
        groups += [(t.name, lines[n : n + size]) for n in range(0, len(lines), size)]
    return groups


def latest_versions(items: list[Item]) -> list[Item]:
    """Blygger feeds list each revision of a post as its own entry, newest first
    and with the same link. Keep the newest."""
    seen, out = set(), []
    for i in items:
        key = url_key(str(i.canonical_url))
        if key not in seen:
            seen.add(key)
            out.append(i)
    return out


async def gather(store: EditionStore, feed: FeedSpec, source_type: str, sources: list[str], fetcher: Fetcher, settings: Settings) -> Gathered:
    """Fetch sources of one type and save their posts. A failing source is recorded, never fatal."""
    out = Gathered()
    kind = SOURCES[source_type]
    adapter = None
    for source in sources:
        try:
            adapter = adapter or kind.connect(fetcher, settings)
            asked = {"query": source, "language": feed.language} if kind.searches else {"source": source}
            result = await adapter.retrieve(RetrievalRequest(**asked, max_results=MAX_ITEMS_PER_SOURCE))
        except Exception as exc:
            out.errors.append(f"{source}: {exc!r}"[:300])
            continue
        if not result.items:
            detail = result.errors[0].message if result.errors else "no posts"
            out.errors.append(f"{source}: {detail}"[:300])
            continue
        items = latest_versions(result.items)
        if not await store.save_posts(items):
            out.errors.append(f"{source}: no room for more new posts today"[:300])
        out.sources.append([i.external_id for i in items])
    return out


async def check_removed(store: Deployment, fetcher: Fetcher, settings: Settings) -> int:
    """Remove the text of posts that are gone, for the types of source that can tell. One being down doesn't stop the others."""
    removed, failed = 0, None
    for t in SOURCES.values():
        if t.finds_removed:
            try:
                checked, gone = await t.connect(fetcher, settings).missing(await store.posts_to_check(t.name))
                await store.mark_removed(gone)
                await store.mark_checked(checked)
                removed += len(gone)
            except Exception as exc:
                failed = exc
    if failed:
        raise failed
    return removed


def _is_short(row: dict) -> bool:
    """A one-line note or a bare reply. Text quoted from someone else doesn't count.
    Posts on a social network are all short, so they aren't held back."""
    own = "\n".join(line for line in row["body"].split("\n") if not line.startswith("> "))
    return not network(row["provider"]) and len(own) < SHORT_POST_CHARS


async def shortlist(store: EditionStore, feed: FeedSpec, sources: list[list[str]], limit: int = MAX_CANDIDATES) -> list[str]:
    """New posts to rank, taking one from each source in turn so none crowds out the rest.

    Each source offers its longer posts first, so a blog with many one-line
    notes doesn't use up its turns on them. Favorites get several turns a round:
    more of their posts are ranked, but the ranking itself treats them alike.
    """
    favorites = {url_key(k) for k in feed.favorites_kept_as}
    unseen = {r["id"]: r for r in await store.unseen(feed, [i for s in sources for i in s])}
    picked: list[str] = []
    keys: set[str] = set()
    queues = [sorted((i for i in s if i in unseen), key=lambda i: _is_short(unseen[i])) for s in sources]
    turns = []
    for q in queues:
        size = FAVORITE_TURNS if q and url_key(unseen[q[0]]["source"]) in favorites else 1
        turns.append([q[n : n + size] for n in range(0, len(q), size)])
    for row in zip_longest(*turns, fillvalue=()):
        for post_id in chain.from_iterable(row):
            if unseen[post_id]["url_key"] in keys:
                continue
            if len(picked) >= limit:
                return picked
            keys.add(unseen[post_id]["url_key"])
            picked.append(post_id)
    return picked


def _candidates(rows: list[dict]) -> list[Item]:
    """Posts as the ranker sees them. Short IDs, because at:// URIs would use up
    the output token cap when the model echoes them back."""
    out = []
    for n, r in enumerate(rows):
        body = excerpt(r["body"], RANK_CHARS)
        if r["linked_title"]:
            body += f"\nLinks to: {r['linked_title']}"
        out.append(Item(provider=r["provider"], external_id=f"c{n + 1}", canonical_url=r["url"], title=r["title"], content=body, published_at=r["published_at"]))
    return out


def prompt_id() -> str:
    """Identifies how posts are put to the model: our instructions, the layout, the limits and the settings, not the model, the topic or the posts.

    It is a hash of the request for a made-up post and topic, with every part
    filled in and longer than its limit. So it changes by itself when any of
    that does. tests/test_formats.py holds the current one, so `git log -S`
    finds the wording behind an older score.
    """
    long = "x" * 20000  # one word, so a cut shows to the character
    lines = [f"{n} {long}" for n in range(50)]
    row = {"provider": "p", "url": "https://example.org/", "title": long, "body": long, "linked_title": long, "published_at": "2026-01-01T00:00:00+00:00"}
    messages = build_messages(long, lines, lines, _candidates([row]), liked=lines, about=long, not_for_me=dict.fromkeys(NOT_FOR_ME, lines))
    body = request_body("", messages, "ranking", RANKING_SCHEMA, max_completion_tokens(1))
    return hashlib.sha256(json.dumps([body, BATCH_SIZE]).encode()).hexdigest()[:12]


PROMPT_ID = prompt_id()  # kept with every score


async def ask_model(feed: FeedSpec, items: list[Item], llm: Llm, liked: Sequence[str] = (), note: str = "", not_for_me: Mapping[str, Sequence[str]] = {}) -> tuple[LlmRun, dict]:
    """The model's scores for some candidates, and what they cost. Raises TransientRankingError when a retry may help."""
    try:
        run = await rank_with_openrouter(
            llm.fetcher, llm.api_key, llm.model, feed.intention, feed.focus, feed.deprioritize, items, budget=llm.budget, liked=liked, about=feed.about_reader, note=note, not_for_me=not_for_me
        )
    except Exception as exc:  # timeout or dropped connection
        raise TransientRankingError(f"{exc!r}"[:200]) from exc
    if run.retryable:
        raise TransientRankingError(run.report.schema_error)
    return run, {"prompt_tokens": run.prompt_tokens, "completion_tokens": run.completion_tokens, "cost_usd": run.cost_usd or 0.0}


async def rank_batch(store: EditionStore, feed: FeedSpec, post_ids: list[str], llm: Llm) -> dict:
    """Have the model judge one batch and save its judgments.

    Raises TransientRankingError when a retry may help. Any other failure leaves
    the posts unjudged, so a later run picks them up again. Posts that already
    have a score are skipped: the profile may have changed since the shortlist.
    """
    rows = await store.posts([r["id"] for r in await store.unseen(feed, post_ids)])
    if not rows:
        return {"ranked": 0, "usage": {}, "note": None}
    items = _candidates(rows)
    as_example = lambda r: r["title"] or excerpt(r["body"], MAX_LIKED_CHARS - 1)
    liked = [as_example(r) for r in await store.liked(feed.id)]
    not_for_me: dict[str, list[str]] = {}
    for r in await store.not_for_me(feed.id):
        not_for_me.setdefault(r["why"], []).append(as_example(r))
    run, usage = await ask_model(feed, items, llm, liked, not_for_me=not_for_me)
    if run.report.schema_error:
        return {"ranked": 0, "usage": usage, "note": run.report.schema_error[:200]}
    kept = {c.id: c for c in run.report.accepted}
    judgments = []
    for item, row in zip(items, rows):
        c = kept.get(item.external_id)  # left out by the model means not worth showing
        judgments.append({
            "id": row["id"],
            "score": round((c.relevance + c.usefulness) / 2, 3) if c else 0,
            "exploratory": int(c.exploratory) if c else 0,
            "reason": c.reason if c else None,
        })
    await store.save_judgments(feed.id, feed.spec_hash, judgments, llm.model, PROMPT_ID)
    return {"ranked": len(rows), "usage": usage, "note": None}


def choose(feed: FeedSpec, rows: list[dict], liked_authors: Collection[str] = (), less_like_authors: Set[str] = frozenset()) -> list[dict]:
    """Fill the focused and exploratory slots from ranked rows, best first. Leaves slots empty over padding.

    Posts by authors the reader liked move up a little. That leaves room for new
    voices: a post must still be good enough by itself, the limit per author
    holds, and the exploratory slots ignore likes. Authors of posts the reader
    wants fewer of move down as little, in both kinds of slots.
    After an unsigned post that is everyone in its feed, since it could be by any of them.
    """
    def order(r: dict) -> float:
        up = LIKED_AUTHOR_BOOST if r["author_key"] in liked_authors and not r["exploratory"] else 0
        return r["score"] + up - (LESS_LIKE_AUTHOR_DROP if less_like_authors and {writer_of(r), r["author_key"]} & less_like_authors else 0)

    by_id, keys, scored = {}, set(), []
    for r in sorted(rows, key=order, reverse=True):  # stable, so ties stay as they came
        floor = feed.min_exploratory_score if r["exploratory"] else feed.min_score
        if r["score"] < floor or r["url_key"] in keys:
            continue
        keys.add(r["url_key"])
        by_id[r["id"]] = r
        scored.append(Scored(r["id"], r["score"], bool(r["exploratory"]), r["reason"]))
    picks = allocate(
        scored, edition_size=feed.edition_size, exploration_ratio=feed.exploration_ratio,
        max_per_author=feed.max_per_author, authors={i: r["author_key"] for i, r in by_id.items() if r["author_key"]},
    )
    return [{"id": s.item_id, "score": s.score, "exploratory": int(s.exploratory), "reason": s.reason} for s in picks]


async def _keyword_rows(store: EditionStore, feed: FeedSpec, post_ids: list[str]) -> list[dict]:
    """Keyword scores for the posts the model never judged. Its rejections stand."""
    rows = await store.posts([r["id"] for r in await store.unseen(feed, post_ids)])
    scores = keyword_baseline(feed.intention, feed.focus, [Item(provider=r["provider"], external_id=r["id"], canonical_url=r["url"], title=r["title"], content=r["body"]) for r in rows])
    by_id = {r["id"]: r for r in rows}
    def why(r: dict) -> str:
        return "Matches " + ", ".join(matching_words(feed.intention, feed.focus, f"{r['title'] or ''} {r['body']}"))

    return [{**by_id[s.item_id], "score": s.score, "exploratory": 0, "reason": why(by_id[s.item_id])} for s in scores if s.score > 0]


async def publish_edition(store: EditionStore, feed: FeedSpec, day: str, run_id: str, candidates: list[str], usage: dict, notes: dict) -> dict:
    """Pick the posts, publish them and record the run.

    Falls back to keyword order only when the model's own picks come to nothing
    because a batch failed, and labels the edition so. With nothing to show it
    publishes nothing, which lets a later run fill the day. Retrying a finished
    run returns what it did the first time.
    """
    run_id = run_key(run_id, feed.id)
    if not await store.run(run_id):
        ranker = "llm"
        liked_authors = {r["author_key"] for r in await store.liked(feed.id) if r["author_key"]}
        less_like_authors = await store.less_like_authors(feed.id)
        picks = choose(feed, await store.ranked_unshown(feed, min(feed.min_score, feed.min_exploratory_score)), liked_authors, less_like_authors)
        if not picks and notes.get("ranking_problems"):
            ranker = "keyword"
            relaxed = feed.model_copy(update={"min_score": 0.0, "exploration_ratio": 0.0})
            picks = choose(relaxed, await _keyword_rows(store, feed, candidates))
        if picks:
            await store.publish(run_id, feed.id, day, ranker, picks, notes, usage)
        else:
            state = "failed" if notes.get("source_errors") and not notes.get("sources_ok") else "empty"
            await store.save_run(run_id, feed.id, day, state, usage, notes)
    done = await store.run(run_id)
    return {"feed": feed.id, "state": done["state"], "ranker": done["ranker"], "items": done["items"], "usage": usage}
