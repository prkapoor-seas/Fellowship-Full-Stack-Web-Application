from sqlite3 import connect

import database
import fellowship


def test_ai_result_cache_round_trip_and_replacement(tmp_path, monkeypatch):
    database_path = tmp_path / "ai.sqlite"
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))
    monkeypatch.setattr(database.time, "time", lambda: 1000)

    assert database.get_cached_ai_result("key") is None
    database.cache_ai_result("key", "faculty_insights", "faculty1", {"value": 1})
    assert database.get_cached_ai_result("key") == {"value": 1}

    database.cache_ai_result("key", "faculty_insights", "faculty1", {"value": 2})
    assert database.get_cached_ai_result("key") == {"value": 2}


def test_rate_limit_is_scoped_by_user_and_operation(tmp_path, monkeypatch):
    database_path = tmp_path / "ai.sqlite"
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))
    monkeypatch.setattr(database.time, "time", lambda: 1000)

    assert database.consume_ai_rate_limit("user1", "insights", 2, 60) == (True, 0)
    assert database.consume_ai_rate_limit("user1", "insights", 2, 60) == (True, 0)
    allowed, retry_after = database.consume_ai_rate_limit("user1", "insights", 2, 60)
    assert allowed is False
    assert retry_after == 60
    assert database.consume_ai_rate_limit("user2", "insights", 2, 60) == (True, 0)
    assert database.consume_ai_rate_limit("user1", "recommendations", 2, 60) == (True, 0)


def test_rate_limit_allows_request_after_window(tmp_path, monkeypatch):
    database_path = tmp_path / "ai.sqlite"
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))
    now = {"value": 1000}
    monkeypatch.setattr(database.time, "time", lambda: now["value"])

    assert database.consume_ai_rate_limit("user1", "insights", 1, 60) == (True, 0)
    assert database.consume_ai_rate_limit("user1", "insights", 1, 60)[0] is False
    now["value"] = 1061
    assert database.consume_ai_rate_limit("user1", "insights", 1, 60) == (True, 0)


def test_cache_key_changes_with_resume_context_prompt_or_model(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "model-a")
    base = fellowship._ai_cache_key("faculty_insights", b"resume", {"job": "one"})

    assert fellowship._ai_cache_key(
        "faculty_insights", b"new resume", {"job": "one"}
    ) != base
    assert fellowship._ai_cache_key(
        "faculty_insights", b"resume", {"job": "two"}
    ) != base
    monkeypatch.setenv("GEMINI_MODEL", "model-b")
    assert fellowship._ai_cache_key(
        "faculty_insights", b"resume", {"job": "one"}
    ) != base


def test_ai_usage_tables_are_created_lazily(tmp_path, monkeypatch):
    database_path = tmp_path / "ai.sqlite"
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))

    database.get_cached_ai_result("missing")

    with connect(database_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert {"ai_result_cache", "ai_rate_events"}.issubset(tables)


def test_description_comparison_is_private_and_can_only_be_voted_once(tmp_path, monkeypatch):
    database_path = tmp_path / "ai.sqlite"
    monkeypatch.setattr(database, "_DATABASE_URL", str(database_path))
    monkeypatch.setattr(database.time, "time", lambda: 1000)
    database.create_description_comparison(
        "cmp-1", "faculty1", "structured", "research_focused", "Draft A", "Draft B"
    )

    assert database.get_description_comparison("cmp-1", "faculty2") is None
    comparison = database.get_description_comparison("cmp-1", "faculty1")
    assert comparison["approach_a"] == "structured"
    assert comparison["description_b"] == "Draft B"
    assert comparison["preferred"] is None

    assert database.mark_description_preference("cmp-1", "faculty1", "structured") is True
    assert database.mark_description_preference("cmp-1", "faculty1", "research_focused") is False
    assert database.get_description_comparison("cmp-1", "faculty1")["preferred"] == "structured"
