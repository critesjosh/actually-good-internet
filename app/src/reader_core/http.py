"""A tiny injectable HTTP layer.

Locally we use httpx. In a Python Worker, ``workers.fetch`` (the JS fetch API)
is wrapped in the same protocol, so adapters never import either directly.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urljoin, urlsplit

USER_AGENT = "ActuallyGoodInternet/0.0.1 (+personal reader; contact via repo)"
DEFAULT_TIMEOUT_S = 15.0
MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
# Headers that carry credentials and must never follow a redirect to another origin.
SENSITIVE_HEADERS = {"authorization", "cookie", "proxy-authorization", "x-api-key", "x-subscription-token"}


class ResponseTooLarge(Exception):
    pass


class RequestNotSent(Exception):
    """The request provably never reached the server (e.g. DNS or connect
    failure), so nothing can have been billed. Anything else that goes wrong
    after dispatch is treated as "maybe processed"."""


class UnsafeRedirect(Exception):
    pass


@dataclass
class HttpResponse:
    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)
    # The URL the body actually came from, after any redirects.
    url: str | None = None

    def json(self):
        import json

        return json.loads(self.body)


class Fetcher(Protocol):
    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict | None = None,
        form: dict[str, str] | None = None,
        cut: bool = False,
    ) -> HttpResponse:
        """``json_body`` or ``form`` is what to send, if anything. ``cut`` returns the start of a body that is too large, instead of raising ResponseTooLarge."""
        ...


def origin(url: str) -> tuple[str, str, int | None]:
    p = urlsplit(url)
    port = p.port or {"http": 80, "https": 443}.get(p.scheme)
    return (p.scheme, (p.hostname or "").lower(), port)


def has_credentials(headers: dict[str, str] | None) -> bool:
    return any(k.lower() in SENSITIVE_HEADERS for k in (headers or {}))


def _is_public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved or addr.is_multicast or addr.is_unspecified)


async def resolves_to_public(host: str) -> bool:
    """Every address a hostname resolves to must be public (local runs only;
    a Worker can't reach private networks at all). There is still a small
    window between this lookup and httpx's own; acceptable for a personal spike."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return True  # let the request itself fail with a normal DNS error
    return all(_is_public_ip(info[4][0]) for info in infos)


class HttpxFetcher:
    """Local CPython fetcher. Not used inside Workers.

    Follows redirects by hand: every hop passes the public-URL and resolved-IP
    checks, and an authenticated request never follows a redirect to another
    origin (so API keys can't leak). Bodies are streamed with a size cap.
    """

    def __init__(self, timeout: float = DEFAULT_TIMEOUT_S, max_bytes: int = MAX_BODY_BYTES, transport=None, check_dns: bool = True):
        import httpx

        self._client = httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, headers={"User-Agent": USER_AGENT}, transport=transport
        )
        self.max_bytes = max_bytes
        self.check_dns = check_dns and transport is None  # mock transports have no real DNS

    async def _check(self, url: str):
        from .safety import check_public_url

        if problem := check_public_url(url):
            raise UnsafeRedirect(f"{url} refused: {problem}")
        host = urlsplit(url).hostname or ""
        if self.check_dns and not await resolves_to_public(host):
            raise UnsafeRedirect(f"{host} resolves to a non-public address")

    async def request(self, method, url, *, headers=None, json_body=None, form=None, cut=False) -> HttpResponse:
        await self._check(url)
        start_origin = origin(url)
        import httpx

        for hop in range(MAX_REDIRECTS + 1):
            try:
                stream_cm = self._client.stream(method, url, headers=headers, json=json_body, data=form)
                resp = await stream_cm.__aenter__()
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if hop == 0:
                    raise RequestNotSent(f"could not connect to {urlsplit(url).hostname}") from exc
                raise
            try:
                if resp.is_redirect and "location" in resp.headers:
                    nxt = urljoin(url, resp.headers["location"])
                    if origin(nxt) != start_origin and has_credentials(headers):
                        raise UnsafeRedirect(f"authenticated request redirected to another origin ({nxt}); refusing")
                    await self._check(nxt)
                    url = nxt
                    if resp.status_code in (301, 302, 303):
                        method, json_body, form = "GET", None, None
                    continue
                declared = resp.headers.get("content-length")
                if not cut and declared and declared.isdigit() and int(declared) > self.max_bytes:
                    raise ResponseTooLarge(f"{declared} bytes > {self.max_bytes}")
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > self.max_bytes:
                        if cut:
                            chunks.append(chunk[: self.max_bytes - size])
                            break
                        raise ResponseTooLarge(f"body exceeds {self.max_bytes} bytes")
                    chunks.append(chunk)
                return HttpResponse(
                    resp.status_code, b"".join(chunks), {k.lower(): v for k, v in resp.headers.items()}, url
                )
            finally:
                await stream_cm.__aexit__(None, None, None)
        raise UnsafeRedirect(f"more than {MAX_REDIRECTS} redirects")

    async def aclose(self):
        await self._client.aclose()
