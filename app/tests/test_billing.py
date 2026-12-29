"""The paid plan, with Stripe played by a stand-in that keeps customers and subscriptions."""

import asyncio
import hashlib
import hmac
import json
import re
import time
import types
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from reader_core import billing
from reader_core.billing import StripeError, checkout, close, customer_in, end_subscriptions, plan_of, recheck, sync
from reader_core.http import HttpResponse, HttpxFetcher
from reader_core.limits import ALLOWED, FREE_TOPICS, OWNER, PAID_TOPICS, AccountTokens, take, topic_limit
from reader_core.localdb import SqliteDatabase
from reader_core.login import LoginDown, Person
from reader_core.store import Deployment, EditionStore
from reader_core.upkeep import expect_leftovers, forget_account, forget_deleted_accounts

from .conftest import json_resp
from .test_entry import HOME, Step, entry, get, location, post
from .test_limits import FORM, names, topic

SETTINGS = {"STRIPE_SECRET_KEY": "sk_test_1", "STRIPE_WEBHOOK_SECRET": "whsec_1", "STRIPE_PRICE_MONTH": "price_m", "STRIPE_PRICE_YEAR": "price_y", "STRIPE_MANAGED_PAYMENTS": "on"}
ENV = {**SETTINGS, "LOGIN": object()}
MONTH = 1_800_000_000  # 2027-01-15


def subscription(n="1", status="active", every="month", until=MONTH, **more) -> dict:
    return {"id": f"sub_{n}", "status": status, "cancel_at": None, "cancel_at_period_end": False,
            "items": {"data": [{"current_period_end": until, "price": {"recurring": {"interval": every}}}]}, **more}


class FakeStripe:
    """Stripe's API, as far as billing.py uses it."""

    def __init__(self):
        self.customers, self.deleted, self.calls, self.down = {}, set(), [], False
        self.prices = {"price_m": (400, "month"), "price_y": (4000, "year")}
        self.page = "https://checkout.stripe.com/c/pay/cs_1"
        self.pages, self.once = [], {}  # pages to pay on, and customers by idempotency key

    async def request(self, method, url, *, headers=None, json_body=None, form=None, cut=False):
        if self.down:
            raise ConnectionError("offline")
        assert headers["Authorization"] == "Bearer sk_test_1" and headers["Stripe-Version"] == billing.VERSION and json_body is None
        parts = urlsplit(url)
        assert url.startswith("https://api.stripe.com/v1/")
        what, _, name = parts.path.removeprefix("/v1/").partition("/")
        self.calls.append((method, parts.path.removeprefix("/v1/"), form))
        if (method, what) == ("GET", "subscriptions"):
            asked = parse_qs(parts.query)
            assert asked["status"] == ["all"]
            customer = asked["customer"][0]
            return json_resp({"data": self.customers[customer]}) if customer in self.customers else self.missing()
        if (method, what) == ("GET", "prices"):
            amount, every = self.prices[name]
            return json_resp({"unit_amount": amount, "currency": "usd", "recurring": {"interval": every, "interval_count": 1}})
        if (method, what) == ("POST", "customers"):
            await asyncio.sleep(0)  # so that two at once overlap
            made = self.once.setdefault(headers["Idempotency-Key"], f"cus_{len(self.customers) + 1}")
            self.customers.setdefault(made, [])
            return json_resp({"id": made})
        if (method, what) == ("DELETE", "customers"):
            return json_resp({"id": name, "deleted": True}) if self.customers.pop(name, None) is not None else self.missing()
        if (method, what) == ("GET", "checkout"):
            asked = parse_qs(parts.query)
            if name != "sessions":
                return json_resp(next(p for p in self.pages if name == f"sessions/{p['id']}"))
            assert asked["status"] == ["open"]
            return json_resp({"data": [p for p in self.pages if p["customer"] == asked["customer"][0] and p["status"] == "open"]})
        if name.endswith("/expire"):
            page = next(p for p in self.pages if name == f"sessions/{p['id']}/expire")
            if page["status"] != "open":
                return json_resp({"error": {"type": "invalid_request_error"}}, 400)
            page["status"] = "expired"
            return json_resp(page)
        if form["customer"] not in self.customers or form["customer"] in self.deleted:
            return self.missing()
        if what == "checkout":
            self.pages.append({"id": f"cs_{len(self.pages)}", "created": len(self.pages), "customer": form["customer"], "status": "open", "url": self.page, "metadata": {"every": form["metadata[every]"]}})
            await asyncio.sleep(0)
            return json_resp(self.pages[-1])
        return json_resp({"url": "https://billing.stripe.com/p/session/1"})

    def open_pages(self):
        return [p["metadata"]["every"] for p in self.pages if p["status"] == "open"]

    def missing(self):
        return json_resp({"error": {"type": "invalid_request_error", "code": "resource_missing"}}, 404)

    def asked(self, path):
        return [form for method, p, form in self.calls if method == "POST" and p == path]


@pytest.fixture
def db(monkeypatch):
    db = SqliteDatabase()
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    return db


@pytest.fixture
def fake(monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(entry, "WorkersFetcher", lambda *a, **k: fake)
    return fake


@pytest.fixture
def stripe(fake):
    return billing.connect(fake, SETTINGS.get)


@pytest.fixture
def signed_in(monkeypatch):
    """Bob, signed in with a login."""
    person = Person("bob", "bob@x.example", True)

    class Login:
        cookies = []

        async def who(self):
            return person

        async def sign_ups(self):
            return True

        async def agents(self):
            return []

        linked = agents

        async def gone(self, ids):
            return []

    monkeypatch.setattr(entry, "login_of", lambda req: Login())
    return person


async def nobody(ids):
    """Whose login is gone."""
    return []


async def pay(db, fake, *subscriptions, account="bob", customer="cus_1"):
    """As if they paid some time ago."""
    fake.customers[customer] = list(subscriptions or [subscription()])
    await db.run("INSERT OR IGNORE INTO billing (account, customer) VALUES (?, ?)", account, customer)
    await sync(db, billing.connect(fake, SETTINGS.get), customer)


async def tell(fake, kind="customer.subscription.updated", customer="cus_1", secret="whsec_1", at=None, body=None, **env):
    """A message from Stripe. Returns the status of the answer."""
    body = body if body is not None else json.dumps({"type": kind, "data": {"object": {"customer": customer}}}).encode()
    at = int(time.time() if at is None else at)
    signed = hmac.new(secret.encode(), f"{at}.".encode() + body, hashlib.sha256).hexdigest()
    env = types.SimpleNamespace(**{"DB": None, "ACCESS_AUD": "app-1", **ENV, **env})
    app = httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": env}, r, send))
    async with httpx.AsyncClient(transport=app, base_url=HOME) as client:
        return (await client.post("/stripe/webhook", content=body, headers={"stripe-signature": f"t={at},v1={signed}"})).status_code


# --- paying ---


@pytest.mark.parametrize("every, price", [("month", "price_m"), ("year", "price_y")])
async def test_from_the_button_to_the_paid_plan(db, fake, signed_in, every, price):
    body = (await get("/plan", **ENV))[2]
    assert "free plan" in body and "$4 a month or $40 a year" in body and f"0 of {FREE_TOPICS} topics" in body
    status, headers, body = await post("/plan/subscribe", {"every": every}, access=None, **ENV)
    assert status == 200 and f"0; url={fake.page}" in body
    assert fake.asked("customers") == [{"email": "bob@x.example", "metadata[account]": "bob"}]
    assert fake.asked("checkout/sessions") == [{
        "mode": "subscription", "customer": "cus_1", "line_items[0][price]": price, "line_items[0][quantity]": "1", "metadata[every]": every,
        "success_url": f"{HOME}/plan/done", "cancel_url": f"{HOME}/plan", "managed_payments[enabled]": "true"}]
    assert await topic_limit(db, "bob") == FREE_TOPICS  # nothing is paid yet
    assert "few minutes" in (await get("/plan/done", **ENV))[2]
    fake.customers["cus_1"] = [subscription(every=every)]
    body = (await get("/plan/done", **ENV))[2]
    assert f"paid plan, for ${4 if every == 'month' else 40} a {every}" in body and "renews on" in body and "2027" in body and "few minutes" not in body
    assert await topic_limit(db, "bob") == PAID_TOPICS
    # Again, as from another tab: nobody pays twice.
    assert location(await post("/plan/subscribe", {"every": every}, access=None, **ENV)) == "/plan"
    assert len(fake.pages) == 1 and len(fake.customers) == 1


async def test_a_message_from_stripe_is_enough(db, fake, signed_in):
    await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)
    fake.customers["cus_1"] = [subscription()]
    assert await tell(fake, "customer.subscription.created") == 200
    assert (await plan_of(db, "bob")).paid


async def test_without_managed_payments_it_is_not_asked_for(db, fake):
    stripe = billing.connect(fake, {**SETTINGS, "STRIPE_MANAGED_PAYMENTS": None}.get)
    await checkout(db, stripe, "bob", "b@x.example", "month", HOME)
    assert "managed_payments[enabled]" not in fake.asked("checkout/sessions")[0]


async def test_nobody_is_sent_to_pay_another_price_or_to_another_site(db, fake, signed_in):
    fake.prices["price_m"] = (900, "month")
    status, _, body = await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)
    assert status == 502 and "Nothing was changed" in body and not fake.asked("checkout/sessions")
    fake.prices["price_m"], fake.page = (400, "month"), "https://checkout.stripe.com.evil.example/"
    status, _, body = await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)
    assert status == 502 and "evil" not in body
    assert (await post("/plan/subscribe", {"every": "week"}, access=None, **ENV))[0] == 422


async def test_a_customer_that_stripe_lost_is_made_again(db, fake, stripe):
    """As after changing from Stripe's test mode to the real one."""
    await pay(db, fake)
    del fake.customers["cus_1"]
    fake.customers["cus_other"] = []
    assert await checkout(db, stripe, "bob", "b@x.example", "month", HOME) == fake.page
    assert await db.all("SELECT customer, paid FROM billing") == [{"customer": "cus_2", "paid": 0}]


async def test_a_customer_deleted_at_stripe_can_pay_again(db, fake, stripe):
    """Stripe still tells what a deleted customer had, but sells them nothing."""
    await pay(db, fake)
    fake.customers["cus_1"], fake.deleted = [subscription(status="canceled")], {"cus_1"}
    assert await checkout(db, stripe, "bob", "b@x.example", "month", HOME) == fake.page
    assert await db.all("SELECT customer FROM billing") == [{"customer": "cus_2"}]


async def test_changing_or_cancelling_is_done_on_stripes_page(db, fake, signed_in):
    assert location(await post("/plan/manage", access=None, **ENV)) == "/plan"  # never paid
    await pay(db, fake)
    assert "https://billing.stripe.com/p/session/1" in (await post("/plan/manage", access=None, **ENV))[2]
    assert fake.asked("billing_portal/sessions") == [{"customer": "cus_1", "return_url": f"{HOME}/plan/done"}]


async def test_when_stripe_is_down_the_pages_say_so(db, fake, signed_in):
    await pay(db, fake)
    fake.down = True
    assert (await post("/plan/manage", access=None, **ENV))[0] == 502
    status, _, body = await get("/plan/done", **ENV)
    assert status == 200 and "few minutes" in body and "paid plan" in body  # still as it was
    assert await tell(fake) == 503  # so that it comes again
    assert (await plan_of(db, "bob")).paid


# --- paying twice ---


async def test_a_second_page_to_pay_on_closes_the_first(db, fake, stripe):
    for every in ("month", "year"):
        assert await checkout(db, stripe, "bob", "b@x.example", every, HOME)
    assert fake.open_pages() == ["year"]


async def test_two_at_once_leave_one_page_and_one_customer(db, fake, stripe):
    got = await asyncio.gather(*(checkout(db, stripe, "bob", "b@x.example", every, HOME) for every in ("month", "year", "month", "month")), return_exceptions=True)
    assert len(fake.open_pages()) <= 1 and list(fake.customers) == ["cus_1"]
    assert all(g == fake.page or isinstance(g, StripeError) for g in got)


async def test_a_double_click_still_leads_to_the_page(db, fake, stripe):
    got = await asyncio.gather(*(checkout(db, stripe, "bob", "b@x.example", "month", HOME) for _ in range(4)))
    assert got == [fake.page] * 4 and len(fake.open_pages()) == 1


async def test_someone_who_pays_on_the_first_page_meanwhile_gets_no_second(db, fake, stripe, monkeypatch):
    await checkout(db, stripe, "bob", "b@x.example", "month", HOME)
    ask = billing.Stripe.ask

    async def paid_meanwhile(self, method, path, fields=None, once=""):
        got = await ask(self, method, path, fields, once)
        if (method, path) == ("POST", "checkout/sessions"):
            fake.pages[0]["status"], fake.customers["cus_1"] = "complete", [subscription()]
        return got

    monkeypatch.setattr(billing.Stripe, "ask", paid_meanwhile)
    assert await checkout(db, stripe, "bob", "b@x.example", "year", HOME) is None
    assert not fake.open_pages() and (await plan_of(db, "bob")).paid


async def test_a_page_that_cannot_be_closed_means_no_new_one(db, fake, stripe, monkeypatch):
    await checkout(db, stripe, "bob", "b@x.example", "month", HOME)
    ask = billing.Stripe.ask

    async def refuse(self, method, path, fields=None, once=""):
        if path == "checkout/sessions/cs_0/expire":
            raise StripeError("HTTP 400")
        return await ask(self, method, path, fields, once)

    monkeypatch.setattr(billing.Stripe, "ask", refuse)
    with pytest.raises(StripeError):
        await checkout(db, stripe, "bob", "b@x.example", "year", HOME)
    assert fake.open_pages() == ["month"]


# --- what counts as paid ---


async def test_a_payment_that_stays_late_ends_the_plan(db, fake, stripe, signed_in):
    await pay(db, fake, subscription(status="past_due"))
    await db.run("UPDATE billing SET late_since = date('now', '-29 days')")
    await recheck(db, stripe, nobody)
    assert (await plan_of(db, "bob")).paid
    await db.run("UPDATE billing SET late_since = date('now', '-31 days')")
    await recheck(db, stripe, nobody)
    plan = await plan_of(db, "bob")
    assert plan.late and not plan.paid and await topic_limit(db, "bob") == FREE_TOPICS
    body = (await get("/plan", **ENV))[2]
    assert "on the free plan now" in body and 'action="/plan/manage"' in body and "/plan/subscribe" not in body
    assert await checkout(db, stripe, "bob", "b@x.example", "month", HOME) is None  # or there would be two
    fake.customers["cus_1"] = [subscription()]
    await recheck(db, stripe, nobody)
    assert await plan_of(db, "bob") == billing.Plan(True, False, "month", "2027-01-15")


@pytest.mark.parametrize("subscriptions, paid, late, ending", [
    ([], False, False, False),
    ([subscription(status="incomplete")], False, False, False),
    ([subscription(status="canceled")], False, False, False),
    ([subscription(status="unpaid")], False, True, False),
    ([subscription(status="paused")], False, False, False),
    ([subscription(status="past_due")], True, True, False),
    ([subscription(cancel_at_period_end=True)], True, False, True),
    ([subscription(cancel_at=MONTH)], True, False, True),  # how the customer portal says it
    ([subscription("1", "canceled"), subscription("2")], True, False, False),
    ([subscription("1", "past_due", until=MONTH + 9_000_000), subscription("2")], True, False, False),
])
async def test_what_counts_as_paid(db, fake, subscriptions, paid, late, ending):
    await pay(db, fake)
    fake.customers["cus_1"] = subscriptions
    assert await tell(fake) == 200
    plan = await plan_of(db, "bob")
    assert (plan.paid, plan.late, plan.ending) == (paid, late, ending)
    assert plan.until == ("2027-01-15" if paid else None)


async def test_nor_is_one_whose_retries_are_over(db, fake, stripe, signed_in):
    await pay(db, fake, subscription(status="unpaid"))
    body = (await get("/plan", **ENV))[2]
    assert "on the free plan now" in body and 'action="/plan/manage"' in body and "/plan/subscribe" not in body and await topic_limit(db, "bob") == FREE_TOPICS
    assert await checkout(db, stripe, "bob", "b@x.example", "month", HOME) is None and not fake.pages
    fake.customers["cus_1"] = [subscription()]
    assert await tell(fake) == 200 and await plan_of(db, "bob") == billing.Plan(True, False, "month", "2027-01-15")


async def test_a_paused_subscription_is_not_a_reason_to_sell_another(db, fake, stripe, signed_in):
    await pay(db, fake, subscription(status="paused"))
    assert (await plan_of(db, "bob")).paused and await topic_limit(db, "bob") == FREE_TOPICS
    body = (await get("/plan", **ENV))[2]
    assert "is paused" in body and 'action="/plan/manage"' in body and "/plan/subscribe" not in body
    assert await checkout(db, stripe, "bob", "b@x.example", "month", HOME) is None and not fake.pages
    fake.customers["cus_1"] = [subscription()]
    assert await tell(fake) == 200 and (await plan_of(db, "bob")).paid


@pytest.mark.parametrize("subscription_, says", [
    (subscription(status="past_due"), "didn’t go through"), (subscription(cancel_at=MONTH), "It ends on"), (subscription(), "It renews on")])
async def test_the_page_says_how_it_stands(db, fake, signed_in, subscription_, says):
    await pay(db, fake, subscription_)
    body = (await get("/plan", **ENV))[2]
    assert says in body and 'action="/plan/manage"' in body and "/plan/subscribe" not in body


async def test_the_answer_asked_for_last_wins(db, fake, stripe):
    await pay(db, fake)
    await db.run("UPDATE billing SET checked_at = '9999'")
    fake.customers["cus_1"] = []
    await sync(db, stripe, "cus_1")
    assert (await plan_of(db, "bob")).paid


async def test_an_answer_that_cannot_be_read_changes_nothing(db, fake):
    await pay(db, fake)
    fake.customers["cus_1"] = [{"status": "active"}]
    assert await tell(fake) == 503
    assert (await plan_of(db, "bob")).paid


async def test_the_daily_check_makes_up_for_lost_messages(db, fake, stripe):
    await pay(db, fake)
    await pay(db, fake, account="ann", customer="cus_2")
    fake.customers["cus_1"] = []
    del fake.customers["cus_2"]
    await recheck(db, stripe, nobody)
    assert not (await plan_of(db, "bob")).paid and not (await plan_of(db, "ann")).paid


async def test_the_daily_check_gets_to_everyone_and_stops_when_stripe_is_down(db, fake, stripe, monkeypatch):
    monkeypatch.setattr(billing, "CHECKED_PER_DAY", 6)
    for n in range(10):
        fake.customers[f"c{n}"] = [subscription()]
        await db.run("INSERT INTO billing (account, customer, paid, checked_at) VALUES (?, ?, 1, '2026')", f"a{n}", f"c{n}")
    await db.run("INSERT INTO billing (account, customer, checked_at) VALUES ('lost', 'cx', '2026-01')")
    fake.customers["cx"] = [subscription()]
    for _ in range(2):
        await recheck(db, stripe, nobody)
    assert (await plan_of(db, "lost")).paid
    fake.down, asked = True, []
    monkeypatch.setattr(billing, "sync", lambda db, stripe, customer: asked.append(customer) or stripe.ask("GET", "x"))
    await recheck(db, stripe, nobody)
    assert len(asked) == billing.FAILURES_IN_A_ROW


async def test_customers_whose_check_always_fails_do_not_hold_up_the_others(db, fake, stripe):
    for n in range(billing.FAILURES_IN_A_ROW):
        fake.customers[f"c{n}"] = [{"status": "active"}]
        await db.run("INSERT INTO billing (account, customer) VALUES (?, ?)", f"a{n}", f"c{n}")
    fake.customers["cx"] = [subscription()]
    await db.run("INSERT INTO billing (account, customer, checked_at) VALUES ('lost', 'cx', '2026')")
    for _ in range(2):
        await recheck(db, stripe, nobody)
    assert (await plan_of(db, "lost")).paid


async def test_failures_among_customers_do_not_keep_deleted_accounts_paying(db, fake, stripe):
    async def gone(ids):
        return [i for i in ids if i.startswith("gone")]

    for n in range(billing.FAILURES_IN_A_ROW):
        fake.customers[f"c{n}"] = [{"status": "active"}]
        await db.run("INSERT INTO billing (account, customer) VALUES (?, ?)", f"a{n}", f"c{n}")
    await pay(db, fake, account="gone", customer="cx")
    await expect_leftovers(db, "gone")
    await recheck(db, stripe, gone)
    assert "cx" not in fake.customers


async def test_deleted_accounts_that_cannot_be_ended_do_not_hold_up_others(db, fake, stripe, monkeypatch):
    async def gone(ids):
        return ids

    ask = billing.Stripe.ask

    async def refuse(self, method, path, fields=None, once=""):
        if method == "DELETE" and path != "customers/cx":
            raise StripeError("HTTP 400")
        return await ask(self, method, path, fields, once)

    monkeypatch.setattr(billing.Stripe, "ask", refuse)
    for n in range(billing.FAILURES_IN_A_ROW):
        await pay(db, fake, account=f"a{n}", customer=f"c{n}")
        await expect_leftovers(db, f"a{n}")
    await pay(db, fake, account="last", customer="cx")
    await expect_leftovers(db, "last")
    await pay(db, fake)
    fake.customers["cus_1"] = []
    for _ in range(2):
        await recheck(db, stripe, lambda ids: gone([i for i in ids if i != "bob"]))
    assert "cx" not in fake.customers and not (await plan_of(db, "bob")).paid


async def test_only_the_daily_run_checks_everyone(db, fake):
    await pay(db, fake)
    await EditionStore(db, "bob").add_topic(topic(1))
    before = len(fake.calls)
    for payload in ({"feeds": ["none"]}, {"account": "nobody"}):
        event = {"payload": payload, "timestamp": entry.datetime(2026, 12, 23, 11, tzinfo=entry.timezone.utc), "instanceId": "run"}
        await entry.EditionWorkflow(None, types.SimpleNamespace(DB=None, **ENV)).run(event, Step())
    assert len(fake.calls) == before


async def test_the_daily_run_checks_and_goes_on_without_stripe(db, fake):
    await pay(db, fake)
    fake.customers["cus_1"] = []
    event = {"payload": {}, "timestamp": entry.datetime(2026, 12, 23, 11, tzinfo=entry.timezone.utc), "instanceId": "run"}
    env = types.SimpleNamespace(DB=None, **ENV)
    fake.down = True
    assert await entry.EditionWorkflow(None, env).run(event, Step()) == []
    assert (await plan_of(db, "bob")).paid
    fake.down = False
    await entry.EditionWorkflow(None, env).run(event, Step())
    assert not (await plan_of(db, "bob")).paid


# --- messages from Stripe ---


async def test_only_stripes_own_messages_count(db, fake):
    await pay(db, fake)
    before = len(fake.calls)
    assert await tell(fake, secret="whsec_2") == 400
    assert await tell(fake, at=time.time() - 3600) == 400
    assert await tell(fake, at=time.time() + 3600) == 400
    assert await tell(fake, body=b"[]") == 400 and await tell(fake, body=b"{") == 400
    assert await tell(fake, body=b"[" * 200_000) == 400 and await tell(fake, body=b"\xff") == 400
    assert await tell(fake, "customer.subscription.updated", body=b'{"type": "customer.subscription.updated"}') == 400
    assert await tell(fake, body=b"x" * (entry.MAX_MESSAGE_BYTES + 1)) == 413
    assert len(fake.calls) == before


async def test_messages_about_anything_else_are_taken_and_left(db, fake):
    before = len(fake.calls)
    assert await tell(fake, "invoice.paid") == 200
    assert await tell(fake, customer="cus_of_another_app") == 200
    assert len(fake.calls) == before


@pytest.mark.parametrize("signature", ["", "t=", "v1=x", "t=²,v1=x", "t=1,v1=é", "t=99999999999999999999,v1=x", "nonsense"])
def test_odd_signatures_are_refused(signature):
    with pytest.raises(ValueError):
        customer_in(b"{}", signature, "whsec_1")


def test_one_right_signature_among_several_is_enough():
    """As while a secret is being replaced."""
    body = b'{"type": "customer.subscription.deleted", "data": {"object": {"customer": {"id": "cus_1"}}}}'
    right = hmac.new(b"whsec_1", b"100." + body, hashlib.sha256).hexdigest()
    assert customer_in(body, f"t=100,v0=x,v1=wrong,v1={right},new=1", "whsec_1", now=120) == "cus_1"
    with pytest.raises(ValueError):
        customer_in(body, f"t=100,v0={right}", "whsec_1", now=120)


# --- who can see it ---


@pytest.mark.parametrize("missing", ["LOGIN", *billing.SECRETS, *billing.PRICE_IDS.values()])
async def test_without_all_of_it_nothing_is_sold(db, fake, signed_in, missing):
    env = {**ENV, missing: None}
    for path in ("/plan", "/plan/done"):
        assert (await get(path, **env))[0] == 404
    for path in ("/plan/subscribe", "/plan/manage"):
        assert (await post(path, {"every": "month"}, access=None, **env))[0] == 404
    if missing not in billing.PRICE_IDS.values():
        assert (await post("/stripe/webhook", access=None, **env))[0] == 404
    assert "/plan" not in (await get("/topics", **env))[2]
    assert "What it costs" not in (await get("/about", CONTACT_EMAIL="p@x.example", **env))[2]


async def test_people_who_paid_can_still_cancel_when_nothing_is_sold(db, fake, signed_in):
    await pay(db, fake)
    env = {**ENV, "STRIPE_PRICE_YEAR": None}
    assert 'action="/plan/manage"' in (await get("/plan", **env))[2] and 'href="/plan"' in (await get("/account", **env))[2]
    assert "https://billing.stripe.com/" in (await post("/plan/manage", access=None, **env))[2]
    fake.customers["cus_1"] = []
    assert await tell(fake, STRIPE_PRICE_YEAR=None) == 200
    assert (await get("/plan", **env))[0] == 404


async def test_a_number_of_topics_set_by_hand_is_not_sold_over(db, fake, signed_in):
    await db.run("INSERT INTO account_limits VALUES ('bob', 10, NULL)")
    body = (await get("/plan", **ENV))[2]
    assert "wouldn’t change it" in body and "/plan/subscribe" not in body
    assert (await post("/plan/subscribe", {"every": "month"}, access=None, **ENV))[0] == 409 and not fake.calls
    for n in range(12):
        await db.run("UPDATE account_limits SET topics = 12")
        await EditionStore(db, "bob").add_topic(topic(n))
    await db.run("UPDATE account_limits SET topics = 10")
    for path in ("/topics", "/topics/new", "/f/t-11"):
        assert "/plan" not in (await get(path, **ENV))[2]


async def test_whoever_pays_cannot_become_the_owner(db, fake):
    """The owner has no plan page, so couldn't cancel."""
    await pay(db, fake)
    assert not await Deployment(db).claim_owner("bob")
    fake.customers["cus_1"] = []
    await tell(fake)
    assert not await Deployment(db).claim_owner("bob")  # may have a page to pay on open


async def test_claiming_while_going_to_pay_leaves_nothing_to_pay(db, fake, signed_in, monkeypatch):
    ask = billing.Stripe.ask

    async def claimed_meanwhile(self, method, path, fields=None, once=""):
        if (method, path) == ("POST", "checkout/sessions"):
            await db.run("INSERT INTO owner_login VALUES (1, 'bob', '')")
        return await ask(self, method, path, fields, once)

    monkeypatch.setattr(billing.Stripe, "ask", claimed_meanwhile)
    assert location(await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)) == "/"
    assert not fake.customers and not await db.all("SELECT * FROM billing")


async def test_claiming_closes_a_page_to_pay_on(db, fake, signed_in, monkeypatch):
    async def yes(req):
        return True

    monkeypatch.setattr(entry, "can_claim", yes)
    await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)
    fake.customers["cus_1"] = [subscription()]  # paid, and we haven't heard yet
    assert (await post("/account/claim", access=None, **ENV))[0] == 409 and (await plan_of(db, "bob")).paid
    fake.customers["cus_1"] = []
    fake.down = True
    assert (await post("/account/claim", access=None, **ENV))[0] == 502
    fake.down = False
    assert location(await post("/account/claim", access=None, **ENV)) == "/"
    assert not fake.customers and await Deployment(db).owner_login() == "bob"


async def test_the_price_is_public_and_the_plan_page_is_not(db, fake, monkeypatch):
    assert "$4 a month or $40 a year" in (await get("/about", CONTACT_EMAIL="p@x.example", **ENV))[2]

    class Nobody:
        cookies = []

        async def who(self):
            return None

    monkeypatch.setattr(entry, "login_of", lambda req: Nobody())
    assert location(await get("/plan", **ENV)) == "/sign-in"
    for path in ("/plan/subscribe", "/plan/manage"):
        assert (await post(path, {"every": "month"}, access=None, **ENV))[0] == 401


@pytest.mark.parametrize("path", ["/plan/subscribe", "/plan/manage"])
@pytest.mark.parametrize("origin", [None, "https://evil.example"])
async def test_another_site_cannot_press_the_buttons(db, fake, signed_in, path, origin):
    assert (await post(path, {"every": "month"}, access=None, origin=origin, **ENV))[0] == 403 and not fake.calls


async def test_the_owner_has_nothing_to_buy(db, fake, signed_in):
    await db.run("INSERT INTO owner_login VALUES (1, 'bob', '')")
    assert (await get("/plan", **ENV))[0] == 404
    assert "/plan" not in (await get("/topics", **ENV))[2] and "/plan" not in (await get("/account", **ENV))[2]


async def test_the_way_there(db, fake, signed_in):
    bob = EditionStore(db, "bob")
    assert 'href="/plan"' in (await get("/account", **ENV))[2]
    for n in range(FREE_TOPICS):
        await bob.add_topic(topic(n))
    assert f"up to {PAID_TOPICS} topics" in (await get("/topics", **ENV))[2]
    status, _, body = await get("/topics/new", **ENV)
    assert status == 409 and 'href="/plan"' in body
    await pay(db, fake)
    assert 'href="/plan"' not in (await get("/topics", **ENV))[2] and (await get("/topics/new", **ENV))[0] == 200


# --- what it gives ---


async def test_more_topics_and_what_happens_to_them_when_it_ends(db, fake, signed_in):
    bob = EditionStore(db, "bob")
    await pay(db, fake)
    for n in range(PAID_TOPICS):
        assert await bob.add_topic(topic(n))
    assert not await bob.add_topic(topic("x")) and not await bob.paused()
    assert len(await Deployment(db).topics()) == PAID_TOPICS
    fake.customers["cus_1"] = []
    await tell(fake, "customer.subscription.deleted")
    assert len(await names(bob)) == PAID_TOPICS  # nothing is lost
    first = [f"t-{n}" for n in range(FREE_TOPICS)]
    assert [t for _, t in await Deployment(db).topics()] == first
    assert await bob.paused() == {f"t-{n}" for n in range(FREE_TOPICS, PAID_TOPICS)}
    assert "This topic is paused" in (await get("/f/t-9", **ENV))[2] and "This topic is paused" not in (await get("/f/t-0", **ENV))[2]
    body = (await get("/topics", **ENV))[2]
    assert "Topic 9 (paused)" in body and "Topic 0 (paused)" not in body and f"but your plan has room for {FREE_TOPICS}" in body
    status, _, body = await post("/topics/t-9/build", access=None, **ENV)
    assert status == 409 and "is paused" in body and not await bob.active_build("t-9")
    assert (await post("/topics", FORM, access=None, **ENV))[0] == 409
    await bob.set_topic_removed("t-1", True)  # makes room for the next one
    assert [t for _, t in await Deployment(db).topics()] == ["t-0", "t-2", "t-3"]
    await pay(db, fake)
    assert not await bob.paused()


async def test_the_owner_and_limits_set_by_hand_come_first(db, fake):
    owner, bob = EditionStore(db, OWNER), EditionStore(db, "bob")
    await pay(db, fake)
    for n in range(5):
        await owner.add_topic(topic(f"o{n}"))
        await bob.add_topic(topic(n))
    await db.run("INSERT INTO account_limits VALUES ('bob', 2, NULL)")
    assert await topic_limit(db, "bob") == 2 and not await owner.paused() and len(await bob.paused()) == 3
    assert [t for _, t in await Deployment(db).topics()] == [*(f"t-o{n}" for n in range(5)), "t-0", "t-1"]


async def test_the_paid_plans_topics_come_before_the_free_ones(db, fake):
    for n, account in enumerate(["a", "b", "c", "bob", "d"]):
        await EditionStore(db, account).add_topic(topic(n))
    await pay(db, fake)
    assert (await Deployment(db).topics())[0] == ("bob", "t-3")


@pytest.mark.parametrize("what", ["tokens", "builds", "drafts", "storage"])
async def test_paid_use_and_free_use_are_apart(db, fake, what):
    allowed = ALLOWED[what]
    await pay(db, fake)
    for n in range(allowed.together // allowed.each):
        assert await take(db, f"a{n}", what, allowed.each)
    assert not await take(db, "late", what, allowed.each)
    assert await take(db, "bob", what, allowed.paid) and not await take(db, "bob", what)
    await db.run("DELETE FROM account_usage WHERE account <> 'bob'")
    assert await take(db, "late", what, allowed.each)  # what Bob used doesn't count for the others


async def test_web_searches_are_shared_by_all(db, fake):
    allowed = ALLOWED["searches"]
    await pay(db, fake)
    await db.run("INSERT INTO account_usage VALUES (?, 'searches', 'others', ?)", entry.datetime.now(entry.timezone.utc).date().isoformat(), allowed.together - 1)
    assert await take(db, "bob", "searches") and not await take(db, "bob", "searches") and not await take(db, "ann", "searches")


# --- deleting an account ---


async def test_ending_what_a_deleted_account_pays_for(db, fake, stripe):
    await end_subscriptions(db, None, "ann")  # never paid
    await pay(db, fake)
    with pytest.raises(StripeError):
        await end_subscriptions(db, None, "bob")
    fake.down = True
    with pytest.raises(StripeError):
        await end_subscriptions(db, stripe, "bob")
    fake.down = False
    await end_subscriptions(db, stripe, "bob")
    assert not fake.customers and not await db.all("SELECT * FROM billing")
    await end_subscriptions(db, stripe, "bob")  # again, after something else failed
    await db.run("INSERT INTO billing (account, customer) VALUES ('bob', 'cus_9')")
    with pytest.raises(StripeError):  # they may have paid since we last asked
        await end_subscriptions(db, None, "bob")


async def test_deleting_an_account_ends_its_plan_first(db, fake, signed_in, monkeypatch):
    await pay(db, fake)
    await EditionStore(db, "bob").add_topic(topic(1))
    login, deleted = entry.login_of(None), []

    async def delete(person):
        deleted.append(1)
        await pay(db, fake, customer="cus_2")  # in another tab, just now

    login.delete = delete
    monkeypatch.setattr(entry, "login_of", lambda req: login)
    fake.down = True
    status, _, body = await post("/account/delete", {"email": "bob@x.example"}, access=None, **ENV)
    assert status == 502 and "nothing was deleted" in body and not deleted and await names(EditionStore(db, "bob"))
    fake.down = False
    assert (await post("/account/delete", {"email": "bob@x.example"}, access=None, **ENV))[0] == 200
    assert deleted and not fake.customers and not await db.all("SELECT * FROM billing") and not await names(EditionStore(db, "bob"))


async def test_when_the_login_is_down_nothing_is_deleted(db, fake, signed_in, monkeypatch):
    async def down(ids):
        raise LoginDown("gone")

    await pay(db, fake)
    await EditionStore(db, "bob").add_topic(topic(1))
    login = entry.login_of(None)
    login.gone = down
    monkeypatch.setattr(entry, "login_of", lambda req: login)
    assert (await post("/account/delete", {"email": "bob@x.example"}, access=None, **ENV))[0] == 503
    assert fake.customers and (await plan_of(db, "bob")).paid and await names(EditionStore(db, "bob"))


async def test_going_to_pay_while_the_account_is_deleted_leaves_nothing_to_pay(db, fake, signed_in, monkeypatch):
    async def gone(ids):
        return ids

    login = entry.login_of(None)
    login.gone = gone
    monkeypatch.setattr(entry, "login_of", lambda req: login)
    body = (await post("/plan/subscribe", {"every": "month"}, access=None, **ENV))[2]
    assert "is deleted" in body and fake.page not in body and not fake.customers and not await db.all("SELECT * FROM billing")


async def test_paying_again_soon_after_the_customer_was_deleted(db, fake, stripe):
    """Stripe then gives the deleted one again for the same idempotency key."""
    await checkout(db, stripe, "bob", "b@x.example", "month", HOME)
    await end_subscriptions(db, stripe, "bob")
    fake.customers["cus_1"], fake.deleted = [], {"cus_1"}
    assert await checkout(db, stripe, "bob", "b@x.example", "month", HOME) == fake.page
    assert await db.all("SELECT customer FROM billing") == [{"customer": "cus_2"}]


async def test_a_deleted_accounts_subscription_is_ended_later_if_stripe_was_down(db, fake, stripe):
    async def gone(ids):
        return ids

    await pay(db, fake)
    fake.down = True
    await expect_leftovers(db, "bob")
    await close(db, stripe, "bob")
    await db.run("UPDATE forgotten_accounts SET forgotten_at = '2026'")
    await forget_deleted_accounts(db, gone)
    assert fake.customers
    fake.down = False
    await recheck(db, stripe, gone)
    await forget_deleted_accounts(db, gone)
    assert not await db.all("SELECT * FROM forgotten_accounts")
    assert not fake.customers and not await db.all("SELECT * FROM billing")


async def test_someone_whose_deletion_failed_halfway_keeps_what_they_pay_for(db, fake, stripe):
    async def down(ids):
        raise LoginDown("gone")

    await pay(db, fake)
    await expect_leftovers(db, "bob")
    for answer in (nobody, down):
        fake.calls.clear()
        try:
            await recheck(db, stripe, answer)
        except LoginDown:  # so that the step is tried again
            assert answer is down
        assert fake.customers and (await plan_of(db, "bob")).paid
        assert [c[:2] for c in fake.calls] == [("GET", "subscriptions")]  # checked like any other
    await db.run("UPDATE forgotten_accounts SET forgotten_at = '2026'")
    await forget_deleted_accounts(db, nobody)
    assert not await db.all("SELECT * FROM forgotten_accounts") and (await plan_of(db, "bob")).paid


async def test_use_that_was_paid_for_never_counts_as_free(db, fake):
    """Neither when the plan ends nor when the account is deleted."""
    allowed = ALLOWED["tokens"]
    for account in ("bob", "ann"):
        await pay(db, fake, account=account, customer=f"cus_{account}")
        assert await take(db, account, "tokens", allowed.paid)
    await db.run("UPDATE billing SET paid = 0")
    await forget_account(db, "ann")
    for n in range(allowed.together // allowed.each):
        assert await take(db, f"a{n}", "tokens", allowed.each)
    assert not await take(db, "late", "tokens")


async def test_paid_tokens_are_settled_where_they_were_reserved(db, fake):
    await pay(db, fake)
    tokens = AccountTokens(db, "bob")
    assert await tokens.reserve(500_000)
    await db.run("UPDATE billing SET paid = 0")
    await tokens.settle(500_000, 1_000)
    assert await db.all("SELECT what, amount FROM account_usage") == [{"what": "paid tokens", "amount": 1_000}]


# --- small things ---


async def test_errors_never_hold_what_stripe_wrote_or_the_key(stripe, monkeypatch, fake):
    async def refuse(*a, **k):
        return HttpResponse(401, b'{"error": {"type": "invalid_request_error", "message": "Invalid API Key: sk_test_1"}}')

    monkeypatch.setattr(fake, "request", refuse)
    with pytest.raises(StripeError) as caught:
        await stripe.ask("GET", "prices/x")
    assert str(caught.value) == "HTTP 401: invalid_request_error"


async def test_a_form_is_sent_as_one():
    seen = []

    def answer(request):
        seen.append((request.headers["content-type"], request.content))
        return httpx.Response(200)

    await HttpxFetcher(transport=httpx.MockTransport(answer)).request("POST", "https://a.example/", form={"a[b]": "c d"})
    assert seen == [("application/x-www-form-urlencoded", b"a%5Bb%5D=c+d")]


def test_the_policy_names_stripe():
    from reader_core.public_pages import render_privacy
    assert len(re.findall("Stripe", render_privacy("p@x.example"))) >= 4
