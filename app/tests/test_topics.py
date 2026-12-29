"""Topics kept in the database, the form that edits them, and saved and liked posts."""

import re
import sqlite3
from datetime import timedelta

import pytest

from reader_core.feeds import FEEDS, FeedSpec
from reader_core.localdb import MIGRATIONS, SqliteDatabase
from reader_core.models import Item
from reader_core.page import render_edition, render_empty, render_suggestions, render_topics
from reader_core.store import OWNER, Deployment, EditionStore
from reader_core.topic_form import form_values, new_id, read_topic

from .conftest import with_topics

GOOD = {"name": "Gardens", "intention": "Grow food at home", "rss": "https://g.example/feed"}


@pytest.fixture
def store():
    return EditionStore(with_topics(SqliteDatabase()), OWNER)


async def test_a_new_database_has_no_topics():
    assert await EditionStore(SqliteDatabase(), OWNER).topics() == []


async def test_removed_topics_are_kept_apart(store):
    for f in FEEDS:
        await store.set_topic_removed(f.id, True)
    assert await store.topics() == [] and await store.topics(removed=True) == FEEDS


async def test_topics_keep_their_order_when_edited(store):
    first = (await store.topics())[0]
    await store.update_topic(first.model_copy(update={"name": "Agents"}))
    await store.add_topic(FeedSpec(id="new", name="New", intention="something new"))
    assert [t.name for t in await store.topics()] == ["Agents", "Philosophy", "Protocols", "New"]


async def test_a_new_topic_cannot_replace_one(store):
    first = (await store.topics())[0]
    assert not await store.add_topic(first.model_copy(update={"name": "Other"}))
    assert await store.add_topic(first)  # the same form sent twice
    assert await store.topics() == FEEDS


async def test_a_build_with_no_result_is_given_up_on(store, monkeypatch):
    await store.topics()
    assert await store.claim_build("philosophy", "one") and not await store.claim_build("philosophy", "two")
    monkeypatch.setattr("reader_core.store.BUILD_LIMIT", timedelta(seconds=-1))
    assert await store.active_build("philosophy") == "" and await store.claim_build("philosophy", "two")


async def test_the_live_database_carries_over(tmp_path):
    """A database made by the first version keeps its editions after the upgrade."""
    path = str(tmp_path / "live.sqlite")
    conn = sqlite3.connect(path)
    conn.executescript((MIGRATIONS / "0001_daily_editions.sql").read_text() + """
        INSERT INTO posts (id, provider, url, url_key, title, source, fetched_at) VALUES ('1', 'rss', 'https://x.example/1', 'x.example/1', 'Old', 's', 't');
        INSERT INTO editions VALUES ('e', 'philosophy', '2026-12-23', 't', 'llm', '{}');
        INSERT INTO edition_items VALUES ('e', 1, '1', 0, 0.9, 'why');
        PRAGMA user_version = 1;""")
    conn.close()
    store = EditionStore(SqliteDatabase(path), OWNER)
    topic = FEEDS[1]
    await store.add_topic(topic)
    item, = (await store.edition(topic.id))["items"]
    assert item["title"] == "Old" and item["saved_at"] is None


# --- saves ---

async def test_saving_and_removing(store):
    await store.save_posts([Item(provider="rss", external_id=i, canonical_url=f"https://x.example/{i}", title=i) for i in "abc"])
    await store.save_judgments("philosophy", "h", [{"id": i, "score": 0, "exploratory": 0, "reason": None} for i in "ab"])
    for i in ("a", "b", "a", "c", "unknown"):  # "c" never came up in a topic
        await store.save(i)
    assert [p["id"] for p in await store.saved()] == ["b", "a"]
    await store.unsave("b")
    assert [p["id"] for p in await store.saved()] == ["a"]


async def test_a_saved_post_removed_at_the_source_loses_its_text(store):
    await store.save_posts([Item(provider="bluesky", external_id="a", canonical_url="https://bsky.app/a", content="text")])
    await store.save_judgments("philosophy", "h", [{"id": "a", "score": 0, "exploratory": 0, "reason": None}])
    await store.save("a")
    await Deployment(store.db).mark_removed(["a"])
    saved, = await store.saved()
    assert saved["removed_at"] and not saved["body"]


# --- likes ---

async def test_a_like_belongs_to_the_topic_it_was_given_in(store):
    await store.save_posts([Item(provider="rss", external_id=i, canonical_url=f"https://x.example/{i}", title=i) for i in "ab"])
    pick = [{"id": "a", "score": 1, "exploratory": 0, "reason": None}]
    for f in ("philosophy", "protocols"):
        await store.publish(f, f, "2026-12-23", "llm", pick, {})
    for post_id, topic in (("a", "philosophy"), ("a", "philosophy"), ("a", "ai-agents"), ("b", "philosophy")):
        await store.like(post_id, topic)  # the last two were never shown there
    assert [(r["post_id"], r["feed_id"]) for r in await store.db.all("SELECT * FROM likes")] == [("a", "philosophy")]
    liked = {f: (await store.edition(f))["items"][0]["liked_at"] is not None for f in ("philosophy", "protocols")}
    assert liked == {"philosophy": True, "protocols": False}
    await store.unlike("a", "philosophy")
    assert await store.db.all("SELECT * FROM likes") == []


async def test_a_like_on_a_post_since_removed_can_still_be_undone(store):
    await store.save_posts([Item(provider="bluesky", external_id="a", canonical_url="https://bsky.app/a", content="text")])
    await store.publish("e", "philosophy", "2026-12-23", "llm", [{"id": "a", "score": 1, "exploratory": 0, "reason": None}], {})
    await store.like("a", "philosophy")
    await Deployment(store.db).mark_removed(["a"])
    page = render_edition(FEEDS, FEEDS[1], await store.edition("philosophy"))
    assert 'action="/unlike"' in page and 'action="/save"' not in page
    await store.unlike("a", "philosophy")
    assert 'class="actions"' not in render_edition(FEEDS, FEEDS[1], await store.edition("philosophy"))


# --- the form ---

@pytest.mark.parametrize("topic", FEEDS, ids=lambda f: f.id)
def test_saving_the_form_untouched_changes_nothing(topic):
    typed = {k: v.replace("\n", "\r\n") for k, v in form_values(topic).items()}  # as browsers send it
    assert read_topic(typed, topic.model_dump(), set()) == (topic, [])


def test_the_form_tidies_addresses_and_switches_off_empty_sources():
    topic, _ = read_topic({**GOOD, "rss": " g.example/feed \n\nhttps://g.example/feed"}, {"id": "g"}, set())
    assert [(s.type, s.value) for s in topic.sources] == [("rss", "https://g.example/feed")]


def test_settings_the_form_does_not_show_are_kept():
    old = FEEDS[0].model_copy(update={"edition_size": 9, "language": "de"})
    topic, _ = read_topic(GOOD, old.model_dump(), set())
    assert (topic.id, topic.edition_size, topic.language) == ("ai-agents", 9, "de")


@pytest.mark.parametrize("typed,stored", [("de", "de"), (" ES ", "es"), ("", "")])
def test_the_language_can_be_changed_or_left_open(typed, stored):
    assert read_topic({**GOOD, "language": typed}, {"id": "g"}, set())[0].language == stored


@pytest.mark.parametrize("change,problem", [
    ({"language": "Spanish"}, "use a two-letter code"),
    ({"name": ""}, "Name: this can’t be empty."),
    ({"name": "PHILOSOPHY"}, "already have a topic"),
    ({"rss": ""}, "Add at least one feed"),
    ({"rss": "not an address"}, "isn’t a web address"),
    ({"rss": "ftp://g.example/feed"}, "isn’t a web address"),
    ({"rss": "http://localhost/feed"}, "isn’t a public web address"),
    ({"rss": "\n".join(f"https://g.example/{n}" for n in range(41))}, "Feeds: use at most 40 lines."),
    ({"favorites": "https://other.example/feed"}, "isn’t in the Feeds list"),
    ({"focus": "x" * 101}, "at most 100 characters a line"),
])
def test_mistakes_are_explained(change, problem):
    topic, problems = read_topic({**GOOD, **change}, {"id": "g"}, {"Philosophy"})
    assert topic is None and any(problem in p for p in problems), problems


def test_ids_come_from_the_name():
    assert new_id("Café & Gardens!", set()) == "cafe-gardens"
    assert new_id("Café", {"cafe", "cafe-2"}) == "cafe-3"
    assert new_id("哲学", set()) == "topic"
    FeedSpec(id=new_id("x" * 80, {"x" * 36}), name="x", intention="xxx")


# --- the heading ---

def menus(page: str) -> dict[str, str]:
    """Each menu's button and its list."""
    return {re.sub(r"<[^>]+>", "", label): rows for label, rows in re.findall(r"<details class=\"menu[^>]*><summary[^>]*>(.*?)</summary><ul>(.*?)</ul>", page)}


def test_a_topics_title_is_a_menu_of_all_topics_too():
    page = render_empty(FEEDS, FEEDS[1], None)
    # The heading stays outside the button, where every screen reader finds it.
    assert f'<div class="title"><h1 class="caret">{FEEDS[1].name}</h1><details class="menu" name="menu"><summary aria-label="{FEEDS[1].name}, all topics">' in page
    found = menus(page)
    assert list(found) == ["Editions", "Settings", ""] and '<summary class="caret here">Editions' in page
    rows = found[""]
    assert found["Editions"] == rows
    assert re.findall(r'href="(.*?)"', rows) == [f"/f/{f.id}" for f in FEEDS] + ["/topics/new"]
    assert rows.count("aria-current") == 1 and f'href="/f/{FEEDS[1].id}" aria-current=page' in rows


def test_other_pages_keep_their_title_and_offer_the_topics_beside_it():
    page = render_topics(FEEDS, [])
    found = menus(page)
    assert list(found) == ["Editions", "Settings"] and "<h1>Topics</h1>" in page
    assert "aria-current" not in found["Editions"] + found["Settings"] and '<a href="/topics" aria-current=page>Topics</a>' in page
    assert re.findall(r'href="(.*?)"', found["Settings"]) == ["/people", "/profile"]


def test_pages_saved_as_files_only_link_to_each_other():
    page = render_suggestions(FEEDS, [], links={FEEDS[0].id: "a.html"})
    assert list(menus(page)) == ["Editions"] and re.findall(r'<a href="(.*?)"', page) == ["a.html"]
    assert not menus(render_suggestions(FEEDS, [], links={}))  # nothing to link to, so no empty menu
