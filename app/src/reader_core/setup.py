"""The services a new reader needs keys for, and whether each key works.

A check is one small request that costs nothing. Messages never repeat what a
service answered, since that could quote the key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable

from .bluesky import connect
from .http import Fetcher
from .source_type import Settings

OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
TAVILY_USAGE_URL = "https://api.tavily.com/usage"


@dataclass(frozen=True)
class Result:
    works: bool
    message: str


WORKS = Result(True, "It works.")
REFUSED = Result(False, "It was refused. Check that you copied all of it, and that it hasn’t expired.")


def _other(status: int) -> Result:
    return Result(False, f"The service answered with an error (HTTP {status}), so this says nothing about the key. Try again in a few minutes.")


async def _openrouter(fetcher: Fetcher, settings: Settings) -> Result:
    resp = await fetcher.request("GET", OPENROUTER_KEY_URL, headers={"Authorization": f"Bearer {settings('OPENROUTER_API_KEY')}"})
    if resp.status != 200:
        return REFUSED if resp.status in (401, 403) else _other(resp.status)
    key = resp.json().get("data") or {}
    left = key.get("limit_remaining")
    if left is not None and left <= 0:
        return Result(False, "It works, but its spending limit is used up. Raise the limit on OpenRouter.")
    if key.get("is_free_tier"):
        return Result(False, "It works, but this OpenRouter account has never bought credits, and the reader’s model isn’t free. Add a few dollars there.")
    return WORKS


async def _tavily(fetcher: Fetcher, settings: Settings) -> Result:
    resp = await fetcher.request("GET", TAVILY_USAGE_URL, headers={"Authorization": f"Bearer {settings('TAVILY_API_KEY')}"})
    if resp.status == 200:
        return WORKS
    return REFUSED if resp.status in (401, 403) else _other(resp.status)


async def _bluesky(fetcher: Fetcher, settings: Settings) -> Result:
    status = await connect(fetcher, settings).login_status()
    if status == 200:
        return WORKS
    if status in (400, 401):
        return Result(False, "Bluesky refused the sign-in. The handle looks like name.bsky.social, without the @, and the password must be an app password.")
    return _other(status)


@dataclass(frozen=True)
class Service:
    name: str
    secrets: tuple[str, ...]
    required: bool
    use: str
    url: str  # where to get the key
    check: Callable[[Fetcher, Settings], Awaitable[Result]]

    def missing(self, settings: Settings) -> list[str]:
        return [s for s in self.secrets if not settings(s)]


# Starting points for a first topic: a sentence to draft from, so its feeds are found and checked at that moment.
# They are for anyone, so keep them varied and everyday.
EXAMPLES = {
    "Home cooking": "Simple recipes and cooking techniques for weeknight dinners at home",
    "Gardening": "Growing vegetables and flowers in a small garden",
    "Family life": "Raising young children: play, sleep, school and life at home",
    "Soccer": "Match analysis and stories from soccer leagues around the world",
    "New music": "Reviews of new albums and interviews with musicians, in any genre",
    "Space": "New discoveries in astronomy and space exploration, explained for non-scientists",
    "History": "Well-told stories from history, from any place or period",
}

SERVICES = (
    Service("OpenRouter", ("OPENROUTER_API_KEY",), True,
            "Runs the AI model that ranks posts and drafts topics. You pay OpenRouter for what it uses.", "https://openrouter.ai/settings/keys", _openrouter),
    Service("Bluesky", ("BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD"), False,
            "Lets topics search Bluesky posts. Without it, topics read only their feeds. Use an app password, not your own password.", "https://bsky.app/settings/app-passwords", _bluesky),
    Service("Tavily", ("TAVILY_API_KEY",), False,
            "Searches the web for feeds when you draft a topic. Without it, only sites the model knows are tried.", "https://app.tavily.com/", _tavily),
)


async def check_keys(fetcher: Fetcher, settings: Settings) -> dict[str, Result]:
    """What each service with a complete set of keys says about them, by its name."""
    results = {}
    for service in SERVICES:
        if service.missing(settings):
            continue
        try:
            results[service.name] = await service.check(fetcher, settings)
        except Exception as exc:  # down, slow, or an answer that isn't JSON. Only the kind of error, since it may quote the key
            print(f"checking {service.name} failed: {type(exc).__name__}")
            results[service.name] = Result(False, "The service couldn’t be reached. Try again in a few minutes.")
    return results
