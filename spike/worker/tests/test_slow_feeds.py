"""Feeds made to keep the parser busy. Each took from ten seconds to hours before."""

import signal

import pytest

from reader_core import rss
from reader_core.rss import parse_feed
from reader_core.store import item_to_row

SIZE = 4_500_000  # just under what is fetched
SECONDS = 15  # they take up to 3


def feed(text="", *, author="Ann", more="", head=""):
    return f"""{head}<rss version="2.0"><channel><title>x</title><link>https://e.example/</link>
        <item><title>A post</title><link>https://e.example/1</link><author>{author}</author><description><![CDATA[{text}]]></description>{more}</item></channel></rss>""".encode()


def fill(piece, size=SIZE):
    return piece * (size // len(piece))


@pytest.fixture
def in_time():
    def late(*_):
        raise TimeoutError

    was = signal.signal(signal.SIGALRM, late)
    signal.alarm(SECONDS)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, was)


@pytest.mark.parametrize("body", [
    pytest.param(lambda: feed(author=fill("a")), id="a long author"),
    pytest.param(lambda: feed("<!--" + fill("--")), id="a comment that never ends"),
    pytest.param(lambda: feed("<!-- a--b> " * 9000 + fill("a", 4_000_000)), id="many comments that never end"),
    pytest.param(lambda: feed(f'<p style="{fill("a")}">x</p>'), id="a long style"),
    pytest.param(lambda: feed(more="".join(f"<category>{i}</category>" for i in range(99_000))), id="many categories"),
    pytest.param(lambda: feed(more=fill(f"<author>{'a' * 499}</author>")), id="many long authors"),
])
def test_a_feed_that_was_slow_is_read(in_time, body):
    got = parse_feed(body(), "https://e.example/feed")
    assert [i.title for i in got.items] == ["A post"] and item_to_row(got.items[0])
    assert len(got.items[0].byline or "") <= 1000


@pytest.mark.parametrize("body", [
    pytest.param(lambda: feed(fill("<b>")), id="tags"),
    pytest.param(lambda: feed("<!--" * 10_001), id="comments"),
    pytest.param(lambda: feed(more="".join(f'<n{i}:a xmlns:n{i}="u{i}"/>' for i in range(20_000))), id="namespaces"),
    pytest.param(lambda: feed(more="<a>" * 199_000), id="tags in tags"),
    pytest.param(lambda: feed(head="<?xml " + fill("encoding='") + "?>"), id="a long first line"),
    pytest.param(lambda: feed(more="<item/>" * 6000).decode().encode("utf-16"), id="entries in UTF-16"),
    pytest.param(lambda: feed(fill("&a")), id="entities"),
    pytest.param(lambda: feed("<a " + fill("a=b ") + ">"), id="attributes"),
    pytest.param(lambda: feed(more="<a " + "".join(f"a{i}='' " for i in range(300_000)) + "/>"), id="attributes in the feed itself"),
    pytest.param(lambda: feed(more=fill("\\74a>"), head='<?xml version="1.0" encoding="unicode_escape"?>'), id="tags hidden by an encoding"),
    pytest.param(lambda: feed(head='<?xml version="1.0"?>' + fill("\n")), id="empty lines at the start"),
    pytest.param(lambda: feed(head='<?xml version="1.0"?>' + fill("\n<!ENTITY a ")), id="declarations that never end"),
])
def test_a_feed_that_would_be_slow_is_refused(in_time, body):
    got = parse_feed(body(), "https://e.example/feed")
    assert not got.items and "far more markup" in got.errors[0].message


def test_comments_and_styles_in_an_ordinary_post():
    got = parse_feed(feed('<!-- wp:paragraph --><p style="color: red">One</p><!-- /wp:paragraph --><!-- a--b> <p>Two</p>'), "https://e.example/feed")
    assert "<p>One</p>" in got.items[0].content and "Two" in got.items[0].content


@pytest.mark.parametrize("name", ["Ann", "ann@x.example (Ann Lee)", "Ann Lee <ann@x.example>", "ann@x.example", "<>", "()", " Ann ", "Ann, Bo and Cy", ""])
def test_authors_are_read_as_feedparser_does(name, monkeypatch):
    def read():
        body = feed(author=name.replace("<", "&lt;").replace(">", "&gt;"), more="<author>Bo</author>")
        return [parse_feed(b, "https://e.example/feed").items[0].byline for b in (body, body.replace(b"<author>Bo</author>", b""))]

    ours = read()
    monkeypatch.setattr(rss._FeedParserMixin, "_sync_author_detail", rss._find_email_address)
    assert ours == read()


def test_an_image_in_its_tag_is_kept():
    got = parse_feed(feed(f'<p>One</p><img src="data:image/png;base64,{fill("QUJD", 400_000)}"><p>Two</p>'), "https://e.example/feed")
    assert "One" in got.items[0].content and "Two" in got.items[0].content


def test_settings_listed_in_a_post_are_not_taken_for_attributes():
    got = parse_feed(feed("<pre>" + "".join(f'name_{i} = "value"\n' for i in range(6000)) + "</pre>"), "https://e.example/feed")
    assert "name_5999" in got.items[0].content


@pytest.mark.parametrize("declared, encoding", [("utf-8", "utf-8"), ("utf-8", "utf-8-sig"), ("utf-16", "utf-16"), ("utf-16", "utf-16-le"), ("utf-16", "utf-16-be"), ("utf-32", "utf-32"),
                                                ("utf-32", "utf-32-le"), ("iso-8859-1", "latin-1"), ("windows-1252", "cp1252"), ("", "utf-8")])
@pytest.mark.parametrize("sent_as", ["application/xml", "text/xml", "application/rss+xml; charset=utf-8", None])
@pytest.mark.parametrize("line", ["", "\n"])
def test_letters_in_any_ordinary_encoding(in_time, declared, encoding, sent_as, line):
    head = f'<?xml version="1.0" encoding="{declared}"?>{line}' if declared else ""
    got = parse_feed(feed("Café, encoding='x' and \"y\"", head=head).decode().encode(encoding), "https://e.example/feed", content_type=sent_as)
    assert "Café" in got.items[0].content
