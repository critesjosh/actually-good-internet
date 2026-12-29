-- Suggested people, backed by posts. Only adds a table and a column, so the previous Worker still runs.

-- Who the feed says wrote the post itself. author_name falls back to the feed's own author or title,
-- who may not have written an unsigned post. Filled in as posts are fetched again.
ALTER TABLE posts ADD COLUMN byline TEXT;

-- One row per topic and person that was looked at.
CREATE TABLE people (
    feed_id TEXT NOT NULL,          -- topic the person is suggested for
    person_key TEXT NOT NULL,       -- Bluesky DID, or a feed's site and the name in it, as "site#name"
    state TEXT NOT NULL,            -- pending, saved, dismissed or none (no match)
    name TEXT NOT NULL DEFAULT '',
    posts TEXT NOT NULL DEFAULT '[]',       -- IDs of the posts that back the suggestion, best first
    score REAL NOT NULL DEFAULT 0,
    reason TEXT,
    spec_hash TEXT NOT NULL,        -- the topic's intention they were judged against; a changed one starts over
    hidden INTEGER NOT NULL DEFAULT 0,      -- 1 while their Bluesky account is gone or asks not to be shown elsewhere
    checked_at TEXT NOT NULL,       -- when they were judged, or when Bluesky was last asked about their account and answered
    PRIMARY KEY (feed_id, person_key)
);
