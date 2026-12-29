"""The pages that take a new reader from its first deploy to its first topic."""

from __future__ import annotations

from urllib.parse import quote

from .feeds import FeedSpec
from .page import _button, _e, _link, _shell
from .setup import EXAMPLES, SERVICES, Result
from .source_type import Settings
from .web_app import APP_NAME

GUIDE = "The setup guide is README.md in your copy of the code."


def _before_sign_in(title: str, body: str) -> str:
    return _shell(title, [], None, f"<h1>{title}</h1>{body}", links={})  # no menus, since nothing opens yet


def render_no_tables() -> str:
    """Seen when the deploy put the code up but couldn't create the tables."""
    return _before_sign_in("The database isn’t ready", (
        "<p>The reader is running, but it can’t read its database tables. Most likely the deploy wasn’t allowed to create them.</p>"
        "<ol><li>In Cloudflare, open <b>My Profile &gt; API Tokens</b> and edit the token that builds this Worker.</li>"
        "<li>Add the permission <b>Account &gt; D1 &gt; Edit</b> and save.</li>"
        "<li>Open <b>Workers &amp; Pages</b>, this Worker, then its latest build, and select <b>Retry build</b>.</li>"
        "<li>Reload this page.</li></ol>"
        f"<p>{GUIDE}</p>"))


def render_turn_on_access() -> str:
    """The only page someone sees who isn't signed in, so it says nothing about whose reader it is."""
    return _before_sign_in("Turn on the sign-in", (
        f"<p>This is {APP_NAME}, a private reader. It stays closed until Cloudflare Access guards it. If it’s yours:</p>"
        "<ol><li>In Cloudflare, open <b>Workers &amp; Pages</b>, then this Worker, then its <b>Access</b> tab. "
        "The first time, Cloudflare asks you to set up Zero Trust. The free plan is enough.</li>"
        "<li>Select <b>Protect this Worker behind Access</b>, then <b>All traffic</b>.</li>"
        "<li>Under <b>Authentication policy</b>, let in only your own email address.</li>"
        "<li>Select <b>Apply Access</b>, wait a minute, then reload this page and sign in.</li></ol>"
        f"<p>{GUIDE}</p>"))


def render_claim() -> str:
    return _before_sign_in("You’re signed in", (
        "<p>Cloudflare Access is on. Before you open the reader, check that its policy lets in only you: "
        "everyone it lets in can read and change everything here.</p>"
        "<p>From now on, the reader accepts only this sign-in.</p>"
        + _button("/setup/sign-in", "Open my reader", main=True)))


def _service(service, settings: Settings, result: Result | None) -> str:
    missing = service.missing(settings)
    if result:
        state = f"<b>{'Works' if result.works else 'Needs attention'}.</b>" + ("" if result.works else f" {_e(result.message)}")
    elif not missing:
        state = "<b>Set</b>, not checked yet."
    else:
        state = f"<b>{'Missing' if service.required else 'Not set'}.</b> Add {' and '.join(f'<code>{s}</code>' for s in missing)}."
    return (f"<article><h3>{_e(service.name)}{'' if service.required else ' (optional)'}</h3><p>{_e(service.use)} {_link(service.url, 'Get it here')}.</p>"
            f'<p role="status">{state}</p></article>')


def render_setup(topics: list[FeedSpec], settings: Settings, results: dict[str, Result] | None = None) -> str:
    results = results or {}
    body = [f"<h1>Set up {APP_NAME}</h1><p>The sign-in is on. Two steps are left.</p><h2>1. Check your keys</h2>"]
    body += [_service(s, settings, results.get(s.name)) for s in SERVICES]
    if any(s.missing(settings) or (s.name in results and not results[s.name].works) for s in SERVICES):
        body.append("<p>To add or change one, open this Worker in Cloudflare, then <b>Settings &gt; Variables and Secrets</b>. Add it as a <b>Secret</b>, select <b>Deploy</b>, then come back here.</p>")
    if any(not s.missing(settings) for s in SERVICES):
        body.append(_button("/setup/check", "Check the keys", main=True))
    body.append("<h2>2. Pick your topics</h2>")
    if topics:
        body.append(f'<p>You have {len(topics)}. <a href="/">Open your reader</a>, or <a href="/topics/new">add another</a>.</p>')
    else:
        body.append('<p>Each topic gets its own edition once a day. <a href="/topics/new">Say what you want to read about</a>, and the reader drafts a topic with feeds for it.</p>')
        body.append("<p>Or start from an example, and change the sentence to suit you:</p><ul>")
        body += [f'<li><a href="/topics/new?example={quote(name)}">{_e(name)}</a></li>' for name in EXAMPLES]
        body.append("</ul>")
    return _shell("Setup", topics, None, "".join(body))
