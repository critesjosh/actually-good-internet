"""What agents can do, and the protocol they ask in."""

import base64
import json

import httpx
import pytest

from reader_core import mcp
from reader_core.agent_tools import TOOLS, Reader
from reader_core.feedback import Change
from reader_core.feeds import FEEDS, Source
from reader_core.localdb import SqliteDatabase
from reader_core.models import Item, Person
from reader_core.profile import Profile
from reader_core.safe_json import read_json
from reader_core.store import OWNER, Deployment, EditionStore

from .conftest import with_topics

PHILOSOPHY = next(f for f in FEEDS if f.id == "philosophy")
VERSION, CAPABILITIES = "io.modelcontextprotocol/protocolVersion", "io.modelcontextprotocol/clientCapabilities"


@pytest.fixture
async def store():
    store = EditionStore(with_topics(SqliteDatabase()), OWNER)
    await store.save_posts([
        Item(provider="rss", external_id="a", canonical_url="https://x.example/a", title="On habit", content="word " * 400),
        Item(provider="bluesky", external_id="at://did:plc:ada/app.bsky.feed.post/1", canonical_url="https://bsky.app/profile/ada.example/post/1", content="Short thought",
             author=Person(provider="bluesky", external_id="did:plc:ada", display_name="Ada")),
        Item(provider="rss", external_id="unshown", canonical_url="https://x.example/u", title="Not in an edition"),
    ])
    for day, ids in (("2026-12-22", ["a"]), ("2026-12-23", ["a", "at://did:plc:ada/app.bsky.feed.post/1"])):
        await store.publish(day, "philosophy", day, "llm", [{"id": i, "score": 1, "exploratory": 0, "reason": "fits"} for i in ids], {})
    await store.save_judgments("philosophy", "h", [{"id": "unshown", "score": 0, "exploratory": 0, "reason": None}])
    return store


async def no_builds(store, topic_id):
    pytest.fail("started a build")


async def send(store, method, params=None, version=None, **headers):
    params = params or {}
    if version:
        params = {**params, "_meta": {VERSION: version, CAPABILITIES: {}}}
        headers = {"mcp-protocol-version": version, "mcp-method": method, **({"mcp-name": params["name"]} if "name" in params else {}), **headers}
    return await mcp.answer(json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params}).encode(), httpx.Headers(headers, encoding="latin-1"), Reader(store, no_builds))


async def call(store, name, **arguments):
    status, body = await send(store, "tools/call", {"name": name, "arguments": arguments})
    text = body["result"]["content"][0]["text"]
    assert status == 200
    return text if body["result"]["isError"] else json.loads(text)


# --- tools ---

async def test_reading_an_edition(store):
    assert next(t for t in (await call(store, "list_topics"))["topics"] if t["id"] == "philosophy")["latest_edition"] == "2026-12-23"
    ed = await call(store, "read_edition", topic="philosophy")
    article, social = ed["posts"]
    assert (ed["day"], ed["older_day"], ed["newer_day"]) == ("2026-12-23", "2026-12-22", None)
    assert article["url"] == "https://x.example/a" and article["why_picked"] == "fits" and len(article["text"]) <= 421
    assert social["text"] == "Short thought" and social["where"] == "Bluesky" and social["author"] == "Ada"
    assert len((await call(store, "read_edition", topic="philosophy", day="2026-12-22"))["posts"]) == 1


@pytest.mark.parametrize("arguments,says", [
    ({"topic": "nope"}, "list_topics"), ({"topic": "protocols"}, "no edition yet"), ({"topic": "philosophy", "day": "2026-01-01"}, "that day"),
    ({"topic": "philosophy", "day": "yesterday"}, "day:"), ({}, "topic:"), ({"topic": "philosophy", "extra": 1}, "extra:"), ({"topic": "\ud800"}, "topic:"),
])
async def test_the_agent_is_told_what_was_wrong(store, arguments, says):
    said = await call(store, "read_edition", **arguments)
    assert isinstance(said, str) and says in said


async def test_a_like_or_save_shows_and_can_be_taken_back(store):
    async def marks():
        return [(p["liked"], p["saved"]) for p in (await call(store, "read_edition", topic="philosophy"))["posts"]][0]

    assert await call(store, "like_post", topic="philosophy", post="a") == {"liked": True, "title": "On habit"}
    assert await call(store, "save_post", post="a") == {"saved": True, "title": "On habit"}
    assert await marks() == (True, True)
    saved, = (await call(store, "read_saved"))["posts"]
    assert saved["id"] == "a" and saved["topics"] == [{"id": "philosophy", "liked": True}]
    await call(store, "unlike_post", topic="philosophy", post="a")
    await call(store, "unsave_post", post="a")
    assert await marks() == (False, False) and (await call(store, "read_saved"))["total"] == 0


async def test_a_like_or_save_that_did_nothing_says_so(store):
    assert "no edition" in await call(store, "like_post", topic="philosophy", post="unshown")
    assert "Nothing changed" in await call(store, "save_post", post="nope")
    await call(store, "like_post", topic="philosophy", post="a")
    await call(store, "save_post", post="a")
    await Deployment(store.db).mark_removed(["a"])
    assert "Nothing changed" in await call(store, "like_post", topic="philosophy", post="a")
    assert "Nothing changed" in await call(store, "save_post", post="a")
    gone = (await call(store, "read_edition", topic="philosophy"))["posts"][0]
    assert gone["removed_by_author"] and "text" not in gone and gone["why_picked"] is None


async def test_saved_posts_come_in_pages(store):
    for i in ("a", "unshown"):
        await store.save(i)
    page = await call(store, "read_saved", limit=1, offset=1)
    assert page["total"] == 2 and [p["id"] for p in page["posts"]] == ["a"]
    assert "limit:" in await call(store, "read_saved", limit=1000)


async def test_a_topic_hides_addresses_that_may_be_keys(store):
    key = "https://paid.example/feed/abc123def456ghi789jkl0"
    await store.update_topic(PHILOSOPHY.model_copy(update={"sources": [Source(type="rss", value=key), Source(type="rss", value="https://open.example/feed")]}))
    await store.propose("philosophy", "less news", [Change("deprioritize", "", "news", "you said so")])
    await store.set_feed_token("philosophy", "f" * 32)
    topic = await call(store, "read_topic", topic="philosophy")
    assert [s["value"] for s in topic["sources"]] == ["paid.example", "https://open.example/feed"]
    assert topic["changes_waiting_for_the_user"][0]["new"] == "news" and "f" * 32 not in json.dumps(topic)


async def test_suggestions_are_those_on_the_site(store):
    feed = {"site": "new.example", "state": "pending", "feed_url": "https://new.example/feed", "title": "New", "recent": ["One"], "reason": "fits", "score": 0.9}
    here = {"site": "open.example", "state": "pending", "feed_url": PHILOSOPHY.listed("rss")[0], "title": "Already followed"}
    keyed = {**feed, "site": "paid.example", "feed_url": "https://paid.example/feed?token=abc", "score": 0.5}
    await store.save_suggestions("philosophy", [feed, here, keyed])
    await store.save_suggestions("gone", [feed])
    ada = {"person_key": "did:plc:ada", "state": "pending", "name": "Ada", "posts": ["at://did:plc:ada/app.bsky.feed.post/1"], "score": 0.8, "reason": "Essays"}
    await store.save_people(PHILOSOPHY, [ada])
    found = await call(store, "read_suggestions")
    assert [f["feed"] for f in found["feeds"]] == ["https://new.example/feed", "paid.example"]
    assert [(p["name"], p["saved"], len(p["posts"])) for p in found["people"]] == [("Ada", False, 1)]
    await store.update_topic(PHILOSOPHY.model_copy(update={"intention": "Something else"}))
    assert (await call(store, "read_suggestions"))["people"] == []  # suggested for what the topic was
    await store.decide_person("philosophy", "did:plc:ada", "saved")
    assert (await call(store, "read_suggestions"))["people"][0]["saved"]
    await Deployment(store.db).mark_removed(ada["posts"])
    assert (await call(store, "read_suggestions"))["people"][0]["why"] is None  # it may speak of the post that is gone


async def test_reading_the_profile(store):
    await store.save_profile(Profile(knows="Web apps"))
    assert await call(store, "read_profile") == {"knows_well": "Web apps", "learning": "", "other": ""}


async def test_agents_know_which_tools_change_something():
    assert {t.name for t in TOOLS.values() if not t.changes} == {"list_topics", "read_topic", "read_edition", "read_saved", "read_suggestions", "read_profile", "list_changes"}
    assert {t.name for t in TOOLS.values() if t.described()["annotations"].get("destructiveHint")} == {"like_post", "not_for_me", "unlike_post", "undo_not_for_me", "unsave_post", "edit_topic", "update_profile", "undo_change"}
    for t in TOOLS.values():
        listed = t.described()
        assert listed["annotations"]["readOnlyHint"] is not t.changes and listed["inputSchema"]["additionalProperties"] is False


# --- protocol ---

async def test_the_current_version(store):
    status, body = await send(store, "server/discover", version=mcp.MODERN)
    assert status == 200 and body["result"]["supportedVersions"] == [mcp.MODERN] and body["result"]["resultType"] == "complete"
    status, body = await send(store, "tools/list", version=mcp.MODERN)
    assert [t["name"] for t in body["result"]["tools"]] == list(TOOLS) and body["result"]["cacheScope"] == "private" and body["result"]["ttlMs"]
    status, body = await send(store, "tools/call", {"name": "list_topics"}, mcp.MODERN)
    assert status == 200 and body["id"] == 7 and not body["result"]["isError"]
    encoded = f"=?base64?{base64.b64encode(b'list_topics').decode()}?="
    assert (await send(store, "tools/call", {"name": "list_topics"}, mcp.MODERN, **{"mcp-name": encoded}))[0] == 200
    for gone in ("ping", "resources/list"):
        status, body = await send(store, gone, version=mcp.MODERN)
        assert (status, body["error"]["code"]) == (404, mcp.NO_SUCH_METHOD)


@pytest.mark.parametrize("asked,given", [("2025-06-18", "2025-06-18"), ("2025-11-25", "2025-11-25"), ("2024-11-05", "2025-11-25"), (None, "2025-11-25")])
async def test_older_versions_open_with_a_handshake(store, asked, given):
    status, body = await send(store, "initialize", {"protocolVersion": asked})
    assert status == 200 and body["result"]["protocolVersion"] == given and "resultType" not in body["result"]
    status, body = await send(store, "tools/list", **{"mcp-protocol-version": given})
    assert body["result"]["tools"] and "ttlMs" not in body["result"]
    assert (await send(store, "ping"))[1]["result"] == {}
    status, body = await send(store, "resources/list")
    assert (status, body["error"]["code"]) == (200, mcp.NO_SUCH_METHOD)


@pytest.mark.parametrize("header,value", [("mcp-protocol-version", "2025-11-25"), ("mcp-method", "tools/list"), ("mcp-name", "read_profile"), ("mcp-name", "=?base64?*?="), ("mcp-name", "=?base64?é?=")])
async def test_headers_must_say_the_same_as_the_body(store, header, value):
    status, body = await send(store, "tools/call", {"name": "like_post"}, mcp.MODERN, **{header: value})
    assert (status, body["error"]["code"]) == (400, mcp.HEADER_MISMATCH)


async def test_a_version_nobody_knows_is_refused_with_the_ones_we_speak(store):
    status, body = await send(store, "tools/list", version="2031-01-01")
    assert (status, body["error"]["code"]) == (400, mcp.UNSUPPORTED_VERSION)
    assert body["error"]["data"] == {"supported": ["2026-07-28", "2025-11-25", "2025-06-18"], "requested": "2031-01-01"}
    assert (await send(store, "tools/list", {"_meta": {VERSION: ["x"]}}))[0] == 400


@pytest.mark.parametrize("message", [[], [{"jsonrpc": "2.0", "id": 1, "method": "ping"}], "x", {"id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": None, "method": "ping"},
                                     {"jsonrpc": "2.0", "id": True, "method": "ping"}, {"jsonrpc": "2.0", "id": 1}, {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []}])
async def test_malformed_messages_are_refused(store, message):
    status, body = await mcp.answer(json.dumps(message).encode(), httpx.Headers(), Reader(store, no_builds))
    assert status == 400 and body["error"]["code"] < 0


async def test_an_unknown_tool_is_an_error(store):
    for name in ("delete_everything", None, ["read_profile"]):
        assert (await send(store, "tools/call", {"name": name}))[1]["error"]["code"] == mcp.INVALID_PARAMS
    assert isinstance(await call(store, "list_topics", x=1), str)
    status, body = await send(store, "tools/call", {"name": "list_topics", "arguments": [1]})
    assert body["result"]["isError"]
    for wrong in ([], False, 0):
        assert (await send(store, "tools/call", {"name": "list_topics", "arguments": wrong}))[1]["result"]["isError"]


async def test_the_current_version_needs_the_clients_capabilities(store):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": {VERSION: mcp.MODERN}}}
    status, body = await mcp.answer(json.dumps(message).encode(), httpx.Headers({"mcp-protocol-version": mcp.MODERN, "mcp-method": "tools/list"}), Reader(store, no_builds))
    assert (status, body["error"]["code"]) == (400, mcp.INVALID_PARAMS)


# --- reading JSON ---

@pytest.mark.parametrize("deep", ["[" * 51 + "]" * 51, '{"a":' * 9000, '"\\\\" [' * 5000, "[" * 100_000])
def test_deep_json_is_refused_before_it_is_parsed(deep, monkeypatch):
    monkeypatch.setattr(json, "loads", lambda text: pytest.fail("parsed"))  # in a Worker that would stop the runtime
    with pytest.raises(ValueError):
        read_json(deep)


def test_brackets_in_text_are_not_nesting():
    for value in ([[["x"]]] * 100, {"a": "[" * 500, "b": '\\"' + "{" * 500}, "[" * 500):
        assert read_json(json.dumps(value)) == value
    for broken in ('"' * 99_999, '"\\', '"\\"' * 50_000, "]" * 100, ""):
        with pytest.raises(ValueError):
            read_json(broken)
