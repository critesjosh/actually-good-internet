-- For clearing up after people (reader_core/upkeep.py). Only adds, so the previous Worker still runs on this.

-- Topics that were deleted for good. A build that was still running may write rows for one afterwards, so they are deleted once more.
CREATE TABLE forgotten_topics (
    id TEXT PRIMARY KEY,
    forgotten_at TEXT NOT NULL
);

-- Accounts that were deleted, for the same reason.
CREATE TABLE forgotten_accounts (
    id TEXT PRIMARY KEY,
    forgotten_at TEXT NOT NULL
);

CREATE INDEX posts_by_fetched ON posts (fetched_at);
