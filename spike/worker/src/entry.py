"""The reader's Worker: builds a daily edition per feed and serves it to read.

* the login's pages and addresses, only where there is a LOGIN binding (see "Login" in docs/editions.md)
* /mcp for agents, behind a sign-in too: read what the pages show, like or save a post, and change topics, the profile and suggestions
* Pages to read editions, like and save posts, review suggested feeds and people, and edit topics and the profile, only after a sign-in: the reader's own, or else Cloudflare Access
* a cron trigger that starts a Workflow, which builds the editions (EditionWorkflow)

It also still carries the Milestone 0 platform checks:

* FastAPI served through the Workers ASGI adapter (GET /health, /spike/*)
* feedparser + pydantic inside Pyodide (GET /spike/rss?url=...)
* D1 with an FTS5 index for candidate items (POST /spike/d1)

Access: every /spike/* route requires ``Authorization: Bearer $SPIKE_ADMIN_TOKEN``
and fails closed when that secret is unset. This is defence in depth; the
deployment itself must sit behind Cloudflare Access.
The pages also refuse any request that isn't signed in, and changes that
don't come from the site's own forms.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timezone
from functools import partial
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, HttpUrl
from workers import WorkerEntrypoint, WorkflowEntrypoint, asgi

from reader_core.agent_log import AgentLog, CantChange, clear_old
from reader_core.agent_tools import Reader
from reader_core import billing, codes
from reader_core.board import MAX_NAME, MAX_REASON, Board, read_name
from reader_core.board_check import NAMES, check_name, check_topic
from reader_core.board_page import render_board, render_mine, render_name, render_no_room, render_not_posted, render_post, render_posted, render_report, render_review, render_review_edition
from reader_core.bluesky import BlueskyAdapter, connect
from reader_core.edition import BATCH_SIZE, check_removed, gather, publish_edition, rank_batch, shortlist, source_groups
from reader_core.edition_feed import EDITIONS, to_rss
from reader_core.feedback import MAX_COMMENT, MIN_COMMENT, propose_changes
from reader_core.feeds import FeedSpec
from reader_core.find_people import find_people, judge_people, recheck_people
from reader_core.home_page import HOME_HEADERS, render_home
from reader_core.limits import HOUSE, OUT_OF_TOKENS, PAID_PRICES, PAID_TOPICS, AccountTokens, Paused, UsedUp, clear_old_usage, use_setting, limit_by_hand, subscription_limit, take, topic_limit
from reader_core.login import API, PUBLIC, Answer, Login, LoginDown, Person
from reader_core.login_pages import BOT_CHECK_FIELD, BOT_CHECK_HEADERS, PROVIDERS, problem_of, render_account, render_check_mail, render_connect, render_delete_account, render_deleted, render_down, render_forgot, render_forgot_sent, render_go_on, render_moved, render_reset, render_sign_in, render_sign_up, render_sign_up_closed, render_signed_out
from reader_core.mcp import answer
from reader_core.models import Item, RetrievalRequest
from reader_core.networks import channels, communities, hashtags
from reader_core.openrouter import Llm, NoAnswer
from reader_core.page import DECIDE_HEADERS, FOLLOWED, FONTS, HAS_BOARD, HAS_LOGIN, HAS_PLAN, HAS_POLICY, HEADERS, _day, render_agent_changes, render_changes, render_edition, render_empty, render_message, render_new_topic, render_people, render_profile, render_saved, render_suggestions, render_topic_form, render_topics
from reader_core.plan_page import render_codes, render_full, render_plan, render_to_stripe
from reader_core.profile import read_profile
from reader_core.public_pages import render_about, render_privacy
from reader_core.rss import RssAdapter
from reader_core.setup import EXAMPLES, check_keys
from reader_core.setup_page import render_claim, render_no_tables, render_setup, render_turn_on_access
from reader_core.start_page import render_offers, render_start, render_starters
from reader_core.starters import STARTERS, put_up, states, take_down
from reader_core.store import OWNER, Deployment, EditionStore, run_key
from reader_core.suggest import find_feeds, judge_feeds, search_sites, starting_feeds
from reader_core.text import excerpt
from reader_core.topic_draft import MAX_SENTENCE, MIN_SENTENCE, draft_topic
from reader_core.topic_file import MAX_FILE_BYTES, file_id, maybe_private, read_file, to_json, to_opml
from reader_core.topic_form import form_values, read_topic, version_of
from reader_core.upkeep import expect_leftovers, forget_account, forget_deleted_accounts, forget_leftovers, forget_old_posts, forget_removed_topics
from reader_core.web_app import APP_NAME, MANIFEST
from reader_core.web_search import TavilySearchAdapter
from reader_core.your_ai_page import COPY_HEADERS, PATH as YOUR_AI, render_your_ai
from workers_fetch import WorkersFetcher

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS items (
        id TEXT PRIMARY KEY, provider TEXT NOT NULL, url TEXT NOT NULL,
        title TEXT, content TEXT, published_at TEXT, fetched_at TEXT NOT NULL)""",
    "CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(title, content, content='items', content_rowid='rowid')",
    """CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, state TEXT,
        requests INTEGER, prompt_tokens INTEGER, completion_tokens INTEGER, cost_usd REAL, notes TEXT)""",
    # Shared daily LLM allowance, so manual and scheduled runs together honor DAILY_TOKEN_BUDGET.
    "CREATE TABLE IF NOT EXISTS usage_daily (day TEXT PRIMARY KEY, tokens INTEGER NOT NULL DEFAULT 0)",
]

CONTENT_CHARS = 2000
LLM_TIMEOUT_S = 120.0
PAGE_LLM_TIMEOUT_S = 45.0  # someone is waiting for the page
SUGGEST_TIMEOUT_S = 10.0  # for a page or feed that is only a lead
DRAFT_MAX_BYTES = 2 * 1024 * 1024  # for one of those while drafting, when several are read at once
DRAFT_SECONDS = 60  # for the whole draft; without time left it opens without feeds


async def d1_all(db, sql: str, *params):
    stmt = db.prepare(sql)
    if params:
        stmt = stmt.bind(*params)
    res = await stmt.all()
    return res.results.to_py() if hasattr(res.results, "to_py") else res.results


class D1Database:
    """reader_core.store.Database backed by a D1 binding."""

    def __init__(self, db):
        self.db = db

    async def all(self, sql: str, *params) -> list[dict]:
        return [dict(r) for r in await d1_all(self.db, sql, *params)]

    async def run(self, sql: str, *params) -> None:
        await self.db.prepare(sql).bind(*params).run()

    async def batch(self, statements: list[tuple]) -> None:
        await self.db.batch([self.db.prepare(sql).bind(*params) for sql, *params in statements])


async def ensure_schema(db):
    for sql in SCHEMA:
        await db.prepare(sql).run()


async def store_items(db, items: list[Item]):
    now = datetime.now(timezone.utc).isoformat()
    for it in items:
        await db.prepare(
            "INSERT OR IGNORE INTO items (id, provider, url, title, content, published_at, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
        ).bind(
            it.external_id, it.provider, str(it.canonical_url), it.title or "", (it.content or "")[:CONTENT_CHARS],
            it.published_at.isoformat() if it.published_at else None, now,
        ).run()
    # Rebuild the external-content FTS index (fine at spike scale).
    await db.prepare("INSERT INTO items_fts(items_fts) VALUES('rebuild')").run()


class D1TokenBudget:
    """The owner's daily LLM allowance in D1, so manual and scheduled runs together
    honor DAILY_TOKEN_BUDGET.

    ``reserve`` is one conditional UPDATE, so concurrent runs can't both pass
    the check; it reserves a hard upper bound for the request (see
    ``openrouter.upper_bound``), and settlement records the full billed
    count. Make one object per ranking attempt: its UTC day is fixed then and
    used for reserve and settle alike, so a call that straddles midnight
    settles against the row it reserved on, and a later batch uses its own day.
    """

    def __init__(self, db, budget: int, day: str | None = None):
        self.db, self.budget = db, budget
        self.day = day or datetime.now(timezone.utc).date().isoformat()

    async def reserve(self, tokens: int) -> bool:
        await self.db.prepare("INSERT OR IGNORE INTO usage_daily (day, tokens) VALUES (?, 0)").bind(self.day).run()
        res = await self.db.prepare(
            "UPDATE usage_daily SET tokens = tokens + ? WHERE day = ? AND tokens + ? <= ?"
        ).bind(tokens, self.day, tokens, self.budget).run()
        meta = res.meta.to_py() if hasattr(res.meta, "to_py") else res.meta
        return (meta or {}).get("changes", 0) == 1

    async def settle(self, reserved: int, actual: int) -> None:
        """Replace a reservation with the full billed count."""
        await self.db.prepare(
            "UPDATE usage_daily SET tokens = MAX(tokens - ? + ?, 0) WHERE day = ?"
        ).bind(reserved, actual, self.day).run()


def open_llm(env, account: str, timeout: float = LLM_TIMEOUT_S) -> Llm | None:
    """The model, within the daily allowance: the owner's own, or an account's part of what everyone else shares. None without a key."""
    key = getattr(env, "OPENROUTER_API_KEY", None)
    if not key:
        return None
    budget = D1TokenBudget(env.DB, int(getattr(env, "DAILY_TOKEN_BUDGET", "0") or 0)) if account == OWNER else AccountTokens(D1Database(env.DB), account)
    return Llm(WorkersFetcher(timeout=timeout), key, env.OPENROUTER_MODEL, budget)


# --- HTTP API -----------------------------------------------------------------

app = FastAPI(title=APP_NAME, docs_url=None, redoc_url=None, openapi_url=None)  # those pages would be open to everyone


def require_admin(req: Request):
    """Fail closed: no token configured means no access to spike routes.

    Requires the ``Bearer`` scheme and compares bytes, so odd header values
    get a 401 rather than an exception.
    """
    expected = getattr(req.scope["env"], "SPIKE_ADMIN_TOKEN", None)
    scheme, _, token = req.headers.get("authorization", "").strip().partition(" ")
    ok = (
        bool(expected)
        and scheme.lower() == "bearer"
        and bool(token.strip())
        and hmac.compare_digest(str(expected).encode("utf-8"), token.strip().encode("utf-8", "surrogateescape"))
    )
    if not ok:
        raise HTTPException(status_code=401, detail="unauthorized")


class EditionRequest(BaseModel):
    """What one Workflow run builds. With neither ``feeds`` nor ``account``, it is the daily run: that builds the owner's
    topics, starts a run for each other account, and clears up."""

    feeds: list[str] | None = Field(default=None, min_length=1, max_length=20)  # topic IDs
    account: str | None = None  # all topics of this one
    day: str | None = None  # the edition's, if not the day this run was started
    wait: int = Field(default=0, ge=0)  # minutes, so that not all accounts start at once


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/spike/rss", dependencies=[Depends(require_admin)])
async def spike_rss(url: HttpUrl):
    """Fetch and parse one feed inside the Worker. Proves fetch + feedparser on Pyodide."""
    result = await RssAdapter(WorkersFetcher()).retrieve(RetrievalRequest(source=str(url), max_results=10))
    return {
        "items": [{"title": i.title, "url": str(i.canonical_url), "published": i.published_at} for i in result.items],
        "people": [p.model_dump(mode="json") for p in result.people],
        "errors": [e.model_dump() for e in result.errors],
    }


@app.post("/spike/d1", dependencies=[Depends(require_admin)])
async def spike_d1(req: Request):
    """Create schema, insert two rows, run an FTS5 MATCH. Proves D1 + FTS5."""
    env = req.scope["env"]
    await ensure_schema(env.DB)
    await store_items(env.DB, [
        Item(provider="rss", external_id="spike-1", canonical_url="https://example.org/a", title="Agent evals in production", content="observability and retries"),
        Item(provider="rss", external_id="spike-2", canonical_url="https://example.org/b", title="Spinoza reading notes", content="ethics part one"),
    ])
    hits = await d1_all(env.DB, "SELECT i.id, i.title FROM items_fts f JOIN items i ON i.rowid = f.rowid WHERE items_fts MATCH ? ORDER BY rank", "evals OR observability")
    return {"fts_hits": hits}


@app.post("/spike/edition", dependencies=[Depends(require_admin)])
async def spike_edition(body: EditionRequest, req: Request):
    """Start today's editions now instead of waiting for the daily run."""
    known = {topic_id for _, topic_id in await deployment(req).topics()}
    if unknown := [f for f in body.feeds or [] if f not in known]:
        raise HTTPException(status_code=422, detail=f"unknown feeds: {', '.join(unknown)}")
    instance = await req.scope["env"].EDITION_WORKFLOW.create(params=json.dumps({"feeds": body.feeds}))
    return {"workflow_instance": instance.id}


# --- Pages for everyone -------------------------------------------------------


def contact_of(env) -> str:
    """Whom to write to about privacy. Without it, neither page below exists: a copy of the reader makes no promises that its owner didn't choose to."""
    return (getattr(env, "CONTACT_EMAIL", None) or "").strip()


def require_contact(req: Request) -> str:
    if contact := contact_of(req.scope["env"]):
        return contact
    raise HTTPException(status_code=404)


@app.get("/about", dependencies=[Depends(require_contact)])
async def about():
    """What this is, for people without a sign-in and for Google, which wants a public home page."""
    return page(render_about())


@app.get("/privacy")
async def privacy(contact: str = Depends(require_contact)):
    return page(render_privacy(contact))


@app.get("/fonts/{name}")
async def font(name: str):
    """Open, because the sign-in pages use it too."""
    if name not in FONTS:
        raise HTTPException(status_code=404)
    return Response(FONTS[name], media_type="font/woff2", headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})


# --- Reading pages ------------------------------------------------------------


class SignInFirst(Exception):
    """Nobody is signed in, or only someone whose email address isn't confirmed."""


@app.exception_handler(SignInFirst)
async def sign_in_first(req: Request, _: SignInFirst):
    return go("/sign-in") if req.method in ("GET", "HEAD") else page(render_signed_out(), 401)


@app.exception_handler(LoginDown)
async def login_down(req: Request, exc: LoginDown):
    print(f"the login failed: {exc}")
    return page(render_down(), 503)


async def require_reader(req: Request):
    """Only signed-in people, each with their own account.

    With a login, that is whoever its cookie names, and Access isn't asked. Without one, it is
    everyone whom Access lets in, and they share the owner's account.
    """
    if login := login_of(req):
        person = await login.who()
        if person is None or not person.verified:
            raise SignInFirst
        await let_in(req, person)
    elif not await through_access(req):
        raise HTTPException(status_code=403, detail="Cloudflare Access sign-in required")
    else:
        req.scope["account"] = account_of(req)


async def through_access(req: Request) -> bool:
    """Whether this reader's own Cloudflare Access application signed the request in.

    ``ctx.access`` is set by the Workers runtime, not by a header, so a caller
    can't forge it. It stays unset if the Access application is ever removed or
    the Worker becomes reachable by another route, and nothing opens then.
    ``ACCESS_AUD`` names the application, or else the one chosen on the first-run
    page, so signing in to a different one isn't enough. Fails closed when there is neither.
    """
    aud = req.scope.get("access_aud")
    expected = aud and (configured_aud(req) or await deployment(req).access_aud())
    if not (aud and expected and hmac.compare_digest(str(aud).encode(), str(expected).encode())):
        return False
    # Access can't tell people apart. Once the owner has a login, losing the binding must not make everyone it lets in the owner.
    if login_of(req) is None and await deployment(req).owner_login():
        raise LoginDown("the owner has a login, but there is no LOGIN binding")
    return True


def account_of(req: Request) -> str:
    """Whose reader a request is about that Access let in. Access guards the door but doesn't tell people apart here."""
    return OWNER


async def let_in(req: Request, person: Person) -> None:
    """The only place that gives someone with a login an account."""
    req.scope["person"], req.scope["account"] = person, await deployment(req).account_of(person.id)
    if HAS_BOARD.get() and req.method == "GET":
        FOLLOWED.set(await board_of(req).followed(req.scope["account"]))  # for the menu


def login_of(req: Request) -> Login | None:
    """The login, if this reader has one. The binding is the switch."""
    binding = getattr(req.scope["env"], "LOGIN", None)
    if not binding:
        return None
    if "login" not in req.scope:
        req.scope["login"] = Login(binding, own_origin(req), req.headers)
    return req.scope["login"]


def the_login(req: Request) -> Login:
    """For pages that only a reader with a login has."""
    if login := login_of(req):
        return login
    raise HTTPException(status_code=404)


async def require_owner(req: Request):
    """For what concerns the whole deployment, such as its keys."""
    await require_reader(req)
    if req.scope["account"] != OWNER:
        raise HTTPException(status_code=404)


def configured_aud(req: Request) -> str | None:
    return getattr(req.scope["env"], "ACCESS_AUD", None) or None


def page(body: str, status: int = 200, headers: dict[str, str] = HEADERS) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers=headers)


def reader_store(req: Request) -> EditionStore:
    """What the signed-in account has. Fails on a route that forgot to require a sign-in."""
    return EditionStore(D1Database(req.scope["env"].DB), req.scope["account"])


def deployment(req: Request) -> Deployment:
    return Deployment(D1Database(req.scope["env"].DB))


def board_of(req: Request) -> Board:
    return Board(D1Database(req.scope["env"].DB))


def find(topics: list[FeedSpec], topic_id: str) -> FeedSpec | None:
    return next((t for t in topics if t.id == topic_id), None)


def no_such_topic(topics: list[FeedSpec]) -> HTMLResponse:
    return page(render_message(topics, "No such topic", "Pick one of the topics above."), 404)


@app.get("/")
async def home(req: Request):
    """The first topic's edition, or the next step while the reader is being set up. For people without a sign-in, what this is."""
    if not login_of(req) and not configured_aud(req):
        try:
            chosen = await deployment(req).access_aud()
        except Exception as exc:
            print(f"reading the setup failed: {exc!r}")
            return page(render_no_tables(), 503)
        if not chosen:
            return page(render_claim() if req.scope.get("access_aud") else render_turn_on_access(), 403)
    try:
        await require_reader(req)
    except SignInFirst:
        if not contact_of(req.scope["env"]):  # the home page links to the public pages, which don't exist then
            raise
        # When the login can't say who a cookie belongs to, that isn't SignInFirst: its page tells a reader why the editions are missing.
        try:
            sign_ups = await the_login(req).sign_ups()
        except LoginDown as exc:  # the page says what this is all the same
            print(f"the login failed: {exc}")
            sign_ups = None
        return page(render_home(sign_ups=sign_ups, plans=HAS_PLAN.get(), board=HAS_BOARD.get()), headers=HOME_HEADERS)
    return await read_edition(req, None)


@app.get("/manifest.webmanifest", dependencies=[Depends(require_reader)])
async def manifest():
    """Lets a browser install the site as an app."""
    return Response(MANIFEST, media_type="application/manifest+json", headers=HEADERS)


@app.get("/f/{feed_id}", dependencies=[Depends(require_reader)])
async def latest_edition(req: Request, feed_id: str):
    return await read_edition(req, feed_id)


@app.get("/f/{feed_id}/{day}", dependencies=[Depends(require_reader)])
async def dated_edition(req: Request, feed_id: str, day: date):
    return await read_edition(req, feed_id, day.isoformat())


async def read_edition(req: Request, feed_id: str | None, day: str | None = None) -> Response:
    """One edition; the first topic's when ``feed_id`` is None, or the setup page if there has never been a topic."""
    store = reader_store(req)
    topics = await store.topics()
    if not topics:
        if feed_id is None and FOLLOWED.get():
            return go(f"/board/{FOLLOWED.get()[0][0]}")
        if feed_id is None and not await store.topics(removed=True):
            return go("/setup" if store.account == OWNER else "/start")
        return page(render_message(topics, "No topics", "Add one under Topics to get a daily edition."))
    feed = find(topics, feed_id) if feed_id else topics[0]
    if feed is None:
        return no_such_topic(topics)
    edition = await store.edition(feed.id, day)
    if paused := not day and feed.id in await store.paused():
        await offer_plan(store)
    if edition is None and day:
        return page(render_message(topics, "No edition that day", "Pick a topic above to read its latest edition."), 404)
    if edition is None:
        building = bool(await store.active_build(feed.id))
        meanwhile = await offers(req, f"/f/{feed.id}", "While you wait") if building and await store.first_day() is None else ""
        return page(render_empty(topics, feed, await store.last_run(feed.id), building, paused, meanwhile))
    older, newer = await store.neighbours(feed.id, edition["edition_date"])
    return page(render_edition(topics, feed, edition, older, newer, paused=paused, first=edition["edition_date"] == await store.first_day(), ask=not (await store.profile()).text))


# --- Someone's first visit ---------------------------------------------------------------

OFFERED = 8  # topics of the board


async def offers(req: Request, back: str, title: str) -> str:
    """A few topics of the board to follow with one press. "" without a board, or while there is nothing on it."""
    if not HAS_BOARD.get():
        return ""
    return render_offers(await board_of(req).to_start_with(req.scope["account"], OFFERED), dict(FOLLOWED.get()), back, title)


@app.get("/start", dependencies=[Depends(require_reader)])
async def start(req: Request):
    return await show_start(req)


async def show_start(req: Request, sentence: str = "", problem: str = "", status: int = 200) -> HTMLResponse:
    return page(render_start(await reader_store(req).topics(), await offers(req, "/start", "Or start reading now"), sentence, problem), status)


# --- Liking and saving posts, editing topics ------------------------------------------

MAX_FORM_BYTES = 32_000
AGENT_CHANGES = 50  # on a page


OLD_ADDRESS_SERVES = ("/mcp", "/feeds/", "/health")  # agents lose their token in a redirect, and not every feed reader follows one


def moved_to(req: Request) -> str | None:
    """Where a page is now, if ``SITE_HOST`` names another address of this site than the one asked for.

    What a page that was already open sends is still taken, so no change gets lost. The redirect is a
    temporary one: browsers remember the other kind, and then moving back wouldn't work.
    """
    if not at_old_address(req) or req.method not in ("GET", "HEAD") or req.url.path.startswith(OLD_ADDRESS_SERVES):
        return None
    path = (req.scope.get("raw_path") or quote(req.url.path).encode()).decode("ascii", "replace")  # as it was sent
    return f"https://{site_host(req)}{path}" + (f"?{req.url.query}" if req.url.query else "")


def at_old_address(req: Request) -> bool:
    return req.url.netloc.lower() != site_host(req)


def site_host(req: Request) -> str:
    return (getattr(req.scope["env"], "SITE_HOST", None) or req.url.netloc).lower()


async def answer_at_old_address(req: Request, receive, send):
    """A form from a page that was open is saved, and the browser goes on to the new address from a page of
    its own. In a redirect, ``form-action`` would stop it, and the change would look as if it had failed."""
    replaced = False

    async def send_page(message):
        nonlocal replaced
        if message["type"] == "http.response.start":
            to = dict(message["headers"]).get(b"location", b"").decode("latin-1")
            if message["status"] == 303 and to.startswith("/"):
                replaced = True
                return await page(render_moved(f"https://{site_host(req)}{to}"))(req.scope, receive, send)
        if not replaced:
            await send(message)

    await app(req.scope, receive, send_page)


def own_origin(req: Request) -> str:
    return f"{req.url.scheme}://{req.url.netloc}"


def require_own_form(req: Request):
    """Only changes sent by this site's own pages.

    Browsers send the Access cookie along with a form that another site submits,
    so a sign-in alone doesn't show that the reader meant it. They also say which
    site a form came from, in a header that pages can't alter. No header, no change.
    """
    if req.headers.get("origin") != own_origin(req):
        raise HTTPException(status_code=403, detail="This change didn't come from the reader's own pages")


CHANGES = [Depends(require_reader), Depends(require_own_form)]


# --- Login ----------------------------------------------------------------------------


@app.api_route("/api/auth/{path:path}", methods=["GET", "POST"])
@app.api_route("/.well-known/{path:path}", methods=["GET"])
async def pass_to_login(req: Request, path: str):
    """What agents, sign-in providers and links in emails ask the login itself."""
    login = the_login(req)
    if not PUBLIC.fullmatch(req.url.path):
        raise HTTPException(status_code=404)
    query = f"?{req.url.query}" if req.url.query else ""
    return passed_on(await login.pass_on(req.method, req.url.path + query, await read_body(req, MAX_FORM_BYTES)))


def passed_on(got: Answer) -> Response:
    headers = {k: v for k, v in got.headers if k in ("cache-control", "content-type", "dpop-nonce", "location", "pragma", "retry-after", "www-authenticate")}
    return Response(got.body, got.status, {"Cache-Control": "no-store", **headers, "X-Content-Type-Options": "nosniff"})


def go_on(url: str) -> Response:
    """Where the login says to go next: a page here, or back to the agent that sent someone."""
    if url.startswith("/") and not url.startswith(("//", "/\\")):
        return go(url)
    if urlsplit(url).scheme.lower() in ("", "javascript", "data", "vbscript", "blob", "file"):
        raise HTTPException(status_code=400, detail="That isn't an address to go to")
    return page(render_go_on(url))


def flow_of(req: Request) -> str:
    """What an agent asked for, which the login signed and put behind the address of the sign-in page."""
    return req.url.query if {"sig", "client_id"} <= req.query_params.keys() else ""


@app.get("/sign-in")
async def sign_in(req: Request, error: str = ""):
    login, flow = the_login(req), flow_of(req)
    person = await login.who()
    if person and person.verified and not flow and not error:
        return go("/")
    return page(render_sign_in(await login.providers(), flow, problem=problem_of(error)))


@app.post("/sign-in", dependencies=[Depends(require_own_form)])
async def send_sign_in(req: Request):
    login, form = the_login(req), await read_form(req)
    email, flow = form.get("email", "").strip(), form.get("flow", "")
    got = await login.ask(f"{API}/sign-in/email", {"email": email, "password": form.get("password", ""), **({"oauth_query": flow} if flow else {})})
    if got.ok:
        return go_on(got.data.get("url") or "/")
    status = got.status if 400 <= got.status < 500 else 502
    return page(render_sign_in(await login.providers(), flow, email, problem_of(got.code or "unknown")), status)


@app.get("/sign-in/{provider}")
async def sign_in_with(req: Request, provider: str, flow: str = ""):
    login = the_login(req)
    if provider not in PROVIDERS or provider not in await login.providers():
        raise HTTPException(status_code=404)
    got = await login.ask(f"{API}/sign-in/social", {"provider": provider, "callbackURL": "/", "errorCallbackURL": "/sign-in", **({"oauth_query": flow} if flow else {})})
    if not got.ok:
        return page(render_sign_in(await login.providers(), problem=problem_of(got.code or "unknown")), 400)
    return go(got.data["url"])


async def bot_checked(login: Login, render: Callable[..., str], *shown: str | list[str], status: int = 200) -> HTMLResponse:
    """A page whose form checks for bots, if the login does."""
    site_key = await login.bot_check()
    return page(render(site_key, *shown), status, BOT_CHECK_HEADERS if site_key else HEADERS)


@app.get("/sign-up")
async def sign_up(req: Request):
    login = the_login(req)
    return await bot_checked(login, render_sign_up, await login.providers(), flow_of(req)) if await login.sign_ups() else page(render_sign_up_closed())


@app.post("/sign-up", dependencies=[Depends(require_own_form)])
async def send_sign_up(req: Request):
    """Says the same whether or not the address has an account already. An email tells its owner which.

    The login wants a password, so it gets one that nobody knows. The link in the email is how to choose the real one.
    """
    login, form = the_login(req), await read_form(req)
    if not await login.sign_ups():  # also here, or the answer would tell which addresses have an account
        return page(render_sign_up_closed(), 403)
    email = form.get("email", "").strip()
    got = await login.ask(f"{API}/sign-up/email", {"email": email, "name": "", "password": secrets.token_urlsafe(32)}, form.get(BOT_CHECK_FIELD, ""))
    return page(render_check_mail(email)) if got.ok else await bot_checked(login, render_sign_up, await login.providers(), form.get("flow", ""), email, problem_of(got.code or "unknown"), status=422)


@app.get("/forgot")
async def forgot(req: Request):
    return await bot_checked(the_login(req), render_forgot)


@app.post("/forgot", dependencies=[Depends(require_own_form)])
async def send_forgot(req: Request):
    login, form = the_login(req), await read_form(req)
    got = await login.ask(f"{API}/request-password-reset", {"email": form.get("email", "").strip(), "redirectTo": "/reset"}, form.get(BOT_CHECK_FIELD, ""))
    return page(render_forgot_sent()) if got.ok else await bot_checked(login, render_forgot, problem_of(got.code or "unknown"), status=422)


@app.get("/reset")
async def reset(req: Request, token: str = ""):
    the_login(req)
    return page(render_reset(token))


@app.post("/reset", dependencies=[Depends(require_own_form)])
async def send_reset(req: Request):
    login, form = the_login(req), await read_form(req)
    token = form.get("token", "")
    got = await login.ask(f"{API}/reset-password", {"token": token, "newPassword": form.get("password", "")})
    if got.ok:
        return page(render_sign_in(await login.providers(), note="Your password is saved. Sign in with it."))
    return page(render_reset("" if got.code == "INVALID_TOKEN" else token, problem_of(got.code or "unknown")), 422)


@app.post("/sign-out", dependencies=[Depends(require_own_form)])
async def sign_out(req: Request):
    got = await the_login(req).ask(f"{API}/sign-out", {})
    return go("/sign-in") if got.ok else page(render_message([], "You’re still signed in", problem_of(got.code or "unknown")), 502)


@app.get("/connect")
async def connect_agent(req: Request):
    """Ask whether an agent may use the reader."""
    login, flow = the_login(req), flow_of(req)
    if not flow:
        raise HTTPException(status_code=404)
    person = await login.who()
    if person is None or not person.verified:
        return go(f"/sign-in?{flow}")
    if (agent := await login.client(req.query_params["client_id"])) is None:
        raise HTTPException(status_code=404)
    return page(render_connect(person, *agent, flow))


@app.post("/connect", dependencies=CHANGES)
async def answer_agent(req: Request):
    login, form = the_login(req), await read_form(req)
    got = await login.ask(f"{API}/oauth2/consent", {"accept": form.get("answer") == "yes", "oauth_query": form.get("flow", "")})
    if got.ok and got.data.get("url"):
        return go_on(got.data["url"])
    return page(render_message([], "Not connected", problem_of("INVALID_SIGNATURE")), 400)


async def can_claim(req: Request) -> bool:
    """Whoever got in through Access could already read and change everything the owner has."""
    store = reader_store(req)
    if await deployment(req).owner_login() is not None or await store.topics() or await store.topics(removed=True):
        return False
    plan = await billing.plan_of(store.db, store.account)
    return not plan.subscribed and await through_access(req)


async def show_account(req: Request, problem: str = "", note: str = "", status: int = 200) -> HTMLResponse:
    login, topics = the_login(req), await reader_store(req).topics()
    sign_ups = await login.sign_ups() if req.scope["account"] == OWNER else None
    return page(render_account(topics, req.scope["person"], await login.agents(), await login.linked(), await can_claim(req), sign_ups, problem, note, has_plan=await sees_plan(req)), status)


@app.get("/account", dependencies=[Depends(the_login), Depends(require_reader)])
async def account(req: Request):
    return await show_account(req)


@app.post("/account/disconnect", dependencies=[Depends(the_login), *CHANGES])
async def disconnect_agent(req: Request):
    await the_login(req).disconnect((await read_form(req)).get("agent", ""))
    return go("/account")


@app.post("/account/claim", dependencies=[Depends(the_login), *CHANGES])
async def claim_owner(req: Request):
    """Tie the account from before there were logins to this one."""
    possible, store, stripe = await can_claim(req), reader_store(req), connect_stripe(req)
    if possible:  # and close any page to pay on that they still have open
        try:
            plan = await billing.sync_account(store.db, stripe, store.account) if stripe else billing.Plan()
            if possible := not plan.subscribed:
                await billing.end_subscriptions(store.db, stripe, store.account)
        except billing.StripeError as exc:
            print(f"Stripe: {exc}")
            return await show_account(req, NO_STRIPE, status=502)
    if not possible or not await deployment(req).claim_owner(req.scope["person"].id):
        return await show_account(req, "That isn’t possible with this login.", status=409)
    return go("/")


@app.get("/account/delete", dependencies=[Depends(the_login), Depends(require_reader)])
async def ask_to_delete(req: Request):
    if req.scope["account"] == OWNER:
        raise HTTPException(status_code=404)
    return page(render_delete_account(await reader_store(req).topics(), req.scope["person"]))


@app.post("/account/delete", dependencies=[Depends(the_login), *CHANGES])
async def delete_account(req: Request):
    """Delete the account and the login, for good. The owner's account is the reader's own, so that one stays."""
    store, person = reader_store(req), req.scope["person"]
    if store.account == OWNER:
        raise HTTPException(status_code=404)
    if (await read_form(req)).get("email", "").strip().casefold() != person.email.casefold():
        return page(render_delete_account(await store.topics(), person, "That isn’t this account’s email address. Nothing was deleted."), 422)
    stripe = connect_stripe(req)
    await the_login(req).gone([person.id])  # raises LoginDown now, rather than when half is deleted
    try:
        await billing.end_subscriptions(store.db, stripe, store.account)
    except billing.StripeError as exc:
        print(f"ending a subscription failed: {exc}")
        return page(render_delete_account(await store.topics(), person, "Your paid plan couldn’t be ended now, so nothing was deleted. Try again in a few minutes."), 502)
    await expect_leftovers(store.db, store.account)  # first, so that nothing stays behind if a later step fails
    await forget_account(store.db, store.account)
    await the_login(req).delete(person)
    # What another tab or an agent added in between:
    await billing.close(store.db, stripe, store.account)
    await forget_account(store.db, store.account)
    return page(render_deleted())


@app.post("/account/sign-ups", dependencies=[Depends(the_login), Depends(require_own_form), Depends(require_owner)])
async def switch_sign_ups(req: Request):
    """Close signing up, or open it again. Whoever has an account keeps it."""
    await the_login(req).sign_ups((await read_form(req)).get("open") == "yes")
    return go("/account")


# --- The paid plan -----------------------------------------------------------------------

MAX_MESSAGE_BYTES = 512 * 1024
NO_STRIPE = "Stripe can’t be reached now, or refused. Nothing was changed. Try again in a few minutes."


def sells(env) -> bool:
    """Whether there is a paid plan: only with people who have accounts, and once Stripe is set up."""
    return bool(getattr(env, "LOGIN", None)) and billing.ready(lambda name: getattr(env, name, None))


def connect_stripe(req: Request) -> billing.Stripe | None:
    return billing.connect(WorkersFetcher(timeout=SUGGEST_TIMEOUT_S), settings_of(req))


def stripe_of(req: Request) -> billing.Stripe:
    if not getattr(req.scope["env"], "LOGIN", None) or not (stripe := connect_stripe(req)):
        raise HTTPException(status_code=404)
    return stripe


async def sees_plan(req: Request) -> bool:
    """Anyone with an account but the owner, who has no limits to lift. While nothing is sold, only those who have a plan, or if there are codes to get one with."""
    if req.scope["account"] == OWNER:
        return False
    db, account = reader_store(req).db, req.scope["account"]
    plan = await billing.plan_of(db, account)
    return HAS_PLAN.get() or plan.subscribed or await codes.any_codes(db) or await codes.gift_of(db, account) is not None


async def require_customer(req: Request):
    await require_reader(req)
    if not await sees_plan(req):
        raise HTTPException(status_code=404)


BUYER = [Depends(stripe_of), Depends(require_customer)]


async def can_buy(store: EditionStore) -> bool:
    """Not for someone whose number of topics was set by hand, since paying wouldn't change it, or who has the plan by a code."""
    return HAS_PLAN.get() and await limit_by_hand(store.db, store.account) is None and await codes.gift_of(store.db, store.account) is None


async def offer_plan(store: EditionStore) -> None:
    """Have this request's pages mention the paid plan only if this account can buy it."""
    HAS_PLAN.set(await can_buy(store))


async def show_plan(req: Request, note: str = "", problem: str = "", status: int = 200, code: str = "") -> HTMLResponse:
    store = reader_store(req)
    plan, gift, by_hand = await billing.plan_of(store.db, store.account), await codes.gift_of(store.db, store.account), await limit_by_hand(store.db, store.account)
    ask = not plan.subscribed and by_hand is None and not (gift and gift.until is None) and await codes.any_codes(store.db)
    return page(render_plan(await store.topics(), plan, await topic_limit(store.db, store.account), note, problem, HAS_PLAN.get() and by_hand is None, gift, ask, code), status)


@app.get("/plan", dependencies=[Depends(the_login), Depends(require_customer)])
async def plan(req: Request):
    return await show_plan(req)


@app.post("/plan/code", dependencies=[Depends(the_login), Depends(require_customer), Depends(require_own_form)])
async def use_code(req: Request):
    store, code = reader_store(req), (await read_form(req)).get("code", "")
    if problem := await codes.why_not(store.db, store.account, code):  # before closing the page to pay on, which they may still want
        return await show_plan(req, problem=problem, status=422, code=code[:40])
    stripe = connect_stripe(req)
    try:
        await billing.close_pages(store.db, stripe, store.account)
    except billing.StripeError as exc:
        print(f"Stripe: {exc}")
        return await show_plan(req, problem=NO_STRIPE, status=502, code=code[:40])
    if problem := await codes.redeem(store.db, store.account, code):
        return await show_plan(req, problem=problem, status=422, code=code[:40])
    try:  # again, for a page opened in another tab meanwhile. ``subscribe`` closes any that is opened from now on
        await billing.close_pages(store.db, stripe, store.account)
    except billing.StripeError as exc:
        print(f"closing a page to pay on failed: {exc}")
    return go("/plan")


@app.get("/codes", dependencies=[Depends(the_login), Depends(require_owner)])
async def list_codes(req: Request):
    store = reader_store(req)
    return page(render_codes(await store.topics(), await codes.all_codes(store.db), own_origin(req).partition("://")[2]))


@app.post("/codes", dependencies=[Depends(the_login), Depends(require_own_form), Depends(require_owner)])
async def make_code(req: Request):
    await codes.create(reader_store(req).db, " ".join((await read_form(req)).get("note", "").split())[:codes.MAX_NOTE])
    return go("/codes")


@app.post("/codes/off", dependencies=[Depends(the_login), Depends(require_own_form), Depends(require_owner)])
async def take_code_back(req: Request):
    await codes.take_back(reader_store(req).db, (await read_form(req)).get("code", ""))
    return go("/codes")


@app.get("/plan/done", dependencies=BUYER)
async def back_from_stripe(req: Request, stripe: billing.Stripe = Depends(stripe_of)):
    """Where Stripe's pages lead back to. Asks how things are now, since its message may take longer than the person."""
    store = reader_store(req)
    try:
        now = await billing.sync_account(store.db, stripe, store.account)
    except billing.StripeError as exc:
        print(f"checking a subscription failed: {exc}")
        return await show_plan(req, "If you just paid or changed something, it can take a few minutes to show here.")
    return await show_plan(req, "" if now.paid else "If you just paid, it can take a few minutes to show here.")


@app.post("/plan/subscribe", dependencies=[*BUYER, Depends(require_own_form)])
async def subscribe(req: Request, stripe: billing.Stripe = Depends(stripe_of)):
    every, store = (await read_form(req)).get("every", ""), reader_store(req)
    if every not in PAID_PRICES:
        raise HTTPException(status_code=422, detail="Choose a month or a year")
    if not await can_buy(store):
        return await show_plan(req, status=409)
    answer = await to_stripe(req, billing.checkout(store.db, stripe, store.account, req.scope["person"].email, every, own_origin(req)))
    if await the_login(req).gone([req.scope["person"].id]):  # deleted in another tab meanwhile, maybe before there was a customer to delete
        await billing.close(store.db, stripe, store.account)
        return page(render_deleted())
    if await deployment(req).owner_login() == store.account:  # claimed in another tab meanwhile. The owner has no page to cancel on
        await billing.close(store.db, stripe, store.account)
        return go("/")
    if await codes.gift_of(store.db, store.account):  # used a code in another tab meanwhile
        return await to_stripe(req, billing.close_pages(store.db, stripe, store.account))
    return answer


@app.post("/plan/manage", dependencies=[*BUYER, Depends(require_own_form)])
async def manage_plan(req: Request, stripe: billing.Stripe = Depends(stripe_of)):
    store = reader_store(req)
    return await to_stripe(req, billing.portal(store.db, stripe, store.account, own_origin(req)))


async def to_stripe(req: Request, asked: Awaitable[str | None]) -> Response:
    try:
        url = await asked
    except billing.StripeError as exc:
        print(f"Stripe: {exc}")
        return await show_plan(req, problem=NO_STRIPE, status=502)
    return page(render_to_stripe(url)) if url else go("/plan")


@app.post("/stripe/webhook")
async def message_from_stripe(req: Request, stripe: billing.Stripe = Depends(stripe_of)):
    """Stripe says that a subscription changed. Its signature is the sign-in, so Cloudflare Access has to let this address through.

    Any answer but 200 makes Stripe send it again later.
    """
    if not (secret := settings_of(req)("STRIPE_WEBHOOK_SECRET")):
        raise HTTPException(status_code=404)
    body = await read_body(req, MAX_MESSAGE_BYTES)
    try:
        customer = billing.customer_in(body, req.headers.get("stripe-signature", ""), secret)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail="Not a message from Stripe") from None
    if customer:
        try:
            await billing.sync(D1Database(req.scope["env"].DB), stripe, customer)
        except billing.StripeError as exc:
            print(f"checking a subscription failed: {exc}")
            raise HTTPException(status_code=503, detail="Send it again later") from None
    return Response("ok", media_type="text/plain")


# --- First run ----------------------------------------------------------------


@app.post("/setup/sign-in", dependencies=[Depends(require_own_form)])
async def choose_sign_in(req: Request):
    """Tie a new reader to the Access application that signed this request in.

    Its owner's Access policy decides who can get here, and only the first choice counts.
    """
    aud = req.scope.get("access_aud")
    if not aud:
        raise HTTPException(status_code=403, detail="Cloudflare Access sign-in required")
    if not configured_aud(req):
        await deployment(req).choose_access(str(aud))
    return go("/")


def settings_of(req: Request):
    return lambda name: getattr(req.scope["env"], name, None)


@app.get("/setup", dependencies=[Depends(require_owner)])
async def setup(req: Request):
    return page(render_setup(await reader_store(req).topics(), settings_of(req)))


@app.post("/setup/check", dependencies=[Depends(require_owner), Depends(require_own_form)])
async def check_setup(req: Request):
    results = await check_keys(WorkersFetcher(timeout=SUGGEST_TIMEOUT_S), settings_of(req))
    return page(render_setup(await reader_store(req).topics(), settings_of(req), results))


async def read_body(req: Request, limit: int) -> bytes:
    body = b""
    async for chunk in req.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(status_code=413, detail="That's too much for one form")
    return body


async def read_upload(req: Request) -> bytes:
    """The file from a form with one file box. Empty if none was picked."""
    body = await read_body(req, MAX_FILE_BYTES + 2_000)  # what surrounds the file
    boundary = re.search(r'boundary="?([^";]+)', req.headers.get("content-type", ""))
    if boundary:
        for part in (b"\r\n" + body).split(b"\r\n--" + boundary[1].encode()):
            head, _, data = part.partition(b"\r\n\r\n")
            if re.search(rb'(?i)content-disposition:[^\r\n]*;\s*name="file"', head):
                return data
    return b""


async def read_form(req: Request) -> dict[str, str]:
    """A plain HTML form's fields. Read by hand because FastAPI needs another package for it."""
    body = await read_body(req, MAX_FORM_BYTES)
    return dict(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))


def go(path: str) -> RedirectResponse:
    """Show a page after a change, so reloading it doesn't repeat the change."""
    return RedirectResponse(path, status_code=303, headers=HEADERS)


def decided(req: Request, path: str, saved: bool, **shown: str) -> Response:
    """After a change on a page of suggestions. Its script has already taken the card away, and needs to know if it
    worked. ``shown`` is text for the new row in a list, by the class of the element that it goes in."""
    if not req.headers.get("x-in-place"):
        return go(path)
    return JSONResponse(shown, headers=HEADERS) if saved else Response(path, 409, media_type="text/plain", headers=HEADERS)


def refused(req: Request, why: str) -> Response | None:
    """What was in the way of a change, for that script to show on the card."""
    return Response(why, 422, media_type="text/plain", headers=HEADERS) if req.headers.get("x-in-place") else None


def back_to(form: dict[str, str]) -> str:
    """The page a Like or Save button was on. Only our own paths, never another site."""
    back = form.get("back", "")
    return back if re.fullmatch(r"(/(f|board)/[a-z0-9-]+/\d{4}-\d{2}-\d{2}|/saved)#p\d+", back, re.ASCII) else "/saved"


@app.get("/saved", dependencies=[Depends(require_reader)])
async def saved_posts(req: Request):
    store = reader_store(req)
    return page(render_saved(await store.topics(), await store.saved()))


@app.post("/save", dependencies=CHANGES)
async def save_post(req: Request):
    form = await read_form(req)
    await reader_store(req).save(form.get("post", ""))
    return go(back_to(form))


@app.post("/unsave", dependencies=CHANGES)
async def unsave_post(req: Request):
    form = await read_form(req)
    await reader_store(req).unsave(form.get("post", ""))
    return go(back_to(form))


@app.post("/like", dependencies=CHANGES)
async def like_post(req: Request):
    form = await read_form(req)
    await reader_store(req).like(form.get("post", ""), form.get("topic", ""))
    return go(back_to(form))


@app.post("/unlike", dependencies=CHANGES)
async def unlike_post(req: Request):
    form = await read_form(req)
    await reader_store(req).unlike(form.get("post", ""), form.get("topic", ""))
    return go(back_to(form))


@app.post("/not-for-me", dependencies=CHANGES)
async def not_for_me(req: Request):
    form = await read_form(req)
    await reader_store(req).set_not_for_me(form.get("post", ""), form.get("topic", ""), form.get("why", ""))
    return go(back_to(form))


@app.post("/not-for-me/undo", dependencies=CHANGES)
async def undo_not_for_me(req: Request):
    form = await read_form(req)
    await reader_store(req).undo_not_for_me(form.get("post", ""), form.get("topic", ""))
    return go(back_to(form))


@app.get("/suggested", dependencies=[Depends(require_reader)])
async def suggested_feeds(req: Request):
    store = reader_store(req)
    topics = await store.topics()
    return page(render_suggestions(topics, await store.feeds_to_review(topics), await store.suggestions("dismissed")), headers=DECIDE_HEADERS)


@app.post("/suggested/add", dependencies=CHANGES)
async def add_suggested(req: Request):
    """Add a suggested feed to its topic. The address comes from the database, not from the form."""
    store, form = reader_store(req), await read_form(req)
    topics = await store.topics()
    topic = find(topics, form.get("topic", ""))
    if topic is None:
        return no_such_topic(topics)
    there = await store.suggestion(topic.id, form.get("site", "")) is not None
    if not await store.add_suggestion(topic.id, form.get("site", "")):
        message = f"“{topic.name}” can’t take another feed. Remove one from it under Topics, then add this one."
        return refused(req, message) or page(render_message(topics, "Not added", message), 409)
    return decided(req, "/suggested", there)


@app.post("/suggested/dismiss", dependencies=CHANGES)
async def dismiss_suggested(req: Request):
    form = await read_form(req)
    saved = await reader_store(req).decide_suggestion(form.get("topic", ""), form.get("site", ""), "dismissed")
    return decided(req, "/suggested", saved)


@app.post("/suggested/restore", dependencies=CHANGES)
async def restore_suggested(req: Request):
    form = await read_form(req)
    await reader_store(req).decide_suggestion(form.get("topic", ""), form.get("site", ""), "pending")
    return go("/suggested")


@app.get("/people", dependencies=[Depends(require_reader)])
async def suggested_people(req: Request):
    store = reader_store(req)
    return page(render_people(await store.topics(), await store.people(), await store.people("saved"), await store.people("dismissed")), headers=DECIDE_HEADERS)


PERSON_CHANGES = {"save": "saved", "unsave": "pending", "dismiss": "dismissed", "restore": "pending"}


@app.post("/people/{change}", dependencies=CHANGES)
async def decide_person(req: Request, change: str):
    if change not in PERSON_CHANGES:
        raise HTTPException(status_code=404)
    store, form = reader_store(req), await read_form(req)
    topics = await store.topics()
    topic = find(topics, form.get("topic", ""))
    if topic is None:
        return no_such_topic(topics)
    saved = await store.decide_person(topic.id, form.get("person", ""), PERSON_CHANGES[change])
    return decided(req, "/people", saved)


OUT_OF_MODEL = "Today’s use of the model has run out. The next day starts at midnight UTC."


def page_llm(req: Request) -> Llm:
    """The model for a page someone is waiting for."""
    llm = open_llm(req.scope["env"], req.scope["account"], PAGE_LLM_TIMEOUT_S)
    if llm is None:
        raise NoAnswer("no OpenRouter key")
    return llm


@app.get("/topics", dependencies=[Depends(require_reader)])
async def topic_list(req: Request):
    store = reader_store(req)
    limit = await topic_limit(store.db, store.account)
    await offer_plan(store)
    more = PAID_TOPICS if HAS_PLAN.get() and limit is not None and limit < PAID_TOPICS else None
    return page(render_topics(await store.topics(), await store.topics(removed=True), limit, await store.paused(), more))


class TopicsFull(Exception):
    """The account has as many topics as it can have at once."""

    def __init__(self, topics: list[FeedSpec], limit: int):
        self.topics, self.limit = topics, limit


@app.exception_handler(TopicsFull)
async def topics_full(req: Request, exc: TopicsFull):
    return page(render_full(exc.topics, exc.limit), 409)


async def need_room(req: Request):
    """Before anything that ends in one more topic, so that nobody fills in a form for nothing."""
    store = reader_store(req)
    limit = await topic_limit(store.db, store.account)
    if limit is not None and len(topics := await store.topics()) >= limit:
        await offer_plan(store)
        raise TopicsFull(topics, limit)


ROOM = Depends(need_room)


@app.get("/topics/new", dependencies=[Depends(require_reader), ROOM])
async def new_topic(req: Request, example: str = ""):
    return page(render_new_topic(await reader_store(req).topics(), EXAMPLES.get(example, "")))


@app.get("/topics/new/form", dependencies=[Depends(require_reader), ROOM])
async def new_topic_form(req: Request):
    return page(render_topic_form(await reader_store(req).topics(), {}))


@app.post("/topics/new/draft", dependencies=[*CHANGES, ROOM])
async def draft_new_topic(req: Request):
    """Fill in the topic form from a sentence. The topic exists only once that form is sent."""
    store = reader_store(req)
    topics = await store.topics()
    sentence = " ".join((await read_form(req)).get("sentence", "").split())
    if not MIN_SENTENCE <= len(sentence) <= MAX_SENTENCE:
        return page(render_new_topic(topics, sentence, f"Write between {MIN_SENTENCE} and {MAX_SENTENCE} characters."), 422)
    values, feeds, problem = await draft_from(req, store, sentence)
    if problem:
        return page(render_topic_form(topics, values, note=problem))
    note = "This is a draft from your sentence. Change anything, then add it."
    if not feeds:
        note += " No feeds turned up that fit, so it would read only Bluesky: add any you know, or check Suggested after the first editions."
    return page(render_topic_form(topics, values, note=note, found=feeds))


async def draft_from(req: Request, store: EditionStore, sentence: str) -> tuple[dict[str, str], list[dict], str]:
    """What to put in the topic form for a sentence, and the feeds that were found for it. If the model can't draft, just the sentence and a note for above the form."""
    started = time.monotonic()
    try:
        if not await take(store.db, store.account, "drafts"):
            return {"intention": sentence}, [], f"{UsedUp('drafts')} Your sentence is below, so you can fill in the rest yourself."
        llm = page_llm(req)
        values, leads = await draft_topic(sentence, llm)
    except NoAnswer as exc:
        print(f"topic draft failed: {exc}")
        values = {"intention": sentence}
        note = "The model couldn’t draft this one now. Your sentence is below, so you can fill in the rest yourself, or go back and try again."
        if str(exc) == OUT_OF_TOKENS:
            note = f"{OUT_OF_MODEL} Your sentence is below, so you can fill in the rest yourself."
        return values, [], note

    async def find() -> list[dict]:
        lists = {k: values[k].splitlines() for k in ("focus", "deprioritize")}
        draft = await store.with_profile(FeedSpec(id="draft", name=values["name"] or "Draft", intention=sentence, **lists))
        fetcher = WorkersFetcher(max_bytes=DRAFT_MAX_BYTES, timeout=SUGGEST_TIMEOUT_S)
        key = getattr(req.scope["env"], "TAVILY_API_KEY", None)  # without it, only the sites the model knows
        # Without the web searches once today's are used, so that some of the month's free ones are left for the owner.
        searches = leads["web_searches"] if key and await take(store.db, store.account, "searches", len(leads["web_searches"])) else []
        searched, found = await asyncio.gather(
            search_sites(searches, TavilySearchAdapter(fetcher, key or "")),
            communities(leads["communities"], fetcher),
        )
        social = [*hashtags(leads["hashtags"]), *found, *channels(searched, leads["channels"])]
        return await starting_feeds(draft, searched + leads["sites"], fetcher, llm, social)

    feeds = []
    try:
        feeds = await asyncio.wait_for(find(), DRAFT_SECONDS - (time.monotonic() - started))
    except Exception as exc:  # the draft is still good without feeds. Only the kind of error, since it may quote the sentence
        print(f"finding feeds for a draft failed: {type(exc).__name__}")
    values["rss"] = "\n".join(f["feed_url"] for f in feeds)
    return values, feeds, ""


@app.post("/start", dependencies=[*CHANGES, ROOM])
async def start_from_sentence(req: Request):
    """Someone's answer to the one question becomes a topic at once, and its first edition is started. Only if something is missing does the form open."""
    store = reader_store(req)
    topics = await store.topics()
    sentence = " ".join((await read_form(req)).get("sentence", "").split())
    if not MIN_SENTENCE <= len(sentence) <= MAX_SENTENCE:
        return await show_start(req, sentence, f"Write between {MIN_SENTENCE} and {MAX_SENTENCE} characters.", 422)
    values, _, problem = await draft_from(req, store, sentence)
    if problem:
        return page(render_topic_form(topics, values, note=problem))
    values["name"] = values["name"] or excerpt(sentence, 40)
    return await add_from_form(req, store, values)


@app.post("/topics/new/file", dependencies=[*CHANGES, ROOM])
async def open_topic_file(req: Request):
    """Fill in the topic form from a file. The topic exists only once that form is sent."""
    topics, data = await reader_store(req).topics(), await read_upload(req)
    try:
        values, note = read_file(data)
        if len(urlencode(values)) > MAX_FORM_BYTES - 1000:  # line ends grow when sent, and there may be fixes to make
            raise ValueError("This file holds too much text for one topic.")
    except ValueError as exc:
        return page(render_new_topic(topics, problem=str(exc)), 422)
    return page(render_topic_form(topics, values, note=note))


def download(text: str, media_type: str, name: str) -> Response:
    return Response(text, media_type=media_type, headers={**HEADERS, "Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/topics/{topic_id}/topic.json", dependencies=[Depends(require_reader)])
async def topic_file(req: Request, topic_id: str):
    topics = await reader_store(req).topics()
    topic = find(topics, topic_id)
    return download(to_json(topic), "application/json", f"{file_id(topic)}.json") if topic else no_such_topic(topics)


@app.get("/topics/{topic_id}/feeds.opml", dependencies=[Depends(require_reader)])
async def topic_opml(req: Request, topic_id: str):
    topics = await reader_store(req).topics()
    topic = find(topics, topic_id)
    return download(to_opml(topic), "text/x-opml", f"{file_id(topic)}.opml") if topic else no_such_topic(topics)


@app.post("/topics", dependencies=[*CHANGES, ROOM])
async def create_topic(req: Request):
    return await add_from_form(req, reader_store(req), await read_form(req))


async def add_from_form(req: Request, store: EditionStore, form: dict[str, str]) -> Response:
    """Add a topic and start its first edition, or show the form with what to fix."""
    for _ in range(5):  # again only when a form sent at the same moment took the ID
        topics = await store.topics()
        topic, problems = read_topic(form, {"id": await store.new_topic_id(form.get("name", ""))}, {t.name for t in topics})
        if topic is None:
            return page(render_topic_form(topics, form, None, problems), 422)
        if await store.add_topic(topic):
            await try_build(req.scope["env"], store, topic.id)
            return go(f"/f/{topic.id}")
    raise HTTPException(status_code=409, detail="Too many topics are being added at once. Try again.")


@app.get("/topics/{topic_id}/edit", dependencies=[Depends(require_reader)])
async def edit_topic(req: Request, topic_id: str):
    store = reader_store(req)
    topics = await store.topics()
    topic = find(topics, topic_id)
    if topic is None:
        return no_such_topic(topics)
    return page(render_topic_form(topics, form_values(topic), topic, feed_url=await feed_url(req, store, topic_id)))


@app.post("/topics/{topic_id}", dependencies=CHANGES)
async def change_topic(req: Request, topic_id: str):
    store, form = reader_store(req), await read_form(req)
    topics = await store.topics()
    old = find(topics, topic_id)
    if old is None:
        return no_such_topic(topics)
    topic, problems = read_topic(form, old.model_dump(), {t.name for t in topics if t.id != topic_id})
    stale = form.get("was", version_of(old)) != version_of(old)
    if topic and not stale and await store.update_topic(topic, old):
        return go("/topics")
    if topic and not stale:  # changed just now
        topics = await store.topics()
        old = find(topics, topic_id)
        if old is None:
            return no_such_topic(topics)
    if topic or stale:  # saving would silently undo the other edit
        problems = [*problems, "This topic was changed after you opened the page, maybe by an agent. What you typed is below. Save again to use it instead, or open the page again to see the other change."]
        return page(render_topic_form(topics, form, old, problems, feed_url=await feed_url(req, store, topic_id)), 409)
    return page(render_topic_form(topics, form, old, problems, feed_url=await feed_url(req, store, topic_id)), 422)


# --- A topic's editions as RSS ----------------------------------------------------------


async def feed_url(req: Request, store: EditionStore, topic_id: str) -> str | None:
    token = await store.feed_token(topic_id)
    return f"https://{site_host(req)}/feeds/{token}" if token else None


@app.post("/topics/{topic_id}/feed/{change}", dependencies=CHANGES)
async def switch_feed(req: Request, topic_id: str, change: str):
    if change not in ("on", "off"):
        raise HTTPException(status_code=404)
    store = reader_store(req)
    topics = await store.topics()
    if find(topics, topic_id) is None:
        return no_such_topic(topics)
    await store.set_feed_token(topic_id, secrets.token_hex(16) if change == "on" else None)
    return go(f"/topics/{topic_id}/edit#feed-url")


@app.get("/feeds/{token}")
async def edition_feed(req: Request, token: str):
    """A page without a sign-in: feed readers can't do one, so the address itself is the secret.

    Cloudflare Access still guards it until /feeds/* is made public there.
    """
    known = re.fullmatch(r"[0-9a-f]{32}", token, re.ASCII)  # don't bother the database with guesses
    found = await deployment(req).of_token(token) if known else None
    if found is None:
        raise HTTPException(status_code=404)
    account, topic_id = found
    store = EditionStore(D1Database(req.scope["env"].DB), account)
    topic = find(await store.topics(), topic_id)
    if topic is None:  # removed just now
        raise HTTPException(status_code=404)
    text = to_rss(topic, await store.latest_items(topic.id, EDITIONS), f"https://{site_host(req)}/f/{topic.id}")
    return Response(text, media_type="application/rss+xml", headers={**HEADERS, "X-Robots-Tag": "noindex"})


# --- The public board --------------------------------------------------------------------


def has_board(env) -> bool:
    """Only with people who have accounts, and with someone to write to about what strangers posted."""
    return bool(getattr(env, "LOGIN", None)) and bool(contact_of(env))


def require_board(req: Request):
    if not has_board(req.scope["env"]):
        raise HTTPException(status_code=404)


async def maybe_reader(req: Request) -> str | None:
    """The account of whoever is signed in, or None. Some pages can be read without one, also while the login is down."""
    try:
        await require_reader(req)
    except (SignInFirst, LoginDown):
        return None
    return req.scope["account"]


async def own_topics(req: Request) -> list[FeedSpec] | None:
    """The menu of a page that also people without a sign-in can read. None for them."""
    return await reader_store(req).topics() if "account" in req.scope else None


BOARD = Depends(require_board)
ON_BOARD = [BOARD, Depends(require_reader)]
BOARD_CHANGES = [BOARD, *CHANGES]
BOARD_OWNER = [BOARD, Depends(require_owner)]
NO_CHECK = "It couldn’t be checked now, so nothing was posted. Try again in a few minutes."


@app.get("/board", dependencies=[BOARD])
async def show_board(req: Request, q: str = Query("", max_length=100), by: str = Query("", max_length=MAX_NAME), sort: str = "", page_nr: int = Query(1, alias="page", ge=1, le=1000)):
    account, board, category = await maybe_reader(req), board_of(req), req.query_params.get("in", "")
    category = category if category in NAMES else ""
    posts, more = await board.browse(category, q, by, sort == "new", page_nr)
    waiting = await board.count_to_review() if account == OWNER else 0
    return page(render_board(await own_topics(req), posts, await board.categories(), more, category=category, words=" ".join(q.split()), by=posts[0].by if by and posts else by, newest=sort == "new", page=page_nr, to_review=waiting, starters=account == OWNER))


@app.get("/board/mine", dependencies=ON_BOARD)
async def my_board(req: Request):
    store, board = reader_store(req), board_of(req)
    return page(render_mine(await store.topics(), await board.posts_of(store.account), await board.subscriptions(store.account), await subscription_limit(store.db, store.account)))


@app.get("/board/name", dependencies=ON_BOARD)
async def my_name(req: Request):
    return page(render_name(await reader_store(req).topics(), (await board_of(req).name_of(req.scope["account"]))[0]))


@app.post("/board/name", dependencies=BOARD_CHANGES)
async def change_name(req: Request):
    store, board = reader_store(req), board_of(req)
    name, problem = read_name((await read_form(req)).get("name", ""))
    now, blocked = await board.name_of(store.account)
    if blocked:
        problem = "You can’t post to the board any more."
    if not problem and not await board.free(store.account, name):
        problem = "Someone else has that name, or one that looks the same. Pick another."
    if not problem and name != now:
        try:
            if not await take(store.db, store.account, "board checks"):
                raise UsedUp("board checks")
            if not await check_name(name, page_llm(req)):
                problem = "That name can’t be used here. Pick another."
        except UsedUp as exc:
            problem = str(exc)
        except NoAnswer as exc:
            print(f"checking a name failed: {exc}")
            problem = "The name couldn’t be checked now. Try again in a few minutes."
        if not problem and not await board.set_name(store.account, name):
            problem = "Someone else just took that name. Pick another."
    return page(render_name(await store.topics(), name, problem), 422) if problem else go("/board/mine")


@app.get("/board/review", dependencies=BOARD_OWNER)
async def review_board(req: Request):
    board = board_of(req)
    return page(render_review(await reader_store(req).topics(), await board.to_review(), await board.refused()))


@app.get("/board/review/{post_id}", dependencies=BOARD_OWNER)
async def review_edition(req: Request, post_id: str):
    board, topics = board_of(req), await reader_store(req).topics()
    post = await board.to_decide(post_id)
    if post is None or post.topic is None or post.state == "down":
        return page(render_not_posted(topics), 404)
    return page(render_review_edition(topics, post, await board.edition(post)))


@app.post("/board/review/{change}", dependencies=[BOARD, Depends(require_own_form), Depends(require_owner)])
async def decide_on_post(req: Request, change: str):
    board, form = board_of(req), await read_form(req)
    if change == "approve":
        if not await board.approve(form.get("post", ""), form.get("seen", "")):
            return page(render_message(await reader_store(req).topics(), "It changed meanwhile", "The topic was edited or taken down after you opened the page. Open the review again to see how it is now."), 409)
    elif change in ("refuse", "block"):
        await board.refuse(form.get("post", ""), block=change == "block")
    else:
        raise HTTPException(status_code=404)
    return go("/board/review")


@app.get("/board/starters", dependencies=BOARD_OWNER)
async def starter_topics(req: Request):
    """Where the owner looks over the app's own topics, and puts them on the board."""
    return page(render_starters(await reader_store(req).topics(), STARTERS, await states(D1Database(req.scope["env"].DB))))


@app.post("/board/starters/{change}", dependencies=[BOARD, Depends(require_own_form), Depends(require_owner)])
async def change_starters(req: Request, change: str):
    """Put one of them on the board or take it off, or with no topic named, put up all that aren't there as they are now."""
    db, form = D1Database(req.scope["env"].DB), await read_form(req)
    chosen = [s for s in STARTERS if form.get("topic", s.topic.id) == s.topic.id]
    if change == "off" and "topic" in form:
        for starter in chosen:
            await take_down(db, starter)
    elif change == "on":
        house = EditionStore(db, HOUSE)
        for starter in chosen:
            if await put_up(db, starter) and await house.edition(starter.topic.id) is None:
                await try_build(req.scope["env"], house, starter.topic.id)
    else:
        raise HTTPException(status_code=404)
    return go("/board/starters")


@app.get("/board/{post_id}", dependencies=[BOARD])
async def posted_topic(req: Request, post_id: str):
    return await show_posted(req, post_id)


async def show_posted(req: Request, post_id: str, day: str | None = None) -> Response:
    account, board = await maybe_reader(req), board_of(req)
    topics, post = await own_topics(req), await board.post(post_id)
    if post is None:
        return page(render_not_posted(topics), 404)
    edition = await board.edition(post, day, account or "")
    if day and edition is None:
        return page(render_not_posted(topics, "That edition isn’t on the board. Only the last few are."), 404)
    follows = account is not None and await board.follows(account, post_id)
    return page(render_posted(topics, post, edition, follows=follows, mine=post.account == account, owner=account == OWNER))


@app.get("/board/{post_id}/report", dependencies=ON_BOARD)
async def report_form(req: Request, post_id: str):
    topics, post = await reader_store(req).topics(), await board_of(req).post(post_id)
    return page(render_report(topics, post)) if post else page(render_not_posted(topics), 404)


@app.post("/board/{post_id}/report", dependencies=BOARD_CHANGES)
async def report_topic(req: Request, post_id: str):
    topics, post = await reader_store(req).topics(), await board_of(req).post(post_id)
    if post is None:
        return page(render_not_posted(topics), 404)
    reason = " ".join((await read_form(req)).get("reason", "").split())[:MAX_REASON]
    if not reason:
        return page(render_report(topics, post, "Say in a few words what’s wrong with it."), 422)
    await board_of(req).report(req.scope["account"], post_id, reason)
    return page(render_report(topics, post, sent=True))


@app.get("/board/{post_id}/copy", dependencies=[*ON_BOARD, ROOM])
async def copy_topic(req: Request, post_id: str):
    """The topic form, filled in. Nothing is saved until that is sent, and the copy has no tie to the original."""
    topics, topic = await reader_store(req).topics(), await board_of(req).to_copy(req.scope["account"], post_id)
    if topic is None:
        return page(render_not_posted(topics), 404)
    return page(render_topic_form(topics, form_values(topic), note="This is your own copy. Change anything, then add it. Its posts will be ranked for you, and changes to the original don’t reach it."))


@app.get("/board/{post_id}/{day}", dependencies=[BOARD])
async def posted_edition(req: Request, post_id: str, day: date):
    return await show_posted(req, post_id, day.isoformat())


@app.post("/board/{post_id}/subscribe", dependencies=BOARD_CHANGES)
async def subscribe_to_topic(req: Request, post_id: str):
    store, board = reader_store(req), board_of(req)
    if not await board.subscribe(store.account, post_id):
        topics, limit = await store.topics(), await subscription_limit(store.db, store.account)
        if await board.post(post_id) is None:
            return page(render_not_posted(topics), 404)
        if limit is not None and len(await board.subscriptions(store.account)) >= limit:
            await offer_plan(store)
            return page(render_no_room(topics, limit), 409)
    back = (await read_form(req)).get("back", "")
    if re.fullmatch(r"/start|/f/[a-z0-9-]+", back, re.ASCII):  # where a few of them are offered at once
        return go(back)
    return go(f"/board/{post_id}") if re.fullmatch(r"[a-z0-9-]+", post_id, re.ASCII) else go("/board")


@app.post("/board/{post_id}/unsubscribe", dependencies=BOARD_CHANGES)
async def unsubscribe_from_topic(req: Request, post_id: str):
    await board_of(req).unsubscribe(req.scope["account"], post_id)
    return go("/board/mine")


@app.get("/topics/{topic_id}/post", dependencies=ON_BOARD)
async def post_form(req: Request, topic_id: str):
    return await show_post_form(req, topic_id)


async def show_post_form(req: Request, topic_id: str, problems: list[str] | None = None, name: str | None = None, status: int = 200) -> HTMLResponse:
    store, board = reader_store(req), board_of(req)
    topics = await store.topics()
    topic = find(topics, topic_id)
    if topic is None:
        return no_such_topic(topics)
    known, blocked = await board.name_of(store.account)
    return page(render_post(topics, topic, await board.of_topic(store.account, topic_id), known if name is None else name, blocked=blocked, has_edition=await store.edition(topic_id) is not None,
                            has_profile=bool((await store.profile()).text), private=maybe_private(topic), problems=problems), status)


@app.post("/topics/{topic_id}/post", dependencies=BOARD_CHANGES)
async def post_topic(req: Request, topic_id: str):
    """Check a topic, and put it on the board or have the owner of the reader look at it first."""
    store, board, form = reader_store(req), board_of(req), await read_form(req)
    topics = await store.topics()
    topic, edition = find(topics, topic_id), await store.edition(topic_id)
    if topic is None:
        return no_such_topic(topics)
    post, (known, blocked) = await board.of_topic(store.account, topic_id), await board.name_of(store.account)
    if blocked or maybe_private(topic) or edition is None or post and post.state != "down":  # the page says so
        return await show_post_form(req, topic_id, status=409)
    if form.get("was") != version_of(topic):
        return await show_post_form(req, topic_id, ["The topic was changed after you opened the page. Look at it again, then post it."], form.get("name"), 409)
    name, problem = read_name(form.get("name", ""))
    if not problem and not await board.free(store.account, name):
        problem = "Name: someone else has that one, or one that looks the same."
    if problem:
        return await show_post_form(req, topic_id, [problem], name, 422)
    try:
        if not await take(store.db, store.account, "board checks"):
            raise UsedUp("board checks")
        if known and name != known and not await check_name(name, page_llm(req)):  # it would also show on what they posted before
            return await show_post_form(req, topic_id, ["Name: that one can’t be used here."], name, 422)
        verdict = await check_topic(topic, name, edition["items"], page_llm(req))
    except UsedUp as exc:
        return await show_post_form(req, topic_id, [str(exc)], name, 429)
    except NoAnswer as exc:
        print(f"checking {topic_id} for the board failed: {exc}")
        return await show_post_form(req, topic_id, [OUT_OF_MODEL if str(exc) == OUT_OF_TOKENS else NO_CHECK], name, 503)
    if not await board.set_name(store.account, name):
        return await show_post_form(req, topic_id, ["Name: someone else just took that one."], name, 422)
    if await board.put(store.account, topic, verdict.clear, verdict.category, verdict.why) is None:
        return await show_post_form(req, topic_id, ["The topic was changed while it was being checked. Try again."], name, 409)
    return go(f"/topics/{topic_id}/post")


@app.post("/topics/{topic_id}/post/off", dependencies=BOARD_CHANGES)
async def take_topic_down(req: Request, topic_id: str):
    await board_of(req).take_down(req.scope["account"], topic_id, copies=(await read_form(req)).get("copies") == "yes")
    return go("/board/mine")


# --- Changing a topic by saying what's wrong with it ------------------------------------


@app.get("/topics/{topic_id}/changes", dependencies=[Depends(require_reader)])
async def topic_changes(req: Request, topic_id: str):
    return await show_changes(req, topic_id)


async def show_changes(req: Request, topic_id: str, note: str | None = None, status: int = 200, **typed: str) -> HTMLResponse:
    store = reader_store(req)
    topics = await store.topics()
    topic = find(topics, topic_id)
    return page(render_changes(topics, topic, await store.changes(topic_id), note, **typed), status, DECIDE_HEADERS) if topic else no_such_topic(topics)


@app.post("/topics/{topic_id}/feedback", dependencies=CHANGES)
async def give_feedback(req: Request, topic_id: str):
    """Have the model turn a comment into changes for the reader to decide on. Changes nothing by itself."""
    store, form = reader_store(req), await read_form(req)
    topics = await store.topics()
    topic = find(topics, topic_id)
    if topic is None:
        return no_such_topic(topics)
    comment = " ".join(form.get("comment", "").split())
    edition = await store.edition(topic_id, form["day"]) if form.get("day") else None
    typed = {"comment": comment, "day": edition["edition_date"] if edition else ""}
    if not MIN_COMMENT <= len(comment) <= MAX_COMMENT:
        return await show_changes(req, topic_id, f"Write between {MIN_COMMENT} and {MAX_COMMENT} characters.", 422, **typed)
    try:
        changes = await propose_changes(topic, comment, edition["items"] if edition else [], page_llm(req))
    except NoAnswer as exc:
        print(f"feedback on {topic_id} failed: {exc}")
        note = OUT_OF_MODEL if str(exc) == OUT_OF_TOKENS else "The model couldn’t answer now."
        return await show_changes(req, topic_id, f"{note} Your words are still below, so you can try again.", **typed)
    if not changes:
        return await show_changes(req, topic_id, "No change to suggest. The topic may already say this, or it may need something else: to stop a site, take it out of Feeds under Edit.", **typed)
    await store.propose(topic_id, comment, changes)
    return go(f"/topics/{topic_id}/changes")


async def change_decided(req: Request, topic_id: str, change_id: str, state: str) -> Response:
    """Answers with what was saved, which another tab may have done with other words."""
    if not req.headers.get("x-in-place"):
        return go(f"/topics/{topic_id}/changes")
    saved = await reader_store(req).change(topic_id, change_id, state)
    shown = {"new-text": saved["new"], "day": _day(saved["decided_at"])} if saved else {}
    return decided(req, f"/topics/{topic_id}/changes", saved is not None, **shown)


@app.post("/topics/{topic_id}/changes/{change_id}/accept", dependencies=CHANGES)
async def accept_change(req: Request, topic_id: str, change_id: str):
    store = reader_store(req)
    if problems := " ".join(await store.accept_change(topic_id, change_id, (await read_form(req)).get("new", ""))):
        return refused(req, problems) or await show_changes(req, topic_id, problems, 409)
    return await change_decided(req, topic_id, change_id, "accepted")


@app.post("/topics/{topic_id}/changes/{change_id}/dismiss", dependencies=CHANGES)
async def dismiss_change(req: Request, topic_id: str, change_id: str):
    await reader_store(req).dismiss_change(topic_id, change_id)
    return await change_decided(req, topic_id, change_id, "dismissed")


@app.post("/topics/{topic_id}/changes/{change_id}/undo", dependencies=CHANGES)
async def undo_change(req: Request, topic_id: str, change_id: str):
    problems = await reader_store(req).undo_change(topic_id, change_id)
    return await show_changes(req, topic_id, " ".join(problems), 409) if problems else go(f"/topics/{topic_id}/changes")


@app.post("/topics/{topic_id}/remove", dependencies=CHANGES)
async def remove_topic(req: Request, topic_id: str):
    store = reader_store(req)
    await store.set_topic_removed(topic_id, True)
    await forget_removed_topics(store.db, store.account)  # so that adding and removing topics can't fill the database
    return go("/topics")


@app.post("/topics/{topic_id}/restore", dependencies=[*CHANGES, ROOM])
async def restore_topic(req: Request, topic_id: str):
    store = reader_store(req)
    topics = await store.topics()
    topic = find(await store.topics(removed=True), topic_id)
    if topic and topic.name.casefold() in {t.name.casefold() for t in topics}:
        message = f"You already have a topic called “{topic.name}”. Rename that one first, then bring this one back."
        return page(render_message(topics, "Two topics can’t share a name", message), 409)
    await store.set_topic_removed(topic_id, False)
    if topic and find(topics := await store.topics(), topic_id) is None:  # another one may have taken the last place meanwhile
        limit = await topic_limit(store.db, store.account)
        if limit is not None and len(topics) >= limit:
            raise TopicsFull(topics, limit)
    return go("/topics")


async def start_build(env, store: EditionStore, topic_id: str) -> bool:
    """False if one is still running, since a second would pay twice. Raises UsedUp."""
    if topic_id in await store.paused():
        raise Paused
    run_id = f"{topic_id}-{uuid.uuid4().hex[:12]}"
    if not await store.claim_build(topic_id, run_id):
        return False
    try:
        if not await take(store.db, store.account, "builds"):
            raise UsedUp("builds")
        await env.EDITION_WORKFLOW.create(id=run_id, params=json.dumps({"feeds": [topic_id]}))
    except Exception:
        await store.forget_build(topic_id, run_id)
        raise
    return True


async def try_build(env, store: EditionStore, topic_id: str) -> None:
    """Start the first edition of a topic that was just added. If that fails, its page has a button for it, and the daily run comes anyway."""
    try:
        await start_build(env, store, topic_id)
    except UsedUp:
        pass
    except Exception as exc:
        print(f"starting the first edition of {topic_id} failed: {exc!r}")


@app.post("/topics/{topic_id}/build", dependencies=CHANGES)
async def build_now(req: Request, topic_id: str):
    """Start a topic's edition for today instead of waiting for the daily run."""
    store = reader_store(req)
    topics = await store.topics()
    if find(topics, topic_id) is None:
        return no_such_topic(topics)
    try:
        await start_build(req.scope["env"], store, topic_id)
    except UsedUp as exc:
        return page(render_message(topics, "Not started", str(exc)), 409 if isinstance(exc, Paused) else 429)
    return go(f"/f/{topic_id}")


@app.get("/profile", dependencies=[Depends(require_reader)])
async def edit_profile(req: Request):
    store = reader_store(req)
    return page(render_profile(await store.topics(), (await store.profile()).model_dump(), saved="saved" in req.query_params))


@app.post("/profile", dependencies=CHANGES)
async def change_profile(req: Request):
    store, form = reader_store(req), await read_form(req)
    profile, problems = read_profile(form)
    if profile is None:
        return page(render_profile(await store.topics(), form, problems), 422)
    await store.save_profile(profile)
    return go("/profile?saved")


@app.post("/profile/start", dependencies=CHANGES)
async def start_profile(req: Request):
    """The one question under someone's first edition. It never replaces a profile, which another tab or an agent may have written meanwhile."""
    store, form = reader_store(req), await read_form(req)
    topics, now = await store.topics(), await store.profile()
    profile, problems = read_profile({"knows": form.get("knows", "")})
    if now.text:
        return page(render_profile(topics, {**now.model_dump(), "knows": "\n".join(x for x in (now.knows, form.get("knows", "").strip()) if x)}, ["You already have a profile. What you just wrote is added below: check it, then save."]), 409)
    if profile is None:
        return page(render_profile(topics, {"knows": form.get("knows", "")}, problems), 422)
    await store.save_profile(profile)
    return go("/profile?saved")


# --- Agents -----------------------------------------------------------------------------


async def require_agent(req: Request):
    """With a login, only an agent whose token shows who said yes to it, never a browser's cookie. Else as for the pages."""
    login = login_of(req)
    if login is None:
        return await require_reader(req)
    person = await login.agent()
    if isinstance(person, Answer):
        sign_in_there = person.header("www-authenticate")
        raise HTTPException(status_code=person.status, detail="Sign in first", headers={"WWW-Authenticate": sign_in_there} if sign_in_there else None)
    if not person.verified:
        raise HTTPException(status_code=403, detail="Confirm your email address first")
    await let_in(req, person)


@app.post("/mcp", dependencies=[Depends(require_agent)])
async def agents(req: Request):
    """For agents, over MCP. Without a login of our own, they sign in through Access.

    A browser would send the Access cookie along with another site's request. It can't send JSON
    without asking first, which Access refuses, and it says which site is asking.
    """
    if req.headers.get("origin", own_origin(req)) != own_origin(req):
        raise HTTPException(status_code=403, detail="This request came from another site")
    if req.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Send JSON")
    status, body = await answer(await read_body(req, MAX_FORM_BYTES), req.headers, Reader(reader_store(req), partial(start_build, req.scope["env"]), f"{req.url.scheme}://{site_host(req)}"))
    headers = {"Cache-Control": HEADERS["Cache-Control"], "X-Content-Type-Options": "nosniff"}
    if body is None:
        return Response(status_code=status, headers=headers)
    return Response(json.dumps(body), status, headers, "application/json")  # as ASCII, so half a character in a request can't break it


@app.get(YOUR_AI, dependencies=[Depends(the_login)])
async def your_ai(req: Request):
    """How to connect an agent. Open to everyone, so that people can find out before they have an account."""
    await maybe_reader(req)
    return page(render_your_ai(await own_topics(req), own_origin(req)), headers=COPY_HEADERS)


@app.get("/agents", dependencies=[Depends(require_reader)])
async def agent_changes(req: Request, skip: int = Query(0, ge=0, le=100_000)):
    return await show_agent_changes(req, skip)


async def show_agent_changes(req: Request, skip: int = 0, problem: str | None = None, status: int = 200) -> HTMLResponse:
    store = reader_store(req)
    changes = await AgentLog(store.db, store.account).latest(AGENT_CHANGES + 1, skip)
    older = skip + AGENT_CHANGES if len(changes) > AGENT_CHANGES else None
    return page(render_agent_changes(await store.topics(), changes[:AGENT_CHANGES], problem, older), status)


@app.post("/agents/{change_id}/undo", dependencies=CHANGES)
async def undo_agent_change(req: Request, change_id: str):
    try:
        store = reader_store(req)
        await AgentLog(store.db, store.account).undo(change_id)
    except CantChange as exc:
        return await show_agent_changes(req, problem=str(exc), status=409)
    return go("/agents")


# --- Workflow -----------------------------------------------------------------

RETRY_FETCH = {"retries": {"limit": 2, "delay": "10 seconds", "backoff": "exponential"}}
ACCOUNTS_PER_STEP = 100
ACCOUNTS_PER_MINUTE = 20  # that start their daily run
RETRY_RANK = {"retries": {"limit": 3, "delay": "30 seconds", "backoff": "exponential"}}


def event_day(ts) -> str:
    """UTC date the run was started. Taken from the event, so a replayed or
    delayed run still builds the day it was meant for."""
    return (ts.toISOString() if hasattr(ts, "toISOString") else ts.isoformat() if hasattr(ts, "isoformat") else str(ts))[:10]


async def start_account(workflow, day: str, account: str, wait: int) -> None:
    """One run a day for each account, so that nobody's topics hold up anyone else's. Starting it twice is fine."""
    try:
        await workflow.create(id=f"daily-{day}-{account}", params=json.dumps({"account": account, "day": day, "wait": wait}))
    except Exception as exc:
        if "instance.already_exists" not in str(exc):
            raise


class EditionWorkflow(WorkflowEntrypoint):
    """Builds one edition per feed: gather -> shortlist -> rank in batches -> publish.

    Each stage is its own step, with its own retries and saved
    result. Step functions take no parameters because Python Workflows inject
    earlier results by parameter name; the factories below bind values instead.

    Steps that rank or use scores read the profile themselves. A step's result
    is kept with the Workflow run, so returning the profile from one would leave
    a copy behind after the reader clears it. If it is edited during a build, the
    posts ranked before the edit are left for the next edition.
    """

    async def run(self, event, step):
        use_setting(getattr(self.env, "LIMITS", None))
        payload = event["payload"]
        params = EditionRequest.model_validate(json.loads(payload) if isinstance(payload, str) else payload or {})
        day = params.day or event_day(event["timestamp"])
        db = D1Database(self.env.DB)
        everyone = Deployment(db)

        if params.wait:
            await step.sleep("wait for a turn", f"{params.wait} minutes")
        if daily := params.feeds is None and params.account is None:
            await self.clear_up(step, everyone, db)  # first, so that nothing is built for an account that was deleted
            await self.start_others(step, everyone, day)

        @step.do("list topics")
        async def list_topics():
            wanted = OWNER if daily else params.account
            return [[account, topic_id] for account, topic_id in await everyone.topics(wanted) if params.feeds is None or topic_id in params.feeds]

        def load_step(store: EditionStore, topic_id: str):
            """A step, so a resumed run doesn't pick up edits halfway. One per topic, since a step's result can't be over 1 MiB."""
            @step.do(f"{topic_id}: load")
            async def load():
                topic = await store.topic(topic_id)
                return topic and topic.model_dump(mode="json")

            return load

        results, topics = [], []
        for account, topic_id in await list_topics():
            store = EditionStore(db, account)
            try:
                if topic := await load_step(store, topic_id)():  # else removed just now
                    topics.append((store, FeedSpec.model_validate(topic)))
            except Exception as exc:  # one that can't be read must not stop the others
                print(f"loading {topic_id} failed: {exc!r}")
                results.append({"feed": topic_id, "state": "failed", "error": repr(exc)[:300]})
        for store, feed in topics:
            try:
                results.append(await self.build(step, store, feed, day, event["instanceId"]))
            except Exception as exc:  # one feed failing must not stop the others
                print(f"edition for {feed.id} failed: {exc!r}")
                results.append({"feed": feed.id, "state": "failed", "error": repr(exc)[:300]})
                try:
                    await self.record_failure(step, store, feed, day, event["instanceId"], results[-1]["error"])
                except Exception as exc:
                    print(f"could not record that: {exc!r}")
        for store, feed in topics:  # after every edition, so suggestions never use up tokens an edition needs
            try:
                await self.suggest(step, store, feed, day, event["instanceId"])
            except Exception as exc:  # the links are still there for the next run
                print(f"suggestions for {feed.id} failed: {exc!r}")
        for store, feed in topics:
            try:
                await self.meet(step, store, feed, day, event["instanceId"])
            except Exception as exc:
                print(f"people for {feed.id} failed: {exc!r}")
        return results

    async def start_others(self, step, everyone: Deployment, day: str) -> None:
        """Start the daily run of every account but the owner's."""

        @step.do("list accounts")
        async def list_accounts():
            return [a for a in dict.fromkeys(account for account, _ in await everyone.topics()) if a != OWNER]

        def start_step(first: int, accounts: list[str]):
            @step.do(f"start accounts from {first}", config=RETRY_FETCH)
            async def start():
                failed = []
                for n, account in enumerate(accounts, first):
                    try:
                        await start_account(self.env.EDITION_WORKFLOW, day, account, n // ACCOUNTS_PER_MINUTE)
                    except Exception as exc:  # one account must not cost the others their day
                        failed.append(repr(exc)[:300])
                if failed:
                    raise RuntimeError(f"{len(failed)} accounts not started: {failed[0]}")  # so all are tried again. Those that started stay as they are

            return start

        try:
            accounts = await list_accounts()
        except Exception as exc:
            return print(f"listing the accounts failed: {exc!r}")
        for n in range(0, len(accounts), ACCOUNTS_PER_STEP):
            try:
                await start_step(n, accounts[n : n + ACCOUNTS_PER_STEP])()
            except Exception as exc:
                print(f"starting accounts from {n} failed: {exc!r}")

    async def clear_up(self, step, everyone: Deployment, db) -> None:
        """Once a day, for all accounts. None of it may cost the day's editions, so what fails waits for tomorrow."""

        async def check():
            return await check_removed(everyone, WorkersFetcher(), self.setting)

        async def recheck():
            return await recheck_people(everyone, self.bluesky())

        async def look_again():
            if binding := getattr(self.env, "LOGIN", None):
                await forget_deleted_accounts(db, Login(binding, "https://login", {}).gone)

        async def tidy_login():
            if binding := getattr(self.env, "LOGIN", None):
                await Login(binding, "https://login", {}).tidy()

        async def check_subscriptions():
            binding, stripe = getattr(self.env, "LOGIN", None), billing.connect(WorkersFetcher(timeout=SUGGEST_TIMEOUT_S), self.setting)
            if binding and stripe:
                await billing.recheck(db, stripe, Login(binding, "https://login", {}).gone)

        jobs = [
            ("check subscriptions", check_subscriptions), ("delete what is left of accounts", look_again),
            ("check for removed posts", check), ("recheck people", recheck),
            ("clear old changes by agents", partial(clear_old, db)), ("clear old use", partial(clear_old_usage, db)),
            ("delete removed topics", partial(forget_removed_topics, db)), ("delete leftovers", partial(forget_leftovers, db)),
            ("delete old posts", partial(forget_old_posts, db)), ("clear up the login", tidy_login),
        ]

        def job_step(name: str, job):
            @step.do(name, config=RETRY_FETCH)
            async def run_job():
                return await job()

            return run_job

        for name, job in jobs:
            try:
                await job_step(name, job)()
            except Exception as exc:
                print(f"{name} failed: {exc!r}")

    async def suggest(self, step, store: EditionStore, feed: FeedSpec, day: str, run_id: str) -> None:
        """Look for feeds behind the links in the topic's good posts, for the reader to review."""

        @step.do(f"{feed.id}: look for new feeds", config=RETRY_FETCH)
        async def look():
            return await find_feeds(store, await store.with_profile(feed), WorkersFetcher(timeout=SUGGEST_TIMEOUT_S)) if self.llm(store) else []

        found = await look()
        if not found:
            return

        @step.do(f"{feed.id}: judge new feeds", config=RETRY_RANK)
        async def judge():
            return await judge_feeds(store, await store.with_profile(feed), found, self.llm(store))

        out = await judge()

        @step.do(f"{feed.id}: record suggestions")
        async def record():  # its own feed_id, so spending adds up without posing as the topic's last run
            await store.save_run(run_key(run_id, f"{feed.id}:suggestions"), f"{feed.id}:suggestions", day, "suggestions", out["usage"],
                                 {"feeds_found": len(found), "suggested": out["suggested"], "problem": out["note"]})

        await record()

    async def meet(self, step, store: EditionStore, feed: FeedSpec, day: str, run_id: str) -> None:
        """Look for people behind the topic's good posts, for the reader to review. Nobody is contacted."""

        @step.do(f"{feed.id}: look for people", config=RETRY_FETCH)
        async def look():
            return await find_people(store, await store.with_profile(feed), self.bluesky()) if self.llm(store) else []

        found = await look()
        if not found:
            return

        @step.do(f"{feed.id}: judge people", config=RETRY_RANK)
        async def judge():
            return await judge_people(store, await store.with_profile(feed), found, self.llm(store), self.bluesky())

        out = await judge()

        @step.do(f"{feed.id}: record people")
        async def record():
            await store.save_run(run_key(run_id, f"{feed.id}:people"), f"{feed.id}:people", day, "people", out["usage"],
                                 {"people_found": len(found), "suggested": out["suggested"], "problem": out["note"]})

        await record()

    async def record_failure(self, step, store: EditionStore, feed: FeedSpec, day: str, run_id: str, error: str) -> None:
        """So the site says the build stopped, instead of that it's still going."""

        @step.do(f"{feed.id}: record failure")
        async def record():
            await store.save_run(run_key(run_id, feed.id), feed.id, day, "failed", {}, {"error": error})

        await record()

    def bluesky(self) -> BlueskyAdapter:
        """For people, who are only looked up there. Posts come through ``sources.py``."""
        return connect(WorkersFetcher(), self.setting)

    def setting(self, name: str) -> str | None:
        return getattr(self.env, name, None)

    def llm(self, store: EditionStore) -> Llm | None:
        return open_llm(self.env, store.account)

    async def build(self, step, store: EditionStore, feed: FeedSpec, day: str, run_id: str) -> dict:
        @step.do(f"{feed.id}: already published?")
        async def published():
            return await store.has_edition(feed.id, day)

        if has_board(self.env):
            @step.do(f"{feed.id}: check for the board")
            async def recheck():  # before the edition, so that the board never shows one made from wishes that nobody checked
                await Board(store.db).recheck(store.account, feed, self.llm(store))

            await recheck()

        if await published():
            return {"feed": feed.id, "state": "already_published"}

        def gather_step(n: int, source_type: str, sources: list[str]):
            @step.do(f"{feed.id}: fetch {source_type} {n}", config=RETRY_FETCH)
            async def fetch_sources():
                got = await gather(store, feed, source_type, sources, WorkersFetcher(), self.setting)
                return {"sources": got.sources, "errors": got.errors}

            return fetch_sources

        sources, errors, problems = [], [], []
        for n, (source_type, group) in enumerate(source_groups(feed)):
            try:
                got = await gather_step(n, source_type, group)()
            except Exception as exc:
                errors += [f"{s}: {exc!r}"[:300] for s in group]
                continue
            sources += got["sources"]
            errors += got["errors"]

        @step.do(f"{feed.id}: shortlist")
        async def pick_candidates():
            return await shortlist(store, await store.with_profile(feed), sources)

        ids = await pick_candidates()
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}

        def rank_step(n: int, batch: list[str]):
            @step.do(f"{feed.id}: rank batch {n}", config=RETRY_RANK)
            async def rank():
                llm = self.llm(store)
                if llm is None:
                    return {"ranked": 0, "usage": {}, "note": "no OpenRouter key"}
                return await rank_batch(store, await store.with_profile(feed), batch, llm)

            return rank

        for n in range(0, len(ids), BATCH_SIZE):
            try:
                out = await rank_step(n // BATCH_SIZE, ids[n : n + BATCH_SIZE])()
            except Exception as exc:  # retries used up: the posts stay unranked for tomorrow
                problems.append(f"batch {n // BATCH_SIZE} failed: {exc!r}"[:300])
                continue
            if out["note"]:
                problems.append(f"batch {n // BATCH_SIZE}: {out['note']}")
            for k in usage:
                usage[k] += out["usage"].get(k) or 0

        notes = {"sources_ok": len(sources), "source_errors": errors, "ranking_problems": problems, "candidates": len(ids)}

        @step.do(f"{feed.id}: publish")
        async def publish():
            return await publish_edition(store, await store.with_profile(feed), day, run_id, ids, usage, notes)

        return await publish()


async def app_with_access(scope, receive, send, *, aud=None):
    if scope["type"] == "http":
        scope["access_aud"] = aud
        HAS_LOGIN.set(bool(getattr(scope["env"], "LOGIN", None)))
        HAS_PLAN.set(sells(scope["env"]))
        HAS_POLICY.set(bool(contact_of(scope["env"])))
        HAS_BOARD.set(has_board(scope["env"]))
        FOLLOWED.set([])
        if there := moved_to(Request(scope)):
            return await RedirectResponse(there, 302, {"Cache-Control": "no-store"})(scope, receive, send)

    async def send_with_cookies(message):
        """Whatever the answer is, the cookies that the login set or renewed go with it."""
        if message["type"] == "http.response.start" and "login" in scope:
            message = {**message, "headers": [*message["headers"], *((b"set-cookie", c.encode()) for c in scope["login"].cookies)]}
        await send(message)

    if scope["type"] == "http" and scope["method"] == "POST" and at_old_address(Request(scope)):
        return await answer_at_old_address(Request(scope), receive, send_with_cookies)
    await app(scope, receive, send_with_cookies)


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        use_setting(getattr(self.env, "LIMITS", None))
        access = getattr(self.ctx, "access", None)  # None unless Access signed this request in
        aud = getattr(access, "aud", None) if access else None
        return await asgi.fetch(partial(app_with_access, aud=aud), request, self.env)

    async def scheduled(self, controller, env, ctx):
        await self.env.EDITION_WORKFLOW.create(params=json.dumps(EditionRequest().model_dump()))
