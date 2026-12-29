"""Topics, the profile, posts, judgments, editions, saves, likes, posts that weren't for the reader, and suggested feeds and people in SQLite (D1 in the Worker, sqlite3 locally).

Rows are written in bulk through json_each, so one source costs one statement
instead of one per post. Schema: spike/worker/migrations/.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import urlsplit

from .bluesky import profile_url
from .feedback import Change, apply_change, undo_change
from .feeds import FeedSpec, Source
from .limits import FREE_TOPICS, OWNER, PAID_TOPICS, in_turn, room_for_topic, take, today, topic_limit
from .models import Item
from .people import normalize_url, parse_page_links
from .profile import Profile
from .ranking import MAX_LIKED, MAX_LIKED_CHARS, NOT_FOR_ME
from .rss import RSS
from .text import html_to_text, site_of, tidy, url_key
from .topic_file import looks_private
from .topic_form import new_id

BODY_CHARS = 2000
SHOWN_EDITIONS = 7  # how many of a topic's editions the board shows
MAX_LINKS = 50  # links kept per post
LINKS_FROM_LAST = timedelta(days=30)  # how long a post's links can lead to a suggestion
LOOK_AGAIN_AFTER = timedelta(days=14)  # a site that had no feed, or no match
ACCOUNT_LASTS = timedelta(days=3)  # on the People page without Bluesky confirming that it may be shown
PERSON_AGAIN_AFTER = timedelta(days=30)  # someone who didn't match, or had too few posts
RETRY_AFTER = timedelta(days=3)  # a site that was down
BUILD_LIMIT = timedelta(minutes=30)  # a build with no result after this is taken for dead


class Database(Protocol):
    async def all(self, sql: str, *params) -> list[dict]: ...
    async def run(self, sql: str, *params) -> None: ...
    async def batch(self, statements: list[tuple]) -> None:
        """Run (sql, *params) tuples in order, all or none."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def exact_now() -> str:
    """To the microsecond, for telling which of two answers is the later one."""
    return datetime.now(timezone.utc).isoformat()


def _ago(span: timedelta) -> str:
    return (datetime.now(timezone.utc) - span).isoformat(timespec="seconds")


def outside_links(item: Item) -> list[str]:
    """Pages on other sites that a post links to, once each."""
    urls = [str(item.linked_url)] if item.linked_url else []
    urls += item.links
    if item.content_is_html:
        urls += parse_page_links(item.content or "", str(item.canonical_url)).anchors
    own = site_of(str(item.canonical_url))
    return [u for u in dict.fromkeys(urls) if len(u) <= 500 and site_of(u) not in (None, own)][:MAX_LINKS]


def item_to_row(item: Item) -> dict:
    link = item.author.primary_link if item.author else None
    # Parsing plain text as HTML would eat "<" and ">".
    title = (html_to_text if item.title_is_html else tidy)(item.title or "")
    body = (html_to_text if item.content_is_html else tidy)(item.content or "")
    return {
        "id": item.external_id,
        "provider": item.provider,
        "url": str(item.canonical_url),
        "url_key": url_key(str(item.canonical_url)),
        "title": " ".join(title.split())[:300] or None,
        "body": body[:BODY_CHARS],
        "published_at": item.published_at.astimezone(timezone.utc).isoformat() if item.published_at else None,
        "author_name": item.author.display_name if item.author else None,
        "author_key": item.author.external_id if item.author else None,
        "author_url": str(link.url) if link else None,
        "byline": item.byline,
        "linked_url": str(item.linked_url) if item.linked_url else None,
        "linked_title": item.linked_title,
        "source": item.source_url or "",
        "links": outside_links(item),
    }


_POST_COLUMNS = ["id", "provider", "url", "url_key", "title", "body", "published_at", "author_name", "author_key", "author_url", "byline", "linked_url", "linked_title", "source", "links"]

LEAST_SIZE = 1000  # what a new post counts for in the storage allowance. Its row, indexes and score take room too


def _size(row: dict) -> int:
    """Characters of a post as the database has it."""
    return sum(len(v if isinstance(v, str) else json.dumps(v, separators=(",", ":"))) for v in row.values() if v is not None)


_INSERT_RUN = """INSERT OR IGNORE INTO edition_runs
    (id, feed_id, edition_date, finished_at, state, prompt_tokens, completion_tokens, cost_usd, notes)"""


def _usage(usage: dict) -> tuple:
    return usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), usage.get("cost_usd", 0.0)


def _enabled(alias: str) -> str:
    """SQL for "this post's source is still in the topic". Takes _sources(feed) as its parameter."""
    return f"{alias}.source IN (SELECT value FROM json_each(?))"


def _sources(feed: FeedSpec) -> str:
    return json.dumps(feed.kept_as)


def run_key(run_id: str, feed_id: str) -> str:
    """ID of one topic's edition and run record within a Workflow run."""
    return f"{run_id}:{feed_id}"


# A row of `topics` whose build is still going. Takes _build_cutoff() as its parameter.
_BUILDING = """(build_id <> '' AND build_started_at > ?
    AND NOT EXISTS (SELECT 1 FROM edition_runs r WHERE r.id = topics.build_id || ':' || topics.id))"""


def _build_cutoff() -> str:
    return _ago(BUILD_LIMIT)


_ACCOUNT_PATH = re.compile(r"/(@|%40|(users?|u|profiles?|in|channel|c)/|profile\.php)", re.I)  # one account among many on that site


def author_of(post: dict) -> str | None:
    """Who wrote a post, as a key: an account, or a site and the name on the post.

    None for an unsigned post in a feed. The feed's own author may not have written it.
    """
    key = post["author_key"]
    if not key or key.startswith("did:"):
        return key
    return f"{key}#{post['byline']}" if post["byline"] else None


def writer_of(post: dict) -> str | None:
    """Who wrote a post, or for an unsigned one in a feed, the feed's own author."""
    return author_of(post) or post["author_key"]


def person_url(key: str, posts: list[dict]) -> str | None:
    """The page behind an ``author_of`` key. By DID on Bluesky: a handle can pass to someone else.

    For a feed's author it is the feed's home page, if their own posts are on that site. A feed can give
    any address as its home, such as someone's profile elsewhere, and then there is no link.
    """
    if key.startswith("did:"):
        return profile_url(key)
    home = key.split("#", 1)[0]
    mine = posts and site_of(home) and all(site_of(p["url"]) == site_of(home) and normalize_url(p["source"]) != home for p in posts)
    return home if mine and not _ACCOUNT_PATH.match(urlsplit(home).path) else None


# A row about a topic, by its `feed_id`, is this account's. Takes the account as its parameter.
_MINE = "feed_id IN (SELECT id FROM topics WHERE account = ?)"
# An edition of a topic showed post `p`, and it is still up. Takes the post, the topic and the account as its parameters.
_SHOWN = """p.id = ? AND p.removed_at IS NULL AND EXISTS (SELECT 1 FROM edition_items ei JOIN editions e ON e.id = ei.edition_id
    WHERE ei.post_id = p.id AND e.feed_id = ? AND e.feed_id IN (SELECT id FROM topics WHERE account = ?))"""


class EditionStore:
    """What one account can see and change.

    A topic of another account is like one that doesn't exist, whatever ID is asked for. The methods that take a
    whole topic, the ones for posts and those that record a run are for building editions, from topics that
    ``topics`` or ``topic`` gave.
    """

    def __init__(self, db: Database, account: str):
        if not account:
            raise ValueError("no account")
        self.db, self.account = db, account

    # --- topics ---

    async def topics(self, removed: bool = False) -> list[FeedSpec]:
        """Topics in the order they were added, or the removed ones."""
        rows = await self.db.all("SELECT spec, removed_at FROM topics WHERE account = ? ORDER BY rowid", self.account)
        return [FeedSpec.model_validate_json(r["spec"]) for r in rows if bool(r["removed_at"]) == removed]

    async def topic(self, topic_id: str) -> FeedSpec | None:
        rows = await self.db.all("SELECT spec FROM topics WHERE id = ? AND account = ? AND removed_at IS NULL", topic_id, self.account)
        return FeedSpec.model_validate_json(rows[0]["spec"]) if rows else None

    async def paused(self) -> set[str]:
        """The topics that get no editions, because the account has more than its plan allows: all but the first ones. That happens when a paid plan ends."""
        limit = await topic_limit(self.db, self.account)
        if limit is None:
            return set()
        return {r["id"] for r in await self.db.all("SELECT id FROM topics WHERE account = ? AND removed_at IS NULL ORDER BY rowid LIMIT -1 OFFSET ?", self.account, limit)}

    async def new_topic_id(self, name: str) -> str:
        """An ID for the topic's address. IDs are unique over all accounts, so they get a random part, except the
        owner's: “gardens-2” would tell someone that another account has “gardens”."""
        if self.account != OWNER or re.search(r"-[0-9a-f]{12}$", new_id(name, set())):  # one that looks like theirs could be taken
            return f"{new_id(name, set())[:27].strip('-')}-{uuid.uuid4().hex[:12]}"
        return new_id(name, {r["id"] for r in await self.db.all("SELECT id FROM topics WHERE account = ?", self.account)})

    async def add_topic(self, topic: FeedSpec) -> bool:
        """False if another topic has the ID, or the account has no room for more. Adding the same topic twice is fine."""
        spec, (room, *params) = topic.model_dump_json(), room_for_topic(self.account)
        await self.db.run(f"INSERT OR IGNORE INTO topics (id, account, spec, updated_at) SELECT ?, ?, ?, ? WHERE {room}", topic.id, self.account, spec, now_iso(), *params)
        return bool(await self.db.all("SELECT 1 AS x FROM topics WHERE id = ? AND account = ? AND spec = ? AND removed_at IS NULL", topic.id, self.account, spec))

    async def update_topic(self, topic: FeedSpec, was: FeedSpec | None = None) -> bool:
        """Replace a topic, if it is still ``was`` when that is given. Returns whether it did."""
        rows = await self.db.all("SELECT spec FROM topics WHERE id = ? AND account = ?", topic.id, self.account)
        if not rows or (was and FeedSpec.model_validate_json(rows[0]["spec"]) != was):
            return False
        return bool(await self.db.all("UPDATE topics SET spec = ?, updated_at = ? WHERE id = ? AND account = ? AND spec = ? RETURNING id",
                                      topic.model_dump_json(), now_iso(), topic.id, self.account, rows[0]["spec"]))

    async def set_topic_removed(self, topic_id: str, removed: bool) -> None:
        """Switch a topic off, or on again if there is room. Its editions and saved posts stay, but its RSS feed is off afterwards, and it is no longer on the public board."""
        room, *params = ("1",) if removed else room_for_topic(self.account)
        await self.db.batch([
            (f"UPDATE topics SET removed_at = CASE WHEN ? THEN ? END WHERE id = ? AND account = ? AND {room}", int(removed), now_iso(), topic_id, self.account, *params),
            (f"DELETE FROM feed_links WHERE feed_id = ? AND {_MINE}", topic_id, self.account),
            (f"UPDATE board_posts SET state = 'down', why = '', changed_at = ? WHERE feed_id = ? AND state IN ('live', 'waiting') AND {_MINE}", now_iso(), topic_id, self.account),
        ])

    async def active_build(self, topic_id: str) -> str:
        """The build started from the site that hasn't recorded a result yet, or ""."""
        rows = await self.db.all(f"SELECT build_id FROM topics WHERE id = ? AND account = ? AND {_BUILDING}", topic_id, self.account, _build_cutoff())
        return rows[0]["build_id"] if rows else ""

    async def claim_build(self, topic_id: str, run_id: str) -> bool:
        """Register a build, unless one is still running. One statement, so of two presses only one wins."""
        await self.db.run(
            f"UPDATE topics SET build_id = ?, build_started_at = ? WHERE id = ? AND account = ? AND NOT {_BUILDING}", run_id, now_iso(), topic_id, self.account, _build_cutoff()
        )
        return bool(await self.db.all("SELECT 1 AS x FROM topics WHERE id = ? AND account = ? AND build_id = ?", topic_id, self.account, run_id))

    async def forget_build(self, topic_id: str, run_id: str) -> None:
        await self.db.run("UPDATE topics SET build_id = '' WHERE id = ? AND account = ? AND build_id = ?", topic_id, self.account, run_id)

    # --- profile ---

    async def profile(self) -> Profile:
        """What the reader wrote about themselves. Empty until they do."""
        rows = await self.db.all("SELECT spec FROM profile WHERE account = ?", self.account)
        return Profile.model_validate_json(rows[0]["spec"]) if rows else Profile()

    async def with_profile(self, feed: FeedSpec) -> FeedSpec:
        """The topic as the ranking needs it, with the current profile filled in."""
        return feed.model_copy(update={"about_reader": (await self.profile()).text})

    async def save_profile(self, profile: Profile) -> None:
        """Replace the profile. An empty one leaves nothing stored, also not in what agents could undo."""
        if profile.text:
            change = ("INSERT OR REPLACE INTO profile (account, spec, updated_at) VALUES (?, ?, ?)", self.account, profile.model_dump_json(), now_iso())
        else:
            change = ("DELETE FROM profile WHERE account = ?", self.account)
        await self.db.batch([change, ("UPDATE agent_changes SET before = '', after = '' WHERE account = ? AND tool = 'update_profile'", self.account)])

    # --- saves ---

    async def save(self, post_id: str) -> bool:
        """Keep a post. Ones removed at the source are ignored, and ones that came up neither in the account's topics nor on the board in one it follows. Returns whether it is saved now."""
        if await self.post(post_id) or await self._on_followed_board(post_id):
            await self.db.run(
                "INSERT OR IGNORE INTO saves (account, post_id, saved_at) SELECT ?, id, ? FROM posts WHERE id = ? AND removed_at IS NULL", self.account, now_iso(), post_id
            )
        return bool(await self.db.all("SELECT 1 AS x FROM saves WHERE account = ? AND post_id = ?", self.account, post_id))

    async def unsave(self, post_id: str) -> None:
        await self.db.run("DELETE FROM saves WHERE account = ? AND post_id = ?", self.account, post_id)

    async def saved(self, limit: int = -1, offset: int = 0) -> list[dict]:
        """Saved posts, the latest saved first. All of them without a limit.

        ``topics`` maps each topic that showed the post, also removed ones, to whether it is liked there.
        """
        rows = await self.db.all(
            """SELECT p.*, s.saved_at, (SELECT json_group_object(t.feed_id, l.post_id IS NOT NULL) FROM
                   (SELECT DISTINCT e.feed_id FROM edition_items ei JOIN editions e ON e.id = ei.edition_id
                    WHERE ei.post_id = p.id AND e.feed_id IN (SELECT id FROM topics WHERE account = ?1)) t
                   LEFT JOIN likes l ON l.post_id = p.id AND l.feed_id = t.feed_id) AS topics
               FROM saves s JOIN posts p ON p.id = s.post_id WHERE s.account = ?1 ORDER BY s.saved_at DESC, s.rowid DESC LIMIT ?2 OFFSET ?3""", self.account, limit, offset,
        )
        return [{**r, "topics": {t: bool(liked) for t, liked in json.loads(r["topics"]).items()}} for r in rows]

    async def count_saved(self) -> int:
        return (await self.db.all("SELECT COUNT(*) AS n FROM saves s JOIN posts p ON p.id = s.post_id WHERE s.account = ?", self.account))[0]["n"]

    # --- likes ---

    async def like(self, post_id: str, feed_id: str) -> bool:
        """Note that a post was liked in a topic. Ignored unless one of its editions showed the post. Returns whether it is liked now."""
        await self.db.batch([
            (f"INSERT OR IGNORE INTO likes (post_id, feed_id, liked_at) SELECT p.id, ?, ? FROM posts p WHERE {_SHOWN}", feed_id, now_iso(), post_id, feed_id, self.account),
            (f"DELETE FROM not_for_me WHERE post_id = ?1 AND feed_id = ?2 AND {_MINE.replace('?', '?3')} AND EXISTS (SELECT 1 FROM likes WHERE post_id = ?1 AND feed_id = ?2)", post_id, feed_id, self.account),
        ])
        return bool(await self.db.all(f"SELECT 1 AS x FROM likes WHERE post_id = ? AND feed_id = ? AND {_MINE}", post_id, feed_id, self.account))

    async def unlike(self, post_id: str, feed_id: str) -> None:
        await self.db.run(f"DELETE FROM likes WHERE post_id = ? AND feed_id = ? AND {_MINE}", post_id, feed_id, self.account)

    async def liked(self, feed_id: str) -> list[dict]:
        """(title, body, author_key, byline) of posts liked in a topic, the latest first, without ones since removed."""
        return await self.db.all(
            """SELECT p.title, p.body, p.author_key, p.byline FROM likes l JOIN posts p ON p.id = l.post_id
               WHERE l.feed_id = ? AND p.removed_at IS NULL ORDER BY l.liked_at DESC, l.rowid DESC""", feed_id,
        )

    # --- not for me ---

    async def set_not_for_me(self, post_id: str, feed_id: str, why: str) -> bool:
        """Note why a post in a topic wasn't for the reader, one of NOT_FOR_ME. It replaces an earlier answer, or a like. Ignored
        unless one of the topic's editions showed the post. Returns whether that is the answer now."""
        if why not in NOT_FOR_ME:
            return False
        await self.db.batch([
            (f"INSERT OR REPLACE INTO not_for_me (post_id, feed_id, why, answered_at) SELECT p.id, ?, ?, ? FROM posts p WHERE {_SHOWN}", feed_id, why, now_iso(), post_id, feed_id, self.account),
            (f"DELETE FROM likes WHERE post_id = ?1 AND feed_id = ?2 AND {_MINE.replace('?', '?3')} AND EXISTS (SELECT 1 FROM not_for_me WHERE post_id = ?1 AND feed_id = ?2)", post_id, feed_id, self.account),
        ])
        return bool(await self.db.all(f"SELECT 1 AS x FROM not_for_me WHERE post_id = ? AND feed_id = ? AND why = ? AND {_MINE}", post_id, feed_id, why, self.account))

    async def undo_not_for_me(self, post_id: str, feed_id: str) -> None:
        await self.db.run(f"DELETE FROM not_for_me WHERE post_id = ? AND feed_id = ? AND {_MINE}", post_id, feed_id, self.account)

    async def not_for_me(self, feed_id: str) -> list[dict]:
        """(why, title, start of the body) of posts in a topic that weren't for the reader, the latest answer first and as many of each as the ranking uses, without ones since removed."""
        return await self.db.all(
            f"""SELECT why, title, body FROM (
                 SELECT n.why, p.title, substr(p.body, 1, ?) AS body, ROW_NUMBER() OVER (PARTITION BY n.why ORDER BY n.answered_at DESC, n.rowid DESC) AS nr
                 FROM not_for_me n JOIN posts p ON p.id = n.post_id WHERE n.{_MINE} AND n.feed_id = ? AND p.removed_at IS NULL) WHERE nr <= ? ORDER BY why, nr""",
            MAX_LIKED_CHARS + 1, self.account, feed_id, MAX_LIKED,
        )

    async def less_like_authors(self, feed_id: str) -> set[str]:
        """``writer_of`` whoever wrote the posts in a topic that the reader wants fewer of."""
        rows = await self.db.all(
            f"""SELECT DISTINCT p.author_key, p.byline FROM not_for_me n JOIN posts p ON p.id = n.post_id
               WHERE n.{_MINE} AND n.feed_id = ? AND n.why = 'less' AND p.author_key IS NOT NULL AND p.removed_at IS NULL""", self.account, feed_id,
        )
        return {writer_of(r) for r in rows}

    # --- suggested feeds ---

    async def linking_posts(self, feed: FeedSpec, limit: int = 1000) -> list[dict]:
        """Posts the model lately found good for a topic and that link to other sites, best first."""
        return await self.db.all(
            f"""SELECT p.id, p.source, p.author_key, p.links, g.score FROM judgments g JOIN posts p ON p.id = g.post_id
               WHERE g.feed_id = ? AND g.spec_hash = ? AND g.score >= CASE WHEN g.exploratory THEN ? ELSE ? END AND g.judged_at > ? AND p.removed_at IS NULL
                 AND p.links <> '[]' AND {_enabled("p")} ORDER BY g.score DESC, p.id LIMIT ?""",
            feed.id, feed.spec_hash, feed.min_exploratory_score, feed.min_score, _ago(LINKS_FROM_LAST), _sources(feed), limit,
        )

    async def known_suggestions(self, feed_id: str) -> list[dict]:
        """(site, feed_url, current) of every site looked at for a topic. ``current`` is 0 when it may be looked at again."""
        return await self.db.all(
            f"SELECT site, feed_url, checked_at > CASE state WHEN 'none' THEN ? WHEN 'failed' THEN ? ELSE '' END AS current FROM feed_suggestions WHERE feed_id = ? AND {_MINE}",
            _ago(LOOK_AGAIN_AFTER), _ago(RETRY_AFTER), feed_id, self.account,
        )

    async def count_followed(self, feed: FeedSpec, titles: list[str]) -> int:
        """How many of these titles are posts from the topic's own feeds."""
        rows = await self.db.all(
            """SELECT COUNT(DISTINCT title) AS n FROM posts WHERE title IN (SELECT value FROM json_each(?))
                 AND source IN (SELECT value FROM json_each(?))""", json.dumps(titles), json.dumps(feed.listed(RSS.name)),
        )
        return rows[0]["n"]

    async def save_suggestions(self, feed_id: str, rows: list[dict]) -> None:
        """Note what was found at each site. What the reader already decided stays."""
        if rows:
            await self.db.run(
                """INSERT INTO feed_suggestions (feed_id, site, state, feed_url, title, recent, latest_at, found_in, score, reason, checked_at)
                   SELECT ?, json_extract(value, '$.site'), json_extract(value, '$.state'), COALESCE(json_extract(value, '$.feed_url'), ''),
                          COALESCE(json_extract(value, '$.title'), ''), COALESCE(json_extract(value, '$.recent'), '[]'), json_extract(value, '$.latest_at'),
                          COALESCE(json_extract(value, '$.found_in'), '[]'), COALESCE(json_extract(value, '$.score'), 0), json_extract(value, '$.reason'), ?
                   FROM json_each(?) WHERE EXISTS (SELECT 1 FROM topics WHERE id = ? AND account = ?)
                   ON CONFLICT (feed_id, site) DO UPDATE SET state = excluded.state, feed_url = excluded.feed_url, title = excluded.title,
                       recent = excluded.recent, latest_at = excluded.latest_at, found_in = excluded.found_in, score = excluded.score,
                       reason = excluded.reason, checked_at = excluded.checked_at WHERE feed_suggestions.state IN ('none', 'failed')""",
                feed_id, now_iso(), json.dumps(rows), feed_id, self.account,
            )

    async def suggestions(self, state: str = "pending") -> list[dict]:
        """Suggested feeds in one state, best first, each with the posts that link to it."""
        rows = await self.db.all(f"SELECT * FROM feed_suggestions WHERE state = ? AND {_MINE} ORDER BY score DESC, site", state, self.account)
        posts = {p["id"]: p for p in await self.posts(list({i for r in rows for i in json.loads(r["found_in"])}))}
        return [{**r, "recent": json.loads(r["recent"]),
                 "found_in": [posts[i] for i in json.loads(r["found_in"]) if i in posts and not posts[i]["removed_at"]]} for r in rows]

    async def feeds_to_review(self, topics: list[FeedSpec]) -> list[dict]:
        """Suggested feeds of these topics, without ones since added by hand."""
        listed = {t.id: {url_key(u) for u in t.listed(RSS.name)} for t in topics}
        return [s for s in await self.suggestions() if s["feed_id"] in listed and url_key(s["feed_url"]) not in listed[s["feed_id"]]]

    async def suggestion(self, feed_id: str, site: str) -> dict | None:
        """A feed the reader can still decide on."""
        rows = await self.db.all(f"SELECT * FROM feed_suggestions WHERE feed_id = ? AND site = ? AND state IN ('pending', 'dismissed') AND {_MINE}", feed_id, site, self.account)
        return rows[0] if rows else None

    async def add_suggestion(self, feed_id: str, site: str) -> bool:
        """Put a suggested feed in its topic's own list. False if the list is full.

        Written only if nobody touched the topic since it was read, so it can't undo another edit made at the same moment.
        """
        state = None
        for _ in range(5):  # again only when that happened
            s = await self.suggestion(feed_id, site)
            if s is None or s["state"] != (state or s["state"]):
                return True  # never suggested, or decided already, perhaps in another tab just now
            state = s["state"]
            rows = await self.db.all("SELECT spec FROM topics WHERE id = ? AND account = ?", feed_id, self.account)
            if not rows:
                return False
            old = rows[0]["spec"]
            topic = FeedSpec.model_validate_json(old)
            listed, url = topic.listed(RSS.name), RSS.clean(s["feed_url"])
            if url not in listed:
                if len(listed) >= RSS.limit:
                    return False
                topic.sources.append(Source(type=RSS.name, value=url))
            new = topic.model_dump_json()
            await self.db.batch([
                ("UPDATE topics SET spec = ?, updated_at = ? WHERE id = ? AND account = ? AND spec = ?", new, now_iso(), feed_id, self.account, old),
                ("""UPDATE feed_suggestions SET state = 'added' WHERE feed_id = ?1 AND site = ?2 AND state = ?4
                      AND EXISTS (SELECT 1 FROM topics WHERE id = ?1 AND account = ?5 AND spec = ?3)""", feed_id, site, new, state, self.account),
            ])
        return await self.suggestion(feed_id, site) is None

    async def decide_suggestion(self, feed_id: str, site: str, state: str) -> bool:
        """Whether it was still there to decide on."""
        return bool(await self.db.all(f"UPDATE feed_suggestions SET state = ? WHERE feed_id = ? AND site = ? AND state NOT IN ('none', 'failed') AND {_MINE} RETURNING site", state, feed_id, site, self.account))

    # --- people ---

    async def good_authors(self, feed: FeedSpec) -> list[dict]:
        """Authors of posts the model found good for a topic, with the IDs of those posts, best first.

        Liked authors lead, then those with the most good posts.
        """
        rows = await self.db.all(
            f"""SELECT p.id, p.provider, p.source, p.author_key, p.byline, g.score FROM judgments g JOIN posts p ON p.id = g.post_id
               WHERE g.feed_id = ? AND g.spec_hash = ? AND g.score >= CASE WHEN g.exploratory THEN ? ELSE ? END AND p.removed_at IS NULL
                 AND p.author_key IS NOT NULL AND (p.byline IS NOT NULL OR p.author_key LIKE 'did:%') AND {_enabled("p")}
               ORDER BY g.score DESC, p.id LIMIT 1000""",
            feed.id, feed.spec_hash, feed.min_exploratory_score, feed.min_score, _sources(feed),
        )
        authors: dict[str, dict] = {}
        for r in rows:
            if not (key := author_of(r)):
                continue
            a = authors.setdefault(key, {**r, "key": key, "posts": [], "total": 0.0})
            a["posts"].append(r["id"])
            a["total"] += r["score"]
        liked = {author_of(r) for r in await self.liked(feed.id)}
        return sorted(authors.values(), key=lambda a: (a["key"] not in liked, -a["total"]))

    async def known_people(self, feed: FeedSpec) -> set[str]:
        """Keys of everyone the reader decided on, or that was suggested or lately found not to match for the topic as it is now.

        Not of someone suggested whose posts changed since: they are judged again.
        """
        rows = await self.db.all(
            "SELECT * FROM people WHERE feed_id = ? AND (state IN ('saved', 'dismissed') OR spec_hash = ? AND (state = 'pending' OR checked_at > ?))",
            feed.id, feed.topic_hash, _ago(PERSON_AGAIN_AFTER),
        )
        return {r["person_key"] for r in await self._with_posts(rows) if r["intact"] or r["state"] != "pending"}

    async def _with_posts(self, people: list[dict]) -> list[dict]:
        """``people`` with the posts behind them that are still up and still theirs: a feed can correct who wrote one.

        ``intact`` is whether that is all of them. If not, the reason may speak of a post that isn't theirs.
        """
        posts = {p["id"]: p for p in await self.posts(list({i for r in people for i in json.loads(r["posts"])}))}
        out = [{**r, "judged": len(json.loads(r["posts"])), "posts": [p for i in json.loads(r["posts"]) if (p := posts.get(i)) and not p["removed_at"] and author_of(p) == r["person_key"]]} for r in people]
        return [{**r, "intact": 0 < len(r["posts"]) == r["judged"]} for r in out]

    async def save_people(self, feed: FeedSpec, rows: list[dict], seen: str | None = None) -> bool:
        """Note who was looked at, with their profiles as of ``seen``. What the reader already decided stays, someone found to have
        opted out after ``seen`` stays hidden, and a run that began before the topic changed adds nothing: then this is False."""
        now = await self.db.all("SELECT spec FROM topics WHERE id = ?", feed.id)
        if now and FeedSpec.model_validate_json(now[0]["spec"]).topic_hash != feed.topic_hash:
            return False
        spec = now[0]["spec"] if now else ""
        if rows:
            await self.db.run(
                """INSERT INTO people (feed_id, person_key, state, name, posts, score, reason, spec_hash, checked_at, hidden)
                   SELECT ?1, json_extract(value, '$.person_key'), json_extract(value, '$.state'), COALESCE(json_extract(value, '$.name'), ''),
                          COALESCE(json_extract(value, '$.posts'), '[]'), COALESCE(json_extract(value, '$.score'), 0), json_extract(value, '$.reason'), ?2, COALESCE(since, ?3), since IS NOT NULL OR COALESCE(json_extract(value, '$.hidden'), 0)
                   FROM (SELECT value, (SELECT MAX(h.checked_at) FROM people h WHERE h.person_key = json_extract(value, '$.person_key') AND h.hidden AND h.checked_at > ?3) AS since  -- when they were found to have opted out, in any topic, if after ?3
                         FROM json_each(?4)) WHERE ?5 = '' OR EXISTS (SELECT 1 FROM topics WHERE id = ?1 AND spec = ?5)  -- still the topic checked above
                   ON CONFLICT (feed_id, person_key) DO UPDATE SET state = excluded.state, name = excluded.name, posts = excluded.posts,
                       score = excluded.score, reason = excluded.reason, spec_hash = excluded.spec_hash, checked_at = MAX(people.checked_at, excluded.checked_at),
                       hidden = CASE WHEN excluded.state = 'none' THEN MAX(people.hidden, excluded.hidden) ELSE excluded.hidden END  -- only a later look at the profile can clear it
                       WHERE people.state NOT IN ('saved', 'dismissed')""",
                feed.id, feed.topic_hash, seen or exact_now(), json.dumps(rows), spec,
            )
        return True

    async def people(self, state: str = "pending") -> list[dict]:
        """People in one state, best first, each with the posts that back them. Someone isn't suggested while
        any of those posts is gone or no longer theirs, until they are judged again.

        Left out while Bluesky hasn't lately confirmed that their account exists and may be shown elsewhere.
        """
        rows = await self.db.all(
            f"SELECT * FROM people WHERE state = ? AND hidden = 0 AND (person_key NOT LIKE 'did:%' OR checked_at > ?) AND {_MINE} ORDER BY score DESC, person_key",
            state, _ago(ACCOUNT_LASTS), self.account,
        )
        out = [{**r, "url": person_url(r["person_key"], r["posts"]), "followed": not r["person_key"].startswith("did:")} for r in await self._with_posts(rows)]
        return [p for p in out if p["intact"] or state != "pending"]

    async def decide_person(self, feed_id: str, person_key: str, state: str) -> bool:
        """Save, dismiss or bring back. Someone brought back after the topic changed is judged again before they show up.

        Returns whether they were still there to decide on.
        """
        return bool(await self.db.all(f"UPDATE people SET state = ? WHERE feed_id = ? AND person_key = ? AND state <> 'none' AND {_MINE} RETURNING person_key", state, feed_id, person_key, self.account))

    # --- changes proposed from feedback ---

    async def propose(self, feed_id: str, comment: str, changes: list[Change]) -> None:
        """Keep changes for the reader to decide on, leaving out ones already waiting."""
        rows = [{"id": uuid.uuid4().hex, "field": c.field, "old": c.old, "new": c.new, "why": c.why} for c in changes]
        await self.db.run(
            """INSERT INTO topic_changes (id, feed_id, comment, field, old, new, why, created_at)
               SELECT json_extract(value, '$.id'), ?1, ?2, json_extract(value, '$.field'), json_extract(value, '$.old'),
                      json_extract(value, '$.new'), json_extract(value, '$.why'), ?3 FROM json_each(?4)
               WHERE EXISTS (SELECT 1 FROM topics WHERE id = ?1 AND account = ?5) AND NOT EXISTS (SELECT 1 FROM topic_changes c WHERE c.feed_id = ?1 AND c.state = 'pending' AND c.field = json_extract(value, '$.field')
                                   AND c.old = json_extract(value, '$.old') AND c.new = json_extract(value, '$.new')) ORDER BY key""",
            feed_id, comment, now_iso(), json.dumps(rows), self.account,
        )

    async def changes(self, feed_id: str) -> list[dict]:
        """Everything proposed for a topic: what is waiting first, then the latest decided."""
        return await self.db.all(
            f"SELECT * FROM topic_changes WHERE feed_id = ? AND {_MINE} ORDER BY state <> 'pending', decided_at DESC, created_at DESC, rowid", feed_id, self.account
        )

    async def change(self, feed_id: str, change_id: str, state: str) -> dict | None:
        rows = await self.db.all(f"SELECT * FROM topic_changes WHERE id = ? AND feed_id = ? AND state = ? AND {_MINE}", change_id, feed_id, state, self.account)
        return rows[0] if rows else None

    async def dismiss_change(self, feed_id: str, change_id: str) -> None:
        await self.db.run(f"UPDATE topic_changes SET state = 'dismissed', decided_at = ? WHERE id = ? AND feed_id = ? AND state = 'pending' AND {_MINE}", now_iso(), change_id, feed_id, self.account)

    async def accept_change(self, feed_id: str, change_id: str, new: str) -> list[str]:
        """Make a proposed change, with ``new`` as the reader left it. Returns what is in the way, if anything."""
        return await self._decide(feed_id, change_id, "pending", "accepted", new)

    async def undo_change(self, feed_id: str, change_id: str) -> list[str]:
        """Take an accepted change back. Returns what is in the way, if anything."""
        return await self._decide(feed_id, change_id, "accepted", "undone")

    async def _built_on(self, change: dict) -> dict | None:
        """The latest change accepted after this one, and not undone, that is about one of the same lines."""
        rows = await self.db.all(
            "SELECT old, new FROM topic_changes WHERE feed_id = ? AND field = ? AND state = 'accepted' AND accepted_nr > ? ORDER BY accepted_nr DESC",
            change["feed_id"], change["field"], change["accepted_nr"],
        )
        lines = {change["old"].casefold(), change["new"].casefold()} - {""}
        return next((r for r in rows if lines & {r["old"].casefold(), r["new"].casefold()}), None)

    async def _decide(self, feed_id: str, change_id: str, before: str, after: str, new: str = "") -> list[str]:
        for _ in range(5):  # again only when the topic was edited at the same moment
            rows = await self.db.all(
                """SELECT c.*, t.spec FROM topic_changes c JOIN topics t ON t.id = c.feed_id
                   WHERE c.id = ? AND c.feed_id = ? AND c.state = ? AND t.removed_at IS NULL AND t.account = ?""", change_id, feed_id, before, self.account,
            )
            if not rows:
                return []  # decided already, or never proposed
            r = rows[0]
            topic = FeedSpec.model_validate_json(r["spec"])
            done = Change(r["field"], r["old"], r["new"], r["why"], r["position"])
            if after == "accepted":
                if r["new"] and not new.strip():  # emptying the box must not turn a swap into a removal
                    return ["Write what to put there, or dismiss this one."]
                changed, done, problems = apply_change(topic, Change(done.field, done.old, new, done.why))
            else:
                if later := await self._built_on(r):
                    return [f"A later change to “{later['old'] or later['new']}” is about the same line. Undo that first."]
                changed, problems = undo_change(topic, done)
            if changed is None:
                return problems
            spec = changed.model_dump_json()
            await self.db.batch([  # both or neither: each only if nobody touched the topic since it was read
                ("""UPDATE topic_changes SET state = ?1, decided_at = ?2, old = ?3, new = ?4, position = ?5,
                        accepted_nr = CASE ?1 WHEN 'accepted' THEN (SELECT MAX(accepted_nr) + 1 FROM topic_changes) ELSE accepted_nr END
                    WHERE id = ?6 AND state = ?7 AND EXISTS (SELECT 1 FROM topics WHERE id = ?8 AND spec = ?9)""",
                 after, now_iso(), done.old, done.new, done.position, change_id, before, feed_id, r["spec"]),
                ("UPDATE topics SET spec = ?1, updated_at = ?2 WHERE id = ?3 AND spec = ?4 AND EXISTS (SELECT 1 FROM topic_changes WHERE id = ?5 AND state = ?6 AND new = ?7)",
                 spec, now_iso(), feed_id, r["spec"], change_id, after, done.new),
            ])
            if not await self.db.all("SELECT 1 AS x FROM topic_changes WHERE id = ? AND state = ?", change_id, before):
                return []
        return ["The topic is being changed somewhere else right now. Try again."]

    # --- posts ---

    async def save_posts(self, items: list[Item]) -> bool:
        """Insert or refresh posts, so an edited post shows its current text. False if there was no room today for the new ones.

        A post marked removed stays removed: this copy may have been fetched
        before the check that found it gone.
        """
        rows = [item_to_row(i) for i in items]
        there_is_room = True
        if rows and self.account != OWNER:
            sizes = " + ".join(f"length(coalesce({c}, ''))" for c in _POST_COLUMNS)
            known = {r["id"]: r["size"] for r in await self.db.all(f"SELECT id, {sizes} AS size FROM posts WHERE id IN (SELECT value FROM json_each(?))", json.dumps([r["id"] for r in rows]))}
            grows = {r["id"]: _size(r) - known[r["id"]] if r["id"] in known else max(_size(r), LEAST_SIZE) for r in rows}
            more = sum(max(0, n) for n in grows.values())
            if more and not await take(self.db, self.account, "storage", more // 1000 + 1):
                there_is_room, rows = False, [r for r in rows if r["id"] in known and grows[r["id"]] <= 0]
        if not rows:
            return there_is_room
        cols = ", ".join(_POST_COLUMNS)
        picks = ", ".join(f"json_extract(value, '$.{c}')" for c in _POST_COLUMNS)
        updates = ", ".join(f"{c} = excluded.{c}" for c in _POST_COLUMNS if c != "id")
        await self.db.run(
            f"INSERT INTO posts ({cols}, fetched_at) SELECT {picks}, ? FROM json_each(?) WHERE true "
            f"ON CONFLICT (id) DO UPDATE SET {updates}, fetched_at = excluded.fetched_at "
            "WHERE posts.removed_at IS NULL",
            now_iso(), json.dumps(rows),
        )
        return there_is_room

    async def posts(self, ids: list[str]) -> list[dict]:
        """Rows in the order asked for; unknown IDs are skipped."""
        return await self.db.all(
            "SELECT p.* FROM json_each(?) j JOIN posts p ON p.id = j.value ORDER BY j.key", json.dumps(ids)
        )

    async def post(self, post_id: str) -> dict | None:
        """A post that came up in one of the account's topics, or that it saved. Not just any: that would show what others read."""
        rows = await self.db.all(
            """SELECT p.* FROM posts p WHERE p.id = ?1 AND (
                 EXISTS (SELECT 1 FROM saves WHERE account = ?2 AND post_id = ?1)
                 OR EXISTS (SELECT 1 FROM judgments WHERE post_id = ?1 AND feed_id IN (SELECT id FROM topics WHERE account = ?2))
                 OR EXISTS (SELECT 1 FROM edition_items ei JOIN editions e ON e.id = ei.edition_id JOIN topics t ON t.id = e.feed_id WHERE ei.post_id = ?1 AND t.account = ?2))""",
            post_id, self.account,
        )
        return rows[0] if rows else None

    async def _on_followed_board(self, post_id: str) -> bool:
        """Whether the board shows the post now in a topic the account follows there. Only for saving it: agents don't get to read the board."""
        rows = await self.db.all(
            """SELECT p.source FROM posts p WHERE p.id = ? AND EXISTS (
                 SELECT 1 FROM edition_items ei JOIN editions e ON e.id = ei.edition_id JOIN board_posts b ON b.feed_id = e.feed_id AND b.state = 'live'
                 JOIN topics t ON t.id = b.feed_id AND t.removed_at IS NULL JOIN board_names n ON n.account = t.account AND n.blocked = 0
                 JOIN board_subscriptions s ON s.post_id = b.id AND s.account = ? WHERE ei.post_id = p.id
                 AND (SELECT COUNT(*) FROM editions newer WHERE newer.feed_id = e.feed_id AND newer.edition_date > e.edition_date) < ?)""", post_id, self.account, SHOWN_EDITIONS,
        )
        return bool(rows) and not looks_private(rows[0]["source"])

    async def unseen(self, feed: FeedSpec, ids: list[str]) -> list[dict]:
        """(id, url_key, provider, source, body) of posts this feed has neither ranked nor shown, in the order given.

        A page already ranked under another source counts as ranked, unless that source is now off.
        """
        return await self.db.all(
            f"""SELECT p.id, p.url_key, p.provider, p.source, p.body FROM json_each(?) j JOIN posts p ON p.id = j.value
               WHERE p.removed_at IS NULL
                 AND NOT EXISTS (SELECT 1 FROM posts q JOIN judgments g ON g.post_id = q.id
                                 WHERE q.url_key = p.url_key AND g.feed_id = ? AND g.spec_hash = ?
                                   AND (q.id = p.id OR {_enabled("q")}))
                 AND p.url_key NOT IN (SELECT s.url_key FROM edition_items ei JOIN editions e ON e.id = ei.edition_id
                                       JOIN posts s ON s.id = ei.post_id WHERE e.feed_id = ?)
               ORDER BY j.key""",
            json.dumps(ids), feed.id, feed.spec_hash, _sources(feed), feed.id,
        )

    # --- judgments ---

    async def save_judgments(self, feed_id: str, spec_hash: str, rows: list[dict], model: str = "", prompt: str = "") -> None:
        """Keep the scores of newly ranked posts, and which model and prompt gave them.

        A post already scored for the same topic and profile keeps its score, also when the model has changed since.
        """
        await self.db.run(
            """INSERT INTO judgments (feed_id, spec_hash, post_id, score, exploratory, reason, judged_at, model, prompt)
               SELECT ?, ?, json_extract(value, '$.id'), json_extract(value, '$.score'),
                      json_extract(value, '$.exploratory'), json_extract(value, '$.reason'), ?, ?, ? FROM json_each(?) WHERE true
               ON CONFLICT (feed_id, spec_hash, post_id) DO NOTHING""",
            feed_id, spec_hash, now_iso(), model, prompt, json.dumps(rows),
        )

    async def ranked_unshown(self, feed: FeedSpec, min_score: float, limit: int = 300) -> list[dict]:
        """Best judged posts this feed hasn't shown yet, including ones left over from
        earlier days, but not from sources that are now off."""
        return await self.db.all(
            f"""SELECT p.id, p.url_key, p.author_key, p.byline, g.score, g.exploratory, g.reason
               FROM judgments g JOIN posts p ON p.id = g.post_id
               WHERE g.feed_id = ? AND g.spec_hash = ? AND g.score >= ? AND p.removed_at IS NULL AND {_enabled("p")}
                 AND p.url_key NOT IN (SELECT s.url_key FROM edition_items ei JOIN editions e ON e.id = ei.edition_id
                                       JOIN posts s ON s.id = ei.post_id WHERE e.feed_id = ?)
               ORDER BY g.score DESC, p.published_at DESC, p.id LIMIT ?""",
            feed.id, feed.spec_hash, min_score, _sources(feed), feed.id, limit,
        )

    # --- editions ---

    async def has_edition(self, feed_id: str, day: str) -> bool:
        return bool(await self.db.all("SELECT 1 AS x FROM editions WHERE feed_id = ? AND edition_date = ?", feed_id, day))

    async def publish(self, run_id: str, feed_id: str, day: str, ranker: str, picks: list[dict], notes: dict, usage: dict | None = None) -> bool:
        """Write the edition, its items and the run record together, or none of them.

        The run's ID is also the edition's. Safe to retry: a published edition
        never changes. Returns False when another run already published this day.
        """
        usage = usage or {}
        await self.db.batch([
            ("INSERT OR IGNORE INTO editions (id, feed_id, edition_date, published_at, ranker, notes) VALUES (?, ?, ?, ?, ?, ?)",
             run_id, feed_id, day, now_iso(), ranker, json.dumps(notes)),
            ("""INSERT INTO edition_items (edition_id, rank, post_id, exploratory, score, reason)
                SELECT ?1, key + 1, json_extract(value, '$.id'), json_extract(value, '$.exploratory'),
                       json_extract(value, '$.score'), json_extract(value, '$.reason') FROM json_each(?2)
                WHERE EXISTS (SELECT 1 FROM editions WHERE id = ?1)
                  AND NOT EXISTS (SELECT 1 FROM edition_items WHERE edition_id = ?1)""",
             run_id, json.dumps(picks)),
            (f"""{_INSERT_RUN} SELECT ?1, ?2, ?3, ?4,
                       CASE WHEN EXISTS (SELECT 1 FROM editions WHERE id = ?1) THEN 'published' ELSE 'already_published' END,
                       ?5, ?6, ?7, ?8""",
             run_id, feed_id, day, now_iso(), *_usage(usage), json.dumps(notes)),
        ])
        return (await self.run(run_id))["state"] == "published"

    async def edition(self, feed_id: str, day: str | None = None) -> dict | None:
        """One day's edition with its posts, or the latest one."""
        rows = await self.db.all(
            """SELECT * FROM editions WHERE feed_id = ?1 AND (?2 = '' OR edition_date = ?2)
               AND feed_id IN (SELECT id FROM topics WHERE account = ?3) ORDER BY edition_date DESC LIMIT 1""", feed_id, day or "", self.account,
        )
        if not rows:
            return None
        ed = dict(rows[0])
        ed["notes"] = json.loads(ed["notes"])
        ed["items"] = await self.db.all(
            """SELECT ei.rank, ei.exploratory, ei.reason, p.*, s.saved_at, l.liked_at, n.why AS not_for_me FROM edition_items ei JOIN posts p ON p.id = ei.post_id
               LEFT JOIN saves s ON s.post_id = p.id AND s.account = ? LEFT JOIN likes l ON l.post_id = p.id AND l.feed_id = ?
               LEFT JOIN not_for_me n ON n.post_id = p.id AND n.feed_id = ? WHERE ei.edition_id = ? ORDER BY ei.rank""", self.account, feed_id, feed_id, ed["id"],
        )
        return ed

    async def latest_days(self) -> dict[str, str]:
        """The date of each topic's latest edition."""
        return {r["feed_id"]: r["day"] for r in await self.db.all(f"SELECT feed_id, MAX(edition_date) AS day FROM editions WHERE {_MINE} GROUP BY feed_id", self.account)}

    async def first_day(self) -> str | None:
        """The date of the account's first edition, of whichever topic."""
        return (await self.db.all(f"SELECT MIN(edition_date) AS day FROM editions WHERE {_MINE}", self.account))[0]["day"]

    async def latest_items(self, feed_id: str, editions: int) -> list[dict]:
        """Posts of the last few editions, newest edition first, with when theirs came out."""
        return await self.db.all(
            f"""SELECT p.*, e.published_at AS edition_at FROM (SELECT * FROM editions WHERE feed_id = ? AND {_MINE} ORDER BY edition_date DESC LIMIT ?) e
               JOIN edition_items ei ON ei.edition_id = e.id JOIN posts p ON p.id = ei.post_id ORDER BY e.edition_date DESC, ei.rank""", feed_id, self.account, editions,
        )

    # --- feed links ---

    async def feed_token(self, feed_id: str) -> str | None:
        """The secret part of the address of a topic's RSS feed. None while it is off."""
        rows = await self.db.all(f"SELECT token FROM feed_links WHERE feed_id = ? AND {_MINE}", feed_id, self.account)
        return rows[0]["token"] if rows else None

    async def set_feed_token(self, feed_id: str, token: str | None) -> None:
        """Turn the feed on at a new address, or off. An earlier address stops working either way."""
        if token is None:
            await self.db.run(f"DELETE FROM feed_links WHERE feed_id = ? AND {_MINE}", feed_id, self.account)
        else:
            await self.db.run("INSERT OR REPLACE INTO feed_links (feed_id, token, created_at) SELECT id, ?, ? FROM topics WHERE id = ? AND account = ?", token, now_iso(), feed_id, self.account)

    async def neighbours(self, feed_id: str, day: str) -> tuple[str | None, str | None]:
        """Dates of the editions just before and after this one."""
        rows = await self.db.all(
            """SELECT (SELECT MAX(edition_date) FROM editions WHERE feed_id = t.id AND edition_date < ?2) AS older,
                      (SELECT MIN(edition_date) FROM editions WHERE feed_id = t.id AND edition_date > ?2) AS newer
               FROM topics t WHERE t.id = ?1 AND t.account = ?3""",
            feed_id, day, self.account,
        )
        return (rows[0]["older"], rows[0]["newer"]) if rows else (None, None)

    # --- runs ---

    async def save_run(self, run_id: str, feed_id: str, day: str, state: str, usage: dict, notes: dict) -> None:
        """Record a run that published nothing. `publish` records the others."""
        await self.db.run(
            f"{_INSERT_RUN} VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
            run_id, feed_id, day, now_iso(), state, *_usage(usage), json.dumps(notes),
        )

    async def run(self, run_id: str) -> dict | None:
        """A finished run, with the ranker and size of the edition it published, if any."""
        rows = await self.db.all(
            """SELECT r.*, e.ranker, (SELECT COUNT(*) FROM edition_items ei WHERE ei.edition_id = r.id) AS items
               FROM edition_runs r LEFT JOIN editions e ON e.id = r.id WHERE r.id = ?""", run_id,
        )
        return rows[0] if rows else None

    async def last_run(self, feed_id: str) -> dict | None:
        rows = await self.db.all(f"SELECT * FROM edition_runs WHERE feed_id = ? AND {_MINE} ORDER BY finished_at DESC LIMIT 1", feed_id, self.account)
        return {**rows[0], "notes": json.loads(rows[0]["notes"])} if rows else None


class Deployment:
    """What concerns every account at once. For the daily run and for finding out whose request it is, never for a page."""

    def __init__(self, db: Database):
        self.db = db

    # --- first run ---

    async def access_aud(self) -> str | None:
        """The Access application chosen on the first-run page."""
        rows = await self.db.all("SELECT access_aud FROM setup")
        return rows[0]["access_aud"] if rows else None

    async def choose_access(self, aud: str) -> None:
        """Tie the reader to this Access application. Only the first choice counts."""
        await self.db.run("INSERT OR IGNORE INTO setup (id, access_aud, created_at) VALUES (1, ?, ?)", aud, now_iso())

    # --- accounts ---

    async def account_of(self, user_id: str) -> str:
        """The account of someone who signed in: the owner's for the one login that claimed it, else one of their own."""
        return OWNER if user_id == await self.owner_login() else user_id

    async def owner_login(self) -> str | None:
        rows = await self.db.all("SELECT user_id FROM owner_login")
        return rows[0]["user_id"] if rows else None

    async def claim_owner(self, user_id: str) -> bool:
        """Give the owner's account to this login. Only the first can have it, and only while it has no topics to lose sight of and is no customer at Stripe, since the owner couldn't cancel a plan."""
        await self.db.batch([
            ("""INSERT OR IGNORE INTO owner_login (id, user_id, created_at)
                SELECT 1, ?, ? WHERE NOT EXISTS (SELECT 1 FROM topics WHERE account = ?)
                                   AND NOT EXISTS (SELECT 1 FROM billing WHERE account = ?)""", user_id, now_iso(), user_id, user_id),
            # Someone who wrote a profile before this keeps it, unless the owner's account has one.
            ("UPDATE OR IGNORE profile SET account = ? WHERE account = (SELECT user_id FROM owner_login WHERE user_id = ?)", OWNER, user_id),
        ])
        return await self.owner_login() == user_id

    async def topics(self, account: str | None = None) -> list[tuple[str, str]]:
        """The account and the ID of every topic that gets editions, in the order they get them. All of them, or one account's. Leaves out the same ones as ``EditionStore.paused``."""
        rows = await self.db.all(
            """SELECT t.account, t.id, t.paid
                 FROM (SELECT account, EXISTS (SELECT 1 FROM paid_plan p WHERE p.account = topics.account) AS paid, id, rowid AS added, ROW_NUMBER() OVER (PARTITION BY account ORDER BY rowid) AS place FROM topics WHERE removed_at IS NULL AND (? IS NULL OR account = ?)) t
                 LEFT JOIN account_limits l ON l.account = t.account
                WHERE t.account = ? OR t.place <= COALESCE(l.topics, CASE WHEN t.paid THEN ? ELSE ? END) ORDER BY t.added""", account, account, OWNER, PAID_TOPICS, FREE_TOPICS,
        )
        return in_turn([(r["account"], r["id"]) for r in rows], today(), frozenset(r["account"] for r in rows if r["paid"]))

    async def of_token(self, token: str) -> tuple[str, str] | None:
        """The account and the topic ID behind the secret address of an RSS feed."""
        rows = await self.db.all("SELECT t.account, t.id FROM feed_links l JOIN topics t ON t.id = l.feed_id WHERE l.token = ? AND t.removed_at IS NULL", token)
        return (rows[0]["account"], rows[0]["id"]) if rows else None

    # --- upkeep of posts and people ---

    async def posts_to_check(self, provider: str, limit: int = 1000) -> list[str]:
        """Posts from one provider that are in an edition, might enter one or back a suggested person, longest unchecked first."""
        rows = await self.db.all(
            """SELECT p.id FROM posts p WHERE p.provider = ? AND p.removed_at IS NULL
                 AND (EXISTS (SELECT 1 FROM edition_items ei WHERE ei.post_id = p.id)
                      OR EXISTS (SELECT 1 FROM judgments g WHERE g.post_id = p.id AND g.score > 0)
                      OR p.id IN (SELECT j.value FROM people pp, json_each(pp.posts) j))
               ORDER BY p.checked_at, p.fetched_at DESC, p.id LIMIT ?""", provider, limit,
        )
        return [r["id"] for r in rows]

    async def mark_checked(self, ids: list[str]) -> None:
        await self.db.run("UPDATE posts SET checked_at = ? WHERE id IN (SELECT value FROM json_each(?))", now_iso(), json.dumps(ids))

    async def mark_removed(self, ids: list[str]) -> None:
        """Forget the text of posts that are gone at the source; editions show a placeholder."""
        if ids:
            await self.db.run(
                """UPDATE posts SET removed_at = ?, title = NULL, body = '', author_name = NULL, author_url = NULL, byline = NULL,
                       linked_url = NULL, linked_title = NULL, links = '[]' WHERE id IN (SELECT value FROM json_each(?))""",
                now_iso(), json.dumps(ids),
            )

    async def listed_accounts(self) -> list[str]:
        """DIDs of everyone on the People page who was found on Bluesky."""
        return [r["person_key"] for r in await self.db.all("SELECT DISTINCT person_key FROM people WHERE state <> 'none' AND person_key LIKE 'did:%' ORDER BY person_key")]

    async def update_accounts(self, rows: list[dict]) -> None:
        """Take over ``hidden`` and ``name`` for each account, in every topic, unless a later answer than the one ``seen`` then is already in."""
        await self.db.run(
            """UPDATE people SET hidden = json_extract(j.value, '$.hidden'), checked_at = json_extract(j.value, '$.seen'),
                      name = COALESCE(json_extract(j.value, '$.name'), name)
               FROM json_each(?) j WHERE people.person_key = json_extract(j.value, '$.person_key') AND people.state <> 'none'
                 AND people.checked_at <= json_extract(j.value, '$.seen')""",
            json.dumps(rows),
        )
