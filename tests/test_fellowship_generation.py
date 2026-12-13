from sqlite3 import connect

from Users import AuthUser
import fellowship


def _login_faculty(client, monkeypatch):
    user = AuthUser("faculty1", "Test", "Faculty", "faculty@yale.edu", "faculty")
    monkeypatch.setattr(fellowship, "get_user_by_netid", lambda query: user)
    with client.session_transaction() as session:
        session["_user_id"] = user.net_id
        session["_fresh"] = True


def _route_database(tmp_path, monkeypatch):
    path = tmp_path / "web.sqlite"
    with connect(path) as conn:
        conn.executescript('''
            CREATE TABLE labs (faculty_net_id TEXT, website TEXT);
            INSERT INTO labs VALUES ('faculty1', 'https://example.edu');
        ''')
    real_connect = connect
    monkeypatch.setattr(
        fellowship,
        "connect",
        lambda database, *args, **kwargs: real_connect(path, *args, **kwargs),
    )


def _stub_generation_dependencies(monkeypatch):
    monkeypatch.setattr(
        fellowship, "_extract_website_content", lambda website: {"body": "Lab research"}
    )
    monkeypatch.setattr(
        fellowship.analytics_client, "register_genai_approaches", lambda approaches: {}
    )


def test_explicit_generation_approach_returns_description(client, tmp_path, monkeypatch):
    _login_faculty(client, monkeypatch)
    _route_database(tmp_path, monkeypatch)
    _stub_generation_dependencies(monkeypatch)
    captured = {}

    def generate(content, approach, name, faculty):
        captured.update(approach=approach, name=name, faculty=faculty)
        return "Generated description", False

    monkeypatch.setattr(fellowship, "_generate_description_with_cache", generate)
    response = client.post("/fellowships/generate_description", json={
        "mode": "generate",
        "approach": "student_focused",
        "fellowship_name": "Summer Fellowship",
    })

    assert response.status_code == 200
    assert response.get_json()["description"] == "Generated description"
    assert response.get_json()["approach"] == "student_focused"
    assert captured == {
        "approach": "student_focused",
        "name": "Summer Fellowship",
        "faculty": "faculty1",
    }


def test_unknown_generation_approach_is_rejected(client, tmp_path, monkeypatch):
    _login_faculty(client, monkeypatch)
    _route_database(tmp_path, monkeypatch)
    _stub_generation_dependencies(monkeypatch)
    response = client.post(
        "/fellowships/generate_description",
        json={"mode": "generate", "approach": "unknown"},
    )
    assert response.status_code == 400


def test_compare_returns_blinded_distinct_candidates(client, tmp_path, monkeypatch):
    _login_faculty(client, monkeypatch)
    _route_database(tmp_path, monkeypatch)
    _stub_generation_dependencies(monkeypatch)
    saved = {}
    monkeypatch.setattr(
        fellowship,
        "_generate_description_with_cache",
        lambda content, approach, name, faculty: (f"Draft from {approach}", False),
    )
    monkeypatch.setattr(
        fellowship,
        "create_description_comparison",
        lambda comparison_id, faculty, approach_a, approach_b, description_a, description_b:
            saved.update(
                comparison_id=comparison_id,
                faculty=faculty,
                approaches={approach_a, approach_b},
            ),
    )

    response = client.post(
        "/fellowships/generate_description", json={"mode": "compare", "compare": True}
    )
    payload = response.get_json()

    assert response.status_code == 200
    assert {candidate["slot"] for candidate in payload["candidates"]} == {"A", "B"}
    assert all("approach" not in candidate for candidate in payload["candidates"])
    assert len(saved["approaches"]) == 2
    assert saved["faculty"] == "faculty1"


def test_preference_maps_screen_slot_to_hidden_approach(client, monkeypatch):
    _login_faculty(client, monkeypatch)
    calls = []
    monkeypatch.setattr(
        fellowship.analytics_client, "register_genai_approaches", lambda approaches: {}
    )
    monkeypatch.setattr(fellowship, "get_description_comparison", lambda *args: {
        "approach_a": "structured",
        "approach_b": "research_focused",
        "preferred": None,
    })
    monkeypatch.setattr(
        fellowship.analytics_client,
        "record_genai_preference",
        lambda comparison_id, approach_a, approach_b, preferred:
            calls.append((comparison_id, approach_a, approach_b, preferred)) or True,
    )
    monkeypatch.setattr(fellowship, "mark_description_preference", lambda *args: True)

    response = client.post("/fellowships/generate_description", json={
        "mode": "preference", "comparison_id": "cmp-1", "preferred": "B"
    })

    assert response.status_code == 200
    assert calls == [("cmp-1", "structured", "research_focused", "research_focused")]


def test_preference_is_not_finalized_when_analytics_is_down(client, monkeypatch):
    _login_faculty(client, monkeypatch)
    monkeypatch.setattr(
        fellowship.analytics_client, "register_genai_approaches", lambda approaches: {}
    )
    monkeypatch.setattr(fellowship, "get_description_comparison", lambda *args: {
        "approach_a": "structured", "approach_b": "student_focused", "preferred": None
    })
    monkeypatch.setattr(
        fellowship.analytics_client, "record_genai_preference", lambda *args: False
    )
    monkeypatch.setattr(
        fellowship,
        "mark_description_preference",
        lambda *args: (_ for _ in ()).throw(AssertionError("must remain retryable")),
    )

    response = client.post("/fellowships/generate_description", json={
        "mode": "preference", "comparison_id": "cmp-1", "preferred": "A"
    })
    assert response.status_code == 503


def test_description_cache_hit_skips_rate_limit_and_model(monkeypatch):
    monkeypatch.setattr(
        fellowship, "get_cached_ai_result", lambda cache_key: {"description": "Cached draft"}
    )
    monkeypatch.setattr(
        fellowship,
        "consume_ai_rate_limit",
        lambda *args: (_ for _ in ()).throw(AssertionError("cache hits are free")),
    )
    monkeypatch.setattr(
        fellowship,
        "generate_job_description",
        lambda *args: (_ for _ in ()).throw(AssertionError("cache hits skip Gemini")),
    )

    result = fellowship._generate_description_with_cache(
        {"body": "Lab"}, "structured", "Fellowship", "faculty1"
    )
    assert result == ("Cached draft", True)


def test_description_rate_limit_blocks_model_call(monkeypatch):
    monkeypatch.setattr(fellowship, "get_cached_ai_result", lambda cache_key: None)
    monkeypatch.setattr(fellowship, "consume_ai_rate_limit", lambda *args: (False, 90))
    monkeypatch.setattr(
        fellowship,
        "generate_job_description",
        lambda *args: (_ for _ in ()).throw(AssertionError("limited requests skip Gemini")),
    )

    try:
        fellowship._generate_description_with_cache(
            {"body": "Lab"}, "structured", "Fellowship", "faculty1"
        )
    except fellowship._DescriptionRateLimitError as exc:
        assert exc.retry_after == 90
    else:
        raise AssertionError("Expected rate-limit error")
