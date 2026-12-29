"""Regression tests for Codex's second review of PR 1."""

import asyncio
import json

import httpx
import pytest

from reader_core import http as http_mod
from reader_core.bluesky import BlueskyAdapter
from reader_core.envfile import parse_env
from reader_core.http import HttpResponse, HttpxFetcher, UnsafeRedirect
from reader_core.models import Item, RetrievalRequest
from reader_core.ranking import (
    REASON_MAX_CHARS,
    build_messages,
    max_completion_tokens,
    rank_with_openrouter,
    token_upper_bound,
    validate_ranking,
)
from reader_core.rss import parse_feed
from reader_core.web_search import parse_tavily

from .conftest import FakeFetcher, json_resp


# --- P1: credentials never follow a cross-origin redirect -------------------

async def test_authenticated_cross_origin_redirect_is_refused():
    seen = []

    def handler(req):
        seen.append((req.url.host, req.headers.get("authorization")))
        if req.url.host == "api.example.com":
            return httpx.Response(307, headers={"location": "https://evil.example.net/steal"})
        return httpx.Response(200, content=b"{}")

    f = HttpxFetcher(transport=httpx.MockTransport(handler))
    with pytest.raises(UnsafeRedirect):
        await f.request("POST", "https://api.example.com/search", headers={"Authorization": "Bearer SECRET"}, json_body={})
    assert all(host != "evil.example.net" for host, _ in seen)
    await f.aclose()


async def test_authenticated_same_origin_redirect_is_followed():
    def handler(req):
        if req.url.path == "/v1":
            return httpx.Response(308, headers={"location": "/v2"})
        return httpx.Response(200, content=b"ok")

    f = HttpxFetcher(transport=httpx.MockTransport(handler))
    r = await f.request("GET", "https://api.example.com/v1", headers={"Authorization": "Bearer SECRET"})
    assert r.body == b"ok"
    await f.aclose()


async def test_unauthenticated_cross_origin_redirect_is_followed():
    def handler(req):
        if req.url.host == "old.example.com":
            return httpx.Response(301, headers={"location": "https://new.example.org/feed"})
        return httpx.Response(200, content=b"feed")

    f = HttpxFetcher(transport=httpx.MockTransport(handler))
    assert (await f.request("GET", "https://old.example.com/feed")).body == b"feed"
    await f.aclose()


async def test_hostnames_resolving_to_private_addresses_are_refused(monkeypatch):
    async def fake_getaddrinfo(host, port, type=0):
        return [(None, None, None, None, ("10.0.0.5", 0))]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    assert not await http_mod.resolves_to_public("intranet.example.com")
    f = HttpxFetcher(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    f.check_dns = True
    with pytest.raises(UnsafeRedirect):
        await f.request("GET", "https://intranet.example.com/feed")
    await f.aclose()


# --- Token budget -------------------------------------------------------------

class FakeBudget:
    def __init__(self, limit):
        self.limit, self.used, self.calls = limit, 0, []

    async def reserve(self, n):
        self.calls.append(("reserve", n))
        if self.used + n > self.limit:
            return False
        self.used += n
        return True

    async def settle(self, reserved, actual):
        self.calls.append(("settle", reserved, actual))
        self.used += min(actual, reserved) - reserved


def _batch(n=3, title="t"):
    return [Item(provider="rss", external_id=f"i{k}", canonical_url=f"https://x.example/{k}", title=title * 1000, content="c" * 5000) for k in range(n)]


def _ok_response(items, usage):
    content = json.dumps({"ranked": [{"id": i.external_id, "relevance": 0.5, "usefulness": 0.5, "exploratory": False, "reason": "r"} for i in items]})
    return json_resp({"choices": [{"message": {"content": content}}], "usage": usage, "model": "m"})


async def test_budget_reserves_upper_bound_and_settles_to_billed_usage():
    items = _batch()
    f = FakeFetcher({"https://openrouter.ai/": _ok_response(items, {"prompt_tokens": 900, "completion_tokens": 100})})
    b = FakeBudget(10**6)
    run = await rank_with_openrouter(f, "K", "m", "i" * 5000, ["f" * 500] * 50, [], items, budget=b)
    reserved = b.calls[0][1]
    assert reserved == token_upper_bound(build_messages("i" * 5000, ["f" * 500] * 50, [], items), len(items))
    assert b.used == 1000 and run.report.accepted
    body = f.calls[0][3]
    assert body["max_tokens"] == max_completion_tokens(len(items))


async def test_prompt_inputs_are_capped_so_the_bound_is_finite():
    huge = build_messages("i" * 10**6, ["f" * 10**5] * 1000, ["d" * 10**5] * 1000, _batch(25))
    assert sum(len(m["content"]) for m in huge) < 60_000


async def test_budget_refusal_sends_nothing():
    f = FakeFetcher({})
    run = await rank_with_openrouter(f, "K", "m", "i", [], [], _batch(), budget=FakeBudget(10))
    assert run.http_status == 0 and not f.calls


async def test_reservation_released_only_when_request_was_never_sent():
    from reader_core.http import RequestNotSent

    class NotSent:
        async def request(self, *a, **k):
            raise RequestNotSent("dns")

    class Dropped:
        async def request(self, *a, **k):
            raise ConnectionResetError("reset while reading the body")

    b = FakeBudget(10**6)
    with pytest.raises(RequestNotSent):
        await rank_with_openrouter(NotSent(), "K", "m", "i", [], [], _batch(), budget=b)
    assert b.used == 0
    with pytest.raises(ConnectionResetError):
        await rank_with_openrouter(Dropped(), "K", "m", "i", [], [], _batch(), budget=b)
    assert b.used == b.calls[-2][1]  # may have been billed: the whole bound stays charged


async def test_error_response_settles_to_reported_usage():
    body = {"error": {"message": "rate limited"}, "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
    f = FakeFetcher({"https://openrouter.ai/": json_resp(body, status=429)})
    b = FakeBudget(10**6)
    run = await rank_with_openrouter(f, "K", "m", "i", [], [], _batch(), budget=b)
    assert run.retryable and b.used == 0


@pytest.mark.parametrize("payload", [None, {"error": {"message": "bad gateway"}}, {"usage": {"prompt_tokens": "?"}}])
async def test_error_without_usage_keeps_the_reservation_across_retries(payload):
    f = FakeFetcher({"https://openrouter.ai/": HttpResponse(502, json.dumps(payload).encode())})
    b = FakeBudget(10**6)
    run = await rank_with_openrouter(f, "K", "m", "i", [], [], _batch(), budget=b)
    assert run.retryable and b.used == b.calls[0][1] > 0


# --- Long ranking reasons -------------------------------------------------------

def test_long_reason_is_truncated_not_rejected():
    raw = json.dumps({"ranked": [
        {"id": "a", "relevance": 0.9, "usefulness": 0.9, "exploratory": False, "reason": "x" * 500},
        {"id": "b", "relevance": 0.5, "usefulness": 0.5, "exploratory": True, "reason": "short"},
    ]})
    r = validate_ranking(raw, {"a", "b"})
    assert r.schema_error is None and [c.id for c in r.accepted] == ["a", "b"]
    assert len(r.accepted[0].reason) == REASON_MAX_CHARS and r.accepted[0].reason.endswith("…")


# --- Feed encoding ---------------------------------------------------------------

def test_utf16_bom_feed_without_declaration_still_parses():
    xml = '<rss version="2.0"><channel><title>Ü</title><item><title>é</title><link>https://x.example/a</link></item></channel></rss>'
    body = b"\xff\xfe" + xml.encode("utf-16-le")
    r = parse_feed(body, "https://x.example/feed")
    assert [i.title for i in r.items] == ["é"]


def test_server_charset_is_respected():
    body = '<rss version="2.0"><channel><item><title>caf\xe9</title><link>https://x.example/a</link></item></channel></rss>'.encode("latin-1")
    r = parse_feed(body, "https://x.example/feed", content_type="application/rss+xml; charset=iso-8859-1")
    assert r.items[0].title == "café"


# --- Tavily --------------------------------------------------------------------

def test_invalid_tavily_hit_is_dropped_not_fatal():
    payload = {"results": [
        {"title": "too long", "url": "https://x.example/" + "a" * 3000, "content": ""},
        {"title": "good", "url": "https://ok.example/post", "content": "fine"},
    ]}
    assert [i.title for i in parse_tavily(payload, "q")] == ["good"]


# --- Bluesky -------------------------------------------------------------------

async def test_bluesky_overlapping_calls_count_their_own_requests(fx):
    class SlowFetcher(FakeFetcher):
        async def request(self, method, url, **kw):
            await asyncio.sleep(0.01 if "searchPosts" in url else 0)
            return await super().request(method, url, **kw)

    f = SlowFetcher({
        "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts": json_resp(json.loads(fx("bluesky_search_posts.json"))),
        "https://public.api.bsky.app/xrpc/app.bsky.actor.searchActors": json_resp({"actors": []}),
    })
    a = BlueskyAdapter(f)
    r1, r2 = await asyncio.gather(a.retrieve(RetrievalRequest(query="x")), a.search_people("x"))
    assert r1.usage.requests == 1 and r2.usage.requests == 1


# --- .env ----------------------------------------------------------------------

def test_malformed_quotes_are_reported_and_skipped():
    values, problems = parse_env('A="unterminated\nB="ok" # fine\nC="x" trailing\nD=\'y\'\n')
    assert values == {"B": "ok", "D": "y"}
    assert problems == ["line 1: unterminated quote", "line 3: unexpected text after closing quote"]


# --- Reasoning must not use up the output cap -------------------------------

async def test_request_turns_reasoning_off():
    f = FakeFetcher({"https://openrouter.ai/": json_resp({"choices": [{"message": {"content": '{"ranked": []}'}}]})})
    await rank_with_openrouter(f, "K", "m", "i", [], [], _batch())
    assert f.calls[0][3]["reasoning"] == {"effort": "none", "exclude": True}


async def test_null_content_reports_finish_reason_and_charges_budget():
    resp = {"choices": [{"finish_reason": "length", "message": {"content": None}}], "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
    f = FakeFetcher({"https://openrouter.ai/": json_resp(resp)})
    b = FakeBudget(10**6)
    run = await rank_with_openrouter(f, "K", "m", "i", [], [], _batch(), budget=b)
    assert "finish_reason=length" in run.report.schema_error
    assert b.used == 150


# --- Round 3 -------------------------------------------------------------------

def test_token_bound_covers_one_token_per_byte():
    emoji = [Item(provider="rss", external_id="e", canonical_url="https://x.example/e", title="🙂" * 300, content="🧪" * 1200)]
    msgs = build_messages("i", [], [], emoji)
    prompt_bytes = sum(len(m["content"].encode()) for m in msgs)
    assert token_upper_bound(msgs, 1) >= prompt_bytes + max_completion_tokens(1)


async def test_settlement_records_full_billed_usage_even_above_estimate():
    items = _batch(1)
    f = FakeFetcher({"https://openrouter.ai/": _ok_response(items, {"prompt_tokens": 10**7, "completion_tokens": 5})})
    b = FakeBudget(10**9)
    await rank_with_openrouter(f, "K", "m", "i", [], [], items, budget=b)
    assert b.calls[-1] == ("settle", b.calls[0][1], 10**7 + 5)


async def test_no_content_reply_keeps_usage_on_the_run():
    items = _batch(1)
    f = FakeFetcher({"https://openrouter.ai/": json_resp({"choices": [{"message": {"content": None}, "finish_reason": "length"}], "usage": {"prompt_tokens": 50, "completion_tokens": 7, "cost": 0.001}})})
    run = await rank_with_openrouter(f, "K", "m", "i", [], [], items, budget=FakeBudget(10**6))
    assert run.report.schema_error and "length" in run.report.schema_error
    assert (run.prompt_tokens, run.completion_tokens, run.cost_usd) == (50, 7, 0.001)


@pytest.mark.parametrize("payload", [None, [], "oops", {"usage": "bad", "choices": "bad"}])
async def test_malformed_envelopes_settle_and_do_not_raise(payload):
    for status in (200, 502):
        f = FakeFetcher({"https://openrouter.ai/": HttpResponse(status, json.dumps(payload).encode())})
        b = FakeBudget(10**6)
        run = await rank_with_openrouter(f, "K", "m", "i", [], [], _batch(1), budget=b)
        assert run.report.schema_error
        assert b.calls[-1][0] == "settle"


async def test_connect_failure_is_reported_as_not_sent():
    from reader_core.http import RequestNotSent

    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    f = HttpxFetcher(transport=httpx.MockTransport(handler))
    with pytest.raises(RequestNotSent):
        await f.request("POST", "https://openrouter.ai/api/v1/chat/completions", json_body={})
    await f.aclose()
