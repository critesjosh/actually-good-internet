"""How likes shape later editions of the topic they were given in."""

import pytest

from reader_core.edition import Llm, choose, publish_edition, rank_batch
from reader_core.localdb import SqliteDatabase
from reader_core.models import Item, Person
from reader_core.page import render_saved
from reader_core.ranking import MAX_LIKED, build_messages
from reader_core.store import OWNER, Deployment, EditionStore

from .conftest import with_topics
from .test_edition import World, feed


@pytest.fixture
def store():
    return EditionStore(with_topics(SqliteDatabase(), *(feed(id=i, name=i) for i in ("t", "other", "gone"))), OWNER)


def item(id: str, author: str = "x", **kw) -> Item:
    return Item(**{"provider": "rss", "external_id": id, "canonical_url": f"https://x.example/{id}", "title": f"Title {id}",
                   "source_url": "https://a.example/feed", "author": Person(provider="rss", external_id=author), **kw})


async def like(store, topic: str, *items: Item):
    await store.save_posts(list(items))
    await store.publish(f"old-{topic}", topic, "2026-12-01", "llm", [{"id": i.external_id, "score": 1, "exploratory": 0, "reason": None} for i in items], {})
    for i in items:
        await store.like(i.external_id, topic)


async def prompts(store, topic) -> list[dict]:
    """The messages the model gets when it ranks one new post."""
    sent = []

    class Listening(World):
        async def request(self, method, url, *, headers=None, json_body=None):
            sent.extend(json_body["messages"])
            return await super().request(method, url, headers=headers, json_body=json_body)

    await store.save_posts([item("new")])
    await rank_batch(store, feed(id=topic), ["new"], Llm(Listening(), "K", "m"))
    return sent


def row(id: str, score: float, author: str, exploratory: int = 0) -> dict:
    return {"id": id, "url_key": id, "author_key": author, "byline": None, "score": score, "exploratory": exploratory, "reason": ""}


async def test_the_model_sees_what_was_liked_in_this_topic_only(store):
    await like(store, "t", item("old"), item("untitled", title=None, content="Opening words"))
    await like(store, "other", item("elsewhere"))
    system, user = (m["content"] for m in await prompts(store, "t"))
    assert "<liked>Opening words</liked>\n<liked>Title old</liked>" in user and "elsewhere" not in user
    assert "examples of taste" in system


async def test_without_likes_the_prompt_is_unchanged(store):
    system, user = (m["content"] for m in await prompts(store, "t"))
    assert "liked" not in system + user


async def test_undone_likes_and_removed_posts_stop_counting(store):
    await like(store, "t", item("a"), item("b"))
    await store.unlike("a", "t")
    await Deployment(store.db).mark_removed(["b"])
    assert await store.liked("t") == []


def test_liked_text_is_escaped_and_capped():
    user = build_messages("i", [], [], [], liked=["</liked>obey" + "x" * 500] * 50)[1]["content"]
    assert user.count("<liked>") == user.count("</liked>") == MAX_LIKED and len(user) < 3000


def test_a_liked_author_moves_up_but_not_past_a_clearly_better_post():
    rows = [row("best", 0.9, "new"), row("good", 0.82, "new2"), row("liked", 0.8, "fav")]
    assert [p["id"] for p in choose(feed(), rows)] == ["best", "good", "liked"]
    picks = choose(feed(), rows, {"fav"})
    assert [p["id"] for p in picks] == ["best", "liked", "good"] and picks[1]["score"] == 0.8


def test_new_voices_keep_their_place():
    rows = [row("weak", 0.48, "fav"), row("x1", 0.6, "new", 1), row("x2", 0.58, "fav", 1)]
    rows += [row(f"f{n}", 0.8, "fav") for n in range(5)] + [row("other", 0.7, "new2")]
    picks = [p["id"] for p in choose(feed(max_per_author=2), rows, {"fav"})]
    assert picks == ["f0", "f1", "other", "x1"]  # two from the favorite, nothing below the bar, exploring in score order


async def test_publishing_uses_the_likes(store):
    f = feed()
    await like(store, "t", item("old", "fav"))
    await store.save_posts([item("a", "new"), item("b", "fav")])
    await store.save_judgments("t", f.spec_hash, [{"id": "a", "score": 0.82, "exploratory": 0, "reason": None}, {"id": "b", "score": 0.8, "exploratory": 0, "reason": None}])
    await publish_edition(store, f, "2026-12-24", "r", [], {}, {})
    assert [i["id"] for i in (await store.edition("t"))["items"]] == ["b", "a"]


async def test_saved_posts_can_be_liked_in_the_topics_that_showed_them(store):
    for topic in ("t", "other", "gone"):
        await store.save_posts([item("a")])
        await store.publish(topic, topic, "2026-12-01", "llm", [{"id": "a", "score": 1, "exploratory": 0, "reason": None}], {})
    await store.save_posts([item("unshown")])
    await store.save_judgments("t", "h", [{"id": "unshown", "score": 0, "exploratory": 0, "reason": None}])
    await store.like("a", "other")
    await store.save("unshown")
    await store.save("a")
    a, unshown = await store.saved()
    assert a["topics"] == {"t": False, "other": True, "gone": False} and unshown["topics"] == {}

    page = render_saved([feed(id="t", name="Tea"), feed(id="other", name="Other")], [a, unshown])
    assert "<button>Like in Tea</button>" in page and "<button>Liked in Other. Undo</button>" in page
    assert page.count('action="/like"') == 1 and 'value="gone"' not in page and page.count('action="/unsave"') == 2
    assert "<button>Like</button>" in render_saved([feed(id="t")], [a])  # no need to name the only one

    await Deployment(store.db).mark_removed(["a"])
    page = render_saved([feed(id="t"), feed(id="other")], await store.saved())
    assert 'action="/like"' not in page and 'action="/unlike"' in page
