import importlib.util
from pathlib import Path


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
