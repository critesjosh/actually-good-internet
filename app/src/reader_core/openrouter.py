"""One request to OpenRouter for an answer in a fixed JSON shape, within the token budget."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol

from .http import Fetcher, RequestNotSent
from .limits import OUT_OF_TOKENS

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Reasoning tokens count against max_tokens. With the model's default ("high")
# they can use the whole cap and leave no answer, so turn reasoning off.
REASONING_EFFORT = "none"

# Per-message chat-template overhead and the response_format schema, which
# providers also count as prompt tokens.
MESSAGE_OVERHEAD_TOKENS = 100

# Errors are stored in run notes, and a reply can quote the prompt. So they are
# told in our own words, with nothing from the reply but these known values.
ACCOUNT_PROBLEMS = {401: ": the OpenRouter key was refused", 402: ": out of OpenRouter credit"}
FINISH_REASONS = ("stop", "length", "content_filter", "tool_calls", "error")


class TokenBudget(Protocol):
    async def reserve(self, tokens: int) -> bool: ...
    async def settle(self, reserved: int, actual: int) -> None: ...


@dataclass
class Llm:
    fetcher: Fetcher
    api_key: str
    model: str
    budget: TokenBudget | None = None


@dataclass
class Answer:
    """What came back. ``content`` is None when there is no usable answer, and ``error`` says why."""

    content: str | None = None
    error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = None
    model: str | None = None
    http_status: int = 200
    reserved_tokens: int = 0


def upper_bound(messages: list[dict], schema: dict, max_tokens: int) -> int:
    """A real upper bound, not an estimate. Byte-level BPE tokenizers (the kind
    used by current chat models) emit at most one token per UTF-8 byte, so
    prompt bytes + schema bytes + template overhead + the max_tokens we send
    can't be exceeded, whatever the script or emoji density of the text."""
    prompt_bytes = sum(len(m["content"].encode("utf-8")) for m in messages)
    return prompt_bytes + len(json.dumps(schema).encode("utf-8")) + MESSAGE_OVERHEAD_TOKENS * (len(messages) + 1) + max_tokens


def request_body(model: str, messages: list[dict], name: str, schema: dict, max_tokens: int, reasoning_effort: str = REASONING_EFFORT) -> dict:
    return {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}},
        # Never fall back to a provider that would silently drop the schema.
        "provider": {"require_parameters": True, "data_collection": "deny"},
        "temperature": 0,
        "reasoning": {"effort": reasoning_effort, "exclude": True},
    }


async def ask(llm: Llm, messages: list[dict], name: str, schema: dict, max_tokens: int, reasoning_effort: str = REASONING_EFFORT) -> Answer:
    """Ask once. The caller still has to validate ``content`` against its schema.

    With a budget, a hard upper bound on this request's tokens is reserved
    *before* anything is sent, and the reservation is always settled:

    * to the full billed usage when OpenRouter reports it (never clipped);
    * to 0 only when the request provably never left (``RequestNotSent``);
    * to the full bound when billing is unknown: a dropped connection, a
      malformed reply, or a reply with no usage. Over-counting a rare failure
      is safer than letting a retry spend money the ledger never saw.
    """
    bound = upper_bound(messages, schema, max_tokens)
    if llm.budget is not None and not await llm.budget.reserve(bound):
        return Answer(error=OUT_OF_TOKENS, http_status=0)

    async def settle(actual: int):
        if llm.budget is not None:
            await llm.budget.settle(bound, actual)

    body = request_body(llm.model, messages, name, schema, max_tokens, reasoning_effort)
    try:
        resp = await llm.fetcher.request(
            "POST", OPENROUTER_URL, headers={"Authorization": f"Bearer {llm.api_key}"}, json_body=body
        )
    except RequestNotSent:
        await settle(0)  # never reached OpenRouter: nothing billed
        raise
    except Exception:
        await settle(bound)  # may have been processed: keep the whole reservation
        raise
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data = {}  # e.g. a 502 whose body is JSON null
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    prompt_tokens = _int(usage.get("prompt_tokens"))
    completion_tokens = _int(usage.get("completion_tokens"))
    billed = prompt_tokens + completion_tokens
    usage_reported = all(_is_count(usage.get(k)) for k in ("prompt_tokens", "completion_tokens"))
    cost = usage.get("cost") if isinstance(usage.get("cost"), (int, float)) else None
    if resp.status != 200:
        # Release the reservation only when the reply itself reports usage
        # (possibly zero). A bare error, e.g. a 502 with a null body from a
        # proxy, doesn't prove nothing was billed, so the bound stays charged
        # across the retry.
        await settle(billed if usage_reported else bound)
        return Answer(error=f"HTTP {resp.status}{ACCOUNT_PROBLEMS.get(resp.status, '')}", http_status=resp.status, reserved_tokens=bound)
    try:
        choice = data["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        choice, content = {}, None
    await settle(billed or bound)  # a 200 that reports no usage: charge what we can't rule out
    error = None
    if not isinstance(content, str):
        finish = choice.get("finish_reason") if isinstance(choice, dict) else None
        finish = finish if finish in FINISH_REASONS else "missing" if finish is None else "other"
        content, error = None, f"response had no message content (finish_reason={finish})"
    return Answer(
        content, error, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        cost_usd=cost, model=data.get("model"), reserved_tokens=bound,
    )


class NoAnswer(Exception):
    """The model gave nothing usable. The message is for the log, not the reader."""


async def ask_json(llm: Llm, messages: list[dict], name: str, schema: dict, max_tokens: int) -> dict:
    """Ask once, for a page someone is waiting for. The fields still need checking. Raises NoAnswer."""
    try:
        answer = await ask(llm, messages, name, schema, max_tokens)
    except Exception as exc:  # timeout or dropped connection
        raise NoAnswer(type(exc).__name__) from exc  # its text could quote the request
    if answer.content is None:
        raise NoAnswer(answer.error)
    try:
        data = json.loads(answer.content)
    except ValueError as exc:
        raise NoAnswer(f"not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise NoAnswer("not an object")
    return data


def _is_count(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _int(v) -> int:
    return v if _is_count(v) else 0
