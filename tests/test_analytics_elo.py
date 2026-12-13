import pytest

from analytics import app as analytics_app
from analytics import store


@pytest.fixture
def elo_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_FILE", str(tmp_path / "analytics.sqlite"))
    monkeypatch.setattr(store, "_initialized", False)
    return store


def _register(store_module):
    return store_module.register_genai_approaches([
        {"id": "structured", "name": "Structured", "prompt_version": "v1"},
        {"id": "student", "name": "Student focused", "prompt_version": "v1"},
        {"id": "research", "name": "Research focused", "prompt_version": "v1"},
    ])


def test_registers_three_approaches_at_default_rating(elo_store):
    rankings = _register(elo_store)

    assert len(rankings) == 3
    assert {row["rating"] for row in rankings} == {1500.0}
    assert {row["approach_id"] for row in rankings} == {
        "structured", "student", "research"
    }


def test_preference_updates_elo_and_is_idempotent(elo_store):
    _register(elo_store)

    recorded, rankings = elo_store.record_genai_preference(
        "comparison-1", "structured", "student", "structured"
    )
    by_id = {row["approach_id"]: row for row in rankings}

    assert recorded is True
    assert by_id["structured"]["rating"] == 1516.0
    assert by_id["structured"]["wins"] == 1
    assert by_id["student"]["rating"] == 1484.0
    assert by_id["student"]["losses"] == 1

    recorded_again, duplicate_rankings = elo_store.record_genai_preference(
        "comparison-1", "structured", "student", "student"
    )
    assert recorded_again is False
    assert duplicate_rankings == rankings


def test_tie_records_comparison_without_moving_equal_ratings(elo_store):
    _register(elo_store)
    recorded, rankings = elo_store.record_genai_preference(
        "comparison-2", "structured", "research", "tie"
    )

    assert recorded is True
    tied = [row for row in rankings if row["approach_id"] in {"structured", "research"}]
    assert all(row["rating"] == 1500.0 for row in tied)
    assert all(row["ties"] == 1 for row in tied)


def test_preference_requires_registered_approaches(elo_store):
    _register(elo_store)
    with pytest.raises(ValueError, match="registered"):
        elo_store.record_genai_preference(
            "comparison-3", "structured", "missing", "structured"
        )


def test_genai_analytics_api_registers_votes_and_lists_history(elo_store):
    client = analytics_app.app.test_client()
    registration = client.post("/genai/approaches", json={"approaches": [
        {"id": "a", "name": "Approach A", "prompt_version": "v1"},
        {"id": "b", "name": "Approach B", "prompt_version": "v1"},
        {"id": "c", "name": "Approach C", "prompt_version": "v1"},
    ]})
    preference = client.post("/genai/preferences", json={
        "comparison_id": "cmp-1",
        "approach_a": "a",
        "approach_b": "b",
        "preferred": "b",
    })

    assert registration.status_code == 201
    assert len(registration.get_json()["approaches"]) == 3
    assert preference.status_code == 201
    assert preference.get_json()["recorded"] is True
    assert len(client.get("/genai/approaches").get_json()["approaches"]) == 3
    assert client.get("/genai/preferences").get_json()["preferences"][0][
        "comparison_id"
    ] == "cmp-1"


@pytest.mark.parametrize("payload", [
    {},
    {"comparison_id": "x", "approach_a": "a", "approach_b": "a", "preferred": "a"},
    {"comparison_id": "x", "approach_a": "a", "approach_b": "b", "preferred": "c"},
])
def test_genai_preference_api_rejects_invalid_payloads(elo_store, payload):
    response = analytics_app.app.test_client().post("/genai/preferences", json=payload)
    assert response.status_code == 400
