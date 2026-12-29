"""Someone's first visit: one question that becomes a topic, topics of the board to read meanwhile, and the starter topics that the owner puts there."""

import re
from urllib.parse import urlsplit

import pytest

from reader_core.board import Board
from reader_core.board_check import CATEGORIES
from reader_core.limits import ALLOWED, FREE_TOPICS, HOUSE, OWNER, PAID_TOPICS, topic_limit
from reader_core.openrouter import NoAnswer
from reader_core.page import render_edition
from reader_core.profile import Profile
from reader_core.rss import RSS
from reader_core.starters import STARTERS, put_up, states, take_down
from reader_core.store import Deployment, EditionStore, now_iso
from reader_core.topic_file import maybe_private
from reader_core.topic_form import form_values, read_topic
from reader_core.upkeep import forget_removed_topics

from .test_board import GARDENS, db, do, posted, publish, see, world  # noqa: F401
from .test_entry import LLM_ENV, SENTENCE, Workflow, location, model_says

FEED = {"home": "https://soil.example/", "feed_url": "https://soil.example/feed", "title": "Soil", "recent": ["On worms"], "latest_at": "2026-12-20T00:00:00+00:00"}
TODAY = now_iso()[:10]


@pytest.fixture
def up(db):  # noqa: F811
    """Have some starter topics on the board, each with an edition."""
    async def put(*starters):
        for n, s in enumerate(starters):
            assert await put_up(db, s)
            await publish(db, HOUSE, s.topic, n=n + 10)
    return put


# --- the question ---


async def test_an_answer_becomes_a_topic_whose_first_edition_starts(db, world, monkeypatch):  # noqa: F811
    model_says(monkeypatch, name="Gardens", focus="soil", bluesky_queries="vegetable garden", feeds=[FEED])
    assert location(await see(world, "/", "bob")) == "/start"
    status, _, body = await see(world, "/start", "bob")
    assert status == 200 and "What do you wish you read more about?" in body and "Or start reading" not in body
    wf = Workflow()
    to = location(await do(world, "/start", "bob", {"sentence": f" {SENTENCE}\n"}, **LLM_ENV, EDITION_WORKFLOW=wf))
    topic, = await EditionStore(db, "bob").topics()
    assert to == f"/f/{topic.id}" and topic.intention == SENTENCE and topic.name == "Gardens" and topic.listed("rss") == ["https://soil.example/feed"]
    assert list(wf.runs.values()) == [{"feeds": [topic.id]}]
    assert "being built" in (await see(world, to, "bob"))[2]


async def test_an_answer_that_cannot_be_drafted_opens_the_form(db, world, monkeypatch):  # noqa: F811
    model_says(monkeypatch, NoAnswer("down"))
    status, _, body = await do(world, "/start", "bob", {"sentence": SENTENCE}, **LLM_ENV)
    assert status == 200 and "couldn’t draft" in body and "grow &lt;food&gt; at home" in body and 'action="/topics"' in body
    model_says(monkeypatch, name="Gardens", focus="soil")  # nowhere to find posts
    status, _, body = await do(world, "/start", "bob", {"sentence": SENTENCE}, **LLM_ENV)
    assert status == 422 and "at least one feed" in body
    assert await EditionStore(db, "bob").topics() == []


async def test_a_draft_without_a_name_gets_one_from_the_answer(db, world, monkeypatch):  # noqa: F811
    model_says(monkeypatch, name="", focus="soil", bluesky_queries="soil")
    location(await do(world, "/start", "bob", {"sentence": SENTENCE}, **LLM_ENV))
    assert (await EditionStore(db, "bob").topics())[0].name.startswith("I want to grow")


@pytest.mark.parametrize("sentence", ["", " a ", "x" * 501])
async def test_an_answer_of_the_wrong_length_is_kept_in_the_box(world, monkeypatch, sentence):  # noqa: F811
    model_says(monkeypatch, AssertionError("asked"))
    status, _, body = await do(world, "/start", "bob", {"sentence": sentence}, **LLM_ENV)
    assert status == 422 and "between 3 and 500" in body and sentence.strip() in body


async def test_a_full_account_cannot_get_another_topic_this_way(db, world, monkeypatch):  # noqa: F811
    model_says(monkeypatch, AssertionError("asked"))
    for n in range(FREE_TOPICS):
        await EditionStore(db, "bob").add_topic(GARDENS.model_copy(update={"id": f"t{n}"}))
    assert (await do(world, "/start", "bob", {"sentence": SENTENCE}, **LLM_ENV))[0] == 409


async def test_a_topic_added_with_the_form_starts_too_and_a_failure_does_not_lose_it(db, world, capsys):  # noqa: F811
    form = {"name": "Gardens", "intention": "grow food", "rss": "https://g.example/feed"}
    wf = Workflow()
    assert "being built" in (await see(world, location(await do(world, "/topics", "bob", form, EDITION_WORKFLOW=wf)), "bob"))[2] and len(wf.runs) == 1
    to = location(await do(world, "/topics", "bob", {**form, "name": "Roses"}, EDITION_WORKFLOW=Workflow(broken=True)))
    assert "Build it now" in (await see(world, to, "bob"))[2] and "could not create" in capsys.readouterr().out
    await db.run("INSERT INTO account_usage (day, what, account, amount) VALUES (?, 'builds', 'ann', ?)", TODAY, ALLOWED["builds"].together)
    to = location(await do(world, "/topics", "bob", {**form, "name": "Tulips"}, EDITION_WORKFLOW=wf))
    assert "Build it now" in (await see(world, to, "bob"))[2] and len(wf.runs) == 1


# --- topics of the board to start with ---


async def test_topics_can_be_followed_from_the_first_page(db, world, up):  # noqa: F811
    await up(STARTERS[0])
    post = (await Board(db).of_topic(HOUSE, STARTERS[0].topic.id)).id
    body = (await see(world, "/start", "bob"))[2]
    assert "Or start reading now" in body and f'action="/board/{post}/subscribe"' in body
    assert location(await do(world, f"/board/{post}/subscribe", "bob", {"back": "/start"})) == "/start"
    body = (await see(world, "/start", "bob"))[2]
    assert f'action="/board/{post}/subscribe"' not in body and f'<a href="/board/{post}" aria-label="Read ' in body
    assert location(await see(world, "/", "bob")) == f"/board/{post}"


@pytest.mark.parametrize("back", ["https://evil.example/", "//evil.example", "/f/../account", "/account/delete", "/start\nx", ""])
async def test_following_never_leads_anywhere_else(db, world, up, back):  # noqa: F811
    await up(STARTERS[0])
    post = (await Board(db).of_topic(HOUSE, STARTERS[0].topic.id)).id
    assert location(await do(world, f"/board/{post}/subscribe", "bob", {"back": back})) == f"/board/{post}"


async def test_the_offer_is_varied_and_readable(db, world, up):  # noqa: F811
    home = [s for s in STARTERS if s.category == "home"]
    other = next(s for s in STARTERS if s.category != "home")
    await up(*home, other)
    await posted(db, world)  # someone's own, in the category home too, and followed
    await Board(db).subscribe("carl", (await Board(db).of_topic("ann", GARDENS.id)).id)
    await put_up(db, STARTERS[-1])  # without an edition
    offered = [p.feed_id for p in await Board(db).to_start_with("bob", 8)]
    assert len(offered) == len(home) + 2 and offered[-1] == GARDENS.id and STARTERS[-1].topic.id not in offered
    assert {offered[0], offered[1]} >= {other.topic.id} and len(await Board(db).to_start_with("bob", 2)) == 2
    assert GARDENS.id not in [p.feed_id for p in await Board(db).to_start_with("ann", 8)]


async def test_there_is_something_to_read_only_while_the_very_first_edition_is_built(db, world, up):  # noqa: F811
    await up(STARTERS[0])
    store, wf = EditionStore(db, "bob"), Workflow()
    form = {"name": "Gardens", "intention": "grow food", "rss": "https://g.example/feed"}
    to = location(await do(world, "/topics", "bob", form, EDITION_WORKFLOW=wf))
    body = (await see(world, to, "bob"))[2]
    assert "While you wait" in body and f'name="back" value="{to}"' in body
    await publish(db, "bob", (await store.topics())[0])
    to = location(await do(world, "/topics", "bob", {**form, "name": "Roses"}, EDITION_WORKFLOW=wf))
    body = (await see(world, to, "bob"))[2]
    assert "being built" in body and "While you wait" not in body


# --- the question about the reader ---


async def test_the_first_edition_asks_what_the_reader_knows_until_they_say(db, world):  # noqa: F811
    store = EditionStore(db, "bob")
    await store.add_topic(GARDENS)
    await publish(db, "bob", GARDENS)
    assert 'action="/profile/start"' in (await see(world, "/", "bob"))[2]
    assert location(await do(world, "/profile/start", "bob", {"knows": " I am a <nurse> "})) == "/profile?saved"
    assert await store.profile() == Profile(knows="I am a <nurse>")
    assert 'action="/profile/start"' not in (await see(world, "/", "bob"))[2]


async def test_it_is_not_asked_again_the_next_day(db, world):  # noqa: F811
    await EditionStore(db, "bob").add_topic(GARDENS)
    await publish(db, "bob", GARDENS)
    await publish(db, "bob", GARDENS, day="2026-12-24", n=2)
    assert 'action="/profile/start"' not in (await see(world, "/", "bob"))[2]


async def test_the_answer_never_replaces_a_profile(db, world):  # noqa: F811
    store, was = EditionStore(db, "bob"), Profile(knows="cooking", other="short posts")
    await store.save_profile(was)
    status, _, body = await do(world, "/profile/start", "bob", {"knows": "nursing"})
    assert status == 409 and "cooking\nnursing" in body and "short posts" in body and await store.profile() == was
    await store.save_profile(Profile())
    status, _, body = await do(world, "/profile/start", "bob", {"knows": "x" * 501})
    assert status == 422 and "at most 500" in body and await store.profile() == Profile()


def test_a_page_made_without_the_site_asks_nothing():
    edition = {"edition_date": "2026-12-23", "items": [], "ranker": "llm", "notes": {}}
    assert "/profile/start" not in render_edition([GARDENS], GARDENS, edition, links={GARDENS.id: "x.html"})


# --- the starter topics ---


def test_starter_topics_are_ones_that_the_form_would_take():
    assert len({s.topic.id for s in STARTERS}) == len({s.topic.name for s in STARTERS}) == len(STARTERS) <= PAID_TOPICS
    for s in STARTERS:
        again, problems = read_topic(form_values(s.topic), {"id": s.topic.id}, set())
        assert not problems and again == s.topic, (s.topic.id, problems)
        assert s.category in CATEGORIES and not maybe_private(s.topic) and len(s.topic.listed(RSS.name)) >= 3
        assert all(urlsplit(u).scheme == "https" for u in s.topic.listed(RSS.name))


async def test_only_the_owner_puts_starter_topics_up(db, world):  # noqa: F811
    assert (await see(world, "/board/starters", "bob"))[0] == 404 and 'href="/board/starters"' not in (await see(world, "/board", "bob"))[2]
    for change in ("on", "off"):
        assert (await do(world, f"/board/starters/{change}", "bob"))[0] == 404
    assert (await see(world, "/board/starters"))[0] == 303
    assert await db.all("SELECT * FROM topics") == []
    assert 'href="/board/starters"' in (await see(world, "/board", "olga"))[2]
    assert (await do(world, "/board/starters/off", "olga"))[0] == 404  # one at a time


async def test_the_owner_puts_them_all_up_at_once(db, world):  # noqa: F811
    wf = Workflow()
    body = (await see(world, "/board/starters", "olga"))[2]
    assert "Put them all on the board" in body and all(s.topic.listed(RSS.name)[0] in body for s in STARTERS)
    assert location(await do(world, "/board/starters/on", "olga", EDITION_WORKFLOW=wf)) == "/board/starters"
    assert sorted(r["feeds"][0] for r in wf.runs.values()) == sorted(s.topic.id for s in STARTERS)
    assert {state for state, _ in (await states(db)).values()} == {"on"}
    body = (await see(world, "/board", "bob"))[2]
    assert all(s.topic.name in body for s in STARTERS) and "Actually Good Internet" in body
    assert await EditionStore(db, OWNER).topics() == [] and world.checked == []
    await do(world, "/board/starters/on", "olga", EDITION_WORKFLOW=wf)  # pressed twice
    assert len(wf.runs) == len(STARTERS)


async def test_the_daily_run_builds_them_all_on_an_allowance_of_their_own(db, up):  # noqa: F811
    await up(*STARTERS)
    assert len(await Deployment(db).topics(HOUSE)) == len(STARTERS) and await topic_limit(db, HOUSE) == PAID_TOPICS
    store = entry_llm(db)
    assert await store.reserve(1000)
    assert [r["what"] for r in await db.all("SELECT what FROM account_usage WHERE account = ? AND what LIKE '%tokens'", HOUSE)] == ["paid tokens"]
    from reader_core.codes import all_codes, any_codes
    assert await all_codes(db) == [] and not await any_codes(db)


def entry_llm(db):  # noqa: F811
    from reader_core.limits import AccountTokens
    return AccountTokens(db, HOUSE)


async def test_one_can_be_taken_off_and_put_back(db, world, up):  # noqa: F811
    one, two = STARTERS[:2]
    await up(one, two)
    await do(world, "/board/starters/off", "olga", {"topic": one.topic.id})
    now = await states(db)
    assert now[one.topic.id] == ("off", "") and now[two.topic.id][0] == "on"
    assert [t for _, t in await Deployment(db).topics(HOUSE)] == [two.topic.id]
    await do(world, "/board/starters/on", "olga", {"topic": one.topic.id}, EDITION_WORKFLOW=Workflow())
    assert (await states(db))[one.topic.id][0] == "on"
    await take_down(db, one)
    await db.run("UPDATE topics SET removed_at = '2026-01-01' WHERE id = ?", one.topic.id)
    await forget_removed_topics(db)  # deleted for good meanwhile
    assert await put_up(db, one) and (await states(db))[one.topic.id][0] == "on"


async def test_a_newer_version_waits_for_the_owner(db, world, up):  # noqa: F811
    one = STARTERS[0]
    await up(one)
    store = EditionStore(db, HOUSE)
    await store.update_topic(one.topic.model_copy(update={"intention": "an older wish"}))
    older = await store.topic(one.topic.id)
    await Board(db).put(HOUSE, older, True, one.category, "")
    assert (await states(db))[one.topic.id][0] == "old" and "Update it" in (await see(world, "/board/starters", "olga"))[2]
    await do(world, "/board/starters/on", "olga", {"topic": one.topic.id}, EDITION_WORKFLOW=Workflow())
    assert (await states(db))[one.topic.id][0] == "on" and await store.topic(one.topic.id) == one.topic


async def test_one_that_was_refused_in_the_review_stays_off(db, world, up):  # noqa: F811
    await up(STARTERS[0])
    await Board(db).refuse((await Board(db).of_topic(HOUSE, STARTERS[0].topic.id)).id)
    wf = Workflow()
    await do(world, "/board/starters/on", "olga", {"topic": STARTERS[0].topic.id}, EDITION_WORKFLOW=wf)
    body = (await see(world, "/board/starters", "olga"))[2]
    assert "Taken off in the review" in body and wf.runs == {} and not re.search(f'on"><input type="hidden" name="topic" value="{STARTERS[0].topic.id}"', body)
