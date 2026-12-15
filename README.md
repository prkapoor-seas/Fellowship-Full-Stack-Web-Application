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
| `SMTP_EMAIL` | No | Sends opportunity, acceptance, signup, password-reset, and queued student message email |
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

Faculty and students can each connect Google Calendar from an application message thread.
The guided assistant checks FreeBusy across both accounts' personal and shared calendars
(excluding Google's built-in holiday subscriptions, which do not expose FreeBusy),
spreads the requested number of interview times across the selected weekdays
(9 AM–5 PM in the chosen time zone), and sends them on the faculty member's behalf
after they start a request for that application. The student chooses a slot in the same
thread; the app rechecks availability and creates a private, busy Google event
with a student invitation. When the student books a time, faculty receives a
message in the application conversation; no faculty email is sent. Rejected
applications cannot offer or book times.
Only one offer can be open at a time. Students can decline all proposed times
and leave an optional note; faculty see this in Messages and can propose new
times. Each offer expires after 48 hours or shortly before its last proposed time,
whichever comes first. Expired offers cannot be booked; either participant can
request fresh shared times using the faculty member's saved preferences.
After a student books an interview, the assistant stops offering more
meetings for that application. New searches use US time zones (Eastern,
Central, Mountain, or Pacific). Existing booked times still display in their
original time zone. Decline notifications appear in Messages; they are not
emailed to faculty.
Either participant can choose **Reschedule interview**. This cancels the existing
Google event first, then checks both calendars and proposes new times. If Google
cannot confirm cancellation, the meeting stays pending and **Retry rescheduling**
can finish it. A new offer is never sent while the previous meeting remains booked.
The guided assistant uses structured preferences and no LLM calls, so it does not
consume Gemini usage. The optional manual scheduling section still offers natural
language interpretation and an editable faculty preview.
If Google creates an event but the app does not receive a confirmation, the
student can resume the booking after one minute; the app checks for the event
before trying to create it again.
With `GEMINI_API_KEY`, the LLM can also interpret a request such as "offer
five 30-minute interviews next week" into a rolling date window from today
through seven days from today, and drafts the invitation.
An explicit start such as “starting December 15” narrows that window, so no
times are suggested before the stated day.
The request is validated before Calendar is queried; availability,
authorization, and booking are deterministic backend operations. New AI
scheduling requests are limited to fifteen per faculty member per hour.
Repeated requests with the same wording, time zone, and interview length reuse
the cached interpretation and, when slots are unchanged, the draft. Google
Calendar availability is checked again each time. Without Gemini, faculty can
enter dates manually and the assistant uses a plain invitation template.
Leaving both dates and the scheduling request blank searches the next seven
days. A custom first and last day can span at most 14 days; invalid entries
remain in the form so the faculty member can correct them.
The manual scheduling form presents the scheduling request first, keeps exact dates
in an expandable section, and shows an editable offer with the interview length
and available times for faculty review before anything is sent to the student.
Student replies still do not
send email to faculty; faculty messages to students use the existing mailer.
When a student declines with a note naming available dates and hours, faculty
can click **Analyze student availability** in the conversation. Gemini extracts
the stated windows, and the backend offers only future weekday times within
those windows and the faculty's 9 AM–5 PM schedule, excluding Google Busy
periods. Explicit EST/EDT is treated as Eastern time. The interpreted windows
and proposed slots appear for faculty review; no offer is sent automatically.
The editable draft addresses the student by first name, acknowledges the
declined times, and lists the revised slots and interview length.
The interpretation is cached, while Google availability is checked on each
preview. If no times remain, the assistant asks for more availability.

1. In Google Cloud, enable the Google Calendar API, configure the OAuth consent
   screen, and create a **Web application** OAuth client. Add
   `http://localhost:8080/calendar/callback` as an authorized redirect URI.
   If the app is in testing mode, add both faculty and student Google accounts as test users.
2. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and
   `GOOGLE_OAUTH_REDIRECT_URI` in the gitignored `.env`. Generate a separate
   encryption key with
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
   and set `CALENDAR_TOKEN_KEY`. Keep this key: changing it requires both users to
   reconnect their calendars. Never commit OAuth credentials or refresh tokens.
3. Apply the migrations once to an existing Compose database:

   ```bash
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/003_calendar_interviews.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/004_interview_declines.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/005_interview_cancellation.sql
   docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U labsatyale -d labsatyale < postgres/migrations/006_shared_calendar_assistant.sql
   docker compose up -d --build web
   ```

4. Log in as faculty, open **Messages** and an applicant thread, connect Google
   Calendar, then set the interview length, number of options, search window,
   and time zone in **Interview scheduling assistant**. The assistant waits for
   the student to connect if needed and sends an invitation in Messages, with
   the existing email copy to the student. Repeated preference edits do not
   resend the invitation. Once the student connects, it checks both
   calendars and sends a proposal automatically. Student access requests only
   FreeBusy and calendar-list read permissions; faculty access also allows event
   creation and cancellation. Existing faculty connections made before the
   calendar-list permission was added must reconnect once. Open offers are
   checked again against live availability when a
   student views the conversation and when they book; newly busy choices are
   hidden from the student.

After booking, either participant can use **Cancel interview** in Messages.
The organizer event is removed from Google Calendar and Google notifies its
guests. Cancellation remains pending if Google cannot confirm it; use **Retry
cancellation** before proposing new times. **Refresh calendar status** checks
for an event deleted by faculty in Google Calendar or a student who declined
its invitation. Opening the conversation checks too. Once cancellation is
confirmed, the old interview stays in the history and faculty may propose a
new offer. The application decision stays as it was. A student who only removes
their personal copy of the event should cancel in Messages or decline the
invitation so the organizer can detect it.

If **Find available times** says the Google Calendar API is disabled, enable
**Google Calendar API** in the same Google Cloud project that owns your OAuth
client. Wait a few minutes for Google to apply the change, then try again.
Entering dates manually searches Calendar without calling Gemini; a scheduling
request without dates uses Gemini to interpret the date window.

The web container only receives the OAuth client configuration; encrypted
refresh tokens are stored in PostgreSQL. This local callback uses HTTP only for
localhost testing. A hosted deployment needs an HTTPS redirect URI registered
with Google and its own environment configuration. The PostgreSQL migration and
configuration must be applied separately before deploying this feature to
Minikube.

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
- Message mailer: background service that delivers faculty messages to students by email
- PostgreSQL: `localhost:5432`, with data in the `postgres-data` volume

For Minikube, follow [the Kubernetes release guide](k8s/README.md). It uses
commit-tagged images, verifies the PostgreSQL cutover, and starts canary
traffic at 0% until the new release has been checked directly.

### Migrating an existing Docker Compose installation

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

Students can review interview offers in the application conversation. When a
meeting is cancelled, the previous time remains visible in the thread; faculty
can then propose another offer.

![Cancelled interview shown in the student conversation](readme/InterviewCancelled.png)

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

The **AI scheduling assistant** starts by asking faculty to connect Google
Calendar. After connection, it checks availability and drafts interview options
for the faculty member to review. Either participant can later cancel a booked
meeting from the application conversation.

![Faculty scheduling assistant before Google Calendar connection](readme/FacultySchedulingAssistant.png)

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
