-- What the reader says about themselves, as ranking context. Only adds a table.
-- There is one reader, so at most one row, and none while the profile is empty.
CREATE TABLE profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    spec TEXT NOT NULL,             -- a Profile as JSON (reader_core/profile.py)
    updated_at TEXT NOT NULL
);
