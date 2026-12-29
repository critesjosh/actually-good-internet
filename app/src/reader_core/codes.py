"""Codes that the owner hands out, each of which gives one account the paid plan without paying.

They have nothing to do with Stripe, so they work before anything is sold, and nobody has to enter a card.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .store import now_iso

if TYPE_CHECKING:
    from .store import Database

LETTERS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # none that look alike
HALF = 5  # letters on each side of the dash. Together about 50 bits, so guessing one is hopeless
MAX_NOTE = 60


@dataclass(frozen=True)
class Gift:
    """The paid plan, by a code."""

    until: str | None  # the day it ends. None for good


async def create(db: Database, note: str, months: int | None = None) -> str:
    """The plan lasts for good unless there are ``months``, which the page doesn't ask for so far."""
    letters = "".join(secrets.choice(LETTERS) for _ in range(2 * HALF))
    code = f"{letters[:HALF]}-{letters[HALF:]}"
    await db.run("INSERT INTO plan_codes (code, note, months, created_at) VALUES (?, ?, ?, ?)", code, note, months, now_iso())
    return code


async def take_back(db: Database, code: str) -> None:
    """Nobody can use it any more, and whoever has the plan by it goes back to the free one."""
    await db.batch([
        ("UPDATE plan_codes SET off = 1 WHERE code = ?", code),
        ("UPDATE plan_code_uses SET until = date('now') WHERE code = ? AND (until IS NULL OR until > date('now'))", code),
    ])


async def all_codes(db: Database) -> list[dict]:
    """The ones that weren't taken back, newest first, with when each was used and when its plan ends."""
    return await db.all("""SELECT c.code, c.note, u.used_at, u.until FROM plan_codes c LEFT JOIN plan_code_uses u ON u.code = c.code
                            WHERE c.off = 0 ORDER BY c.created_at DESC, c.rowid DESC""")


async def any_codes(db: Database) -> bool:
    """Used ones too, so that whoever got a code that someone else has used is told so."""
    return bool(await db.all("SELECT 1 AS x FROM plan_codes WHERE off = 0 LIMIT 1"))


async def gift_of(db: Database, account: str) -> Gift | None:
    """What the account has now by a code. The one that lasts longest, if there are more."""
    rows = await db.all("SELECT until FROM plan_code_uses WHERE account = ? AND (until IS NULL OR until > date('now')) ORDER BY until IS NOT NULL, until DESC LIMIT 1", account)
    return Gift(rows[0]["until"]) if rows else None


def _tidy(typed: str) -> str:
    letters = re.sub(r"[^A-Z0-9]", "", typed[:100].upper())
    return f"{letters[:HALF]}-{letters[HALF:]}"


# The code ?2, if the account ?1 can use it, with the day its plan would end.
_USABLE = """SELECT c.code, c.until FROM (SELECT code, off, CASE WHEN months IS NOT NULL THEN date('now', '+' || months || ' months') END AS until FROM plan_codes) c
              WHERE c.code = ?2 AND c.off = 0
                AND NOT EXISTS (SELECT 1 FROM plan_code_uses WHERE code = c.code)
                AND NOT EXISTS (SELECT 1 FROM billing WHERE account = ?1 AND every <> '')
                AND NOT EXISTS (SELECT 1 FROM account_limits WHERE account = ?1 AND topics IS NOT NULL)
                AND NOT EXISTS (SELECT 1 FROM plan_code_uses WHERE account = ?1 AND (until IS NULL OR until >= c.until))"""


async def why_not(db: Database, account: str, typed: str) -> str | None:
    """Why the account can't use this code, for the reader. None if it can."""
    code = _tidy(typed)
    if await db.all(f"SELECT code FROM ({_USABLE})", account, code):
        return None
    if await db.all("SELECT 1 AS x FROM plan_code_uses WHERE code = ? AND account = ?", code, account):
        return "You’ve used that code already."
    if not await db.all("SELECT 1 AS x FROM plan_codes WHERE code = ? AND off = 0 AND code NOT IN (SELECT code FROM plan_code_uses)", code):
        return "That code doesn’t work. Check it for typos. Each code is for one person, so someone may have used it already."
    if await db.all("SELECT 1 AS x FROM billing WHERE account = ? AND every <> ''", account):
        return "You have a subscription. Cancel that first, and use the code once it has ended."
    return "That code wouldn’t give you anything that you don’t have already."


async def redeem(db: Database, account: str, typed: str) -> str | None:
    """Use a code for this account. Returns why not, for the reader, or None if it worked.

    One statement checks everything, so that two at once can't both take the same code.
    """
    if await db.all(f"INSERT INTO plan_code_uses (code, account, until, used_at) SELECT code, ?1, until, ?3 FROM ({_USABLE}) WHERE true ON CONFLICT (code) DO NOTHING RETURNING code",
                    account, _tidy(typed), now_iso()):
        return None
    return await why_not(db, account, typed) or "That didn’t work. Try again."
