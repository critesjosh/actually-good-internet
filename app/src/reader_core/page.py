"""The site's pages as plain HTML: editions, saved posts, people, suggested feeds, topics and the profile.

The only JavaScript is SITE_SCRIPT, on every page the Worker serves, and DECIDE_SCRIPT, on the
pages with suggestions. The pages work without either.

Everything from a source is escaped here. An edition shows each post as its title
and the model's note on why it was picked. Only the saved posts show their text,
which is the author's own words, cut to an excerpt for articles.
"""

from __future__ import annotations

import base64
import hashlib
import html
from contextvars import ContextVar
from datetime import date, datetime
from urllib.parse import urlsplit

from . import app_font
from .bluesky import post_url
from .feedback import MAX_COMMENT, MIN_COMMENT
from .feeds import FeedSpec
from .limits import OUT_OF_TOKENS
from .profile import MAX_PROFILE_CHARS, PROFILE_LABELS
from .sources import author_shown, network
from .text import excerpt
from .topic_draft import MAX_SENTENCE, MIN_SENTENCE
from .topic_file import maybe_private
from .topic_form import boxes, label_of, version_of
from .web_app import APP_NAME, DARK, ICON_URL, LIGHT, SOURCE_URL

EXCERPT_CHARS = 420
AI_LABEL = '<span class="ai">AI note</span> '  # so the note isn't taken for the author's words
HAS_LOGIN: ContextVar[bool] = ContextVar("has_login", default=False)  # whether people have a login of their own here, set for each request
HAS_PLAN: ContextVar[bool] = ContextVar("has_plan", default=False)  # whether there is a paid plan to buy here, set for each request
HAS_POLICY: ContextVar[bool] = ContextVar("has_policy", default=False)  # whether /about and /privacy exist, set for each request
HAS_BOARD: ContextVar[bool] = ContextVar("has_board", default=False)  # whether there is a public board here, set for each request
FOLLOWED: ContextVar[list[tuple[str, str]]] = ContextVar("followed", default=[])  # (ID, name) of the topics on it that this reader follows, for the menu
FOOT = f'<p class="notes"><a href="/about">About</a> · <a href="/privacy">Privacy policy</a> · <a href="{SOURCE_URL}">Source code</a></p>'  # under pages for people without a sign-in
NOT_FOR_ME = {  # why -> the button, what it does, and what the post says afterwards. ranking.NOT_FOR_ME has what the model is told
    "less": ("Less like this", "Similar posts rank lower in this topic", "Got it. Similar posts will rank lower in {}."),
    "known": ("I already know this", "Fewer introductions, more depth", "Got it. {} will have fewer introductions to this, and more depth."),
    "off": ("Not on topic", "Teaches the topic what doesn’t belong", "Got it. Posts like this will be kept out of {}."),
}
LABEL_CHARS = 90  # what stands in for a title, for posts without one

# Say what a form is doing. A slow one shows its data-wait text, since an installed app has no loading bar.
# When the sign-in has run out, Access answers a form with a redirect to its login page, which form-action
# makes the browser drop without a word. That raises this event, and what was typed is still on the page.
FORM_SCRIPT = """
let sent;
const settle = () => {
  if (!sent) return;
  sent.button.disabled = false;
  sent.note.remove();
  sent = null;
};
document.addEventListener('submit', event => {
  document.getElementById('signed-out').hidden = true;
  const text = event.target.dataset.wait, button = event.submitter;
  if (!text || !button) return;
  const note = document.createElement('p');
  note.className = 'hint';
  note.setAttribute('role', 'status');
  button.after(note);
  note.textContent = text;
  button.disabled = true;
  sent = {button, note};
});
addEventListener('pageshow', settle);
document.addEventListener('securitypolicyviolation', event => {
  if (event.effectiveDirective !== 'form-action') return;
  settle();
  document.getElementById('signed-out').hidden = false;
});
"""

# The menus open and close by themselves. This also closes one on Escape, on a press or focus elsewhere, and on coming back to the page.
MENU_SCRIPT = """
const closeMenus = except => document.querySelectorAll('details.menu[open]').forEach(menu => { if (menu !== except) menu.open = false; });
document.addEventListener('click', event => closeMenus(event.target.closest('details.menu')));
document.addEventListener('focusin', event => closeMenus(event.target.closest('details.menu')));
document.addEventListener('keydown', event => {
  const menu = event.key === 'Escape' && document.querySelector('details.menu[open]');
  if (!menu) return;
  if (menu.contains(document.activeElement)) menu.querySelector('summary').focus();
  menu.open = false;
});
addEventListener('pageshow', () => closeMenus());
"""
SITE_SCRIPT = FORM_SCRIPT + MENU_SCRIPT


def _hash(script: str) -> str:
    return f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'"


# No scripts but our own, no framing, no images but the inline icon, no fonts but our own, and forms only post back here; the stylesheet is inline.
HEADERS = {
    "Content-Security-Policy": f"script-src {_hash(SITE_SCRIPT)}; default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    # Other sites still get no referrer. "no-referrer" would also blank the Origin
    # header on our own forms, which is what tells them apart from forged ones.
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
}

# Decide on a suggestion without loading the page again. The card goes at once, and comes back if that wasn't saved.
# It works for the buttons that the card has a template for, which holds what to add to a list further down, if
# anything, so no markup is made here.
DECIDE_SCRIPT = """
document.addEventListener('submit', async event => {
  const form = event.target, card = form.closest('article');
  const after = card?.querySelector(`template[data-for="${form.action.split('/').pop()}"]`);
  if (!after) return;
  event.preventDefault();
  const group = card.closest('section'), nothing = document.getElementById('nothing');
  const update = () => {
    group.hidden = !group.querySelector('article:not([hidden])');
    nothing.hidden = !!document.querySelector('section.review:not([hidden])');
  };
  card.querySelector('.problem')?.remove();
  card.hidden = true;
  update();
  const moveOn = () => {
    const left = [...document.querySelectorAll('article:not([hidden])')];
    const next = left.find(a => card.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING) || left.at(-1) || nothing;
    next.tabIndex = -1;  // the card itself, not a button in it, so that holding Enter decides nothing more
    next.focus({preventScroll: true});
    return document.activeElement;
  };
  const focused = moveOn();
  const putBack = why => {
    const stayed = document.activeElement === focused;
    card.hidden = false;
    update();
    if (stayed) form.querySelector('input:not([type=hidden]), button').focus();
    const problem = document.createElement('p');
    problem.className = 'why problem';
    problem.setAttribute('role', 'alert');
    problem.textContent = why;
    card.append(problem);
  };
  let answer, said;
  try {
    answer = await fetch(form.action, {method: 'POST', body: new URLSearchParams(new FormData(form)), headers: {'X-In-Place': '1'}, redirect: 'manual', keepalive: true});
    said = await answer.text();
  } catch {
    return putBack('That may not be saved, because the connection dropped. Try again.');
  }
  if (answer.status === 409) return location.replace(said);  // this page was out of date
  if (answer.status === 422) return putBack(said);
  if (!answer.ok) {  // the sign-in has run out, say: let the browser show what's wrong
    card.hidden = false;
    update();
    return form.submit();
  }
  if (after.dataset.to) {
    const list = document.getElementById(after.dataset.to);
    // What was saved can differ from what this page knew, such as text accepted in another tab.
    for (const [name, text] of Object.entries(JSON.parse(said))) after.content.querySelector(`.${name}`)?.replaceChildren(text);
    list.querySelector('.list').prepend(after.content);
    list.hidden = false;
  }
  const queued = group.querySelector('article.queued');
  if (queued) {
    const stayed = document.activeElement === focused;
    queued.hidden = false;
    queued.classList.remove('queued');
    update();
    if (stayed) moveOn();
  }
  card.remove();
});
"""

# For the pages with that script: it may run too, and may only talk to this site.
DECIDE_HEADERS = {**HEADERS, "Content-Security-Policy": HEADERS["Content-Security-Policy"].replace("script-src", f"script-src {_hash(DECIDE_SCRIPT)}") + "; connect-src 'self'"}
SIGNED_OUT = (
    '<div class="signed-out" id="signed-out" role="alert" hidden><p>That didn’t go through, because your sign-in has run out. What you typed is still here. '
    '<a href="/topics" target="_blank" rel="noopener">Sign in</a> in a new tab, then come back and press the button again.</p></div>'
)

# Browsers take the last of these that has a letter, so English comes last: the other has a space too, and would load on every page.
# The address of each font file changes with what is in it, so a browser may keep it for good.
FONTS = {f"{hashlib.sha256(data).hexdigest()[:12]}.woff2": data for data in map(base64.b64decode, (app_font.LATIN_EXT, app_font.LATIN))}
_LETTERS = (  # what is in each file
    "U+0,U+D,U+20,U+A0,U+100-130,U+134-148,U+14A-151,U+154-17E,U+18F,U+192,U+1A0-1A1,U+1AF-1B0,U+1D4,U+1EA-1EB,U+1FA-21B,U+237,U+259,U+2BC,U+2C7,U+2DD,U+300-301,U+303-304,U+308-309,U+323,U+1E0C-1E0D,U+1E24-1E25,U+1E44-1E45,U+1E5A-1E5B,U+1E62-1E63,U+1E6C-1E6D,U+1E80-1E85,U+1E92-1E93,U+1EF2-1EF9,U+2020,U+20A1,U+20A3-20A4,U+20A6,U+20A9,U+20AB,U+20B9-20BA,U+2113",
    "U+0,U+D,U+20-7E,U+A0-FF,U+131,U+152-153,U+1FA-1FB,U+2BB-2BC,U+2C6,U+2DA,U+2DC,U+300-304,U+308-30A,U+323,U+1EA0-1EA1,U+1EA4-1EAD,U+1EB8-1EB9,U+1EBE-1EC7,U+1ECC-1ECD,U+1ED0-1ED9,U+2013-2014,U+2018-201A,U+201C-201E,U+2022,U+2026,U+2039-203A,U+2044,U+20AC,U+2122,U+2212,U+2215",
)
FONT_CSS = "".join(
    f'\n@font-face {{ font-family:"Public Sans"; font-weight:400 700; font-display:swap; src:url(/fonts/{name}) format("woff2"); unicode-range:{letters}; }}'
    for name, letters in zip(FONTS, _LETTERS, strict=True)
)

CSS = FONT_CSS + """
:root { color-scheme: light dark; --bg:#fbfaf7; --fg:#22211e; --soft:#66625a; --line:#dedad0; --link:#1d4f73; }
@media (prefers-color-scheme: dark) { :root { --bg:#191a1b; --fg:#e6e3dc; --soft:#a5a198; --line:#37383a; --link:#9cc7e6; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:1rem/1.5 "Public Sans",system-ui,-apple-system,"Segoe UI",sans-serif; }
.wrap { max-width:42rem; margin:0 auto; padding:1.5rem 1.25rem 5rem; }
.bar { display:flex; flex-wrap:wrap; gap:0 1.25rem; font-size:.95rem; }
.bar nav { margin-left:auto; display:flex; flex-wrap:wrap; gap:0 1.25rem; }
.bar a, .bar summary { color:var(--soft); text-decoration:none; padding:.6rem 0; }
.bar a:hover, .bar summary:hover, .bar [aria-current], .bar summary.here { color:var(--fg); }
.bar [aria-current], .bar summary.here { font-weight:600; }
.menu { position:relative; }
.menu > summary { list-style:none; cursor:pointer; }
.menu summary::-webkit-details-marker { display:none; }
.caret::after { content:"\\00a0▾"; content:"\\00a0▾" / ""; color:var(--soft); font-weight:400; }
.menu ul { position:absolute; z-index:1; top:100%; left:0; width:max-content; min-width:10rem; max-width:min(20rem, 100vw - 2.5rem); margin:.25rem 0 0; padding:.35rem; list-style:none; background:var(--bg); border:1px solid var(--line); border-radius:.5rem; box-shadow:0 .5rem 1.5rem rgb(0 0 0 / .15); font-size:1rem; line-height:1.4; }
.bar nav { position:relative; }
.bar nav .menu { position:static; }
.bar nav .menu ul { left:auto; right:0; }
@media (max-width:30rem) { .bar, .bar nav { column-gap:.8rem; } .bar { font-size:.875rem; } }
@media (max-width:24rem) { .bar, .bar nav { column-gap:.55rem; } .bar { font-size:.8125rem; } }
.menu li a { display:flex; justify-content:space-between; gap:1rem; padding:.6rem .75rem; border-radius:.3rem; color:var(--fg); text-decoration:none; overflow-wrap:anywhere; }
.menu li a:hover { background:var(--line); }
.menu li a[aria-current] { font-weight:600; }
.menu li a[aria-current]::after { content:"✓"; content:"✓" / ""; }
.menu .new { border-top:1px solid var(--line); margin-top:.35rem; padding-top:.35rem; }
.menu .new a { color:var(--link); }
.title { position:relative; width:fit-content; margin:1.25rem 0 .35rem; }
.title h1 { margin:0; }
.title .menu { position:static; }
.title summary { position:absolute; inset:0; }
h1 { font-size:1.9rem; line-height:1.2; margin:2.25rem 0 .35rem; text-wrap:balance; }
h2 { font-size:1rem; margin:3rem 0 0; }
h3 { font-size:1.25rem; line-height:1.35; margin:0 0 .2rem; text-wrap:balance; overflow-wrap:anywhere; }
a { color:var(--link); text-underline-offset:.15em; }
h3 a { color:var(--fg); text-decoration-color:var(--line); }
h3 a:hover { text-decoration-color:currentColor; }
a:focus-visible, summary:focus-visible, article:focus-visible { outline:2px solid var(--link); outline-offset:3px; border-radius:2px; }
p { margin:.5rem 0; }
article { padding:1.5rem 0; border-bottom:1px solid var(--line); }
.meta { color:var(--soft); font-size:.875rem; margin:0; overflow-wrap:anywhere; }
.meta a { color:inherit; }
.body { white-space:pre-line; overflow-wrap:anywhere; }
.why { color:var(--soft); font-size:.875rem; }
.why b { font-weight:600; }
.pick { padding:1.1rem 0; }
.pick h3 { font-size:1.15rem; }
.pick p { margin:.25rem 0 .35rem; overflow-wrap:anywhere; }
.ai { color:var(--soft); font-size:.8rem; margin-right:.25rem; }
.pick .foot { display:flex; flex-wrap:wrap; align-items:center; gap:0 1.5rem; }
.pick .foot .meta { margin:0; }
.pick .foot { position:relative; }
.not { position:static; }
.not summary { padding:.4rem 0; color:var(--link); text-decoration:underline; text-underline-offset:.15em; }
.not form { position:absolute; z-index:1; top:100%; left:0; width:min(22rem, 100%); display:grid; gap:.5rem; padding:.75rem; background:var(--bg); border:1px solid var(--line); border-radius:.5rem; box-shadow:0 .5rem 1.5rem rgb(0 0 0 / .15); }
@media (min-width:48rem) { .pick .foot { position:static; } .pick .actions { position:relative; } .not form { width:20rem; } }
.not button { padding:.6rem .85rem; color:var(--fg); border:1px solid var(--soft); border-radius:.4rem; text-align:left; text-decoration:none; font-weight:600; }
.not button:hover { background:var(--line); }
.not small { display:block; color:var(--soft); font-size:inherit; font-weight:400; }
.passed h3, .passed h3 + p { opacity:.6; }
.answered { flex:1 0 100%; display:flex; justify-content:space-between; align-items:baseline; gap:1rem; margin-top:.4rem; padding:.2rem .85rem; border:1px solid var(--line); border-radius:.4rem; font-size:.875rem; }
[hidden] { display:none !important; }
.end { margin:3rem 0 1rem; font-size:1.25rem; }
.notes { color:var(--soft); font-size:.875rem; }
.notes li { overflow-wrap:anywhere; }
button { font:inherit; color:var(--link); background:none; border:0; padding:.4rem 0; cursor:pointer; text-decoration:underline; text-underline-offset:.15em; }
button.main { color:var(--bg); background:var(--fg); padding:.6rem 1.25rem; border-radius:.3rem; text-decoration:none; font-weight:600; }
.ways { display:flex; flex-direction:column; gap:.75rem; margin:1.5rem 0 0; font-size:1rem; line-height:1.5; }
.ways a { display:flex; align-items:center; justify-content:center; gap:.75rem; padding:.75rem 1.25rem; color:var(--fg); border:1px solid var(--soft); border-radius:.4rem; text-decoration:none; font-weight:600; }
.ways a:hover { background:var(--line); }
.ways svg { width:1.35rem; height:1.35rem; flex:none; }
.ways p { color:var(--soft); text-align:center; margin:.25rem 0 0; }
button:focus-visible, input:focus-visible, textarea:focus-visible { outline:2px solid var(--link); outline-offset:2px; }
.actions { display:flex; flex-wrap:wrap; gap:0 1.5rem; font-size:.875rem; }
.brief { padding:.75rem 0 .5rem; }
.brief h3 { font-size:1.1rem; margin:0; }
.brief .why { margin:.15rem 0 0; }
.brief .actions { align-items:baseline; }
.brief details { margin-left:auto; min-width:0; overflow-wrap:anywhere; }
.brief details[open] { flex:1 0 100%; margin:0 0 .5rem; }
.brief summary { padding:.4rem 0; cursor:pointer; }
.brief ul { margin:.25rem 0; padding-left:1.25rem; }
section:has(.brief) h2 { margin-top:1.75rem; }
.fields label { display:block; font-weight:600; font-size:.95rem; margin-top:1.75rem; }
.fields .hint { color:var(--soft); font-size:.875rem; margin:.1rem 0 .4rem; }
.fields input, .fields textarea { width:100%; font:inherit; font-size:1rem; color:var(--fg); background:transparent; border:1px solid var(--soft); border-radius:.3rem; padding:.5rem .65rem; }
.fields textarea { resize:vertical; }
.fields button { margin-top:1.75rem; }
.change { display:flex; flex-wrap:wrap; align-items:center; gap:.25rem 1rem; }
.change input { flex:1 1 14rem; font:inherit; font-size:1rem; color:var(--fg); background:transparent; border:1px solid var(--soft); border-radius:.3rem; padding:.4rem .65rem; }
.signed-out { position:sticky; bottom:0; background:var(--bg); border-top:3px solid var(--fg); padding:.25rem 1.25rem; }
.signed-out[hidden] { display:none; }
button:disabled { opacity:.6; cursor:default; }
.problems { border-left:3px solid var(--fg); padding-left:1rem; margin:1.5rem 0; }
.topics { list-style:none; padding:0; }
.topics li { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:baseline; gap:.25rem 1.5rem; padding:.85rem 0; border-bottom:1px solid var(--line); }
.picks { display:flex; flex-wrap:wrap; gap:0 1.1rem; font-size:.9rem; margin-top:.5rem; }
.picks a { color:var(--soft); text-decoration:none; padding:.4rem 0; }
.picks a:hover, .picks [aria-current] { color:var(--fg); }
.picks [aria-current] { font-weight:600; }
.follow { align-items:center; font-size:1rem; margin-top:1rem; }
.follow a { padding:.4rem 0; }
.tip .fields label { margin-top:.35rem; }
.tip .fields button { margin:1rem 0 .35rem; }
.offers li { flex-wrap:nowrap; }
.offers button, .offers li > a { white-space:nowrap; }
.fields button + .hint { margin-top:.75rem; }
.tip { margin:2rem 0; padding:.6rem 1rem; border:1px solid var(--line); border-radius:.5rem; }
.copy { display:flex; flex-wrap:wrap; align-items:center; gap:.75rem; margin-top:.6rem; }
.copy code { font-size:.875rem; padding:.55rem .75rem; border:1px solid var(--soft); border-radius:.3rem; overflow-wrap:anywhere; -webkit-user-select:all; user-select:all; }
pre { white-space:pre-wrap; overflow-wrap:anywhere; padding:.75rem; border:1px solid var(--line); border-radius:.3rem; font-size:.875rem; }
.asks { list-style:none; padding:0; display:flex; flex-wrap:wrap; gap:.5rem; }
.asks li { padding:.45rem .85rem; background:var(--line); border-radius:1rem; }
blockquote { margin:1rem 0; padding:0 0 0 1rem; border-left:3px solid var(--line); overflow-wrap:anywhere; }
.days { display:flex; justify-content:space-between; gap:1rem; font-size:.95rem; margin-top:2rem; }
.days a { color:var(--soft); text-decoration:none; padding:.6rem 0; }
"""


def _e(value) -> str:
    return html.escape(str(value), quote=True)


def _day(value: str | None, *, weekday: bool = False) -> str:
    if not value:
        return ""
    d = datetime.fromisoformat(value).date() if "T" in value else date.fromisoformat(value)
    return (f"{d:%A}, " if weekday else "") + f"{d.day} {d:%B %Y}"


def _link(url: str, label: str) -> str:
    """A link to another site, in a new tab. Only http(s); anything else is shown as text."""
    if not url.startswith(("http://", "https://")):
        return _e(label)
    return f'<a href="{_e(url)}" target="_blank" rel="noopener noreferrer">{_e(label)}</a>'


def _site(url: str) -> str:
    return urlsplit(url).netloc.removeprefix("www.")


def _button(action: str, label: str, fields: dict[str, str] | None = None, *, main: bool = False, about: str = "") -> str:
    """``about`` follows the label for screen readers, where the same button is on every card."""
    hidden = "".join(f'<input type="hidden" name="{_e(k)}" value="{_e(v)}">' for k, v in (fields or {}).items())
    return f'<form method="post" action="{_e(action)}">{hidden}<button{" class=main" if main else ""}{f' aria-label="{_e(label + about)}"' if about else ""}>{_e(label)}</button></form>'


def _not_for_me(item: dict, fields: dict[str, str]) -> str:
    """Asks why, in a menu like those at the top."""
    hidden = "".join(f'<input type="hidden" name="{_e(k)}" value="{_e(v)}">' for k, v in fields.items())
    whys = "".join(f'<button name="why" value="{why}">{label}<small>{does}</small></button>' for why, (label, does, _) in NOT_FOR_ME.items())
    return f'<details class="menu not" name="menu"><summary>Not for me</summary><form method="post" action="/not-for-me">{hidden}{whys}</form></details>'


def _answered(item: dict, back: str, feed: FeedSpec) -> str:
    """What stands in for the buttons once a post wasn't for the reader."""
    undo = _button("/not-for-me/undo", "Undo", {"post": item["id"], "back": f"{back}#p{item['rank']}", "topic": feed.id})
    return f'<div class="answered"><p>{_e(NOT_FOR_ME[item["not_for_me"]][2].format(feed.name))}</p>{undo}</div>'


def _actions(item: dict, back: str, feed_id: str | None, topics: list[FeedSpec]) -> str:
    """Save, and Like and "Not for me" where there is a topic to answer in. Marks on a removed post can only be undone.
    ``topics`` are those that showed a saved post. With more than one, each has its own Like that names it."""
    fields = {"post": item["id"], "back": f"{back}#p{item['rank']}"}
    likes = [(feed_id, "", item["liked_at"])] if feed_id else [(t.id, f" in {t.name}" if len(topics) > 1 else "", item["topics"][t.id]) for t in topics]
    buttons = []
    for topic, where, liked in likes:
        if liked or not item["removed_at"]:
            action, label = ("/unlike", f"Liked{where}. Undo") if liked else ("/like", f"Like{where}")
            buttons.append(_button(action, label, {**fields, "topic": topic}))
    if item["saved_at"]:
        buttons.append(_button("/unsave", "Saved. Remove" if feed_id else "Remove from saved", fields))
    elif not item["removed_at"]:
        buttons.append(_button("/save", "Save", fields))
    if feed_id and not item["liked_at"] and not item["removed_at"]:
        buttons.append(_not_for_me(item, {**fields, "topic": feed_id}))
    return f'<div class="actions">{"".join(buttons)}</div>' if buttons else ""


def _label(item: dict) -> str:
    """The title, or for a post without one the start of its first line."""
    first = next((line.strip() for line in item["body"].splitlines() if line.strip()), "")
    return item["title"] or excerpt(first, LABEL_CHARS) or item["linked_title"] or _site(item["url"])


def _article(item: dict, back: str | None = None, feed: FeedSpec | None = None, by_ai: bool = True, topics: list[FeedSpec] = ()) -> str:
    """``back`` is the page to return to after pressing a button; without it there are none.
    ``feed`` is the topic whose edition this is, if it is one, and ``by_ai`` whether the model wrote its reasons.
    ``topics`` is for a saved post: those it can be liked in."""
    answered = bool(back and feed and item["not_for_me"])
    actions = "" if not back else _answered(item, back, feed) if answered else _actions(item, back, feed.id if feed else None, topics)
    anchor = f' id="p{item["rank"]}"' if back else ""
    if item["removed_at"]:
        return f'<article{anchor}><p class="meta">This post was removed by its author.</p>{actions}</article>'
    social = network(item["provider"])
    author = author_shown(item) or _site(item["url"])
    who = _link(item["author_url"], author) if item["author_url"] else _e(author)
    where = social or _site(item["url"])
    meta = " · ".join(x for x in (who, "" if where == author else _e(where), _e(_day(item["published_at"]))) if x)
    if feed:
        why = f'<p>{AI_LABEL if by_ai else ""}{_e(item["reason"])}</p>' if item["reason"] else ""
        return f'<article class="pick{" passed" if answered else ""}"{anchor}><h3>{_link(item["url"], _label(item))}</h3>{why}<div class="foot"><p class="meta">{meta}</p>{actions}</div></article>'
    parts = [f"<article{anchor}>"]
    if social:
        parts += [f"<h3>{_link(item['url'], f'{author} on {social}')}</h3>", f'<p class="meta">{meta}</p>']
        parts.append(f'<p class="body">{_e(item["body"])}</p>')
        if item["linked_url"]:
            parts.append(f"<p>Links to {_link(item['linked_url'], item['linked_title'] or _site(item['linked_url']))}</p>")
    else:
        text = excerpt(item["body"], EXCERPT_CHARS)
        parts += [f"<h3>{_link(item['url'], _label(item))}</h3>", f'<p class="meta">{meta}</p>']
        if text:
            parts.append(f'<p class="body">{_e(text)}</p>')
    parts.append(f"{actions}</article>")
    return "".join(parts)


def _source_notes(notes: dict) -> str:
    errors = notes.get("source_errors") or []
    if not errors:
        return ""
    ok = notes.get("sources_ok", 0)
    rows = "".join(f"<li>{_e(e)}</li>" for e in errors)
    return f'<details class="notes"><summary>{len(errors)} of {ok + len(errors)} sources didn’t respond properly</summary><ul>{rows}</ul></details>'


def _menu(label: str, entries: list[tuple[str, str]], current: str | None, *, last: str = "") -> str:
    """A menu of (address, name) links, with ``current`` marked. ``label`` is the HTML of its button, and ``last`` that of a row set apart at the end."""
    rows = "".join(f'<li><a href="{_e(href)}"{" aria-current=page" if href == current else ""}>{_e(name)}</a></li>' for href, name in entries)
    # Sharing a name makes the browser close one menu when another opens.
    return f'<details class="menu" name="menu"><summary{label}</summary><ul>{rows}{last}</ul></details>'


def _topic_menu(feeds: list[FeedSpec], links: dict[str, str] | None, topic: FeedSpec | None = None, current: str | None = None, title: tuple[str, str] | None = None) -> str:
    """All topics, for the top bar, and then the ones followed on the board. For ``topic``, on its own page, the button lies over the page title.
    ``title`` is the same for a followed one: its name and address. ``current`` is the ID of the topic whose page this is."""
    urls = {f.id: f"/f/{f.id}" for f in feeds} if links is None else links
    entries = [(urls[f.id], f.name) for f in feeds if f.id in urls]
    new = '<li class="new"><a href="/topics/new">+ New topic</a></li>' if links is None else ""
    if links is None:
        entries += [(f"/board/{post_id}", name) for post_id, name in FOLLOWED.get()]
    if topic:
        title = (topic.name, urls.get(topic.id))
    if title:
        # Not a heading inside the button, since some screen readers don't find headings there.
        menu = _menu(f' aria-label="{_e(title[0])}, all topics">', entries, title[1], last=new)
        return f'<div class="title"><h1 class="caret">{_e(title[0])}</h1>{menu}</div>'
    return _menu(f' class="caret{" here" if current else ""}">Editions', entries, urls.get(current), last=new) if entries or new else ""


def _shell(title: str, feeds: list[FeedSpec], current: str | None, body: str, links: dict[str, str] | None = None, script: str = "", visitor: bool = False) -> str:
    """``current`` is a feed ID, or the address of another page in the menus. ``links`` maps feed IDs to
    their pages when they aren't served by the Worker, which leaves out the rest of the site. ``visitor`` is for a page that
    readers have too, when someone without a sign-in reads it."""
    pages = install = own = ""
    if visitor:
        links = {}
        board = f'<a href="/board"{" aria-current=page" if current == "/board" else ""}>Board</a>' if HAS_BOARD.get() else ""
        pages = f'<a href="/">{APP_NAME}</a><nav aria-label="Site">{board}<a href="/sign-in">Sign in</a></nav>'
    if links is None:
        # Without use-credentials the browser asks for it without cookies and gets the Access login.
        install = '<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">'
        suggested = ("/suggested", "Suggested feeds" if HAS_BOARD.get() else "Suggested")
        # With a board, suggested feeds are in the menu next to people, or the bar would take two lines on a phone.
        main = [("/board", "Board"), ("/saved", "Saved"), ("/topics", "Topics")] if HAS_BOARD.get() else [("/saved", "Saved"), suggested, ("/topics", "Topics")]
        pages = "".join(f'<a href="{href}"{" aria-current=page" if href == current else ""}>{label}</a>' for href, label in main)
        settings = ([suggested] if HAS_BOARD.get() else []) + [("/people", "People"), ("/profile", "Profile")] + ([("/your-ai", "Connect your AI"), ("/account", "Account")] if HAS_LOGIN.get() else [])
        here = " here" if current in dict(settings) else ""
        pages = f'<nav aria-label="Site">{pages}{_menu(f' class="caret{here}">Settings', settings, current)}</nav>'
        own = f"{SIGNED_OUT}<script>{SITE_SCRIPT}</script>"
    topics = _topic_menu(feeds, links, current=next((f.id for f in feeds if f.id == current), None))
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        # Browsers take the first of these that matches.
        f'<meta name="theme-color" content="{DARK}" media="(prefers-color-scheme: dark)"><meta name="theme-color" content="{LIGHT}">'
        f'<link rel="icon" type="image/svg+xml" href="{_e(ICON_URL)}">{install}'
        f"<title>{_e(title)} · {APP_NAME}</title><style>{CSS}</style></head>"
        f'<body><div class="wrap"><header class="bar">{topics}{pages}</header><main>{body}</main></div>{own}{f"<script>{script}</script>" if script else ""}</body></html>'
    )


def render_edition(feeds: list[FeedSpec], feed: FeedSpec, edition: dict, older: str | None = None, newer: str | None = None, links: dict[str, str] | None = None, paused: bool = False, first: bool = False, ask: bool = False) -> str:
    """``first`` is whether it came out on the day of the reader's first editions, and ``ask`` whether to ask then what they know, for their profile."""
    items = edition["items"]
    back = f"/f/{feed.id}/{edition['edition_date']}" if links is None else None
    by_ai = edition["ranker"] == "llm"
    focused = [i for i in items if not i["exploratory"]]
    exploring = [i for i in items if i["exploratory"]]
    body = [_topic_menu(feeds, links, feed), f'<p class="meta">{_e(_day(edition["edition_date"], weekday=True))} · {_count(len(items))}</p>', _paused_note() if paused else ""]
    if edition["ranker"] == "keyword":
        why = "Today’s use of the ranking model ran out" if any(OUT_OF_TOKENS in p for p in edition["notes"].get("ranking_problems", [])) else "The ranking model wasn’t available"
        body.append(f'<p class="notes">{why}, so these are ordered by matching words only.</p>')
    if focused:
        body += ["<h2>On your topic</h2>", *(_article(i, back, feed, by_ai) for i in focused)]
    if exploring:
        body += ["<h2>Nearby, to explore</h2>", *(_article(i, back, feed, by_ai) for i in exploring)]
    body.append(f'<p class="end">That’s everything for {_e(_day(edition["edition_date"]))}.</p>')
    if len(items) < feed.edition_size:
        rest = "Some new posts couldn’t be ranked." if edition["notes"].get("ranking_problems") else "Nothing else was good enough to fill the rest."
        body.append(f'<p class="notes">An edition holds up to {feed.edition_size} posts. {rest}</p>')
    body.append(_source_notes(edition["notes"]))
    if first and ask:
        body.append(ABOUT_YOU)
    if first and HAS_LOGIN.get():
        body.append(YOUR_AI)
    if links is None:
        body.append(_feedback_form(feed, edition["edition_date"]))
    if older or newer:
        body.append('<nav class="days" aria-label="Other days"><span>' + (f'<a href="/f/{_e(feed.id)}/{_e(older)}">← {_e(_day(older))}</a>' if older else "")
                    + "</span><span>" + (f'<a href="/f/{_e(feed.id)}/{_e(newer)}">{_e(_day(newer))} →</a>' if newer else "") + "</span></nav>")
    return _shell(f"{feed.name}, {_day(edition['edition_date'])}", feeds, feed.id, "".join(body), links)


# Only with the first editions, and only while the profile is empty: by then people see what an answer is for. Not answering is fine, and it isn't asked again.
ABOUT_YOU = (
    '<aside class="tip"><form class="fields" method="post" action="/profile/start"><label for="knows">Want these to fit you better?</label>'
    '<p class="hint" id="knows-hint">Say what you do, or what you already know well, and you’ll get fewer introductions to it. For example: I’m a nurse, and I’ve cooked at home for ten years. '
    'Or skip this. It’s sent, word for word, to the AI model through OpenRouter each time posts are ranked, so leave out anything you’d rather not share.</p>'
    f'<textarea id="knows" name="knows" aria-describedby="knows-hint" rows=2 maxlength={MAX_PROFILE_CHARS} required></textarea><button class="main">Save</button></form></aside>'
)
# Only with the first editions: by then people know what the app is for, and it isn't in the way every day.
YOUR_AI = (
    '<aside class="tip"><p><b>Already use an AI like Claude?</b> Connect it, and you can ask it what’s in your edition, or have it make your next topic.</p>'
    '<p><a href="/your-ai">Connect your AI</a></p></aside>'
)


def _count(n: int) -> str:
    return "1 post" if n == 1 else f"{n} posts"


def _paused_note() -> str:
    more = ' or <a href="/plan">get the paid plan</a>' if HAS_PLAN.get() else ""
    return f'<p><b>This topic is paused.</b> You have more topics than your plan has, so only the first ones get new editions. <a href="/topics">Remove another one</a>{more} to go on with it.</p>'


def render_empty(feeds: list[FeedSpec], feed: FeedSpec, last_run: dict | None, building: bool = False, paused: bool = False, meanwhile: str = "") -> str:
    """``meanwhile`` is HTML with something to read while the edition is being built."""
    body = _topic_menu(feeds, None, feed)
    if paused and not building:
        return _shell(feed.name, feeds, feed.id, body + _paused_note())
    if building:
        body += f'<p>The edition is being built. It usually takes a few minutes. <a href="/f/{_e(feed.id)}">Check again</a></p>{meanwhile}'
        return _shell(feed.name, feeds, feed.id, body)
    if last_run:
        outcome = "stopped because something went wrong" if last_run["notes"].get("error") else "found nothing to show"
        body += f"<p>There’s no edition yet. The last try, on {_e(_day(last_run['edition_date']))}, {outcome}.</p>"
        body += _source_notes(last_run["notes"])
    else:
        body += "<p>There’s no edition yet. The first one appears after the next daily run, or you can build it now.</p>"
    body += _button(f"/topics/{feed.id}/build", "Build it now", main=True)
    return _shell(feed.name, feeds, feed.id, body)


def render_saved(feeds: list[FeedSpec], posts: list[dict]) -> str:
    body = "<h1>Saved</h1>"
    if posts:
        body += f'<p class="meta">{_count(len(posts))}, latest first</p>' + "".join(
            _article({**p, "rank": n}, "/saved", topics=[f for f in feeds if f.id in p["topics"]]) for n, p in enumerate(posts, 1))
    else:
        body += "<p>Nothing saved yet. Use Save under a post to keep it here.</p>"
    return _shell("Saved", feeds, "/saved", body)


def _dismissed_row(label: str, action: str, fields: dict[str, str]) -> str:
    return f'<li><span>{_e(label)}</span>{_button(action, "Bring back", fields)}</li>'


def _then(change: str, to: str = "", what: str = "") -> str:
    """Has DECIDE_SCRIPT handle a card's button, by the last part of its address: ``what`` goes to the list with the ID ``to``."""
    return f'<template data-for="{change}"{f' data-to="{to}"' if to else ""}>{what}</template>'


def _dismissed_list(rows: list[str]) -> str:
    """Always on the page, for DECIDE_SCRIPT to add to."""
    return f'<details class="notes" id="dismissed"{"" if rows else " hidden"}><summary>Dismissed</summary><ul class="topics list">{"".join(rows)}</ul></details>'


def _nothing(text: str, hidden: bool) -> str:
    return f'<p id="nothing" tabindex="-1"{" hidden" if hidden else ""}>{text}</p>'


def _gone_suggestion(s: dict, topic_name: str) -> str:
    return _dismissed_row(f"{s['title']} · {topic_name}", "/suggested/restore", {"topic": s["feed_id"], "site": s["site"]})


def _brief_foot(buttons: str, more: str, about: str) -> str:
    return f'<div class="actions">{buttons}<details class="notes"><summary aria-label="{_e(f"Details: {about}")}">Details</summary>{more}</details></div>'


def _suggestion(s: dict, topic: FeedSpec, buttons: bool) -> str:
    """Name, reason and buttons, with the rest folded away so that many fit on a phone's screen."""
    latest = f"Latest post {_day(s['latest_at'])}" if s["latest_at"] else ""
    parts = [f"<article class=\"brief\"><h3>{_link('https://' + s['site'], s['title'])}</h3>"]
    if s["reason"]:
        parts.append(f'<p class="why">{_e(s["reason"])}</p>')
    more = [f'<p>{" · ".join(x for x in (_link(s["feed_url"], s["feed_url"]), _e(latest)) if x)}</p>', f'<ul>{"".join(f"<li>{_e(t)}</li>" for t in s["recent"][:3])}</ul>']
    if s["found_in"]:
        links = ", ".join(_link(p["url"], p["title"] or f"{author_shown(p) or _site(p['url'])} on {network(p['provider']) or _site(p['url'])}") for p in s["found_in"])
        more.append(f"<p><b>Linked from:</b> {links}</p>")
    fields, about = {"topic": topic.id, "site": s["site"]}, f": {s['title']}"
    both = _button("/suggested/add", "Add", fields, about=about) + _button("/suggested/dismiss", "Dismiss", fields, about=about) if buttons else ""
    parts.append(_brief_foot(both, "".join(more), s["title"]))
    if buttons:
        parts.append(_then("add") + _then("dismiss", "dismissed", _gone_suggestion(s, topic.name)))
    return "".join(parts) + "</article>"


def render_suggestions(feeds: list[FeedSpec], pending: list[dict], dismissed: list[dict] = (), links: dict[str, str] | None = None) -> str:
    """Feeds to review, by topic. Those of removed topics are left out."""
    body = ['<h1>Suggested feeds</h1><p class="why">Found through links in posts that suited your topics. Add puts one in the topic it’s listed under.</p>']
    names = {f.id: f.name for f in feeds}
    for f in feeds:
        if mine := [s for s in pending if s["feed_id"] == f.id]:
            body += [f'<section class="review"><h2>{_e(f.name)}</h2>', *(_suggestion(s, f, links is None) for s in mine), "</section>"]
    body.append(_nothing("Nothing to review now. Each daily run looks at a few newly linked sites.", any(s["feed_id"] in names for s in pending)))
    if links is None:
        body.append(_dismissed_list([_gone_suggestion(s, names[s["feed_id"]]) for s in dismissed if s["feed_id"] in names]))
    return _shell("Suggested feeds", feeds, "/suggested", "".join(body), links, DECIDE_SCRIPT if links is None else "")


PEOPLE_SHOWN = 6  # per topic; deciding on one brings up the next


def _post_link(post: dict) -> str:
    """Where a post is. By account ID on Bluesky, since the address with the handle breaks when that changes."""
    return post_url(post["author_key"], post["id"]) if post["id"].startswith("at://") and post["author_key"] else post["url"]


def _gone_person(p: dict, topic: FeedSpec) -> str:
    return _dismissed_row(f"{p['name']} · {topic.name}", "/people/restore", {"topic": p["feed_id"], "person": p["person_key"]})


def _person(p: dict, topic: FeedSpec, buttons: bool, queued: bool = False) -> str:
    """As short as a suggested feed. ``queued`` keeps the card out of sight until another one is decided on."""
    parts = [f'<article class="brief{" queued" if queued else ""}"{" hidden" if queued else ""}>']
    if p["followed"]:  # the site may be someone else's that they write on, so don't call it theirs
        at = f': {_link(p["url"], _site(p["url"]))}' if p["url"] else ""
        parts.append(f'<h3>{_e(p["name"])}</h3>')
        more = f'<p>Writes in a feed that {_e(topic.name)} already gets{at}</p>'
    else:
        parts.append(f'<h3>{_link(p["url"], p["name"])}</h3>')
        more = "<p>On Bluesky</p>"
    if p["reason"] and p["intact"]:
        parts.append(f'<p class="why">{_e(p["reason"])}</p>')
    if p["posts"]:
        # A feed only gives a name, which two of its writers can share.
        label = f'Posts signed “{_e(p["name"])}” in this feed' if p["followed"] else "Their posts"
        rows = "".join(f'<li>{_link(_post_link(x), x["title"] or excerpt(" ".join(x["body"].split()), 140) or _site(x["url"]))}</li>' for x in p["posts"][:3])
        more += f"<p><b>{label}:</b></p><ul>{rows}</ul>"
    else:
        parts.append('<p class="why">The posts behind this suggestion are gone.</p>')
    fields, about = {"topic": topic.id, "person": p["person_key"]}, f": {p['name']}"
    first = _button("/people/unsave", "Remove from saved", fields, about=about) if p["state"] == "saved" else _button("/people/save", "Save", fields, about=about)
    parts.append(_brief_foot(first + _button("/people/dismiss", "Dismiss", fields, about=about) if buttons else "", more, p["name"]))
    if buttons:
        parts.append(_then("dismiss", "dismissed", _gone_person(p, topic)))
        if p["state"] != "saved":
            parts.append(_then("save", "saved", _person({**p, "state": "saved"}, topic, buttons)))
    return "".join(parts) + "</article>"


def _new_faces_first(people: list[dict]) -> list[dict]:
    """One new to the reader, then one whose site the topic already gets, and so on, best first."""
    count = {0: 0, 1: 0}
    order = []
    for p in people:
        order.append((count[p["followed"]], p["followed"]))
        count[p["followed"]] += 1
    return [p for _, p in sorted(zip(order, people), key=lambda x: x[0])]


def render_people(feeds: list[FeedSpec], pending: list[dict], saved: list[dict] = (), dismissed: list[dict] = (), links: dict[str, str] | None = None) -> str:
    """People to review by topic, then saved ones. Those of removed topics are left out."""
    body = ['<h1>People</h1><p class="why">Suggested because of what they post. The reader never contacts or follows anyone for you.</p>']
    names = {f.id: f for f in feeds}
    mine = {f.id: [p for p in pending if p["feed_id"] == f.id and p["spec_hash"] == f.topic_hash] for f in feeds}  # not ones from before the topic changed
    for f in feeds:
        if people := _new_faces_first(mine[f.id])[:None if links is None else PEOPLE_SHOWN]:
            cards = (_person(p, f, links is None, queued=n >= PEOPLE_SHOWN) for n, p in enumerate(people))
            body += [f'<section class="review"><h2>{_e(f.name)}</h2>', *cards, "</section>"]
    body.append(_nothing("Nobody to review now. Each daily run looks at a few more people per topic.", any(mine.values())))
    kept = [p for p in saved if p["feed_id"] in names]
    if kept or links is None:  # there for DECIDE_SCRIPT to add to
        cards = "".join(_person(p, names[p["feed_id"]], links is None) for p in kept)
        body.append(f'<section id="saved"{"" if kept else " hidden"}><h2>Saved people</h2><div class="list">{cards}</div></section>')
    if links is None:
        body.append(_dismissed_list([_gone_person(p, names[p["feed_id"]]) for p in dismissed if p["feed_id"] in names]))
    return _shell("People", feeds, "/people", "".join(body), links, DECIDE_SCRIPT if links is None else "")


def _feedback_form(topic: FeedSpec, day: str = "", comment: str = "") -> str:
    """``day`` is the edition the comment is about, if it is about one."""
    label = "What would make this edition better?" if day else "What would you change about this topic?"
    return (
        f'<form class="fields" method="post" action="/topics/{_e(topic.id)}/feedback" data-wait="Working out changes to suggest. This can take up to a minute."><input type="hidden" name="day" value="{_e(day)}">'
        f'<label for="comment">{label}</label><p class="hint" id="comment-hint">In your own words, like “too much framework news, more real deployment lessons”. '
        'You get suggested changes to the topic to accept, edit or dismiss. Your comment goes to the AI model through OpenRouter.</p>'
        f'<textarea id="comment" name="comment" aria-describedby="comment-hint" rows=2 minlength={MIN_COMMENT} maxlength={MAX_COMMENT} required>\n{_e(comment)}</textarea>'
        '<button class="main">Suggest changes</button></form>'
    )


_STOP = {"focus": "Stop looking for", "deprioritize": "Stop avoiding", "bluesky_queries": "Stop searching Bluesky for"}


def _change_text(c: dict) -> str:
    label, new = _e(label_of(c["field"])), f'<span class="new-text">{_e(c["new"])}</span>'
    if c["old"] and c["new"]:
        return f"{label}: “{_e(c['old'])}” becomes “{new}”"
    return f"{label}: add “{new}”" if c["new"] else f"{_STOP[c['field']]} “{_e(c['old'])}”"


def _decided_change(topic: FeedSpec, c: dict, state: str, day: str | None) -> str:
    """``day`` is None in a card's template, where DECIDE_SCRIPT fills it in."""
    outcome = {"accepted": "Accepted", "dismissed": "Dismissed", "undone": "Undone"}[state]
    undo = _button(f"/topics/{topic.id}/changes/{c['id']}/undo", "Undo") if state == "accepted" else ""
    return f'<li><div>{_change_text(c)}<p class="meta">{outcome} <span class="day">{_e(_day(day))}</span> · You wrote: {_e(c["comment"])}</p></div>{undo}</li>'


def _proposal(topic: FeedSpec, c: dict) -> str:
    base, label = f"/topics/{_e(topic.id)}/changes/{_e(c['id'])}", label_of(c["field"])
    if c["new"]:
        what = f"{label}: replace “{c['old']}” with" if c["old"] else f"{label}: add"
        box = f'<label for="c{_e(c["id"])}">{_e(what)}</label><input id="c{_e(c["id"])}" name="new" value="{_e(c["new"])}" maxlength=100 required>'
    else:
        box = f"<span>{_change_text(c)}</span>"
    return (
        f'<article><form class="change" method="post" action="{base}/accept">{box}<button>Accept</button></form>'
        f'<p class="why">{_e(c["why"])}</p><p class="why"><b>You wrote:</b> {_e(c["comment"])}</p>'
        f'<div class="actions">{_button(f"/topics/{topic.id}/changes/{c['id']}/dismiss", "Dismiss")}</div>'
        f'{_then("accept", "history", _decided_change(topic, c, "accepted", None))}{_then("dismiss", "history", _decided_change(topic, c, "dismissed", None))}</article>'
    )


def render_changes(feeds: list[FeedSpec], topic: FeedSpec, changes: list[dict], note: str | None = None, comment: str = "", day: str = "") -> str:
    """A topic's suggested changes to decide on, and the ones decided before. ``note`` is about what was just sent."""
    waiting = [c for c in changes if c["state"] == "pending"]
    decided = [c for c in changes if c["state"] != "pending"]
    body = [f"<h1>Changes to {_e(topic.name)}</h1>"]
    if note:
        body.append(f'<div class="problems" role="alert"><p>{_e(note)}</p></div>')
    if waiting:
        body.append('<section class="review"><h2>Suggested</h2><p>Nothing changes until you accept it. Accepted changes count from the next edition.</p>')
        body += [*(_proposal(topic, c) for c in waiting), "</section>", _nothing("Nothing left to review. Accepted changes count from the next edition.", True)]
    body.append(_feedback_form(topic, day, comment))
    rows = "".join(_decided_change(topic, c, c["state"], c["decided_at"]) for c in decided)
    body.append(f'<section id="history"{"" if decided else " hidden"}><h2>History</h2><ul class="topics list">{rows}</ul></section>')
    body.append(f'<p><a href="/f/{_e(topic.id)}">Latest edition</a> · <a href="/topics/{_e(topic.id)}/edit">Edit the topic yourself</a></p>')
    return _shell(f"Changes to {topic.name}", feeds, "/topics", "".join(body), script=DECIDE_SCRIPT)


def room_used(has: int, limit: int) -> str:
    return f"You have {has} of {limit} topics." if has <= limit else f"You have {has} topics, but your plan has room for {limit}."


def render_topics(feeds: list[FeedSpec], removed: list[FeedSpec], limit: int | None = None, paused: set[str] = frozenset(), more: int | None = None) -> str:
    """``limit`` is how many topics there can be at once, if there is one, and ``more`` how many with the paid plan, for someone who could get it."""
    full = limit is not None and len(feeds) >= limit
    body = ["<h1>Topics</h1><p>Each topic gets its own edition once a day.</p>", '<ul class="topics">']
    body += [f'<li><span>{_e(f.name)}{" (paused)" if f.id in paused else ""}</span><span class="actions"><a href="/topics/{_e(f.id)}/changes" aria-label="Changes to {_e(f.name)}">Changes</a><a href="/topics/{_e(f.id)}/edit" aria-label="Edit {_e(f.name)}">Edit</a></span></li>' for f in feeds]
    room = f"<p>{room_used(len(feeds), limit)}{' Remove one to make room for another.' if len(feeds) == limit else ''}</p>" if limit is not None else ""
    if HAS_BOARD.get():
        room += '<p>You can also subscribe to topics that others put on <a href="/board">the board</a>, or <a href="/board/mine">post yours there</a>.</p>'
    if paused:
        room += f"<p>Only the first {limit} get new editions. The others are paused until there is room for them.</p>"
    if more:
        room += f'<p><a href="/plan">Get the paid plan</a> for up to {more} topics.</p>'
    body.append(f'</ul>{room}{"" if full else '<p><a href="/topics/new">Add a topic</a></p>'}<p><a href="/agents">Changes by agents</a></p>')
    if removed:
        body.append(f'<h2>Removed</h2>{"" if limit is None else "<p>These are deleted for good 30 days after you removed them.</p>"}<ul class="topics">')
        body += [f"<li><span>{_e(f.name)}</span>{'' if full else _button(f'/topics/{f.id}/restore', 'Bring back')}</li>" for f in removed]
        body.append("</ul>")
    return _shell("Topics", feeds, "/topics", "".join(body))


def render_agent_changes(feeds: list[FeedSpec], changes: list[dict], problem: str | None = None, older: int | None = None) -> str:
    """What agents changed, latest first, each with a way back. ``older`` is how many to skip for the next page, if there is one."""
    body = ["<h1>Changes by agents</h1>", f'<p role="alert"><b>Not undone.</b> {_e(problem)}</p>' if problem else "",
            "<p>What agents connected to this reader changed in your topics, profile and suggestions in the last 90 days. Undo leaves alone what you changed since.</p>"]
    for c in changes:
        first, *rest = c["what"].split("\n")
        body.append(f'<article><p><b>{_e(first)}</b></p>' + ("<ul>" + "".join(f"<li>{_e(line)}</li>" for line in rest) + "</ul>" if rest else "")
                    + f'<p class="meta">{_e(c["created_at"][:16].replace("T", " "))} UTC{" · Undone" if c["undone_at"] else ""}</p>'
                    + (f'<div class="actions">{_button(f"/agents/{c['id']}/undo", "Undo")}</div>' if c["undoable"] else "") + "</article>")
    if not changes:
        body.append("<p>Nothing yet.</p>")
    if older:
        body.append(f'<p><a href="/agents?skip={older}">Older changes</a></p>')
    return _shell("Changes by agents", feeds, "/topics", "".join(body))


def _problems(problems: list[str] | None) -> str:
    if not problems:
        return ""
    return f'<div class="problems" role="alert"><p>Not saved yet. Please fix:</p><ul>{"".join(f"<li>{_e(p)}</li>" for p in problems)}</ul></div>'


def _field(name: str, label: str, hint: str, rows: int, value: str, required: bool = False) -> str:
    """A labeled text box, one line high when ``rows`` is 0."""
    attrs = f'id="{name}" name="{name}" aria-describedby="{name}-hint"' + (" required" if required else "")
    # A newline right after <textarea> is dropped by browsers, so one is added for them to drop.
    box = f"<textarea {attrs} rows={rows}>\n{_e(value)}</textarea>" if rows else f'<input {attrs} value="{_e(value)}">'
    return f'<label for="{name}">{label}</label><p class="hint" id="{name}-hint">{hint}</p>{box}'


def render_new_topic(feeds: list[FeedSpec], sentence: str = "", problem: str | None = None) -> str:
    """Where a topic starts: say it in a sentence, or go on to the empty form."""
    body = ["<h1>New topic</h1>"]
    if problem:
        body.append(f'<div class="problems" role="alert"><p>{_e(problem)}</p></div>')
    body.append(
        '<form class="fields" method="post" action="/topics/new/draft" data-wait="Finding feeds and drafting your topic. This can take up to a minute."><label for="sentence">What do you want to read about?</label>'
        '<p class="hint" id="sentence-hint">One sentence is enough. You get a draft to check and change, with feeds that were just tested. It can take up to a minute. Your sentence goes to the AI model through OpenRouter, and searches based on it go to Tavily, a web search. Nothing is saved here yet.</p>'
        f'<textarea id="sentence" name="sentence" aria-describedby="sentence-hint" rows=3 minlength={MIN_SENTENCE} maxlength={MAX_SENTENCE} required>\n{_e(sentence)}</textarea>'
        '<button class="main">Draft a topic</button></form><p><a href="/topics/new/form">Fill in the form yourself</a></p>'
        + ('<h2>Start from someone else’s</h2><p>Look around <a href="/board">the board</a>, where people post topics to subscribe to or copy.</p>' if HAS_BOARD.get() else "")
        + '<h2>Start from a file</h2><form class="fields" method="post" action="/topics/new/file" enctype="multipart/form-data"><label for="file">Topic file or OPML</label>'
        '<p class="hint" id="file-hint">A topic someone sent you, or the feeds exported from another feed reader. You can check and change it before it is added.</p>'
        '<input id="file" name="file" type="file" accept=".json,.opml,.xml" aria-describedby="file-hint" required><button class="main">Open the file</button></form>'
    )
    return _shell("New topic", feeds, "/topics", "".join(body))


def render_topic_form(feeds: list[FeedSpec], values: dict[str, str], topic: FeedSpec | None = None, problems: list[str] | None = None, note: str | None = None, found: list[dict] = (), feed_url: str | None = None) -> str:
    """The form for a new topic, or for ``topic``, whose RSS feed is at ``feed_url`` if it is on. ``values`` is what the boxes hold, ``note`` a line to put above them,
    and ``found`` the feeds that a draft starts with."""
    title = f"Edit {topic.name}" if topic else "New topic"
    body = [f"<h1>{_e(title)}</h1>", _problems(problems)]
    if note:
        body.append(f"<p>{_e(note)}</p>")
    if found:
        body.append('<h2>Feeds in this draft</h2><p>Each was just checked: it works, has recent posts, and seems to fit. To leave one out, delete its line under Feeds.</p><ul>')
        for f in found:
            body.append(f'<li>{_link(f["home"], f["title"])}<p class="meta">Latest: {_e(f["recent"][0])}, {_e(_day(f["latest_at"]))}</p></li>')
        body.append("</ul>")
    if topic:
        body.append("<p>Changes show up from the next edition. Ones already published stay as they are.</p>")
    body.append(f'<form class="fields" method="post" action="{f"/topics/{_e(topic.id)}" if topic else "/topics"}">')
    if topic:
        body.append(f'<input type="hidden" name="was" value="{version_of(topic)}">')
    body += [_field(*b, values.get(b.name, "en" if b.name == "language" else ""), b.name in ("name", "intention")) for b in boxes()]
    body.append(f'<button class="main">{"Save changes" if topic else "Add topic"}</button></form>')
    if topic:
        body.append("<h2>Share this topic</h2><p>The topic file holds everything on this page as it was last saved, in your words. Someone else with this app can open it as a new topic. OPML holds only the feeds, for any feed reader. Both hold each feed’s full address, so don’t send one with a private feed in it, like one you pay for.</p>")
        if private := maybe_private(topic):
            body.append(f'<p>These may be private. Check them before you share:</p><ul>{"".join(f"<li>{_e(u)}</li>" for u in private)}</ul>')
        body.append(f'<p><a href="/topics/{_e(topic.id)}/topic.json">Download the topic file</a> · <a href="/topics/{_e(topic.id)}/feeds.opml">Download the feeds as OPML</a></p>')
        if HAS_BOARD.get():
            body.append(f'<h2>On the public board</h2><p>Let anyone read this topic’s editions, subscribe to it, or make a copy. You see first what that shows. <a href="/topics/{_e(topic.id)}/post">Post it, or see how it’s doing</a></p>')
        body.append("<h2>RSS feed of the editions</h2><p>Read this topic in any feed reader. Anyone who has the address can read the feed without signing in. It holds the posts of the last 7 editions, without the reasons they were picked, without posts from feeds that look private, and with Bluesky posts only as links.</p>")
        feed = f"/topics/{topic.id}/feed"
        if feed_url:
            body.append(f'<div class="fields"><label for="feed-url">Its address</label><input id="feed-url" value="{_e(feed_url)}" readonly></div>')
            body.append(f'<div class="actions">{_button(f"{feed}/on", "Make a new address")}{_button(f"{feed}/off", "Turn the feed off")}</div><p class="meta">Either one makes this address stop working.</p>')
        else:
            body.append(_button(f"{feed}/on", "Turn the feed on"))
        body.append("<h2>Remove this topic</h2><p>It stops getting editions. Saved posts stay, and you can bring the topic back for a while." + (" If it’s on the public board, it’s taken down there, but its subscribers can still copy it for 30 days." if HAS_BOARD.get() else "") + "</p>")
        body.append(_button(f"/topics/{topic.id}/remove", "Remove topic"))
    return _shell(title, feeds, "/topics", "".join(body))


_PROFILE_HINTS = {
    "knows": "Introductions to these count for less. For example: I’ve cooked at home for ten years",
    "learning": "Clear ways in count for more. For example: new to gardening, never grown vegetables",
    "other": "For example: the kind of work you do, or how technical you like posts to be",
}


def render_profile(feeds: list[FeedSpec], values: dict[str, str], problems: list[str] | None = None, saved: bool = False) -> str:
    """The profile form. ``values`` is what the boxes hold."""
    body = [
        "<h1>Your profile</h1>",
        '<p role="status"><b>Saved.</b> It counts from the next edition.</p>' if saved else "",
        _problems(problems),
        "<p>Background that helps rank posts in all your topics. Every box is optional, and nothing is added that you didn’t write.</p>",
        "<p>What you write is sent, word for word, to the ranking model through OpenRouter each time posts or suggested feeds are ranked. "
        "OpenRouter is told to use only providers that don’t collect the data. Leave out anything you’d rather not share.</p>",
        '<form class="fields" method="post" action="/profile">',
        *(_field(k, label, f"{_PROFILE_HINTS[k]}. Up to {MAX_PROFILE_CHARS} characters.", 4, values.get(k, "")) for k, label in PROFILE_LABELS.items()),
        '<button class="main">Save profile</button></form>',
        '<p class="notes">To stop using a profile, empty the boxes and save. The old text stays in Cloudflare’s database backups for up to 30 days. <a href="/agents">Changes by agents</a></p>',
    ]
    return _shell("Your profile", feeds, "/profile", "".join(body))


def render_message(feeds: list[FeedSpec], title: str, message: str) -> str:
    return _shell(title, feeds, None, f"<h1>{_e(title)}</h1><p>{_e(message)}</p>")
