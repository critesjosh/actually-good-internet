from reader_core.models import ProfileLinkKind, RetrievalRequest
from reader_core.people import links_from_personal_page, bluesky_handle_is_domain_of
from reader_core.rss import RssAdapter, parse_feed
from reader_core.http import HttpResponse

from .conftest import FakeFetcher


def test_atom_personal_blog_links_to_site_not_account(fx):
    r = parse_feed(fx("personal_blog.atom"), "https://ada.example.org/feed.atom")
    assert not r.errors
    assert len(r.items) == 2
    person = r.people[0]
    assert person.provider == "rss"
    kinds = [l.kind for l in person.links]
    assert kinds == [ProfileLinkKind.PERSONAL_SITE, ProfileLinkKind.PERSONAL_SITE]
    assert str(person.links[0].url).startswith("https://ada.example.org/")
    # Sanitized: scripts are stripped from source content.
    assert "<script" not in (r.items[0].content or "")
    # Old posts are kept: relevance-first, not freshness-first.
    assert r.items[1].published_at.year == 2019


def test_substack_feed_links_to_publication(fx):
    r = parse_feed(fx("substack.rss"), "https://appliedagents.substack.com/feed")
    person = r.people[0]
    assert person.provider == "substack"
    assert person.primary_link.kind == ProfileLinkKind.SUBSTACK
    assert str(person.primary_link.url).startswith("https://appliedagents.substack.com")
    assert r.items[0].author.display_name == "Sam Writer"


def test_substack_on_custom_domain_is_detected(fx):
    r = parse_feed(fx("substack_custom_domain.rss"), "https://www.cryptoweekly.example.com/feed")
    assert r.people[0].provider == "substack"


def test_author_page_rel_me_prefers_bluesky(fx):
    html = fx("author_page.html").decode()
    links = links_from_personal_page(html, "https://ada.example.org/about")
    assert links[0].kind == ProfileLinkKind.BLUESKY
    assert str(links[0].url) == "https://bsky.app/profile/ada.example.org"
    urls = {str(l.url) for l in links}
    assert "https://substack.com/@adaexample" in urls
    assert "https://hachyderm.io/@ada" in urls
    # A link to someone else's post is not an identity claim.
    assert not any("someoneelse" in u for u in urls)
    assert not any(u.startswith("javascript") for u in urls)


def test_domain_handle_matches_site():
    assert bluesky_handle_is_domain_of("ada.example.org", "https://www.ada.example.org/")
    assert not bluesky_handle_is_domain_of("ada.bsky.social", "https://bsky.social")


async def test_rss_adapter_blocks_private_urls_and_reports_errors(fx):
    fetcher = FakeFetcher({"https://ok.example/": HttpResponse(200, fx("personal_blog.atom")), "https://down.example/": HttpResponse(503, b"")})
    a = RssAdapter(fetcher)
    blocked = await a.retrieve(RetrievalRequest(source="http://127.0.0.1/feed"))
    assert blocked.errors and not fetcher.calls
    down = await a.retrieve(RetrievalRequest(source="https://down.example/feed"))
    assert down.errors[0].retryable
    ok = await a.retrieve(RetrievalRequest(source="https://ok.example/feed"))
    assert len(ok.items) == 2 and ok.usage.requests == 1
