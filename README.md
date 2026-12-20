# LabsAtYale

LabsAtYale helps students find and apply for Yale research fellowships and helps faculty post opportunities, review applicants, and arrange interviews.

## What it does

- **Students:** browse fellowships and labs, save opportunities, upload a résumé, apply, track decisions, and get résumé-based recommendations that respect minimum standing.
- **Faculty:** create fellowships (with optional AI-generated descriptions), review résumés and AI Insights, and make final accept or reject decisions.
- **Messages:** students and faculty converse about an application. An AI assistant can draft and revise replies using the conversation and each person's role. Final accept or reject decisions close the conversation.
- **Interviews:** a scheduling assistant uses the conversation and Google Calendar availability to suggest times. Students can accept, decline, or request new times; either person can cancel or reschedule a booking. The requested interview length comes from the latest message or scheduling request, with a 30-minute default. Google Calendar sends event invitations and cancellations; the app does not send separate scheduling emails.
- **Analytics:** a separate service tracks A/B tests and Elo ratings for fellowship-description generation approaches.

## Messaging and scheduling

Students reach an application conversation from **Applications**; faculty reach it from **Applicants** or **Messages**. Both can ask for an AI reply draft and edit it before sending. Faculty can request interview times in ordinary language. When both calendars are connected, the assistant checks availability before proposing slots. A booking is added to Google Calendar only after the student chooses a time.

![Current student Messages inbox with fellowship conversations and application decisions](readme/MessagesInbox.png)

![Current application conversation with an interview booking and message thread](readme/MessagesConversation.png)

![AI reply drafting controls inside the message composer](readme/MessagesAIDraft.png)

## Run locally

Copy the configuration template, then set `APP_SECRET_KEY` and `POSTGRES_PASSWORD` in `.env`:

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"  # APP_SECRET_KEY
docker compose up -d --build
```

- Web app: [http://localhost:8080](http://localhost:8080)
- Analytics dashboard: [http://localhost:8000](http://localhost:8000)

Docker Compose starts the Flask web app, analytics service, PostgreSQL, a calendar worker, and a mail worker. Web and analytics use separate PostgreSQL databases. Set `GEMINI_API_KEY` for AI features. Set `SMTP_EMAIL` and `SMTP_PASSWORD` for account, opportunity, and acceptance emails. See [`.env.example`](.env.example) for all settings. Keep `.env` private.

### Google Calendar setup

Enable the Google Calendar API and create a Google OAuth web client. Register `http://localhost:8080/calendar/callback` as a redirect URI; if the consent screen is in testing mode, add the participating accounts as test users. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`, and `CALENDAR_TOKEN_KEY` in `.env`. Generate the encryption key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep that key: changing it requires users to reconnect their calendars. The faculty member and student connect Google Calendar from their application conversation. For an existing database, apply any outstanding SQL files in [`postgres/migrations/`](postgres/migrations/) in numeric order before using calendar features. A new Compose database is initialized automatically.

## Development and deployment

Install dependencies and run the tests:

```bash
python -m pip install -r web/requirements.txt
python -m pip install -r analytics/requirements.txt
python -m pytest -q
```

The [GitHub Actions test workflow](.github/workflows/tests.yml) runs on pull requests. The [PR summary workflow](.github/workflows/pr-llm-summary.yml) comments after tests finish when the repository has a `GEMINI_API_KEY` Actions secret; this is separate from the local `.env` key.

For Minikube deployment, follow the [Kubernetes guide](k8s/README.md). The optional read-only Playwright, Browser Use, and Gemini browser agent has its own [setup guide](browser_assistant/README.md).

## Team

Pranay Raj Kapoor (`prk25`), Tina Li (`tl853`), Teresa Nguyen (`ttn23`), and Emmett Seto (`exs4`).
