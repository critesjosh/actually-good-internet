"""Telling people that they can connect their own AI: the public page, and the hint with the first editions."""

import base64
import hashlib
import re

import pytest

from reader_core.agent_log import PER_DAY, PER_DAY_OF
from reader_core.agent_tools import TOOLS
from reader_core.localdb import SqliteDatabase
from reader_core.page import HAS_LOGIN, render_edition
from reader_core.your_ai_page import COPY_SCRIPT

from .conftest import with_topics
from .test_entry import SIGNED_IN, entry, get
from .test_home_page import login  # noqa: F401
from .test_public_pages import CONTACT, NoDatabase

FEED = entry.FeedSpec(id="space", name="Space", intention="Space news")
OTHER = entry.FeedSpec(id="bread", name="Bread", intention="Sourdough")
EDITION = {"items": [], "edition_date": "2026-12-29", "ranker": "llm", "notes": {}}


async def test_it_opens_without_a_sign_in_or_the_database(login):  # noqa: F811
    status, headers, body = await get("/your-ai", DB=NoDatabase(), LOGIN=object(), CONTACT_EMAIL=CONTACT)
    assert status == 200 and re.search(r'<code id="address">https://[^/<]+/mcp</code>', body)
    assert f"{PER_DAY} changes a day" in body and f"{PER_DAY_OF['create_topic']} new topics" in body
    links = set(re.findall(r'href="(/[^"]*)"', body))
    assert links == {"/", "/board", "/sign-in", "/sign-up", "/privacy"}  # nothing that needs a sign-in
    script = base64.b64encode(hashlib.sha256(COPY_SCRIPT.encode()).digest()).decode()
    assert f"'sha256-{script}'" in headers[b"content-security-policy"].decode() and f"<script>{COPY_SCRIPT}</script>" in body


async def test_without_the_public_pages_it_does_not_link_to_them(login):  # noqa: F811
    status, _, body = await get("/your-ai", DB=NoDatabase(), LOGIN=object(), CONTACT_EMAIL="")
    assert status == 200 and not {"/board", "/privacy"} & set(re.findall(r'href="(/[^"]*)"', body)) and "public board" not in body


async def test_a_reader_without_a_login_does_not_have_it():
    assert (await get("/your-ai", CONTACT_EMAIL=CONTACT))[0] == 404


def test_what_it_says_an_agent_cannot_do_is_still_true():
    assert not [name for name in TOOLS if re.search("remove|delete|board|subscribe|rss|account|plan", name)]


@pytest.mark.parametrize("has_login, first, shown", [(True, True, True), (True, False, False), (False, True, False)])
def test_the_hint_comes_only_with_the_first_editions(has_login, first, shown):
    was = HAS_LOGIN.set(has_login)
    try:
        assert ('<aside class="tip">' in render_edition([FEED], FEED, EDITION, first=first)) == shown
    finally:
        HAS_LOGIN.reset(was)


async def test_the_first_editions_are_those_of_the_accounts_first_day(monkeypatch):
    db = with_topics(SqliteDatabase(), FEED, OTHER)
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    for feed, day in (("space", "2026-12-28"), ("space", "2026-12-29"), ("bread", "2026-12-29")):
        await db.run("INSERT INTO editions (id, feed_id, edition_date, published_at, ranker) VALUES (?, ?, ?, '', 'llm')", feed + day, feed, day)
    seen = []
    monkeypatch.setattr(entry, "render_edition", lambda *args, first, **_: seen.append(first) or "")
    for path in ("/f/space/2026-12-28", "/f/space", "/f/bread"):
        assert (await get(path, SIGNED_IN))[0] == 200
    assert seen == [True, False, False]  # a later topic's first edition doesn't bring it back
