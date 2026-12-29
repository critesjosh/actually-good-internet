-- Everything personal belongs to one account. A topic's account also owns what hangs on
-- the topic's ID: editions, judgments, likes, suggestions, people, changes, its RSS link.
-- `posts` stays shared, since it holds what others published.
--
-- What is already here goes to the account 'owner', which is whoever Cloudflare Access lets
-- in. The defaults, and the `id` that profile keeps, are for the previous Worker: it still
-- runs on these tables, and all it writes is the owner's. Code from now on names the account.

ALTER TABLE topics ADD COLUMN account TEXT NOT NULL DEFAULT 'owner';
CREATE INDEX topics_by_account ON topics (account);

ALTER TABLE agent_changes ADD COLUMN account TEXT NOT NULL DEFAULT 'owner';
DROP INDEX agent_changes_by_time;
CREATE INDEX agent_changes_by_account ON agent_changes (account, created_at);

-- Keyed by post alone, two people couldn't save the same one. In the old order, which breaks ties in the list.
CREATE TABLE account_saves (
    account TEXT NOT NULL DEFAULT 'owner',
    post_id TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    PRIMARY KEY (account, post_id)
);
INSERT INTO account_saves (post_id, saved_at) SELECT post_id, saved_at FROM saves WHERE post_id IS NOT NULL ORDER BY rowid;
DROP TABLE saves;
ALTER TABLE account_saves RENAME TO saves;

CREATE TABLE account_profiles (
    account TEXT PRIMARY KEY DEFAULT 'owner',
    id INTEGER NOT NULL DEFAULT 1,  -- not used any more
    spec TEXT NOT NULL,             -- a Profile as JSON (reader_core/profile.py)
    updated_at TEXT NOT NULL
);
INSERT INTO account_profiles (spec, updated_at) SELECT spec, updated_at FROM profile;
DROP TABLE profile;
ALTER TABLE account_profiles RENAME TO profile;

-- To tell whether a post came up in any of an account's topics.
CREATE INDEX judgments_by_post ON judgments (post_id, feed_id);
