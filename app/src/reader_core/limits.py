"""What each account may have and use, so that strangers can't run up the bill or crowd out the owner.

The owner has no limits here. The model use of the owner's topics has its own allowance (DAILY_TOKEN_BUDGET),
which nobody else can touch. Everyone on the free plan shares the totals in ALLOWED, so those plus DAILY_TOKEN_BUDGET
are the most that they can cost in a day, however many sign up. Whoever has the paid plan (billing.py, codes.py) has an allowance
outside those totals.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Database

OWNER = "owner"  # the account from before there was more than one
HOUSE = "starters"  # the app's own account, for the starter topics on the board (starters.py). Nobody signs in to it
FREE_TOPICS, PAID_TOPICS = 3, 50
FREE_SUBSCRIPTIONS, PAID_SUBSCRIPTIONS = 10, 50  # to topics on the public board (board.py). They cost nothing to serve
PAID_PRICES = {"month": 4, "year": 40}  # US dollars. Stripe has them too: change both
KEPT_DAYS = 90


@dataclass(frozen=True)
class PerDay:
    each: int       # for one account, unless account_limits says otherwise
    paid: int       # for one with the paid plan
    together: int   # for all accounts on the free plan
    all_in: bool = False  # whether ``together`` is for the ones with the paid plan too


# What a reader allows unless its LIMITS setting says otherwise (use_setting).
ALLOWED = {
    # A topic uses about 13,000 on average, so 3 use about 40,000 and 50 about 650,000. A request also has to fit with the most it could use, which is several times what it does.
    "tokens": PerDay(100_000, 700_000, 1_000_000),
    "builds": PerDay(5, 15, 100),  # asked for by hand. Each fetches all feeds of a topic
    "drafts": PerDay(4, 12, 40),    # of a topic from a sentence, a call to the model and up to 5 web searches
    "storage": PerDay(5_000, 20_000, 80_000),  # new posts, in thousands of characters. A new topic with 15 feeds can use 1,500, and far less on the days after
    "board checks": PerDay(5, 15, 100),  # of a topic or a name before it goes on the board, a small call to the model each
    "searches": PerDay(8, 8, 20, all_in=True),  # of the web, while drafting. Tavily gives 1,000 a month
}


def use_setting(text: str | None) -> None:
    """Take a site's own numbers: JSON such as {"tokens": [each, paid, together]}. What it leaves out stays."""
    try:
        own = {what: PerDay(*map(int, numbers), all_in=ALLOWED[what].all_in) for what, numbers in json.loads(text or "{}").items()}
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"LIMITS can't be read, so the usual limits apply: {exc!r}")
        return
    ALLOWED.update(own)


OUT_OF_TOKENS = "daily token budget reached"


class UsedUp(Exception):
    """A day's allowance is used up. The text is for the reader."""

    def __init__(self, what: str):
        super().__init__(f"Today’s {what} are used up. The next day starts at midnight UTC.")


class Paused(UsedUp):
    """The topic is one more than the account's plan has."""

    def __init__(self):
        Exception.__init__(self, "This topic is paused, because you have more topics than your plan has.")


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


_PAYS = "EXISTS (SELECT 1 FROM paid_plan WHERE account = ?)"  # by paying (billing.py) or by a code (codes.py)


def room_for_topic(account: str) -> tuple:
    """A condition that is true while the account can have another topic, and its parameters.

    Goes into the statement that adds the topic, so that two at once can't both take the last place.
    """
    if account == OWNER:
        return ("1",)
    return ("(SELECT COUNT(*) FROM topics WHERE account = ? AND removed_at IS NULL) < "
            f"COALESCE((SELECT topics FROM account_limits WHERE account = ?), CASE WHEN {_PAYS} THEN ? ELSE ? END)", account, account, account, PAID_TOPICS, FREE_TOPICS)


def room_to_subscribe(account: str) -> tuple:
    """The same for one more subscription to a topic on the board. When a paid plan ends, the ones over the limit stay."""
    if account == OWNER:
        return ("1",)
    return (f"(SELECT COUNT(*) FROM board_subscriptions WHERE account = ?) < CASE WHEN {_PAYS} THEN ? ELSE ? END", account, account, PAID_SUBSCRIPTIONS, FREE_SUBSCRIPTIONS)


async def subscription_limit(db: Database, account: str) -> int | None:
    if account == OWNER:
        return None
    return PAID_SUBSCRIPTIONS if (await db.all(f"SELECT {_PAYS} AS pays", account))[0]["pays"] else FREE_SUBSCRIPTIONS


async def topic_limit(db: Database, account: str) -> int | None:
    """How many topics the account can have at once. None for as many as it likes."""
    if account == OWNER:
        return None
    rows = await db.all(f"SELECT COALESCE((SELECT topics FROM account_limits WHERE account = ?), CASE WHEN {_PAYS} THEN ? ELSE ? END) AS topics", account, account, PAID_TOPICS, FREE_TOPICS)
    return rows[0]["topics"]


async def limit_by_hand(db: Database, account: str) -> int | None:
    """The number of topics that the owner of the reader gave this account, whichever plan it has."""
    rows = await db.all("SELECT topics FROM account_limits WHERE account = ?", account)
    return rows[0]["topics"] if rows else None


async def any_left(db: Database, account: str, what: str) -> bool:
    """Whether take() would still give one now, without using it."""
    if account == OWNER:
        return True
    pays = bool((await db.all(f"SELECT {_PAYS} AS pays", account))[0]["pays"])
    allowed = ALLOWED[what]
    apart = pays and not allowed.all_in  # as _take() counts it
    used = (await db.all("SELECT COALESCE(SUM(CASE WHEN account = ? THEN amount END), 0) AS own, COALESCE(SUM(amount), 0) AS all_of_them FROM account_usage WHERE day = ? AND what = ?",
                         account, today(), f"paid {what}" if apart else what))[0]
    return used["own"] < (allowed.paid if pays else allowed.each) and (apart or used["all_of_them"] < allowed.together)


async def take(db: Database, account: str, what: str, amount: int = 1, day: str | None = None) -> bool:
    """Use some of today's allowance, or return False if that is more than the account, or everyone on the free plan, has left."""
    return account == OWNER or await _take(db, account, what, amount, day) is not None


async def _take(db: Database, account: str, what: str, amount: int, day: str | None) -> str | None:
    """What it was counted as, or None if there is too little left.

    What the paid plan covers is counted as "paid tokens" and so on. So it stays apart from free use when the plan ends or the account is deleted.
    """
    day, allowed = day or today(), ALLOWED[what]
    rows = await db.all(
        f"""INSERT INTO account_usage (day, what, account, amount)
            SELECT ?, a.what, ?, ? FROM (SELECT paid, CASE WHEN paid AND NOT ? THEN 'paid ' || ? ELSE ? END AS what FROM (SELECT {_PAYS} AS paid)) a
            WHERE COALESCE((SELECT amount FROM account_usage WHERE day = ? AND what = a.what AND account = ?), 0) + ?
                  <= COALESCE((SELECT tokens FROM account_limits WHERE account = ? AND ? = 'tokens'), CASE WHEN a.paid THEN ? ELSE ? END)
              AND (a.what <> ? OR COALESCE((SELECT SUM(amount) FROM account_usage WHERE day = ? AND what = a.what), 0) + ? <= ?)
            ON CONFLICT (day, what, account) DO UPDATE SET amount = amount + excluded.amount RETURNING what""",
        day, account, amount, allowed.all_in, what, what, account,
        day, account, amount, account, what, allowed.paid, allowed.each,
        what, day, amount, allowed.together,
    )
    return rows[0]["what"] if rows else None


class AccountTokens:
    """The model's tokens for an account that isn't the owner's (openrouter.TokenBudget).

    Make one per request or step: its day is fixed then, so that a call around midnight settles where it reserved.
    """

    def __init__(self, db: Database, account: str):
        self.db, self.account, self.day = db, account, today()
        self.counted_as = "tokens"

    async def reserve(self, tokens: int) -> bool:
        if self.account == OWNER:
            return True
        counted_as = await _take(self.db, self.account, "tokens", tokens, self.day)
        self.counted_as = counted_as or self.counted_as
        return counted_as is not None

    async def settle(self, reserved: int, actual: int) -> None:
        await self.db.run("UPDATE account_usage SET amount = MAX(amount - ? + ?, 0) WHERE day = ? AND what = ? AND account = ?", reserved, actual, self.day, self.counted_as, self.account)


def in_turn(topics: list[tuple[str, str]], day: str, paying: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """The owner's topics first, then those of the paid plan. In both that and the rest, accounts come in another order each day, so that it isn't always the same people who miss out when the shared allowance ends."""
    return sorted(topics, key=lambda t: (t[0] != OWNER, t[0] not in paying, "" if t[0] == OWNER else sha256(f"{day} {t[0]}".encode()).hexdigest()))


async def clear_old_usage(db: Database) -> None:
    await db.run("DELETE FROM account_usage WHERE day < ?", (date.fromisoformat(today()) - timedelta(days=KEPT_DAYS)).isoformat())
