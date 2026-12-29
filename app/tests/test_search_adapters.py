import json
from datetime import datetime, timezone

from reader_core.bluesky import BlueskyAdapter
from reader_core.models import ProfileLinkKind, RetrievalRequest
from reader_core.web_search import TavilySearchAdapter

from .conftest import FakeFetcher, json_resp


async def test_tavily_adapter(fx):
    f = FakeFetcher({"https://api.tavily.com/search": json_resp(json.loads(fx("tavily_search.json")))})
    r = await TavilySearchAdapter(f, "KEY").retrieve(
        RetrievalRequest(query="production ai agent postmortem", max_results=10, since=datetime(2026, 1, 1, tzinfo=timezone.utc))
    )
    assert [str(i.canonical_url) for i in r.items] == ["https://ada.example.org/posts/agent-prod", "https://listicle.example.com/top-10"]
    assert all(i.discovery == "web_search" and i.provider == "web:tavily" for i in r.items)
    assert r.items[0].published_at.year == 2026 and r.items[1].published_at is None
    method, url, headers, body = f.calls[0]
    assert method == "POST" and headers["Authorization"] == "Bearer KEY"
    assert body["start_date"] == "2026-01-01" and body["include_answer"] is False and body["search_depth"] == "basic"
    assert r.usage.estimated_cost_usd == 0.008


async def test_tavily_advanced_costs_two_credits(fx):
    f = FakeFetcher({"https://api.tavily.com/search": json_resp(json.loads(fx("tavily_search.json")))})
    r = await TavilySearchAdapter(f, "KEY", search_depth="advanced").retrieve(RetrievalRequest(query="x"))
    assert r.usage.estimated_cost_usd == 0.016


async def test_search_adapter_http_error_is_reported_not_raised():
    f = FakeFetcher({"https://api.tavily.com/search": json_resp({"detail": {"error": "secret-ish detail"}}, status=429)})
    r = await TavilySearchAdapter(f, "KEY").retrieve(RetrievalRequest(query="x"))
    assert r.errors[0].retryable and not r.items
    assert "secret-ish" not in r.errors[0].message


async def test_bluesky_search_without_credentials_uses_public_appview(fx):
    f = FakeFetcher({"https://public.api.bsky.app/": json_resp(json.loads(fx("bluesky_search_posts.json")))})
    r = await BlueskyAdapter(f).retrieve(RetrievalRequest(query="llm agents observability"))
    assert len(r.items) == 2
    assert str(r.items[0].canonical_url) == "https://bsky.app/profile/ada.example.org/post/3lxyzrkey1"
    ada = next(p for p in r.people if p.handle == "ada.example.org")
    assert [l.kind for l in ada.links] == [ProfileLinkKind.BLUESKY, ProfileLinkKind.PERSONAL_SITE]
    bob = next(p for p in r.people if p.handle == "bob.bsky.social")
    assert [l.kind for l in bob.links] == [ProfileLinkKind.BLUESKY]


async def test_bluesky_403_explains_auth(fx):
    f = FakeFetcher({"https://public.api.bsky.app/": json_resp({"error": "Forbidden"}, status=403)})
    r = await BlueskyAdapter(f).retrieve(RetrievalRequest(query="x"))
    assert "BLUESKY_APP_PASSWORD" in r.errors[0].message


async def test_bluesky_with_app_password_uses_session(fx):
    f = FakeFetcher({
        "https://bsky.social/xrpc/com.atproto.server.createSession": json_resp({"accessJwt": "JWT", "did": "did:plc:me"}),
        "https://bsky.social/xrpc/app.bsky.feed.searchPosts": json_resp(json.loads(fx("bluesky_search_posts.json"))),
    })
    r = await BlueskyAdapter(f, handle="me.bsky.social", app_password="xxxx").retrieve(RetrievalRequest(query="x"))
    assert len(r.items) == 2
    assert f.calls[1][2]["Authorization"] == "Bearer JWT"
