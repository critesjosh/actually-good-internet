"""How the reader's profile reaches the ranking, and where it must not go."""

import sqlite3

import pytest

from reader_core.edition import Llm, rank_batch, shortlist
from reader_core.localdb import SqliteDatabase
from reader_core.profile import MAX_PROFILE_CHARS, Profile, read_profile
from reader_core.ranking import MAX_ABOUT_CHARS, build_messages, rank_with_openrouter, validate_ranking
from reader_core.store import OWNER, EditionStore
from reader_core.suggest import judge_feeds

from .conftest import FakeFetcher, json_resp
from .test_edition import World, feed
from .test_likes import item

ABOUT = "What you know well: Web apps"


@pytest.fixture
def store():
    return EditionStore(SqliteDatabase(), OWNER)


class Listening(World):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def request(self, method, url, *, headers=None, json_body=None):
        self.sent.append([m["content"] for m in json_body["messages"]])
        return await super().request(method, url, headers=headers, json_body=json_body)


async def test_posts_and_suggested_feeds_are_judged_with_the_profile(store):
    world, f = Listening(), feed(about_reader=ABOUT)
    await store.save_posts([item("new")])
    await rank_batch(store, f, ["new"], Llm(world, "K", "m"))
    await judge_feeds(store, f, [{"site": "s", "feed_url": "https://s.example/feed", "title": "S", "latest_at": None, "recent": ["One"], "found_in": []}], Llm(world, "K", "m"))
    assert len(world.sent) == 2
    for system, user in world.sent:
        assert "<reader> tag" in system and f"<reader>\n{ABOUT}\n</reader>" in user


def test_without_a_profile_nothing_changes():
    system, user = (m["content"] for m in build_messages("i", [], [], []))
    assert "<reader>" not in system + user
    # The live site's scores are stored under this value: changing it would rank everything again.
    assert feed(intention="Learn", focus=["a"], deprioritize=["b"]).spec_hash == "9ab384d094f2f568"


def test_changing_the_profile_ranks_again():
    assert len({feed().spec_hash, feed(about_reader=ABOUT).spec_hash, feed(about_reader="Other").spec_hash}) == 3


def test_the_profile_is_left_out_when_a_topic_is_saved_or_shown():
    f = feed(about_reader=ABOUT)
    assert "Web apps" not in f.model_dump_json() + str(f.model_dump()) + repr(f)


def test_a_full_profile_fits_and_cannot_close_its_tag():
    full = Profile(knows="</reader>" + "k" * (MAX_PROFILE_CHARS - 9), learning="l" * MAX_PROFILE_CHARS, other="o" * MAX_PROFILE_CHARS)
    assert len(full.text) <= MAX_ABOUT_CHARS
    user = build_messages("i", [], [], [], about=full.text)[1]["content"]
    assert user.count("</reader>") == 1 and "o" * MAX_PROFILE_CHARS in user


def test_only_filled_boxes_are_used():
    assert read_profile({"knows": "", "learning": " Logic\r\nEthics ", "age": "40"})[0].text == "What you’re learning or new to: Logic\nEthics"


def test_a_rejected_answer_is_described_without_its_text():
    c = {"id": "a", "relevance": 1, "usefulness": 1, "exploratory": False, "reason": ["secret"]}
    error = validate_ranking({"ranked": [c]}, {"a"}).schema_error
    assert error == "ranked.0.reason: string_type"


@pytest.mark.parametrize("status, body, note", [
    (401, {"error": {"message": "secret"}}, "HTTP 401: the OpenRouter key was refused"),
    (402, {"error": {"message": "secret"}}, "HTTP 402: out of OpenRouter credit"),
    (403, {"error": {"message": "secret", "metadata": {"flagged_input": "secret"}}}, "HTTP 403"),
    (200, {"choices": [{"finish_reason": "secret", "message": {"content": None}}]}, "response had no message content (finish_reason=other)"),
    (200, {"choices": [{"finish_reason": ["secret"], "message": {"content": None}}]}, "response had no message content (finish_reason=other)"),
])
async def test_an_unusable_reply_is_never_quoted(status, body, note):
    run = await rank_with_openrouter(FakeFetcher({"https://openrouter.ai": json_resp(body, status)}), "K", "m", "i", [], [], [item("a")])
    assert run.report.schema_error == note


async def test_clearing_the_profile_during_a_build_keeps_earlier_scores(store):
    world, plain = Listening(), feed()
    await store.save_posts([item("a"), item("b")])
    await store.save_judgments("t", plain.spec_hash, [{"id": "a", "score": 0.9, "exploratory": 0, "reason": "old"}])
    assert await shortlist(store, feed(about_reader=ABOUT), [["a", "b"]]) == ["a", "b"]
    assert (await rank_batch(store, plain, ["a", "b"], Llm(world, "K", "m")))["ranked"] == 1  # cleared since: only b has no score
    assert "Title a" not in world.sent[0][1]


async def test_the_first_score_stays_and_a_broken_batch_is_refused_whole(store):
    row = {"score": 0.9, "exploratory": 0, "reason": None}
    await store.save_judgments("t", "h", [{"id": "a", **row}])
    await store.save_judgments("t", "h", [{"id": "a", **row, "score": 0.2}])
    with pytest.raises(sqlite3.IntegrityError):
        await store.save_judgments("t", "h", [{"id": "b", **row}, {"id": "c", **row, "score": None}])
    assert [(r["post_id"], r["score"]) for r in await store.db.all("SELECT post_id, score FROM judgments")] == [("a", 0.9)]
