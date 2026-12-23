# LabsAtYale

LabsAtYale is a research fellowship platform for students and faculty. Students discover opportunities, apply, and coordinate interviews; faculty post positions, review applicants, and make decisions. AI helps draft descriptions, summarize résumés, recommend relevant fellowships, and compose messages, while people remain responsible for what they submit and decide.

## What you can do

| Student | Faculty |
| --- | --- |
| Browse fellowships, labs, and faculty; save opportunities | Post fellowships and draft descriptions from a lab website |
| Upload a résumé, apply, and track application status | Review résumés and fellowship-specific AI Insights |
| Get résumé-based recommendations for eligible positions | Accept or reject applicants with final decisions |
| Message faculty and respond to interview offers | Message applicants and propose interview times |

Eligibility uses a **minimum standing**: a student at or above the stated level can apply, including Master's students for positions with undergraduate minimums. AI recommendations show rationale; they do not decide admissions. Faculty can compare two generated position descriptions and choose a preferred draft. The analytics service records those preferences and updates each generation approach's Elo rating.

### Messages and interviews

Each application has a private conversation. Students open it from **Applications**; faculty use **Applicants** or **Messages**. Both can ask the AI assistant to draft or revise a reply, edit it, then send it. Final accept or reject decisions close the conversation and prevent another application to the same position.

Faculty can request interview slots in ordinary language. The assistant uses the conversation for requested dates, availability, and interview length (30 minutes by default). With both Google Calendars connected, it checks busy periods before offering times. Students can choose or decline an offer; either participant can cancel or reschedule a booking. The app sends scheduling updates in Messages, while Google Calendar handles event invitations and cancellations.

![Messages inbox showing fellowship conversations and decisions](readme/MessagesInbox.png)

![Application conversation with messages and a booked interview](readme/MessagesConversation.png)

![AI reply drafting inside the message composer](readme/MessagesAIDraft.png)

## Architecture

| Component | Responsibility |
| --- | --- |
| `web/` | Flask pages, authentication, applications, messaging, AI features, and calendar routes |
| `analytics/` | A/B metrics dashboard and Elo ratings for GenAI approaches |
| `postgres` | Separate `labsatyale` and `labsatyale_analytics` databases on one PostgreSQL server |
| `calendar-worker` | Background calendar operations and application email delivery |
| `message-mailer` | Delivery of previously queued conversation emails |

Docker Compose runs these services together. The web app calls analytics over HTTP; it does not share the analytics database. LangChain manages the Gemini résumé and description pipelines. AI results are cached and usage is rate limited per feature. The optional [browser assistant](browser_assistant/README.md) uses Playwright, Browser Use, and Gemini for read-only exploration of public pages.

## Run locally

**Prerequisite:** Docker Desktop with Docker Compose. From the repository root:

```bash
cp .env.example .env
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Put the generated value in `.env` as `APP_SECRET_KEY`, set a unique `POSTGRES_PASSWORD`, then start the services:

```bash
docker compose up -d --build
docker compose ps
```

Open the [web app](http://localhost:8080) or the [analytics dashboard](http://localhost:8000). Sign up as a student or lab member to use the authenticated features. To inspect failures, run `docker compose logs -f web` or `docker compose logs -f calendar-worker`. Stop the services with `docker compose down`; PostgreSQL data remains in its named volume.

| `.env` setting | Needed for |
| --- | --- |
| `APP_SECRET_KEY`, `POSTGRES_PASSWORD` | Required local startup and persistent databases |
| `GEMINI_API_KEY` | AI descriptions, insights, recommendations, replies, and natural-language scheduling |
| `SMTP_EMAIL`, `SMTP_PASSWORD` | Account, opportunity, and acceptance emails |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `CALENDAR_TOKEN_KEY` | Google Calendar connection and scheduling |

See [`.env.example`](.env.example) for optional settings and defaults. Keep `.env` private. A new PostgreSQL volume initializes its schema automatically; for an existing database, apply outstanding files in [`postgres/migrations/`](postgres/migrations/) in numeric order.

### Connect Google Calendar

Enable the Google Calendar API in Google Cloud and create an OAuth **Web application** client. Register `http://localhost:8080/calendar/callback` as an authorized redirect URI and, while the consent screen is in testing mode, add the faculty and student accounts as test users. Put the client ID and secret in `.env` and generate `CALENDAR_TOKEN_KEY` with:

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep this key: changing it requires users to reconnect. The callback URL defaults to localhost; set `GOOGLE_OAUTH_REDIRECT_URI` to a matching registered URL for another environment. Faculty and students connect their calendars from the application conversation.

## Test and deploy

Install the service dependencies in a Python environment and run the tests:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r web/requirements.txt -r analytics/requirements.txt
python -m pytest -q
```

[GitHub Actions](.github/workflows/tests.yml) runs unit tests and PostgreSQL integration tests on pull requests and pushes to `main`. The [PR summary workflow](.github/workflows/pr-llm-summary.yml) posts an AI summary after tests finish; it needs a repository Actions secret named `GEMINI_API_KEY`, separate from the local `.env` key.

For Minikube deployment, PostgreSQL migration, and canary releases, follow the [Kubernetes guide](k8s/README.md). The optional [browser assistant guide](browser_assistant/README.md) covers its own installation and example tasks.

## Team

Pranay Raj Kapoor (`prk25`), Tina Li (`tl853`), Teresa Nguyen (`ttn23`), and Emmett Seto (`exs4`).
