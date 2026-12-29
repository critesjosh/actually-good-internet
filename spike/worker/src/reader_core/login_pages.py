"""The pages to sign up, sign in, connect an agent and look after one's login."""

from __future__ import annotations

from urllib.parse import quote

from .feeds import FeedSpec
from .login import Person
from .page import HAS_POLICY, HEADERS, _button, _day, _e, _shell
from .web_app import APP_NAME

PROVIDERS = {"google": "Google", "github": "GitHub"}
MIN_PASSWORD, MAX_PASSWORD = 10, 128
PASSWORD_HINT = f"At least {MIN_PASSWORD} characters."

# Cloudflare Turnstile. It puts its answer into the form as a field of its own.
BOT_CHECK_FIELD = "cf-turnstile-response"
BOT_CHECK_SITE = "https://challenges.cloudflare.com"
# For the pages with the check: its script may run, in a frame of its own.
BOT_CHECK_HEADERS = {**HEADERS, "Content-Security-Policy": HEADERS["Content-Security-Policy"].replace("script-src", f"script-src {BOT_CHECK_SITE}") + f"; frame-src {BOT_CHECK_SITE}"}

# What the login says went wrong, in the words of the pages.
PROBLEMS = {
    "TOO_MANY": "That’s too many tries. Wait a minute, then try again.",
    "TOO_MANY_GUESSES": "There were too many wrong passwords for that address. Wait an hour, or choose “Forgot your password?” to get in with a new one from this browser.",
    "MISSING_RESPONSE": "The check that you’re not a bot wasn’t finished. Wait for it, then send the form again.",
    "VERIFICATION_FAILED": "The check that you’re not a bot didn’t work out. Try again.",
    "INVALID_EMAIL": "That isn’t an email address.",
    "VALIDATION_ERROR": "That isn’t an email address.",
    "INVALID_EMAIL_OR_PASSWORD": "That email address and password don’t go together.",
    "PASSWORD_TOO_SHORT": PASSWORD_HINT,
    "PASSWORD_TOO_LONG": f"A password can have {MAX_PASSWORD} characters at most.",
    "INVALID_TOKEN": "That link has been used or is too old. Ask for a new one.",
    "ACCOUNT_NOT_LINKED": "There is an account with that address already, but nobody has confirmed the address yet. Choose “Forgot your password?” to make it yours.",
    "ADDRESS_NOT_CONFIRMED": "Your email address isn’t confirmed there yet. Confirm it there first, or create an account here.",
    "SIGN_UPS_CLOSED": "There is no account for you yet, and new ones aren’t being made right now. Try again another time.",
    "ACCESS_DENIED": "You didn’t finish signing in there.",
    "INVALID_SIGNATURE": "That took too long. Start again from your agent.",
}


def problem_of(code: str) -> str:
    return PROBLEMS.get(code.upper(), "That didn’t work. Try again.") if code else ""


def _page(title: str, body: str, problem: str = "", note: str = "") -> str:
    said = f'<p role="alert"><b>{_e(problem)}</b></p>' if problem else ""
    said += f'<p role="status">{_e(note)}</p>' if note else ""
    policy = '<p class="notes"><a href="/about">About</a> · <a href="/privacy">Privacy policy</a></p>' if HAS_POLICY.get() else ""
    return _shell(title, [], None, f"<h1>{title}</h1>{said}{body}{policy}", links={})  # no menus, since nothing opens yet


def _box(name: str, label: str, kind: str = "text", *, fill: str, hint: str = "", value: str = "", attrs: str = "") -> str:
    """``fill`` tells the browser and password managers what belongs here."""
    said = f'<p class="hint" id="{name}-hint">{hint}</p>' if hint else ""
    described = f' aria-describedby="{name}-hint"' if hint else ""
    shown = f' value="{_e(value)}"' if value else ""
    return f'<label for="{name}">{label}</label>{said}<input id="{name}" name="{name}" type="{kind}" autocomplete="{fill}" autocapitalize="none" spellcheck="false" required{described}{shown}{attrs}>'


def _new_password() -> str:
    return _box("password", "Password", "password", fill="new-password", hint=PASSWORD_HINT, attrs=f' minlength="{MIN_PASSWORD}" maxlength="{MAX_PASSWORD}"')


def _form(action: str, fields: str, button: str, **hidden: str) -> str:
    kept = "".join(f'<input type="hidden" name="{k}" value="{_e(v)}">' for k, v in hidden.items() if v)
    return f'<form class="fields" method="post" action="{action}">{kept}{fields}<button class="main">{button}</button></form>'


def _bot_check(site_key: str | None) -> str:
    if not site_key:
        return ""
    return (f'<div class="cf-turnstile" style="margin-top:1.25rem" data-sitekey="{_e(site_key)}" data-action="email"></div><script src="{BOT_CHECK_SITE}/turnstile/v0/api.js" async defer></script>'
            "<noscript><p>This form checks that you’re not a bot, which needs JavaScript.</p></noscript>")


# Each provider's own logo, drawn in the page: the pages load no pictures from elsewhere.
LOGOS = {
    "google": '<svg viewBox="0 0 48 48" aria-hidden="true">'
    '<path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>'
    '<path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>'
    '<path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>'
    '<path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg>',
    "github": '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>',
}


def _continue_with(providers: list[str], flow: str = "") -> str:
    """The ways to get in without a password. They also make an account for someone who has none."""
    kept = f"?flow={quote(flow, safe='')}" if flow else ""
    ways = "".join(f'<a href="/sign-in/{p}{kept}">{LOGOS.get(p, "")}Continue with {PROVIDERS[p]}</a>' for p in providers if p in PROVIDERS)
    return f'<div class="ways">{ways}<p>or</p></div>' if ways else ""


def _other_page(path: str, text: str, flow: str) -> str:
    """The link between signing in and signing up, which keeps what an agent asked for."""
    return f'<a href="{path}{_e("?" + flow) if flow else ""}">{text}</a>'


def render_sign_in(providers: list[str], flow: str = "", email: str = "", problem: str = "", note: str = "") -> str:
    """``flow`` is what an agent asked for, if one sent the person here."""
    body = "<p>Your agent will be connected once you’ve signed in and said yes.</p>" if flow else ""
    body += _continue_with(providers, flow)
    body += _form("/sign-in", _box("email", "Email", "email", fill="username", value=email) + _box("password", "Password", "password", fill="current-password"), "Sign in", flow=flow)
    return _page("Sign in", f'{body}<p><a href="/forgot">Forgot your password?</a></p><p>New here? {_other_page("/sign-up", "Create an account", flow)}</p>', problem, note)


def render_sign_up(site_key: str | None = None, providers: list[str] = [], flow: str = "", email: str = "", problem: str = "") -> str:
    fields = _box("email", "Email", "email", fill="email", value=email) + _bot_check(site_key)
    return _page("Create an account", _continue_with(providers, flow) + "<p>We’ll send you a link to choose a password.</p>" + _form("/sign-up", fields, "Send the link", flow=flow) + f'<p>Have one already? {_other_page("/sign-in", "Sign in", flow)}</p>', problem)


def render_sign_up_closed() -> str:
    return _page("No new accounts right now", '<p>Signing up is closed for the moment. Try again another time.</p><p>Have an account already? <a href="/sign-in">Sign in</a></p>')


def render_check_mail(email: str) -> str:
    return _page("Check your email", (
        f"<p>We sent a link to <b>{_e(email)}</b>. Open it within an hour to choose your password.</p>"
        '<p>Nothing there? Look in your spam folder, or <a href="/forgot">get another link</a>. We send one person at most 5 an hour.</p>'))


def render_forgot(site_key: str | None = None, problem: str = "") -> str:
    return _page("Choose a new password", "<p>We’ll send you a link for it.</p>" + _form("/forgot", _box("email", "Email", "email", fill="email") + _bot_check(site_key), "Send the link"), problem)


def render_forgot_sent() -> str:
    return _page("Check your email", "<p>If that address has an account, a link is on its way. It works for an hour. We send one person at most 5 an hour.</p>")


def render_reset(token: str, problem: str = "") -> str:
    if not token:
        return _page("Choose a new password", '<p><a href="/forgot">Send me a new link</a></p>', problem or PROBLEMS["INVALID_TOKEN"])
    return _page("Choose a password", "<p>If you had one before, this replaces it, signs you out everywhere, disconnects your agents and unlinks Google and GitHub. You can sign in with those again afterwards.</p>" + _form("/reset", _new_password(), "Save", token=token), problem)


def render_connect(person: Person, name: str, places: list[str], flow: str) -> str:
    """Anyone can register an agent under any name, so the page says where the answer can go too. One yes is for all of its places."""
    where = " or ".join(f"<b>{_e(p)}</b>" for p in places)
    more = '<p role="alert">That is more than one place. Say yes only if you trust all of them.</p>' if len(places) > 1 else ""
    return _page("Connect an agent?", (
        f"<p><b>{_e(name or 'An agent without a name')}</b> wants to use your reader. That is the name it gave itself. Your answer goes to {where}.</p>{more}"
        "<p>It could read your topics, editions, saved posts and profile, and change or build topics. You can see and undo what it changes under Topics.</p>"
        "<p>Say yes only if you just started this yourself.</p>"
        f"{_button('/connect', 'Connect', {'flow': flow, 'answer': 'yes'}, main=True)}{_button('/connect', 'Don’t connect', {'flow': flow, 'answer': 'no'})}"
        f'<p class="notes">You’re signed in as {_e(person.email)}.</p>'))


def render_go_on(url: str) -> str:
    """Back to the agent. As a page, since browsers don't let a form here lead to another site."""
    return _page("Going back to your agent", f'<p>If nothing happens, <a href="{_e(url)}">go on by hand</a>. You can close this page after that.</p><meta http-equiv="refresh" content="0; url={_e(url)}">')


def render_moved(url: str) -> str:
    return _page("The site has a new address", f'<p>If nothing happens, <a href="{_e(url)}">go on there</a>.</p><meta http-equiv="refresh" content="0; url={_e(url)}">')


def render_signed_out() -> str:
    """Instead of the sign-in page itself, since what was typed may still be there on going back."""
    return _page("You’re signed out", '<p>That wasn’t saved, because your sign-in has run out. <a href="/sign-in" target="_blank" rel="noopener">Sign in</a> in a new tab, then go back in this one. Check that what you typed is still there before you send it again.</p>')


def render_down() -> str:
    return _page("Signing in doesn’t work now", "<p>That’s a fault here, not with you. Try again in a few minutes.</p>")


def render_delete_account(topics: list[FeedSpec], person: Person, problem: str = "") -> str:
    said = f'<p role="alert"><b>{_e(problem)}</b></p>' if problem else ""
    return _shell("Delete your account", topics, "/account", (
        f"<h1>Delete your account?</h1>{said}<p>This deletes your topics and their editions, your saved posts, likes and profile, your login, and the access of your agents. RSS feeds of your topics stop working. If you have the paid plan, it ends right away and you aren’t charged again. <b>It can’t be undone.</b></p>"
        '<p>To keep a topic, download its file first, from its page under <a href="/topics">Topics</a>.</p>'
        + _form("/account/delete", _box("email", "Your email address, to confirm", "email", fill="off"), "Delete my account")
        + '<p><a href="/account">Keep my account</a></p>'))


def render_deleted() -> str:
    return _page("Your account is deleted", "<p>Your topics and everything else in it are gone. Backups can hold them for up to 30 more days.</p>")


def render_account(topics: list[FeedSpec], person: Person, agents: list[dict], linked: list[str], can_claim: bool, sign_ups: bool | None, problem: str = "", note: str = "", has_plan: bool = False) -> str:
    """``sign_ups`` is whether people can sign up, for the owner, who can change that."""
    said = (f'<p role="alert"><b>{_e(problem)}</b></p>' if problem else "") + (f'<p role="status"><b>{_e(note)}</b></p>' if note else "")
    body = [f"<h1>Your account</h1>{said}<p>Your email address is {_e(person.email)}.</p>"]
    if can_claim:
        body.append(f"<h2>The reader from before</h2><p>The topics, saved posts and profile from before there were accounts aren’t anyone’s yet. This can be done once, for one login. Agents you connected with this login can then read and change them too.</p>{_button('/account/claim', 'They’re mine', main=True)}")
    if sign_ups is not None:
        body.append(f"<h2>New accounts</h2><p>{'Anyone can sign up.' if sign_ups else '<b>Signing up is closed.</b> People who have an account can still sign in.'}</p>"
                    + _button("/account/sign-ups", "Close signing up" if sign_ups else "Open signing up", {"open": "" if sign_ups else "yes"}, main=not sign_ups)
                    + '<h2>Codes for the paid plan</h2><p><a href="/codes">Make or see codes</a> that give people the paid plan without paying.</p>')
    elif has_plan:
        body.append('<h2>Plan</h2><p><a href="/plan">See or change your plan</a></p>')
    body.append('<h2>Password</h2><p><a href="/forgot">Choose a new password</a>, or a first one if you sign in without.</p>')
    if linked:
        body.append(f"<p>{_e(' and '.join(PROVIDERS.get(p, p) for p in linked))} can sign you in too. A new password unlinks that.</p>")
    body.append('<h2>Connected agents</h2>')
    if agents:
        body.append('<ul class="topics">' + "".join(f'<li><span>{_e(a["name"] or "Without a name")}, since {_e(_day(a["since"]))}</span>{_button("/account/disconnect", "Disconnect", {"agent": a["id"]})}</li>' for a in agents) + "</ul>")
    else:
        body.append('<p>None. <a href="/your-ai">Connect an AI you already use</a>, such as Claude.</p>')
    body.append(_button("/sign-out", "Sign out"))
    if sign_ups is None and not can_claim:
        body.append('<h2>Delete your account</h2><p><a href="/account/delete">Delete it</a>, with everything in it.</p>')
    return _shell("Your account", topics, "/account", "".join(body))
