"""Fetcher for the Workers runtime, kept apart from entry.py so it can be
tested against controlled responses (tests/test_workers_fetch.py)."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import urlencode

import js
from workers import fetch

from reader_core.http import MAX_BODY_BYTES, MAX_REDIRECTS, USER_AGENT, HttpResponse, ResponseTooLarge, UnsafeRedirect, has_credentials
from reader_core.safety import check_public_url

SOURCE_TIMEOUT_S = 20.0


async def _discard(resp) -> None:
    """Release a body we won't read (e.g. a redirect's), so the connection isn't held."""
    if resp.body is not None:
        await resp.body.cancel()


class WorkersFetcher:
    """reader_core.http.Fetcher backed by the Workers fetch() API.

    * Every request uses ``redirect="manual"``. Authenticated requests
      (Authorization, API-key headers) refuse any redirect, so a credential is
      only ever sent to the host we addressed. Other requests follow up to
      MAX_REDIRECTS hops, each checked against the public-URL guard before it
      is fetched. (The Workers runtime can't reach private networks anyway.)
    * The body is read as a stream and abandoned as soon as it passes the size
      cap, so an oversized feed is never fully buffered.
    * The whole exchange has a time limit, so one slow host can't hold up an
      edition.
    """

    def __init__(self, max_bytes: int = MAX_BODY_BYTES, timeout: float = SOURCE_TIMEOUT_S):
        self.max_bytes, self.timeout = max_bytes, timeout

    async def request(self, method, url, *, headers=None, json_body=None, form=None, cut=False) -> HttpResponse:
        return await asyncio.wait_for(self._request(method, url, headers, json_body, form, cut), self.timeout)

    async def _request(self, method, url, headers, json_body, form, cut) -> HttpResponse:
        h = {"User-Agent": USER_AGENT, **(headers or {})}
        authenticated = has_credentials(headers)
        kwargs = {"method": method, "headers": h, "redirect": "manual"}
        if json_body is not None:
            h["Content-Type"] = "application/json"
            kwargs["body"] = json.dumps(json_body)
        elif form is not None:
            h["Content-Type"] = "application/x-www-form-urlencoded"
            kwargs["body"] = urlencode(form)
        for _ in range(MAX_REDIRECTS + 1):
            resp = await fetch(url, **kwargs)
            location = resp.headers.get("location")
            if not (300 <= resp.status < 400 and location):
                break
            if authenticated:
                await _discard(resp)
                raise UnsafeRedirect(f"authenticated request to {url} was redirected; refusing to follow")
            await _discard(resp)
            # WHATWG URL parsing, the same the runtime's fetch() uses, so the
            # URL we check is exactly the URL we fetch (urljoin would e.g.
            # collapse "//" in the path).
            nxt = str(js.URL.new(location, url).href)
            if problem := check_public_url(nxt):
                raise UnsafeRedirect(f"redirect to {nxt} refused: {problem}")
            url = nxt
            if resp.status in (301, 302, 303):
                kwargs = {"method": "GET", "headers": {k: v for k, v in h.items() if k != "Content-Type"}, "redirect": "manual"}
        else:
            raise UnsafeRedirect(f"more than {MAX_REDIRECTS} redirects")
        final_url = url
        declared = resp.headers.get("content-length")
        if not cut and declared and declared.isdigit() and int(declared) > self.max_bytes:
            await _discard(resp)
            raise ResponseTooLarge(f"{declared} bytes > {self.max_bytes}")
        body = await self._read_capped(resp, cut)
        content_type = resp.headers.get("content-type") or ""
        return HttpResponse(resp.status, body, {"content-type": content_type} if content_type else {}, final_url)

    async def _read_capped(self, resp, cut) -> bytes:
        # The SDK's .body normalizes JS null (e.g. HTTP 204) to None.
        stream = resp.body
        if stream is None:
            return b""
        reader = stream.getReader()
        chunks, size = [], 0
        while True:
            chunk = await reader.read()
            if chunk.done:
                break
            data = chunk.value.to_bytes()
            size += len(data)
            if size > self.max_bytes:
                await reader.cancel()
                if cut:
                    chunks.append(data[: self.max_bytes - size])
                    break
                raise ResponseTooLarge(f"body exceeds {self.max_bytes} bytes")
            chunks.append(data)
        return b"".join(chunks)
