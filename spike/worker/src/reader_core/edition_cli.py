"""Build today's editions on this machine and write them as HTML pages.

    cd spike/worker/src
    uv run python -m reader_core.edition_cli --out /tmp/reader          # all feeds
    uv run python -m reader_core.edition_cli ai-agents --out /tmp/reader

Reads OPENROUTER_API_KEY, OPENROUTER_MODEL, BLUESKY_HANDLE and
BLUESKY_APP_PASSWORD from .dev.vars. Nothing is deployed or sent to Cloudflare.
Posts and judgments are kept in <out>/reader.sqlite, so a second run with
--day set to another date shows how the next day's edition would look.
Feeds found through links in good posts go in <out>/suggested.html, and people in <out>/people.html.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .bluesky import connect
from .edition import BATCH_SIZE, Llm, TransientRankingError, check_removed, gather, publish_edition, rank_batch, shortlist, source_groups
from .envfile import load_env
from .feeds import FEEDS, FeedSpec
from .find_people import find_people, judge_people, recheck_people
from .http import HttpxFetcher
from .localdb import SqliteDatabase
from .page import render_edition, render_people, render_suggestions
from .source_type import Settings
from .store import OWNER, Deployment, EditionStore
from .suggest import find_feeds, judge_feeds

DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1214"


async def build(store: EditionStore, feed: FeedSpec, day: str, fetcher, settings: Settings, llm: Llm | None) -> dict:
    if await store.has_edition(feed.id, day):
        return {"feed": feed.id, "state": "already_published"}
    sources, errors, problems = [], [], []
    for source_type, group in source_groups(feed):
        got = await gather(store, feed, source_type, group, fetcher, settings)
        sources += got.sources
        errors += got.errors
    ids = await shortlist(store, feed, sources)
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
    for n in range(0, len(ids), BATCH_SIZE):
        if llm is None:
            problems.append("no OpenRouter key")
            break
        try:
            out = await rank_batch(store, feed, ids[n : n + BATCH_SIZE], llm)
        except TransientRankingError as exc:
            out = {"usage": {}, "note": str(exc)[:200]}
        if out["note"]:
            problems.append(out["note"])
        for k in usage:
            usage[k] += out["usage"].get(k) or 0
    notes = {"sources_ok": len(sources), "source_errors": errors, "ranking_problems": problems, "candidates": len(ids)}
    return {**await publish_edition(store, feed, day, uuid.uuid4().hex, ids, usage, notes), **notes}


async def write_pages(store: EditionStore, out: Path, day: str) -> list[Path]:
    """One page per feed with an edition that day, with tabs that link to each other's files."""
    editions = {f.id: ed for f in FEEDS if (ed := await store.edition(f.id, day))}
    links = {feed_id: f"{feed_id}-{day}.html" for feed_id in editions}
    for f in FEEDS:
        if f.id in editions:
            (out / links[f.id]).write_text(render_edition(FEEDS, f, editions[f.id], links=links), encoding="utf-8")
    return [out / name for name in links.values()]


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("feeds", nargs="*", help="feed IDs (default: all)")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--day", default=datetime.now(timezone.utc).date().isoformat())
    args = parser.parse_args()
    unknown = set(args.feeds) - {f.id for f in FEEDS}
    if unknown:
        parser.error(f"unknown feeds: {', '.join(sorted(unknown))}")
    load_env()
    args.out.mkdir(parents=True, exist_ok=True)
    db = SqliteDatabase(str(args.out / "reader.sqlite"))
    store = EditionStore(db, OWNER)
    for feed in FEEDS:
        if not await store.add_topic(feed):  # what the store shows is of topics it has
            await store.update_topic(feed)  # it has changed since this folder was made
    fetcher, llm_fetcher = HttpxFetcher(), HttpxFetcher(timeout=120)
    key = os.environ.get("OPENROUTER_API_KEY")
    llm = Llm(llm_fetcher, key, os.environ.get("OPENROUTER_MODEL") or DEFAULT_MODEL) if key else None
    settings = os.environ.get
    bluesky = connect(fetcher, settings)  # for people, who are only looked up there
    try:
        for feed in FEEDS:
            if args.feeds and feed.id not in args.feeds:
                continue
            print(json.dumps(await build(store, feed, args.day, fetcher, settings, llm), indent=2))
        for feed in FEEDS if llm else []:
            if args.feeds and feed.id not in args.feeds:
                continue
            found = await find_feeds(store, feed, fetcher)
            if not found:
                print(f"{feed.id}: no new feeds to judge. That needs links in posts the model has scored well.")
            else:
                try:
                    print(json.dumps({"feed": feed.id, "found": [f["feed_url"] for f in found], **await judge_feeds(store, feed, found, llm)}, indent=2))
                except TransientRankingError as exc:
                    print(f"suggestions for {feed.id} failed: {exc}")
            try:
                if people := await find_people(store, feed, bluesky):
                    print(json.dumps({"feed": feed.id, "people": [p["name"] for p in people], **await judge_people(store, feed, people, llm, bluesky)}, indent=2))
            except Exception as exc:  # the editions are still worth writing
                print(f"people for {feed.id} failed: {exc!r}")
        try:
            await check_removed(Deployment(db), fetcher, settings)
        except Exception as exc:  # the pages can be written without it
            print(f"could not check for deleted posts: {exc!r}")
        try:
            await recheck_people(Deployment(db), bluesky)
        except Exception as exc:
            print(f"could not check people's profiles: {exc!r}")
        (args.out / "people.html").write_text(render_people(FEEDS, await store.people(), links={}), encoding="utf-8")
        (args.out / "suggested.html").write_text(render_suggestions(FEEDS, await store.suggestions(), links={}), encoding="utf-8")
        for path in await write_pages(store, args.out, args.day):
            print(f"wrote {path}")
    finally:
        await fetcher.aclose()
        await llm_fetcher.aclose()


if __name__ == "__main__":
    asyncio.run(main())
