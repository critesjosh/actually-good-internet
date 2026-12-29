-- The secret address of a topic's RSS feed. No row means the feed is off, and
-- a new token makes the old address stop working. Only adds a table.
CREATE TABLE feed_links (
    feed_id TEXT PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
