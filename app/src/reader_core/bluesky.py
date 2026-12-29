"""Bluesky adapter over plain XRPC (HTTP + JSON).

We deliberately do not use the ``atproto`` SDK: it depends on ``libipld`` (a
Rust extension with no Pyodide/WebAssembly wheel), so it would not install in a
Cloudflare Python Worker. The read endpoints we need are simple JSON calls.

Search may require auth on the public AppView. When BLUESKY_HANDLE and
BLUESKY_APP_PASSWORD are set we create a session with the developer's own
account; otherwise we try the public host and report a clear error.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from urllib.parse import urlencode

from pydantic import ValidationError

from .http import Fetcher
from .models import (
    Item,
    Person,
    ProfileLink,
    ProfileLinkKind,
    RetrievalRequest,
    RetrievalResult,
    SourceError,
    Usage,
)
from .people import rank_links
from .source_type import SourceType, search_words

RATE_LIMIT_WAITS_S = (5, 15)  # search limits clear within seconds; then give up on that search

PUBLIC_APPVIEW = "https://public.api.bsky.app"
DEFAULT_PDS = "https://bsky.social"
KEPT_AS = "app.bsky.feed.searchPosts"  # source_url of every post, since several searches can find the same one


def profile_url(handle_or_did: str) -> str:
    return f"https://bsky.app/profile/{handle_or_did}"


def post_url(author_handle: str, at_uri: str) -> str:
    rkey = at_uri.rsplit("/", 1)[-1]
    return f"https://bsky.app/profile/{author_handle}/post/{rkey}"


def usable_handle(handle: str | None) -> str | None:
    return handle if handle and handle != "handle.invalid" else None


def actor_to_person(actor: dict) -> Person:
    handle = usable_handle(actor.get("handle"))
    # Profile URLs work with a DID, so fall back to it when the handle is missing or invalid.
    links = [ProfileLink(kind=ProfileLinkKind.BLUESKY, url=profile_url(handle or actor["did"]), evidence="Bluesky account")]
    # A custom-domain handle is verified by Bluesky, so the domain is the person's site.
    if handle and not handle.endswith(".bsky.social"):
        links.append(
            ProfileLink(kind=ProfileLinkKind.PERSONAL_SITE, url=f"https://{handle}", evidence="verified Bluesky domain handle")
        )
    return Person(
        provider="bluesky",
        external_id=actor["did"],
        display_name=actor.get("displayName") or handle,
        handle=handle,
        bio=actor.get("description"),
        links=rank_links(links),
    )


def showable(actor: dict) -> bool:
    """Not for accounts labelled as hidden, or as adult or graphic content."""
    labels = {str(l.get("val", "")) for l in actor.get("labels") or []}
    return not (labels & {"porn", "sexual", "nudity", "graphic-media"} or any(l.startswith("!") for l in labels))


def linked_page(post: dict) -> dict:
    """The link card on a post, if it has one: often the thing worth reading."""
    embed = (post.get("record") or {}).get("embed") or {}
    embed = embed.get("media") or embed  # recordWithMedia nests the card
    card = embed.get("external") or {}
    uri = card.get("uri") or ""
    if not uri.startswith(("http://", "https://")) or len(uri) > 2000:
        return {}
    return {"linked_url": uri, "linked_title": (card.get("title") or "").strip()[:300] or None}


def text_links(record: dict) -> list[str]:
    """Addresses that a post's text links to. Whoever wrote the record chose its shape, so nothing is assumed."""
    def listed(value, key: str) -> list:
        found = value.get(key) if isinstance(value, dict) else None
        return found if isinstance(found, list) else []

    out = []
    for facet in listed(record, "facets"):
        for feature in listed(facet, "features"):
            if isinstance(feature, dict) and isinstance(feature.get("uri"), str):
                out.append(feature["uri"])
    return out


def _when(created: str) -> datetime:
    t = datetime.fromisoformat(created.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def post_to_item(post: dict, discovery: str = "search") -> Item:
    author = actor_to_person(post["author"])
    record = post.get("record") or {}
    created = record.get("createdAt") or post.get("indexedAt")
    return Item(
        provider="bluesky",
        external_id=post["uri"],
        canonical_url=post_url(author.handle or author.external_id, post["uri"]),  # DID when handle invalid
        title=None,
        content=record.get("text"),
        published_at=_when(created) if created else None,
        author=author,
        **linked_page(post),
        links=text_links(record),
        source_url=KEPT_AS,
        discovery=discovery,  # type: ignore[arg-type]
    )


class BlueskyAdapter:
    provider = "bluesky"
    capabilities = {"search", "search_people", "get_author"}

    def __init__(self, fetcher: Fetcher, handle: str | None = None, app_password: str | None = None, pds: str = DEFAULT_PDS):
        self.fetcher = fetcher
        self.handle, self.app_password, self.pds = handle, app_password, pds
        self._access_jwt: str | None = None
        self._login_failed: int | None = None  # HTTP status of a rejected login

    async def _session(self) -> tuple[str | None, int]:
        """Return (token, requests made). Only the call that creates the session counts it."""
        if self._access_jwt or self._login_failed or not (self.handle and self.app_password):
            return self._access_jwt, 0
        resp = await self.fetcher.request(
            "POST",
            f"{self.pds}/xrpc/com.atproto.server.createSession",
            json_body={"identifier": self.handle, "password": self.app_password},
        )
        if resp.status == 200:
            self._access_jwt = resp.json()["accessJwt"]
        else:
            self._login_failed = resp.status  # don't retry a bad password on every call
        return self._access_jwt, 1

    async def login_status(self) -> int:
        """HTTP status of signing in with the handle and app password."""
        token, _ = await self._session()
        return 200 if token else self._login_failed or 401

    async def _get(self, nsid: str, params: dict | list[tuple[str, str]]) -> tuple[int, dict, int]:
        """Return (status, json, requests made by this operation)."""
        token, made = await self._session()
        # With a session, the PDS proxies app.bsky.* reads to the AppView.
        base = self.pds if token else PUBLIC_APPVIEW
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        for wait in (*RATE_LIMIT_WAITS_S, None):
            resp = await self.fetcher.request("GET", f"{base}/xrpc/{nsid}?{urlencode(params)}", headers=headers)
            made += 1
            if resp.status != 429 or wait is None:
                break
            await asyncio.sleep(wait)
        try:
            return resp.status, resp.json(), made
        except ValueError:
            return resp.status, {}, made

    def _error(self, status: int, data: dict, nsid: str, made: int) -> RetrievalResult | None:
        if status == 200:
            return None
        if self._login_failed:
            hint = f" (Bluesky login was rejected with HTTP {self._login_failed}; check the app password)"
        else:
            hint = "" if self._access_jwt else " (set BLUESKY_HANDLE and BLUESKY_APP_PASSWORD; search may need auth)"
        return RetrievalResult(
            errors=[SourceError(provider="bluesky", message=f"{nsid}: HTTP {status} {data.get('error', '')}{hint}", retryable=status >= 500 or status == 429)],
            usage=Usage(requests=made),
        )

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        """Search posts. ``sort=top`` favors substance over recency, matching 'timeless relevance'."""
        params: dict = {"q": request.query or "", "limit": min(request.max_results, 100), "sort": "top"}
        if request.since:
            params["since"] = request.since.isoformat()
        if request.language:
            params["lang"] = request.language
        if request.cursor:
            params["cursor"] = request.cursor
        status, data, made = await self._get("app.bsky.feed.searchPosts", params)
        if err := self._error(status, data, "searchPosts", made):
            return err
        items = []
        for p in data.get("posts", []):
            if (p.get("record") or {}).get("reply"):
                continue  # half a conversation: unreadable without its thread
            try:
                items.append(post_to_item(p))
            except (KeyError, ValueError, ValidationError):
                continue  # one malformed post must not drop the rest
        people = {i.author.external_id: i.author for i in items if i.author}
        return RetrievalResult(items=items, people=list(people.values()), next_cursor=data.get("cursor"), usage=Usage(requests=made))

    async def search_people(self, query: str, limit: int = 25) -> RetrievalResult:
        status, data, made = await self._get("app.bsky.actor.searchActors", {"q": query, "limit": limit})
        if err := self._error(status, data, "searchActors", made):
            return err
        return RetrievalResult(people=[actor_to_person(a) for a in data.get("actors", []) if showable(a)], usage=Usage(requests=made))

    async def profiles(self, actors: list[str]) -> RetrievalResult:
        """Full profiles by DID or handle, at most 25. Accounts that are gone are left out, and so are
        ones with a "!" label, such as those that ask not to be shown outside Bluesky."""
        status, data, made = await self._get("app.bsky.actor.getProfiles", [("actors", a) for a in actors[:25]])
        if err := self._error(status, data, "getProfiles", made):
            return err
        found = data.get("profiles") if isinstance(data, dict) else None
        if not isinstance(found, list) or not all(isinstance(a, dict) and str(a.get("did")).startswith("did:") for a in found):  # not an answer, so nobody counts as gone
            return RetrievalResult(errors=[SourceError(provider="bluesky", message="getProfiles: unreadable reply", retryable=True)], usage=Usage(requests=made))
        return RetrievalResult(people=[actor_to_person(a) for a in found if showable(a)], usage=Usage(requests=made))

    async def author_feed(self, actor: str, limit: int = 30) -> RetrievalResult:
        status, data, made = await self._get("app.bsky.feed.getAuthorFeed", {"actor": actor, "limit": limit, "filter": "posts_no_replies"})
        if err := self._error(status, data, "getAuthorFeed", made):
            return err
        items = []
        for f in data.get("feed", []):
            if f.get("reason") and "repost" in str(f["reason"].get("$type", "")).lower():
                continue  # someone else's words
            try:
                items.append(post_to_item(f["post"], discovery="subscription"))
            except (KeyError, ValueError, ValidationError):
                continue
        return RetrievalResult(items=items, usage=Usage(requests=made))

    async def missing(self, uris: list[str]) -> tuple[list[str], list[str]]:
        """(posts Bluesky answered for, those of them that are gone).

        getPosts leaves out posts that were deleted or whose account is. A failed
        request answers for nothing, so an outage never hides posts.
        """
        checked: list[str] = []
        gone: list[str] = []
        for n in range(0, len(uris), 25):  # API limit per call
            chunk = uris[n : n + 25]
            status, data, _ = await self._get("app.bsky.feed.getPosts", [("uris", u) for u in chunk])
            if status != 200 or "posts" not in data:
                break
            found = {p.get("uri") for p in data["posts"]}
            checked += chunk
            gone += [u for u in chunk if u not in found]
        return checked, gone


def connect(fetcher: Fetcher, settings) -> BlueskyAdapter:
    return BlueskyAdapter(fetcher, settings("BLUESKY_HANDLE"), settings("BLUESKY_APP_PASSWORD"))


BLUESKY = SourceType(
    name="bluesky", connect=connect,
    field="bluesky_queries", label="Bluesky searches", hint="Words to search Bluesky for, one search per line.", rows=4, limit=8, clean=search_words,
    kept_as=lambda searches: [KEPT_AS] if searches else [],
    searches=True, per_step=None, network="Bluesky", finds_removed=True,
)
