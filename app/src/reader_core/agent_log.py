"""Changes that agents make: written down as they are made, limited per day, and undone from there.

A change is a few values, each with what it was before and after:

* ``topic``: the topic's row as stored, or None when there is none
* ``feed``, ``person``: the state of a suggestion
* ``profile``: the profile as stored, or "" while it is empty

It is made together with its line in the log or not at all, and only while the values are still what they were.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from .feeds import FeedSpec
from .limits import room_for_topic
from .store import Database, _ago, exact_now, now_iso
from .topic_form import form_values, read_topic

PER_DAY = 50  # changes in all. A day is a UTC day
PER_DAY_OF = {"create_topic": 5, "build_edition": 5}  # these cost money: a new topic is built every day from then on
KEPT_FOR = timedelta(days=90)

Values = dict[str, str | None]


class CantChange(Exception):
    """Why a change wasn't made, in words for the reader or their agent."""


_BUSY = "Something else is changing this right now. Try again."
_CHANGED_SINCE = "It has been changed again since, so it can’t simply be undone."


_STATES = {"feed": ("feed_suggestions", "site"), "person": ("people", "person_key")}  # where a suggestion's state is, and what names it


def _holds(account: str, kind: str, feed_id: str, target: str, value: str | None) -> tuple:
    """A condition that is true while the value is this one and the account's, and its parameters."""
    if kind == "topic":
        if value is None:
            room, *params = room_for_topic(account)
            return f"NOT EXISTS (SELECT 1 FROM topics WHERE id = ?) AND {room}", feed_id, *params
        return "EXISTS (SELECT 1 FROM topics WHERE id = ? AND account = ? AND spec = ? AND removed_at IS NULL)", feed_id, account, value
    if kind in _STATES:
        table, key = _STATES[kind]
        return f"EXISTS (SELECT 1 FROM {table} s JOIN topics t ON t.id = s.feed_id WHERE s.feed_id = ? AND s.{key} = ? AND s.state = ? AND t.removed_at IS NULL AND t.account = ?)", feed_id, target, value, account
    return "COALESCE((SELECT spec FROM profile WHERE account = ?), '') = ?", account, value


def _sets(account: str, kind: str, feed_id: str, target: str, old: str | None, new: str | None, only_if: str, *params) -> list[tuple]:
    """Statements that put a new value in place, if ``only_if`` holds. That has to include _holds() for the old value: it is what checks the account."""
    if kind == "topic":
        if old is None:
            return [(f"INSERT INTO topics (id, account, spec, updated_at) SELECT ?, ?, ?, ? WHERE {only_if}", feed_id, account, new, now_iso(), *params)]
        if new is None:  # as when the reader removes it: it can be brought back, but its RSS feed is off
            return [(f"UPDATE topics SET removed_at = ? WHERE id = ? AND {only_if}", now_iso(), feed_id, *params),
                    (f"DELETE FROM feed_links WHERE feed_id = ? AND {only_if}", feed_id, *params)]
        return [(f"UPDATE topics SET spec = ?, updated_at = ? WHERE id = ? AND {only_if}", new, now_iso(), feed_id, *params)]
    if kind in _STATES:
        table, key = _STATES[kind]
        return [(f"UPDATE {table} SET state = ? WHERE feed_id = ? AND {key} = ? AND {only_if}", new, feed_id, target, *params)]
    if new:
        return [(f"INSERT OR REPLACE INTO profile (account, spec, updated_at) SELECT ?, ?, ? WHERE {only_if}", account, new, now_iso(), *params)]
    return [(f"DELETE FROM profile WHERE account = ? AND {only_if}", account, *params)]


def _taken_back(now: list, before: list, after: list) -> list:
    """The list without what was added to it, and with what was taken out. Edits made since then stay."""
    if now == after:
        return before
    kept = [x for x in now if x in before or x not in after]
    return kept + [x for x in before if x not in after and x not in kept]


def undone_topic(now: FeedSpec, before: FeedSpec, after: FeedSpec, other_names: set[str]) -> tuple[FeedSpec | None, list[str]]:
    """The topic without an edit, or None and what is in the way."""
    changed: dict = {k: getattr(before, k) for k in ("name", "intention", "language") if getattr(now, k) == getattr(after, k)}
    changed |= {k: _taken_back(getattr(now, k), getattr(before, k), getattr(after, k)) for k in ("focus", "deprioritize")}
    kept_favorites = {(s.type, s.value) for s in now.sources if s.favorite} - {(s.type, s.value) for s in after.sources if s.favorite}
    sources = {(s.type, s.value): s for t in (after, before, now) for s in t.sources}  # one marked as a favorite since then stays one
    theirs, old, agents = ([(s.type, s.value) for s in t.sources] for t in (now, before, after))
    if kept_favorites:  # what the reader marked since is theirs now, also if an agent added it
        old, agents = [*old, *(k for k in agents if k in kept_favorites and k not in old)], [k for k in agents if k in old or k not in kept_favorites]
    changed["sources"] = [sources[k] for k in _taken_back(theirs, old, agents)]
    topic = now.model_copy(update=changed)
    return read_topic(form_values(topic), topic.model_dump(), other_names)


def _touched(before: str, after: str) -> set[tuple]:
    """Which parts of a topic an edit is about, down to single lines."""
    a, b = FeedSpec.model_validate_json(before), FeedSpec.model_validate_json(after)
    parts: set[tuple] = {(k,) for k in ("name", "intention", "language") if getattr(a, k) != getattr(b, k)}
    parts |= {(k, line.casefold()) for k in ("focus", "deprioritize") for line in set(getattr(a, k)) ^ set(getattr(b, k))}
    return parts | ({(s.type, s.value) for s in a.sources} ^ {(s.type, s.value) for s in b.sources})


def _added(before: str, after: str) -> set[tuple]:
    a, b = ({(s.type, s.value) for s in FeedSpec.model_validate_json(spec).sources} for spec in (before, after))
    return b - a


async def clear_old(db: Database) -> None:
    """In every account, with the daily run, so that old text goes even when no agent comes back."""
    await db.run("DELETE FROM agent_changes WHERE created_at < ?", _ago(KEPT_FOR))


class AgentLog:
    """The changes that agents made in one account."""

    def __init__(self, db: Database, account: str):
        self.db, self.account = db, account

    async def topic(self, feed_id: str) -> str | None:
        """A topic as stored. None if there is none, or it is removed."""
        rows = await self.db.all("SELECT spec FROM topics WHERE id = ? AND account = ? AND removed_at IS NULL", feed_id, self.account)
        return rows[0]["spec"] if rows else None

    async def profile(self) -> str:
        rows = await self.db.all("SELECT spec FROM profile WHERE account = ?", self.account)
        return rows[0]["spec"] if rows else ""

    async def make(self, tool: str, what: str, before: Values, after: Values, feed_id: str = "", target: str = "") -> str | None:
        """Make a change and return its ID. None if the values were no longer ``before``. Raises CantChange over the day's limit."""
        change_id, now = uuid.uuid4().hex, now_iso()
        held = [_holds(self.account, kind, feed_id, target, value) for kind, value in before.items()]
        done = "EXISTS (SELECT 1 FROM agent_changes WHERE id = ?)"
        await self.db.batch([
            (f"""INSERT INTO agent_changes (id, account, created_at, tool, feed_id, target, what, before, after) SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?
                 WHERE (SELECT COUNT(*) FROM agent_changes WHERE account = ? AND created_at >= ?) < ?
                   AND (SELECT COUNT(*) FROM agent_changes WHERE account = ? AND created_at >= ? AND tool = ?) < ?
                   {''.join(f' AND {sql}' for sql, *_ in held)}""",
             change_id, self.account, now, tool, feed_id, target, what, json.dumps(before) if before else "", json.dumps(after) if after else "",
             self.account, now[:10], PER_DAY, self.account, now[:10], tool, PER_DAY_OF.get(tool, PER_DAY), *(p for _, *params in held for p in params)),
            *(s for kind in after for s in _sets(self.account, kind, feed_id, target, before[kind], after[kind], done, change_id)),
        ])
        if await self.db.all("SELECT 1 AS x FROM agent_changes WHERE id = ?", change_id):
            return change_id
        made = await self.db.all("SELECT COUNT(*) AS n, COALESCE(SUM(tool = ?), 0) AS same FROM agent_changes WHERE account = ? AND created_at >= ?", tool, self.account, now[:10])
        if made[0]["n"] >= PER_DAY:
            raise CantChange(f"Agents can make {PER_DAY} changes a day, and today’s are used up. The user can still make changes on the site.")
        if made[0]["same"] >= PER_DAY_OF.get(tool, PER_DAY):
            raise CantChange(f"Agents can use {tool} {PER_DAY_OF[tool]} times a day, and today’s are used up. The user can still do this on the site.")
        return None

    async def forget(self, change_id: str) -> None:
        """Take a line out again, for something that didn't happen after all."""
        await self.db.run("DELETE FROM agent_changes WHERE id = ? AND account = ?", change_id, self.account)

    async def latest(self, limit: int = 50, offset: int = 0) -> list[dict]:
        """Changes, latest first. ``undoable`` is whether there is still something to go back to."""
        return await self.db.all(
            "SELECT id, created_at, tool, what, undone_at, before <> '' AND undone_at = '' AS undoable FROM agent_changes WHERE account = ? AND created_at >= ? ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?", self.account, _ago(KEPT_FOR), limit, offset)

    async def undo(self, change_id: str) -> str:
        """Take a change back, leaving alone what was changed since. Returns what it said. Raises CantChange with what is in the way."""
        for _ in range(5):  # again only when something was changed at the same moment
            rows = await self.db.all("SELECT rowid AS nr, * FROM agent_changes WHERE id = ? AND account = ? AND created_at >= ?", change_id, self.account, _ago(KEPT_FOR))
            if not rows:
                raise CantChange("There is no such change.")
            c = rows[0]
            if c["undone_at"]:
                raise CantChange("This was undone already.")
            if not c["before"]:
                raise CantChange("The profile was changed on the site since, so there is nothing to go back to." if c["tool"] == "update_profile" else "This can’t be undone.")
            before, after = json.loads(c["before"]), json.loads(c["after"])
            now, back = dict(after), dict(before)
            topic = await self.topic(c["feed_id"]) if c["feed_id"] else None
            if c["feed_id"] and topic is None:
                raise CantChange("Its topic has been removed.")
            if "topic" in after:
                now["topic"] = topic
                if before["topic"] is not None:
                    await self._refuse_if_built_on(c, before["topic"], after["topic"])
                    back["topic"] = await self._topic_without(now["topic"], before["topic"], after["topic"])
                    if "feed" in after and _added(before["topic"], after["topic"]) & _added(before["topic"], back["topic"]):
                        back["feed"] = after["feed"]  # the reader made it a favorite, so it stays added
                elif now["topic"] != after["topic"]:
                    raise CantChange(f"{_CHANGED_SINCE} The topic can be removed on the site, under Topics.")
            stamp = f"{exact_now()} {uuid.uuid4().hex}"  # unique, to tell whose undo it was
            held = [_holds(self.account, kind, c["feed_id"], c["target"], value) for kind, value in now.items()]
            done = "EXISTS (SELECT 1 FROM agent_changes WHERE id = ? AND undone_at = ?)"
            await self.db.batch([
                (f"UPDATE agent_changes SET undone_at = ?, before = '', after = '' WHERE id = ? AND undone_at = '' AND before <> ''{''.join(f' AND {sql}' for sql, *_ in held)}",
                 stamp, change_id, *(p for _, *params in held for p in params)),
                *(s for kind in now for s in _sets(self.account, kind, c["feed_id"], c["target"], now[kind], back[kind], done, change_id, stamp)),
            ])
            if await self.db.all("SELECT 1 AS x FROM agent_changes WHERE id = ? AND undone_at = ?", change_id, stamp):
                return c["what"]
            if "topic" not in now:
                raise CantChange(_CHANGED_SINCE)
            if "feed" in now:
                sql, *params = _holds(self.account, "feed", c["feed_id"], c["target"], now["feed"])
                if not await self.db.all(f"SELECT 1 AS x WHERE {sql}", *params):
                    raise CantChange(_CHANGED_SINCE)
        raise CantChange(_BUSY)

    async def _refuse_if_built_on(self, change: dict, before: str, after: str) -> None:
        """Undone out of order, two edits of the same thing would leave what was in between."""
        later = await self.db.all("SELECT what, before, after FROM agent_changes WHERE feed_id = ? AND account = ? AND rowid > ? AND undone_at = '' AND before <> '' ORDER BY rowid DESC", change["feed_id"], self.account, change["nr"])
        for c in later:
            old, new = json.loads(c["before"]), json.loads(c["after"])
            if "topic" in old and _touched(old["topic"], new["topic"]) & _touched(before, after):
                raise CantChange(f"A later change is about the same thing. Undo that first: {', '.join(c['what'].splitlines())}")

    async def _topic_without(self, now: str, before: str, after: str) -> str:
        rows = await self.db.all("SELECT id, json_extract(spec, '$.name') AS name FROM topics WHERE account = ? AND removed_at IS NULL", self.account)
        topic = FeedSpec.model_validate_json(now)
        undone, problems = undone_topic(topic, FeedSpec.model_validate_json(before), FeedSpec.model_validate_json(after), {r["name"] for r in rows if r["id"] != topic.id})
        if undone is None:
            raise CantChange(" ".join(problems))
        return undone.model_dump_json()
