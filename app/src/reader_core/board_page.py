"""The pages of the public board. ``topics`` is None for someone without a sign-in, who can read but not follow, copy or report."""

from __future__ import annotations

from urllib.parse import urlencode

from .bluesky import post_url
from .board import COPIES_FOR, MAX_NAME, MAX_REASON, MIN_NAME, SHOWN_EDITIONS, Posted
from .board_check import NAMES
from .feeds import FeedSpec
from .limits import PAID_SUBSCRIPTIONS
from .page import AI_LABEL, FOOT, HAS_PLAN, _button, _count, _day, _e, _label, _problems, _shell, _site, _topic_menu
from .rss import RSS
from .sources import SOURCES, author_shown, network
from .text import excerpt
from .topic_file import looks_private
from .topic_form import version_of

INTRO = "Topics that people here put together, each with a new edition every day. Read one, subscribe to it, or copy it and make it yours."


def _out(url: str, label: str) -> str:
    """A link that someone else chose. Search engines are told not to count it, so posting a topic doesn't promote its links."""
    if not url.startswith(("http://", "https://")):
        return _e(label)
    return f'<a href="{_e(url)}" target="_blank" rel="noopener noreferrer nofollow ugc">{_e(label)}</a>'


def _page(title: str, topics: list[FeedSpec] | None, body: str, current: str = "/board") -> str:
    if topics is None:
        body += FOOT
    return _shell(title, topics or [], current, body, visitor=topics is None)


def _followers(n: int) -> str:
    return "1 subscriber" if n == 1 else f"{n} subscribers"


def _by(post: Posted) -> str:
    return f'by <a href="/board?{_e(urlencode({"by": post.by}))}">{_e(post.by)}</a>'


def _card(post: Posted) -> str:
    latest = f"Latest edition {_day(post.latest)}" if post.latest else ""
    meta = " · ".join(x for x in (_by(post), _e(NAMES[post.category]), _followers(post.subscribers), latest) if x)
    return f'<article class="pick"><h3><a href="/board/{_e(post.id)}">{_e(post.topic.name)}</a></h3><p>{_e(excerpt(post.topic.intention, 220))}</p><p class="meta">{meta}</p></article>'


def render_board(topics: list[FeedSpec] | None, posts: list[Posted], categories: list[str], more: bool, *, category: str = "", words: str = "", by: str = "", newest: bool = False, page: int = 1, to_review: int = 0, starters: bool = False) -> str:
    def to(**change) -> str:
        asked = {"in": category, "q": words, "by": by, "sort": "new" if newest else "", **change}
        return "/board" + (f"?{_e(urlencode(there))}" if (there := {k: v for k, v in asked.items() if v}) else "")

    def pick(href: str, label: str, here: bool) -> str:
        return f'<a href="{href}"{" aria-current=true" if here else ""}>{_e(label)}</a>'

    body = [f"<h1>{_e(f'Posted by {by}') if by else 'Board'}</h1>", "" if by else f"<p>{INTRO}</p>"]
    if to_review:
        body.append(f'<p><b><a href="/board/review">{to_review} to review</a></b></p>')
    if starters and not by:
        body.append('<p><a href="/board/starters">Starter topics</a></p>')
    if topics is not None and not by:
        body.append('<p><a href="/board/mine">Your posts and subscriptions</a></p>')
    if by:
        body.append('<p><a href="/board">The whole board</a></p>')
    elif posts or category or words:
        keep = "".join(f'<input type="hidden" name="{k}" value="{_e(v)}">' for k, v in (("in", category), ("sort", "new" if newest else "")) if v)
        body.append(f'<form class="change" role="search" action="/board">{keep}<input name="q" type="search" aria-label="Search the board" placeholder="Search the board" maxlength="100" value="{_e(words)}"><button>Search</button></form>')
        if len(categories) > 1 or category:
            body.append('<nav class="picks" aria-label="Categories">' + pick(to(**{"in": ""}), "All", not category) + "".join(pick(to(**{"in": c}), NAMES[c], c == category) for c in categories) + "</nav>")
        body.append('<nav class="picks" aria-label="Order">' + pick(to(sort=""), "Most subscribed", not newest) + pick(to(sort="new"), "Newest", newest) + "</nav>")
    body += [_card(p) for p in posts]
    if not posts:
        nothing = "Nothing here." if page > 1 or by else "Nothing on the board fits that." if category or words else "Nothing has been posted yet."
        body.append(f'<p>{nothing}{" You could be the first: post one of yours from its page under <a href=/topics>Topics</a>." if topics is not None and not (category or words or by) else ""}</p>')
    if page > 1 or more:
        body.append('<nav class="days" aria-label="Pages"><span>' + (f'<a href="{to(page=page - 1 if page > 2 else "")}">← Back</a>' if page > 1 else "") + "</span><span>" + (f'<a href="{to(page=page + 1)}">More →</a>' if more else "") + "</span></nav>")
    return _page(f"Posted by {by}" if by else "Board", topics, "".join(body))


def _article(item: dict, back: str | None) -> str:
    """A post in an edition on the board. One from a social network is only a link, since its author may not want it shown elsewhere."""
    if item["removed_at"]:
        return '<article class="pick"><p class="meta">This post was removed by its author.</p></article>'
    social, site = network(item["provider"]), _site(item["url"])
    author = author_shown(item) or site
    url = post_url(item["author_key"], item["id"]) if item["id"].startswith("at://") and item["author_key"] else item["url"]
    title = f"{author} on {social}" if social else _label(item)
    meta = " · ".join(x for x in ("" if social else _e(author), "" if social or author == site else _e(site), _e(_day(item["published_at"]))) if x)
    why = f'<p>{AI_LABEL if item["by_ai"] else ""}{_e(item["reason"])}</p>' if item["reason"] else ""
    save = ""
    if back:
        fields = {"post": item["id"], "back": f"{back}#p{item['rank']}"}
        save = f'<div class="actions">{_button("/unsave", "Saved. Remove", fields) if item["saved_at"] else _button("/save", "Save", fields)}</div>'
    return f'<article class="pick" id="p{item["rank"]}"><h3>{_out(url, title)}</h3>{why}<div class="foot"><p class="meta">{meta}</p>{save}</div></article>'


def _edition(post: Posted, edition: dict | None, back: bool, address: str) -> str:
    if edition is None:
        return "<p>There’s no edition to show yet.</p>"
    day = edition["edition_date"]
    items = [{**i, "by_ai": edition["ranker"] == "llm"} for i in edition["items"]]
    groups = [("On the topic", [i for i in items if not i["exploratory"]]), ("Nearby, to explore", [i for i in items if i["exploratory"]])]
    body = [f'<p class="meta">Edition of {_e(_day(day, weekday=True))} · {_count(len(items))}</p>']
    if edition["ranker"] == "keyword":
        body.append('<p class="notes">The ranking model wasn’t available, so these are ordered by matching words only.</p>')
    for title, group in groups:
        if group:
            body += [f"<h2>{title}</h2>", *(_article(i, f"{address}/{day}" if back else None) for i in group)]
    body.append(f'<p class="end">That’s everything for {_e(_day(day))}.</p>')
    if edition["older"] or edition["newer"]:
        body.append('<nav class="days" aria-label="Other days"><span>' + (f'<a href="{address}/{edition["older"]}">← {_e(_day(edition["older"]))}</a>' if edition["older"] else "")
                    + "</span><span>" + (f'<a href="{address}/{edition["newer"]}">{_e(_day(edition["newer"]))} →</a>' if edition["newer"] else "") + "</span></nav>")
    return "".join(body)


def _recipe(topic: FeedSpec) -> str:
    """What a topic is made of. Everything here is public once it is posted."""
    parts = []
    for label, lines in (("Looks for", topic.focus), ("Avoids", topic.deprioritize)):
        if lines:
            parts.append(f"<p><b>{label}:</b> {_e(', '.join(lines))}</p>")
    for kind in SOURCES.values():
        if listed := topic.listed(kind.name):
            parts.append(f"<p><b>{_e(kind.label)}:</b></p><ul>" + "".join(f"<li>{_out(v, v) if kind is RSS else _e(v)}</li>" for v in listed) + "</ul>")
    return "".join(parts)


def render_posted(topics: list[FeedSpec] | None, post: Posted, edition: dict | None, *, follows: bool = False, mine: bool = False, owner: bool = False) -> str:
    """One topic of the board with an edition."""
    address = f"/board/{_e(post.id)}"
    title = _topic_menu(topics, None, title=(post.topic.name, address)) if topics is not None and follows else f"<h1>{_e(post.topic.name)}</h1>"
    body = [title, f"<p>{_e(post.topic.intention)}</p>",
            f'<p class="meta">Posted {_by(post)} · <a href="/board?in={post.category}">{_e(NAMES[post.category])}</a> · {_followers(post.subscribers)}</p>']
    if topics is None:
        body.append('<p><a href="/sign-up">Create a free account</a> to subscribe to this topic or make your own copy, or <a href="/sign-in">sign in</a> if you have one.</p>')
    elif mine:
        body.append(f'<p>This is your topic, as others see it. <a href="/topics/{_e(post.feed_id)}/post">Your post</a></p>')
    else:
        first = _button(f"{address}/unsubscribe", "Subscribed. Unsubscribe") if follows else _button(f"{address}/subscribe", "Subscribe", main=True)
        body.append(f'<div class="actions follow">{first}<a href="{address}/copy">Make my own copy</a></div>')
    body.append(_edition(post, edition, follows, address))
    body.append(f'<h2>How it’s made</h2><details class="notes"><summary>What it looks for, and where</summary>{_recipe(post.topic)}</details>')
    if owner and not mine:
        body.append(f'<div class="actions">{_button("/board/review/refuse", "Take off the board", {"post": post.id})}</div>')
    elif topics is not None and not mine:
        body.append(f'<p class="notes"><a href="{address}/report">Report this topic</a></p>')
    return _page(post.topic.name, topics, "".join(body))


def render_not_posted(topics: list[FeedSpec] | None, message: str = "This topic isn’t on the board. It may have been taken down.") -> str:
    return _page("Not on the board", topics, f'<h1>Not on the board</h1><p>{_e(message)}</p><p><a href="/board">See the board</a></p>')


def render_no_room(topics: list[FeedSpec], limit: int) -> str:
    more = f'<p>Or <a href="/plan">see the paid plan</a>, which has up to {PAID_SUBSCRIPTIONS}.</p>' if HAS_PLAN.get() and limit < PAID_SUBSCRIPTIONS else ""
    return _page("No room for another subscription", topics, f'<h1>No room for another subscription</h1><p>You can have {limit} at once. <a href="/board/mine">Unsubscribe from one</a> first.</p>{more}')


def render_report(topics: list[FeedSpec], post: Posted, problem: str = "", sent: bool = False) -> str:
    name = _e(post.topic.name)
    if sent:
        return _page("Reported", topics, f'<h1>Thank you</h1><p>Your report about “{name}” is in. Whoever runs this site will look at it.</p><p><a href="/board">Back to the board</a></p>')
    return _page("Report a topic", topics, (
        f'<h1>Report “{name}”</h1>' + (f'<div class="problems" role="alert"><p>{_e(problem)}</p></div>' if problem else "")
        + f'<form class="fields" method="post" action="/board/{_e(post.id)}/report"><label for="reason">What’s wrong with it?</label>'
        '<p class="hint" id="reason-hint">Such as spam, hate, or someone’s private details. Whoever posted it isn’t told who reported it.</p>'
        f'<textarea id="reason" name="reason" aria-describedby="reason-hint" rows=3 maxlength={MAX_REASON} required></textarea><button class="main">Send report</button></form>'))


# --- posting ---


def _name_field(name: str) -> str:
    return (
        f'<label for="name">Your name on the board</label><p class="hint" id="name-hint">Your real name or a made-up one, {MIN_NAME} to {MAX_NAME} characters. It’s shown with everything you post. It isn’t used to sign in, and you can change it.</p>'
        f'<input id="name" name="name" aria-describedby="name-hint" autocomplete="nickname" maxlength="{MAX_NAME}" required value="{_e(name)}">'
    )


def render_post(topics: list[FeedSpec], topic: FeedSpec, post: Posted | None, name: str, *, blocked: bool = False, has_edition: bool = True, has_profile: bool = False, private: list[str] = (), problems: list[str] | None = None) -> str:
    """Where someone posts a topic of theirs, and sees how it is doing."""
    title, form = f"Post “{topic.name}”", f"/topics/{_e(topic.id)}/post"
    back = f'<p><a href="/topics/{_e(topic.id)}/edit">Edit the topic</a></p>'
    body = [f"<h1>{_e(title)}</h1>", _problems(problems)]
    if post and post.state == "refused" or blocked:
        body.append("<p>Whoever runs this site took this topic off the board, so it can’t be posted again.</p>" if post and post.state == "refused" else "<p>You can’t post topics to the board any more.</p>")
        return _page(title, topics, "".join(body) + back)
    if post and post.state in ("live", "waiting"):
        if post.live:
            body.append(f'<p><b>It’s on the board.</b> <a href="/board/{_e(post.id)}">See it as others do</a></p><p class="meta">{_followers(post.subscribers)} · Posted as {_e(post.by)}. <a href="/board/name">Change your name</a></p>')
        else:
            body.append("<p><b>It isn’t on the board yet.</b> The automatic check wasn’t sure about it, or people reported it, so whoever runs this site will look at it first.</p>")
        if post.checked != version_of(topic):
            body.append("<p>You changed the topic since it was checked. It’s checked again before the next edition, and the board shows it as it was until then.</p>")
        body.append(
            f'<h2>Take it down</h2><form method="post" action="{form}/off"><p>It leaves the board at once. You keep the topic, and you can post it again.</p>'
            f'<p><label><input type="checkbox" name="copies" value="yes" checked> Let its subscribers make a copy for {COPIES_FOR.days} days</label></p><button class="main">Take it down</button></form>')
        return _page(title, topics, "".join(body) + back)
    if post and post.why:
        body.append(f'<div class="problems"><p><b>It was taken off the board.</b> {_e(post.why)}</p></div>')
    if private:
        body.append(f'<p>This topic can’t be posted, because these feeds look private, like ones you pay for. Take them out first:</p><ul>{"".join(f"<li>{_e(u)}</li>" for u in private)}</ul>')
        return _page(title, topics, "".join(body) + back)
    if not has_edition:
        body.append(f'<p>A topic needs an edition before it can be posted, so that people have something to read. <a href="/f/{_e(topic.id)}">Build one now</a>, or come back after the next daily run.</p>')
        return _page(title, topics, "".join(body) + back)
    profile = " <b>You have a profile, and a note can give away something from it.</b> Read your last few editions before you post." if has_profile else ""
    body.append(
        "<p>Anyone can then read this topic, also without an account, and search engines may list it. People can subscribe to it, or copy it and change their copy.</p>"
        f"<h2>What others will see</h2><ul><li>Its last {SHOWN_EDITIONS} editions and every new one, with the AI’s notes on why each post was picked. What you liked or marked as not for you helps to pick the posts, so a note can hint at it.{profile}</li>"
        "<li>The name you pick below, but never your email address, your profile itself, or lists of what you liked, saved or marked as not for you.</li>"
        f"<li>What you wrote about the topic, and its sources:</li></ul><blockquote><p><b>{_e(topic.name)}</b></p><p>{_e(topic.intention)}</p>{_recipe(topic)}</blockquote>"
        f'<form class="fields" method="post" action="{form}" data-wait="Checking your topic. This can take up to a minute."><input type="hidden" name="was" value="{version_of(topic)}">{_name_field(name)}'
        '<p class="hint">An AI model checks each topic first, through OpenRouter. It gets the topic, your name here and its latest posts. If it isn’t sure, whoever runs this site looks before the topic goes up.</p>'
        '<button class="main">Post to the board</button></form>')
    return _page(title, topics, "".join(body) + back)


def render_name(topics: list[FeedSpec], name: str, problem: str = "") -> str:
    return _page("Your name on the board", topics, (
        "<h1>Your name on the board</h1>" + (f'<div class="problems" role="alert"><p>{_e(problem)}</p></div>' if problem else "")
        + f'<form class="fields" method="post" action="/board/name" data-wait="Checking the name.">{_name_field(name)}'
        '<p class="hint">An AI model checks the name first, through OpenRouter. The change shows at once on everything you posted.</p><button class="main">Save name</button></form>'))


_STATES = {"live": "On the board", "waiting": "Waiting for a look", "down": "Not on the board", "refused": "Taken off the board"}


def render_mine(topics: list[FeedSpec], states: dict[str, str], subscriptions: list[tuple[str, Posted | None]], limit: int | None) -> str:
    """What someone posted and follows."""
    body = ['<h1>Your posts and subscriptions</h1><h2>Subscriptions</h2><p class="meta">', f"{len(subscriptions)} of {limit}" if limit is not None else str(len(subscriptions)), '</p><ul class="topics">']
    for post_id, post in subscriptions:
        if post and post.live and not post.blocked:
            what = f'<a href="/board/{_e(post_id)}">{_e(post.topic.name)}</a>'
        elif post and post.can_copy:
            what = f'{_e(post.approved.name)}<br><span class="meta">Its poster took it down. <a href="/board/{_e(post_id)}/copy">Make my own copy</a> to go on with it.</span>'
        elif post and post.state == "waiting" and post.approved and not post.blocked:
            what = f'{_e(post.approved.name)}<br><span class="meta">Not on the board right now. It may come back.</span>'
        else:
            what = '<span class="meta">A topic that is no longer on the board</span>'
        body.append(f'<li><span>{what}</span>{_button(f"/board/{post_id}/unsubscribe", "Unsubscribe")}</li>')
    body.append("</ul>")
    if not subscriptions:
        body.append('<p>None yet. <a href="/board">Look around the board</a></p>')
    body.append('<h2>Your topics</h2><ul class="topics">' + "".join(
        f'<li><span>{_e(t.name)}{f"<br><span class=meta>{_STATES[states[t.id]]}</span>" if t.id in states else ""}</span><a href="/topics/{_e(t.id)}/post" aria-label="{"Your post" if t.id in states else "Post"}: {_e(t.name)}">{"Your post" if t.id in states else "Post it"}</a></li>' for t in topics) + "</ul>")
    if not topics:
        body.append('<p>You have no topics of your own yet. <a href="/topics/new">Add one</a></p>')
    return _page("Your posts and subscriptions", topics, "".join(body))


# --- for the owner of the reader ---


def render_review(topics: list[FeedSpec], waiting: list[tuple[Posted, list[str]]], refused: list[Posted]) -> str:
    body = ["<h1>Review the board</h1><p>Topics that the AI check wasn’t sure about, and ones that people reported.</p>"]
    for post, reports in waiting:
        t, fields = post.topic, {"post": post.id}
        said = "".join(f"<li>{_e(r) or '(by someone who deleted their account)'}</li>" for r in reports)
        private = [u for u in t.listed(RSS.name) if looks_private(u)] if t else []
        body.append(
            f'<article><h3>{_e(t.name)}</h3><p class="meta">by {_e(post.by)} · {_e(NAMES[post.category])} · {_followers(post.subscribers)} · {"On the board now" if post.live else "Hidden until you decide"}</p>'
            f'<p>{_e(t.intention)}</p>' + (f'<p class="why"><b>Why it’s here:</b> {_e(post.why)}</p>' if post.why else "") + (f'<p class="why"><b>Reported:</b></p><ul class="why">{said}</ul>' if said else "")
            + f'<details class="notes" open><summary>What it looks for, and where</summary>{_recipe(t)}</details>' + (f'<p class="notes">These feeds look private: {_e(", ".join(private))}</p>' if private else "")
            + f'<p class="notes"><a href="/board/review/{_e(post.id)}">See its latest edition</a></p>'
            f'<div class="actions">{_button("/board/review/approve", "Keep it" if post.live else "Put it on the board", {**fields, "seen": version_of(t)})}{_button("/board/review/refuse", "Take it off" if post.live else "Refuse", fields)}{_button("/board/review/block", "Refuse, and block the poster", fields)}</div></article>')
    if not waiting:
        body.append("<p>Nothing to review.</p>")
    if refused:
        body.append('<h2>Taken off</h2><ul class="topics">' + "".join(
            f'<li><span>{_e(p.topic.name)}<br><span class="meta">by {_e(p.by)}{" · blocked" if p.blocked else ""}</span></span>{_button("/board/review/approve", "Put it back" + (" and unblock" if p.blocked else ""), {"post": p.id, "seen": version_of(p.topic)})}</li>' for p in refused if p.topic) + "</ul>")
    return _page("Review the board", topics, "".join(body))


def render_review_edition(topics: list[FeedSpec], post: Posted, edition: dict | None) -> str:
    items = "".join(_article({**i, "by_ai": edition["ranker"] == "llm"}, None) for i in edition["items"]) if edition else "<p>No edition yet.</p>"
    return _page("Review the board", topics, f'<h1>{_e(post.topic.name)}</h1><p><a href="/board/review">Back to the review</a></p>{items}')
