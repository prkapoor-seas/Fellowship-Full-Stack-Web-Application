"""
Event store for the Analytics service, backed by its PostgreSQL database,
separate from the main application's database.

    - each event is a single INSERT;
    - per-variant metrics are one GROUP BY query.

ANALYTICS_DATABASE_URL supplies the PostgreSQL connection URL. AB_DB_PATH is
only used by legacy SQLite unit tests.

Public interface:
    write_ab_log(data)   -- append one event dict
                            ({event, test, variant, visitor, timestamp}).
    summarize(test_name) -- per-variant impression / action / conversion-rate
                            summary for a test.
"""

from contextlib import closing
from datetime import datetime
from .db_connection import connect, is_postgres
import os
import math

DB_FILE = os.environ.get(
    "AB_DB_PATH", os.path.join(os.path.dirname(__file__), "ab_events.sqlite")
)
_SCHEMA_FILE = os.path.join(os.path.dirname(__file__), "schema.sql")

_initialized = False


def _init_db():
    """Create the ab_events table (and enable WAL) once per process."""
    global _initialized
    if _initialized:
        return
    if os.environ.get('ANALYTICS_DATABASE_URL'):
        _initialized = True
        return
    with open(_SCHEMA_FILE, "r") as f:
        schema = f.read()
    with closing(connect(DB_FILE)) as conn:
        conn.executescript(schema)
        conn.commit()
    _initialized = True


def write_ab_log(data):
    """
    Append one event to the store.

    `data` may contain 'event', 'test', 'variant', 'visitor', and 'timestamp'.
    Missing keys are tolerated: the timestamp falls back to now, other fields to
    NULL.
    """
    _init_db()
    # timeout + busy_timeout: under concurrent load (e.g. the simulation
    # scripts) writers wait for the lock instead of raising "database is locked".
    with closing(connect(DB_FILE, timeout=10.0)) as conn:
        if not is_postgres(conn):
            conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute(
            """
            INSERT INTO ab_events (event, test, variant, visitor, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                data.get("event"),
                data.get("test"),
                data.get("variant"),
                data.get("visitor"),
                data.get("timestamp") or datetime.now().isoformat(),
            ),
        )
        conn.commit()


def summarize(test_name):
    """
    Return a per-variant summary for `test_name`:

        [
            {
                "variant": "A",
                "impressions": 120,          # 'variation_presented' events
                "actions": {"student_signup_click": 30, ...},
                "conversion_rate": 0.35,     # total actions / impressions
            },
            ...
        ]

    Sorted by variant name. Variants with no impressions get a rate of 0.0.
    """
    _init_db()
    with closing(connect(DB_FILE)) as conn:
        rows = conn.execute(
            """
            SELECT variant, event, COUNT(*)
            FROM ab_events
            WHERE test = ?
            GROUP BY variant, event
            ORDER BY variant, event
            """,
            (test_name,),
        ).fetchall()

    variants = {}
    for variant, event, count in rows:
        entry = variants.setdefault(
            variant, {"variant": variant, "impressions": 0, "actions": {}}
        )
        if event == "variation_presented":
            entry["impressions"] += count
        else:
            entry["actions"][event] = entry["actions"].get(event, 0) + count

    for entry in variants.values():
        total_actions = sum(entry["actions"].values())
        entry["conversion_rate"] = (
            round(total_actions / entry["impressions"], 4)
            if entry["impressions"]
            else 0.0
        )

    return sorted(variants.values(), key=lambda e: (e["variant"] is None, e["variant"]))


def analytics_overview():
    """Return top-level event-store figures for the dashboard."""
    _init_db()
    with closing(connect(DB_FILE)) as conn:
        row = conn.execute('''
            SELECT COUNT(*), COUNT(DISTINCT test), COUNT(DISTINCT visitor),
                   MAX(created_at)
            FROM ab_events
        ''').fetchone()
    return {
        "events": row[0] or 0,
        "tests": row[1] or 0,
        "visitors": row[2] or 0,
        "last_event_at": row[3],
    }


def register_genai_approaches(approaches):
    """Register versioned GenAI approaches without resetting their ratings."""
    _init_db()
    with closing(connect(DB_FILE, timeout=10.0)) as conn:
        for approach in approaches:
            conn.execute('''
                INSERT INTO genai_approach_ratings
                    (approach_id, display_name, prompt_version)
                VALUES (?, ?, ?)
                ON CONFLICT(approach_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    prompt_version = excluded.prompt_version,
                    updated_at = ''' + ("to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')"
                                      if is_postgres(conn) else "datetime('now')") + '''
            ''', (
                approach["id"], approach["name"], approach["prompt_version"]
            ))
        conn.commit()
    return get_genai_rankings()


def get_genai_rankings():
    """Return GenAI approaches ordered by current Elo rating."""
    _init_db()
    with closing(connect(DB_FILE)) as conn:
        rows = conn.execute('''
            SELECT approach_id, display_name, prompt_version, rating,
                   wins, losses, ties, comparisons, updated_at
            FROM genai_approach_ratings
            ORDER BY rating DESC, comparisons DESC, approach_id ASC
        ''').fetchall()
    return [
        {
            "approach_id": row[0],
            "display_name": row[1],
            "prompt_version": row[2],
            "rating": round(row[3], 2),
            "wins": row[4],
            "losses": row[5],
            "ties": row[6],
            "comparisons": row[7],
            "updated_at": row[8],
        }
        for row in rows
    ]


def get_genai_history(limit=10):
    """Return recent pairwise outcomes for dashboard auditing."""
    _init_db()
    with closing(connect(DB_FILE)) as conn:
        rows = conn.execute('''
            SELECT comparison_id, approach_a, approach_b, preferred,
                   rating_a_after - rating_a_before,
                   rating_b_after - rating_b_before,
                   created_at
            FROM genai_elo_events
            ORDER BY id DESC
            LIMIT ?
        ''', (limit,)).fetchall()
    return [
        {
            "comparison_id": row[0],
            "approach_a": row[1],
            "approach_b": row[2],
            "preferred": row[3],
            "delta_a": round(row[4], 2),
            "delta_b": round(row[5], 2),
            "created_at": row[6],
        }
        for row in rows
    ]


def record_genai_preference(comparison_id, approach_a, approach_b, preferred, k=32):
    """Record one preference and update both Elo ratings atomically.

    Returns ``(recorded, rankings)``. Reusing a comparison ID is idempotent and
    never updates ratings a second time.
    """
    _init_db()
    with closing(connect(DB_FILE, timeout=10.0)) as conn:
        if not is_postgres(conn):
            conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("BEGIN IMMEDIATE")
        if is_postgres(conn):
            conn.execute('SELECT pg_advisory_xact_lock(hashtext(?))',
                         (comparison_id,))
        existing = conn.execute(
            "SELECT 1 FROM genai_elo_events WHERE comparison_id = ?",
            (comparison_id,),
        ).fetchone()
        if existing:
            conn.commit()
            return False, get_genai_rankings()

        rows = conn.execute('''
            SELECT approach_id, rating
            FROM genai_approach_ratings
            WHERE approach_id IN (?, ?)
            ORDER BY approach_id
        ''' + (' FOR UPDATE' if is_postgres(conn) else ''),
        (approach_a, approach_b)).fetchall()
        ratings = dict(rows)
        if len(ratings) != 2:
            conn.rollback()
            raise ValueError("Both approaches must be registered before voting")

        rating_a = ratings[approach_a]
        rating_b = ratings[approach_b]
        expected_a = 1 / (1 + math.pow(10, (rating_b - rating_a) / 400))
        expected_b = 1 - expected_a
        score_a = 0.5 if preferred == "tie" else float(preferred == approach_a)
        score_b = 1 - score_a
        new_a = rating_a + k * (score_a - expected_a)
        new_b = rating_b + k * (score_b - expected_b)

        if preferred == "tie":
            outcome_a = outcome_b = (0, 0, 1)
        elif preferred == approach_a:
            outcome_a, outcome_b = (1, 0, 0), (0, 1, 0)
        else:
            outcome_a, outcome_b = (0, 1, 0), (1, 0, 0)

        for approach_id, rating, outcome in (
            (approach_a, new_a, outcome_a),
            (approach_b, new_b, outcome_b),
        ):
            conn.execute('''
                UPDATE genai_approach_ratings
                SET rating = ?, wins = wins + ?, losses = losses + ?,
                    ties = ties + ?, comparisons = comparisons + 1,
                    updated_at = ''' + ("to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')"
                                      if is_postgres(conn) else "datetime('now')") + '''
                WHERE approach_id = ?
            ''', (rating, *outcome, approach_id))

        conn.execute('''
            INSERT INTO genai_elo_events
                (comparison_id, approach_a, approach_b, preferred,
                 rating_a_before, rating_b_before, rating_a_after, rating_b_after)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            comparison_id, approach_a, approach_b, preferred,
            rating_a, rating_b, new_a, new_b,
        ))
        conn.commit()

    return True, get_genai_rankings()
