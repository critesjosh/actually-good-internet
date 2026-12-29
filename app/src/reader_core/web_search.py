"""Web search adapter (Tavily): discovery outside the user's subscriptions.

RSS can't be searched and Bluesky search only covers Bluesky. A general web
search API fills that gap for exploratory items and for finding new sources.

Terms (Tavily Search API Agreement, last updated 2023-11-30): API output "must
not be retained for future use"; no storing, caching or building a database of
it; no redistribution. So Tavily results are *leads*, used within a single run:
we keep nothing Tavily returned. To use a result in an edition, we fetch the
page (or the feed it advertises) ourselves and use the site's own title and
metadata. Feeds found that way become *suggested* sources, never automatic
subscriptions.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from pydantic import ValidationError

from .http import Fetcher
from .models import Item, RetrievalRequest, RetrievalResult, SourceError, Usage

TAVILY_ENDPOINT = "https://api.tavily.com/search"
# Pay-as-you-go list price per credit (Dec 2026); basic search = 1 credit, advanced = 2.
# The free plan includes 1,000 credits a month. Re-check before relying on this.
TAVILY_COST_PER_CREDIT = 0.008
CREDITS = {"ultra-fast": 1, "fast": 1, "basic": 1, "advanced": 2}


def _id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:32]


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    for parse in (lambda v: datetime.fromisoformat(v.replace("Z", "+00:00")), lambda v: datetime.strptime(v, "%a, %d %b %Y %H:%M:%S %Z")):
        try:
            dt = parse(value)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def parse_tavily(payload: dict, query: str) -> list[Item]:
    items = []
    results = payload.get("results") if isinstance(payload, dict) else None
    for r in results if isinstance(results, list) else []:
        url = r.get("url") if isinstance(r, dict) else None
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        try:
            item = Item(
                provider="web:tavily",
                external_id=_id(url),
                canonical_url=url,
                title=r.get("title"),
                content=r.get("content"),  # Tavily snippet: in-run ranking only, never stored
                published_at=_parse_date(r.get("published_date")),
                source_url=f"tavily:{query}",
                discovery="web_search",
            )
        except ValidationError:
            continue  # e.g. an over-long or malformed URL: drop that hit, keep the rest
        items.append(item)
    return items


class TavilySearchAdapter:
    provider = "web:tavily"
    capabilities = {"search"}

    def __init__(self, fetcher: Fetcher, api_key: str, search_depth: str = "basic"):
        if search_depth not in CREDITS:
            raise ValueError(f"unknown search_depth {search_depth!r}")
        self.fetcher, self.api_key, self.search_depth = fetcher, api_key, search_depth

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        if not request.query:
            return RetrievalResult(errors=[SourceError(provider=self.provider, message="no query")])
        body: dict = {
            "query": request.query,
            "search_depth": self.search_depth,
            "max_results": min(request.max_results, 20),
            "include_published_date": True,
            "include_answer": False,  # no AI-written answers: we show original sources only
            "include_raw_content": False,
            "include_images": False,
        }
        if request.since:
            body["start_date"] = request.since.date().isoformat()
        try:
            resp = await self.fetcher.request(
                "POST", TAVILY_ENDPOINT, headers={"Authorization": f"Bearer {self.api_key}"}, json_body=body
            )
        except Exception as exc:
            return RetrievalResult(errors=[SourceError(provider=self.provider, message=type(exc).__name__, retryable=True)])
        credits = CREDITS[self.search_depth]
        usage = Usage(requests=1, estimated_cost_usd=round(credits * TAVILY_COST_PER_CREDIT, 4))
        if resp.status != 200:
            # Don't echo the response body: keep provider error text (and anything sensitive) out of logs.
            return RetrievalResult(
                errors=[SourceError(provider=self.provider, message=f"HTTP {resp.status}", retryable=resp.status in (429, 500, 502, 503))],
                usage=usage,
            )
        try:
            payload = resp.json()
        except ValueError:
            return RetrievalResult(errors=[SourceError(provider=self.provider, message="invalid JSON")], usage=usage)
        return RetrievalResult(items=parse_tavily(payload, request.query), usage=usage)
