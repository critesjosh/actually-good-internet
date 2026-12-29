"""What an account may have and use, and that nobody else can touch what is the owner's."""

import json
import types

import pytest

from reader_core import limits, mcp
from reader_core.agent_log import AgentLog
from reader_core.agent_tools import Reader
from reader_core.feeds import FeedSpec
from reader_core.limits import ALLOWED, FREE_TOPICS, OWNER, AccountTokens, in_turn, take
from reader_core.localdb import SqliteDatabase
from reader_core.store import Deployment, EditionStore

from .conftest import with_topics
from .test_entry import LLM_ENV, SIGNED_IN, entry, get, location, model_says, post

TOKENS, BUILDS, DRAFTS = ALLOWED["tokens"], ALLOWED["builds"], ALLOWED["drafts"]
DAY = "2026-12-28"


def topic(n) -> FeedSpec:
    return FeedSpec(id=f"t-{n}", name=f"Topic {n}", intention="grow food at home", rss=["https://g.example/feed"])


FORM = {"name": "Gardens", "intention": "Grow food at home", "rss": "https://g.example/feed"}


@pytest.fixture
def db(monkeypatch):
    db = SqliteDatabase()
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    monkeypatch.setattr(entry, "account_of", lambda req: "bob")
    return db


@pytest.fixture
async def full(db):
    """Bob, with all the topics he can have, and one he removed."""
    bob = EditionStore(db, "bob")
    assert await bob.add_topic(topic("old"))
    await bob.set_topic_removed("t-old", True)
    for n in range(FREE_TOPICS):
        assert await bob.add_topic(topic(n))
    return bob


async def names(store):
    return [t.name for t in await store.topics()]


# --- topics ---


async def test_no_way_to_have_one_topic_too_many(db, full, monkeypatch):
    before = await names(full)
    model_says(monkeypatch, answer=AssertionError("asked the model"))
    for path in ("/topics/new", "/topics/new/form"):
        status, _, body = await get(path, SIGNED_IN)
        assert status == 409 and f"{FREE_TOPICS} topics at once" in body, path
    for path, form in (("/topics", FORM), ("/topics/t-old/restore", {}), ("/topics/new/draft", {"sentence": "I want to grow food at home"}), ("/topics/new/file", {})):
        assert (await post(path, form, **LLM_ENV))[0] == 409, path
    # Past the pages' own check, as two forms sent at once would be.
    assert not await full.add_topic(topic("x"))
    await full.set_topic_removed("t-old", False)
    assert await AgentLog(db, "bob").make("create_topic", "x", {"topic": None}, {"topic": topic("x").model_dump_json()}, feed_id="t-x") is None
    assert await names(full) == before
    body = (await get("/topics", SIGNED_IN))[2]
    assert f"{FREE_TOPICS} of {FREE_TOPICS} topics" in body and "/restore" not in body and 'href="/topics/new">Add' not in body


async def test_removing_a_topic_makes_room(db, full):
    await post("/topics/t-0/remove")
    assert f"{FREE_TOPICS - 1} of {FREE_TOPICS} topics" in (await get("/topics", SIGNED_IN))[2]
    assert location(await post("/topics/t-old/restore")) == "/topics"
    assert "Topic old" in await names(full) and len(await names(full)) == FREE_TOPICS


async def test_an_agent_is_told_why(db, full):
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_topic", "arguments": {"name": "Gardens", "wants": "Grow food at home", "looks_for": [], "avoids": [], "feeds": ["https://g.example/feed"], "bluesky_searches": []}}}
    _, answer = await mcp.answer(json.dumps(call).encode(), {"accept": "application/json, text/event-stream"}, Reader(full, None))
    assert f"{FREE_TOPICS} topics at once" in json.dumps(answer) and len(await names(full)) == FREE_TOPICS


async def test_an_account_can_have_limits_of_its_own(db, full):
    db.conn.execute("INSERT INTO account_limits (account, topics) VALUES ('bob', ?)", (FREE_TOPICS + 1,))
    assert location(await post("/topics", FORM)).startswith("/f/gardens-")
    assert (await post("/topics", {**FORM, "name": "Other"}))[0] == 409
    assert await take(db, "bob", "tokens", TOKENS.each) and not await take(db, "bob", "tokens")  # the free limit still holds
    db.conn.execute("UPDATE account_limits SET tokens = ?", (TOKENS.each + 5,))
    assert await take(db, "bob", "tokens", 5) and not await take(db, "bob", "tokens")
    assert not await take(db, "eve", "tokens", TOKENS.each + 1)


async def test_the_owner_has_no_limit_on_topics(db, monkeypatch):
    monkeypatch.setattr(entry, "account_of", lambda req: OWNER)
    owner = EditionStore(db, OWNER)
    for n in range(FREE_TOPICS + 1):
        assert await owner.add_topic(topic(n))
    body = (await get("/topics", SIGNED_IN))[2]
    assert f" of {FREE_TOPICS}" not in body and 'href="/topics/new">Add' in body
    assert location(await post("/topics", FORM)) == "/f/gardens"


# --- use in a day ---


@pytest.mark.parametrize("what", ALLOWED)
async def test_an_account_has_its_own_part_and_all_together_have_a_total(db, what):
    allowed = ALLOWED[what]
    assert await take(db, "bob", what, allowed.each, DAY) and not await take(db, "bob", what, 1, DAY)
    assert await take(db, "bob", what, 1, "2026-12-29")
    others = allowed.together // allowed.each - 1
    for n in range(others):
        assert await take(db, f"a{n}", what, allowed.each, DAY)
    left = allowed.together - (others + 1) * allowed.each
    assert not await take(db, "late", what, left + 1, DAY)
    assert left == 0 or await take(db, "late", what, left, DAY)
    assert not await take(db, "later", what, 1, DAY)
    used = db.conn.execute("SELECT SUM(amount) FROM account_usage WHERE day = ?", (DAY,)).fetchone()[0]
    assert used == allowed.together


async def test_what_was_reserved_is_settled_to_what_was_used(db):
    tokens = AccountTokens(db, "bob")
    assert await tokens.reserve(TOKENS.each) and not await tokens.reserve(1)
    await tokens.settle(TOKENS.each, 1000)
    assert await tokens.reserve(TOKENS.each - 1000) and not await tokens.reserve(1)


async def test_the_owners_tokens_are_apart_from_everyone_elses(db):
    """D1's own statements, through the same SQL as on Cloudflare."""

    class Statement:
        def __init__(self, sql):
            self.sql = sql

        def bind(self, *params):
            self.params = params
            return self

        async def run(self):
            with db.conn:
                changes = db.conn.execute(self.sql, self.params).rowcount
            return types.SimpleNamespace(meta={"changes": changes})

    env = types.SimpleNamespace(DB=types.SimpleNamespace(prepare=Statement), OPENROUTER_API_KEY="k", OPENROUTER_MODEL="m", DAILY_TOKEN_BUDGET="1000")
    for n in range(TOKENS.together // TOKENS.each):  # strangers use up all they have
        assert await entry.open_llm(env, f"a{n}").budget.reserve(TOKENS.each)
    assert not await entry.open_llm(env, "bob").budget.reserve(1)
    owner = entry.open_llm(env, OWNER).budget
    assert await owner.reserve(1000) and not await owner.reserve(1)
    db.conn.execute("DELETE FROM account_usage")
    assert await entry.open_llm(env, "bob").budget.reserve(1000)  # and the other way around


async def test_the_owners_topics_are_built_first_and_the_others_take_turns(db):
    everyone = [("ann", "1"), ("ann", "2"), ("bob", "3"), (OWNER, "4"), ("cas", "5"), (OWNER, "6")]
    orders = [in_turn(everyone, f"2026-12-{day}") for day in range(10, 31)]
    for order in orders:
        assert order[:2] == [(OWNER, "4"), (OWNER, "6")] and sorted(order) == sorted(everyone)
        assert order.index(("ann", "2")) == order.index(("ann", "1")) + 1
    assert {order[2][0] for order in orders} == {"ann", "bob", "cas"}
    with_topics(db, topic("b"), account="bob")
    with_topics(db, topic("o"))
    assert [t for _, t in await Deployment(db).topics()] == ["t-o", "t-b"]


async def test_builds_by_hand_run_out(db):
    await EditionStore(db, "bob").add_topic(topic(1))
    started = []

    class Workflow:
        async def create(self, **run):
            started.append(run)

    for _ in range(BUILDS.each):
        assert location(await post("/topics/t-1/build", EDITION_WORKFLOW=Workflow())) == "/f/t-1"
        await post("/topics/t-1/build", EDITION_WORKFLOW=Workflow())  # still running, so it doesn't count
        db.conn.execute("UPDATE topics SET build_id = ''")
    status, _, body = await post("/topics/t-1/build", EDITION_WORKFLOW=Workflow())
    assert status == 429 and "builds are used up" in body and len(started) == BUILDS.each
    assert not await EditionStore(db, "bob").active_build("t-1")


async def test_an_agents_build_that_does_not_start_leaves_no_trace(db):
    bob = EditionStore(db, "bob")
    await bob.add_topic(topic(1))
    await take(db, "bob", "builds", BUILDS.each)
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "build_edition", "arguments": {"topic": "t-1"}}}
    reader = Reader(bob, lambda store, topic_id: entry.start_build(None, store, topic_id))
    _, answer = await mcp.answer(json.dumps(call).encode(), {"accept": "application/json, text/event-stream"}, reader)
    assert "builds are used up" in json.dumps(answer, ensure_ascii=False) and await AgentLog(db, "bob").latest() == []


async def test_drafts_go_on_without_web_searches_once_those_are_used_up(db, monkeypatch):
    searched = model_says(monkeypatch, name="Gardens")
    sentence = {"sentence": "I want to grow food at home"}
    await post("/topics/new/draft", sentence, **LLM_ENV, TAVILY_API_KEY="k")
    assert searched == ["gardening blog"]
    db.conn.execute("INSERT INTO account_usage VALUES (?, 'searches', 'everyone else', ?)", (limits.today(), ALLOWED["searches"].together - 1))
    status, _, body = await post("/topics/new/draft", sentence, **LLM_ENV, TAVILY_API_KEY="k")
    assert status == 200 and 'value="Gardens"' in body and searched == ["gardening blog"]


async def test_a_build_that_cannot_be_counted_is_not_left_as_running(db, monkeypatch):
    bob = EditionStore(db, "bob")
    await bob.add_topic(topic(1))

    async def broken(*_):
        raise OSError("no database")

    with monkeypatch.context() as m:
        m.setattr(entry, "take", broken)
        with pytest.raises(OSError):
            await entry.start_build(types.SimpleNamespace(), bob, "t-1")
    assert await bob.claim_build("t-1", "again")


async def test_a_limit_that_was_lowered_is_said_as_it_is(db, full):
    db.conn.execute("INSERT INTO account_limits VALUES ('bob', 2, NULL)")
    status, _, body = await get("/topics/new", SIGNED_IN)
    assert status == 409 and "You can have 2 topics" in body


async def test_a_topic_that_lost_its_place_meanwhile_is_not_said_to_be_back(db, full, monkeypatch):
    await full.set_topic_removed("t-0", True)

    async def room(_: entry.Request):
        await full.add_topic(topic("quick"))

    monkeypatch.setitem(entry.app.dependency_overrides, entry.need_room, room)
    status, _, body = await post("/topics/t-old/restore")
    assert status == 409 and "No room" in body


async def test_drafts_run_out_but_the_form_still_opens(db, monkeypatch):
    model_says(monkeypatch, name="Gardens")
    sentence = {"sentence": "I want to grow food at home"}
    for _ in range(DRAFTS.each):
        assert "This is a draft" in (await post("/topics/new/draft", sentence, **LLM_ENV))[2]
    model_says(monkeypatch, answer=AssertionError("asked the model"))
    status, _, body = await post("/topics/new/draft", sentence, **LLM_ENV)
    assert status == 200 and "drafts are used up" in body and "I want to grow food at home</textarea>" in body


async def test_an_edition_says_that_the_model_ran_out(db):
    bob = EditionStore(db, "bob")
    await bob.add_topic(topic(1))
    from reader_core.models import Item
    await bob.save_posts([Item(provider="rss", external_id="1", canonical_url="https://x.example/1", title="On soil")])
    await bob.publish("e", "t-1", DAY, "keyword", [{"id": "1", "score": 1, "exploratory": 0, "reason": None}], {"ranking_problems": [f"batch 0: {limits.OUT_OF_TOKENS}"]})
    assert "use of the ranking model ran out" in (await get("/f/t-1", SIGNED_IN))[2]


async def test_old_use_is_forgotten(db):
    await take(db, "bob", "builds", 1, "2026-01-01")
    await take(db, "bob", "builds")
    await limits.clear_old_usage(db)
    assert db.conn.execute("SELECT COUNT(*) FROM account_usage").fetchone()[0] == 1


def test_a_site_can_set_its_own_limits(monkeypatch, capsys):
    monkeypatch.setattr(limits, "ALLOWED", dict(ALLOWED))
    limits.use_setting('{"tokens": [1, 2, 3], "searches": [4, 5, 6]}')
    assert limits.ALLOWED["tokens"] == limits.PerDay(1, 2, 3) and limits.ALLOWED["searches"] == limits.PerDay(4, 5, 6, all_in=True)
    assert limits.ALLOWED["builds"] == ALLOWED["builds"] and not capsys.readouterr().out


@pytest.mark.parametrize("text", ["{", "[1]", '{"tokens": [9]}', '{"tokens": [9, 9, "x"]}', '{"tokens": [9, 9, 9], "other": [1, 1, 1]}'])
def test_limits_that_cannot_be_read_change_nothing(monkeypatch, capsys, text):
    monkeypatch.setattr(limits, "ALLOWED", dict(ALLOWED))
    limits.use_setting(text)
    assert limits.ALLOWED == ALLOWED and "LIMITS" in capsys.readouterr().out
