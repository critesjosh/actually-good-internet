"""The home page, for whoever isn't signed in where people have a login of their own."""

import re
import types

import pytest

from reader_core.limits import FREE_TOPICS, PAID_PRICES, PAID_TOPICS
from reader_core.login import SESSION_COOKIE
from reader_core.web_app import SOURCE_URL

from .test_billing import SETTINGS
from .test_entry import entry, get
from .test_public_pages import CONTACT, NoDatabase


@pytest.fixture
def login(monkeypatch):
    async def who():
        return login.person

    async def sign_ups():
        return login.open

    login = types.SimpleNamespace(person=None, open=True, who=who, sign_ups=sign_ups)
    monkeypatch.setattr(entry, "login_of", lambda req: login)
    return login


def home(**env):
    return get("/", DB=NoDatabase(), LOGIN=object(), **{"CONTACT_EMAIL": CONTACT, **env})


def links(body):
    return set(re.findall(r'href="(/[^"]*)"', body))


async def test_it_opens_without_a_sign_in_or_the_database(login):
    status, headers, body = await home()
    assert status == 200 and "<title>Actually Good Internet</title>" in body and "made up by us" in body
    policy = headers[b"content-security-policy"].decode()
    assert "font-src data:" in policy and "default-src 'none'" in policy and "http" not in body.replace("http%3A//www.w3.org", "").replace(f'<a href="{SOURCE_URL}">', "")  # nothing from other sites
    assert links(body) == {"/sign-in", "/sign-up", "/about", "/privacy", "/board", "/your-ai"}


@pytest.mark.parametrize("confirmed", [True, False])
async def test_only_a_confirmed_sign_in_gets_past_it(login, monkeypatch, confirmed):
    async def edition(req, feed_id):
        return entry.page("the edition")

    async def let_in(req, person):
        pass

    monkeypatch.setattr(entry, "read_edition", edition)
    monkeypatch.setattr(entry, "let_in", let_in)
    login.person = types.SimpleNamespace(id="ann", verified=confirmed)
    assert ((await home())[2] == "the edition") == confirmed


async def test_it_offers_no_account_while_signing_up_is_closed(login):
    login.open = False
    body = (await home())[2]
    assert "/sign-up" not in links(body) and "taking on new people" in body


@pytest.mark.parametrize("answer", [None, {}, {"open": "yes"}])
async def test_it_stays_up_when_the_login_cannot_say_whether_signing_up_is_open(login, answer):
    async def internal(path, body=None):
        if answer is None:
            raise entry.LoginDown("no answer")
        return answer

    real = entry.Login(None, "", {})
    real._internal = internal
    login.sign_ups = real.sign_ups
    status, _, body = await home()
    assert status == 200 and "Good<br>Internet" in body and "/sign-up" not in links(body) and "a fault here" in body


async def test_a_reader_whom_the_login_cannot_check_hears_that_and_does_not_get_the_home_page(login):
    async def fails():
        raise entry.LoginDown("no answer")

    login.who = fails
    status, _, body = await home()
    assert status == 503 and "Signing in doesn’t work now" in body


@pytest.mark.parametrize("answer, status", [({"user": None}, 200), ({}, 503)])
async def test_only_a_clear_answer_makes_someone_signed_out(login, answer, status):
    async def internal(path, body=None):
        return answer

    real = entry.Login(None, "", {"cookie": f"{SESSION_COOKIE}=x"})
    real._internal = internal
    login.who = real.who
    assert (await home())[0] == status


async def test_it_lists_the_plans_only_once_there_are_any(login):
    assert not re.search(r"\$\d|3 topics", (await home())[2])
    body = (await home(**SETTINGS))[2]
    assert f">${PAID_PRICES['month']}<" in body and f"${PAID_PRICES['year']} a year" in body and f"Up to {PAID_TOPICS} topics" in body and f"Up to {FREE_TOPICS} topics" in body


async def test_without_the_public_pages_it_is_the_sign_in_page(login):
    status, headers, _ = await home(CONTACT_EMAIL="")
    assert status == 303 and headers[b"location"] == b"/sign-in"


async def test_other_pages_still_ask_for_a_sign_in(login):
    status, headers, _ = await get("/topics", DB=NoDatabase(), LOGIN=object(), CONTACT_EMAIL=CONTACT)
    assert status == 303 and headers[b"location"] == b"/sign-in"
