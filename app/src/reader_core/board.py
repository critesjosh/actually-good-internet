"""The public board: topics that people chose to post, for anyone to read, follow or copy.

This is the one place where something of one account is shown to others. It shows a topic only while its post is live,
and as it was when it was last checked (board_check.py), never the topic itself. Editions are read here too, without posts
from feeds that look private. Whoever posts is known by the name they picked, and by nothing else.
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta

from .board_check import NAMES, OTHER, check_topic
from .feeds import FeedSpec
from .limits import HOUSE, OWNER, room_to_subscribe
from .openrouter import Llm, NoAnswer
from .store import SHOWN_EDITIONS, Database, _ago, now_iso
from .topic_file import looks_private, maybe_private
from .topic_form import new_id, version_of
from .web_app import APP_NAME

PER_PAGE = 30
COPIES_FOR = timedelta(days=30)  # how long subscribers can still copy a topic that its poster took down
REPORTS_TO_HIDE = 3  # from different accounts, after which it waits for the owner of the reader
MIN_NAME, MAX_NAME = 2, 40
MAX_REASON = 500
_RESERVED = {"admin", "administrator", "moderator", "support", "staff", "owner", "agi"}
_EMAIL = re.compile(r"\S@\S+\.\S")
NOT_CHECKED = "The AI check couldn’t run after a change. It is tried again with the next edition."
CHANGED_AGAIN = "It was edited while a version that didn’t pass was being checked. It is checked again with the next edition."


@dataclass(frozen=True)
class Posted:
    """A topic on the board, or one that was."""

    id: str
    feed_id: str
    account: str
    state: str
    topic: FeedSpec | None  # as it was last checked, which may not have gone well. None when it is gone
    approved: FeedSpec | None  # as it last was on the board. All that anyone else may see or copy
    checked: str
    category: str
    why: str
    by: str
    subscribers: int
    posted_at: str
    changed_at: str
    latest: str | None  # day of its latest edition
    blocked: bool = False
    held: bool = False  # enough people reported it, and the owner of the reader hasn't decided yet

    @property
    def live(self) -> bool:
        return self.state == "live"

    @property
    def can_copy(self) -> bool:
        """For anyone while it is live, and for its subscribers for a while after its poster took it down."""
        return self.approved is not None and not self.blocked and not self.held and (self.live or self.state == "down" and self.changed_at > _ago(COPIES_FOR))


_SELECT = """SELECT b.*, t.account, COALESCE(n.name, '') AS by, COALESCE(n.blocked, 0) AS blocked,
        (SELECT COUNT(*) FROM board_reports r WHERE r.post_id = b.id AND r.handled = 0) AS reports,
        (SELECT COUNT(*) FROM board_subscriptions s WHERE s.post_id = b.id) AS subscribers,
        (SELECT MAX(edition_date) FROM editions e WHERE e.feed_id = b.feed_id) AS latest
    FROM board_posts b JOIN topics t ON t.id = b.feed_id LEFT JOIN board_names n ON n.account = t.account"""
_LIVE = "b.state = 'live' AND t.removed_at IS NULL AND n.blocked = 0"


def _posted(r: dict) -> Posted:
    topic, approved = (FeedSpec.model_validate_json(r[k]) if r[k] else None for k in ("spec", "approved"))
    return Posted(r["id"], r["feed_id"], r["account"], r["state"], topic, approved, r["checked"], r["category"] if r["category"] in NAMES else OTHER, r["why"],
                  r["by"], r["subscribers"], r["posted_at"], r["changed_at"], r["latest"], bool(r["blocked"]), r["reports"] >= REPORTS_TO_HIDE)


def name_key(name: str) -> str:
    """Names with the same key look too much alike for two people to have them."""
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold() if c.isalnum())


def read_name(text: str) -> tuple[str, str]:
    """A display name as it will be shown, and what is wrong with it, if anything."""
    name = " ".join(text.split())
    if not MIN_NAME <= len(name) <= MAX_NAME or len(name_key(name)) < MIN_NAME:
        return name, f"Name: use {MIN_NAME} to {MAX_NAME} letters or digits."
    if any(unicodedata.category(c)[0] == "C" for c in name):  # such as marks that turn the text around it
        return name, "Name: it has characters that can’t be shown."
    if _EMAIL.search(name):
        return name, "Name: leave out email addresses, since everyone can see it."
    if name_key(name) in _RESERVED | {name_key(APP_NAME)}:
        return name, "Name: that one is taken."
    return name, ""


class Board:
    """The board, for whoever asks. Methods that take an account act for that person."""

    def __init__(self, db: Database):
        self.db = db

    # --- names ---

    async def name_of(self, account: str) -> tuple[str, bool]:
        """What someone posts under, or "", and whether they are blocked from posting."""
        rows = await self.db.all("SELECT name, blocked FROM board_names WHERE account = ?", account)
        return (rows[0]["name"], bool(rows[0]["blocked"])) if rows else ("", False)

    async def free(self, account: str, name: str) -> bool:
        return not await self.db.all("SELECT 1 AS x FROM board_names WHERE name_key = ? AND account <> ?", name_key(name), account)

    async def set_name(self, account: str, name: str) -> bool:
        """False if someone else has it."""
        await self.db.run(
            """INSERT INTO board_names (account, name, name_key, updated_at) SELECT ?1, ?2, ?3, ?4
               WHERE NOT EXISTS (SELECT 1 FROM board_names WHERE name_key = ?3 AND account <> ?1)
               ON CONFLICT (account) DO UPDATE SET name = excluded.name, name_key = excluded.name_key, updated_at = excluded.updated_at""",
            account, name, name_key(name), now_iso(),
        )
        return (await self.name_of(account))[0] == name

    # --- reading ---

    async def browse(self, category: str = "", words: str = "", by: str = "", newest: bool = False, page: int = 1) -> tuple[list[Posted], bool]:
        """A page of the board, and whether there is more: the most followed first, or the newest."""
        where, params = [_LIVE], []
        if category:
            where.append("b.category = ?")
            params.append(category)
        if by:
            where.append("n.name_key = ?")
            params.append(name_key(by))
        for word in words.split()[:5]:  # with instr, since D1 takes only short LIKE patterns
            where.append("instr(lower(json_extract(b.spec, '$.name') || ' ' || json_extract(b.spec, '$.intention') || ' ' || json_extract(b.spec, '$.focus')), lower(?)) > 0")
            params.append(word.lower())  # SQLite's own lower() leaves accented letters as they are
        order = "b.posted_at DESC, b.id" if newest else "subscribers DESC, b.posted_at DESC, b.id"
        rows = await self.db.all(f"{_SELECT} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?", *params, PER_PAGE + 1, (page - 1) * PER_PAGE)
        return [_posted(r) for r in rows[:PER_PAGE]], len(rows) > PER_PAGE

    async def to_start_with(self, account: str, limit: int) -> list[Posted]:
        """Topics to show someone who has nothing to read yet: one of each category in turn, the app's own first, in the order they were put up, and then the most followed. Only ones with an edition."""
        rows = await self.db.all(
            f"{_SELECT} WHERE {_LIVE} AND t.account <> ? AND latest IS NOT NULL ORDER BY t.account = ? DESC, CASE WHEN t.account = ? THEN -t.rowid ELSE subscribers END DESC, b.posted_at DESC, b.id LIMIT 100", account, HOUSE, HOUSE)
        seen: Counter[str] = Counter()
        turns = []
        for post in map(_posted, rows):
            turns.append((seen[post.category], post))
            seen[post.category] += 1
        return [post for _, post in sorted(turns, key=lambda t: t[0])[:limit]]

    async def categories(self) -> list[str]:
        """Those with something in them, in the order of NAMES."""
        there = {r["category"] for r in await self.db.all(
            f"SELECT DISTINCT b.category FROM board_posts b JOIN topics t ON t.id = b.feed_id JOIN board_names n ON n.account = t.account WHERE {_LIVE}")}
        return [c for c in NAMES if c in there]

    async def post(self, post_id: str) -> Posted | None:
        """A topic that is on the board now."""
        rows = await self.db.all(f"{_SELECT} WHERE b.id = ? AND {_LIVE}", post_id)
        return _posted(rows[0]) if rows else None

    async def edition(self, post: Posted, day: str | None = None, reader: str = "") -> dict | None:
        """One of its last few editions, or the latest, with the days around it. ``reader`` is whose saved posts to mark."""
        editions = await self.db.all("SELECT id, edition_date, ranker FROM editions WHERE feed_id = ? ORDER BY edition_date DESC LIMIT ?", post.feed_id, SHOWN_EDITIONS)
        n = next((n for n, e in enumerate(editions) if day in (None, e["edition_date"])), None)
        if n is None:
            return None
        items = await self.db.all(
            """SELECT ei.rank, ei.exploratory, ei.reason, p.*, s.saved_at FROM edition_items ei JOIN posts p ON p.id = ei.post_id
               LEFT JOIN saves s ON s.post_id = p.id AND s.account = ? WHERE ei.edition_id = ? ORDER BY ei.rank""", reader, editions[n]["id"],
        )
        return {
            "edition_date": editions[n]["edition_date"], "ranker": editions[n]["ranker"], "items": [i for i in items if not looks_private(i["source"])],
            "older": editions[n + 1]["edition_date"] if n + 1 < len(editions) else None, "newer": editions[n - 1]["edition_date"] if n else None,
        }

    # --- posting ---

    async def of_topic(self, account: str, topic_id: str) -> Posted | None:
        """The post of someone's own topic, in whatever state."""
        rows = await self.db.all(f"{_SELECT} WHERE b.feed_id = ? AND t.account = ?", topic_id, account)
        return _posted(rows[0]) if rows else None

    async def posts_of(self, account: str) -> dict[str, str]:
        """The state of each posted topic of someone, by the topic's ID."""
        return {r["feed_id"]: r["state"] for r in await self.db.all("SELECT feed_id, state FROM board_posts WHERE feed_id IN (SELECT id FROM topics WHERE account = ?)", account)}

    async def put(self, account: str, topic: FeedSpec, clear: bool, category: str, why: str) -> str | None:
        """Post a topic that was just checked, and return its state. None if it isn't as it was checked any more, or can't be posted.

        One that enough people reported stays off the board until the owner of the reader decides, however often it is posted.
        """
        stored = await self._stored(account, topic)
        if stored is None:
            return None
        await self.db.run(
            f"""INSERT INTO board_posts (id, feed_id, state, spec, approved, checked, category, why, posted_at, changed_at)
                SELECT ?1, t.id, ?2, t.spec, CASE ?2 WHEN 'live' THEN t.spec ELSE '' END, ?3, ?4, ?5, ?6, ?6 FROM topics t JOIN board_names n ON n.account = t.account AND n.blocked = 0
                WHERE t.id = ?7 AND t.account = ?8 AND t.spec = ?9 AND t.removed_at IS NULL
                ON CONFLICT (feed_id) DO UPDATE SET state = CASE WHEN {_REPORTED} THEN 'waiting' ELSE excluded.state END, spec = excluded.spec, checked = excluded.checked,
                    approved = CASE WHEN excluded.state = 'live' AND NOT {_REPORTED} THEN excluded.spec ELSE board_posts.approved END,
                    category = excluded.category, why = excluded.why, posted_at = CASE WHEN board_posts.state = 'live' THEN board_posts.posted_at ELSE excluded.posted_at END, changed_at = excluded.changed_at
                WHERE board_posts.state <> 'refused'""",
            f"{new_id(topic.name, set())}-{uuid.uuid4().hex[:8]}", "live" if clear else "waiting", version_of(topic), category, "" if clear else why, now_iso(),
            topic.id, account, stored,
        )
        now = await self.of_topic(account, topic.id)
        return now.state if now and now.checked == version_of(topic) and now.state in ("live", "waiting") else None

    async def _stored(self, account: str, topic: FeedSpec) -> str | None:
        """The text that the topic is stored as, if it still is what it was. An older format reads the same but is other text."""
        rows = await self.db.all("SELECT spec FROM topics WHERE id = ? AND account = ? AND removed_at IS NULL", topic.id, account)
        return rows[0]["spec"] if rows and version_of(FeedSpec.model_validate_json(rows[0]["spec"])) == version_of(topic) else None

    async def take_down(self, account: str, topic_id: str, copies: bool = True, why: str = "") -> None:
        """Take someone's own topic off the board. Without ``copies``, also its subscribers can't copy it any more."""
        await self.db.run(
            """UPDATE board_posts SET state = CASE state WHEN 'refused' THEN state ELSE 'down' END, why = ?1, changed_at = CASE WHEN state IN ('live', 'waiting') THEN ?2 ELSE changed_at END,
                      spec = CASE WHEN ?4 THEN spec ELSE '' END, approved = CASE WHEN ?4 THEN approved ELSE '' END WHERE feed_id = ?3 AND state <> 'refused' AND feed_id IN (SELECT id FROM topics WHERE account = ?5)""",
            why, now_iso(), topic_id, int(copies), account,
        )

    async def recheck(self, account: str, topic: FeedSpec, llm: Llm | None) -> None:
        """Before an edition is built: if a posted topic was edited since it was checked, check it again.

        What doesn't pass goes off the board before the edition with the new wishes comes out. While the model answers, the topic
        can be edited again and another build can check that. Then a yes says nothing about the newest version, so it changes nothing.
        A no still takes it off, because this build's edition comes from what didn't pass, and the next build checks again.
        """
        post = await self.of_topic(account, topic.id)
        if post is None or post.state not in ("live", "waiting") or post.checked == version_of(topic):
            return
        if private := maybe_private(topic):
            why = f"It now has a feed that looks private ({', '.join(private)}). Take that out, then post it again."
            await self.db.run("UPDATE board_posts SET state = 'down', why = ?, changed_at = ? WHERE id = ? AND state IN ('live', 'waiting')", why, now_iso(), post.id)
            return
        checked, stored = version_of(topic), await self._stored(account, topic)
        before = (await self.db.all("SELECT spec, checked FROM board_posts WHERE id = ?", post.id) or [{"spec": "", "checked": ""}])[0]
        try:
            if llm is None:
                raise NoAnswer("no OpenRouter key")
            latest = await self.edition(post)
            verdict = await check_topic(topic, post.by, latest["items"] if latest else [], llm)
            clear, category, why = verdict.clear, verdict.category, verdict.why
        except NoAnswer as exc:
            print(f"checking {topic.id} for the board failed: {exc}")
            clear, category, why, checked = False, post.category, NOT_CHECKED, ""
        update = (
            f"""UPDATE board_posts SET state = CASE WHEN ?1 AND NOT {_REPORTED} THEN 'live' ELSE 'waiting' END, spec = ?2, approved = CASE WHEN ?1 AND NOT {_REPORTED} THEN ?2 ELSE approved END, checked = ?3, category = ?4,
                       why = CASE WHEN ?1 AND state = 'waiting' AND {_REPORTED} THEN why WHEN ?1 THEN '' ELSE ?5 END, changed_at = ?6 
                WHERE id = ?7 AND state IN ('live', 'waiting') AND spec = ?8 AND checked = ?9 AND EXISTS (SELECT 1 FROM topics t WHERE t.id = feed_id AND t.spec = ?10)""",
            int(clear), topic.model_dump_json(), checked, category, why, now_iso(), post.id, before["spec"], before["checked"], stored or "",
        )
        too_late = ("UPDATE board_posts SET state = 'waiting', checked = '', why = ?, changed_at = ? WHERE id = ? AND state = 'live'", CHANGED_AGAIN, now_iso(), post.id)
        await self.db.batch([update] if clear else [update, too_late])

    # --- following ---

    async def subscribe(self, account: str, post_id: str) -> bool:
        """False if there is no room, or nothing there to follow. Nobody follows their own."""
        room, *params = room_to_subscribe(account)
        await self.db.run(
            f"INSERT OR IGNORE INTO board_subscriptions (account, post_id, subscribed_at) SELECT ?, b.id, ? FROM board_posts b JOIN topics t ON t.id = b.feed_id JOIN board_names n ON n.account = t.account "
            f"WHERE b.id = ? AND {_LIVE} AND t.account <> ? AND {room}", account, now_iso(), post_id, account, *params,
        )
        return await self.follows(account, post_id)

    async def unsubscribe(self, account: str, post_id: str) -> None:
        await self.db.run("DELETE FROM board_subscriptions WHERE account = ? AND post_id = ?", account, post_id)

    async def follows(self, account: str, post_id: str) -> bool:
        return bool(await self.db.all("SELECT 1 AS x FROM board_subscriptions WHERE account = ? AND post_id = ?", account, post_id))

    async def followed(self, account: str) -> list[tuple[str, str]]:
        """The ID and the name of every topic that someone follows and that is on the board now, for the menu."""
        rows = await self.db.all(
            f"""SELECT b.id, json_extract(b.spec, '$.name') AS name FROM board_subscriptions s JOIN board_posts b ON b.id = s.post_id JOIN topics t ON t.id = b.feed_id
                JOIN board_names n ON n.account = t.account WHERE s.account = ? AND {_LIVE} ORDER BY s.subscribed_at, s.rowid""", account)
        return [(r["id"], r["name"]) for r in rows]

    async def subscriptions(self, account: str) -> list[tuple[str, Posted | None]]:
        """Everything someone follows, also what is off the board now. None for a topic that was deleted."""
        ids = [r["post_id"] for r in await self.db.all("SELECT post_id FROM board_subscriptions WHERE account = ? ORDER BY subscribed_at, rowid", account)]
        found = {r["id"]: _posted(r) for r in await self.db.all(f"{_SELECT} WHERE b.id IN (SELECT value FROM json_each(?))", json.dumps(ids))}
        return [(i, found.get(i)) for i in ids]

    async def to_copy(self, account: str, post_id: str) -> FeedSpec | None:
        if post := await self.post(post_id):
            return post.approved
        post = dict(await self.subscriptions(account)).get(post_id)
        return post.approved if post and post.can_copy else None

    # --- keeping it clean ---

    async def report(self, account: str, post_id: str, reason: str) -> None:
        """Note a report, once per person. Enough of them take the topic off the board until the owner of the reader has looked."""
        await self.db.batch([
            (f"""INSERT OR IGNORE INTO board_reports (post_id, account, reason, reported_at) SELECT b.id, ?, ?, ? FROM board_posts b JOIN topics t ON t.id = b.feed_id
                 JOIN board_names n ON n.account = t.account WHERE b.id = ? AND {_LIVE} AND t.account <> ?""", account, reason, now_iso(), post_id, account),
            (f"UPDATE board_posts SET state = 'waiting', why = 'Several people reported it.', changed_at = ? WHERE id = ? AND state = 'live' AND {_REPORTED}", now_iso(), post_id),
        ])

    async def count_to_review(self) -> int:
        return (await self.db.all(f"SELECT COUNT(*) AS n FROM board_posts b WHERE {_TO_REVIEW}"))[0]["n"]

    async def to_review(self) -> list[tuple[Posted, list[str]]]:
        """What the owner of the reader has to decide on, longest waiting first, each with what people reported."""
        rows = await self.db.all(f"{_SELECT} WHERE {_TO_REVIEW} ORDER BY b.changed_at, b.id LIMIT 100")
        reports: dict[str, list[str]] = {}
        for r in await self.db.all("SELECT post_id, reason FROM board_reports WHERE handled = 0 ORDER BY reported_at"):
            reports.setdefault(r["post_id"], []).append(r["reason"])
        return [(_posted(r), reports.get(r["id"], [])) for r in rows]

    async def refused(self) -> list[Posted]:
        return [_posted(r) for r in await self.db.all(f"{_SELECT} WHERE b.state = 'refused' ORDER BY b.changed_at DESC LIMIT 100")]

    async def to_decide(self, post_id: str) -> Posted | None:
        """For the owner of the reader: a post in any state, to look at before deciding."""
        rows = await self.db.all(f"{_SELECT} WHERE b.id = ?", post_id)
        return _posted(rows[0]) if rows else None

    async def approve(self, post_id: str, seen: str) -> bool:
        """Put it on the board as the owner saw it. False if it was edited or taken down since: then it has to be looked at again.

        ``seen`` is version_of what they saw. Its reports are settled too. Someone who posts again is no longer blocked.
        """
        rows = await self.db.all("SELECT feed_id, spec FROM board_posts WHERE id = ? AND state IN ('live', 'waiting', 'refused') AND spec <> ''", post_id)
        if not rows or version_of(FeedSpec.model_validate_json(rows[0]["spec"])) != seen:
            return False
        spec, done = rows[0]["spec"], "EXISTS (SELECT 1 FROM board_posts WHERE id = ? AND state = 'live' AND spec = ?)"
        await self.db.batch([
            ("UPDATE board_posts SET state = 'live', approved = spec, checked = ?1, why = '', changed_at = ?2 WHERE id = ?3 AND spec = ?4 AND state IN ('live', 'waiting', 'refused')", seen, now_iso(), post_id, spec),
            (f"UPDATE board_reports SET handled = 1 WHERE post_id = ? AND {done}", post_id, post_id, spec),
            (f"UPDATE board_names SET blocked = 0 WHERE account = (SELECT account FROM topics WHERE id = ?) AND {done}", rows[0]["feed_id"], post_id, spec),
        ])
        return bool(await self.db.all(f"SELECT 1 AS x WHERE {done}", post_id, spec))

    async def refuse(self, post_id: str, block: bool = False) -> None:
        """Take it off the board for good, unless the owner of the reader puts it back. With ``block``, its poster's other topics too, and they can't post more."""
        await self.db.batch([
            ("UPDATE board_posts SET state = 'refused', why = '', changed_at = ? WHERE id = ?", now_iso(), post_id),
            *([("UPDATE board_names SET blocked = 1 WHERE account = (SELECT t.account FROM board_posts b JOIN topics t ON t.id = b.feed_id WHERE b.id = ?) AND account <> ?", post_id, OWNER)] if block else []),
        ])


_REPORTED = f"(SELECT COUNT(*) FROM board_reports r WHERE r.post_id = board_posts.id AND r.handled = 0) >= {REPORTS_TO_HIDE}"
_TO_REVIEW = """(b.state = 'waiting' OR b.state = 'live' AND EXISTS (SELECT 1 FROM board_reports r WHERE r.post_id = b.id AND r.handled = 0))
    AND EXISTS (SELECT 1 FROM topics x LEFT JOIN board_names m ON m.account = x.account WHERE x.id = b.feed_id AND x.removed_at IS NULL AND COALESCE(m.blocked, 0) = 0)"""
