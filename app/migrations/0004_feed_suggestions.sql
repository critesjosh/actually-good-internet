-- Suggested feeds, found through links in posts. Adds a column with a default
-- and a table, so the previous Worker still runs.

-- Pages on other sites that a post links to, as a JSON list of addresses.
ALTER TABLE posts ADD COLUMN links TEXT NOT NULL DEFAULT '[]';

-- One row per topic and site that was looked at. Nothing here is read for
-- editions: a feed counts only once it is added to the topic's own list.
CREATE TABLE feed_suggestions (
    feed_id TEXT NOT NULL,          -- topic it is suggested for
    site TEXT NOT NULL,             -- host name without "www."
    state TEXT NOT NULL,            -- pending, added, dismissed, none (no feed, or no match) or failed (was down)
    feed_url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    recent TEXT NOT NULL DEFAULT '[]',      -- titles of its latest posts
    latest_at TEXT,                         -- when its latest post came out
    found_in TEXT NOT NULL DEFAULT '[]',    -- IDs of posts that link to it
    score REAL NOT NULL DEFAULT 0,
    reason TEXT,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (feed_id, site)
);
