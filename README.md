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

The backend runs as two independent services that communicate only over HTTP.

| Folder | Service | Port | Owns |
| ------ | ------- | ---- | ---- |
| `web/` | Main Flask application (pages, auth, applications, decisions) | 8080 | `labsatyale.sqlite` |
| `analytics/` | A/B variant assignment, event store, metrics API | 8000 | `ab_events.sqlite`, `ab_tests.json` |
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
│   ├── store.py             SQLite event store + metrics
│   ├── ab_tests.json  schema.sql
│   ├── requirements.txt  Dockerfile  README.md
├── browser_assistant/       read-only AI browser agent
│   ├── assistant.py         Playwright check + Browser Use agent
│   ├── requirements.txt  README.md
├── tests/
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
| `GEMINI_API_KEY` | For AI features | Generates fellowship descriptions and applicant AI Insights |
| `GEMINI_MODEL` | No | Overrides the Gemini model used by the LangChain résumé pipeline |
| `SMTP_EMAIL` | No | Sends opportunity, acceptance, signup, password-reset, and queued student message email |
| `SMTP_PASSWORD` | No | Authenticates the SMTP account |

## Pull request AI summaries

The `PR LLM Summary` GitHub Actions workflow runs after the `Tests` workflow
completes for a non-draft pull request. It sends a bounded representation of
the current PR patches to Gemini and creates or updates one summary comment.
Runs for outdated PR commits are skipped.

Add `GEMINI_API_KEY` under **Repository Settings → Secrets and variables →
Actions → Repository secrets**. You can optionally add a repository variable
named `GEMINI_MODEL`; otherwise the workflow uses `gemini-3.5-flash-lite`.

The workflow uses `workflow_run` because GitHub blocks `pull_request_target`
by default for public repositories. It runs the summary script from the trusted
default branch and never executes PR code with the Gemini key or write token.
Workflow changes take effect after they are merged into the default branch.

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

### Without Docker

```
pip install -r web/requirements.txt -r analytics/requirements.txt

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
