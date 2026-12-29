"""The first run: signing in, checking keys, and a first topic."""

import json
import types
from urllib.parse import quote

import pytest

from reader_core.localdb import SqliteDatabase
from reader_core.setup import EXAMPLES, OPENROUTER_KEY_URL, TAVILY_USAGE_URL, check_keys
from reader_core.setup_page import render_setup
from reader_core.store import OWNER, Deployment, EditionStore

from .conftest import FakeFetcher, json_resp
from .test_entry import SIGNED_IN, entry, get, location, post

LOGIN = "https://bsky.social/xrpc/com.atproto.server.createSession"
KEYS = {"OPENROUTER_API_KEY": "or-key", "TAVILY_API_KEY": "tv-key", "BLUESKY_HANDLE": "me.example", "BLUESKY_APP_PASSWORD": "bs-pass"}
NEW = {"ACCESS_AUD": None}  # as in a new copy, where it isn't set


@pytest.fixture
def db(monkeypatch):
    db = SqliteDatabase()
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    return db


async def test_from_the_first_visit_to_the_first_topic(db):
    status, headers, body = await get("/", **NEW)
    assert status == 403 and "Protect this Worker behind Access" in body and "<nav" not in body
    assert b"no-store" in headers[b"cache-control"]
    status, _, body = await get("/", SIGNED_IN, **NEW)
    assert status == 403 and 'action="/setup/sign-in"' in body
    assert (await get("/docs", **NEW))[0] == (await get("/openapi.json", **NEW))[0] == 404
    assert (await get("/topics", SIGNED_IN, **NEW))[0] == 403  # not before the choice is made

    assert location(await post("/setup/sign-in", **NEW)) == "/"
    assert location(await get("/", SIGNED_IN, **NEW)) == "/setup"
    status, _, body = await get("/setup", SIGNED_IN, **NEW)
    assert status == 200 and "<code>OPENROUTER_API_KEY</code>" in body and "/setup/check" not in body  # nothing to check yet
    assert "/topics/new?example=Home%20cooking" in body and "Philosophy" not in body

    for name, sentence in EXAMPLES.items():
        assert sentence in (await get(f"/topics/new?example={quote(name)}", SIGNED_IN, **NEW))[2]
    assert location(await post("/topics", {"name": "Gardens", "intention": "Grow food", "rss": "https://g.example/feed"}, **NEW)) == "/f/gardens"
    status, _, body = await get("/", SIGNED_IN, **NEW)
    assert status == 200 and "Gardens" in body and "Build it now" in body


async def test_only_a_signed_in_owner_can_choose_the_sign_in_and_only_once(db):
    store = EditionStore(db, OWNER)
    assert (await post("/setup/sign-in", access=None, **NEW))[0] == 403
    for origin in (None, "https://evil.example"):
        assert (await post("/setup/sign-in", origin=origin, **NEW))[0] == 403
    assert await Deployment(store.db).access_aud() is None

    await post("/setup/sign-in", **NEW)
    other = types.SimpleNamespace(aud="app-2")
    await post("/setup/sign-in", access=other, **NEW)
    assert await Deployment(store.db).access_aud() == "app-1"
    for path in ("/", "/setup", "/topics", "/saved"):
        assert (await get(path, other, **NEW))[0] == 403
        assert (await get(path, **NEW))[0] == 403


async def test_a_sign_in_in_the_settings_wins(db):
    await Deployment(db).choose_access("app-2")
    assert (await get("/topics", SIGNED_IN))[0] == 200
    assert (await get("/topics", types.SimpleNamespace(aud="app-2")))[0] == 403
    status, _, body = await get("/", None)  # as on a site that was set up by hand
    assert status == 403 and "Protect this Worker" not in body


async def test_a_reader_whose_topics_were_all_removed_is_not_new(db):
    from .conftest import with_topics
    with_topics(db)
    for t in await EditionStore(db, OWNER).topics():
        await EditionStore(db, OWNER).set_topic_removed(t.id, True)
    status, _, body = await get("/", SIGNED_IN)
    assert status == 200 and "No topics" in body


async def test_missing_tables_are_explained(db):
    db.conn.executescript("DROP TABLE setup")
    status, _, body = await get("/", **NEW)
    assert status == 503 and "D1 &gt; Edit" in body
    assert (await get("/", SIGNED_IN))[0] != 503  # set in the settings, so the table isn't read


async def test_keys_are_checked_without_showing_them(db, monkeypatch):
    fetcher = FakeFetcher({OPENROUTER_KEY_URL: json_resp({"data": {"limit_remaining": None, "is_free_tier": False}}),
                           TAVILY_USAGE_URL: json_resp({"detail": "bad key tv-key"}, 401), LOGIN: json_resp({"accessJwt": "t"})})
    monkeypatch.setattr(entry, "WorkersFetcher", lambda **k: fetcher)
    status, _, body = await post("/setup/check", **KEYS)
    assert status == 200 and body.count("<b>Works.</b>") == 2 and body.count("<b>Needs attention.</b>") == 1
    assert not any(k in body for k in ("or-key", "tv-key", "bs-pass"))
    assert (await post("/setup/check", access=None, **KEYS))[0] == 403
    assert (await post("/setup/check", origin="https://evil.example", **KEYS))[0] == 403


@pytest.mark.parametrize("answer, works, says", [
    (json_resp({"data": {"limit_remaining": 4.5}}), True, "works"),
    (json_resp({"data": {"limit_remaining": 0}}), False, "used up"),
    (json_resp({"data": {"limit_remaining": None, "is_free_tier": True}}), False, "never bought credits"),
    (json_resp({}, 401), False, "refused"),
    (json_resp({}, 500), False, "nothing about the key"),
])
async def test_openrouter_answers(answer, works, says):
    result = (await check_keys(FakeFetcher({OPENROUTER_KEY_URL: answer}), {"OPENROUTER_API_KEY": "k"}.get))["OpenRouter"]
    assert result.works is works and says in result.message


async def test_a_service_that_is_down_does_not_stop_the_others(capsys):
    class Down(FakeFetcher):
        async def request(self, method, url, **k):
            if url == OPENROUTER_KEY_URL:
                raise ConnectionError("or-key")
            return await super().request(method, url, **k)

    results = await check_keys(Down({TAVILY_USAGE_URL: json_resp({}), LOGIN: json_resp({}, 401)}), KEYS.get)
    assert {k: r.works for k, r in results.items()} == {"OpenRouter": False, "Bluesky": False, "Tavily": True}
    assert "or-key" not in capsys.readouterr().out


async def test_half_a_bluesky_sign_in_counts_as_missing():
    assert await check_keys(FakeFetcher({}), {"BLUESKY_HANDLE": "me.example"}.get) == {}
    assert "Add <code>BLUESKY_APP_PASSWORD</code>." in render_setup([], {"BLUESKY_HANDLE": "me.example"}.get)
    assert "Check the keys" in render_setup([], KEYS.get) and json.dumps(KEYS["OPENROUTER_API_KEY"]) not in render_setup([], KEYS.get)
