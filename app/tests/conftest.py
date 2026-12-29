import json
from pathlib import Path

import pytest

from reader_core.feeds import FEEDS, FeedSpec
from reader_core.http import HttpResponse
from reader_core.store import OWNER

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FakeFetcher:
    """Routes URL prefixes to canned responses and records every call."""

    def __init__(self, routes: dict[str, HttpResponse]):
        self.routes = routes
        self.calls: list[tuple[str, str, dict | None, dict | None]] = []

    async def request(self, method, url, *, headers=None, json_body=None, cut=False):
        self.calls.append((method, url, headers, json_body))
        for prefix, resp in self.routes.items():
            if url.startswith(prefix):
                return resp
        return HttpResponse(404, b"{}")


def json_resp(obj, status=200) -> HttpResponse:
    return HttpResponse(status, json.dumps(obj).encode())


def with_topics(db, *topics: FeedSpec, account: str = OWNER):
    """The database with these topics in it, or the example ones, which most tests of the site read."""
    db.conn.executemany("INSERT INTO topics (id, account, spec, updated_at) VALUES (?, ?, ?, '')", [(f.id, account, f.model_dump_json()) for f in topics or FEEDS])
    db.conn.commit()
    return db


@pytest.fixture
def fx():
    return fixture_bytes
