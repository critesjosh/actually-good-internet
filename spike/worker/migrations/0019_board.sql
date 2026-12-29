-- The public board (reader_core/board.py): topics that people posted, who follows them, and what was reported.
-- Only adds tables, so the previous Worker still runs on this.

-- The name someone posts under. It isn't used to sign in.
CREATE TABLE board_names (
    account TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,      -- how names are compared, so that two people can't have what looks like the same one
    blocked INTEGER NOT NULL DEFAULT 0, -- by the owner of the reader: can't post any more
    updated_at TEXT NOT NULL
);

CREATE TABLE board_posts (
    id TEXT PRIMARY KEY,                -- in the post's address. Not the topic's own ID, which keeps the topic's first name
    feed_id TEXT NOT NULL UNIQUE,       -- the topic
    state TEXT NOT NULL,                -- 'live', 'waiting' for the owner of the reader, 'down' or 'refused'
    spec TEXT NOT NULL,                 -- the topic as it was last checked, which is what the board shows while it is live. Empty when the poster kept it from being copied
    approved TEXT NOT NULL,             -- the last version that was on the board, which is what subscribers can copy later. Empty when there is none
    checked TEXT NOT NULL,              -- version_of the topic that was checked, or '' if the check failed and is due again
    category TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',       -- it waits, for the owner of the reader, or is down, for the poster
    posted_at TEXT NOT NULL,
    changed_at TEXT NOT NULL            -- when it got its state
);
CREATE INDEX board_posts_by_state ON board_posts (state, category);

CREATE TABLE board_subscriptions (
    account TEXT NOT NULL,
    post_id TEXT NOT NULL,              -- may name a post that is gone
    subscribed_at TEXT NOT NULL,
    PRIMARY KEY (account, post_id)
);
CREATE INDEX board_subscriptions_by_post ON board_subscriptions (post_id);

CREATE TABLE board_reports (
    post_id TEXT NOT NULL,
    account TEXT NOT NULL,              -- who reported it. Never shown to the poster
    reason TEXT NOT NULL,
    reported_at TEXT NOT NULL,
    handled INTEGER NOT NULL DEFAULT 0, -- 1 once the owner of the reader decided to keep the topic
    PRIMARY KEY (post_id, account)
);
