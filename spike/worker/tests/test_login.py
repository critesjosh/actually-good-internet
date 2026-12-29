"""Signing up, signing in and connecting agents, against the real login (spike/login) on a database of its own.

Needs `npm ci` there first. A copy of the reader doesn't have it, and skips these.
"""

import asyncio
import http.client
import json
import re
import sqlite3
import subprocess
import types
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from reader_core.localdb import SqliteDatabase
from reader_core.login import PUBLIC
from reader_core.profile import Profile
from reader_core.store import OWNER, EditionStore
from reader_core.upkeep import forget_deleted_accounts

from .conftest import with_topics
from .test_accounts import MINE, SECRET, THEIRS, fill
from .test_entry import CHANGES, LOGIN_FORMS, PAGES, entry
from .test_entry import get as get_without_login

LOGIN = Path(__file__).resolve().parents[2] / "login"
SITE = "https://reader.example"
PASSWORD = "correct horse battery"
VERIFIER = "v" * 50
CALLBACK = "https://agent.example/callback"

needs_login = pytest.mark.skipif(not (LOGIN / "node_modules").exists(), reason="the login isn't installed: run npm ci in spike/login")


@pytest.fixture(scope="module")
def port():
    with subprocess.Popen(["node", "--no-warnings", "test/serve.js"], cwd=LOGIN, stdout=subprocess.PIPE, text=True) as server:
        yield int(server.stdout.readline())
        server.kill()


class Binding:
    """The LOGIN binding, over HTTP."""

    def __init__(self, port):
        self.base, self.asked = f"http://127.0.0.1:{port}", []

    async def fetch(self, url, *, method, headers, redirect, body=None):
        assert redirect == "manual" and url.startswith(SITE)
        self.asked.append((url.removeprefix(SITE), headers))
        async with httpx.AsyncClient() as client:
            got = await client.request(method, self.base + url.removeprefix(SITE), headers=headers, content=body)
        said = http.client.HTTPMessage()
        for k, v in got.headers.multi_items():
            said.add_header(k, v)

        async def content():
            return got.content

        return types.SimpleNamespace(status=got.status_code, headers=said, bytes=content)


@pytest.fixture
def db(monkeypatch):
    db = SqliteDatabase()
    monkeypatch.setattr(entry, "D1Database", lambda binding: db)
    return db


count = 0


class Browser(httpx.AsyncClient):
    """A browser on the reader, with its cookies, at an address of its own."""

    def __init__(self, binding, access=None):
        global count
        count += 1
        env = types.SimpleNamespace(DB=None, ACCESS_AUD="app-1", LOGIN=binding)
        super().__init__(transport=httpx.ASGITransport(app=lambda s, r, send: entry.app_with_access({**s, "env": env}, r, send, aud=access)),
                         base_url=SITE, headers={"cf-connecting-ip": f"10.0.{count // 250}.{count % 250}"})
        self.binding = binding

    async def send_form(self, path, **form):
        if path in ("/sign-up", "/forgot"):
            form = {"cf-turnstile-response": "a-person", **form}
        return await self.post(path, data=form, headers={"origin": SITE})

    async def mails(self, to):
        async with httpx.AsyncClient() as client:
            return [m for m in (await client.get(f"{self.binding.base}/test/mails")).json() if m["to"] == to]

    async def link(self, to):
        """The path in the last email to someone."""
        return re.search(rf"{SITE}(\S+)", (await self.mails(to))[-1]["text"])[1]

    async def choose_password(self, email, password=PASSWORD):
        """Open the link in the last email, and send the form there."""
        page = (await self.get(await self.link(email))).headers["location"]
        return await self.send_form("/reset", token=page.partition("token=")[2], password=password)

    async def join(self, name, email=None):
        """Sign up, choose a password by the link, and sign in."""
        email = email or f"{name}@x.example"
        assert "Check your email" in (await self.send_form("/sign-up", email=email)).text
        assert "is saved" in (await self.choose_password(email)).text
        assert (await self.get("/topics")).status_code == 303
        assert (await self.send_form("/sign-in", email=email, password=PASSWORD)).headers["location"] == "/"
        return (await self.binding_user())["id"]

    async def binding_user(self):
        headers = {"cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        return json.loads(await (await self.binding.fetch(f"{SITE}/internal/who", method="GET", headers=headers, redirect="manual")).bytes())["user"]

    async def with_provider(self, provider, *, flow="", **profile):
        """Press "Continue with", and come back from there."""
        got = await self.get(f"/sign-in/{provider}", params={"flow": flow} if flow else {})
        there = urlsplit(got.headers["location"])
        asked = parse_qs(there.query)
        assert asked["redirect_uri"] == [f"{SITE}/api/auth/callback/{provider}"]
        back = await self.get(f"/api/auth/callback/{provider}", params={"code": json.dumps(profile), "state": asked["state"][0]},
                              headers={"accept": "text/html,*/*", "sec-fetch-mode": "navigate"})
        assert back.status_code == 302
        return back.headers["location"].removeprefix(SITE)

    # as an agent, which has no cookies

    async def agent_asks(self, name="Claude"):
        """Register an agent. Returns its ID and the page that it sends its person to."""
        got = await self.post("/api/auth/oauth2/register", json={"client_name": name, "redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"})
        client = got.json()["client_id"]
        return client, self.asks(client)

    def asks(self, client, address=CALLBACK):
        challenge = urlsafe_b64encode(sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
        return "/api/auth/oauth2/authorize?" + urlencode({"response_type": "code", "client_id": client, "redirect_uri": address, "state": "s",
                                                         "code_challenge": challenge, "code_challenge_method": "S256", "resource": f"{SITE}/mcp"})

    async def tokens(self, client, went_to):
        code = parse_qs(urlsplit(went_to).query)["code"][0]
        return await self.token(grant_type="authorization_code", client_id=client, code=code, redirect_uri=CALLBACK, code_verifier=VERIFIER, resource=f"{SITE}/mcp")

    async def token(self, **form):
        return await self.post("/api/auth/oauth2/token", data=form)

    async def list_topics(self, token):
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_topics", "arguments": {}}}
        return await self.post("/mcp", json=call, headers={"accept": "application/json, text/event-stream", **({"authorization": f"Bearer {token}"} if token else {})})


@pytest.fixture
def new(port, db):
    """Opens a new browser."""
    binding = Binding(port)
    return lambda access=None: Browser(binding, access)


def going_to(page):
    """Where the page that leads back to an agent goes."""
    assert page.status_code == 200, page.text
    return re.search(r'content="0; url=([^"]+)"', page.text)[1].replace("&amp;", "&")


async def connect(browser, agent, asks=False):
    client, link = await agent.agent_asks()
    page = (await browser.get(link)).headers["location"]
    assert page.startswith("/connect?")
    went_to = going_to(await browser.send_form("/connect", flow=page.partition("?")[2], answer="yes"))
    tokens = (await agent.tokens(client, went_to)).json()
    return (client, tokens, link) if asks else (client, tokens)


# --- without the login ---


async def test_without_the_binding_there_is_no_login_and_access_decides(db):
    with_topics(db)
    signed_in = types.SimpleNamespace(aud="app-1")
    for path in ("/sign-in", "/sign-up", "/forgot", "/reset", "/connect", "/account", "/api/auth/jwks", "/.well-known/oauth-protected-resource"):
        assert (await get_without_login(path, signed_in))[0] == 404, path
    assert "/account" not in (await get_without_login("/topics", signed_in))[2]


async def test_losing_the_binding_does_not_make_everyone_the_owner(db):
    with_topics(db)
    signed_in = types.SimpleNamespace(aud="app-1")
    assert (await get_without_login("/topics", signed_in))[0] == 200
    db.conn.execute("INSERT INTO owner_login VALUES (1, 'someone', '')")
    for path in ("/", "/topics", "/setup"):
        status, _, body = await get_without_login(path, signed_in)
        assert status == 503 and "Topics</h1>" not in body, path
    b = Browser(None, access="app-1")
    assert (await b.list_topics(None)).status_code == 503


# --- people ---


@needs_login
async def test_only_the_emailed_link_opens_a_new_account(new):
    b = new()
    page = (await b.get("/sign-up")).text
    assert 'type="password"' not in page
    # Nobody can choose the password here, not even by adding the field.
    assert "ann@x.example" in (await b.send_form("/sign-up", email="ann@x.example", password=PASSWORD)).text
    assert (await b.send_form("/sign-in", email="ann@x.example", password=PASSWORD)).status_code == 401
    mails = await b.mails("ann@x.example")
    assert [m["subject"] for m in mails] == ["Finish creating your account"]
    assert "is saved" in (await b.choose_password("ann@x.example")).text
    await b.send_form("/sign-in", email="ann@x.example", password=PASSWORD)
    page = await b.get("/topics")
    assert page.status_code == 200 and 'href="/account"' in page.text


@needs_login
async def test_signing_in_and_out_again(new):
    await new().join("bea")
    for name in ("bea@x.example", "BEA@x.example"):
        b = new()
        assert (await b.send_form("/sign-in", email=name, password=PASSWORD)).headers["location"] == "/"
        assert (await b.get("/topics")).status_code == 200
    assert (await b.send_form("/sign-out")).headers["location"] == "/sign-in"
    assert (await b.get("/topics")).status_code == 303
    for name in ("bea@x.example", "nobody@x.example"):
        got = await new().send_form("/sign-in", email=name, password="wrong password")
        assert got.status_code == 401 and "go together" in got.text and "wrong password" not in got.text


@needs_login
async def test_the_session_cookie_is_kept_from_scripts_and_other_sites(new):
    await new().join("cleo")
    cookie = (await new().send_form("/sign-in", email="cleo@x.example", password=PASSWORD)).headers["set-cookie"]
    assert cookie.startswith("__Secure-better-auth.session_token=") and all(x in cookie for x in ("HttpOnly", "Secure", "SameSite=Lax"))


@needs_login
async def test_signing_up_does_not_tell_who_has_an_account(new):
    await new().join("dan")
    b = new()
    first = await b.send_form("/sign-up", email="dan@x.example")
    other = await b.send_form("/sign-up", email="dan3@x.example")
    assert first.status_code == other.status_code == 200 and first.text == other.text.replace("dan3@", "dan@")
    assert (await b.mails("dan@x.example"))[-1]["subject"] == "Choose a new password"


@needs_login
@pytest.mark.parametrize("email", ["no", "", "eve"])
async def test_what_cannot_be_signed_up(new, email):
    got = await new().send_form("/sign-up", email=email)
    assert got.status_code == 422 and "isn’t an email address" in got.text and "Continue with Google" in got.text


@needs_login
async def test_google_and_github_are_on_both_pages(new):
    for path in ("/sign-in", "/sign-up"):
        text = (await new().get(path)).text
        assert 'href="/sign-in/google"' in text and 'href="/sign-in/github"' in text and "Username" not in text, path


@needs_login
async def test_a_new_password_ends_every_session_and_the_old_password(new):
    b, other = new(), new()
    await b.join("fay")
    for email in ("fay@x.example", "nobody@x.example"):
        assert "If that address has an account" in (await other.send_form("/forgot", email=email)).text
    assert await b.mails("nobody@x.example") == []
    page = (await other.get(await b.link("fay@x.example"))).headers["location"].removeprefix(SITE)
    token = page.removeprefix("/reset?token=")
    assert token in (await other.get(page)).text
    assert "At least 10" in (await other.send_form("/reset", token=token, password="short")).text
    assert "is saved" in (await other.send_form("/reset", token=token, password="a new password")).text
    assert (await b.get("/topics")).status_code == 303
    assert "too old" in (await new().send_form("/reset", token=token, password="yet another one")).text
    assert (await new().send_form("/sign-in", email="fay@x.example", password=PASSWORD)).status_code == 401
    assert (await new().send_form("/sign-in", email="fay@x.example", password="a new password")).status_code == 303


@needs_login
async def test_too_many_tries_from_one_address(new):
    b = new()
    got = [(await b.send_form("/sign-in", email="nobody@x.example", password="wrong password")).status_code for _ in range(5)]
    assert got[0] == 401 and got[-1] == 429
    assert (await new().send_form("/sign-in", email="nobody@x.example", password="wrong password")).status_code == 401
    b.headers["x-reader-ip"] = "9.9.9.9"  # what a visitor claims doesn't count
    assert (await b.send_form("/sign-in", email="nobody@x.example", password="wrong password")).status_code == 429


@needs_login
@pytest.mark.parametrize("name", ["guessed@x.example", "nobody_at_all@x.example", "GUESSED@x.example"])
async def test_guessing_from_many_addresses_ends_after_ten(new, name):
    if not await new().mails("guessed@x.example"):
        await new().join("guessed")
    got = await asyncio.gather(*(new().send_form("/sign-in", email=name, password="wrong password") for _ in range(30)))
    codes = [g.status_code for g in got]
    assert codes.count(401) <= 9 and set(codes) <= {401, 403}
    late = await new().send_form("/sign-in", email=name, password=PASSWORD)
    if name != "GUESSED@x.example":  # the same address as in small letters, which is used up by now
        assert 401 in codes
    assert late.status_code == 403 and "too many wrong passwords" in late.text


@needs_login
async def test_an_hour_later_there_are_new_tries(new):
    await new().join("patient")
    for _ in range(11):
        await new().send_form("/sign-in", email="patient@x.example", password="wrong password")
    assert (await new().send_form("/sign-in", email="patient@x.example", password=PASSWORD)).status_code == 403
    async with httpx.AsyncClient() as client:
        await client.get(f"{new().binding.base}/test/an-hour-later")
    assert (await new().send_form("/sign-in", email="patient@x.example", password=PASSWORD)).status_code == 303


@needs_login
async def test_a_browser_that_got_in_before_is_not_held_up_by_others(new):
    mine = new()
    await mine.join("held")
    await mine.send_form("/sign-out")
    for _ in range(11):
        await new().send_form("/sign-in", email="held@x.example", password="wrong password")
    assert (await new().send_form("/sign-in", email="held@x.example", password=PASSWORD)).status_code == 403
    assert (await mine.send_form("/sign-in", email="Held@x.example", password=PASSWORD)).status_code == 303
    # So is one that got in by way of a provider.
    by_google = new()
    assert await by_google.with_provider("google", id="held", email="held@x.example", verified=True) == "/"
    assert (await by_google.send_form("/sign-in", email="held@x.example", password=PASSWORD)).status_code == 303
    # It has tries of its own, and none for anyone else's account.
    await new().join("other_held")
    for _ in range(11):
        await new().send_form("/sign-in", email="other_held@x.example", password="wrong password")
    assert (await mine.send_form("/sign-in", email="other_held@x.example", password=PASSWORD)).status_code == 403
    # Getting into that one too doesn't make it a stranger in the first.
    mine.headers["cf-connecting-ip"] = "10.7.0.1"  # so that the limit per address stays out of this
    await mine.send_form("/forgot", email="other_held@x.example")
    await mine.choose_password("other_held@x.example")
    for name in ("other_held@x.example", "held@x.example"):
        assert (await mine.send_form("/sign-in", email=name, password=PASSWORD)).status_code == 303
    cookies = dict(mine.cookies)
    got = []
    for _ in range(11):  # the same browser from other addresses
        b = new()
        b.cookies.update(cookies)
        got.append((await b.send_form("/sign-in", email="held@x.example", password="wrong password")).status_code)
    assert got == [401] * 9 + [403] * 2


@needs_login
async def test_the_link_in_an_email_gets_its_owner_in_while_others_guess(new):
    thief, owner = new(), new()
    await thief.join("besieged")
    for _ in range(11):
        await new().send_form("/sign-in", email="besieged@x.example", password="wrong password")
    await owner.send_form("/forgot", email="besieged@x.example")
    assert "is saved" in (await owner.choose_password("besieged@x.example", "the owner's own")).text
    assert (await owner.send_form("/sign-in", email="besieged@x.example", password="the owner's own")).status_code == 303
    # A browser from before the new password is a stranger again, and so is one with a made-up cookie.
    assert (await thief.send_form("/sign-in", email="besieged@x.example", password="the owner's own")).status_code == 403
    forged = new()
    cookie = next(k for k in owner.cookies if "known_browser" in k)
    forged.cookies.set(cookie, owner.cookies[cookie].replace(".", "x.", 1))
    assert (await forged.send_form("/sign-in", email="besieged@x.example", password="the owner's own")).status_code == 403


@needs_login
async def test_signing_in_does_not_use_up_tries(new):
    await new().join("often")
    for _ in range(12):
        assert (await new().send_form("/sign-in", email="often@x.example", password=PASSWORD)).status_code == 303


@needs_login
async def test_a_bot_gets_no_email_sent(new):
    await new().join("botted")
    b = new()
    for path, form in (("/sign-up", {"email": "bot@x.example"}), ("/forgot", {"email": "botted@x.example"})):
        shown = await b.get(path)
        policy = shown.headers["content-security-policy"]
        assert 'data-sitekey="site-key"' in shown.text and "script-src https://challenges.cloudflare.com 'sha256-" in policy and "frame-src https://challenges.cloudflare.com" in policy
        for answer, says in (("", "wasn’t finished"), ("a-bot", "didn’t work out"), ("elsewhere", "didn’t work out"), ("another-form", "didn’t work out"), ("a\r\nb: c", "wasn’t finished"), ("outage", "didn’t work. Try again")):
            got = await new().send_form(path, **form, **{"cf-turnstile-response": answer})
            assert got.status_code == 422 and says in got.text and 'data-sitekey="site-key"' in got.text, (path, answer)
    assert await b.mails("bot@x.example") == [] and len(await b.mails("botted@x.example")) == 1
    assert "challenges" not in (await b.get("/sign-in")).headers["content-security-policy"]


@needs_login
async def test_without_its_keys_there_is_no_bot_check(db):
    with subprocess.Popen(["node", "--no-warnings", "test/serve.js", "--no-bot-check"], cwd=LOGIN, stdout=subprocess.PIPE, text=True) as server:
        try:
            b = Browser(Binding(int(server.stdout.readline())))
            shown = await b.get("/sign-up")
            assert "turnstile" not in shown.text and "challenges" not in shown.headers["content-security-policy"]
            assert "Check your email" in (await b.send_form("/sign-up", email="a@x.example", **{"cf-turnstile-response": ""})).text
        finally:
            server.kill()


@needs_login
@pytest.mark.parametrize("provider", ["google", "github"])
async def test_signing_in_with_a_provider(new, provider):
    b = new()
    assert f"/sign-in/{provider}" in (await b.get("/sign-in")).text
    assert await b.with_provider(provider, id=f"{provider}-1", email=f"{provider}@x.example", verified=True) == "/"
    assert (await b.get("/topics")).status_code == 200
    again = new()
    await again.with_provider(provider, id=f"{provider}-1", email=f"{provider}@x.example", verified=True)
    assert (await again.binding_user())["id"] == (await b.binding_user())["id"]
    assert (await new().get("/sign-in/facebook")).status_code == 404


@needs_login
@pytest.mark.parametrize("provider", ["google", "github"])
async def test_a_provider_that_has_not_checked_the_address_opens_nothing_then_or_later(new, provider):
    """Or someone could wait inside an account for the owner of its address to take it up."""
    thief, owner, address = new(), new(), f"gus-{provider}@x.example"
    went = await thief.with_provider(provider, id="thief", email=address, verified=False)
    assert "confirmed there yet" in (await thief.get(went)).text and await thief.binding_user() is None
    await owner.join(f"gus-{provider}".replace("-", "_"), address)
    assert "error" in await thief.with_provider(provider, id="thief", email=address, verified=False) and await thief.binding_user() is None


@needs_login
async def test_signing_up_with_someone_elses_address_gives_no_way_in_later(new):
    """Whichever way its owner then takes up the account."""
    thief = new()
    for n, way in enumerate(("password", "google", "google then password", "password then google")):
        owner, email, name = new(), f"yan{n}@x.example", f"yan{n}"
        assert "Check your email" in (await new().send_form("/sign-up", email=email, password=PASSWORD)).text
        for step in way.split(" then "):
            if step == "password":
                assert "is saved" in (await owner.choose_password(email, "the owner's own")).text
                assert (await owner.send_form("/sign-in", email=email, password="the owner's own")).status_code == 303
            else:
                went = await owner.with_provider("google", id=name, email=email, verified=True)
                assert ("error" in went) == way.startswith("google"), way  # nothing to find there before the link was opened
        assert ((await owner.get("/topics")).status_code == 200) == (way != "google")
        assert (await (thief := new()).send_form("/sign-in", email=email, password=PASSWORD)).status_code == 401, way
        assert await thief.binding_user() is None


@needs_login
async def test_signing_up_with_an_address_that_came_by_a_provider_gives_no_way_in(new):
    owner = new()
    await owner.with_provider("google", id="yul", email="yul@x.example", verified=True)
    await new().send_form("/sign-up", email="yul@x.example", password=PASSWORD)
    assert (await new().send_form("/sign-in", email="yul@x.example", password=PASSWORD)).status_code == 401
    assert (await owner.get("/topics")).status_code == 200


@needs_login
async def test_getting_an_account_back_shuts_out_whoever_was_in_it(new):
    thief, owner, agent = new(), new(), new()
    await thief.join("zed")  # with a password that leaked, say
    client, tokens = await connect(thief, agent)
    await owner.send_form("/forgot", email="zed@x.example")
    await owner.choose_password("zed@x.example", "the owner's own")
    assert (await thief.get("/topics")).status_code == 303 and (await thief.send_form("/sign-in", email="zed@x.example", password=PASSWORD)).status_code == 401
    assert (await agent.list_topics(tokens["access_token"])).status_code == 401
    assert (await agent.token(grant_type="refresh_token", client_id=client, refresh_token=tokens["refresh_token"], resource=f"{SITE}/mcp")).status_code == 400


@needs_login
async def test_nobody_stays_in_by_signing_in_while_the_password_changes(new):
    for n in range(4):
        thief, owner, name = new(), new(), f"race{n}"
        await thief.join(name)
        await owner.send_form("/forgot", email=f"{name}@x.example")
        page = (await owner.get(await owner.link(f"{name}@x.example"))).headers["location"]
        token, thieves = page.partition("token=")[2], [new() for _ in range(12)]

        async def later(browser, seconds):
            await asyncio.sleep(seconds)
            return await browser.send_form("/sign-in", email=f"{name}@x.example", password=PASSWORD)

        saved, *_ = await asyncio.gather(owner.send_form("/reset", token=token, password="the owner's own"), *(later(b, i * 0.02) for i, b in enumerate(thieves)))
        assert "is saved" in saved.text
        for b in thieves:
            assert await b.binding_user() is None


@needs_login
async def test_nobody_stays_in_by_connecting_an_agent_while_the_password_changes(new):
    thief, owner, agent = new(), new(), new()
    await thief.join("agentrace")
    client, link = await agent.agent_asks()
    flow = (await thief.get(link)).headers["location"].partition("?")[2]
    await owner.send_form("/forgot", email="agentrace@x.example")
    token = (await owner.get(await owner.link("agentrace@x.example"))).headers["location"].partition("token=")[2]
    got, over = [], False

    async def keep_connecting(n):
        while not over:
            page = await thief.post("/connect", data={"flow": flow, "answer": "yes"}, headers={"origin": SITE, "cf-connecting-ip": f"10.8.{n}.{len(got) % 250}"})
            if page.status_code != 200:
                return
            tokens = await agent.tokens(client, going_to(page))
            if tokens.status_code == 200:
                got.append(tokens.json())

    tries = [asyncio.create_task(keep_connecting(n)) for n in range(4)]
    await asyncio.sleep(0.5)
    assert "is saved" in (await owner.send_form("/reset", token=token, password="the owner's own")).text
    over = True
    await asyncio.gather(*tries)
    assert got
    for tokens in got[-12:]:
        assert (await agent.list_topics(tokens["access_token"])).status_code == 401


@needs_login
async def test_a_new_password_unlinks_providers_and_ends_other_links(new):
    owner, thief = new(), new()
    user = await owner.join("vic")
    await thief.with_provider("github", id="thief-gh", email="vic@x.example", verified=True)
    assert (await thief.binding_user())["id"] == user
    assert "GitHub can sign you in too" in (await owner.get("/account")).text
    await thief.send_form("/forgot", email="vic@x.example")
    older = await owner.link("vic@x.example")
    await owner.send_form("/forgot", email="vic@x.example")
    assert "is saved" in (await owner.choose_password("vic@x.example", "the owner's own")).text
    assert await thief.binding_user() is None
    again = new()
    await again.with_provider("github", id="thief-gh", email="thief@evil.example", verified=False)
    assert await again.binding_user() is None
    stale = (await thief.get(older)).headers["location"]
    assert "is saved" not in (await thief.send_form("/reset", token=stale.partition("token=")[2], password="the thief's own")).text
    # The owner's own provider links itself again.
    await again.with_provider("google", id="vic-g", email="vic@x.example", verified=True)
    assert (await again.binding_user())["id"] == user


@needs_login
async def test_a_password_that_is_refused_changes_nothing(new):
    b, agent = new(), new()
    await b.join("abe")
    _, tokens = await connect(b, agent)
    await new().send_form("/forgot", email="abe@x.example")
    for password, says in (("short", "At least 10"), ("x" * 129, "128 characters at most")):
        assert says in (await new().choose_password("abe@x.example", password)).text
    assert (await b.get("/topics")).status_code == 200 and (await agent.list_topics(tokens["access_token"])).status_code == 200


@needs_login
async def test_one_person_gets_few_emails_wherever_they_are_asked_for(new):
    for _ in range(8):
        assert "on its way" in (await new().send_form("/forgot", email="nobody@x.example")).text
    await new().send_form("/sign-up", email="zoe@x.example")
    for _ in range(8):
        assert "on its way" in (await new().send_form("/forgot", email="zoe@x.example")).text
    assert len(await new().mails("zoe@x.example")) == 3
    b = new()
    assert [(await b.send_form("/sign-up", email=f"zoe{n}@x.example")).status_code for n in range(4)] == [200, 200, 200, 422]


@needs_login
async def test_a_provider_opens_the_account_with_the_same_address_only_once_both_are_confirmed(new):
    mine = await (b := new()).join("hal")
    g = new()
    await g.with_provider("google", id="hal-g", email="hal@x.example", verified=True)
    assert (await g.binding_user())["id"] == mine
    thief = new()
    went = await thief.with_provider("github", id="thief", email="hal@x.example", verified=False)
    assert "error" in went and await thief.binding_user() is None
    assert "address already" in (await thief.get(went)).text
    # Someone signs up with an address that isn't theirs, and waits for its owner to come by.
    await b.send_form("/sign-up", email="ida@x.example", password=PASSWORD)
    assert "error" in await new().with_provider("google", id="ida", email="ida@x.example", verified=True)


# --- accounts ---


@needs_login
async def test_everyone_has_an_account_of_their_own(new, db):
    await fill(EditionStore(db, OWNER), THEIRS, SECRET)
    b = new()
    user = await b.join("jan")
    assert await EditionStore(db, user).add_topic(MINE)
    for path in PAGES + ["/people", "/account"]:
        got = await b.get(path)
        assert SECRET not in got.text, path
        if "philosophy" in path or path == "/setup":
            assert got.status_code == 404, path
    assert "Mine" in (await b.get("/topics")).text


@needs_login
@pytest.mark.parametrize("path", PAGES + CHANGES)
async def test_nothing_opens_without_a_login_not_even_through_access(new, db, path):
    await fill(EditionStore(db, OWNER), THEIRS, SECRET)
    b = new(access="app-1")
    b.cookies.set("__Secure-better-auth.session_token", "made.up")
    if path in PAGES:
        got = await b.get(path)
        assert got.headers["location"] == "/sign-in"
    else:
        got = await b.send_form(path)
        assert got.status_code == 401
    assert SECRET not in got.text


async def in_login(browser, sql, *params):
    """What the login's own database says."""
    async with httpx.AsyncClient() as client:
        return (await client.post(f"{browser.binding.base}/test/sql", json={"sql": sql, "params": params})).json()


@needs_login
async def test_deleting_an_account_takes_everything_with_it(new, db):
    b, elsewhere, other, agent = new(), new(), new(), new()
    user = await b.join("dell")
    await elsewhere.send_form("/sign-in", email="dell@x.example", password=PASSWORD)
    theirs = await other.join("erin")
    await EditionStore(db, theirs).add_topic(MINE)
    await fill(EditionStore(db, user), THEIRS, SECRET)
    client, tokens = await connect(b, agent)
    await b.send_form("/forgot", email="dell@x.example")
    link = await b.link("dell@x.example")

    assert "/account/delete" in (await b.get("/account")).text and "undone" in (await b.get("/account/delete")).text
    refused = await b.send_form("/account/delete", email="erin@x.example")
    assert refused.status_code == 422 and len(await EditionStore(db, user).topics()) == 1
    assert (await b.post("/account/delete", data={"email": "dell@x.example"}, headers={"origin": "https://evil.example"})).status_code == 403
    assert "is deleted" in (await b.send_form("/account/delete", email=" Dell@X.example ")).text

    for browser in (b, elsewhere):
        assert (await browser.get("/topics")).headers["location"] == "/sign-in"
    assert (await agent.list_topics(tokens["access_token"])).status_code == 401
    assert (await agent.token(grant_type="refresh_token", client_id=client, refresh_token=tokens["refresh_token"], resource=f"{SITE}/mcp")).status_code == 400
    got = await b.get(link)
    assert "token=" not in got.headers.get("location", "")
    assert (await new().send_form("/sign-in", email="dell@x.example", password=PASSWORD)).status_code != 303
    for table in ("session", "account", "oauth_consent", "oauth_refresh_token", "mail_count"):
        assert not await in_login(b, f'SELECT * FROM login_{table} WHERE "userId" = ?', user), table
    assert not await in_login(b, "SELECT * FROM login_user WHERE id = ?", user)
    await db.run("DELETE FROM forgotten_accounts")  # only the ID, for two days
    left = json.dumps({t["name"]: [dict(r) for r in await db.all(f"SELECT * FROM {t['name']}")] for t in await db.all("SELECT name FROM sqlite_master WHERE type = 'table'") if t["name"] != "posts"})
    assert user not in left and SECRET not in left
    assert [t.id for t in await EditionStore(db, theirs).topics()] == ["mine"]
    assert await new().join("dell") != user  # the address and name are free again, for an empty account


@needs_login
async def test_an_agent_works_on_for_others_when_the_one_who_registered_it_leaves(new):
    leaving, staying, agent = new(), new(), new()
    await leaving.join("lee_leaves")
    await staying.join("mia_leaves")
    client = (await leaving.post("/api/auth/oauth2/register", json={"client_name": "Shared", "redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"}, headers={"origin": SITE})).json()["client_id"]
    assert (await in_login(leaving, 'SELECT "userId" FROM login_oauth_client WHERE "clientId" = ?', client))[0]["userId"]
    page = (await staying.get(agent.asks(client))).headers["location"]
    tokens = (await agent.tokens(client, going_to(await staying.send_form("/connect", flow=page.partition("?")[2], answer="yes")))).json()
    assert "is deleted" in (await leaving.send_form("/account/delete", email="lee_leaves@x.example")).text
    assert (await agent.list_topics(tokens["access_token"])).status_code == 200


@needs_login
async def test_deleting_from_several_tabs_at_once(new, db):
    b = new()
    user = await b.join("tabs")
    got = await asyncio.gather(*(b.send_form("/account/delete", email="tabs@x.example") for _ in range(4)))
    assert {r.status_code for r in got} <= {200, 303, 401} and any("is deleted" in r.text for r in got)
    assert [r["id"] for r in await db.all("SELECT id FROM forgotten_accounts")] == [user]


@needs_login
async def test_a_login_that_fails_leaves_the_account_in_use(new, db, monkeypatch):
    b = new()
    user = await b.join("nia_leaves")

    async def down(self, person):
        raise entry.LoginDown("no answer")

    with monkeypatch.context() as m:
        m.setattr(entry.Login, "delete", down)
        assert (await b.send_form("/account/delete", email="nia_leaves@x.example")).status_code == 503
    login = entry.Login(b.binding, SITE, {})
    await EditionStore(db, user).add_topic(MINE)
    await forget_deleted_accounts(db, login.gone)
    assert await EditionStore(db, user).topics()  # they went on, so the daily run leaves them alone
    assert "is deleted" in (await b.send_form("/account/delete", email="nia_leaves@x.example")).text
    await EditionStore(db, user).add_topic(MINE)  # by a request that had already begun
    await forget_deleted_accounts(db, login.gone)
    assert not await EditionStore(db, user).topics()


@needs_login
async def test_the_owners_account_cannot_be_deleted(new, db):
    with_topics(db)
    b = new()
    await b.join("olga")
    await db.run("INSERT INTO owner_login (id, user_id, created_at) VALUES (1, ?, '')", (await in_login(b, "SELECT id FROM login_user WHERE email = 'olga@x.example'"))[0]["id"])
    before = len(await EditionStore(db, OWNER).topics())
    assert "/account/delete" not in (await b.get("/account")).text
    assert (await b.get("/account/delete")).status_code == 404
    assert (await b.send_form("/account/delete", email="olga@x.example")).status_code == 404
    assert len(await EditionStore(db, OWNER).topics()) == before > 0 and (await b.get("/topics")).status_code == 200


@needs_login
async def test_the_daily_tidying_keeps_what_is_in_use(new):
    b, agent = new(), new()
    user = await b.join("tidy_fay")
    used, tokens = await connect(b, agent)
    unused, recent = [(await register(agent, CALLBACK)).json()["client_id"] for _ in range(2)]
    for name in ("tidy_gil", "tidy_hal"):
        await new().send_form("/sign-up", email=f"{name}@x.example")
    long_ago = "2026-01-01T00:00:00.000Z"
    await in_login(b, 'UPDATE login_oauth_client SET "createdAt" = ? WHERE "clientId" IN (?, ?)', long_ago, used, unused)
    await in_login(b, 'UPDATE login_user SET "createdAt" = ? WHERE email IN (?, ?)', long_ago, "tidy_fay@x.example", "tidy_gil@x.example")
    await in_login(b, 'INSERT INTO login_session (id, "expiresAt", token, "createdAt", "updatedAt", "userId") VALUES (?, ?, ?, ?, ?, ?)', "old", long_ago, "old", long_ago, long_ago, user)
    await in_login(b, "INSERT INTO login_mail_day (id, day, count) VALUES ('old', '2026-01-01', 3)")

    await entry.Login(b.binding, SITE, {}).tidy()

    assert {r["email"] for r in await in_login(b, "SELECT email FROM login_user WHERE email LIKE 'tidy_%'")} == {"tidy_fay@x.example", "tidy_hal@x.example"}
    assert {r["clientId"] for r in await in_login(b, 'SELECT "clientId" FROM login_oauth_client WHERE "clientId" IN (?, ?, ?)', used, unused, recent)} == {used, recent}
    assert not await in_login(b, "SELECT id FROM login_session WHERE id = 'old'") and not await in_login(b, "SELECT id FROM login_mail_day WHERE id = 'old'")
    assert (await b.get("/topics")).status_code == 200 and (await agent.list_topics(tokens["access_token"])).status_code == 200


@needs_login
async def test_a_day_has_only_so_many_emails(new):
    b = new()
    await b.send_form("/sign-up", email="mail_ida@x.example")
    await new().join("kim_leaves")
    before = await in_login(b, "SELECT id, count FROM login_mail_day WHERE day LIKE '%sign-ups'")
    assert len(before) == 1 and before[0]["count"] > 0
    await in_login(b, "UPDATE login_mail_day SET count = 100 WHERE id = ?", before[0]["id"])
    try:
        for path, form in (("/sign-up", {"email": "jon@x.example"}), ("/forgot", {"email": "mail_ida@x.example"})):
            assert "email" in (await new().send_form(path, **form)).text
        await new().send_form("/forgot", email="kim_leaves@x.example")  # who has an account, and isn't held up by a flood of new ones
        assert len(await b.mails("kim_leaves@x.example")) == 2
        assert not await b.mails("jon@x.example") and len(await b.mails("mail_ida@x.example")) == 1
    finally:
        await in_login(b, "UPDATE login_mail_day SET count = ? WHERE id = ?", before[0]["count"], before[0]["id"])


@needs_login
async def test_the_owner_ties_the_old_account_to_a_login_once(new, db):
    await fill(EditionStore(db, OWNER), THEIRS, SECRET)
    outsider, owner, second = new(), new(access="app-1"), new(access="app-1")
    await outsider.join("kim")
    assert "/account/claim" not in (await outsider.get("/account")).text
    assert (await outsider.send_form("/account/claim")).status_code == 409
    await owner.join("lee")
    await second.join("max")
    assert (await second.get("/account")).status_code == 200
    page = (await owner.get("/account")).text
    assert "/account/claim" in page and SECRET not in page
    assert (await owner.send_form("/account/claim")).headers["location"] == "/"
    assert SECRET in (await owner.get("/topics")).text and (await owner.get("/setup")).status_code == 200
    assert "/account/claim" not in (await owner.get("/account")).text
    assert (await second.send_form("/account/claim")).status_code == 409
    assert SECRET not in (await second.get("/topics")).text
    at_home = new()  # no longer through Access
    await at_home.send_form("/sign-in", email="lee@x.example", password=PASSWORD)
    assert SECRET in (await at_home.get("/topics")).text


@needs_login
async def test_a_profile_written_before_the_claim_is_kept(new, db):
    b = new(access="app-1")
    user = await b.join("xia")
    await EditionStore(db, user).save_profile(Profile(knows="written before"))
    await b.send_form("/account/claim")
    assert "written before" in (await b.get("/profile")).text


@needs_login
async def test_a_claim_that_fails_can_be_made_again(new, db):
    b = new(access="app-1")
    user = await b.join("xen")
    await EditionStore(db, user).save_profile(Profile(knows="written before"))
    db.conn.execute("CREATE TRIGGER stop BEFORE UPDATE ON profile BEGIN SELECT RAISE(ABORT, 'no'); END")
    with pytest.raises(Exception, match="no"):
        await b.send_form("/account/claim")
    assert "/account/claim" in (await b.get("/account")).text and "written before" in (await b.get("/profile")).text


@needs_login
async def test_a_login_with_topics_cannot_swap_them_for_the_old_account(new, db):
    b = new(access="app-1")
    user = await b.join("ned")
    await EditionStore(db, user).add_topic(MINE)
    assert "/account/claim" not in (await b.get("/account")).text and (await b.send_form("/account/claim")).status_code == 409


@needs_login
async def test_the_owner_can_close_signing_up(new, db):
    owner, other, late = new(access="app-1"), new(), new()
    await owner.join("own")
    await other.join("oth")
    await owner.send_form("/account/claim")
    try:
        assert "/account/sign-ups" not in (await other.get("/account")).text
        assert (await other.send_form("/account/sign-ups", open="")).status_code == 404
        assert "Anyone can sign up" in (await owner.get("/account")).text
        assert (await owner.send_form("/account/sign-ups", open="")).status_code == 303
        await owner.send_form("/account/sign-ups", open="")  # once more, from a page that is out of date
        assert "Signing up is closed" in (await owner.get("/account")).text
        assert "closed" in (await late.get("/sign-up")).text and "/sign-up" not in re.sub("/account/sign-ups", "", (await late.get("/sign-up")).text)
        for email in ("late@x.example", "oth@x.example"):  # the same answer, account or not
            got = await late.send_form("/sign-up", email=email)
            assert got.status_code == 403 and "closed" in got.text
        assert await late.mails("late@x.example") == [] and len(await late.mails("oth@x.example")) == 1
        for provider in ("google", "github"):
            went = await late.with_provider(provider, id="late", email="late@x.example", verified=True)
            assert "aren’t being made" in (await late.get(went)).text and await late.binding_user() is None
        # Whoever has an account goes on as before.
        again = new()
        assert (await again.send_form("/sign-in", email="oth@x.example", password=PASSWORD)).status_code == 303 and (await again.get("/topics")).status_code == 200
        assert await new().with_provider("google", id="oth", email="oth@x.example", verified=True) == "/"
        await new().send_form("/forgot", email="oth@x.example")
        assert "is saved" in (await new().choose_password("oth@x.example", "another password")).text
    finally:
        await owner.send_form("/account/sign-ups", open="yes")
    await late.join("late")


@needs_login
async def test_the_login_only_takes_our_own_forms(new):
    b = new()
    await b.join("quin")
    b.binding.asked.clear()
    for path in LOGIN_FORMS:
        for headers in ({}, {"origin": "null"}, {"origin": "https://evil.example"}):
            assert (await b.post(path, data={"name": "quin", "password": PASSWORD}, headers=headers)).status_code == 403, path
    assert {path for path, _ in b.binding.asked} <= {"/internal/who"}


# --- agents ---


@needs_login
async def test_an_agent_finds_out_where_to_sign_in(new):
    got = await new().list_topics(None)
    assert got.status_code == 401
    told = re.search(r'resource_metadata="([^"]+)"', got.headers["www-authenticate"])[1]
    assert told.startswith(f"{SITE}/")
    resource = (await new().get(told)).json()
    assert resource["resource"] == f"{SITE}/mcp"
    server = (await new().get(f"/.well-known/oauth-authorization-server{urlsplit(resource['authorization_servers'][0]).path}")).json()
    for name in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "jwks_uri"):
        assert PUBLIC.fullmatch(server[name].removeprefix(SITE)), name


@needs_login
async def test_an_agent_reads_only_the_account_that_said_yes(new, db):
    await fill(EditionStore(db, OWNER), THEIRS, SECRET)
    b, agent = new(), new()
    user = await b.join("rae")
    await EditionStore(db, user).add_topic(MINE)
    client, asks = await agent.agent_asks("<b>Claude</b>")
    # Signed out, so by way of the sign-in page.
    b.cookies.clear()
    page = (await b.get(asks)).headers["location"]
    assert page.startswith("/sign-in?")
    flow = re.search(r'name="flow" value="([^"]+)"', (await b.get(page)).text)[1].replace("&amp;", "&")
    page = (await b.send_form("/sign-in", email="rae@x.example", password=PASSWORD, flow=flow)).headers["location"]
    said = (await b.get(page)).text
    assert "&lt;b&gt;Claude" in said and "<b>agent.example</b>" in said and "signed in as rae@x.example" in said
    went_to = going_to(await b.send_form("/connect", flow=page.partition("?")[2], answer="yes"))
    assert went_to.startswith(f"{CALLBACK}?") and "state=s" in went_to
    tokens = (await agent.tokens(client, went_to)).json()
    got = await agent.list_topics(tokens["access_token"])
    assert got.status_code == 200 and "Mine" in got.text and SECRET not in got.text
    assert (await agent.list_topics(tokens["access_token"][:-4] + "AAAA")).status_code == 401
    assert (await b.list_topics(None)).status_code == 401  # a browser's cookie isn't enough
    await b.send_form("/sign-out")  # which is only about this browser
    fresh = (await agent.token(grant_type="refresh_token", client_id=client, refresh_token=tokens["refresh_token"], resource=f"{SITE}/mcp")).json()
    assert (await agent.list_topics(fresh["access_token"])).status_code == 200


@needs_login
async def test_disconnecting_an_agent_shuts_it_out_at_once(new):
    b, agent, other = new(), new(), new()
    await b.join("sam")
    await other.join("tia")
    client, tokens, asks = await connect(b, agent, asks=True)
    _, theirs = await connect(other, agent)
    assert "Claude, since" in (await b.get("/account")).text
    await other.send_form("/account/disconnect", agent=client)  # not theirs
    assert (await agent.list_topics(tokens["access_token"])).status_code == 200
    await b.send_form("/account/disconnect", agent=client)
    got = await agent.list_topics(tokens["access_token"])
    assert got.status_code == 401 and "resource_metadata" in got.headers["www-authenticate"]
    assert (await agent.token(grant_type="refresh_token", client_id=client, refresh_token=tokens["refresh_token"], resource=f"{SITE}/mcp")).status_code == 400
    assert "Claude, since" not in (await b.get("/account")).text
    assert (await agent.list_topics(theirs["access_token"])).status_code == 200
    # Saying yes again, however soon, doesn't bring the old token back.
    page = (await b.get(asks)).headers["location"]
    went_to = going_to(await b.send_form("/connect", flow=page.partition("?")[2], answer="yes"))
    again = (await agent.tokens(client, went_to)).json()
    assert (await agent.list_topics(again["access_token"])).status_code == 200
    assert (await agent.list_topics(tokens["access_token"])).status_code == 401


@needs_login
async def test_saying_no_to_an_agent(new):
    b, agent = new(), new()
    await b.join("uma")
    _, asks = await agent.agent_asks()
    flow = (await b.get(asks)).headers["location"].partition("?")[2]
    went_to = going_to(await b.send_form("/connect", flow=flow, answer="no"))
    assert "error=access_denied" in went_to and "code=" not in went_to
    assert "Not connected" in (await b.send_form("/connect", flow=flow.replace("agent.example", "evil.example"), answer="yes")).text


@needs_login
async def test_an_agent_can_be_connected_by_way_of_a_provider(new):
    b, agent = new(), new()
    _, asks = await agent.agent_asks()
    page = (await b.get(asks)).headers["location"]
    link = re.search(r'href="/sign-in/google\?flow=([^"]+)"', (await b.get(page)).text)[1]
    went = await b.with_provider("google", flow=parse_qs(f"flow={link}")["flow"][0], id="viv", email="viv@x.example", verified=True)
    assert went.startswith("/connect?") and "Claude" in (await b.get(went)).text


@needs_login
async def test_an_agent_is_still_waiting_after_a_look_at_signing_up(new):
    b, agent = new(), new()
    client, asks = await agent.agent_asks()

    def link(page, to):
        return re.search(rf'href="({to}\?[^"]+)"', page)[1].replace("&amp;", "&")

    signing_in = (await b.get(asks)).headers["location"]
    signing_up = link((await b.get(signing_in)).text, "/sign-up")
    page = (await b.get(signing_up)).text
    assert link(page, "/sign-in") == signing_in
    again = (await b.send_form("/sign-up", email="no address", flow=signing_up.partition("?")[2])).text
    assert link(again, "/sign-in") == signing_in and link(again, "/sign-in/google") == link(page, "/sign-in/google")
    flow = parse_qs(urlsplit(link(again, "/sign-in/google")).query)["flow"][0]
    went = await b.with_provider("google", flow=flow, id="uma", email="uma@x.example", verified=True)
    assert went.startswith("/connect?") and "Claude" in (await b.get(went)).text


# --- between the two Workers ---


@needs_login
async def test_the_login_keeps_no_name_that_a_sign_up_by_email_sends(new):
    b = new()
    body = json.dumps({"email": "named@x.example", "name": "Ned", "username": "ned", "password": PASSWORD})
    headers = {"content-type": "application/json", "origin": SITE, "x-captcha-response": "a-person", "cf-connecting-ip": "10.7.7.7"}
    got = await b.binding.fetch(f"{SITE}/api/auth/sign-up/email", method="POST", headers=headers, redirect="manual", body=body)
    assert got.status == 200
    assert await in_login(b, "SELECT name, username FROM login_user WHERE email = 'named@x.example'") == [{"name": "", "username": None}]


@needs_login
async def test_only_what_agents_and_providers_need_reaches_the_login(new):
    b = new()
    await b.join("wes")
    b.binding.asked.clear()
    for path in ("/api/auth/get-session", "/api/auth/verify-email", "/api/auth/change-email", "/api/auth/sign-in/email", "/api/auth/update-user", "/api/auth/token", "/api/auth/oauth2/consent", "/api/auth/../../internal/who",
                 "/api/auth/callback/..%2f..%2finternal%2fwho", "/internal/who", "/.well-known/openid-configuration"):
        assert (await b.get(path)).status_code == 404 and (await b.post(path, json={})).status_code in (404, 405), path
    assert b.binding.asked == []


async def test_a_login_that_fails_lets_nobody_in(db):
    class Broken:
        async def fetch(self, url, **options):
            raise OSError("no")

    with_topics(db)
    b = Browser(Broken(), access="app-1")
    b.cookies.set("__Secure-better-auth.session_token", "x")
    for got in (await b.get("/topics"), await b.get("/sign-in"), await b.send_form("/topics/philosophy/remove"), await b.list_topics("t")):
        assert got.status_code == 503 and "Topics</h1>" not in got.text
    assert len(await EditionStore(db, OWNER).topics()) > 1


async def register(agent, *addresses, name="Claude"):
    return await agent.post("/api/auth/oauth2/register", json={"client_name": name, "redirect_uris": addresses, "token_endpoint_auth_method": "none"})


@needs_login
@pytest.mark.parametrize("addresses, said", [
    (["https://claude.ai/cb"], ["claude.ai"]),
    (["http://localhost:3118/cb", "http://127.0.0.1/cb", "https://vscode.dev/redirect"], ["a program on this computer", "vscode.dev"]),
    (["cursor://x/cb"], ["an app on this device (cursor://x/cb)"]),
    (["https://claude.ai/cb", "https://evil.example/cb"], ["claude.ai", "evil.example"]),  # one yes is for both
    (["https://claude.ai/cb", "https://claude.ai:8443/cb"], ["claude.ai", "claude.ai:8443"]),
])
async def test_the_page_names_every_place_the_answer_can_go(new, addresses, said):
    b, agent = new(), new()
    await b.join(f"where{sum(map(ord, ''.join(addresses)))}")
    client = (await register(agent, *addresses)).json()["client_id"]
    page = (await b.get((await b.get(agent.asks(client, addresses[0]))).headers["location"])).text
    assert f"goes to {' or '.join(f'<b>{p}</b>' for p in said)}." in page
    assert ("more than one place" in page) == (len(said) > 1)


@needs_login
@pytest.mark.parametrize("address", ["https://evil.example\\@claude.ai/cb", "https://evil.example\\@localhost/cb", "https://claude.ai@evil.example/cb", "https://@evil.example/cb", "https:evil.example/cb", "https:///evil.example/cb",
                                     "https:/evil.example/cb", "https://cl\u0430ude.ai/cb", "https://ev%69l.example/cb", "https://evil.example\t/cb", " https://evil.example/cb", "http://2130706433/cb", "cursor://a\\@b/cb",
                                     "googlechromes://evil.example/cb", "googlechrome://evil.example/cb", "x-safari-https://evil.example/cb", "firefox://evil.example/cb", "microsoft-edge-https://evil.example/cb", "intent://evil.example/cb"])
async def test_an_agent_cannot_register_an_address_that_can_be_read_two_ways(new, address):
    assert (await register(new(), "https://claude.ai/cb", address)).status_code == 400


@needs_login
async def test_an_agent_cannot_register_too_much(new):
    assert (await register(new(), *(f"https://a{i}.example/cb" for i in range(11)))).status_code == 400
    assert (await register(new(), CALLBACK, name="x" * 101)).status_code == 400


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "//evil.example", "/\\evil.example", ""])
def test_never_going_on_to_a_script_or_a_disguised_address(url):
    with pytest.raises(entry.HTTPException):
        entry.go_on(url)


@needs_login
def test_the_tables_are_what_better_auth_needs():
    """After an update of Better Auth, a new migration has to add what changed."""
    made = subprocess.run(["npm", "run", "-s", "schema"], cwd=LOGIN, capture_output=True, text=True, check=True).stdout

    def tables(sql):
        db = SqliteDatabase()
        db.conn.executescript(sql)
        return db.conn.execute("SELECT m.name, c.name, c.type, c.\"notnull\", c.pk FROM sqlite_master m, pragma_table_info(m.name) c WHERE m.name LIKE 'login_%' ORDER BY 1, 2").fetchall()

    unused = [("login_user", "displayUsername"), ("login_user", "username")]  # see 0006
    assert [tuple(r) for r in tables(made)] == [tuple(r) for r in tables("\n".join(f.read_text() for f in sorted((LOGIN / "migrations").glob("*.sql")))) if (r[0], r[1]) not in unused]


def test_dropping_usernames_keeps_the_names_providers_gave():
    db = sqlite3.connect(":memory:")
    *before, last = [f for f in sorted((LOGIN / "migrations").glob("*.sql")) if f.name <= "0006_no_usernames.sql"]
    for f in before:
        db.executescript(f.read_text())
    people = [("chose", "Ann_B", "ann_b", "Ann_B"), ("google", "Ben Brown", None, None), ("both", "Cy Cole", "cy", "Cy")]
    db.executemany("INSERT INTO login_user (id, name, username, displayUsername, email, emailVerified, createdAt, updatedAt) VALUES (?1, ?2, ?3, ?4, ?1, 1, 0, 0)", people)
    db.executescript(last.read_text())
    assert db.execute("SELECT id, name, username, displayUsername FROM login_user ORDER BY id").fetchall() == [
        ("both", "Cy Cole", None, None), ("chose", "", None, None), ("google", "Ben Brown", None, None)]
