"""The paid plan, sold through Stripe: https://docs.stripe.com/payments/checkout

People pay, change and cancel on Stripe's own pages, so no card details come here. Stripe also keeps the subscriptions.
The ``billing`` table only remembers what it last said about each account, and ``sync`` is the only thing that writes that:
it asks Stripe how things are now, rather than trusting what a message says, so late, repeated and lost messages do no harm.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import TYPE_CHECKING

from .http import Fetcher
from .limits import PAID_PRICES
from .safe_json import read_json
from .source_type import Settings

if TYPE_CHECKING:
    from .store import Database

API = "https://api.stripe.com/v1"
VERSION = "2026-12-16.endive"  # what the answers look like. Managed Payments needs 2025-03-31.basil or later
PAGES = ("https://checkout.stripe.com/", "https://billing.stripe.com/")  # where it may send people
SECRETS = ("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET")
PRICE_IDS = {"month": "STRIPE_PRICE_MONTH", "year": "STRIPE_PRICE_YEAR"}
LIVE = ("active", "trialing", "past_due")  # past_due: Stripe is still trying to collect
SIGNED_WITHIN_S = 300
CHECKED_PER_DAY = 300
FAILURES_IN_A_ROW = 5  # then Stripe is probably down
LATE_FOR = timedelta(days=30)  # how long the plan goes on after a failed payment, if Stripe's settings don't end it before


class StripeError(Exception):
    """Stripe can't do it, or can't be reached. ``code`` is its own word for why."""

    def __init__(self, what: str, code: str = ""):
        super().__init__(f"{what}: {code}" if code else what)
        self.code = code


@dataclass(frozen=True)
class Stripe:
    fetcher: Fetcher
    key: str
    prices: dict[str, str | None]  # Stripe's IDs, by 'month' and 'year'
    managed: bool           # whether Stripe is the seller, who also handles sales tax (Managed Payments)

    async def ask(self, method: str, path: str, fields: dict[str, str] | None = None, once: str = "") -> dict:
        """``once``: asked again with the same one, Stripe gives the first answer again instead of doing it twice."""
        headers = {"Authorization": f"Bearer {self.key}", "Stripe-Version": VERSION, **({"Idempotency-Key": once} if once else {})}
        try:
            resp = await self.fetcher.request(method, f"{API}/{path}", headers=headers, form=fields)
            data = json.loads(resp.body)
        except Exception as exc:
            raise StripeError(type(exc).__name__) from exc
        if not isinstance(data, dict):
            raise StripeError(f"HTTP {resp.status}")
        if resp.status != 200:
            error = data.get("error")
            raise StripeError(f"HTTP {resp.status}", str(error.get("code") or error.get("type") or "") if isinstance(error, dict) else "")
        return data


def ready(settings: Settings) -> bool:
    """Whether everything is set that selling needs."""
    return all(settings(name) for name in (*SECRETS, *PRICE_IDS.values()))


def connect(fetcher: Fetcher, settings: Settings) -> Stripe | None:
    """Needs only the key, so that people who paid can still cancel when nothing is sold any more."""
    if not settings("STRIPE_SECRET_KEY"):
        return None
    return Stripe(fetcher, settings("STRIPE_SECRET_KEY"), {every: settings(name) for every, name in PRICE_IDS.items()}, settings("STRIPE_MANAGED_PAYMENTS") == "on")


@dataclass(frozen=True)
class Plan:
    paid: bool = False
    late: bool = False  # a payment failed. If that was too long ago, ``paid`` is False too
    every: str = ""  # "month" or "year". Empty without a subscription
    until: str | None = None
    ending: bool = False

    @property
    def subscribed(self) -> bool:
        """Whether there is a subscription that Stripe takes money for, now or later, so that nobody gets a second one."""
        return bool(self.every)

    @property
    def paused(self) -> bool:
        """They paused it on Stripe's page, or the owner did in Stripe. It takes no money and gives no plan until it goes on."""
        return self.subscribed and not self.paid and not self.late


async def plan_of(db: Database, account: str) -> Plan:
    rows = await db.all("SELECT paid, late_since, every, until, ending FROM billing WHERE account = ?", account)
    return Plan(bool(rows[0]["paid"]), rows[0]["late_since"] is not None, rows[0]["every"], rows[0]["until"], bool(rows[0]["ending"])) if rows else Plan()


def _plan(subscriptions: list[dict]) -> Plan:
    """What someone has, from all the subscriptions they ever had. If two run, the one that is in order and lasts longest."""
    live = [s for s in subscriptions if s["status"] in LIVE]
    if not live:
        # These give no plan now, but go on once the open invoice is paid, or the pause is over.
        waiting = sorted((s for s in subscriptions if s["status"] in ("unpaid", "paused")), key=lambda s: s["status"] != "unpaid")
        return Plan(late=waiting[0]["status"] == "unpaid", every=_every(waiting[0])) if waiting else Plan()
    best = max(live, key=lambda s: (s["status"] != "past_due", _period_end(s)))
    ends = best.get("cancel_at") or (_period_end(best) if best.get("cancel_at_period_end") else None)
    until = datetime.fromtimestamp(ends or _period_end(best), timezone.utc).date().isoformat()
    return Plan(True, best["status"] == "past_due", _every(best), until, bool(ends))


def _every(subscription: dict) -> str:
    return subscription["items"]["data"][0]["price"]["recurring"]["interval"]


def _period_end(subscription: dict) -> int:
    return max(item["current_period_end"] for item in subscription["items"]["data"])


async def sync(db: Database, stripe: Stripe, customer: str) -> Plan | None:
    """Ask Stripe what this customer has now, and keep that. None if it doesn't know them, or we don't."""
    if not await db.all("SELECT 1 AS x FROM billing WHERE customer = ?", customer):
        return None
    now = datetime.now(timezone.utc)
    asked, today, too_late = now.isoformat(timespec="microseconds"), now.date().isoformat(), (now - LATE_FOR).date().isoformat()
    known = True
    try:
        plan = _plan((await stripe.ask("GET", f"subscriptions?customer={customer}&status=all&limit=100"))["data"])
    except StripeError as exc:
        if exc.code != "resource_missing":
            raise
        plan, known = Plan(), False
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise StripeError(f"an answer that can’t be read ({type(exc).__name__})") from exc
    # Two of these can overlap. The one that asked last knows best.
    await db.run("""UPDATE billing SET paid = ?1 AND NOT (?2 AND COALESCE(late_since, ?3) < ?4), late_since = CASE WHEN ?2 THEN COALESCE(late_since, ?3) END,
                        every = ?5, until = ?6, ending = ?7, checked_at = ?8 WHERE customer = ?9 AND checked_at <= ?8""",
                 int(plan.paid), int(plan.late), today, too_late, plan.every, plan.until, int(plan.ending), asked, customer)
    rows = await db.all("SELECT account FROM billing WHERE customer = ?", customer)
    return await plan_of(db, rows[0]["account"]) if known and rows else None


async def _customer(db: Database, account: str) -> str | None:
    rows = await db.all("SELECT customer FROM billing WHERE account = ?", account)
    return rows[0]["customer"] if rows else None


async def sync_account(db: Database, stripe: Stripe, account: str) -> Plan:
    customer = await _customer(db, account)
    return (customer and await sync(db, stripe, customer)) or Plan()


def _page_of(session: dict) -> str:
    url = session.get("url")
    if not isinstance(url, str) or not url.startswith(PAGES):
        raise StripeError("no page to go to")
    return url


async def checkout(db: Database, stripe: Stripe, account: str, email: str, every: str, site: str) -> str | None:
    """The address of the page to pay on. None if they have a subscription already, so that nobody pays twice."""
    customer = await _customer(db, account)
    known = customer and await sync(db, stripe, customer)  # None if Stripe doesn't have them any more, or this is another mode of it (test or live)
    if known and known.subscribed:
        return None
    # The site says what it costs, so it has to be what Stripe will take.
    price = await stripe.ask("GET", f"prices/{stripe.prices[every]}")
    if (price.get("unit_amount"), price.get("currency"), (price.get("recurring") or {}).get("interval"), (price.get("recurring") or {}).get("interval_count")) != (PAID_PRICES[every] * 100, "usd", every, 1):
        raise StripeError(f"the price for a {every} isn’t the one on the site")
    if not known:
        customer = await _new_customer(db, stripe, account, email, customer)
    for tries_left in (2, 1, 0):
        try:
            return await _checkout_page(db, stripe, customer, every, site)
        except StripeError as exc:
            # A customer that was deleted at Stripe is missing here, though their old subscriptions can still be read.
            # So is one that Stripe gives again for the same idempotency key, after it was deleted.
            if exc.code != "resource_missing" or not tries_left:
                raise
        customer = await _new_customer(db, stripe, account, email, customer)


async def _new_customer(db: Database, stripe: Stripe, account: str, email: str, before: str | None) -> str:
    """Made and kept before paying, so that a payment always leads back to an account. Two at once get the same one."""
    once = hashlib.sha256(json.dumps([account, email, before]).encode()).hexdigest()
    made = (await stripe.ask("POST", "customers", {"email": email, "metadata[account]": account}, once))["id"]
    await db.run("""INSERT INTO billing (account, customer) VALUES (?1, ?2) ON CONFLICT (account) DO UPDATE
                    SET customer = ?2, paid = 0, late_since = NULL, every = '', until = NULL, ending = 0, checked_at = '' WHERE customer = ?3""", account, made, before)
    return await _customer(db, account) or made


async def _checkout_page(db: Database, stripe: Stripe, customer: str, every: str, site: str) -> str | None:
    """A new page to pay on, as the only one: with two of them open, someone could pay on both."""
    made = await stripe.ask("POST", "checkout/sessions", {
        "mode": "subscription", "customer": customer, "line_items[0][price]": stripe.prices[every], "line_items[0][quantity]": "1", "metadata[every]": every,
        "success_url": f"{site}/plan/done", "cancel_url": f"{site}/plan", **({"managed_payments[enabled]": "true"} if stripe.managed else {}),
    })
    # Closing the others and asking what they have come after making it, so that of two at once, at least the later one sees both.
    keep = made
    try:
        pages = (await stripe.ask("GET", f"checkout/sessions?customer={customer}&status=open&limit=100"))["data"]
        keep = max([made, *pages], key=lambda page: (page["created"], page["id"]))
        for page in pages:
            if page["id"] != keep["id"]:
                await _close_page(stripe, page)
        plan = await sync(db, stripe, customer)
        if keep["id"] != made["id"] and (keep.get("metadata") or {}).get("every") != every:
            raise StripeError("a page for the other price was opened at the same time")
        url = _page_of(keep)
    except (StripeError, KeyError, TypeError) as exc:
        await _try_to_close(stripe, made)
        raise exc if isinstance(exc, StripeError) else StripeError(f"an answer that can’t be read ({type(exc).__name__})") from exc
    if plan and plan.subscribed:
        await _try_to_close(stripe, keep)
        return None
    return url


async def _close_page(stripe: Stripe, page: dict) -> None:
    """Raises StripeError if it can't be closed, as when it was paid on. If it is closed already, all is well."""
    try:
        await stripe.ask("POST", f"checkout/sessions/{page['id']}/expire", {})
    except StripeError:
        if (await stripe.ask("GET", f"checkout/sessions/{page['id']}")).get("status") != "expired":
            raise


async def close_pages(db: Database, stripe: Stripe | None, account: str) -> None:
    """For someone who gets the plan by a code: close the pages to pay on that they have open, and learn whether they paid on one.

    Raises StripeError if that isn't certain.
    """
    if not (customer := await _customer(db, account)):
        return
    if stripe is None:
        raise StripeError("the account has a customer at Stripe, but there is no key")
    try:
        for page in (await stripe.ask("GET", f"checkout/sessions?customer={customer}&status=open&limit=100"))["data"]:
            await _close_page(stripe, page)
    except StripeError as exc:
        if exc.code != "resource_missing":
            raise
    except (KeyError, TypeError) as exc:
        raise StripeError(f"an answer that can’t be read ({type(exc).__name__})") from exc
    await sync(db, stripe, customer)


async def _try_to_close(stripe: Stripe, page: dict) -> None:
    try:
        await _close_page(stripe, page)
    except (StripeError, KeyError) as exc:
        print(f"closing a page to pay on failed: {exc}")


async def portal(db: Database, stripe: Stripe, account: str, site: str) -> str | None:
    """The address of the page to change or cancel the plan on. None for someone who never paid."""
    customer = await _customer(db, account)
    return _page_of(await stripe.ask("POST", "billing_portal/sessions", {"customer": customer, "return_url": f"{site}/plan/done"})) if customer else None


async def end_subscriptions(db: Database, stripe: Stripe | None, account: str) -> None:
    """For deleting an account: have Stripe delete the customer, which ends what they pay for at once, and pages to pay on that are still open.

    Raises StripeError if that isn't certain. Then don't delete the account, or its owner goes on paying for nothing.
    """
    customer = await _customer(db, account)
    if not customer:
        return
    if stripe is None:
        # Also if they never paid as far as we know: they may have since we last asked.
        raise StripeError("the account has a customer at Stripe, but there is no key")
    try:
        gone = await stripe.ask("DELETE", f"customers/{customer}")
    except StripeError as exc:
        if exc.code != "resource_missing":
            raise
        gone = {"deleted": True}
    if gone.get("deleted") is not True:
        raise StripeError("the customer wasn’t deleted")
    await db.run("DELETE FROM billing WHERE account = ? AND customer = ?", account, customer)


async def close(db: Database, stripe: Stripe | None, account: str) -> None:
    """For an account that is deleted already, in case another tab went to pay meanwhile. If Stripe can't be told now, ``recheck`` tells it."""
    try:
        await end_subscriptions(db, stripe, account)
    except StripeError as exc:
        print(f"ending a deleted account’s subscription failed: {exc}")


async def recheck(db: Database, stripe: Stripe, gone: Callable[[list[str]], Awaitable[list[str]]]) -> None:
    """Once a day, in case a message from Stripe got lost. The ones untried for longest first,
    so that some whose check always fails don't keep it from the others.

    Before them come deleted accounts that went to pay at the last moment, or whose subscription couldn't be ended then.
    ``gone`` picks those whose login is really gone: when deleting failed halfway, its owner may have gone on, and pay again.
    """
    maybe = [r["account"] for r in await db.all("SELECT account FROM billing WHERE account IN (SELECT id FROM forgotten_accounts) ORDER BY tried_at")]
    ended, unknown = set(), None
    try:
        for n in range(0, len(maybe), 500):
            ended.update(await gone(maybe[n : n + 500]))
    except Exception as exc:  # the others needn't wait for that
        unknown = exc
    rows = await db.all("SELECT account, customer FROM billing ORDER BY MAX(checked_at, tried_at) LIMIT ?", CHECKED_PER_DAY)
    # Apart, so that failures among the ones don't stop the others.
    await _try_each(db, [(account, partial(end_subscriptions, db, stripe, account)) for account in maybe if account in ended])
    await _try_each(db, [(r["account"], partial(sync, db, stripe, r["customer"])) for r in rows if r["account"] not in ended])
    if unknown:
        raise unknown  # so that this is tried again


async def _try_each(db: Database, jobs: list[tuple[str, Callable[[], Awaitable]]]) -> None:
    failed = 0
    for account, job in jobs:
        await db.run("UPDATE billing SET tried_at = ? WHERE account = ?", datetime.now(timezone.utc).isoformat(timespec="microseconds"), account)
        try:
            await job()
            failed = 0
        except StripeError as exc:
            print(f"checking a subscription failed: {exc}")
            failed += 1
            if failed == FAILURES_IN_A_ROW:
                return


def customer_in(body: bytes, signature: str, secret: str, now: float | None = None) -> str | None:
    """The customer whose subscription a message from Stripe is about, or None if it is about something else.

    Raises ValueError unless Stripe signed exactly this, just now: https://docs.stripe.com/webhooks#verify-manually
    """
    parts = [part.partition("=") for part in signature.split(",")]
    stamp = next((v for k, _, v in parts if k.strip() == "t"), "")
    if not (stamp.isascii() and stamp.isdigit() and len(stamp) < 12) or abs((time.time() if now is None else now) - int(stamp)) > SIGNED_WITHIN_S:
        raise ValueError("no signature from just now")
    expected = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected.encode(), v.encode("utf-8", "surrogateescape")) for k, _, v in parts if k.strip() == "v1"):
        raise ValueError("not signed by Stripe")
    event = read_json(body.decode())
    if not str(event.get("type", "")).startswith("customer.subscription."):
        return None
    customer = event["data"]["object"]["customer"]
    return customer if isinstance(customer, str) else customer["id"]
