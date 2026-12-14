import importlib.util
from pathlib import Path

import pytest
from google.genai import errors


SCRIPT_PATH = Path(__file__).parents[1] / ".github" / "scripts" / "summarize_pr.py"
SPEC = importlib.util.spec_from_file_location("summarize_pr", SCRIPT_PATH)
summarize_pr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(summarize_pr)


def test_collect_pr_changes_truncates_untrusted_patch(monkeypatch):
    monkeypatch.setattr(
        summarize_pr,
        "github_request",
        lambda url, token: [{
            "filename": "app.py",
            "status": "modified",
            "additions": 2,
            "deletions": 1,
            "patch": "+new line\n-old line\n" * 20,
        }],
    )

    changes = summarize_pr.collect_pr_changes(
        "https://api.github.test", "owner/repo", 12, "token", max_chars=120
    )

    assert len(changes) == 120
    assert "app.py" in changes


def test_upsert_comment_updates_existing_bot_comment(monkeypatch):
    calls = []

    def fake_request(url, token, method="GET", payload=None):
        calls.append((url, method, payload))
        if method == "GET":
            return [{
                "url": "https://api.github.test/comments/99",
                "body": summarize_pr.COMMENT_MARKER,
                "user": {"type": "Bot"},
            }]
        return {}

    monkeypatch.setattr(summarize_pr, "github_request", fake_request)
    summarize_pr.upsert_comment(
        "https://api.github.test", "owner/repo", 12, "token", "Summary text"
    )

    assert calls[-1][0] == "https://api.github.test/comments/99"
    assert calls[-1][1] == "PATCH"
    assert "Summary text" in calls[-1][2]["body"]


def test_upsert_comment_creates_comment_when_marker_is_missing(monkeypatch):
    calls = []

    def fake_request(url, token, method="GET", payload=None):
        calls.append((url, method, payload))
        return [] if method == "GET" else {}

    monkeypatch.setattr(summarize_pr, "github_request", fake_request)
    summarize_pr.upsert_comment(
        "https://api.github.test", "owner/repo", 12, "token", "New summary"
    )

    assert calls[-1][1] == "POST"
    assert calls[-1][0].endswith("/issues/12/comments")


def test_generate_summary_rejects_empty_llm_response(monkeypatch):
    class FakeModels:
        def generate_content(self, **kwargs):
            return type("Response", (), {"text": ""})()

    class FakeClient:
        models = FakeModels()

    monkeypatch.setattr(summarize_pr.genai, "Client", lambda **kwargs: FakeClient())
    try:
        summarize_pr.generate_summary(
            "key", "model", {"title": "Title", "body": "Body"}, "patch"
        )
    except RuntimeError as exc:
        assert "empty summary" in str(exc)
    else:
        raise AssertionError("Expected an empty LLM response to fail")


def test_completed_pr_run_resolves_current_pr(monkeypatch):
    calls = []

    def fake_request(url, token):
        calls.append(url)
        return {
            "number": 12, "state": "open", "draft": False,
            "head": {"sha": "commit123"},
            "base": {"repo": {"full_name": "owner/repo"}},
        }

    monkeypatch.setattr(summarize_pr, "github_request", fake_request)
    event = {"workflow_run": {
        "event": "pull_request", "head_sha": "commit123",
        "pull_requests": [{"number": 12}],
    }}
    result = summarize_pr.get_current_pull_request(
        event, "https://api.github.test", "owner/repo", "token"
    )
    assert result["number"] == 12
    assert calls == ["https://api.github.test/repos/owner/repo/pulls/12"]


def test_completed_pr_run_includes_draft_but_skips_stale_or_closed_pr(monkeypatch):
    event = {"workflow_run": {
        "event": "pull_request", "head_sha": "old-commit",
        "pull_requests": [{"number": 12}],
    }}
    for state, draft, head_sha, expected in [
        ("open", True, "old-commit", True),
        ("open", False, "new-commit", False),
        ("closed", False, "old-commit", False),
    ]:
        monkeypatch.setattr(summarize_pr, "github_request", lambda url, token: {
            "number": 12, "state": state, "draft": draft,
            "head": {"sha": head_sha},
            "base": {"repo": {"full_name": "owner/repo"}},
        })
        result = summarize_pr.get_current_pull_request(
            event, "https://api.github.test", "owner/repo", "token"
        )
        assert (result is not None) == expected


def test_completed_pr_run_finds_fork_pr_without_embedded_association(monkeypatch):
    calls = []

    def fake_request(url, token):
        calls.append(url)
        if url.endswith("/pulls"):
            return [{"number": 12}]
        return {
            "number": 12, "state": "open", "draft": False,
            "head": {"sha": "commit123"},
            "base": {"repo": {"full_name": "owner/repo"}},
        }

    monkeypatch.setattr(summarize_pr, "github_request", fake_request)
    event = {"workflow_run": {
        "event": "pull_request", "head_sha": "commit123",
        "pull_requests": [],
    }}
    assert summarize_pr.get_current_pull_request(
        event, "https://api.github.test", "owner/repo", "token"
    )["number"] == 12
    assert calls[0].endswith("/commits/commit123/pulls")


def test_summary_uses_fallback_after_temporary_outage(monkeypatch):
    tried = []

    class Models:
        def generate_content(self, *, model, config, contents):
            tried.append(model)
            if model == 'gemini-3.5-flash-lite':
                raise errors.ServerError(503, {'error': {'message': 'high demand'}})
            return type('Response', (), {'text': '## Overview\nRecovered summary'})()

    class Client:
        models = Models()

    monkeypatch.setattr(summarize_pr.genai, 'Client', lambda **kwargs: Client())
    monkeypatch.delenv('GEMINI_FALLBACK_MODEL', raising=False)
    result = summarize_pr.generate_summary(
        'test-key', 'gemini-3.5-flash-lite', {'title': 'Update', 'body': ''}, 'diff')
    assert result == '## Overview\nRecovered summary'
    assert tried == ['gemini-3.5-flash-lite', 'gemini-3.5-flash']


def test_summary_does_not_hide_persistent_failure(monkeypatch):
    class Models:
        def generate_content(self, **kwargs):
            raise errors.ServerError(503, {'error': {'message': 'high demand'}})

    class Client:
        models = Models()

    monkeypatch.setattr(summarize_pr.genai, 'Client', lambda **kwargs: Client())
    with pytest.raises(errors.ServerError):
        summarize_pr.generate_summary(
            'test-key', 'gemini-3.5-flash-lite', {'title': 'Update'}, 'diff')
