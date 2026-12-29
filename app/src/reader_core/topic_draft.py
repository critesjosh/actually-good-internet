"""Draft a topic from one sentence. The reader edits the draft in the topic form; nothing is saved here."""

from __future__ import annotations

import re

from .feeds import FeedSpec
from .openrouter import Llm, NoAnswer, ask_json
from .ranking import MAX_TERM_CHARS
from .sources import SOURCES
from .topic_form import LANGUAGE

MIN_SENTENCE, MAX_SENTENCE = 3, 500  # as for a topic's intention, which the sentence becomes
MAX_TOKENS = 1100
MAX_SITES = 12
MAX_WEB_SEARCHES = 5
MAX_NAMES = 5  # of hashtags, communities and channels each

_LIST = {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "look_for": _LIST, "avoid": _LIST, "searches": _LIST, "sites": _LIST, "web_searches": _LIST, "hashtags": _LIST, "communities": _LIST, "channels": _LIST, "language": {"type": "string"}},
    "required": ["name", "look_for", "avoid", "searches", "sites", "web_searches", "hashtags", "communities", "channels", "language"],
    "additionalProperties": False,
}
# Where to look for feeds, and how many of each.
LEADS = {"sites": MAX_SITES, "web_searches": MAX_WEB_SEARCHES, "hashtags": MAX_NAMES, "communities": MAX_NAMES, "channels": MAX_NAMES}
# What the model calls a list -> the form field, which shares FeedSpec's name and limit.
FIELDS = {"look_for": "focus", "avoid": "deprioritize", "searches": "bluesky_queries"}

PROMPT = (
    "You set up a topic in a personal reading app. The reader says in their own words what they want to read. "
    "Every day the app searches for posts and ranks them against the topic. Propose settings. Write name, look_for and avoid in the reader's language:\n"
    "name: a short tab label, 1 to 4 words.\n"
    "look_for: 2 to 5 short phrases for the kinds of posts that would serve the reader.\n"
    "avoid: only what the reader says they don't want. Otherwise leave it empty.\n"
    "searches: 2 to 5 searches for Bluesky, each 1 to 3 plain words that people write in posts about this. "
    "A post must contain every word of a search, so fewer words find more. No quotes, hashtags, operators or account names. Write them in the language of the posts, even if the reader writes in another.\n"
    f"sites: up to {MAX_SITES} addresses, like example.org, of websites that regularly publish new posts on exactly this: independent blogs, newsletters, "
    "specialist magazines, organizations, and forums or question-and-answer sites where people discuss it, local ones for a local subject. The app visits each and keeps only those that work and fit, "
    "so include any you believe exist. No shops, big general news sites or encyclopedias.\n"
    f"web_searches: {MAX_WEB_SEARCHES} web searches that would find more such sites, like \"blog about restoring wooden boats\". Vary the angle and the kind of site. Name the place if the subject is local. "
    "Don't repeat the reader's key phrase in every search: in at least two, describe the subject in other words.\n"
    "hashtags: up to 3 hashtags that people on Mastodon put on posts about exactly this, without #, in the language of the posts. "
    "Prefer specific ones: a broad hashtag brings mostly unrelated posts.\n"
    f"communities: up to 3 names that a discussion community about this would have, each one plain word or two joined together, like woodworking. English names find the most.\n"
    f"channels: up to {MAX_NAMES} handles, like @example, of YouTube channels that regularly publish on exactly this. The app checks them too.\n"
    "language: the two-letter code of the language the posts should be in. That is the language the reader writes in, unless they ask for another.\n"
    "Stay with what the reader wrote. Never guess their job, experience, location or beliefs. "
    "Leave a list empty rather than guess."
)


def phrases(values, limit: int) -> list[str]:
    """Up to ``limit`` phrases that the topic form accepts, one line each and without repeats."""
    out: dict[str, str] = {}
    for v in values if isinstance(values, list) else []:
        text = " ".join(v.split()) if isinstance(v, str) else ""
        if 0 < len(text) <= MAX_TERM_CHARS:
            out.setdefault(text.casefold(), text)
    return list(out.values())[:limit]


def limit_of(field: str) -> int:
    """Lines a list of the topic can hold, or characters if it is a text."""
    for t in SOURCES.values():
        if t.field == field:
            return t.limit
    return next(m.max_length for m in FeedSpec.model_fields[field].metadata if hasattr(m, "max_length"))


async def draft_topic(sentence: str, llm: Llm) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Values for the topic form, and where feeds for it may be: ``sites``, ``web_searches``, ``hashtags``, ``communities`` and ``channels``. The sentence itself stays, word for word, as what the reader wants.
    These are the model's guesses, so nothing may use one before ``suggest.starting_feeds`` has checked it.

    Raises NoAnswer when the model is unavailable or its answer is no use.
    """
    messages = [{"role": "system", "content": PROMPT}, {"role": "user", "content": sentence}]
    data = await ask_json(llm, messages, "topic", SCHEMA, MAX_TOKENS)
    lists = {field: phrases(data.get(key), limit_of(field)) for key, field in FIELDS.items()}
    if not lists["focus"] and not lists["bluesky_queries"]:
        raise NoAnswer("nothing usable in the answer")
    name = " ".join(data["name"].split()) if isinstance(data.get("name"), str) else ""
    language = str(data.get("language")).strip().lower()
    if re.fullmatch(LANGUAGE, language, re.ASCII):
        lists["language"] = [language]
    return {"name": name[:limit_of("name")], "intention": sentence, **{k: "\n".join(v) for k, v in lists.items()}}, {k: phrases(data.get(k), n) for k, n in LEADS.items()}
