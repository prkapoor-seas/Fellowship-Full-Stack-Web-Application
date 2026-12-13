import json

import analytics_client


class FakeResponse:
    def __init__(self, payload=b"{}"):
        self.payload = payload
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def read(self):
        return self.payload

    def close(self):
        self.closed = True


def test_get_variant_encodes_parameters(monkeypatch):
    captured = {}

    def fake_urlopen(url, timeout):
        captured["url"] = url
        captured["timeout"] = timeout
        return FakeResponse(b'{"variant":"B"}')

    monkeypatch.setattr(analytics_client.urllib.request, "urlopen", fake_urlopen)
    assert analytics_client.get_variant("signup box", "visitor/1", "A") == "B"
    assert "test=signup+box" in captured["url"]
    assert "visitor=visitor%2F1" in captured["url"]


def test_get_variant_returns_default_on_bad_response(monkeypatch):
    monkeypatch.setattr(
        analytics_client.urllib.request,
        "urlopen",
        lambda *args, **kwargs: FakeResponse(b"not-json"),
    )
    assert analytics_client.get_variant("signup", "v1", "A") == "A"


def test_log_event_starts_daemon_worker_with_json_payload(monkeypatch):
    captured = {}

    class ImmediateThread:
        def __init__(self, target, args, daemon):
            captured["daemon"] = daemon
            self.target = target
            self.args = args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(analytics_client.threading, "Thread", ImmediateThread)
    monkeypatch.setattr(
        analytics_client,
        "_post",
        lambda url, payload: captured.update(url=url, payload=json.loads(payload)),
    )

    analytics_client.log_event("click", "signup", "v1", "A")
    assert captured["daemon"] is True
    assert captured["payload"]["variant"] == "A"
    assert captured["payload"]["event"] == "click"


def test_post_swallows_network_errors(monkeypatch):
    monkeypatch.setattr(
        analytics_client.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
    )
    analytics_client._post("http://analytics/events", b"{}")


def test_registers_genai_approaches_with_analytics(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        analytics_client,
        "_post_json",
        lambda url, value: captured.update(url=url, value=value) or {"approaches": []},
    )

    result = analytics_client.register_genai_approaches([
        {"id": "structured", "name": "Structured", "prompt_version": "v1"}
    ])

    assert captured["url"].endswith("/genai/approaches")
    assert captured["value"]["approaches"][0]["id"] == "structured"
    assert result == {"approaches": []}


def test_records_genai_preference_synchronously(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        analytics_client,
        "_post_json",
        lambda url, value: captured.update(url=url, value=value) or {"recorded": True},
    )

    assert analytics_client.record_genai_preference("cmp-1", "a", "b", "a") is True
    assert captured["url"].endswith("/genai/preferences")
    assert captured["value"]["preferred"] == "a"


def test_genai_preference_returns_false_when_analytics_is_unavailable(monkeypatch):
    monkeypatch.setattr(analytics_client, "_post_json", lambda *args: None)
    assert analytics_client.record_genai_preference("cmp-1", "a", "b", "a") is False
