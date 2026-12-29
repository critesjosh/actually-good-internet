"""Topics as files: out, in again, and what a stranger's file can do."""

import json
from xml.etree import ElementTree as ET

import pytest

from reader_core.feeds import FEEDS, Source
from reader_core.page import render_topic_form
from reader_core.topic_file import looks_private, maybe_private, read_file, to_json, to_opml
from reader_core.topic_form import form_values, read_topic

V1 = {"id": "g", "name": "Garden", "intention": "grow food", "sources": ["rss"], "rss": ["https://g.example/feed"], "favorites": ["https://g.example/feed"]}


@pytest.mark.parametrize("topic", FEEDS, ids=lambda t: t.id)
def test_a_topic_survives_the_trip_through_a_file(topic):
    values, _ = read_file(to_json(topic).encode())
    assert read_topic(values, {"id": topic.id}, set()) == (topic, [])


def test_the_file_leaves_out_what_is_said_about_the_reader():
    assert "secret" not in to_json(FEEDS[0].model_copy(update={"about_reader": "secret"}))


def test_an_older_topic_file_still_opens():
    values, _ = read_file(json.dumps(V1).encode())
    assert (values["rss"], values["favorites"]) == ("https://g.example/feed", "https://g.example/feed")


def test_what_is_not_taken_over_is_said():
    raw = {**json.loads(to_json(FEEDS[0])), "edition_size": 30}
    raw["sources"].append({"type": "podcasts", "value": "x"})
    note = read_file(json.dumps(raw).encode())[1]
    assert "sources of type podcasts" in note and "edition size" in note
    assert "Left out" not in read_file(to_json(FEEDS[0]).encode())[1]


def test_feeds_go_to_opml_and_back():
    text = to_opml(FEEDS[0].model_copy(update={"name": "A & <b>"}))
    assert ET.fromstring(text.encode()).find("body/outline/outline").attrib == {"type": "rss", "text": "simonwillison.net", "xmlUrl": "https://simonwillison.net/atom/everything/"}
    values, _ = read_file(text.encode())
    assert values == {"name": "A & <b>", "rss": "\n".join(FEEDS[0].listed("rss"))}


@pytest.mark.parametrize("encoding,declared", [("utf-16", "UTF-16"), ("iso-8859-1", "ISO-8859-1"), ("utf-8", "utf-8"), ("utf-8-sig", "UTF-8")])
def test_opml_in_other_encodings_opens(encoding, declared):
    text = f'<?xml version="1.0" encoding="{declared}"?><opml version="2.0"><head><title>Caf\u00e9</title></head><body><outline xmlUrl="https://g.example/feed"/></body></opml>'
    assert read_file(text.encode(encoding))[0]["name"] == "Caf\u00e9"


def test_a_name_with_control_characters_still_makes_readable_opml():
    assert read_file(to_opml(FEEDS[0].model_copy(update={"name": "A\x07B"})).encode())[0]["name"] == "AB"


def test_the_file_does_not_hold_an_earlier_name():
    assert json.loads(to_json(FEEDS[0].model_copy(update={"id": "acme-acquisition", "name": "Industry news"})))["id"] == "industry-news"


def test_feeds_that_may_be_private_are_pointed_out():
    f = FEEDS[0].model_copy(update={"sources": [Source(type="rss", value=u) for u in ("https://a.example/feed", "https://b.example/feed?token=x", "https://me:pw@c.example/feed", "https://r.example/feeds/" + "0a" * 16, "https://d.example/k3" + "yX" * 10 + ".xml", "https://e.example/2026-notes-on-long-readable-names/feed")]})
    assert maybe_private(f) == ["https://b.example/feed?token=x", "https://me:pw@c.example/feed", "https://r.example/feeds/" + "0a" * 16, "https://d.example/k3" + "yX" * 10 + ".xml"]
    assert "b.example/feed?token=x</li>" in render_topic_form([], form_values(f), f) and "may be private" not in render_topic_form([], form_values(FEEDS[1]), FEEDS[1])


@pytest.mark.parametrize("address", [
    "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a1B-_" * 4 + "xY",  # as the app itself finds them, like the next one
    "https://lemmy.example/feeds/c/football.xml?sort=New", "https://a.example/?feed=rss2", "https://a.example/?feed=rss2&cat=12", "https://a.example/blog?format=rss",
    "https://a.example/feeds/posts/default?alt=rss&max-results=25", "https://a.example/showFeed?type=etoc&feed=rss&jc=abcd20", "https://a.example/feed?lang=en-US", "https://a.example/feed?rss", "https://a.example/feed?utm_source=rss",
])
def test_public_feeds_with_something_after_the_question_mark(address):
    assert not looks_private(address)


@pytest.mark.parametrize("address", [
    "https://paid.example/feeds/videos.xml?channel_id=UC" + "a1B-_" * 4 + "xY", "https://www.youtube.com/feeds/videos.xml?channel_id=secret",
    "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a1B-_" * 4 + "xY&key=abc", "https://p.example/feed?format=rss&auth=abc", "https://p.example/feed?format=rss;token=abc",
    "https://p.example/feed?feed=a8f3k2m9x1", "https://p.example/?a8f3k2m9x1", "https://p.example/feed?lang=en%26token=abc", "https://p.example/feed?about=works+at+acme", "https://me:pw@p.example/feed?format=rss",
    "https://p.example/feed?user=12", "https://p.example/feed?tag=works+at+acme",
])
def test_anything_else_after_it_may_be_a_key(address):
    assert looks_private(address)


def test_a_long_or_partly_unusable_list_is_cut_and_said():
    lines = "".join(f'<outline text="f"><outline xmlUrl="https://f{n}.example/feed"/></outline>' for n in range(50))
    values, note = read_file(f'\ufeff<?xml version="1.0" encoding="UTF-8"?><opml version="1.0"><body>{lines}<outline xmlUrl="http://localhost/"/></body></opml>'.encode())
    assert len(values["rss"].split("\n")) == 40 and "first 40 of 50" in note and "1 left out" in note


@pytest.mark.parametrize("data,problem", [
    (b"", "isn\u2019t a topic file"), (b"[1]", "isn\u2019t a topic file"), (b"\xff\xfe\x00", "isn\u2019t a topic file"), (b"[" * 150_000, "isn\u2019t a topic file"),
    (b"<html><body/></html>", "isn\u2019t a topic file"), (b"<opml", "isn\u2019t a topic file"),
    (b'<!DOCTYPE x [<!ENTITY a "aaaa">]><opml><body/></opml>', "isn\u2019t a topic file"),
    (b"<opml><body/></opml>", "no feeds in this file"),
    (json.dumps({**V1, "version": 99}).encode(), "can\u2019t read"), (json.dumps({**V1, "version": "3"}).encode(), "can\u2019t read"), (json.dumps({**V1, "version": 3.0}).encode(), "can\u2019t read"),
    (json.dumps({**V1, "sources": [{}] * 60_000}).encode(), "too much"), (json.dumps({**V1, "focus": ["\ud800"]}).encode(), "isn\u2019t a topic file"),
    ('<!DOCTYPE x><opml><body/></opml>'.encode("utf-16"), "isn\u2019t a topic file"), (b'<?xml version="1.0" encoding="nope"?><opml/>', "isn\u2019t a topic file"),
    (json.dumps({**V1, "intention": "", "focus": 3}).encode(), "a problem in: intention, focus"),
    (json.dumps({**V1, "sources": 5}).encode(), "topic file"), (json.dumps({**V1, "rss": 5}).encode(), "topic file"),
    (json.dumps({"id": "g", "name": "G", "intention": "xxx", "sources": 5}).encode(), "topic file"),
    (json.dumps({"id": "g", "name": "G", "intention": "xxx", "version": True, "sources": [{"type": "rss"}]}).encode(), "a problem in: sources"),
])
def test_other_files_are_refused_with_a_reason(data, problem):
    with pytest.raises(ValueError, match=problem):
        read_file(data)


def test_a_private_address_in_a_file_is_refused_by_the_form():
    values, _ = read_file(json.dumps({**V1, "rss": ["http://localhost/feed"], "favorites": []}).encode())
    assert read_topic(values, {"id": "g"}, set())[0] is None
    assert form_values(FEEDS[0])["name"] == FEEDS[0].name
