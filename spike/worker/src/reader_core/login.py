"""Talks to the login, a Worker of its own (spike/login) that only this one can reach.

It keeps people, passwords and the agents they connected. Here it is asked who is behind a request,
and is handed what the sign-in pages collect. It has nothing to do with topics or editions.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

API = "/api/auth"
# What browsers, agents and the sign-in providers call themselves. The rest of the login's
# addresses are only for the pages here, which check where a form came from.
PUBLIC = re.compile(rf"{API}/(callback/[a-z]+|reset-password/[\w-]+|jwks|oauth2/(authorize|token|register|revoke))"
                    rf"|/\.well-known/(oauth-protected-resource(/mcp)?|oauth-authorization-server({API})?)", re.ASCII)
PASSED_ON = ("accept", "authorization", "content-type", "cookie", "dpop", "origin", "referer", "sec-fetch-mode", "sec-fetch-site", "user-agent")
BOT_CHECK_ANSWER = re.compile(r"[\w.-]{1,2048}", re.ASCII)  # what Turnstile puts into a form
SESSION_COOKIE = "better-auth.session_token"


class Binding(Protocol):
    """The LOGIN binding, as the Workers SDK wraps it."""

    async def fetch(self, url: str, **options): ...


@dataclass(frozen=True)
class Person:
    id: str
    email: str
    verified: bool


@dataclass(frozen=True)
class Answer:
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    @property
    def data(self) -> dict:
        try:
            data = json.loads(self.body)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def code(self) -> str:
        return "TOO_MANY" if self.status == 429 else str(self.data.get("code") or self.data.get("error") or "")

    def header(self, name: str) -> str | None:
        return next((v for k, v in self.headers if k == name), None)


class LoginDown(Exception):
    """The login gave no usable answer, so nobody can be let in."""


class Login:
    """The login, for one request. New cookies end up in ``cookies``, for the answer to that request."""

    def __init__(self, binding: Binding, origin: str, headers: dict[str, str]):
        self.binding, self.origin = binding, origin
        self.cookie = headers.get("cookie", "")
        # A header of our own, since what comes from outside could claim any address.
        self.headers = {**{k: headers[k] for k in PASSED_ON if k in headers}, "x-reader-ip": headers.get("cf-connecting-ip", "")}
        self.cookies: list[str] = []

    async def _send(self, method: str, path: str, headers: dict[str, str], body: str | bytes | None = None) -> Answer:
        options = {"body": body} if body else {}
        try:
            got = await self.binding.fetch(self.origin + path, method=method, headers=headers, redirect="manual", **options)
            answer = Answer(got.status, [(k.lower(), v) for k, v in got.headers.items() if k.lower() != "set-cookie"], await got.bytes())
        except Exception as exc:
            raise LoginDown(type(exc).__name__) from exc
        self.cookies += got.headers.get_all("set-cookie") or []
        return answer

    async def pass_on(self, method: str, path: str, body: bytes) -> Answer:
        """A request to one of the PUBLIC addresses, as it came."""
        return await self._send(method, path, self.headers, body)

    async def ask(self, path: str, body: dict | None = None, bot_check: str = "") -> Answer:
        """Ask on behalf of whoever sent this request. ``bot_check`` is what the check in their browser gave."""
        # Our pages have checked the origin. Without "json", the login would answer a sign-in for an agent with a redirect.
        headers = {k: v for k, v in self.headers.items() if k in ("cookie", "user-agent", "x-reader-ip")} | {"accept": "application/json", "origin": self.origin}
        if BOT_CHECK_ANSWER.fullmatch(bot_check):
            headers["x-captcha-response"] = bot_check
        if body is None:
            return await self._send("GET", path, headers)
        return await self._send("POST", path, headers | {"content-type": "application/json"}, json.dumps(body))

    async def _internal(self, path: str, body: dict | None = None) -> dict:
        answer = await self.ask(f"/internal/{path}", body)
        if not answer.ok:
            raise LoginDown(f"{path}: {answer.status}")
        return answer.data

    async def who(self) -> Person | None:
        """Whose browser sent this, verified address or not."""
        if SESSION_COOKIE not in self.cookie:
            return None
        answer = await self._internal("who")
        if "user" not in answer:  # it is null for someone who isn't signed in
            raise LoginDown("who: no answer to whose browser this is")
        return _person(answer["user"])

    async def agent(self) -> Person | Answer:
        """Whose agent sent this, by its token and never by a cookie. Else the answer that tells it where to sign in."""
        headers = {k: v for k, v in self.headers.items() if k in ("authorization", "dpop", "x-reader-ip")}
        answer = await self._send("POST", "/internal/agent", headers)
        if answer.status in (401, 403):
            return answer
        person = _person(answer.data.get("user")) if answer.ok else None
        if person is None:
            raise LoginDown(f"agent: {answer.status}")
        return person

    async def providers(self) -> list[str]:
        return (await self._internal("providers"))["providers"]

    async def bot_check(self) -> str | None:
        """The key that the check for bots needs in a page, if there is one."""
        return (await self._internal("bot-check"))["siteKey"]

    async def sign_ups(self, change_to: bool | None = None) -> bool:
        """Whether people can sign up, after opening or closing that if asked to."""
        is_open = (await self._internal("sign-ups", None if change_to is None else {"open": change_to})).get("open")
        if not isinstance(is_open, bool):
            raise LoginDown("sign-ups: no answer to whether they are open")
        return is_open

    async def agents(self) -> list[dict]:
        return (await self._internal("agents"))["agents"]

    async def disconnect(self, client_id: str) -> None:
        await self._internal("agents", {"id": client_id})

    async def delete(self, person: Person) -> None:
        """Delete the person, whom this browser's cookie has to name, with their sign-ins and what their agents were given."""
        await self._internal("delete", {"id": person.id})

    async def gone(self, ids: list[str]) -> list[str]:
        """Those of these people who have no login any more."""
        return (await self._internal("gone", {"ids": ids}))["gone"]

    async def tidy(self) -> None:
        """Clear what nobody needs any more: sign-ups never finished, agents nobody said yes to, and what has run out."""
        await self._internal("tidy", {})

    async def linked(self) -> list[str]:
        """The providers that open this person's account."""
        return (await self._internal("linked"))["linked"]

    async def client(self, client_id: str) -> tuple[str, list[str]] | None:
        """What an agent calls itself, and where a yes lets it send the answer. Read there, by the same rules as in a browser."""
        answer = await self.ask(f"/internal/client?id={quote(client_id, safe='')}")
        if answer.status == 404:
            return None
        if not answer.ok:
            raise LoginDown(f"client: {answer.status}")
        return answer.data["name"], answer.data["places"]


def _person(user: dict | None) -> Person | None:
    return Person(user["id"], user["email"], user["verified"] is True) if user else None
