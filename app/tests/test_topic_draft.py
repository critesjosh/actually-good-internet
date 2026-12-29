"""Turning a sentence into a filled-in topic form."""

import json

import pytest

from reader_core.openrouter import OPENROUTER_URL, Llm, NoAnswer
from reader_core.page import render_topic_form
from reader_core.topic_draft import MAX_SITES, draft_topic
from reader_core.topic_form import read_topic

from .conftest import FakeFetcher, json_resp

SENTENCE = "I want to grow food at home, but no product reviews"
DRAFT = {"name": "Growing food", "look_for": ["soil care"], "avoid": ["product reviews"], "searches": ["vegetable garden"], "sites": ["soil.example"], "web_searches": ["home gardening blog"], "hashtags": ["growyourown"], "communities": ["gardening"], "channels": ["@soil"], "language": "en"}


def model(content, status=200, budget=None):
    fetcher = FakeFetcher({OPENROUTER_URL: json_resp({"choices": [{"message": {"content": content}}]}, status)})
    return Llm(fetcher, "k", "m", budget)


async def test_a_draft_fills_the_form_and_keeps_the_sentence():
    llm = model(json.dumps(DRAFT))
    values, leads = await draft_topic(SENTENCE, llm)
    topic, problems = read_topic(values, {"id": "food"}, set())
    assert problems == [] and topic.intention == SENTENCE and topic.name == "Growing food"
    assert (topic.focus, topic.deprioritize, topic.listed("bluesky")) == (["soil care"], ["product reviews"], ["vegetable garden"])
    assert leads == {"sites": ["soil.example"], "web_searches": ["home gardening blog"], "hashtags": ["growyourown"], "communities": ["gardening"], "channels": ["@soil"]}
    assert {s.type for s in topic.sources} == {"bluesky"}  # a named site is no feed until it is checked
    assert llm.fetcher.calls[0][3]["messages"][-1]["content"] == SENTENCE


async def test_what_the_form_would_refuse_is_left_out():
    messy = {**DRAFT, "name": "n" * 200, "look_for": ["a\nb", "A b", "", 7, "x" * 101], "avoid": None, "searches": [f"q{n}" for n in range(20)], "sites": [f"s{n}.example" for n in range(50)]}
    values, leads = await draft_topic(SENTENCE, model(json.dumps(messy)))
    topic, problems = read_topic(values, {"id": "food"}, set())
    assert problems == [] and topic.focus == ["a b"] and topic.deprioritize == [] and len(topic.listed("bluesky")) == 8 and len(leads["sites"]) == MAX_SITES


@pytest.mark.parametrize("said,stored", [("es", "es"), (" PT ", "pt"), ("Spanish", "en"), (None, "en"), ('"><b>', "en")])
async def test_a_topic_searches_in_the_language_it_was_asked_for_in(said, stored):
    values, _ = await draft_topic(SENTENCE, model(json.dumps({**DRAFT, "language": said})))
    topic, problems = read_topic(values, {"id": "food"}, set())
    assert problems == [] and topic.language == stored
    assert f'aria-describedby="language-hint" value="{stored}"' in render_topic_form([], values)  # shown, to correct


async def test_the_log_never_quotes_the_sentence():
    llm = Llm(FakeFetcher({OPENROUTER_URL: json_resp({"error": {"flagged_input": SENTENCE}}, 403)}), "k", "m")
    with pytest.raises(NoAnswer) as failed:
        await draft_topic(SENTENCE, llm)
    assert str(failed.value) == "HTTP 403"


class NoBudget:
    async def reserve(self, tokens):
        return False


@pytest.mark.parametrize("llm", [
    model("not json"), model("[]"), model(None), model("{}"), model("{}", status=503), model(json.dumps(DRAFT), budget=NoBudget()),
], ids=["text", "list", "nothing", "empty", "down", "budget"])
async def test_no_usable_answer_is_a_failed_draft(llm):
    with pytest.raises(NoAnswer):
        await draft_topic(SENTENCE, llm)


async def test_a_dropped_connection_is_a_failed_draft():
    class Down:
        async def request(self, *a, **k):
            raise TimeoutError(SENTENCE)

    with pytest.raises(NoAnswer, match="^TimeoutError$"):
        await draft_topic(SENTENCE, Llm(Down(), "k", "m"))
