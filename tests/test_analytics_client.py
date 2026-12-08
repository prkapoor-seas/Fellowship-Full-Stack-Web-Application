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
