-- Topics edited on the site, and saved posts. Only adds tables, so editions,
-- posts and judgments stay as they are and the previous Worker still runs.

-- `spec` is a FeedSpec as JSON (reader_core/feeds.py). Empty until the first
-- page view or run, which copies in the starting topics. Topic IDs are the
-- `feed_id` of the other tables, so each topic keeps its editions.
CREATE TABLE topics (
    id TEXT PRIMARY KEY,
    spec TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    removed_at TEXT,                -- set while the topic is switched off; its editions are kept
    build_id TEXT NOT NULL DEFAULT '',   -- Workflow run last started with "Build it now"
    build_started_at TEXT NOT NULL DEFAULT ''
);

-- There is one reader, so a post is either saved or not.
CREATE TABLE saves (
    post_id TEXT PRIMARY KEY,
    saved_at TEXT NOT NULL
);
