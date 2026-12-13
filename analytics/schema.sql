-- Schema for the Analytics service event store (ab_events.sqlite).
--
-- Owned solely by the Analytics service; the main application never touches it.
-- Created automatically on first write by store.py; kept here for reference and
-- manual setup.

PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS ab_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    event      TEXT NOT NULL,   -- 'variation_presented', or a target-action name
    test       TEXT NOT NULL,   -- test name, matches a key in ab_tests.json
    variant    TEXT,            -- variant the visitor was shown (may be NULL)
    visitor    TEXT,            -- opaque visitor id sent by the main app
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_ab_events_test_variant ON ab_events (test, variant);
CREATE INDEX IF NOT EXISTS idx_ab_events_test_event   ON ab_events (test, event);

CREATE TABLE IF NOT EXISTS genai_approach_ratings (
    approach_id     TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    prompt_version  TEXT NOT NULL,
    rating          REAL NOT NULL DEFAULT 1500,
    wins            INTEGER NOT NULL DEFAULT 0,
    losses          INTEGER NOT NULL DEFAULT 0,
    ties             INTEGER NOT NULL DEFAULT 0,
    comparisons     INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS genai_elo_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    comparison_id    TEXT NOT NULL UNIQUE,
    approach_a       TEXT NOT NULL,
    approach_b       TEXT NOT NULL,
    preferred        TEXT NOT NULL,
    rating_a_before  REAL NOT NULL,
    rating_b_before  REAL NOT NULL,
    rating_a_after   REAL NOT NULL,
    rating_b_after   REAL NOT NULL,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (approach_a) REFERENCES genai_approach_ratings(approach_id),
    FOREIGN KEY (approach_b) REFERENCES genai_approach_ratings(approach_id)
);

CREATE INDEX IF NOT EXISTS idx_genai_elo_events_created
    ON genai_elo_events(created_at DESC);
