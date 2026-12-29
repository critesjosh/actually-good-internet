"""One account can never see or change what another has, whichever way it asks."""

import json
import sqlite3
import types
from datetime import date, datetime, timezone

import httpx
import pytest

from reader_core import mcp
from reader_core.agent_log import PER_DAY, AgentLog, CantChange
from reader_core.agent_tools import TOOLS, Reader
from reader_core.feedback import Change
from reader_core.feeds import FeedSpec
from reader_core.localdb import MIGRATIONS, SqliteDatabase
from reader_core.models import Item, Person
from reader_core.profile import Profile
from reader_core.store import OWNER, Deployment, EditionStore

from .conftest import with_topics
from .test_entry import CHANGES, PAGES, SIGNED_IN, entry, get, location, post

SECRET = "zebrafish"  # in everything the owner has, and in nothing else
TOKEN = "ab" * 16
DAY = "2026-12-23"
THEIRS = FeedSpec(id="philosophy", name=f"{SECRET} topic", intention=f"learn about {SECRET}", focus=[SECRET], rss=[f"https://{SECRET}.example/feed"])
MINE = FeedSpec(id="mine", name="Mine", intention="grow food at home", rss=["https://g.example/feed"])
SITE, PERSON = f"{SECRET}.example", f"did:plc:{SECRET}"


async def fill(store: EditionStore, topic: FeedSpec, word: str, day: str = DAY) -> dict[str, str]:
    """Give an account some of everything. Returns the IDs that someone else might get hold of."""
    if not await store.topics():
        assert await store.add_topic(topic)
    ids = {"post": f"{word}-post", "topic": topic.id, "site": f"{word}.example", "person": f"did:plc:{word}"}
    await store.save_posts([Item(provider="bluesky", external_id=ids["post"], canonical_url=f"https://{word}.example/1", title=f"{word} title", content=f"{word} text",
                                 source_url=topic.sources[0].value, author=Person(provider="bluesky", external_id=ids["person"], display_name=f"{word} writer"))])
    await store.save_judgments(topic.id, topic.spec_hash, [{"id": ids["post"], "score": 0.9, "exploratory": 0, "reason": f"{word} reason"}])
    await store.publish(f"run-{topic.id}", topic.id, day, "llm", [{"id": ids["post"], "score": 1, "exploratory": 0, "reason": f"{word} reason"}], {})
    assert await store.like(ids["post"], topic.id) and await store.save(ids["post"])
    await store.save_profile(Profile(knows=f"{word} profile"))
    await store.save_suggestions(topic.id, [{"site": ids["site"], "state": "pending", "feed_url": f"https://{word}.example/new", "title": f"{word} feed", "score": 0.9}])
    await store.save_people(topic, [{"person_key": ids["person"], "state": "pending", "name": f"{word} person", "posts": [ids["post"]], "score": 0.9}])
    await store.propose(topic.id, f"{word} comment", [Change("focus", "", f"{word} waiting", "why"), Change("focus", "", f"{word} accepted", "why")])
    waiting, accepted = await store.changes(topic.id)
    assert await store.accept_change(topic.id, accepted["id"], accepted["new"]) == []
    spec = await AgentLog(store.db, store.account).topic(topic.id)
    edited = FeedSpec.model_validate_json(spec).model_copy(update={"deprioritize": [f"{word} news"]}).model_dump_json()
    ids["agent_change"] = await AgentLog(store.db, store.account).make("edit_topic", f"{word} edit", {"topic": spec}, {"topic": edited}, feed_id=topic.id)
    assert ids["agent_change"]
    return {**ids, "waiting": waiting["id"], "accepted": accepted["id"]}


@pytest.fixture
def db(monkeypatch):
    db = SqliteDatabase()
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    monkeypatch.setattr(entry, "account_of", lambda req: "bob")
    return db


@pytest.fixture
async def theirs(db):
    """What the owner has. The tests are signed in as Bob, who has a topic of his own."""
    owner = EditionStore(db, OWNER)
    ids = await fill(owner, THEIRS, SECRET)
    await owner.set_feed_token(THEIRS.id, TOKEN)
    await EditionStore(db, "bob").add_topic(MINE)
    return ids


async def everything(db) -> dict[str, list]:
    tables = [r["name"] for r in await db.all("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    return {t: [json.dumps(r, sort_keys=True) for r in await db.all(f"SELECT * FROM {t}")] for t in tables}


async def assert_still_there(db, before: dict[str, list]) -> None:
    after = await everything(db)
    assert {t: set(rows) - set(after[t]) for t, rows in before.items()} == {t: set() for t in before}


# --- the site ---


async def test_no_page_shows_what_someone_else_has(db, theirs):
    for path in PAGES + ["/people", f"/f/philosophy/{DAY}", "/topics/philosophy/changes?x=1", "/agents?skip=0"]:
        status, _, body = await get(path, SIGNED_IN)
        assert SECRET not in body and theirs["agent_change"] not in body, path
        if "philosophy" in path or path == "/setup":
            assert status == 404, path
    assert "Mine" in (await get("/topics", SIGNED_IN))[2]


def forms(path: str, ids: dict[str, str]) -> tuple[str, dict[str, str]]:
    """The change at ``path``, asked for with someone else's IDs."""
    change = ids["accepted" if path.endswith("/undo") else "waiting"]
    path = path.replace("/changes/c/", f"/changes/{change}/").replace("/agents/c/", f"/agents/{ids['agent_change']}/")
    return path, {**{k: ids[k] for k in ("post", "topic", "site", "person")}, "name": "Taken over", "intention": "something else", "rss": "https://e.example/feed",
                  "new": "taken over", "why": "less", "comment": "less of this please", "knows": "taken over", "sentence": "something about gardens and food"}


@pytest.mark.parametrize("path", CHANGES)
async def test_no_form_changes_or_shows_what_someone_else_has(db, theirs, path):
    class Workflow:
        async def create(self, id, params):  # a topic that is added starts its own first edition
            if theirs["topic"] in params:
                pytest.fail("started a build")

    before = await everything(db)
    path, form = forms(path, theirs)
    _, headers, body = await post(path, form, EDITION_WORKFLOW=Workflow())
    await assert_still_there(db, before)
    assert SECRET not in body + str(headers)
    assert not await db.all("SELECT * FROM saves WHERE account = 'bob'") and len(await db.all("SELECT * FROM likes")) == 1


async def test_the_owner_can_do_all_that(db, theirs, monkeypatch):
    """Or the tests above would pass for the wrong reason."""
    monkeypatch.setattr(entry, "account_of", lambda req: OWNER)
    for path in ("/f/philosophy", f"/f/philosophy/{DAY}", "/saved", "/suggested", "/people", "/profile", "/agents", "/topics/philosophy/edit", "/topics/philosophy/changes"):
        assert SECRET in (await get(path, SIGNED_IN))[2], path
    for path in ("/unlike", "/unsave", "/suggested/dismiss", "/people/save", "/topics/philosophy/feed/off", "/topics/philosophy/changes/c/dismiss", "/topics/philosophy/changes/c/undo", "/agents/c/undo", "/profile", "/topics/philosophy/remove"):
        before = await everything(db)
        path, form = forms(path, theirs)
        await post(path, form)
        with pytest.raises(AssertionError):
            await assert_still_there(db, before)


async def test_someone_new_starts_with_a_topic_and_never_sees_the_setup(db):
    assert location(await get("/", SIGNED_IN)) == "/start"
    assert (await get("/setup", SIGNED_IN))[0] == (await post("/setup/check"))[0] == 404


async def test_a_secret_feed_address_shows_that_topic_only(db, theirs):
    status, _, body = await get(f"/feeds/{TOKEN}")
    assert status == 200 and f"{SECRET} topic" in body
    await EditionStore(db, OWNER).set_topic_removed(THEIRS.id, True)
    assert (await get(f"/feeds/{TOKEN}"))[0] == 404


async def test_an_address_does_not_tell_what_others_have(db):
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    assert await owner.new_topic_id("Gardens") == "gardens" and (await bob.new_topic_id("Gardens")).startswith("gardens-")
    form = {"name": "Gardens", "intention": "Grow food at home", "rss": "https://g.example/feed"}
    assert len({location(await post("/topics", {**form, "name": n})) for n in ("Gardens", "Gardens 2", "x" * 60)}) == 3
    assert await owner.topics() == [] and len(await bob.topics()) == 3


# --- agents ---


async def call(store, name: str, arguments: dict) -> str:
    async def start_build(store, topic_id):
        pytest.fail("started a build")

    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    _, body = await mcp.answer(json.dumps(request).encode(), httpx.Headers({}), Reader(store, start_build))
    return json.dumps(body)


def arguments_for(tool, ids: dict[str, str]) -> dict:
    values = {"topic": ids["topic"], "post": ids["post"], "site": ids["site"], "person": ids["person"], "change": ids["agent_change"], "day": None,
              "name": "Taken over", "wants": "something else", "add_avoids": ["everything"], "knows_well": "taken over", "feeds": ["https://e.example/feed"],
              "why": "less", "decision": "save" if tool.name == "decide_person" else "add"}
    return {k: v for k, v in values.items() if k in tool.takes.model_fields and v is not None}


@pytest.mark.parametrize("name", TOOLS)
async def test_no_tool_shows_or_changes_what_someone_else_has(db, theirs, name):
    before = await everything(db)
    said = await call(EditionStore(db, "bob"), name, arguments_for(TOOLS[name], theirs))
    await assert_still_there(db, before)
    assert SECRET not in said
    if {"topic", "post", "change"} & set(TOOLS[name].takes.model_fields) and name != "unsave_post":
        assert '"isError": true' in said


async def test_agents_have_a_daily_limit_per_account(db, theirs):
    bob, owner = AgentLog(db, "bob"), AgentLog(db, OWNER)
    for n in range(PER_DAY):
        assert await bob.make("update_profile", "x", {}, {})
    with pytest.raises(CantChange):
        await bob.make("update_profile", "x", {}, {})
    assert await owner.make("update_profile", "x", {}, {}) and len(await owner.latest()) == 2


# --- the store ---


async def test_the_same_things_can_be_in_two_accounts(db):
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    await fill(owner, THEIRS, "word")
    await fill(bob, MINE, "word", "2026-12-22")
    for mine, topic in ((owner, "philosophy"), (bob, "mine")):
        assert [(p["id"], p["topics"]) for p in await mine.saved()] == [("word-post", {topic: True})] and await mine.count_saved() == 1
        assert list(await mine.latest_days()) == [topic]
    await bob.unsave("word-post")
    await bob.unlike("word-post", "mine")
    await bob.save_profile(Profile(knows="Bob"))
    await bob.save_profile(Profile())
    item, = (await owner.edition("philosophy"))["items"]
    assert item["saved_at"] and item["liked_at"] and (await owner.profile()).knows == "word profile"
    item, = (await bob.edition("mine"))["items"]
    assert not item["saved_at"] and not item["liked_at"] and (await bob.profile()).text == ""


async def test_a_store_needs_an_account():
    for account in ("", None):
        with pytest.raises(ValueError):
            EditionStore(SqliteDatabase(), account)


async def test_the_store_checks_the_account_itself(db, theirs):
    """Also where a page or a tool looked at the topic first, so that forgetting that shows nothing."""
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    post_id, topic, site, person = (theirs[k] for k in ("post", "topic", "site", "person"))
    log = AgentLog(db, OWNER)
    profile = await log.profile()
    change = await log.make("update_profile", "x", {"profile": profile}, {"profile": Profile(knows=f"{SECRET} later").model_dump_json()})
    assert await owner.claim_build(topic, "theirs")
    await owner.save_run("failed", topic, DAY, "failed", {}, {})
    before = await everything(db)

    for found in (await bob.edition(topic), await bob.changes(topic), await bob.suggestions(), await bob.suggestion(topic, site), await bob.people(), await bob.latest_items(topic, 5), await bob.latest_days(),
                  await bob.feed_token(topic), await bob.last_run(topic), await bob.active_build(topic), await bob.post(post_id), await bob.saved(), await bob.topics(removed=True),
                  await bob.like(post_id, topic), await bob.save(post_id), await bob.known_suggestions(topic), await bob.topic(topic), await bob.claim_build(topic, "mine"), await bob.decide_suggestion(topic, site, "dismissed"), await bob.decide_person(topic, person, "saved")):
        assert not found
    assert await bob.neighbours(topic, "2026-12-24") == (None, None)
    await bob.unlike(post_id, topic)
    await bob.save_suggestions(topic, [{"site": "bob.example", "state": "pending"}])
    await bob.forget_build(topic, "theirs")
    await bob.add_suggestion(topic, site)
    await bob.propose(topic, "x", [Change("focus", "", "x", "y")])
    await bob.dismiss_change(topic, theirs["waiting"])
    await bob.accept_change(topic, theirs["waiting"], "x")
    await bob.undo_change(topic, theirs["accepted"])
    await bob.set_topic_removed(topic, True)
    for token in ("cd" * 16, None):
        await bob.set_feed_token(topic, token)
    await bob.save_profile(Profile())

    log = AgentLog(db, "bob")
    assert await log.topic(topic) is None and await log.profile() == "" and await log.latest() == []
    spec = await AgentLog(db, OWNER).topic(topic)
    assert await log.make("edit_topic", "x", {"topic": spec}, {"topic": THEIRS.model_dump_json()}, feed_id=topic) is None
    assert await log.make("decide_feed", "x", {"feed": "pending"}, {"feed": "dismissed"}, feed_id=topic, target=site) is None
    assert await log.make("update_profile", "x", {"profile": Profile(knows=f"{SECRET} later").model_dump_json()}, {"profile": ""}) is None
    for c in (change, theirs["agent_change"]):
        await log.forget(c)
        with pytest.raises(CantChange, match="no such change"):
            await log.undo(c)
    assert await everything(db) == before


async def test_a_topic_named_like_someone_elses_id_can_be_added(db):
    bob, owner = EditionStore(db, "bob"), EditionStore(db, OWNER)
    taken = await bob.new_topic_id("Gardens")
    await bob.add_topic(MINE.model_copy(update={"id": taken}))
    assert await owner.new_topic_id(taken) != taken


async def test_nothing_is_marked_in_someone_elses_topic(db, theirs):
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    await owner.unlike(theirs["post"], "philosophy")
    before = await everything(db)
    assert not await bob.like(theirs["post"], "philosophy") and not await bob.claim_build("philosophy", "bobs")
    assert await everything(db) == before


async def test_agents_undo_within_their_account(db, theirs):
    log = AgentLog(db, "bob")
    first = await log.make("update_profile", "x", {"profile": ""}, {"profile": Profile(knows="Go").model_dump_json()})
    assert await log.undo(first) == "x" and await log.profile() == ""
    assert SECRET in await AgentLog(db, OWNER).profile()  # clearing one leaves the other

    named = MINE.model_copy(update={"name": THEIRS.name})  # the owner has a topic by that name, which is nothing to Bob
    await EditionStore(db, "bob").update_topic(named)
    renamed = await log.make("edit_topic", "y", {"topic": named.model_dump_json()}, {"topic": MINE.model_dump_json()}, feed_id="mine")
    assert await log.undo(renamed) == "y"


async def test_a_topic_id_in_use_elsewhere_is_refused(db, theirs):
    before = await everything(db)
    assert not await EditionStore(db, "bob").add_topic(THEIRS)
    assert not await EditionStore(db, "bob").update_topic(THEIRS.model_copy(update={"name": "Bob's"}))
    assert await everything(db) == before


# --- the daily run ---


async def test_each_topic_is_ranked_with_its_own_accounts_profile(db, theirs, monkeypatch):
    await EditionStore(db, "bob").save_profile(Profile(knows="Bob's words"))
    seen = {}

    async def publish(store, feed, day, run_id, *rest):
        seen[feed.id] = (store.account, feed.about_reader)
        return {"feed": feed.id, "state": "published"}

    async def nothing(*args):
        return []

    monkeypatch.setattr(entry, "publish_edition", publish)
    monkeypatch.setattr(entry, "gather", lambda *a: (_ for _ in ()).throw(ConnectionError()))
    for name in ("check_removed", "recheck_people", "find_feeds", "find_people", "shortlist"):
        monkeypatch.setattr(entry, name, nothing)

    sizes, started, waits = {}, [], []

    class Workflow:
        async def create(self, *, id, params):
            if any(id == i for i, _ in started):
                raise RuntimeError("(instance.already_exists) Instance already exists")
            started.append((id, params))

    class Step:
        async def sleep(self, name, duration):
            waits.append(duration)

        def do(self, name, config=None):
            def step(f):
                async def run():
                    out = await f()
                    sizes[name] = len(json.dumps(out))
                    return out
                return run
            return step

    await db.run("INSERT INTO topics (id, account, spec, updated_at) VALUES ('broken', 'eve', 'not a topic', '')")

    async def run(payload):
        event = {"payload": payload, "timestamp": datetime(2026, 12, 24, 11, tzinfo=timezone.utc), "instanceId": "run"}
        return await entry.EditionWorkflow(None, types.SimpleNamespace(DB=None, EDITION_WORKFLOW=Workflow())).run(event, Step())

    assert [r["feed"] for r in await run("{}")] == ["philosophy"] and seen.keys() == {"philosophy"}
    assert {i for i, _ in started} == {"daily-2026-12-24-bob", "daily-2026-12-24-eve"}  # a run each, so nobody holds up anyone else
    await run("{}")  # a second one that day starts nobody again
    assert len(started) == 2 and not waits
    results = {i[17:]: await run(params) for i, params in list(started)}
    assert results["bob"] == [{"feed": "mine", "state": "published"}] and [r["state"] for r in results["eve"]] == ["failed"]
    assert sizes["list topics"] < 100 < sizes["philosophy: load"]  # a step's result can't be over 1 MiB, so none holds everyone's topics
    assert seen.keys() == {"philosophy", "mine"}
    assert seen["philosophy"][0] == OWNER and SECRET in seen["philosophy"][1]
    assert seen["mine"][0] == "bob" and "Bob's words" in seen["mine"][1] and SECRET not in seen["mine"][1]
    assert {a for a, _ in await Deployment(db).topics()} == {OWNER, "bob", "eve"}


# --- the upgrade ---


async def test_what_was_there_becomes_the_owners_and_the_previous_worker_still_runs(tmp_path):
    path = str(tmp_path / "live.sqlite")
    conn = sqlite3.connect(path)
    before = sorted(f for f in MIGRATIONS.glob("*.sql") if f.name < "0013")
    for f in before:
        conn.executescript(f.read_text())
    today = date.today().isoformat()
    conn.executescript(f"""
        INSERT INTO topics (id, spec, updated_at) VALUES ('mine', '{MINE.model_dump_json()}', 't');
        INSERT INTO posts (id, provider, url, url_key, title, source, fetched_at) VALUES ('a', 'rss', 'https://x.example/a', 'x.example/a', 'A', 's', 't'), ('b', 'rss', 'https://x.example/b', 'x.example/b', 'B', 's', 't');
        INSERT INTO editions VALUES ('e', 'mine', '{DAY}', 't', 'llm', '{{}}');
        INSERT INTO edition_items VALUES ('e', 1, 'a', 0, 0.9, 'why');
        INSERT INTO likes VALUES ('a', 'mine', 't');
        INSERT INTO saves VALUES ('b', 'same moment'), ('a', 'same moment');
        INSERT INTO profile VALUES (1, '{Profile(knows="Go").model_dump_json()}', 't');
        INSERT INTO feed_links VALUES ('mine', '{TOKEN}', 't');
        INSERT INTO agent_changes (id, created_at, tool, what) VALUES ('c', '{today}', 'x', 'Did something');
        PRAGMA user_version = {len(before)};""")
    conn.close()

    db = SqliteDatabase(path)
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    assert await owner.topics() == [MINE] and (await owner.profile()).knows == "Go"
    assert [p["id"] for p in await owner.saved()] == ["a", "b"]  # the last saved first, as before
    item, = (await owner.edition("mine"))["items"]
    assert item["saved_at"] and item["liked_at"] and await owner.feed_token("mine") == TOKEN
    assert await Deployment(db).of_token(TOKEN) == (OWNER, "mine")
    assert [c["what"] for c in await AgentLog(db, OWNER).latest()] == ["Did something"]
    assert not await bob.topics() and not await bob.saved() and not (await bob.profile()).text and not await AgentLog(db, "bob").latest()

    # As the Worker before this wrote and read them
    await db.run("INSERT OR IGNORE INTO topics (id, spec, updated_at) VALUES (?, ?, ?)", "late", MINE.model_copy(update={"id": "late"}).model_dump_json(), "t")
    await db.run("DELETE FROM saves WHERE post_id = ?", "a")
    for _ in range(2):
        await db.run("INSERT OR IGNORE INTO saves (post_id, saved_at) SELECT id, ? FROM posts WHERE id = ? AND removed_at IS NULL", "t", "a")
        await db.run("INSERT OR REPLACE INTO profile (id, spec, updated_at) VALUES (1, ?, ?)", Profile(knows="Rust").model_dump_json(), "t")
    assert len(await owner.topics()) == 2 and await owner.count_saved() == 2 and (await owner.profile()).knows == "Rust"
    assert len(await db.all("SELECT spec FROM profile")) == 1
