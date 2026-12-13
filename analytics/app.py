"""
Analytics service -- HTTP API for A/B testing.

This is one of the two backend services (the other is the main Flask
application). It owns ab_tests.json and the ab_events.sqlite event store; the
main app talks to it over HTTP via analytics_client.py.

Endpoints:
    GET  /healthz             liveness / readiness probe
    GET  /variant             ?test=<name>&visitor=<id>  -> {"test", "variant"}
    GET  /variants            ?visitor=<id>              -> {test: variant, ...}
    POST /events              {event, test, visitor, variant?, timestamp?}
    GET  /metrics/<test>      per-variant conversion summary

Run locally:   python -m analytics.app        (or: gunicorn analytics.app:app)
"""

import os
from datetime import datetime
from flask import Flask, jsonify, render_template, request

from analytics import assign, store

app = Flask(__name__)

@app.get("/")
def dashboard():
    """Professional overview of experiments and GenAI approach rankings."""
    experiments = []
    for name in assign.load_tests():
        summary = store.summarize(name)
        impressions = sum(row["impressions"] for row in summary)
        actions = sum(sum(row["actions"].values()) for row in summary)
        experiments.append({
            "name": name,
            "summary": summary,
            "impressions": impressions,
            "actions": actions,
            "conversion_rate": actions / impressions if impressions else 0,
        })
    rankings = store.get_genai_rankings()
    return render_template(
        "dashboard.html",
        overview=store.analytics_overview(),
        experiments=experiments,
        rankings=rankings,
        elo_history=store.get_genai_history(),
        generated_at=datetime.now().strftime("%b %d, %Y · %I:%M %p"),
    )


@app.get("/healthz")
def healthz():
    return jsonify(status="ok")


@app.get("/variant")
def variant():
    test = request.args.get("test", "")
    visitor = request.args.get("visitor", "")
    return jsonify(test=test, variant=assign.variant_for(test, visitor))


@app.get("/variants")
def variants():
    return jsonify(assign.all_variants(request.args.get("visitor", "")))


@app.post("/events")
def events():
    data = request.get_json(silent=True) or {}
    test = data.get("test")
    event = data.get("event")
    if not event or not test:
        return jsonify(error="'event' and 'test' are required"), 400

    variant_value = data.get("variant")
    if variant_value is None:
        variant_value = assign.variant_for(test, data.get("visitor"))

    store.write_ab_log({
        "event": event,
        "test": test,
        "variant": variant_value,
        "visitor": data.get("visitor"),
        "timestamp": data.get("timestamp") or datetime.now().isoformat(),
    })
    return jsonify(status="recorded"), 202


@app.get("/metrics/<test>")
def metrics(test):
    return jsonify(test=test, summary=store.summarize(test))


@app.get("/genai/approaches")
def genai_approaches():
    return jsonify(approaches=store.get_genai_rankings())


@app.post("/genai/approaches")
def register_genai_approaches():
    data = request.get_json(silent=True) or {}
    approaches = data.get("approaches")
    if not isinstance(approaches, list) or not approaches:
        return jsonify(error="'approaches' must be a non-empty list"), 400
    required = {"id", "name", "prompt_version"}
    if any(not isinstance(item, dict) or not required <= item.keys() for item in approaches):
        return jsonify(error="Each approach requires id, name, and prompt_version"), 400
    if any(not all(str(item[key]).strip() for key in required) for item in approaches):
        return jsonify(error="Approach fields cannot be empty"), 400
    normalized = [
        {key: str(item[key]).strip() for key in required}
        for item in approaches
    ]
    return jsonify(approaches=store.register_genai_approaches(normalized)), 201


@app.post("/genai/preferences")
def record_genai_preference():
    data = request.get_json(silent=True) or {}
    comparison_id = str(data.get("comparison_id") or "").strip()
    approach_a = str(data.get("approach_a") or "").strip()
    approach_b = str(data.get("approach_b") or "").strip()
    preferred = str(data.get("preferred") or "").strip()
    if not comparison_id or not approach_a or not approach_b:
        return jsonify(error="comparison_id, approach_a, and approach_b are required"), 400
    if approach_a == approach_b:
        return jsonify(error="Comparison approaches must be different"), 400
    if preferred not in {approach_a, approach_b, "tie"}:
        return jsonify(error="preferred must identify an approach or be 'tie'"), 400
    try:
        recorded, rankings = store.record_genai_preference(
            comparison_id, approach_a, approach_b, preferred
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(recorded=recorded, approaches=rankings), 201 if recorded else 200


@app.get("/genai/preferences")
def genai_preferences():
    try:
        limit = min(max(int(request.args.get("limit", 10)), 1), 100)
    except ValueError:
        return jsonify(error="limit must be an integer"), 400
    return jsonify(preferences=store.get_genai_history(limit))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
