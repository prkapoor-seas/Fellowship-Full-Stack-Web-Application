# Analytics service

One of the two backend services. Owns the A/B test registry (`ab_tests.json`)
and the event store (`labsatyale_analytics` PostgreSQL database). The main application talks to it only
over HTTP (see `../web/analytics_client.py`).

## Run locally

```bash
# from the repo root
python -m analytics.app                 # dev server on :8000
# or
gunicorn -w 1 -b 0.0.0.0:8000 analytics.app:app
```

Set `ANALYTICS_DATABASE_URL` to the PostgreSQL connection URL. Docker Compose
sets this automatically.

## API

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET  | `/healthz` | Liveness / readiness probe |
| GET  | `/variant?test=<name>&visitor=<id>` | Variant for one test |
| GET  | `/variants?visitor=<id>` | `{test: variant}` for every test |
| POST | `/events` | Record an event `{event, test, visitor, variant?, timestamp?}` |
| GET  | `/metrics/<test>` | Per-variant impressions / actions / conversion rate |
| POST | `/genai/approaches` | Register versioned GenAI approaches without resetting ratings |
| GET | `/genai/approaches` | List approaches ranked by Elo score |
| POST | `/genai/preferences` | Record an idempotent pairwise preference and update Elo |
| GET | `/genai/preferences?limit=10` | Retrieve recent Elo outcomes |

The analytics dashboard at `/` combines A/B metrics with the GenAI approach
leaderboard and recent preference audit trail. Elo ratings start at 1500 and
use a K-factor of 32. A unique `comparison_id` guarantees that a preference is
applied no more than once.

Variant assignment is stateless: `sha256(visitor_id:test) % len(variants)`.
Same visitor + test always maps to the same variant, no storage required.

## Config

| Env var | Default | Meaning |
| ------- | ------- | ------- |
| `PORT` | `8000` | Port for the dev server (`__main__` only) |
| `ANALYTICS_DATABASE_URL` | Required | PostgreSQL connection URL for the analytics database |
