"""WorkersFetcher against controlled responses.

The Workers runtime isn't available in CI or this sandbox, so ``js`` and
``workers.fetch`` are replaced with small fakes that behave like their
Pyodide counterparts for the parts the fetcher uses: Response.status,
.headers, .body (None for a null body, else a ReadableStream with
getReader()/cancel()) and js.URL (WHATWG resolution).
"""

import sys
import types

import pytest



class FakeURL:
    calls: list = []

    def __init__(self, href):
        self.href = href

    @classmethod
    def new(cls, location, base):
        cls.calls.append((location, base))
        if location.startswith(("http://", "https://")):
            return cls(location)
        root = base.split("/", 3)
        prefix = "/".join(root[:3])
        if location.startswith("/"):
            return cls(prefix + location)
        return cls(base.rsplit("/", 1)[0] + "/" + location)  # keeps "//" like WHATWG


fake_js = types.ModuleType("js")
fake_js.URL = FakeURL
fake_workers = types.ModuleType("workers")
sys.modules["js"] = fake_js
sys.modules["workers"] = fake_workers

from reader_core.http import ResponseTooLarge, UnsafeRedirect  # noqa: E402


class Chunk:
    def __init__(self, value):
        self.done, self.value = value is None, value and types.SimpleNamespace(to_bytes=lambda: value)


class Stream:
    def __init__(self, chunks):
        self.chunks, self.cancelled = list(chunks), False

    def getReader(self):
        stream = self

        class Reader:
            async def read(self):
                return Chunk(stream.chunks.pop(0) if stream.chunks else None)

            async def cancel(self):
                stream.cancelled = True

        return Reader()

    async def cancel(self):
        self.cancelled = True


class Resp:
    def __init__(self, status, chunks=None, headers=None):
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = None if chunks is None else Stream(chunks)


@pytest.fixture
def server(monkeypatch):
    routes, seen = {}, []

    async def fetch(url, **kw):
        seen.append((url, kw))
        return routes[url]

    fake_workers.fetch = fetch
    import workers_fetch

    monkeypatch.setattr(workers_fetch, "fetch", fetch)
    FakeURL.calls.clear()
    return routes, seen


def fetcher(**kw):
    from workers_fetch import WorkersFetcher

    return WorkersFetcher(**kw)


async def test_null_body_reads_as_empty(server):
    routes, _ = server
    routes["https://a.example/x"] = Resp(204)
    r = await fetcher().request("GET", "https://a.example/x")
    assert (r.status, r.body) == (204, b"")


async def test_stream_is_capped_and_cancelled(server):
    routes, _ = server
    resp = routes["https://a.example/big"] = Resp(200, [b"a" * 600, b"b" * 600])
    with pytest.raises(ResponseTooLarge):
        await fetcher(max_bytes=1000).request("GET", "https://a.example/big")
    assert resp.body.cancelled


async def test_only_the_start_of_a_large_page_can_be_asked_for(server):
    routes, _ = server
    resp = routes["https://a.example/big"] = Resp(200, [b"a" * 600, b"b" * 600], {"Content-Length": "1200"})
    assert (await fetcher(max_bytes=1000).request("GET", "https://a.example/big", cut=True)).body == b"a" * 600 + b"b" * 400
    assert resp.body.cancelled


async def test_redirects_are_checked_and_fetched_as_resolved(server):
    routes, seen = server
    first = routes["https://a.example/old/feed"] = Resp(301, [b"moved"], {"Location": "new//feed.xml"})
    routes["https://a.example/old/new//feed.xml"] = Resp(200, [b"<rss/>"], {"Content-Type": "application/rss+xml"})
    r = await fetcher().request("GET", "https://a.example/old/feed")
    assert FakeURL.calls == [("new//feed.xml", "https://a.example/old/feed")]
    assert [u for u, _ in seen] == ["https://a.example/old/feed", "https://a.example/old/new//feed.xml"]
    assert all(kw["redirect"] == "manual" for _, kw in seen)
    assert (r.url, r.body) == ("https://a.example/old/new//feed.xml", b"<rss/>")
    assert first.body.cancelled  # the redirect's body is released, not left open


async def test_redirect_to_private_address_is_refused(server):
    routes, seen = server
    routes["https://a.example/f"] = Resp(302, [], {"Location": "http://169.254.169.254/latest"})
    with pytest.raises(UnsafeRedirect):
        await fetcher().request("GET", "https://a.example/f")
    assert len(seen) == 1


async def test_authenticated_request_never_follows_a_redirect(server):
    routes, seen = server
    routes["https://api.example/v1"] = Resp(307, [], {"Location": "https://evil.example/"})
    with pytest.raises(UnsafeRedirect):
        await fetcher().request("POST", "https://api.example/v1", headers={"Authorization": "Bearer k"}, json_body={})
    assert len(seen) == 1


async def test_redirect_loop_is_bounded(server):
    routes, _ = server
    routes["https://a.example/loop"] = Resp(302, [], {"Location": "/loop"})
    with pytest.raises(UnsafeRedirect):
        await fetcher().request("GET", "https://a.example/loop")


async def test_slow_host_times_out(server, monkeypatch):
    import asyncio

    import workers_fetch

    async def hang(url, **kw):
        await asyncio.sleep(60)

    monkeypatch.setattr(workers_fetch, "fetch", hang)
    with pytest.raises(asyncio.TimeoutError):
        await fetcher(timeout=0.01).request("GET", "https://a.example/slow")


async def test_a_form_is_sent_as_one(server):
    routes, seen = server
    routes["https://a.example/"] = Resp(200, [])
    await fetcher().request("POST", "https://a.example/", form={"a[b]": "c d"})
    assert seen[0][1]["body"] == "a%5Bb%5D=c+d" and seen[0][1]["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
