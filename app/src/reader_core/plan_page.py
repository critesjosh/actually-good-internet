"""The pages about the free and the paid plan."""

from __future__ import annotations

from .billing import Plan
from .codes import MAX_NOTE, Gift
from .feeds import FeedSpec
from .limits import FREE_SUBSCRIPTIONS, FREE_TOPICS, PAID_PRICES, PAID_SUBSCRIPTIONS, PAID_TOPICS, today
from .page import HAS_BOARD, HAS_PLAN, _button, _day, _e, _shell, room_used

PRICES = f"${PAID_PRICES['month']} a month or ${PAID_PRICES['year']} a year"


def offer() -> str:
    if HAS_BOARD.get():
        return (f"The free plan has up to {FREE_TOPICS} topics of your own, and {FREE_SUBSCRIPTIONS} subscriptions to topics on the public board. "
                f"The paid plan has up to {PAID_TOPICS} and {PAID_SUBSCRIPTIONS}, for {PRICES}.")
    return f"The free plan has up to {FREE_TOPICS} topics. The paid plan has up to {PAID_TOPICS}, for {PRICES}."

AFTERWARDS = f"After that you’re on the free plan. Your first {FREE_TOPICS} topics go on, and the others are paused, not deleted."


def _subscribe() -> str:
    return "".join(_button("/plan/subscribe", f"Pay ${PAID_PRICES[every]} a {every}", {"every": every}, main=True) for every in ("month", "year"))


def render_plan(topics: list[FeedSpec], plan: Plan, limit: int | None, note: str = "", problem: str = "", for_sale: bool = True, gift: Gift | None = None, codes: bool = False, code: str = "") -> str:
    """``gift`` is the plan by a code, and ``codes`` whether to ask for one, with ``code`` filled in."""
    said = (f'<p role="alert"><b>{_e(problem)}</b></p>' if problem else "") + (f'<p role="status"><b>{_e(note)}</b></p>' if note else "")
    room = f"<p>{room_used(len(topics), limit)}</p>" if limit is not None else ""
    manage = f"{_button('/plan/manage', 'Change or cancel', main=True)}<p class=\"notes\">This opens a page of Stripe.</p>"
    if gift and not plan.paid:
        ends = f"until {_e(_day(gift.until))}. {AFTERWARDS}" if gift.until else "for good."
        body = f"<p>You’re on the paid plan by a code, at no cost, {ends}</p>{room}" + (f"<p>A payment for your subscription didn’t go through. If you don’t need it any more, cancel it.</p>{manage}" if plan.late else "")
        body += f"<p>You also have a subscription, which is paused. It will take payments again once it goes on. If you don’t need it any more, cancel it.</p>{manage}" if plan.paused else ""
    elif plan.late and not plan.paid:
        body = f"<p><b>Your payment didn’t go through, so you’re on the free plan now.</b> Check your card and pay what is open, or cancel.</p>{room}{manage}"
    elif plan.paused:
        body = f"<p><b>Your paid plan is paused, so you’re on the free plan now.</b> You can start it again or cancel it.</p>{room}{manage}"
    elif not plan.paid and not for_sale:
        body = f"<p>Your account has a number of topics of its own, whichever plan it’s on. The paid plan wouldn’t change it.</p>{room}" if HAS_PLAN.get() else f"<p>You’re on the free plan.</p>{room}"
    elif not plan.paid:
        body = (f"<p>You’re on the free plan.</p>{room}<h2>Get more topics</h2>"
                f"<p>The paid plan has up to {PAID_TOPICS} topics, with the AI use to match{f', and {PAID_SUBSCRIPTIONS} subscriptions to topics on the board instead of {FREE_SUBSCRIPTIONS}' if HAS_BOARD.get() else ''}. It costs {PRICES}. Sales tax may be added where it applies.</p>"
                f'<div class="actions">{_subscribe()}</div>'
                '<p class="notes">You pay on a page of Stripe. It renews by itself until you cancel, which you can do here at any time. You then keep the paid plan until the end of the time you paid for.</p>')
    else:
        price = f", for ${PAID_PRICES[plan.every]} a {plan.every}" if plan.every in PAID_PRICES else ""
        when = _e(_day(plan.until)) if plan.until else "the end of the time you paid for"
        if plan.late:
            state = "<p><b>Your last payment didn’t go through.</b> Check your card, or the paid plan will end.</p>"
        elif plan.ending:
            state = f"<p>It ends on {when}. {AFTERWARDS}</p>"
        else:
            state = f"<p>It renews on {when}. If you cancel, you keep it until then. {AFTERWARDS}</p>"
        body = f"<p>You’re on the paid plan{price}.</p>{room}{state}{manage}"
    if codes:
        body += ('<h2>Have a code?</h2><p>It gives you the paid plan at no cost.</p><form class="fields" method="post" action="/plan/code"><label for="code">Code</label>'
                 f'<input id="code" name="code" autocomplete="off" autocapitalize="characters" spellcheck="false" maxlength="40" required value="{_e(code)}"><button class="main">Use it</button></form>')
    return _shell("Your plan", topics, "/account", f"<h1>Your plan</h1>{said}{body}")


def render_to_stripe(url: str) -> str:
    """As a page, since browsers don't let a form here lead to another site."""
    return _shell("Going to Stripe", [], None, f'<h1>Going to Stripe</h1><p>If nothing happens, <a href="{_e(url)}">go on by hand</a>.</p><meta http-equiv="refresh" content="0; url={_e(url)}">', links={})


def render_full(topics: list[FeedSpec], limit: int) -> str:
    more = f'<p>Or <a href="/plan">see the paid plan</a>, which has up to {PAID_TOPICS}.</p>' if HAS_PLAN.get() and limit < PAID_TOPICS else ""
    return _shell("No room for another topic", topics, None, (
        f"<h1>No room for another topic</h1><p>You can have {limit} topics at once. Remove one first: open it under Topics, then choose Remove.</p>{more}"))


def render_codes(topics: list[FeedSpec], codes: list[dict], site: str) -> str:
    """For the owner: the codes that give people the paid plan."""
    def state(c: dict) -> str:
        until = f", {'ended' if c['until'] <= today() else 'until'} {_day(c['until'])}" if c["until"] else ""
        return _e(f"Used {_day(c['used_at'])}{until}" if c["used_at"] else "Not used yet")

    listed = "".join(
        f'<li><span><b>{_e(c["code"])}</b>{" · " + _e(c["note"]) if c["note"] else ""}<br>{state(c)}</span>'
        f'{_button("/codes/off", "Take back", {"code": c["code"]}, about=" " + c["code"])}</li>' for c in codes)
    return _shell("Codes", topics, "/account", (
        f"<h1>Codes for the paid plan</h1><p>Each code gives one person the paid plan for good, with up to {PAID_TOPICS} topics, without paying. "
        f"They need an account at {_e(site)}, and enter the code there under Settings &gt; Account &gt; Plan.</p>"
        '<form class="fields" method="post" action="/codes"><label for="note">Who it’s for (optional, only you see this)</label>'
        f'<input id="note" name="note" maxlength="{MAX_NOTE}" autocomplete="off"><button class="main">Make a code</button></form>'
        + (f'<h2>Your codes</h2><ul class="topics">{listed}</ul><p class="notes">If you take a code back, nobody can use it any more. Whoever has used it goes back to the free plan.</p>' if codes else "")))
