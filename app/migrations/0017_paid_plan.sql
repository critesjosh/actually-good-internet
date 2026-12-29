-- Who pays, as Stripe last said (reader_core/billing.py). Only adds a table, so the previous Worker still runs on this.
-- Stripe keeps the subscriptions themselves. No card or other payment details come here.
CREATE TABLE billing (
    account TEXT PRIMARY KEY,
    customer TEXT NOT NULL UNIQUE,      -- Stripe's number for this person
    paid INTEGER NOT NULL DEFAULT 0,    -- 1 while they have the paid plan
    late_since TEXT,                    -- the day it was first seen that a payment failed, while Stripe goes on trying
    every TEXT NOT NULL DEFAULT '',     -- 'month' or 'year'
    until TEXT,                         -- the day it renews, or ends
    ending INTEGER NOT NULL DEFAULT 0,  -- 1 if it ends then
    checked_at TEXT NOT NULL DEFAULT '', -- when Stripe was asked, and answered
    tried_at TEXT NOT NULL DEFAULT ''   -- when the daily check last asked, answered or not
);
