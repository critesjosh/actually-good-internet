"""The shared formats: written down as they are, and what the app stores fits them."""

import json
from functools import partial
from pathlib import Path

import pytest

from reader_core import edition, openrouter, ranking
from reader_core.edition import PROMPT_ID, Llm, prompt_id, rank_batch
from reader_core.feedback import Change
from reader_core.feeds import FeedSpec
from reader_core.formats import FORMATS, Edition, EditionItem, Score, TopicChange, schemas

from .test_edition import World, feed, post, run, store  # noqa: F401  (store is a fixture)

WRITTEN_DOWN = Path(__file__).parents[3] / "docs" / "formats.schema.json"


@pytest.mark.skipif(not WRITTEN_DOWN.exists(), reason="only in the original repository")
def test_the_written_down_formats_match_the_code():
    assert json.loads(WRITTEN_DOWN.read_text(encoding="utf-8")) == schemas(), (
        "A shared format changed. If something that reads the old shape would break, raise its version in FORMATS. "
        "Then, in src: uv run python -m reader_core.formats > ../../../docs/formats.schema.json")


def test_the_profile_is_not_part_of_the_topic_format():
    assert "about_reader" not in json.dumps(schemas())


def fits(model, row: dict):
    """The row as the model, with no column missing or left out and no value converted."""
    assert set(row) == set(model.model_fields)
    return model.model_validate(row, strict=True)


async def test_what_a_run_stores_fits_the_formats(store):
    f = feed()
    await run(store, f, World())
    scores = [fits(Score, r) for r in await store.db.all("SELECT * FROM judgments")]
    assert len(scores) == 45 and {(s.model, s.prompt) for s in scores} == {("m", PROMPT_ID)}
    [ed] = await store.db.all("SELECT * FROM editions")
    items = await store.db.all("SELECT * FROM edition_items ORDER BY rank")
    assert len([fits(EditionItem, i) for i in items]) == 15
    fits(Edition, {**ed, "notes": json.loads(ed["notes"]), "items": items})
    await store.propose("t", "more on testing", [Change("focus", "", "testing", "asked for")])
    [change] = await store.changes("t")
    assert fits(TopicChange, change).state == "pending"
    assert await store.accept_change("t", change["id"], "testing") == []
    assert [fits(TopicChange, c).state for c in await store.changes("t")] == ["accepted"]


@pytest.mark.parametrize("version", [{}, {"version": 1}])  # the first topics were saved without one
async def test_a_version_1_topic_is_read_as_version_2_and_keeps_its_scores(store, version):
    f = feed()
    spec = {k: v for k, v in f.model_dump(mode="json").items() if k != "version"} | version | {
        "sources": ["rss", "bluesky"], "rss": ["https://a.example/feed", "https://b.example/feed"], "favorites": ["https://b.example/feed"], "bluesky_queries": ["", "agent evals", "https://b.example/feed"]}
    await store.db.run("UPDATE topics SET spec = ? WHERE id = 't'", json.dumps(spec))
    [topic] = await store.topics()
    assert topic.version == 2 and topic.spec_hash == f.spec_hash
    assert [(s.type, s.value, s.favorite) for s in topic.sources] == [
        ("rss", "https://a.example/feed", False), ("rss", "https://b.example/feed", True), ("bluesky", "agent evals", False), ("bluesky", "https://b.example/feed", False)]
    assert FeedSpec.model_validate_json(topic.model_dump_json()) == topic
    assert FORMATS["topic"][0] == FeedSpec.model_fields["version"].default


async def test_a_score_keeps_the_model_that_gave_it(store):
    await store.save_posts([post("a"), post("b")])
    await rank_batch(store, feed(), ["a"], Llm(World(), "K", "old"))
    await rank_batch(store, feed(), ["a", "b"], Llm(World(), "K", "new"))
    assert {r["post_id"]: r["model"] for r in await store.db.all("SELECT * FROM judgments")} == {"a": "old", "b": "new"}


async def test_scores_from_before_this_was_kept_are_left_blank(store):
    await store.db.run("INSERT INTO judgments (feed_id, spec_hash, post_id, score, judged_at) VALUES ('t', 'h', 'a', 0.5, '')")  # as the previous Worker writes it
    [row] = await store.db.all("SELECT * FROM judgments")
    assert (Score.model_validate(row).model, row["prompt"]) == ("", "")


def test_the_prompt_id_is_written_down():
    """So the commit with the wording behind a stored score can be found: git log -S <id>. Put the new ID here when it changes."""
    assert PROMPT_ID == "4295bc98274d"


@pytest.mark.parametrize("module, name", [
    *((ranking, n) for n in ("SYSTEM_PROMPT", "LIKES_PROMPT", "PROFILE_PROMPT", "MAX_TITLE_CHARS", "MAX_INTENT_CHARS", "MAX_TERM_CHARS", "MAX_TERMS",
                             "MAX_LIKED", "MAX_LIKED_CHARS", "MAX_ABOUT_CHARS", "COMPLETION_TOKENS_PER_ITEM")),
    (edition, "RANK_CHARS"), (edition, "BATCH_SIZE"),
])
def test_the_prompt_id_changes_with_the_instructions_and_every_limit(monkeypatch, module, name):
    value = getattr(module, name)
    monkeypatch.setattr(module, name, value + (" More." if isinstance(value, str) else -1))
    assert prompt_id() != PROMPT_ID


def test_the_prompt_id_changes_with_the_cap_on_a_whole_post(monkeypatch):
    monkeypatch.setattr(edition, "build_messages", partial(ranking.build_messages, max_chars=ranking.MAX_CONTENT_CHARS - 1))
    assert prompt_id() != PROMPT_ID


def test_the_prompt_id_changes_with_the_settings_sent_along(monkeypatch):
    real = openrouter.request_body
    monkeypatch.setattr(edition, "request_body", lambda *a: {**real(*a), "temperature": 1})
    assert prompt_id() != PROMPT_ID
