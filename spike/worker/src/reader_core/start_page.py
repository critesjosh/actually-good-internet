"""What someone sees who has nothing to read yet, and where the owner puts up the starter topics that are offered there."""

from __future__ import annotations

from .board import Posted
from .board_check import NAMES
from .board_page import _recipe
from .feeds import FeedSpec
from .page import _button, _e, _shell
from .starters import Starter
from .text import excerpt
from .topic_draft import MAX_SENTENCE, MIN_SENTENCE


def render_offers(posts: list[Posted], followed: dict[str, str], back: str, title: str) -> str:
    """Topics of the board to follow with one press, which leads back to the page they are on."""
    if not posts:
        return ""
    rows = "".join(
        f'<li><span><a href="/board/{_e(p.id)}">{_e(p.topic.name)}</a><br><span class="meta">{_e(excerpt(p.topic.intention, 110))}</span></span>'
        + (f'<a href="/board/{_e(p.id)}" aria-label="Read {_e(p.topic.name)}">Read it</a>' if p.id in followed else _button(f"/board/{p.id}/subscribe", "Subscribe", {"back": back}, about=f" to {p.topic.name}")) + "</li>"
        for p in posts)
    return f'<h2>{_e(title)}</h2><p>These already have an edition to read. Subscribe to any you like, and you’ll find them under Editions.</p><ul class="topics offers">{rows}</ul><p><a href="/board">See the whole board</a></p>'


def render_start(topics: list[FeedSpec], offers: str, sentence: str = "", problem: str = "") -> str:
    """One question, and with a board something to read right away."""
    return _shell("Welcome", topics, "/start", (
        "<h1>What do you wish you read more about?</h1>" + (f'<div class="problems" role="alert"><p>{_e(problem)}</p></div>' if problem else "")
        + '<form class="fields" method="post" action="/start" data-wait="Finding places to read about that. This can take up to a minute.">'
        '<p class="hint" id="sentence-hint">One sentence is enough. For example: simple dinners for busy weeknights, or how the brain works. You get a new edition about it every day, and you can change it whenever you like.</p>'
        f'<textarea id="sentence" name="sentence" aria-label="What do you wish you read more about?" aria-describedby="sentence-hint sentence-goes" rows=3 minlength={MIN_SENTENCE} maxlength={MAX_SENTENCE} required>\n{_e(sentence)}</textarea>'
        '<button class="main">Make my first edition</button>'
        '<p class="hint" id="sentence-goes">Your sentence goes to the AI model through OpenRouter, and searches based on it go to Tavily, a web search.</p></form>'
        f'{offers}<p class="notes">Have a topic file, or feeds from another reader? <a href="/topics/new">Start from those</a></p>'))


_STATES = {"on": "On the board", "old": "On the board, in an older version", "off": "Not on the board", "refused": "Taken off in the review"}


def render_starters(topics: list[FeedSpec], starters: list[Starter], states: dict[str, tuple[str, str]]) -> str:
    """For the owner of the reader. ``states`` has the state of each, and the ID of its post or ""."""
    body = ['<h1>Starter topics</h1><p>Topics of the app itself, for a general audience, so that new people have something to read. They are apart from yours: '
            "your profile and likes have no part in them, and they aren’t in your Editions menu. Each costs about as much a month as any other topic.</p>"]
    missing = [s for s in starters if states[s.topic.id][0] in ("off", "old")]
    if missing:
        body.append(_button("/board/starters/on", "Put them all on the board" if len(missing) == len(starters) else f"Put up the other {len(missing)}", main=True))
    for s in starters:
        state, post = states[s.topic.id]
        fields, about = {"topic": s.topic.id}, f": {s.topic.name}"
        buttons = []
        if state in ("off", "old"):
            buttons.append(_button("/board/starters/on", "Update it" if state == "old" else "Put it on the board", fields, about=about))
        if state in ("on", "old"):
            buttons += [f'<a href="/board/{_e(post)}">See it</a>', _button("/board/starters/off", "Take it off", fields, about=about)]
        body.append(f'<article class="pick"><h3>{_e(s.topic.name)}</h3><p>{_e(s.topic.intention)}</p><p class="meta">{_e(NAMES[s.category])} · {_STATES[state]}</p>'
                    f'<details class="notes"><summary>What it looks for, and where</summary>{_recipe(s.topic)}</details><div class="actions follow">{"".join(buttons)}</div></article>')
    return _shell("Starter topics", topics, "/board", "".join(body))
