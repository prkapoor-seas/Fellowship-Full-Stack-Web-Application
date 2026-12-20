# LabsAtYale

A web application for discovering Yale research labs and fellowships, applying
to them, and helping faculty review and decide on student applications.

![LabsAtYale home page with the fully loaded hero image](readme/HomePageLoaded.png)

## Key features

- Searchable directories for fellowships, labs, and faculty.
- Student applications, saved fellowships, résumé uploads, and status tracking.
- LangChain-powered, résumé-based fellowship recommendations with supporting rationale.
- Faculty fellowship creation, applicant review, and accept/reject decisions.
- In-page PDF résumé viewing from the applicant table.
- Fellowship-specific AI Insights that summarize relevant experience,
  strongest matches, skills, research alignment, gaps, and suggested interview
  questions for faculty review.
- Faculty application decisions and a separate A/B analytics service.

## Team

| Name | NetID |
| ---- | ----- |
| Pranay Raj Kapoor | `prk25` |
| Tina Li | `tl853` |
| Teresa Nguyen | `ttn23` |
| Emmett Seto | `exs4` |

## Architecture

The web and analytics services communicate over HTTP and use separate databases
on the same PostgreSQL server.

| Folder | Service | Port | Owns |
| ------ | ------- | ---- | ---- |
| `web/` | Main Flask application (pages, auth, applications, decisions) | 8080 | `labsatyale` PostgreSQL database |
| `analytics/` | A/B variant assignment, event store, metrics API | 8000 | `labsatyale_analytics` PostgreSQL database, `ab_tests.json` |
| `postgres/` | PostgreSQL schema and initialization | 5432 (localhost only) | Persistent Compose volume |
| `browser_assistant/` | Read-only Playwright + Browser Use + Gemini assistant | CLI | Public website pages |

The web app never imports the analytics code — it calls the analytics service
through `web/analytics_client.py`, and degrades gracefully (short timeouts, safe
defaults) if the service is unavailable.

```
├── web/                     main application
│   ├── fellowship.py        routes
│   ├── database.py          data access
│   ├── Users.py             model classes
│   ├── analytics_client.py  HTTP client for the analytics service
│   ├── templates/  static/
│   ├── schema.sql  mock.sql
│   ├── requirements.txt  Dockerfile
├── analytics/               analytics service
│   ├── app.py               HTTP API + dashboard
│   ├── assign.py            stateless variant assignment
│   ├── store.py             PostgreSQL event store + metrics
│   ├── ab_tests.json  schema.sql
│   ├── requirements.txt  Dockerfile  README.md
├── browser_assistant/       read-only AI browser agent
│   ├── assistant.py         Playwright check + Browser Use agent
│   ├── requirements.txt  README.md
├── tests/
├── postgres/                PostgreSQL schemas and init scripts
├── scripts/                 SQLite-to-PostgreSQL migration
├── docker-compose.yml
├── pytest.ini
└── .env.example
```

## Running the application

Secrets are read from a local `.env` file (never committed). Copy the template
and fill it in:

```
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"   # value for APP_SECRET_KEY
```

`.env` keys:

| Key | Required | Purpose |
| --- | --- | --- |
| `APP_SECRET_KEY` | Yes | Signs Flask sessions and security tokens |
| `POSTGRES_PASSWORD` | Yes | Password for the PostgreSQL server and both service databases |
| `GEMINI_API_KEY` | For AI features | Generates fellowship descriptions and applicant AI Insights |
| `GEMINI_MODEL` | No | Overrides the Gemini model used by the LangChain résumé pipeline |
| `SMTP_EMAIL` | No | Sends opportunity, acceptance, signup, and password-reset emails |
| `SMTP_PASSWORD` | No | Authenticates the SMTP account |

## Pull request AI summaries

The `PR LLM Summary` GitHub Actions workflow runs after the `Tests` workflow
completes for an open pull request, including a draft. It sends a bounded
representation of the current PR patches to Gemini and creates or updates one
summary comment. Runs for outdated PR commits and closed PRs are skipped.

Add `GEMINI_API_KEY` under **Repository Settings → Secrets and variables →
Actions → Repository secrets**. You can optionally add a repository variable
named `GEMINI_MODEL`; otherwise the workflow uses `gemini-3.5-flash-lite`.
If Gemini temporarily returns a 502–504 error after retries, the workflow
tries `gemini-3.5-flash` once. Set `GEMINI_FALLBACK_MODEL` as a repository
variable to choose another fallback model.
If an older run fails with a temporary 503, use **Re-run failed jobs** in the
**PR LLM Summary** Actions run to retry that PR commit.
The local `.env` key is not available to GitHub Actions; the repository secret
must be configured separately.

The workflow uses `workflow_run` because GitHub blocks `pull_request_target`
by default for public repositories. It runs the summary script from the trusted
default branch and never executes PR code with the Gemini key or write token.
Workflow changes take effect after they are merged into the default branch.

## Interview calendar assistant (Docker Compose)

Students and faculty can draft and revise private replies using **Help me reply** in Messages. **Use draft** copies the suggestion into the composer. **Send message** delivers the reply to the recipient’s in-app inbox. Asking to schedule an interview opens the scheduling panel with the requested length.

Faculty and students connect Google Calendar from an application conversation.
Faculty sets the interview length, number of options, search window, and time
zone. If the student has not connected, the app invites them in Messages and
emails them a copy. Once both calendars are connected, the assistant checks
Busy periods and proposes shared weekday times (9 AM–5 PM) on the faculty
member's behalf. This guided flow does not call Gemini.

![Faculty interview scheduling assistant](readme/CalendarFacultyGuided.png)

![Student calendar connection in the interview assistant](readme/CalendarStudentConnected.png)

The student can choose a time or decline the offer. Booking rechecks both
calendars, creates a Google event, and sends faculty an **in-app message** (no
faculty email). Offers expire after 48 hours or shortly before the last option.
Either participant can cancel or reschedule a booked interview; rescheduling
cancels the old Google event before offering new times. The optional manual
scheduling form supports editable drafts and Gemini interpretation of natural
language requests. Manual AI requests are cached and limited to 15 per faculty
member per hour. Interview length comes from the faculty's latest explicit
message or scheduling request, with a 30-minute default. Scheduling updates
appear in Messages without application email copies; Google Calendar still
sends its event invitations and cancellations.

Calendar checks, interview proposals, bookings, cancellations, and acceptance,
signup, password-reset, and new-fellowship emails run in the `calendar-worker`
service. The `message-mailer` handles any previously queued conversation email
copies. Messages shows
pending cancellations and prompts users to reconnect when the daily Google
authorization check finds an invalid connection. Google does not provide a
reliable expiry date for every refresh token, so the worker tests the token
rather than predicting an expiry date. Manual interview drafts update on the
page when the worker finishes. A failed cancellation stays pending and can be
retried from the conversation.

### Set up Google Calendar locally

1. Enable the Google Calendar API in Google Cloud. Configure an OAuth consent
   screen and a Web application client with
   `http://localhost:8080/calendar/callback` as an authorized redirect URI.
   If the app is in testing mode, add both users as test users.
2. Put `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`,
   `GOOGLE_OAUTH_REDIRECT_URI`, and `CALENDAR_TOKEN_KEY` in the gitignored
   `.env`. Set `APP_BASE_URL` to the public site origin for password reset
   links (`http://localhost:8080` for local Compose). Generate the token encryption key with
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
   Keep the key; changing it requires users to reconnect.
3. For an existing Compose database, apply the migrations and rebuild web:

   ```bash
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/003_calendar_interviews.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/004_interview_declines.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/005_interview_cancellation.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/006_shared_calendar_assistant.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/007_background_jobs.sql
   docker compose up -d --build web calendar-worker message-mailer
   ```

   Check `docker compose ps calendar-worker message-mailer` and use
   `docker compose logs -f calendar-worker` to inspect delivery failures.

4. Log in as faculty, open **Messages**, and start guided scheduling in an
   applicant conversation. The student connects from the same conversation.
   Student access is read-only FreeBusy and calendar-list access; faculty access
   also permits creating and cancelling interview events.

Encrypted refresh tokens are stored in PostgreSQL. For deployment outside
localhost, register an HTTPS redirect URI and apply the migration and OAuth
configuration in that environment, including Minikube.

## Browser assistant

The optional browser assistant uses Playwright's local Chromium, Browser Use,
and Gemini to perform simple read-only tasks on LabsAtYale, such as searching
for fellowships or summarizing labs. Setup and examples are in
`browser_assistant/README.md`.

### With Docker

```
docker compose up --build
```

- Web app: http://localhost:8080
- Analytics dashboard: http://localhost:8000
- Message mailer: handles any previously queued conversation email copies
- Calendar worker: background calendar operations and application email delivery
- PostgreSQL: `localhost:5432`, with data in the `postgres-data` volume

For Minikube, follow [the Kubernetes release guide](k8s/README.md). It uses
commit-tagged images, verifies the PostgreSQL cutover, and starts canary
traffic at 0% until the new release has been checked directly.

### Migrating an existing Docker Compose installation

This section is only for older installations that still have their own SQLite
data. The repository no longer ships SQLite database files; new installations
use PostgreSQL.

Keep your original SQLite files and analytics volume as backups. The migration
script refuses to overwrite a nonempty PostgreSQL table, copies all web and
analytics tables, checks each row's contents (including résumé bytes), and
resets identity sequences. It archives historical saved-fellowship rows whose
student records no longer exist in `legacy_orphaned_saved_fellowships`, while
the active saved table keeps its PostgreSQL foreign key.

```bash
docker compose up -d postgres
docker compose stop web message-mailer analytics

# Snapshot the web SQLite file and the stopped analytics volume.
python -c "import sqlite3; s=sqlite3.connect('file:labsatyale.sqlite?mode=ro',uri=True); t=sqlite3.connect('/tmp/labsatyale-web.sqlite'); s.backup(t); t.close(); s.close()"
docker run --rm -v labsatyale_analytics-data:/data -v /tmp:/out python:3.12-slim \
  python -c "import sqlite3; s=sqlite3.connect('file:/data/ab_events.sqlite?mode=ro',uri=True); t=sqlite3.connect('/out/labsatyale-analytics.sqlite'); s.backup(t); t.close(); s.close()"

python scripts/migrate_sqlite_to_postgres.py \
  --web-sqlite /tmp/labsatyale-web.sqlite \
  --analytics-sqlite /tmp/labsatyale-analytics.sqlite
docker compose up -d --build web analytics message-mailer
```

Make sure `.env` contains `POSTGRES_PASSWORD` before starting PostgreSQL.
Keep the SQLite snapshots until you have verified accounts, applications,
messages, résumé downloads, and the analytics dashboard. The old SQLite files
are never deleted by this procedure.

### Without Docker

```
pip install -r web/requirements.txt -r analytics/requirements.txt

# set DATABASE_URL and ANALYTICS_DATABASE_URL to the two PostgreSQL databases

# terminal 1 — analytics service (run from the repo root)
python -m analytics.app

# terminal 2 — web app (run from the repo root)
ANALYTICS_URL=http://localhost:8000 python web/runserver.py 8080

# terminal 3 — queued message emails (run from the repo root)
python web/message_mailer.py
```

## Using the site

You can browse fellowships, labs, and faculty without an account. To apply or
post fellowships, sign up as a student ("I'm a student") or as a lab member
("I'm a lab member"), or log in from the **Login** tab.

![Current login page](readme/LoginDesktop.png)

### Discover opportunities

The **Fellowships** directory supports search, sortable deadlines and stipends,
formatted class-year eligibility, and links to each lab website.

![Current fellowships directory](readme/FellowshipsDesktop.png)

Visitors can also browse the lab and faculty directories before creating an
account.

![Current labs directory](readme/LabsDesktop.png)

![Current faculty directory](readme/FacultyDesktop.png)

### Students

Logged in as a `student`, you can view and apply for fellowships, and save
fellowships to apply for later. An application takes a résumé and a personal
statement.

The **Recommended for You** tab uses the uploaded résumé to suggest eligible,
unapplied fellowships. Each suggestion includes supporting résumé evidence and
unknowns to investigate before applying; it does not predict acceptance.
Eligibility uses a minimum-standing model: students at or above the fellowship's
minimum standing qualify, including Master's students for undergraduate-level
opportunities.

![Saved fellowships](readme/StudentSavedFellowships.png)

![Current fellowship application form](readme/StudentApplicationForm.png)

Submitted applications appear in the **Applications** tab, where students can
withdraw from a fellowship and track whether faculty have accepted or rejected
the application.

![Student applications with status, dates, and messaging actions](readme/StudentApplicationsCurrent.png)

Students can review interview offers and connect their calendar in the
application conversation. See the [interview calendar assistant](#interview-calendar-assistant-docker-compose).

### Faculty application review

Faculty post fellowships from the **Add a Fellowship** tab. The **Generate with
AI** action uses the fellowship title and the faculty member's lab website to
draft a detailed, lab-specific position description that can be reviewed and
edited before submission.

![AI-generated fellowship position description](readme/FellowshipAIGenerator.png)

Once students have applied, faculty review them from the **Applicants** tab.
**View Resume** expands a centered, scrollable PDF viewer directly beneath the
applicant. **AI Insights** analyzes the résumé against that specific
fellowship's description and displays a structured faculty report on the same
page. The report is evidence-based decision support; it does not make a hiring
decision for faculty.

![Fellowship-specific faculty AI Insights](readme/FacultyAIInsights.png)

Faculty can accept or reject each application directly from the applicant table.
The updated decision is immediately visible to the student in **My Applications**.
When an application is accepted, LabsAtYale also emails the student using the
configured SMTP account.

Faculty can use the [interview calendar assistant](#interview-calendar-assistant-docker-compose)
to propose shared times to applicants.

### Profile

Students and faculty each have a profile page to update their information,
upload a résumé, and change their password. Students can also subscribe to new
opportunities and get an email whenever a fellowship is posted. The student
profile displays the current résumé beneath the replacement and upload controls.

![Student profile with résumé upload controls and résumé preview](readme/StudentProfileWithResume.png)

## A/B testing (analytics service)

The analytics service runs A/B experiments defined in `analytics/ab_tests.json`.
Each visitor gets a stable `visitor_id` cookie; the service assigns a variant by
hashing `visitor_id + test_name`, so the assignment is deterministic and needs
no stored state. The web app reports two kinds of events — a variant being shown
(`variation_presented`) and a target action being taken — and the service
aggregates them.

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET | `/` | dashboard: per-variant impressions, actions, conversion rate |
| GET | `/healthz` | health probe |
| GET | `/variant?test=<name>&visitor=<id>` | variant for one test |
| GET | `/variants?visitor=<id>` | `{test: variant}` for every test |
| POST | `/events` | record `{event, test, visitor, variant?, timestamp?}` |
| GET | `/metrics/<test>` | conversion summary as JSON |

## Tests

```
pip install -r web/requirements.txt
pytest
```

`pytest.ini` puts `web/` and the repo root on the path so both services' modules
import cleanly.

The test suite can also be run against the same environment used by Docker:

```
APP_SECRET_KEY=test-key GEMINI_API_KEY=test-key pytest -q
```
