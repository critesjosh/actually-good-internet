"""The home page: what someone without a sign-in sees at the site's address, where people have a login of their own.

It opens on a computer's red eye in the dark, saying that AGI is here. Scrolling wipes that away: the letters turn out to be the
app's initials, and the eye a sunrise. It looks like seventies science fiction, and shares no styles with the reader's own pages. Like
the pages in public_pages.py it shows nothing personal and doesn't read the database. Its jokes still have to be true, so a change to
what accounts get, to what the paid plan costs or to what the site loads changes the text here too.
"""

from __future__ import annotations

from .home_fonts import FIGTREE, MICHROMA
from .limits import FREE_SUBSCRIPTIONS, FREE_TOPICS, PAID_PRICES, PAID_SUBSCRIPTIONS, PAID_TOPICS
from .page import HEADERS, _e
from .web_app import APP_NAME, ICON_URL, SOURCE_URL

NIGHT = "#0b0907"
HOME_HEADERS = {**HEADERS, "Content-Security-Policy": HEADERS["Content-Security-Policy"].replace("font-src 'self'", "font-src data:")}

CSS = f"""
@font-face {{ font-family:Michroma; src:url(data:font/woff2;base64,{MICHROMA}) format("woff2"); }}
@font-face {{ font-family:Figtree; font-weight:300 900; src:url(data:font/woff2;base64,{FIGTREE}) format("woff2"); }}
:root {{ color-scheme:light; --night:{NIGHT}; --sand:#f3e2c0; --brown:#2a1410; --orange:#e8622c; --red:#ff4a26; --sea:#12403f; }}
""" + """
* { box-sizing:border-box; }
body { margin:0; overflow-wrap:break-word; background:var(--brown); color:var(--brown); font:1.0625rem/1.5 Figtree,system-ui,sans-serif; }
h1, h2, h3, p { margin:0; }
h1, h2, .letters, .go, .full, .price, .before .say { font-family:Michroma,Figtree,system-ui,sans-serif; font-weight:400; }
a { color:inherit; text-underline-offset:.2em; }
a:focus-visible { outline:3px solid; outline-offset:3px; }
.unseen { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }

/* The two screens have the same layout, so that the letters of one lie exactly over the initials of the other, and the eye over the sun. */
.stage {
  --words:11.5rem; --size:min(14.4vw, 10svh, 5.2rem); --gap:max(0rem, (100svh - 46rem) * .3);
  --below:calc(4.1rem + var(--gap) + 3.72 * var(--size) + var(--words));  /* where the words end */
  --disc:clamp(9rem, (100svh - var(--below)) * 1.12, min(94vw, 26rem)); --disc-top:var(--below); --disc-left:calc(50% - var(--disc) / 2);
  --hills:max(3rem, (100svh - var(--below)) * .4);
}
.stage:has(.under) { --words:13rem; }
@media (max-width:24rem) { .stage:has(.under) { --words:14.5rem; } }
@media (max-width:18rem) { .stage, .stage:has(.under) { --words:20rem; } }
.before { background:var(--night); color:var(--sand); }
.after { background:var(--sand); }
.before, .after { position:relative; min-height:100svh; overflow:hidden; }
.screen { position:relative; z-index:1; max-width:29rem; margin:0 auto; padding:1.1rem 1.25rem; }
.top { height:3rem; text-align:right; }
.top a { display:inline-block; padding:.5rem 0; }
.over { position:absolute; z-index:2; inset:0 0 auto; }  /* outside .still, so that the page scrolls back to it when it gets the focus */
h1, .letters { font-size:var(--size); line-height:1.24; letter-spacing:-.06em; white-space:nowrap; margin:var(--gap) 0 0; }
.letters { color:var(--red); }
.say { margin-top:1rem; font-size:1.2rem; line-height:1.4; font-weight:700; text-wrap:balance; }
.before .say { font-size:min(1.35rem, 5.6vw); letter-spacing:-.03em; }
.disc { position:absolute; top:var(--disc-top); left:var(--disc-left); width:var(--disc); height:var(--disc); overflow:visible; }
.hills { position:absolute; inset:auto 0 0; width:100%; height:var(--hills); display:block; }
@media (min-width:60rem), (min-width:34rem) and (max-height:48rem) {  /* the picture goes beside the words, also where there is no height for it below them */
  .stage {
    --size:min(7.6vw, 12.4svh, 7rem); --gap:max(0rem, (84svh - 3.72 * var(--size) - 14.5rem) * .5);
    --disc:min(40vw, 70svh, 40rem); --disc-top:calc(50svh - var(--disc) / 2); --disc-left:calc(50% + min(24vw, 21rem) - var(--disc) / 2); --hills:16svh;
  }
  .screen { max-width:76rem; padding:1.1rem 2rem; }
  .both { max-width:min(50vw, 38rem); }
  .before .say { font-size:1.6rem; }
  .side { max-width:27rem; }
}
@media (min-height:36rem) and (min-width:12rem) and (prefers-reduced-motion:no-preference) {
  .stage { position:relative; height:200svh; }
  .after { position:sticky; top:0; height:100svh; }
  .before { position:absolute; z-index:2; inset:0 0 auto; height:100svh; clip-path:inset(0); }
  .still { position:fixed; inset:0; height:100svh; }  /* stays put while its edge, the clip above, moves up */
  .stage:has(.after a:focus-visible) .before { visibility:hidden; }  /* or the focus would be behind it */
  .stage:has(.after a:focus-visible) .over { visibility:visible; }  /* or Shift+Tab would skip its link */
}
@media (max-height:35.99rem), (max-width:11.99rem) {  /* no room for the trick, so the screens just follow each other */
  .after .screen { padding-bottom:calc(var(--hills) + 1.5rem); }
}
@media (max-height:35.99rem) and (max-width:33.99rem), (max-width:11.99rem) { .disc { display:none; } }

.go { display:block; margin-top:.9rem; padding:1.15rem 1rem; background:var(--brown); color:var(--sand); font-size:1rem; line-height:1.3; text-align:center; text-decoration:none; }
.go:hover { background:#4a261d; }
.go:focus-visible { outline-color:var(--brown); }
.under { margin-top:.9rem; }
.band { padding:3.5rem 0; }
.in { max-width:29rem; margin:0 auto; padding:0 1.25rem; }
h2 { font-size:min(7.3vw, 2.4rem); line-height:1.25; letter-spacing:-.05em; margin-bottom:1rem; }
.sea { background:var(--sea); color:var(--sand); padding-top:1.5rem; }
.sea p + p { margin-top:1rem; }
.sea .lead { font-size:1.45rem; line-height:1.35; font-weight:700; color:#f6c667; }
.sun { background:var(--orange); }
.wish { margin:0; padding:1rem 1.1rem; background:var(--brown); color:#f6c667; font-weight:700; font-size:1.15rem; line-height:1.4; }
.card { background:var(--sand); padding:1rem 1.1rem 1.1rem; }
.post { padding:.8rem 0; border-bottom:3px solid var(--orange); }
.post h3 { font-size:1.25rem; line-height:1.25; font-weight:700; }
.from { font-size:.9rem; color:#6f4030; }
.full { font-size:1.1rem; line-height:1.4; letter-spacing:-.04em; padding-top:.9rem; color:#a82a16; }
.pair > section + section { margin-top:3.5rem; }
.plans { display:grid; grid-template-columns:repeat(auto-fit, minmax(min(8rem, 100%), 1fr)); gap:.75rem; }
.price { font-size:2.4rem; line-height:1.3; letter-spacing:-.06em; }
.small { padding-top:.7rem; }
.own { background:var(--night); color:var(--sand); }
.own .lead { font-size:1.45rem; line-height:1.35; font-weight:700; color:#f6c667; }
.own .go { display:inline-block; margin-top:1.5rem; background:var(--sand); color:var(--brown); }
.own .go:hover { background:#fff; }
.own .go:focus-visible { outline-color:var(--sand); }
.own .in > * + * { margin-top:2rem; }
.own p + p { margin-top:1rem; }
.asks { list-style:none; margin:0; padding:0; display:grid; gap:.75rem; font-weight:700; font-size:1.15rem; line-height:1.4; }
.asks li { padding:.8rem 1.1rem; background:var(--red); color:var(--night); border-radius:1.3rem 1.3rem .2rem; justify-self:end; }
.links { color:var(--sand); padding:1.5rem 0 2.5rem; }
.links .in { display:flex; flex-wrap:wrap; gap:0 1.25rem; }
.links .in > * { padding:.5rem 0; }
.links span { flex:1 0 auto; max-width:100%; font-weight:700; }
@media (min-width:60rem) {
  .in { max-width:76rem; padding:0 2rem; }
  .band { padding:5rem 0; }
  .sea { padding-top:2.5rem; }
  .sea p { max-width:46rem; font-size:1.2rem; }
  .sea .lead { font-size:2rem; }
  .two { display:grid; grid-template-columns:minmax(0, 1fr) 26rem; gap:0 4rem; align-items:start; }
  .two > section + section { margin-top:0; }
  .own .lead { font-size:2rem; }
  .own .in > * + * { margin-top:0; }
  .one { max-width:44rem; }
}
"""

EYE = (
    '<svg class="disc" viewBox="0 0 344 344" aria-hidden="true"><defs><radialGradient id="eye"><stop offset="0" stop-color="#fff3b0"/><stop offset=".09" stop-color="#ffcf3f"/>'
    '<stop offset=".2" stop-color="#ff3b1d"/><stop offset=".62" stop-color="#8d0a08"/><stop offset="1" stop-color="#1c0202"/></radialGradient></defs>'
    '<circle cx="172" cy="172" r="137" fill="#17130f" stroke="#6d6458" stroke-width="5"/><circle cx="172" cy="172" r="112" fill="url(#eye)"/>'
    '<path d="M97 105q35-38 85-36" fill="none" stroke="#fff" stroke-opacity=".35" stroke-width="7" stroke-linecap="round"/></svg>'
)
SUNRISE = (
    '<svg class="disc" viewBox="0 0 344 344" aria-hidden="true">'
    + "".join(f'<circle cx="172" cy="172" r="{r}" fill="{color}"/>' for r, color in ((172, "#f6c667"), (154, "#f29a3f"), (137, "#e8622c"), (112, "#c9341f")))
    + '</svg><svg class="hills" viewBox="0 0 1000 300" preserveAspectRatio="none" aria-hidden="true"><path d="M0 150C200 60 380 90 560 140S880 130 1000 30V300H0z" fill="#1f6f6b"/>'
    '<path d="M0 230C300 120 520 260 720 250S920 190 1000 170V301H0z" fill="#12403f"/></svg>'
)

# Made up, and the page says so. Real posts would get old, and would look as if their authors recommended the site.
WISH = "Space news I can follow without a science degree. No rocket companies."
POSTS = [
    ("What a day is like on a planet with two suns", "Walks through it step by step. No math needed.", "An astronomer’s blog"),
    ("The signal that turned out to be a microwave oven", "A team debunks its own big discovery. Zero hype.", "A newsletter"),
    ("How sailors found their way before clocks", "Not quite space, but you might like it.", "A history magazine"),
]

def _plans(board: bool) -> str:
    free, paid = ((f", plus {FREE_SUBSCRIPTIONS} from the board", f", plus {PAID_SUBSCRIPTIONS} from the board") if board else ("", ""))
    return f"""
<section><h2>What it costs</h2>
<div class="plans">
<div class="card"><p class="price">$0</p><p>Up to {FREE_TOPICS} topics{free}</p></div>
<div class="card"><p class="price">${PAID_PRICES['month']}</p><p>a month, or ${PAID_PRICES['year']} a year. Up to {PAID_TOPICS} topics{paid}</p></div>
</div>
<p class="small">Sales tax may be added.</p>
"""

NOT_THAT = """
<section class="band sea"><div class="in"><h2>Not that AGI</h2>
<p class="lead">It won’t take your job. It won’t turn anyone into paperclips. It finds you up to 15 good posts a day on each topic, and then it stops.</p>
<p>There is some actual AI in it. It picks posts from blogs, newsletters, Bluesky and any sources you add, and tells you why it picked each one. It doesn’t write them. People did that.</p>
<p>No ads, no trackers, no endless scroll.</p>
</div></section>
"""


# What an agent can do is in agent_tools.py.
YOUR_AI = """
<section class="band own"><div class="in two"><div><h2>Bring your own AI</h2>
<p class="lead">Already have an AI? Put it to work here.</p>
<p>Connect an assistant like Claude, and it can read you today’s edition or set up a topic while you do something else. If you don’t like what it did to your topics, you can undo it.</p>
<a class="go" href="/your-ai">Connect your AI</a></div>
<ul class="asks"><li>“What’s in my space news today?”</li><li>“Make me a topic about sourdough.”</li><li>“Save the one about the microwave.”</li></ul>
</div></section>
"""


def _sample(board: bool) -> str:
    posts = "".join(f'<article class="post"><h3>{title}</h3><p>{note}</p><p class="from">{where}</p></article>' for title, note, where in POSTS)
    return (
        f'<section><h2>You give the orders</h2><blockquote class="wish">“{WISH}”</blockquote>'
        f'<div class="card"><p class="from">Today’s edition. Sample posts, made up by us.</p>{posts}<p class="full">That’s all. You’re free to go.</p></div>'
        + ('<p class="small">No idea what to ask for? <a href="/board">See what others are reading</a>.</p>' if board else "") + "</section>"
    )


def render_home(*, sign_ups: bool | None, plans: bool, board: bool = False) -> str:
    """``sign_ups`` is whether new accounts are being made now, or None if the login can't say, and ``plans`` whether the free and paid plans exist. ``board`` is whether there is a public board."""
    go = '<a class="go" href="/sign-up">Explore AGI</a>' if sign_ups else ""
    if sign_ups:
        under = ""
    elif sign_ups is None:
        under = '<p class="under">Making an account doesn’t work right now. That’s a fault here, not with you. Try again in a few minutes.</p>'
    else:
        under = '<p class="under">AGI isn’t taking on new people right now. If you have an account, you can still sign in.</p>'
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta name="theme-color" content="{NIGHT}"><link rel="icon" type="image/svg+xml" href="{_e(ICON_URL)}">'
        '<meta name="description" content="AGI is here, and it’s not what you thought: a short daily edition of good posts on topics you pick.">'
        f"<title>{APP_NAME}</title><style>{CSS}</style></head><body><main>"
        f'<div class="stage"><div class="before"><div class="screen over"><p class="top"><a href="/sign-in">Sign in</a></p></div>'
        f'<div class="still">{EYE}<div class="screen"><p class="top"></p><div class="both">'
        '<p class="letters" aria-hidden="true">A<br>G<br>I</p><p class="say"><span class="unseen">AGI </span>is here.<br>And it’s not what you thought…</p></div></div></div></div>'
        f'<div class="after">{SUNRISE}<div class="screen"><p class="top"></p><div class="both"><h1>Actually<br>Good<br>Internet</h1>'
        f'<div class="side"><p class="say">A short page of good posts on topics you pick, once a day. Then it lets you go.</p>{go}{under}</div></div></div></div></div>'
        f'{NOT_THAT}<div class="band sun"><div class="in pair {"two" if plans else "one"}">{_sample(board)}{f"{_plans(board)}{go}</section>" if plans else ""}</div></div>{YOUR_AI}</main>'
        f'<footer class="links"><div class="in"><span>Part of a balanced info diet</span>{'<a href="/board">Board</a>' if board else ""}<a href="/your-ai">Use your own AI</a><a href="/sign-in">Sign in</a><a href="/about">About</a><a href="/privacy">Privacy policy</a><a href="{SOURCE_URL}">Source code</a></div></footer></body></html>'
    )
