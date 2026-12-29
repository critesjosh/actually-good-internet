-- Codes that give the paid plan without paying (reader_core/codes.py), each to one person. Only adds, so the previous Worker still runs on this.
CREATE TABLE plan_codes (
    code TEXT PRIMARY KEY,
    note TEXT NOT NULL DEFAULT '',      -- whom it's for, in the owner's words
    months INTEGER,                     -- how long the plan lasts. NULL for good
    off INTEGER NOT NULL DEFAULT 0,     -- 1 once the owner took it back
    created_at TEXT NOT NULL
);

CREATE TABLE plan_code_uses (
    code TEXT PRIMARY KEY,              -- so nobody else can use it too
    account TEXT NOT NULL,              -- a random name once the account is deleted, so that nobody can use the code again
    until TEXT,                         -- the day the plan ends. NULL for good
    used_at TEXT NOT NULL
);

CREATE INDEX plan_code_uses_by_account ON plan_code_uses (account);

-- Everyone who has the paid plan now, whichever way. Someone can be in it twice: with ALL, SQLite can look up one account without reading everyone's.
CREATE VIEW paid_plan AS
    SELECT account FROM billing WHERE paid = 1
    UNION ALL
    SELECT account FROM plan_code_uses WHERE until IS NULL OR until > date('now');
