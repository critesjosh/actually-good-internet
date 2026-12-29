-- What agents changed through /mcp, so the reader can see it and take it back. Only adds a table.
CREATE TABLE agent_changes (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,       -- UTC, which is also what the daily limits go by
    tool TEXT NOT NULL,             -- a name in reader_core/agent_tools.py
    feed_id TEXT NOT NULL DEFAULT '',   -- topic it is about, if any
    target TEXT NOT NULL DEFAULT '',    -- the suggested site or person, if any
    what TEXT NOT NULL,             -- for people to read, one thing per line. Never holds profile text
    before TEXT NOT NULL DEFAULT '',    -- what it replaced, as JSON (reader_core/agent_log.py), or '' if it can't be undone (any more)
    after TEXT NOT NULL DEFAULT '',
    undone_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX agent_changes_by_time ON agent_changes (created_at);
