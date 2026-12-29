"""What an agent hears at the limits of the free plan: what is wrong, and what would help, if paying does."""

import json
import types

import httpx
import pytest

from reader_core.agent_tools import TOOLS, Reader, ToolError
from reader_core.limits import ALLOWED, FREE_TOPICS, OUT_OF_TOKENS, OWNER, any_left, take
from reader_core.localdb import SqliteDatabase
from reader_core.page import HAS_PLAN
from reader_core.store import EditionStore

from .conftest import with_topics
from .test_entry import entry
from .test_limits import topic

OFFER = "for $4 a month or $40 a year: https://reader.example/plan"
PAY = "INSERT INTO plan_code_uses (code, account, used_at) VALUES ('x', 'bob', '2026-12-28')"
BUILDS = ALLOWED["builds"]
GARDENS = {"name": "Gardens", "wants": "Grow food at home", "feeds": ["https://g.example/feed"]}


@pytest.fixture(autouse=True)
def sells():
    was = HAS_PLAN.set(True)
    yield
    HAS_PLAN.reset(was)


@pytest.fixture
def db():
    return with_topics(SqliteDatabase(), *(topic(n) for n in range(FREE_TOPICS)), account="bob")


def agent(db, account="bob"):
    class Workflow:
        async def create(self, id, params):
            await store.forget_build(id.rpartition("-")[0], id)  # done at once

    store, env = EditionStore(db, account), type("Env", (), {"EDITION_WORKFLOW": Workflow()})

    async def call(name, /, **arguments):
        try:
            return await TOOLS[name].run(Reader(store, lambda s, t: entry.start_build(env, s, t), "https://reader.example"), TOOLS[name].takes.model_validate(arguments))
        except ToolError as exc:
            return str(exc)

    return call


def edition(db, ranker, *problems):
    db.conn.execute("INSERT INTO editions (id, feed_id, edition_date, published_at, ranker, notes) VALUES ('e', 't-0', '2026-12-28', '', ?, ?)", (ranker, json.dumps({"ranking_problems": problems})))


async def test_one_topic_too_many(db):
    said = await agent(db)("create_topic", **GARDENS)
    assert f"{FREE_TOPICS} topics at once" in said and said.endswith(OFFER)


@pytest.mark.parametrize("case", ["nothing for sale", "set by hand"])
async def test_paying_is_not_mentioned_where_it_would_not_help(db, case):
    if case == "set by hand":
        db.conn.execute("INSERT INTO account_limits (account, topics) VALUES ('bob', ?)", (FREE_TOPICS,))
    else:
        HAS_PLAN.set(False)
    said = await agent(db)("create_topic", **GARDENS)
    assert "topics at once" in said and "paid plan" not in said


async def test_after_the_last_build_it_does_not_send_people_to_the_site_for_more(db):
    call = agent(db)
    for _ in range(BUILDS.each):
        assert (await call("build_edition", topic="t-0"))["started"]
    said = await call("build_edition", topic="t-0")
    assert "used up" in said and "the site too" in said and "can still" not in said and f"{BUILDS.paid} a day" in said and said.endswith(OFFER)


async def test_the_owner_can_still_build_on_the_site(db):
    with_topics(db, topic("o"))
    call = agent(db, OWNER)
    for _ in range(5):
        assert (await call("build_edition", topic="t-o"))["started"]
    said = await call("build_edition", topic="t-o")
    assert "can still do this on the site" in said and "paid plan" not in said


@pytest.mark.parametrize("what", ["builds", "searches"])
@pytest.mark.parametrize("paid", [False, True])
async def test_whether_any_are_left_is_what_take_would_say(db, what, paid):
    if paid:
        db.conn.execute(PAY)
    for used_by_others in (0, ALLOWED[what].together):
        if used_by_others:
            db.conn.execute("DELETE FROM account_usage")
            db.conn.execute("INSERT INTO account_usage (day, what, account, amount) VALUES (date('now'), ?, 'ann', ?)", (what, used_by_others))
        for _ in range(ALLOWED[what].paid + 1):
            left = await any_left(db, "bob", what)
            assert left == await take(db, "bob", what)


async def test_a_paused_topic_says_so_everywhere(db):
    with_topics(db, topic("late"), account="bob")
    call = agent(db)
    listed = await call("list_topics")
    assert [t["id"] for t in listed["topics"] if t.get("paused")] == ["t-late"] and listed["why_paused"].endswith(OFFER)
    assert (await call("read_topic", topic="t-late"))["paused"].endswith(OFFER) and "paused" not in await call("read_topic", topic="t-0")
    for tool in ("read_edition", "build_edition"):
        said = await call(tool, topic="t-late")
        assert "more topics than their plan has" in said and said.endswith(OFFER)
    db.conn.execute("INSERT INTO editions (id, feed_id, edition_date, published_at, ranker) VALUES ('l', 't-late', '2026-12-28', '', 'llm')")
    assert (await call("read_edition", topic="t-late"))["paused"].endswith(OFFER)


async def test_an_edition_says_when_the_allowance_ran_out(db):
    edition(db, "keyword", f"batch 0: {OUT_OF_TOKENS}")
    call = agent(db)
    latest = await call("read_edition", topic="t-0")
    assert "allowance ran out" in latest["not_all_ranked"] and "matching words only" in latest["not_all_ranked"] and latest["not_all_ranked"].endswith(OFFER)
    assert "paid plan" not in (await call("read_edition", topic="t-0", day="2026-12-28"))["not_all_ranked"]


async def test_other_trouble_with_the_model_is_no_reason_to_pay(db):
    edition(db, "llm", "batch 0 failed: timeout")
    said = (await agent(db)("read_edition", topic="t-0"))["not_all_ranked"]
    assert "wasn’t available" in said and "some new posts" in said and "paid plan" not in said


async def test_someone_who_pays_hears_nothing_about_it(db):
    db.conn.execute(PAY)
    call = agent(db)
    for _ in range(BUILDS.paid):
        assert await take(db, "bob", "builds")
    said = await call("build_edition", topic="t-0")
    assert "used up" in said and "paid plan" not in said


async def test_the_link_goes_to_the_sites_own_address_also_from_the_old_one(db, monkeypatch):
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    monkeypatch.setattr(entry, "account_of", lambda req: "bob")
    monkeypatch.setattr(entry, "sells", lambda env: True)
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_topic", "arguments": GARDENS}}
    env = types.SimpleNamespace(DB=None, ACCESS_AUD="app-1", SITE_HOST="new.example")
    app = httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": env}, r, send, aud="app-1"))
    async with httpx.AsyncClient(transport=app, base_url="https://old.example") as client:
        said = (await client.post("/mcp", json=message)).json()["result"]["content"][0]["text"]
    assert said.endswith("https://new.example/plan")
