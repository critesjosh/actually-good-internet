-- "Not for me": why a post in one topic's edition wasn't for the reader (reader_core/ranking.py says what each answer does).
-- A post has either this or a like in a topic, never both. Only adds a table, so the previous Worker still runs.
CREATE TABLE not_for_me (
    post_id TEXT NOT NULL,
    feed_id TEXT NOT NULL,          -- topic whose edition it was in
    why TEXT NOT NULL,              -- less, known or off
    answered_at TEXT NOT NULL,
    PRIMARY KEY (feed_id, post_id)
);
