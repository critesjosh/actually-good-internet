"""The pages for people without a sign-in."""

import re

import httpx
import pytest

from reader_core.login_pages import render_sign_up
from reader_core.page import HAS_POLICY
from reader_core.web_app import SOURCE_URL

from .test_entry import entry, get

CONTACT = "privacy@reader.example"


class NoDatabase:
    def __getattr__(self, name):
        raise AssertionError("a public page read the database")


@pytest.mark.parametrize("path", ["/about", "/privacy"])
async def test_they_open_without_a_sign_in_or_the_database(path):
    status, headers, body = await get(path, DB=NoDatabase(), CONTACT_EMAIL=CONTACT)
    assert status == 200 and "Actually Good Internet" in body and "{" not in re.sub(r"(?s)<style>.*?</style>", "", body)
    assert not {"/saved", "/topics", "/profile"} & set(re.findall(r'href="([^"]+)"', body))  # no menus


@pytest.mark.parametrize("path", ["/about", "/privacy"])
@pytest.mark.parametrize("contact", [None, "", " "])
async def test_without_a_contact_address_they_do_not_exist(path, contact):
    assert (await get(path, CONTACT_EMAIL=contact))[0] == 404


async def test_they_link_to_each_other_and_say_whom_to_write_to():
    about, privacy = [(await get(p, CONTACT_EMAIL="a&b@reader.example"))[2] for p in ("/about", "/privacy")]
    assert 'href="/privacy"' in about and 'href="/about"' in privacy
    assert 'href="mailto:a&amp;b@reader.example"' in privacy


async def test_the_code_is_linked_from_the_about_page_and_under_the_others():
    link = f'<a href="{SOURCE_URL}">'
    assert link in (await get("/about", CONTACT_EMAIL=CONTACT))[2]
    assert link in (await get("/sign-in", CONTACT_EMAIL=CONTACT, LOGIN=object()))[2]
    assert link in (await get("/", DB=NoDatabase(), CONTACT_EMAIL=CONTACT, LOGIN=object()))[2]


async def test_the_home_page_offers_an_account_only_where_there_is_a_login():
    assert "/sign-up" not in (await get("/about", CONTACT_EMAIL=CONTACT))[2]
    assert "/sign-up" in (await get("/about", CONTACT_EMAIL=CONTACT, LOGIN=object()))[2]


async def test_the_rest_stays_closed():
    assert (await get("/", CONTACT_EMAIL=CONTACT))[0] == 403
    assert (await get("/privacy/x", CONTACT_EMAIL=CONTACT))[0] == 404


def test_the_sign_up_page_links_to_the_policy_where_there_is_one():
    assert "/privacy" not in render_sign_up()
    was = HAS_POLICY.set(True)
    try:
        assert 'href="/privacy"' in render_sign_up()
    finally:
        HAS_POLICY.reset(was)


async def test_the_pages_load_their_font_from_this_site_without_a_sign_in():
    _, headers, body = await get("/privacy", CONTACT_EMAIL=CONTACT)
    fonts = re.findall(r"src:url\((.*?)\)", body)
    assert len(fonts) == 2 and b"font-src 'self'" in headers[b"content-security-policy"]
    for path in fonts:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=entry.app), base_url="https://reader.example") as client:
            r = await client.get(path)
        assert r.status_code == 200 and r.content[:4] == b"wOF2" and "immutable" in r.headers["cache-control"]
    assert (await get("/fonts/other.woff2"))[0] == 404
