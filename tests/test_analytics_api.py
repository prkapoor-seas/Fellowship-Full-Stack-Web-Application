from analytics import app as analytics_app


def test_health_and_variant_endpoints(monkeypatch):
    client = analytics_app.app.test_client()
    monkeypatch.setattr(analytics_app.assign, "variant_for", lambda test, visitor: "B")
    monkeypatch.setattr(analytics_app.assign, "all_variants", lambda visitor: {"signup": "A"})

    assert client.get("/healthz").get_json() == {"status": "ok"}
    assert client.get("/variant?test=signup&visitor=v1").get_json() == {
        "test": "signup",
        "variant": "B",
    }
    assert client.get("/variants?visitor=v1").get_json() == {"signup": "A"}


def test_events_requires_event_and_test():
    client = analytics_app.app.test_client()
    response = client.post("/events", json={"event": "signup_click"})
    assert response.status_code == 400
    assert "required" in response.get_json()["error"]


def test_events_derives_variant_and_records_payload(monkeypatch):
    client = analytics_app.app.test_client()
    recorded = []
    monkeypatch.setattr(analytics_app.assign, "variant_for", lambda test, visitor: "A")
    monkeypatch.setattr(analytics_app.store, "write_ab_log", recorded.append)

    response = client.post(
        "/events",
        json={"event": "signup_click", "test": "signup", "visitor": "v1"},
    )

    assert response.status_code == 202
    assert recorded[0]["variant"] == "A"
    assert recorded[0]["visitor"] == "v1"
    assert recorded[0]["timestamp"]


def test_events_preserves_explicit_variant_and_timestamp(monkeypatch):
    client = analytics_app.app.test_client()
    recorded = []
    monkeypatch.setattr(analytics_app.store, "write_ab_log", recorded.append)

    client.post(
        "/events",
        json={
            "event": "view",
            "test": "signup",
            "visitor": "v2",
            "variant": "B",
            "timestamp": "2026-01-02T03:04:05",
        },
    )

    assert recorded[0]["variant"] == "B"
    assert recorded[0]["timestamp"] == "2026-01-02T03:04:05"


def test_metrics_and_dashboard_escape_dynamic_values(monkeypatch):
    client = analytics_app.app.test_client()
    monkeypatch.setattr(analytics_app.assign, "load_tests", lambda: {"<test>": {}})
    monkeypatch.setattr(
        analytics_app.store,
        "summarize",
        lambda test: [{
            "variant": "<A>",
            "impressions": 2,
            "actions": {"<click>": 1},
            "conversion_rate": 0.5,
        }],
    )

    metrics = client.get("/metrics/signup").get_json()
    dashboard = client.get("/").get_data(as_text=True)

    assert metrics["summary"][0]["impressions"] == 2
    assert "&lt;test&gt;" in dashboard
    assert "&lt;A&gt;" in dashboard
    assert "<A>" not in dashboard
