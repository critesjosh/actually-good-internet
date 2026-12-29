"""Routes, the Access check and the Workflow, run in CPython.

``workers`` only exists inside the Workers runtime, so it is replaced by the
few names entry.py uses.
"""

import asyncio
import base64
import hashlib
import json
import re
import sys
import types
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx
import pytest

from .conftest import FakeFetcher, json_resp, with_topics


class _Entrypoint:
    def __init__(self, ctx=None, env=None):
        self.ctx, self.env = ctx, env


async def _asgi_fetch(app, request, env):
    """``request`` is a path to get, or (path, form, Origin header) to post.
    The form is its fields, or an httpx.Request with a file."""
    url, form, origin = request if isinstance(request, tuple) else (request, None, None)
    path, _, query = url.partition("?")
    headers = [(b"host", b"reader.example")] + ([(b"origin", origin.encode())] if origin else [])
    scope = {"type": "http", "method": "GET" if form is None else "POST", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
             "headers": headers, "scheme": "https", "http_version": "1.1", "asgi": {"version": "3.0"}, "env": env}
    sent = []
    if isinstance(form, httpx.Request):
        headers.append((b"content-type", form.headers["content-type"].encode()))
        sending = form.read()
    else:
        sending = urlencode(form or {}).encode()

    async def receive():
        return {"type": "http.request", "body": sending, "more_body": False}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent[0]["status"], dict(sent[0]["headers"]), b"".join(m.get("body", b"") for m in sent[1:]).decode()


sys.modules["workers"] = types.SimpleNamespace(
    WorkerEntrypoint=_Entrypoint, WorkflowEntrypoint=_Entrypoint, fetch=None, asgi=types.SimpleNamespace(fetch=_asgi_fetch))

sys.modules["js"] = types.ModuleType("js")

import entry  # noqa: E402

for _name in ("workers", "js", "workers_fetch"):  # test_workers_fetch.py installs its own fakes
    del sys.modules[_name]

from reader_core.feedback import Change  # noqa: E402
from reader_core.feeds import FEEDS  # noqa: E402
from reader_core.localdb import SqliteDatabase  # noqa: E402
from reader_core.models import Item, Person  # noqa: E402
from reader_core.openrouter import NoAnswer  # noqa: E402
from reader_core.store import OWNER, EditionStore  # noqa: E402

PAGES = ["/", "/manifest.webmanifest", "/saved", "/suggested", "/topics", "/topics/new", "/topics/new/form", "/topics/philosophy/edit", "/topics/philosophy/changes", "/topics/philosophy/topic.json", "/topics/philosophy/feeds.opml", "/profile", "/agents", "/setup", "/f/philosophy", "/f/philosophy/2026-12-23", "/f/nope"]


@pytest.fixture
def db(monkeypatch):
    db = with_topics(SqliteDatabase())
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    return db


def get(path, access=None, **env):
    env = {"DB": None, "ACCESS_AUD": "app-1", **env}
    return entry.Default(types.SimpleNamespace(**({"access": access} if access else {})), types.SimpleNamespace(**env)).fetch(path)


SIGNED_IN = types.SimpleNamespace(aud="app-1")


@pytest.mark.parametrize("path", PAGES)
async def test_pages_need_an_access_sign_in(db, path):
    assert (await get(path))[0] == 403


async def test_pages_are_tied_to_one_access_application(db):
    assert (await get("/", SIGNED_IN, ACCESS_AUD=""))[0] == 403  # not configured
    assert (await get("/", SIGNED_IN, ACCESS_AUD="app-2"))[0] == 403
    assert (await get("/", SIGNED_IN, ACCESS_AUD="app-1"))[0] == 200


async def test_access_sign_in_does_not_open_the_admin_routes(db):
    assert (await get("/spike/rss", SIGNED_IN, SPIKE_ADMIN_TOKEN="t"))[0] == 401


async def test_a_header_cannot_fake_the_sign_in(db):
    transport = httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": types.SimpleNamespace(DB=None)}, r, send))
    async with httpx.AsyncClient(transport=transport, base_url="https://x.example") as client:
        r = await client.get("/", headers={"Cf-Access-Jwt-Assertion": "x", "Cf-Access-Authenticated-User-Email": "a@b.example", "access_aud": "x"})
    assert r.status_code == 403


async def test_pages_show_the_edition_with_strict_headers(db):
    store = EditionStore(db, OWNER)
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="On habit")])
    await store.publish("e", "philosophy", "2026-12-23", "llm", [{"id": "1", "score": 1, "exploratory": 0, "reason": "why"}], {})
    for path in ("/f/philosophy", "/f/philosophy/2026-12-23"):
        status, headers, body = await get(path, SIGNED_IN)
        assert status == 200 and "On habit" in body
        assert b"default-src 'none'" in headers[b"content-security-policy"] and headers[b"cache-control"] == b"private, no-store"
    assert (await get("/f/philosophy/2026-12-22", SIGNED_IN))[0] == 404
    assert (await get("/f/nope", SIGNED_IN))[0] == 404


async def test_the_site_can_be_installed(db):
    _, page_headers, body = await get("/topics", SIGNED_IN)
    assert "<title>Topics · Actually Good Internet</title>" in body
    assert '<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">' in body  # else it's asked for without the sign-in
    assert 0 < body.index('content="#191a1b" media=') < body.index('content="#fbfaf7">')  # the first theme color that matches wins
    assert b"manifest-src 'self'" in page_headers[b"content-security-policy"]
    status, headers, body = await get("/manifest.webmanifest", SIGNED_IN)
    assert status == 200 and headers[b"content-type"] == b"application/manifest+json"
    manifest = json.loads(body)
    assert (manifest["name"], manifest["short_name"], manifest["id"]) == ("Actually Good Internet", "AGI", "/")  # another id would be another app
    assert manifest["display"] == "standalone" and manifest["start_url"] == manifest["scope"] == "/"
    for icon in manifest["icons"]:  # inside the manifest, since Chrome fetches icons without the sign-in
        kind, _, data = icon["src"].partition(",")
        png = base64.b64decode(data, validate=True)
        width, height = int.from_bytes(png[16:20]), int.from_bytes(png[20:24])
        assert kind == "data:image/png;base64" and png.startswith(b"\x89PNG") and icon["sizes"] == f"{width}x{height}"
    assert {(i["sizes"], i["purpose"]) for i in manifest["icons"]} >= {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")}


class Step:
    """Runs steps straight away and checks their results could be stored."""

    def __init__(self):
        self.names = []

    async def sleep(self, name, duration):
        self.names.append(name)

    def do(self, name, config=None):
        def wrap(fn):
            async def call():
                assert name not in self.names, f"duplicate step name {name}"
                self.names.append(name)
                return json.loads(json.dumps(await fn()))
            return call
        return wrap


@pytest.mark.parametrize("payload", ["{}", {}, None])
async def test_workflow_reports_every_feed_when_all_sources_are_down(db, monkeypatch, payload):
    async def down(self, *a, **k):
        raise ConnectionError("offline")

    monkeypatch.setattr(entry.WorkersFetcher, "request", down)
    env = types.SimpleNamespace(DB=None, OPENROUTER_API_KEY="k", OPENROUTER_MODEL="m", DAILY_TOKEN_BUDGET="1000")
    event = {"payload": payload, "timestamp": datetime(2026, 12, 23, 11, tzinfo=timezone.utc), "instanceId": "run"}
    results = await entry.EditionWorkflow(None, env).run(event, Step())
    assert [(r["feed"], r["state"]) for r in results] == [(f.id, "failed") for f in FEEDS]
    status, _, body = await get("/", SIGNED_IN)
    assert status == 200 and "found nothing to show" in body


# --- changes ---

HOME = "https://reader.example"
CHANGES = ["/like", "/unlike", "/not-for-me", "/not-for-me/undo", "/save", "/unsave", "/suggested/add", "/suggested/dismiss", "/suggested/restore", "/people/save", "/people/unsave", "/people/dismiss", "/people/restore", "/topics", "/topics/new/draft", "/topics/new/file", "/topics/philosophy", "/topics/philosophy/remove", "/topics/philosophy/restore", "/topics/philosophy/build", "/topics/philosophy/feed/on", "/topics/philosophy/feed/off", "/profile", "/profile/start", "/start", "/setup/check",
           "/topics/philosophy/feedback", "/topics/philosophy/changes/c/accept", "/topics/philosophy/changes/c/dismiss", "/topics/philosophy/changes/c/undo", "/agents/c/undo"]
TOPIC = {"name": "Gardens", "intention": "Grow food at home", "rss": "https://g.example/feed"}


def post(path, form=None, access=SIGNED_IN, origin=HOME, **env):
    return get((path, form or {}, origin), access, **env)


def location(response):
    assert response[0] == 303
    return response[1][b"location"].decode()


BOARD_FORMS = ["/topics/philosophy/post", "/topics/philosophy/post/off", "/board/name", "/board/p-1/subscribe", "/board/p-1/unsubscribe", "/board/p-1/report", "/board/review/approve", "/board/review/refuse", "/board/review/block", "/board/starters/on", "/board/starters/off"]  # test_board.py
LOGIN_FORMS = ["/sign-in", "/sign-up", "/forgot", "/reset", "/sign-out", "/connect", "/account/disconnect", "/account/claim", "/account/sign-ups", "/account/delete"]  # test_login.py


def test_every_change_is_covered_below():
    routes = {r.path.replace("{topic_id}", "philosophy").replace("{change_id}", "c").replace("{post_id}", "p-1") for r in entry.app.routes if "POST" in getattr(r, "methods", ()) and not r.path.startswith("/spike/")} - {"/mcp", "/setup/sign-in", "/api/auth/{path:path}", "/stripe/webhook", "/plan/subscribe", "/plan/manage", "/plan/code", "/codes", "/codes/off", *LOGIN_FORMS}  # JSON, not a form, test_setup.py, test_billing.py and test_codes.py
    routes = routes - {"/people/{change}", "/topics/philosophy/feed/{change}"} | {f"/topics/philosophy/feed/{c}" for c in ("on", "off")} | {f"/people/{c}" for c in entry.PERSON_CHANGES}
    routes = routes - {"/board/review/{change}"} | {f"/board/review/{c}" for c in ("approve", "refuse", "block")}
    routes = routes - {"/board/starters/{change}"} | {f"/board/starters/{c}" for c in ("on", "off")}
    assert routes == {*CHANGES, *BOARD_FORMS}


@pytest.mark.parametrize("path", CHANGES)
async def test_changes_need_a_sign_in_and_our_own_form(db, path):
    before = [t.id for t in await EditionStore(db, OWNER).topics()]
    assert (await post(path, TOPIC, access=None))[0] == 403
    for origin in (None, "null", "https://evil.example", "http://reader.example", "https://reader.example.evil.example"):
        assert (await post(path, TOPIC, origin=origin))[0] == 403
    assert [t.id for t in await EditionStore(db, OWNER).topics()] == before


async def test_our_pages_let_the_browser_say_where_a_form_came_from(db):
    # Under "no-referrer" browsers send "Origin: null", and every change would be refused.
    headers = (await get("/topics", SIGNED_IN))[1]
    assert headers[b"referrer-policy"] == b"same-origin" and b"form-action 'self'" in headers[b"content-security-policy"]


async def test_saving_returns_to_the_post_and_lists_it(db):
    store = EditionStore(db, OWNER)
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="On habit")])
    await store.publish("e", "philosophy", "2026-12-23", "llm", [{"id": "1", "score": 1, "exploratory": 0, "reason": "why"}], {})
    form = {"post": "1", "back": "/f/philosophy/2026-12-23#p1"}
    assert location(await post("/save", form)) == form["back"]
    assert "On habit" in (await get("/saved", SIGNED_IN))[2]
    assert 'action="/unsave"' in (await get("/f/philosophy", SIGNED_IN))[2]
    assert location(await post("/unsave", form)) == form["back"]
    assert "Nothing saved yet" in (await get("/saved", SIGNED_IN))[2]


async def test_liking_returns_to_the_post_and_can_be_undone(db):
    store = EditionStore(db, OWNER)
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="On habit")])
    await store.publish("e", "philosophy", "2026-12-23", "llm", [{"id": "1", "score": 1, "exploratory": 0, "reason": "why"}], {})
    form = {"post": "1", "topic": "philosophy", "back": "/f/philosophy/2026-12-23#p1"}
    assert location(await post("/like", form)) == form["back"]
    assert 'action="/unlike"' in (await get("/f/philosophy", SIGNED_IN))[2]
    assert location(await post("/unlike", form)) == form["back"]
    assert 'action="/like"' in (await get("/f/philosophy", SIGNED_IN))[2]


async def test_a_saved_post_can_be_liked_on_the_saved_page(db):
    store = EditionStore(db, OWNER)
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="On habit")])
    await store.publish("e", "philosophy", "2026-12-23", "llm", [{"id": "1", "score": 1, "exploratory": 0, "reason": "why"}], {})
    await store.save("1")
    assert 'action="/like"' in (await get("/saved", SIGNED_IN))[2]
    form = {"post": "1", "topic": "philosophy", "back": "/saved#p1"}
    assert location(await post("/like", form)) == "/saved#p1"
    assert "Liked. Undo" in (await get("/saved", SIGNED_IN))[2] and "Liked. Undo" in (await get("/f/philosophy", SIGNED_IN))[2]
    assert location(await post("/unlike", form)) == "/saved#p1"
    assert 'action="/like"' in (await get("/saved", SIGNED_IN))[2]


@pytest.mark.parametrize("back", ["https://evil.example/saved#p1", "https://evil.example/", "//evil.example", "/f/x/2026-12-23#p1\nSet-Cookie: a=b", "/f/../topics", ""])
async def test_saving_never_leads_to_another_site(db, back):
    assert location(await post("/save", {"post": "1", "back": back})) == "/saved"


async def test_a_topic_can_be_added_edited_removed_and_brought_back(db):
    assert location(await post("/topics", TOPIC)) == "/f/gardens"
    assert "Build it now" in (await get("/f/gardens", SIGNED_IN))[2]
    await post("/topics/gardens", {**TOPIC, "name": "Kitchen gardens"})
    assert "Kitchen gardens" in (await get("/f/gardens", SIGNED_IN))[2]
    await post("/topics/gardens/remove")
    assert (await get("/f/gardens", SIGNED_IN))[0] == 404
    await post("/topics/gardens/restore")
    assert (await get("/f/gardens", SIGNED_IN))[0] == 200


async def test_a_mistake_keeps_what_was_typed(db):
    status, _, body = await post("/topics", {**TOPIC, "rss": "", "focus": "<b>soil"})
    assert status == 422 and "Add at least one feed" in body and "&lt;b&gt;soil" in body
    assert (await post("/topics", {**TOPIC, "name": "philosophy"}))[0] == 422
    assert (await post("/topics/nope", TOPIC))[0] == 404
    assert (await post("/topics", {**TOPIC, "focus": "x" * 40_000}))[0] == 413


async def test_the_site_still_opens_with_every_topic_removed(db):
    await get("/", SIGNED_IN)  # copies in the starting topics
    for f in FEEDS:
        await post(f"/topics/{f.id}/remove")
    assert "No topics" in (await get("/", SIGNED_IN))[2]


class Workflow:
    def __init__(self, broken=False):
        self.runs, self.broken = {}, broken

    async def create(self, id=None, params=None):
        if self.broken or id in self.runs:
            raise RuntimeError("could not create")
        self.runs[id] = json.loads(params)


async def test_building_now_starts_one_run_at_a_time(db):
    wf, store = Workflow(), EditionStore(db, OWNER)
    for _ in range(2):
        assert location(await post("/topics/philosophy/build", EDITION_WORKFLOW=wf)) == "/f/philosophy"
    run_id, = wf.runs
    assert wf.runs[run_id] == {"feeds": ["philosophy"]}
    assert "being built" in (await get("/f/philosophy", SIGNED_IN))[2]
    await store.save_run(f"{run_id}:philosophy", "philosophy", "2026-12-23", "empty", {}, {})
    assert "found nothing to show" in (await get("/f/philosophy", SIGNED_IN))[2]
    await post("/topics/philosophy/build", EDITION_WORKFLOW=wf)  # after fixing a source, say
    assert len(wf.runs) == 2 and "being built" in (await get("/f/philosophy", SIGNED_IN))[2]


async def test_a_build_that_could_not_start_can_be_tried_again(db):
    with pytest.raises(RuntimeError):
        await post("/topics/philosophy/build", EDITION_WORKFLOW=Workflow(broken=True))
    assert "Build it now" in (await get("/f/philosophy", SIGNED_IN))[2]


async def test_a_build_that_breaks_says_so(db, monkeypatch):
    async def broken(*a, **k):
        raise RuntimeError("no luck")

    monkeypatch.setattr(entry, "gather", broken)
    monkeypatch.setattr(entry, "shortlist", broken)
    wf = Workflow()
    await post("/topics/philosophy/build", EDITION_WORKFLOW=wf)
    (run_id, payload), = wf.runs.items()
    env = types.SimpleNamespace(DB=None)
    event = {"payload": payload, "timestamp": datetime(2026, 12, 23, 11, tzinfo=timezone.utc), "instanceId": run_id}
    assert (await entry.EditionWorkflow(None, env).run(event, Step()))[0]["state"] == "failed"
    body = (await get("/f/philosophy", SIGNED_IN))[2]
    assert "something went wrong" in body and "Build it now" in body


async def test_bringing_back_a_topic_whose_name_was_reused(db):
    await post("/topics", TOPIC)
    await post("/topics/gardens/remove")
    assert location(await post("/topics", TOPIC)) == "/f/gardens-2"
    assert (await post("/topics/gardens/restore"))[0] == 409
    await post("/topics/gardens-2", {**TOPIC, "name": "Other gardens"})
    assert location(await post("/topics/gardens/restore")) == "/topics"


async def test_two_new_topics_wanting_the_same_address(db, monkeypatch):
    add, other = EditionStore.add_topic, {"done": False}

    async def beaten(self, topic):  # the other form gets in between reading the topics and adding one
        if not other["done"]:
            other["done"] = True
            await add(self, topic.model_copy(update={"name": "Gardens!"}))
        return await add(self, topic)

    monkeypatch.setattr(EditionStore, "add_topic", beaten)
    assert location(await post("/topics", TOPIC)) == "/f/gardens-2"


async def test_the_daily_run_covers_the_topics_on_the_site(db, monkeypatch):
    async def down(self, *a, **k):
        raise ConnectionError("offline")

    monkeypatch.setattr(entry.WorkersFetcher, "request", down)
    await post("/topics", TOPIC)
    await post("/topics/philosophy/remove")
    wf = Workflow()
    wf.create = lambda params: Workflow.create(wf, "daily", params)
    env = types.SimpleNamespace(DB=None, EDITION_WORKFLOW=wf)
    await entry.Default(None, env).scheduled(None, env, None)
    event = {"payload": wf.runs["daily"], "timestamp": datetime(2026, 12, 23, 11, tzinfo=timezone.utc), "instanceId": "run"}
    results = await entry.EditionWorkflow(None, env).run(event, Step())
    assert [r["feed"] for r in results] == ["ai-agents", "protocols", "gardens"]


# --- suggested feeds ---

LEAD = {"site": "new.example", "state": "pending", "feed_url": "https://new.example/feed", "title": "<i>New</i>", "recent": ["One"], "reason": "fits", "score": 0.9}


async def test_a_suggested_feed_joins_the_topic_only_when_added(db):
    store = EditionStore(db, OWNER)
    await store.topics()
    await store.save_suggestions("philosophy", [LEAD])
    body = (await get("/suggested", SIGNED_IN))[2]
    assert "&lt;i&gt;New&lt;/i&gt;" in body and "/suggested/add" in body
    form = {"topic": "philosophy", "site": "new.example"}
    feeds = lambda topics: [u for t in topics if t.id == "philosophy" for u in t.listed("rss")]
    assert LEAD["feed_url"] not in feeds(await store.topics())
    for _ in range(2):  # pressed twice
        assert location(await post("/suggested/add", form)) == "/suggested"
    assert feeds(await store.topics()).count(LEAD["feed_url"]) == 1
    assert '<p id="nothing" tabindex="-1">Nothing to review' in (await get("/suggested", SIGNED_IN))[2]


async def test_dismissing_and_bringing_back(db):
    store = EditionStore(db, OWNER)
    await store.topics()
    await store.save_suggestions("philosophy", [LEAD])
    form = {"topic": "philosophy", "site": "new.example"}
    await post("/suggested/dismiss", form)
    body = (await get("/suggested", SIGNED_IN))[2]
    assert '<p id="nothing" tabindex="-1">Nothing to review' in body and "Bring back" in body
    await store.save_suggestions("philosophy", [LEAD])  # found again by a later run
    assert await store.suggestions() == []
    await post("/suggested/restore", form)
    assert "/suggested/add" in (await get("/suggested", SIGNED_IN))[2]


async def test_adding_what_was_never_suggested_changes_nothing(db):
    store = EditionStore(db, OWNER)
    await store.save_suggestions("philosophy", [{"site": "none.example", "state": "none"}])
    before = await store.topics()
    for site in ("other.example", "none.example"):
        await post("/suggested/add", {"topic": "philosophy", "site": site, "feed_url": "https://evil.example/feed"})
        await post("/suggested/restore", {"topic": "philosophy", "site": site})
    assert await store.topics() == before and await store.suggestions() == []
    assert (await post("/suggested/add", {"topic": "nope", "site": "x"}))[0] == 404


async def test_a_full_topic_says_so_and_keeps_the_suggestion(db):
    store = EditionStore(db, OWNER)
    topic = (await store.topics())[1]
    await store.update_topic(type(topic).model_validate({**topic.model_dump(), "sources": [{"type": "rss", "value": f"https://f{n}.example/feed"} for n in range(40)]}))
    await store.save_suggestions("philosophy", [LEAD])
    status, _, body = await post("/suggested/add", {"topic": "philosophy", "site": "new.example"})
    assert status == 409 and "take another feed" in body and len(await store.suggestions()) == 1


async def test_a_run_suggests_feeds_and_records_what_that_cost(db, monkeypatch):
    async def found(*a):
        return [LEAD]

    async def judged(store, feed, found, llm):
        if feed.id == "ai-agents":
            raise RuntimeError("model down")  # must not stop the other topics
        return {"suggested": 1, "usage": {"prompt_tokens": 7}, "note": None}

    async def down(self, *a, **k):
        raise ConnectionError("offline")

    monkeypatch.setattr(entry.WorkersFetcher, "request", down)
    monkeypatch.setattr(entry, "find_feeds", found)
    monkeypatch.setattr(entry, "judge_feeds", judged)
    env = types.SimpleNamespace(DB=None, OPENROUTER_API_KEY="k", OPENROUTER_MODEL="m", DAILY_TOKEN_BUDGET="1000")
    event = {"payload": "{}", "timestamp": datetime(2026, 12, 23, 11, tzinfo=timezone.utc), "instanceId": "run"}
    step = Step()
    await entry.EditionWorkflow(None, env).run(event, step)
    assert step.names.index("protocols: publish") < step.names.index("ai-agents: look for new feeds")
    rows = await db.all("SELECT feed_id, prompt_tokens FROM edition_runs WHERE state = 'suggestions' ORDER BY feed_id")
    assert [(r["feed_id"], r["prompt_tokens"]) for r in rows] == [("philosophy:suggestions", 7), ("protocols:suggestions", 7)]
    assert (await EditionStore(db, OWNER).last_run("philosophy"))["state"] == "failed"


async def test_adding_keeps_edits_made_since_and_switches_feeds_on(db):
    store = EditionStore(db, OWNER)
    topic = (await store.topics())[1]
    await store.save_suggestions("philosophy", [LEAD])
    await store.update_topic(topic.model_copy(update={"sources": [s for s in topic.sources if s.type == "bluesky"], "name": "Thought"}))
    await post("/suggested/add", {"topic": "philosophy", "site": "new.example"})
    now = (await store.topics())[1]
    assert (now.name, now.listed("rss"), now.listed("bluesky")) == ("Thought", [LEAD["feed_url"]], topic.listed("bluesky"))


@pytest.mark.parametrize("meanwhile,added", [("topic", True), ("dismissed", False)])
async def test_adding_while_something_else_changes(db, monkeypatch, meanwhile, added):
    store = EditionStore(db, OWNER)
    topic = (await store.topics())[1]
    await store.save_suggestions("philosophy", [LEAD])
    batch, calls = db.batch, []

    async def raced(statements):
        calls.append(1)
        if len(calls) == 1:  # between reading the topic and writing it
            if meanwhile == "dismissed":
                await store.decide_suggestion("philosophy", "new.example", "dismissed")
            await store.update_topic(topic.model_copy(update={"name": "Thought"}))
        return await batch(statements)

    monkeypatch.setattr(db, "batch", raced)
    assert await store.add_suggestion("philosophy", "new.example")
    now = (await store.topics())[1]
    assert now.name == "Thought" and (LEAD["feed_url"] in now.listed("rss")) == added
    assert [s["site"] for s in await store.suggestions("dismissed")] == ([] if added else ["new.example"])


# --- topics as files ---

def upload(data: bytes, name: str = "file"):
    return httpx.Request("POST", HOME, files={name: ("topic.json", data)})


@pytest.mark.parametrize("ending", ["topic.json", "feeds.opml"])
async def test_a_topic_can_be_downloaded_and_opened_as_a_new_one(db, ending):
    status, headers, text = await get(f"/topics/philosophy/{ending}", SIGNED_IN)
    assert status == 200 and headers[b"content-disposition"].startswith(b'attachment; filename="philosophy.') and headers[b"cache-control"] == b"private, no-store"
    before = await EditionStore(db, OWNER).topics()
    status, _, body = await post("/topics/new/file", upload(text.encode()))
    assert status == 200 and 'action="/topics"' in body and before[1].listed("rss")[0] in body
    assert await EditionStore(db, OWNER).topics() == before  # nothing is added until the form is sent
    assert (await get(f"/topics/nope/{ending}", SIGNED_IN))[0] == 404


async def test_text_from_a_file_is_escaped(db):
    raw = {"id": "x", "name": "<script>x</script>", "intention": "</textarea><b>", "sources": [{"type": "rss", "value": "https://g.example/feed"}]}
    body = (await post("/topics/new/file", upload(json.dumps(raw).encode())))[2]
    assert "<script>x" not in body and "</textarea><b>" not in body and "&lt;script&gt;" in body


async def test_files_that_cannot_be_opened(db):
    for sent in (upload(b""), upload(b"hello"), upload(b"{}", name="other"), {"file": "x"}):
        status, _, body = await post("/topics/new/file", sent)
        assert status == 422 and 'role="alert"' in body and 'type="file"' in body
    assert (await post("/topics/new/file", upload(b"x" * 300_000)))[0] == 413
    long = "".join(f'<outline xmlUrl="https://f{n}.example/{"x" * 900}"/>' for n in range(40))
    status, _, body = await post("/topics/new/file", upload(f"<opml><body>{long}</body></opml>".encode()))
    assert status == 422 and "too much text" in body  # or the form it fills could not be sent


@pytest.mark.parametrize("media_type", ["application/json", "message/rfc822", "application/octet-stream"])
async def test_an_uploaded_file_is_read_byte_for_byte(monkeypatch, db, media_type):
    seen, data = [], b"\xff{\r\n\r\n--x\n\r\n"
    monkeypatch.setattr(entry, "read_file", lambda d: seen.append(d) or ({"name": "x"}, ""))
    await post("/topics/new/file", httpx.Request("POST", HOME, files={"file": ('a"; name="b.json', data, media_type)}))
    assert seen == [data]


# --- editions as RSS ---

async def test_a_feed_is_only_at_its_current_secret_address(db):
    store = EditionStore(db, OWNER)
    await store.topics()
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="On habit", source_url="https://x.example/feed")])
    await store.publish("e", "philosophy", "2026-12-23", "llm", [{"id": "1", "score": 1, "exploratory": 0, "reason": "SECRET"}], {})
    assert "Turn the feed on" in (await get("/topics/philosophy/edit", SIGNED_IN))[2]
    seen = []
    for _ in range(2):
        assert location(await post("/topics/philosophy/feed/on")) == "/topics/philosophy/edit#feed-url"
        seen.append("/feeds/" + await store.feed_token("philosophy"))
        assert f"https://reader.example{seen[-1]}" in (await get("/topics/philosophy/edit", SIGNED_IN))[2]
        status, headers, body = await get(seen[-1])  # not signed in
        assert status == 200 and "On habit" in body and "SECRET" not in body and headers[b"x-robots-tag"] == b"noindex"
    assert seen[0] != seen[1] and (await get(seen[0]))[0] == 404
    await post("/topics/philosophy/remove")
    assert (await get(seen[1]))[0] == 404
    await post("/topics/philosophy/restore")
    assert (await get(seen[1]))[0] == 404  # bringing a topic back doesn't open its feed again
    await post("/topics/philosophy/feed/on")
    seen.append("/feeds/" + await store.feed_token("philosophy"))
    await post("/topics/philosophy/feed/off")
    assert (await get(seen[2]))[0] == 404
    for path in (seen[1], "/feeds/", "/feeds/philosophy", "/feeds/None"):
        assert (await get(path))[0] == 404


# --- moving to another address ---

@pytest.mark.parametrize("path", ["/", "/f/philosophy?day=2026-12-23&x=a%20b", "/privacy", "/nowhere", "//evil.example/", "/f/a%252Fb"])
async def test_the_old_address_sends_people_to_the_new_one(db, path):
    for access in (None, SIGNED_IN):
        status, headers, _ = await get(path, access, SITE_HOST="new.example")
        assert (status, headers[b"location"].decode(), headers[b"cache-control"]) == (302, f"https://new.example{path}", b"no-store")
    assert b"location" not in (await get("/", SIGNED_IN, SITE_HOST="Reader.example"))[1]  # already there


async def test_the_old_address_still_serves_feeds_agents_and_open_pages(db):
    store = EditionStore(db, OWNER)
    await store.topics()
    await store.set_feed_token("philosophy", "a" * 32)
    status, _, body = await get("/feeds/" + "a" * 32, SITE_HOST="new.example")
    assert status == 200 and "https://new.example/f/philosophy" in body
    env = types.SimpleNamespace(DB=None, ACCESS_AUD="app-1", SITE_HOST="new.example")
    old = entry.Default(types.SimpleNamespace(access=SIGNED_IN), env)
    assert (await old.fetch(("/mcp", {}, None)))[0] == 415  # the agent's request arrived, and only its form was wrong
    status, headers, body = await old.fetch(("/topics/philosophy/remove", {}, "https://reader.example"))  # from a page that was open
    assert status == 200 and b"location" not in headers and 'href="https://new.example/topics' in body  # Chrome blocks a redirect here
    assert "philosophy" not in [t.id for t in await store.topics()]
    assert (await old.fetch(("/topics/philosophy/restore", {}, "https://new.example")))[0] == 403
    assert (await get("/health", SITE_HOST="new.example"))[0] == 200


# --- a topic from a sentence ---

LLM_ENV = {"OPENROUTER_API_KEY": "k", "OPENROUTER_MODEL": "m", "DAILY_TOKEN_BUDGET": "1000"}
SENTENCE = "I want to grow <food> at home"


def model_says(monkeypatch, answer=None, feeds=(), **draft):
    """Have the model answer with ``draft``, or fail with ``answer``, and find ``feeds`` or fail to."""
    async def draft_topic(sentence, llm):
        if answer:
            raise answer
        return {"intention": sentence, "focus": "", "deprioritize": "", **draft}, {"sites": ["soil.example"], "web_searches": ["gardening blog"], "hashtags": ["soil"], "communities": ["gardening"], "channels": ["@soil"]}

    searched = []

    async def search_sites(searches, search):
        searched.extend(searches)
        return ["found.example", "https://www.youtube.com/@found"] if searches else []

    async def communities(names, fetcher):
        return [{"network": "Lemmy", "url": n} for n in names]

    async def starting_feeds(topic, sites, fetcher, llm, social):
        assert [s["network"] for s in social] == ["Mastodon", "Lemmy"] + ["YouTube"] * (2 if searched else 1)
        assert topic.intention and sites == (["found.example", "https://www.youtube.com/@found"] if searched else []) + ["soil.example"]
        if isinstance(feeds, Exception):
            raise feeds
        return list(feeds)

    monkeypatch.setattr(entry, "D1TokenBudget", lambda db, budget: budget)
    monkeypatch.setattr(entry, "draft_topic", draft_topic)
    monkeypatch.setattr(entry, "starting_feeds", starting_feeds)
    monkeypatch.setattr(entry, "search_sites", search_sites)
    monkeypatch.setattr(entry, "communities", communities)
    return searched


async def test_a_sentence_becomes_a_draft_that_is_saved_only_when_sent(db, monkeypatch):
    model_says(monkeypatch, name="Gardens", focus="soil", bluesky_queries="vegetable garden")
    before = await EditionStore(db, OWNER).topics()
    status, _, body = await post("/topics/new/draft", {"sentence": f"  {SENTENCE}\r\n"}, **LLM_ENV)
    assert status == 200 and "This is a draft" in body and 'action="/topics"' in body
    assert 'value="Gardens"' in body and "\nI want to grow &lt;food&gt; at home</textarea>" in body and "vegetable garden" in body
    assert await EditionStore(db, OWNER).topics() == before
    assert location(await post("/topics", {"name": "Gardens", "intention": SENTENCE, "bluesky_queries": "vegetable garden"})) == "/f/gardens"


async def test_a_draft_lists_the_feeds_it_starts_with(db, monkeypatch):
    feed = {"home": "https://www.soil.example/", "feed_url": "https://soil.example/feed", "title": "Soil <News>", "recent": ["On <worms>"], "latest_at": "2026-12-20T00:00:00+00:00"}
    searched = model_says(monkeypatch, name="Gardens", feeds=[feed])
    _, _, body = await post("/topics/new/draft", {"sentence": SENTENCE}, **LLM_ENV)
    assert searched == []  # no key for web search
    await post("/topics/new/draft", {"sentence": SENTENCE}, **LLM_ENV, TAVILY_API_KEY="k")
    assert searched == ["gardening blog"]
    assert 'href="https://www.soil.example/"' in body and "Soil &lt;News&gt;</a>" in body and "On &lt;worms&gt;" in body and "\nhttps://soil.example/feed</textarea>" in body
    assert "only Bluesky" not in body


async def test_a_draft_that_takes_too_long_opens_without_feeds(db, monkeypatch):
    model_says(monkeypatch, name="Gardens", focus="soil")

    async def endless(*a):
        await asyncio.sleep(30)

    monkeypatch.setattr(entry, "starting_feeds", endless)
    monkeypatch.setattr(entry, "DRAFT_SECONDS", 0.1)
    status, _, body = await post("/topics/new/draft", {"sentence": SENTENCE}, **LLM_ENV)
    assert status == 200 and 'value="Gardens"' in body and "only Bluesky" in body


@pytest.mark.parametrize("feeds", [(), RuntimeError("secret detail")])
async def test_a_draft_without_feeds_says_so(db, monkeypatch, capsys, feeds):
    model_says(monkeypatch, name="Gardens", focus="soil", feeds=feeds)
    status, _, body = await post("/topics/new/draft", {"sentence": SENTENCE}, **LLM_ENV)
    assert status == 200 and "only Bluesky" in body and 'value="Gardens"' in body and "Feeds in this draft" not in body
    assert "secret" not in capsys.readouterr().out


async def test_without_a_draft_the_sentence_is_kept(db, monkeypatch):
    model_says(monkeypatch, NoAnswer("secret detail"))
    for env in (LLM_ENV, {}):  # model down, no key
        status, _, body = await post("/topics/new/draft", {"sentence": SENTENCE}, **env)
        assert status == 200 and "couldn’t draft" in body and "grow &lt;food&gt; at home" in body and "secret" not in body


@pytest.mark.parametrize("sentence", ["", " a ", "x" * 501])
async def test_a_sentence_of_the_wrong_length_never_reaches_the_model(db, monkeypatch, sentence):
    model_says(monkeypatch, AssertionError("asked"))
    status, _, body = await post("/topics/new/draft", {"sentence": sentence}, **LLM_ENV)
    assert status == 422 and "between 3 and 500" in body


# --- people ---

PHILOSOPHY = next(f for f in FEEDS if f.id == "philosophy")


def person(key="did:plc:ada", **kw):
    return {"person_key": key, "state": "pending", "name": "Ada <b>", "posts": ["1"], "score": 0.8, "reason": "Essays on habit", **kw}


async def with_person(db, **kw):
    store = EditionStore(db, OWNER)
    await store.topics()
    await store.save_posts([Item(provider="bluesky", external_id="1", canonical_url="https://bsky.app/profile/ada.example/post/1", content="On habit", author=Person(provider="bluesky", external_id="did:plc:ada"))])
    await store.save_people(PHILOSOPHY, [person(**kw)])
    return store


async def test_a_person_can_be_saved_dismissed_and_brought_back(db):
    store = await with_person(db)
    form = {"topic": "philosophy", "person": "did:plc:ada"}
    body = (await get("/people", SIGNED_IN))[2]
    assert "Ada &lt;b&gt;" in body and "On habit" in body and "Essays on habit" in body
    assert location(await post("/people/save", form)) == "/people"
    body = (await get("/people", SIGNED_IN))[2]
    assert "Saved people" in body and '<p id="nothing" tabindex="-1">Nobody to review' in body and 'action="/people/unsave"' in body
    await post("/people/dismiss", form)
    await store.save_people(PHILOSOPHY, [person()])  # found again by a later run
    assert await store.people() == []
    await post("/people/restore", form)
    assert len(await store.people()) == 1
    assert (await post("/people/pending", form))[0] == 404


async def test_a_feeds_writer_is_not_given_its_site_as_their_own(db):
    store = EditionStore(db, OWNER)
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://a.example/1", title="On habit", author=Person(provider="rss", external_id="https://a.example", display_name="The Blog"), byline="Guest")])
    await store.save_people(PHILOSOPHY, [person("https://a.example#Guest", name="Guest")])
    body = (await get("/people", SIGNED_IN))[2]
    assert "<h3>Guest</h3>" in body and "Posts signed “Guest” in this feed" in body and "Their posts" not in body and "already gets: <a" in body and "On habit" in body


async def test_a_run_suggests_people_and_records_what_that_cost(db, monkeypatch):
    async def found(store, feed, bluesky):
        if feed.id == "ai-agents":
            raise ConnectionError("offline")
        return [person()] if feed.id == "philosophy" else []

    async def judged(store, feed, people, llm, bluesky):
        return {"suggested": 1, "usage": {"prompt_tokens": 7}, "note": None}

    async def nothing(*a):
        return []

    async def down(self, *a, **k):
        raise ConnectionError("offline")

    monkeypatch.setattr(entry, "find_feeds", nothing)
    monkeypatch.setattr(entry, "find_people", found)
    monkeypatch.setattr(entry, "judge_people", judged)
    monkeypatch.setattr(entry.WorkersFetcher, "request", down)
    env = types.SimpleNamespace(DB=None, OPENROUTER_API_KEY="k", OPENROUTER_MODEL="m", DAILY_TOKEN_BUDGET="1000")
    event = {"payload": "{}", "timestamp": datetime(2026, 12, 23, 11, tzinfo=timezone.utc), "instanceId": "run"}
    await entry.EditionWorkflow(None, env).run(event, Step())
    rows = await db.all("SELECT feed_id, prompt_tokens FROM edition_runs WHERE state = 'people'")
    assert [(r["feed_id"], r["prompt_tokens"]) for r in rows] == [("philosophy:people", 7)]


# --- changing a topic with a comment ---

async def comment_on(monkeypatch, changes, comment="Too much <b>self-help", **form):
    """Send a comment that the model answers with ``changes``. Returns the response and what the model was given."""
    seen = {}

    async def propose_changes(topic, comment, posts, llm):
        seen.update(topic=topic.id, comment=comment, posts=[p["id"] for p in posts])
        if isinstance(changes, Exception):
            raise changes
        return changes

    monkeypatch.setattr(entry, "D1TokenBudget", lambda db, budget: budget)
    monkeypatch.setattr(entry, "propose_changes", propose_changes)
    return await post("/topics/philosophy/feedback", {"comment": comment, **form}, **LLM_ENV), seen


async def test_a_comment_changes_the_topic_only_once_accepted_and_can_be_undone(db, monkeypatch):
    store = EditionStore(db, OWNER)
    await store.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="On habit")])
    await store.publish("e", "philosophy", "2026-12-23", "llm", [{"id": "1", "score": 1, "exploratory": 0, "reason": "why"}], {})
    assert 'action="/topics/philosophy/feedback"' in (await get("/f/philosophy", SIGNED_IN))[2]
    before = await store.topics()
    sent, seen = await comment_on(monkeypatch, [Change("deprioritize", "", "life advice", "You <i>said so")], day="2026-12-23")
    assert location(sent) == "/topics/philosophy/changes" and seen == {"topic": "philosophy", "comment": "Too much <b>self-help", "posts": ["1"]}
    body = (await get("/topics/philosophy/changes", SIGNED_IN))[2]
    assert 'value="life advice"' in body and "&lt;b&gt;self-help" in body and "You &lt;i&gt;said so" in body and '<section id="history" hidden>' in body
    assert await store.topics() == before

    change, = await store.changes("philosophy")
    base = f"/topics/philosophy/changes/{change['id']}"
    assert location(await post(f"/topics/protocols/changes/{change['id']}/accept", {"new": "x"})) and await store.topics() == before
    assert location(await post(f"{base}/accept", {"new": "productivity tips"})) == "/topics/philosophy/changes"  # edited first
    assert (await store.topics())[1].deprioritize == before[1].deprioritize + ["productivity tips"]
    assert "productivity tips" in (await get("/topics/philosophy/changes", SIGNED_IN))[2]
    await post(f"{base}/accept", {"new": "again"})  # an old page
    await post(f"{base}/undo")
    await post(f"{base}/undo")
    assert await store.topics() == before and "Undone" in (await get("/topics/philosophy/changes", SIGNED_IN))[2]


async def test_a_dismissed_change_stays_out(db, monkeypatch):
    store = EditionStore(db, OWNER)
    before = await store.topics()
    await comment_on(monkeypatch, [Change("focus", "", "logic", "w")])
    change, = await store.changes("philosophy")
    for step in ("dismiss", "accept", "undo"):
        await post(f"/topics/philosophy/changes/{change['id']}/{step}", {"new": "logic"})
    assert await store.topics() == before and (await store.changes("philosophy"))[0]["state"] == "dismissed"


async def test_a_change_that_no_longer_fits_says_why_and_waits(db, monkeypatch):
    store = EditionStore(db, OWNER)
    await comment_on(monkeypatch, [Change("focus", "", "logic", "w")])
    change, = await store.changes("philosophy")
    for new, why in (("x" * 101, "too long"), ("", "Write what to put"), ("Original arguments", "already has")):
        status, _, body = await post(f"/topics/philosophy/changes/{change['id']}/accept", {"new": new})
        assert status == 409 and why in body
    assert (await store.changes("philosophy"))[0]["state"] == "pending"


@pytest.mark.parametrize("answer,says", [(NoAnswer("secret detail"), "couldn’t answer"), ([], "No change to suggest")])
async def test_a_comment_without_a_suggestion_is_kept_in_the_box(db, monkeypatch, answer, says):
    (status, _, body), _ = await comment_on(monkeypatch, answer, day="nonsense")
    assert status == 200 and says in body and "Too much &lt;b&gt;self-help</textarea>" in body and "secret" not in body
    assert await EditionStore(db, OWNER).changes("philosophy") == []


async def test_comments_need_a_topic_and_some_words(db, monkeypatch):
    assert (await comment_on(monkeypatch, AssertionError("asked"), comment="  "))[0][0] == 422
    assert (await post("/topics/nope/feedback", {"comment": "hello"}))[0] == 404
    assert (await get("/topics/nope/changes", SIGNED_IN))[0] == 404


# --- profile ---


async def test_the_profile_can_be_written_changed_and_emptied(db):
    assert location(await post("/profile", {"knows": "Web apps", "other": "I <b>teach</b>"})) == "/profile?saved"
    body = (await get("/profile?saved", SIGNED_IN))[2]
    assert "Web apps" in body and "I &lt;b&gt;teach" in body and "<b>Saved.</b>" in body
    await post("/profile", {"knows": "Compilers"})
    body = (await get("/profile", SIGNED_IN))[2]
    assert "Compilers" in body and "teach" not in body and "<b>Saved.</b>" not in body
    await post("/profile", {"knows": " \r\n "})
    assert await db.all("SELECT * FROM profile") == []


async def test_a_profile_that_is_too_long_keeps_what_was_typed(db):
    status, _, body = await post("/profile", {"knows": "Web apps", "other": "x" * 501})
    assert status == 422 and "at most 500 characters. This has 501." in body and "Web apps" in body and "x" * 501 in body
    assert await db.all("SELECT * FROM profile") == []


async def test_a_run_uses_the_profile_and_leaves_no_copy_of_it(db, monkeypatch):
    seen = []

    def spy(name, result):
        async def fake(store, feed, *a):
            seen.append((name, feed.about_reader))
            return result
        monkeypatch.setattr(entry, name, fake)

    async def down(self, *a, **k):
        raise ConnectionError("offline")

    class Recording(Step):
        def do(self, name, config=None):
            def wrap(fn):
                async def recorded():
                    kept.append(json.dumps(await fn()))
                    return json.loads(kept[-1])
                return super(Recording, self).do(name, config)(recorded)
            return wrap

    kept = []
    monkeypatch.setattr(entry.WorkersFetcher, "request", down)
    spy("shortlist", ["1"])
    spy("rank_batch", {"ranked": 1, "usage": {}, "note": None})
    spy("publish_edition", {"feed": "f", "state": "empty"})
    spy("find_feeds", [LEAD])
    spy("judge_feeds", {"suggested": 0, "usage": {}, "note": None})
    spy("find_people", [person()])
    spy("judge_people", {"suggested": 0, "usage": {}, "note": None})
    await post("/profile", {"knows": "Web apps"})
    event = {"payload": "{}", "timestamp": datetime(2026, 12, 23, 11, tzinfo=timezone.utc), "instanceId": "run"}
    env = types.SimpleNamespace(DB=None, OPENROUTER_API_KEY="k", OPENROUTER_MODEL="m", DAILY_TOKEN_BUDGET="1000")
    await entry.EditionWorkflow(None, env).run(event, Recording())
    assert len(seen) == 7 * len(FEEDS) and {about for _, about in seen} == {"What you know well: Web apps"}
    assert kept and "Web apps" not in "".join(kept)  # step results outlive the profile in Workflow history
    assert not any("Web apps" in r["spec"] for r in await db.all("SELECT spec FROM topics"))


# --- dismissing in place ---

@pytest.mark.parametrize("path,scripts", [("/suggested", 2), ("/people", 2), ("/topics/philosophy/changes", 2), ("/topics/new", 1), ("/f/philosophy", 1)])
async def test_only_our_own_scripts_can_run(db, path, scripts):
    _, headers, body = await get(path, SIGNED_IN)
    digests = {f"'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in re.findall(r"<script>(.*?)</script>", body, re.S)}
    policy = {name: set(rest) for name, *rest in (part.split() for part in headers[b"content-security-policy"].decode().split(";"))}
    assert len(digests) == scripts == body.count("<script") and policy["script-src"] == digests
    assert policy["default-src"] == {"'none'"} and policy["form-action"] == {"'self'"} and ("connect-src" in policy) == (scripts == 2)


async def test_the_script_gets_a_plain_answer_and_the_same_checks(db):
    store = await with_person(db)
    await store.save_suggestions("philosophy", [LEAD])
    transport = httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": types.SimpleNamespace(DB=None, ACCESS_AUD="app-1")}, r, send, aud="app-1"))
    async with httpx.AsyncClient(transport=transport, base_url=HOME) as client:
        for path, key, value in (("/suggested/dismiss", "site", "new.example"), ("/people/dismiss", "person", "did:plc:ada")):
            form = {"topic": "philosophy", key: value}
            assert (await client.post(path, data=form, headers={"X-In-Place": "1"})).status_code == 403  # no Origin
            r = await client.post(path, data=form, headers={"X-In-Place": "1", "Origin": HOME})
            assert (r.status_code, r.text) == (200, "{}")
            gone = await client.post(path, data={**form, key: "someone-else"}, headers={"X-In-Place": "1", "Origin": HOME})
            assert gone.status_code == 409  # no longer suggested, so nothing was saved
    assert await store.suggestions() == [] and await store.people() == []


async def in_place(path, form):
    transport = httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": types.SimpleNamespace(DB=None, ACCESS_AUD="app-1")}, r, send, aud="app-1"))
    async with httpx.AsyncClient(transport=transport, base_url=HOME) as client:
        r = await client.post(path, data=form, headers={"X-In-Place": "1", "Origin": HOME})
    return r.status_code, r.text


async def test_the_script_hears_whether_something_was_accepted(db):
    store = await with_person(db)
    await store.save_suggestions("philosophy", [LEAD])
    await store.propose("philosophy", "less self-help", [Change("deprioritize", "", "productivity", "You said so."), Change("focus", "", "logic", "Fits.")])
    add, change = {"topic": "philosophy", "site": "new.example"}, {c["new"]: f"/topics/philosophy/changes/{c['id']}" for c in await store.changes("philosophy")}
    assert await in_place("/suggested/add", add) == (200, "{}") and await in_place("/suggested/add", add) == (409, "/suggested")
    assert await in_place("/people/save", {"topic": "philosophy", "person": "did:plc:ada"}) == (200, "{}") and len(await store.people("saved")) == 1
    today = f"{(now := datetime.now(timezone.utc)).day} {now:%B %Y}"
    status, why = await in_place(change["logic"] + "/accept", {"new": " "})
    assert status == 422 and "Write what to put there" in why
    assert await in_place(change["logic"] + "/accept", {"new": " modal  logic"}) == (200, said := json.dumps({"new-text": "modal logic", "day": today}, separators=(",", ":")))
    assert await in_place(change["logic"] + "/accept", {"new": "other words"}) == (200, said)  # from another tab: what was saved
    assert "modal logic" in next(t for t in await store.topics() if t.id == "philosophy").focus
    assert await in_place(change["logic"] + "/dismiss", {}) == (409, "/topics/philosophy/changes")  # decided already
    assert await in_place(change["productivity"] + "/dismiss", {}) == (200, said.replace("modal logic", "productivity"))
    assert await in_place(change["productivity"] + "/accept", {"new": "x"}) == (409, "/topics/philosophy/changes")


async def test_a_full_topic_says_so_on_the_card(db, monkeypatch):
    store = await with_person(db)
    await store.save_suggestions("philosophy", [LEAD])
    monkeypatch.setattr(EditionStore, "add_suggestion", _full)
    status, why = await in_place("/suggested/add", {"topic": "philosophy", "site": "new.example"})
    assert status == 422 and "can’t take another feed" in why and len(await store.suggestions()) == 1


async def _full(self, *_):
    return False


async def with_people(db, count):
    store, keys = await with_person(db, state="none"), [f"did:plc:p{n}" for n in range(count)]
    await store.save_posts([Item(provider="bluesky", external_id=k, canonical_url=f"https://bsky.app/{n}", content="On habit", author=Person(provider="bluesky", external_id=k)) for n, k in enumerate(keys)])
    await store.save_people(PHILOSOPHY, [person(k, name=f"Person {n}", posts=[k], score=0.9 - n / 100) for n, k in enumerate(keys)])
    return store


async def test_people_beyond_the_first_six_wait_out_of_sight(db):
    store = await with_people(db, 8)
    body = (await get("/people", SIGNED_IN))[2]
    body = re.sub(r"<template.*?</article></template>|<template.*?</template>", "", body)  # what the script adds later
    assert body.count('<article class="brief">') == 6 and body.count('<article class="brief queued" hidden>') == 2


# --- agents ---

ASK = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


async def ask(aud="app-1", content=None, **headers):
    transport = httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": types.SimpleNamespace(DB=None, ACCESS_AUD="app-1")}, r, send, aud=aud))
    async with httpx.AsyncClient(transport=transport, base_url=HOME) as client:
        return await client.post("/mcp", content=content or json.dumps(ASK), headers={"Content-Type": "application/json", **headers})


async def test_agents_need_the_same_sign_in(db):
    assert (await ask(aud=None)).status_code == (await ask(aud="app-2")).status_code == 403
    r = await ask()
    assert r.status_code == 200 and r.json()["result"]["tools"] and r.headers["cache-control"] == "private, no-store"
    assert (await get("/mcp", SIGNED_IN))[0] == 405  # no stream to listen to


async def test_another_site_cannot_ask_with_the_readers_cookie(db):
    for origin in ("https://evil.example", "null", ""):
        assert (await ask(Origin=origin)).status_code == 403
    assert (await ask(Origin=HOME)).status_code == 200
    for sendable in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", "text/plain; application/json"):
        assert (await ask(**{"Content-Type": sendable})).status_code == 415
    assert (await ask(**{"Content-Type": "application/json; charset=utf-8"})).status_code == 200


async def test_odd_messages_to_the_agent_address_get_an_answer(db):
    assert (await ask(content=json.dumps({**ASK, "id": "\ud800"}))).json()["id"] == "\ud800"
    assert (await ask(content="[" * 30_000)).status_code == 400
    assert (await ask(content=" " * 40_000)).status_code == 413
    r = await ask(content=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
    assert (r.status_code, r.content) == (202, b"")


async def use(name, arguments, **env):
    transport = httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": types.SimpleNamespace(DB=None, ACCESS_AUD="app-1", **env)}, r, send, aud="app-1"))
    async with httpx.AsyncClient(transport=transport, base_url=HOME) as client:
        r = await client.post("/mcp", json={**ASK, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    return r.json()["result"]["content"][0]["text"]


async def test_what_an_agent_changed_is_listed_with_a_way_back(db):
    store = EditionStore(db, OWNER)
    assert "Nothing yet" in (await get("/agents", SIGNED_IN))[2]
    await use("edit_topic", {"topic": "philosophy", "add_looks_for": ["<b>Stoics</b>"]})
    body = (await get("/agents", SIGNED_IN))[2]
    assert "Looks for “&lt;b&gt;Stoics&lt;/b&gt;”" in body and "<b>Stoics" not in body
    change, = re.findall(r'action="(/agents/\w+/undo)"', body)
    assert location(await post(change)) == "/agents"
    assert "<b>Stoics</b>" not in next(t for t in await store.topics() if t.id == "philosophy").focus
    body = (await get("/agents", SIGNED_IN))[2]
    assert "Undone" in body and "/undo" not in body
    again = await post(change)
    assert again[0] == 409 and "undone already" in again[2]


async def test_an_agent_builds_through_the_same_workflow(db):
    wf = Workflow()
    assert "started" in (await use("build_edition", {"topic": "philosophy"}, EDITION_WORKFLOW=wf))
    assert list(wf.runs.values()) == [{"feeds": ["philosophy"]}]
    assert "being built" in (await use("build_edition", {"topic": "philosophy"}, EDITION_WORKFLOW=wf)) and len(wf.runs) == 1


async def test_older_changes_are_a_page_away(db, monkeypatch):
    monkeypatch.setattr(entry, "AGENT_CHANGES", 2)
    for n in range(3):
        await use("edit_topic", {"topic": "philosophy", "add_looks_for": [f"line {n}"]})
    first, second = [(await get(path, SIGNED_IN))[2] for path in ("/agents", "/agents?skip=2")]
    assert 'href="/agents?skip=2"' in first and "“line 0”" not in first
    assert "“line 0”" in second and "Older changes" not in second


async def test_a_form_opened_before_another_edit_asks_first(db):
    form = {**TOPIC, "was": re.search(r'name="was" value="(\w+)"', (await get("/topics/philosophy/edit", SIGNED_IN))[2])[1]}
    await use("edit_topic", {"topic": "philosophy", "add_looks_for": ["Stoics"]})
    status, _, body = await post("/topics/philosophy", form)
    assert status == 409 and "maybe by an agent" in body and "Grow food at home" in body
    assert "Stoics" in next(t for t in await EditionStore(db, OWNER).topics() if t.id == "philosophy").focus
    status, _, body = await post("/topics/philosophy", {**form, "name": ""})  # a mistake doesn't hide it
    assert status == 409 and "maybe by an agent" in body and "Name" in body
    again = {**form, "was": re.search(r'name="was" value="(\w+)"', body)[1]}
    assert location(await post("/topics/philosophy", again)) == "/topics"


async def test_an_edit_made_while_a_form_is_saved_is_not_lost(db, monkeypatch):
    store, save = EditionStore(db, OWNER), EditionStore.update_topic
    theirs = FEEDS[1].model_copy(update={"name": "Theirs"})
    await store.topics()

    async def late(self, topic, was=None):
        monkeypatch.setattr(EditionStore, "update_topic", save)
        await store.update_topic(theirs)
        return await self.update_topic(topic, was)

    monkeypatch.setattr(EditionStore, "update_topic", late)
    status, _, body = await post(f"/topics/{theirs.id}", TOPIC)
    assert status == 409 and "Grow food at home" in body
    assert theirs in await store.topics()
