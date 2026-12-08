# LabsAtYale browser assistant

This is a small read-only browser agent that combines:

- Playwright to verify the site and provide a Chromium executable.
- Browser Use to navigate and interact with the rendered website.
- Gemini to interpret the task, choose browser actions, and summarize results.

The initial policy permits browsing, searching, opening fellowship details, and
summarizing public information. It blocks logins and state-changing actions.

## Setup

From the repository root:

```bash
python3 -m venv .browser-venv
source .browser-venv/bin/activate
python -m pip install -r browser_assistant/requirements.txt
python -m playwright install chromium
```

Set `GEMINI_API_KEY` in the root `.env` file and start LabsAtYale separately:

```bash
docker compose up --build
```

Then run a task:

```bash
python browser_assistant/assistant.py \
  "Search for robotics fellowships and summarize their deadlines"
```

Use `--headed` to watch the browser:

```bash
python browser_assistant/assistant.py --headed \
  "Open the Labs directory and summarize the robotics labs"
```

## Extending it

Add new capabilities behind explicit approval by updating `READ_ONLY_POLICY`
and registering Browser Use custom tools. Keep credentials in `sensitive_data`,
continue restricting navigation, and run state-changing agents in an isolated
container rather than a developer's everyday browser profile.
