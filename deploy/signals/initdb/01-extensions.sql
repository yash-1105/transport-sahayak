-- Extensions the pinned Signals schema requires (contrib, superuser-level).
-- Runs once, on first init of the signals-db volume; schema.sql also issues
-- the same idempotent CREATE EXTENSION statements.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS cube;
CREATE EXTENSION IF NOT EXISTS earthdistance;
