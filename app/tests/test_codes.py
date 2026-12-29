"""Codes that give the paid plan without paying."""

import asyncio
import re

import pytest

from reader_core import billing, codes
from reader_core.codes import create, gift_of, redeem, take_back
from reader_core.limits import ALLOWED, FREE_TOPICS, PAID_TOPICS, take, topic_limit
from reader_core.store import Deployment, EditionStore
from reader_core.upkeep import forget_account

from .test_billing import ENV, HOME, db, fake, pay, signed_in, stripe, subscription  # noqa: F401
from .test_entry import get, location, post
from .test_limits import topic

LOGIN = {"LOGIN": object()}  # nothing is sold yet


@pytest.fixture
async def owner(db, signed_in):  # noqa: F811
    await db.run("INSERT INTO owner_login VALUES (1, 'bob', '')")


async def ends(db, account):  # noqa: F811
    """In how many days."""
    return (await db.all("SELECT CAST(julianday(until) - julianday(date('now')) AS INTEGER) AS days FROM plan_code_uses WHERE account = ?", account))[0]["days"]


# --- making them ---


async def test_the_owner_makes_a_code_and_takes_it_back(db, owner):  # noqa: F811
    assert 'href="/codes"' in (await get("/account", **LOGIN))[2]
    assert "Your codes" not in (await get("/codes", **LOGIN))[2]
    assert location(await post("/codes", {"note": " For <Ann>  "}, access=None, **LOGIN)) == "/codes"
    body = (await get("/codes", **LOGIN))[2]
    code = re.search(rf"[{codes.LETTERS}]{{5}}-[{codes.LETTERS}]{{5}}", body)[0]
    assert "For &lt;Ann&gt;" in body and "Not used yet" in body
    assert await redeem(db, "ann", code) is None and await topic_limit(db, "ann") == PAID_TOPICS
    body = (await get("/codes", **LOGIN))[2]
    assert "Used " in body and "Not used yet" not in body
    assert location(await post("/codes/off", {"code": code}, access=None, **LOGIN)) == "/codes"
    assert code not in (await get("/codes", **LOGIN))[2] and await topic_limit(db, "ann") == FREE_TOPICS
    unused = await create(db, "")
    await take_back(db, unused)
    assert "doesn’t work" in await redeem(db, "eve", unused) and "doesn’t work" in await redeem(db, "eve", code)


async def test_the_list_says_when_a_plan_ends(db, owner):  # noqa: F811
    await redeem(db, "ann", await create(db, "", 3))
    assert ", until " in (await get("/codes", **LOGIN))[2]
    await db.run("UPDATE plan_code_uses SET until = date('now')")
    assert ", ended " in (await get("/codes", **LOGIN))[2]


async def test_only_the_owner_can_make_or_see_them(db, signed_in):  # noqa: F811
    code = await create(db, "secret note")
    assert (await get("/codes", **LOGIN))[0] == 404 and "/codes" not in (await get("/account", **LOGIN))[2]
    assert (await post("/codes", {"note": "x"}, access=None, **LOGIN))[0] == 404
    assert (await post("/codes/off", {"code": code}, access=None, **LOGIN))[0] == 404
    assert len(await codes.all_codes(db)) == 1


@pytest.mark.parametrize("path", ["/codes", "/codes/off", "/plan/code"])
@pytest.mark.parametrize("origin", [None, "https://evil.example"])
async def test_another_site_cannot_send_the_forms(db, signed_in, path, origin):  # noqa: F811
    if path != "/plan/code":
        await db.run("INSERT INTO owner_login VALUES (1, 'bob', '')")
    code = await create(db, "")
    assert (await post(path, {"code": code}, access=None, origin=origin, **LOGIN))[0] == 403
    assert len(await codes.all_codes(db)) == 1 and not await db.all("SELECT * FROM plan_code_uses")


# --- using them ---


async def test_from_the_code_to_the_paid_plan_before_anything_is_sold(db, signed_in):  # noqa: F811
    assert (await get("/plan", **LOGIN))[0] == 404 and "/plan" not in (await get("/account", **LOGIN))[2]
    code = await create(db, "", 12)
    assert 'href="/plan"' in (await get("/account", **LOGIN))[2]
    body = (await get("/plan", **LOGIN))[2]
    assert "Have a code?" in body and "free plan" in body and "$" not in body
    status, _, body = await post("/plan/code", {"code": 'nope"<b>'}, access=None, **LOGIN)
    assert status == 422 and "doesn’t work" in body and "&quot;&lt;b&gt;" in body
    assert location(await post("/plan/code", {"code": f" {code.lower().replace('-', ' ')} "}, access=None, **LOGIN)) == "/plan"
    body = (await get("/plan", **LOGIN))[2]
    assert "by a code, at no cost, until" in body and f"0 of {PAID_TOPICS} topics" in body
    assert await topic_limit(db, "bob") == PAID_TOPICS and await ends(db, "bob") in (365, 366)
    assert "used that code already" in (await post("/plan/code", {"code": code}, access=None, **LOGIN))[2]


async def test_the_plan_by_a_code_is_the_same_plan(db):  # noqa: F811
    bob = EditionStore(db, "bob")
    await redeem(db, "bob", await create(db, ""))
    await EditionStore(db, "ann").add_topic(topic("a"))
    for n in range(FREE_TOPICS + 1):
        assert await bob.add_topic(topic(n))
    assert await take(db, "bob", "tokens", ALLOWED["tokens"].paid) and (await db.all("SELECT what FROM account_usage"))[0]["what"] == "paid tokens"
    assert not await bob.paused() and [a for a, _ in await Deployment(db).topics()] == ["bob"] * (FREE_TOPICS + 1) + ["ann"]


async def test_it_ends_by_itself(db, signed_in):  # noqa: F811
    bob = EditionStore(db, "bob")
    code = await create(db, "", 1)
    await redeem(db, "bob", code)
    for n in range(FREE_TOPICS + 1):
        await bob.add_topic(topic(n))
    await db.run("UPDATE plan_code_uses SET until = date('now', '+1 day')")
    assert await gift_of(db, "bob") and not await bob.paused()
    await db.run("UPDATE plan_code_uses SET until = date('now')")
    assert await gift_of(db, "bob") is None and await bob.paused() == {f"t-{FREE_TOPICS}"} and len(await Deployment(db).topics()) == FREE_TOPICS
    assert "used that code already" in await redeem(db, "bob", code)  # not a month more each month
    assert await redeem(db, "bob", await create(db, "", 1)) is None and not await bob.paused()


async def test_each_code_is_for_one_person(db):  # noqa: F811
    code = await create(db, "")
    got = await asyncio.gather(*(redeem(db, f"a{n}", code) for n in range(5)))
    assert got.count(None) == 1 and len(await db.all("SELECT * FROM plan_code_uses")) == 1


async def test_deleting_an_account_does_not_give_the_use_back(db):  # noqa: F811
    code = await create(db, "For Bob, bob@x.example")
    await create(db, "For Ann")
    await redeem(db, "bob", code)
    await forget_account(db, "bob")
    assert {c["note"] for c in await codes.all_codes(db)} == {"", "For Ann"}  # the note names them
    rows = await db.all("SELECT account FROM plan_code_uses")
    assert len(rows) == 1 and "bob" not in rows[0]["account"]
    assert "doesn’t work" in await redeem(db, "bob_again", code)


async def test_a_second_code_only_if_it_lasts_longer(db):  # noqa: F811
    assert await redeem(db, "bob", await create(db, "", 3)) is None
    assert "have already" in await redeem(db, "bob", await create(db, "", 1))
    assert await redeem(db, "bob", await create(db, "")) is None
    assert (await gift_of(db, "bob")).until is None
    unused = await create(db, "")
    assert "have already" in await redeem(db, "bob", unused) and (await codes.all_codes(db))[0]["used_at"] is None  # someone else can have it


async def test_whoever_has_other_limits_by_hand_keeps_those(db, signed_in):  # noqa: F811
    code = await create(db, "")
    await db.run("INSERT INTO account_limits VALUES ('bob', 10, NULL)")
    assert "Have a code?" not in (await get("/plan", **LOGIN))[2] and "have already" in await redeem(db, "bob", code)


# --- next to paying ---


@pytest.mark.parametrize("status", ["active", "past_due", "paused", "unpaid"])
async def test_whoever_pays_is_told_to_cancel_first(db, fake, signed_in, status):  # noqa: F811
    code = await create(db, "")
    await pay(db, fake, subscription(status=status))
    assert "Have a code?" not in (await get("/plan", **ENV))[2]
    assert "Cancel that first" in (await post("/plan/code", {"code": code}, access=None, **ENV))[2]
    fake.customers["cus_1"] = []
    await pay(db, fake, subscription(status="canceled"))
    assert await redeem(db, "bob", code) is None


async def test_nobody_is_asked_to_pay_for_what_they_have(db, fake, signed_in):  # noqa: F811
    body = (await get("/plan", **ENV))[2]
    assert "/plan/subscribe" in body and "Have a code?" not in body  # there is none
    await redeem(db, "bob", await create(db, "", 1))
    assert "/plan/subscribe" not in (await get("/plan", **ENV))[2]
    assert (await post("/plan/subscribe", {"every": "month"}, access=None, **ENV))[0] == 409 and not fake.calls


async def test_a_late_payment_can_still_be_cancelled(db, fake, signed_in):  # noqa: F811
    await redeem(db, "bob", await create(db, ""))
    await pay(db, fake, subscription(status="past_due"))
    await db.run("UPDATE billing SET paid = 0")
    body = (await get("/plan", **ENV))[2]
    assert "by a code" in body and 'action="/plan/manage"' in body


async def test_a_page_to_pay_on_closes_when_a_code_is_used(db, fake, stripe, signed_in):  # noqa: F811
    code = await create(db, "")
    assert (await post("/plan/subscribe", {"every": "month"}, access=None, **ENV))[0] == 200 and fake.pages[0]["status"] == "open"
    fake.down = True
    status, _, body = await post("/plan/code", {"code": code}, access=None, **ENV)
    assert status == 502 and code in body and await gift_of(db, "bob") is None  # nothing is used up
    fake.down = False
    assert location(await post("/plan/code", {"code": code}, access=None, **ENV)) == "/plan"
    assert fake.pages[0]["status"] == "expired" and await gift_of(db, "bob")


async def test_someone_who_just_paid_keeps_the_code_for_later(db, fake, signed_in):  # noqa: F811
    code = await create(db, "")
    await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)
    fake.pages[0]["status"] = "complete"
    fake.customers[fake.pages[0]["customer"]] = [subscription()]  # and Stripe's message is still on its way
    assert "Cancel that first" in (await post("/plan/code", {"code": code}, access=None, **ENV))[2]
    assert await gift_of(db, "bob") is None


async def test_a_code_used_while_the_page_to_pay_on_is_made(db, fake, signed_in, monkeypatch):  # noqa: F811
    code, checkout = await create(db, ""), billing.checkout

    async def slow(*args):
        url = await checkout(*args)
        assert await redeem(db, "bob", code) is None
        return url

    monkeypatch.setattr(billing, "checkout", slow)
    assert location(await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)) == "/plan"
    assert [p["status"] for p in fake.pages] == ["expired"]


async def test_a_page_opened_while_the_code_is_used(db, fake, stripe, signed_in, monkeypatch):  # noqa: F811
    code, real = await create(db, ""), codes.redeem
    await billing.checkout(db, stripe, "bob", "b@x.example", "month", HOME)

    async def slow(*args):
        await billing.checkout(db, stripe, "bob", "b@x.example", "month", HOME)
        return await real(*args)

    monkeypatch.setattr(codes, "redeem", slow)
    assert location(await post("/plan/code", {"code": code}, access=None, **ENV)) == "/plan"
    assert [p["status"] for p in fake.pages] == ["expired", "expired"]


async def test_the_daily_run_looks_the_plan_up_by_account(db):  # noqa: F811
    seen, real = [], db.all

    async def noting(sql, *params):
        seen.append((sql, params))
        return await real(sql, *params)

    db.all = noting
    await Deployment(db).topics("bob")
    sql, params = seen[-1]
    steps = [r["detail"] for r in await real("EXPLAIN QUERY PLAN " + sql, *params)]
    assert not [s for s in steps if s.startswith(("SCAN billing", "SCAN plan_code_uses"))], steps


async def test_a_wrong_code_leaves_the_page_to_pay_on_open(db, fake, signed_in):  # noqa: F811
    await create(db, "")
    await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)
    assert (await post("/plan/code", {"code": "AAAAA-AAAAA"}, access=None, **ENV))[0] == 422 and fake.pages[0]["status"] == "open"


async def test_no_code_for_a_customer_who_cannot_be_checked(db, fake, signed_in):  # noqa: F811
    code = await create(db, "")
    await post("/plan/subscribe", {"every": "month"}, access=None, **ENV)
    assert (await post("/plan/code", {"code": code}, access=None, **LOGIN))[0] == 502 and await gift_of(db, "bob") is None
