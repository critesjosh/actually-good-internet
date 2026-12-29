-- Daily editions. Apply before deploying code that uses it:
--   npx wrangler d1 migrations apply reader-spike --remote
-- The spike's own tables (items, items_fts, runs) are left alone.

-- One row per original post. `body` is plain text taken from the source.
CREATE TABLE posts (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    url TEXT NOT NULL,
    url_key TEXT NOT NULL,          -- normalized URL, for cross-source duplicates
    title TEXT,
    body TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    author_name TEXT,
    author_key TEXT,                -- stable author/publication ID, for the per-author limit
    author_url TEXT,
    linked_url TEXT,                -- page a Bluesky post links to
    linked_title TEXT,
    source TEXT NOT NULL,           -- feed URL or search query
    fetched_at TEXT NOT NULL,
    checked_at TEXT,                -- when Bluesky last answered whether the post still exists
    removed_at TEXT                 -- set when the source says the post is gone
);
CREATE INDEX posts_url_key ON posts (url_key);

-- What the model said about a post for one feed. Kept so a post is only paid
-- for once, and good posts that missed an edition can appear in a later one.
-- spec_hash changes when the feed's intention changes, which re-ranks posts.
CREATE TABLE judgments (
    feed_id TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    post_id TEXT NOT NULL,
    score REAL NOT NULL,
    exploratory INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    judged_at TEXT NOT NULL,
    PRIMARY KEY (feed_id, spec_hash, post_id)
);

-- An edition, its items and its run record are written in one transaction.
-- The edition and the run share an ID.
CREATE TABLE editions (
    id TEXT PRIMARY KEY,
    feed_id TEXT NOT NULL,
    edition_date TEXT NOT NULL,     -- UTC date
    published_at TEXT NOT NULL,
    ranker TEXT NOT NULL,           -- 'llm' or 'keyword'
    notes TEXT NOT NULL DEFAULT '{}',
    UNIQUE (feed_id, edition_date)
);

CREATE TABLE edition_items (
    edition_id TEXT NOT NULL,
    rank INTEGER NOT NULL,
    post_id TEXT NOT NULL,
    exploratory INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL,
    reason TEXT,
    PRIMARY KEY (edition_id, rank)
);
CREATE INDEX edition_items_post ON edition_items (post_id);

CREATE TABLE edition_runs (
    id TEXT PRIMARY KEY,
    feed_id TEXT NOT NULL,
    edition_date TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    state TEXT NOT NULL,            -- published, already_published, empty, failed
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '{}'
);

-- Shared with the spike's token budget, which also creates it on demand.
CREATE TABLE IF NOT EXISTS usage_daily (day TEXT PRIMARY KEY, tokens INTEGER NOT NULL DEFAULT 0);
