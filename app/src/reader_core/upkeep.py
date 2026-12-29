"""Deleting for good: an account, topics that were removed long ago, and posts that nobody has any use for.

Nothing of the owner's topics is deleted here, except posts that none of them ever ranked.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import timedelta

from .limits import OWNER
from .board import COPIES_FOR
from .store import Database, _ago, now_iso

REMOVED_KEPT_FOR = timedelta(days=30)  # how long a removed topic can be brought back
REMOVED_KEPT = 20  # of one account
POSTS_KEPT_FOR = timedelta(days=60)  # after a post was last seen in a feed or search
FORGOTTEN_KEPT_FOR = timedelta(days=2)  # far longer than a build takes
AT_ONCE = 5000  # rows in one statement, so that it doesn't run out of time
ROUNDS = 25  # so more a day than the storage allowance lets in. The rest go the next day
NOBODY = ""  # whose use of the day's allowances a deleted account's becomes

_OF_TOPICS = ["judgments", "likes", "not_for_me", "feed_suggestions", "topic_changes", "people", "feed_links", "board_posts", "editions"]


def _forget_topics(which: str, *params) -> list[tuple]:
    """Statements that delete topics with all that hangs on them. ``which`` selects their IDs."""
    return [
        (f"INSERT OR IGNORE INTO forgotten_topics (id, forgotten_at) SELECT id, ? FROM topics WHERE id IN ({which})", now_iso(), *params),
        *_what_hangs_on(which, *params),
        (f"DELETE FROM topics WHERE id IN ({which})", *params),
    ]


def _what_hangs_on(which: str, *params) -> list[tuple]:
    return [
        (f"DELETE FROM board_reports WHERE post_id IN (SELECT id FROM board_posts WHERE feed_id IN ({which}))", *params),
        (f"DELETE FROM edition_items WHERE edition_id IN (SELECT id FROM editions WHERE feed_id IN ({which}))", *params),
        *((f"DELETE FROM {table} WHERE feed_id IN ({which})", *params) for table in _OF_TOPICS),
        # Runs for suggestions are kept as "topic:suggestions".
        (f"DELETE FROM edition_runs WHERE substr(feed_id, 1, instr(feed_id || ':', ':') - 1) IN ({which})", *params),
    ]


def _forget_accounts(which: str, *params) -> list[tuple]:
    """``which`` selects the accounts. What they used today still counts towards the total for everyone, or signing up again and again would get around that."""
    return [
        *_forget_topics(f"SELECT id FROM topics WHERE account IN ({which})", *params),
        *((f"DELETE FROM {table} WHERE account IN ({which})", *params) for table in ("saves", "profile", "agent_changes", "account_limits", "board_names", "board_subscriptions")),
        (f"""INSERT INTO account_usage (day, what, account, amount) SELECT day, what, ?, SUM(amount) FROM account_usage WHERE account IN ({which}) GROUP BY day, what
             ON CONFLICT (day, what, account) DO UPDATE SET amount = amount + excluded.amount""", NOBODY, *params),
        (f"DELETE FROM account_usage WHERE account IN ({which})", *params),
        # What they reported still counts, or a topic that waits for the owner of the reader could go back on the board.
        (f"UPDATE board_reports SET account = 'deleted ' || hex(randomblob(8)), reason = '' WHERE account IN ({which})", *params),
        # The note on their code says who it was for.
        (f"UPDATE plan_codes SET note = '' WHERE code IN (SELECT code FROM plan_code_uses WHERE account IN ({which}))", *params),
        # Their code stays used too, or it would do for one account after another.
        (f"UPDATE plan_code_uses SET account = 'deleted ' || hex(randomblob(8)) WHERE account IN ({which})", *params),
    ]


async def forget_account(db: Database, account: str) -> None:
    """Delete everything of an account in the reader. All of it or nothing. Doing it twice is fine.

    Only its subscription is for ``billing.end_subscriptions``, which has to come first.
    """
    if account in (OWNER, NOBODY):
        raise ValueError("this account can't be deleted")
    await db.batch(_forget_accounts("SELECT ?", account))


async def expect_leftovers(db: Database, account: str) -> None:
    """Have ``forget_deleted_accounts`` look at the account again, for what a request that had already begun may still write."""
    await db.run("INSERT OR REPLACE INTO forgotten_accounts (id, forgotten_at) VALUES (?, ?)", account, now_iso())


async def forget_deleted_accounts(db: Database, gone: Callable[[list[str]], Awaitable[list[str]]]) -> None:
    """Delete once more what is left of accounts that were deleted lately. ``gone`` picks those whose login is really gone.

    An entry alone isn't enough: when deleting failed halfway, its owner still has a login, and may have gone on.
    """
    entries = [r["id"] for r in await db.all("SELECT id FROM forgotten_accounts WHERE id NOT IN (?, ?)", OWNER, NOBODY)]
    before = _ago(FORGOTTEN_KEPT_FOR)
    for n in range(0, len(entries), 500):
        some = entries[n : n + 500]
        deleted = json.dumps(await gone(some))
        await db.batch([
            *_forget_accounts("SELECT value FROM json_each(?)", deleted),
            # billing.recheck needs to know of a deleted one until it has ended what they pay for.
            ("""DELETE FROM forgotten_accounts WHERE forgotten_at < ? AND id IN (SELECT value FROM json_each(?))
                AND NOT (id IN (SELECT value FROM json_each(?)) AND id IN (SELECT account FROM billing))""", before, json.dumps(some), deleted),
        ])


async def forget_removed_topics(db: Database, account: str | None = None) -> None:
    """Delete topics that were removed too long ago, or are too many. In one account, or in all but the owner's."""
    await db.batch(_forget_topics(
        """SELECT id FROM (SELECT id, removed_at, ROW_NUMBER() OVER (PARTITION BY account ORDER BY removed_at DESC, rowid DESC) AS nr
                           FROM topics WHERE removed_at IS NOT NULL AND account <> ? AND (? IS NULL OR account = ?)) WHERE nr > ? OR removed_at < ?""",
        OWNER, account, account, REMOVED_KEPT, _ago(REMOVED_KEPT_FOR)))


async def forget_leftovers(db: Database) -> None:
    """What builds wrote for topics that were deleted meanwhile."""
    await db.batch([
        *_what_hangs_on("SELECT id FROM forgotten_topics WHERE id NOT IN (SELECT id FROM topics)"),
        ("DELETE FROM forgotten_topics WHERE forgotten_at < ?", _ago(FORGOTTEN_KEPT_FOR)),
        ("DELETE FROM board_reports WHERE post_id NOT IN (SELECT id FROM board_posts)",),
        # What a topic that was taken down looked like. After this long, its subscribers can't copy it any more either.
        ("UPDATE board_posts SET spec = '', approved = '' WHERE state = 'down' AND spec || approved <> '' AND changed_at < ?", _ago(COPIES_FOR)),
    ])


# Posts that no feed or search has given for a while, and that nobody was shown, saved or likes. Takes the time as its parameter.
_UNUSED = """p.fetched_at < ? AND NOT EXISTS (SELECT 1 FROM edition_items ei WHERE ei.post_id = p.id)
    AND p.id NOT IN (SELECT post_id FROM saves) AND p.id NOT IN (SELECT post_id FROM likes)
    AND p.id NOT IN (SELECT j.value FROM people pp, json_each(pp.posts) j WHERE pp.state <> 'none')"""


async def forget_old_posts(db: Database) -> None:
    """Scores in the owner's topics keep their posts. Others are ranked again in the rare case that a post comes back.
    What is left of a removed post stays, because that keeps out an older copy."""
    old = _ago(POSTS_KEPT_FOR)
    await _in_rounds(db, f"""DELETE FROM judgments WHERE rowid IN (SELECT g.rowid FROM posts p JOIN judgments g ON g.post_id = p.id JOIN topics t ON t.id = g.feed_id
                             WHERE t.account <> ? AND {_UNUSED} LIMIT {AT_ONCE}) RETURNING 1 AS x""", OWNER, old)
    await _in_rounds(db, f"""DELETE FROM posts WHERE id IN (SELECT p.id FROM posts p WHERE {_UNUSED} AND p.removed_at IS NULL
                             AND NOT EXISTS (SELECT 1 FROM judgments g WHERE g.post_id = p.id) LIMIT {AT_ONCE}) RETURNING 1 AS x""", old)


async def _in_rounds(db: Database, sql: str, *params) -> None:
    for _ in range(ROUNDS):
        if len(await db.all(sql, *params)) < AT_ONCE:
            return
