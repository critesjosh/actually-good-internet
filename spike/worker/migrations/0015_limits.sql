-- What each account may use (reader_core/limits.py). Only adds tables. The account 'owner' is in
-- neither: its model use stays in usage_daily, so the previous Worker still runs on this.

-- Accounts with other limits than a free one has, as a paid one would. NULL means the free limit.
CREATE TABLE account_limits (
    account TEXT PRIMARY KEY,
    topics INTEGER,                 -- how many at once
    tokens INTEGER                  -- of the model, per UTC day
);

CREATE TABLE account_usage (
    day TEXT NOT NULL,              -- UTC
    what TEXT NOT NULL,             -- 'tokens', 'builds' or 'drafts'
    account TEXT NOT NULL,
    amount INTEGER NOT NULL,
    PRIMARY KEY (day, what, account)
);
