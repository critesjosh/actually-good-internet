-- Which Cloudflare Access application the reader belongs to, chosen on the first-run
-- page. Only adds a table. At most one row, and none where ACCESS_AUD is set instead.
CREATE TABLE setup (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    access_aud TEXT NOT NULL,       -- the application's audience tag (not a secret)
    created_at TEXT NOT NULL
);
