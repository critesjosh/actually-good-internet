-- Changes to a topic that the model proposed from the reader's own words, and
-- what the reader decided. Only adds a table, so the previous Worker still runs.
CREATE TABLE topic_changes (
    id TEXT PRIMARY KEY,
    feed_id TEXT NOT NULL,
    comment TEXT NOT NULL,          -- what the reader wrote
    field TEXT NOT NULL,            -- focus, deprioritize or bluesky_queries
    old TEXT NOT NULL,              -- line to take out, or ''
    new TEXT NOT NULL,              -- line to put in, or ''. Once accepted, both say what was really done.
    position INTEGER NOT NULL DEFAULT 0,    -- where in the list, so undoing puts a line back in its place
    why TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',  -- pending, accepted, dismissed or undone
    accepted_nr INTEGER NOT NULL DEFAULT 0, -- order in which changes were accepted, since undoing depends on it
    created_at TEXT NOT NULL,
    decided_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX topic_changes_feed ON topic_changes (feed_id, state);
