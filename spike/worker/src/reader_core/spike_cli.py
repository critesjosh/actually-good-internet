"""Live source checks for Milestone 0. Run locally with your own keys.

    uv run python -m reader_core.spike_cli rss https://example.substack.com/feed
    uv run python -m reader_core.spike_cli person https://someones.blog/about
    uv run python -m reader_core.spike_cli web "production agent postmortem"   # TAVILY_API_KEY from .dev.vars
    uv run python -m reader_core.spike_cli bsky "agent evals"          # public, may 403
    BLUESKY_HANDLE=... BLUESKY_APP_PASSWORD=... uv run python -m reader_core.spike_cli bsky "agent evals"
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from .bluesky import BlueskyAdapter
from .discovery import autodiscover_feeds
from .http import HttpxFetcher
from .models import RetrievalRequest
from .people import links_from_personal_page
from .rss import RssAdapter
from .web_search import TavilySearchAdapter


def show(result):
    print(json.dumps({
        "items": [{"title": i.title, "url": str(i.canonical_url), "published": str(i.published_at), "author": i.author.display_name if i.author else None} for i in result.items[:10]],
        "people": [{"name": p.display_name, "links": [(l.kind.value, str(l.url), l.evidence) for l in p.links]} for p in result.people[:10]],
        "errors": [e.model_dump() for e in result.errors],
        "usage": result.usage.model_dump(),
    }, indent=2, default=str))


async def main(cmd: str, arg: str):
    f = HttpxFetcher()
    try:
        if cmd == "rss":
            show(await RssAdapter(f).retrieve(RetrievalRequest(source=arg)))
        elif cmd == "person":
            resp = await f.request("GET", arg)
            html = resp.body.decode("utf-8", "replace")
            print(json.dumps({
                "links": [(l.kind.value, str(l.url), l.evidence) for l in links_from_personal_page(html, arg)],
                "feeds": [s.feed_url for s in autodiscover_feeds(html, arg)],
            }, indent=2))
        elif cmd == "web":
            key = os.environ.get("TAVILY_API_KEY")
            if not key:
                sys.exit("TAVILY_API_KEY is not set (add it to spike/worker/.dev.vars)")
            show(await TavilySearchAdapter(f, key).retrieve(RetrievalRequest(query=arg, max_results=10)))
        elif cmd == "bsky":
            a = BlueskyAdapter(f, os.environ.get("BLUESKY_HANDLE"), os.environ.get("BLUESKY_APP_PASSWORD"))
            show(await a.retrieve(RetrievalRequest(query=arg, max_results=25)))
            show(await a.search_people(arg, limit=10))
        else:
            print(__doc__)
    finally:
        await f.aclose()


if __name__ == "__main__":
    from .envfile import load_env

    load_env()
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    asyncio.run(main(sys.argv[1], sys.argv[2]))
