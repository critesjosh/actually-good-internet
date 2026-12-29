-- Likes: light feedback on a post in one topic's edition. Only adds a table.
-- The same post can be liked in one topic and not in another.
CREATE TABLE likes (
    post_id TEXT NOT NULL,
    feed_id TEXT NOT NULL,          -- topic whose edition it was liked in
    liked_at TEXT NOT NULL,
    PRIMARY KEY (post_id, feed_id)
);
