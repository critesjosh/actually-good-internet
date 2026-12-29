-- Which model and which version of the ranking request gave each score, so scores
-- can be told apart after either changes. Only adds columns with a default, so
-- the previous Worker still runs. Empty for scores from before this.
ALTER TABLE judgments ADD COLUMN model TEXT NOT NULL DEFAULT '';
ALTER TABLE judgments ADD COLUMN prompt TEXT NOT NULL DEFAULT '';
