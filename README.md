# ApplyMate

ApplyMate reads placement announcements, extracts opportunities, checks eligibility, and
tracks applications. The current build includes Milestones 1–5: the API/data skeleton,
text-to-opportunity pipeline, persistent reminders, deadline voice calls, and read-only
Gmail sync. WhatsApp notifications use the Twilio sandbox; automatic group reading and a
dashboard are not implemented.

## Architecture

```mermaid
flowchart TD
    Student[Student or operator] --> API[FastAPI]
    Gmail[Gmail OAuth read-only] --> API
    API --> Intake[Message and attachment intake]
    Intake --> Reader[Link and document reader<br/>SSRF and size limits]
    Intake --> Pipeline[Classification and extraction]
    Pipeline --> LLM[LLMClient<br/>Gemini or FakeLLMClient]
    Pipeline --> Rules[Credibility, eligibility, and deduplication]
    Rules --> DB[(SQLite application database)]
    API --> Reminders[Reminder service]
    Reminders --> Jobs[(Separate SQLite scheduler jobstore)]
    Jobs --> Scheduler[APScheduler]
    Scheduler --> Reminders
    Reminders --> Email[SMTP notifier]
    Reminders --> WhatsApp[Twilio WhatsApp sandbox]
    API --> Voice[Voice call service]
    Voice --> Twilio[Twilio Voice or fake telephony client]
    Twilio --> Callbacks[Signed voice callbacks]
    Callbacks --> API
    Voice --> DB
    Reminders --> DB
```

## Setup

From PowerShell in the project directory:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
Copy-Item .env.example .env
uvicorn applymate.main:app --reload
```

- Edit `.env` for the integrations you plan to use; `.env.example` contains placeholders
  and safe defaults, not credentials. The app can run offline with `APPLYMATE_LLM=fake`
  and `APPLYMATE_NOTIFIER=fake`.
- Set `APPLYMATE_DEMO_MODE=true` to seed a sample student, or create one with `POST /students`.
- Set `GEMINI_API_KEY` in `.env` to use Gemini (`GEMINI_MODEL` defaults to
  `gemini-2.5-flash`). Without a key, requests that need an LLM return a clear configuration
  error. For offline development and smoke tests, set `APPLYMATE_LLM=fake`.
- Fetching limits and trusted hiring-platform/URL-shortener domains are configurable in
  `.env`; their defaults are listed in `.env.example`.

- API: http://localhost:8000
- Docs: http://localhost:8000/docs
- Health: `GET /health`

Smoke checks:

```powershell
python scripts\demo_flow.py
python scripts\smoke_m1.py
python scripts\smoke_m2.py
python scripts\smoke_m3.py
python scripts\smoke_m4.py
python scripts\smoke_m5.py
python -m pytest -q
```

`demo_flow.py` exercises the full local flow with a temporary database and scheduler
jobstore, FakeLLMClient, fake email/WhatsApp notifiers, and fake telephony. The smoke
scripts cover individual milestones; `smoke_m2.py` uses a mocked link fetch and does not
contact external sites.

## Short demo walkthrough

For a deterministic end-to-end demonstration, run `python scripts\demo_flow.py`. It creates
a sample student and trusted sender, posts a clearly labelled Beta Corp announcement,
shows the extracted opportunity and eligibility/credibility results, lists the 24h/6h/2h
reminders, and fires a fake notification. It then moves a second sample deadline to
90 minutes, demonstrates the urgent-notification path (the 2h call reminder is omitted),
marks the first application applied and checks that its remaining reminders and jobs are
cancelled, then simulates a voice answer, keypad 1, and completed callback for the second
application.

For a manual API walkthrough, start the server with `APPLYMATE_DEMO_MODE=true`, create a
student and watched sender, then paste an announcement through `POST /messages` in
`/docs`, for example. Replace the deadline with a future ISO timestamp about five days
ahead before submitting:

```text
SAMPLE placement announcement
Company: Beta Corp
Role: Software Engineer Intern
Eligible branches: CSE
Degree: B.Tech CSE
Minimum CGPA: 7.0
Graduation years: 2027
Deadline: 2026-12-08T17:00:00+05:30
Application URL: https://jobs.lever.co/example
```

Inspect `/opportunities` and `/applications?student_id={id}`, then
`/applications/{id}/reminders`. Fire a pending reminder with
`POST /demo/reminders/{application_id}/fire-now`; PATCH the application to `applied` and
confirm pending reminders are cancelled. Use `scripts/demo_flow.py` for the complete
signed-callback voice simulation.

## Limitations

- Live voice calls require a paid, voice-enabled Twilio number and public callback URL.
  The local demo and smoke tests use a simulated telephony client.
- WhatsApp is limited to the Twilio sandbox. It does not read groups or automatically
  ingest group announcements; forwarded messages must be submitted through the available
  manual intake path.
- Gmail OAuth is configured for Google OAuth **Testing** mode; only configured test users
  can authorize it until the consent screen is published.
- Link reading cannot access JavaScript-only pages or login-protected content. Such links
  are marked unreadable and the pipeline does not invent their contents.
- The Streamlit dashboard and the remaining later milestones are not included in this
  prototype.

## Milestone 1 API

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/health` | demo_mode flag |
| POST/GET/PATCH | `/students`, `/students/{id}` | profile + call settings |
| POST/GET | `/students/{id}/watched-senders` | |
| DELETE | `/watched-senders/{id}` | |
| POST/GET | `/messages`, `/messages/{id}` | stores and processes a pasted announcement |
| POST | `/messages/{id}/reprocess` | reruns classification and extraction |
| POST/GET | `/messages/{id}/documents` | add/list attachment text and fetched links |
| POST/GET | `/opportunities`, `/opportunities/{id}` | |
| POST | `/opportunity-sources` | attach message to opportunity |
| POST/GET/PATCH | `/applications`, `/applications/{id}` | application CRUD |
| POST | `/reminders` | create a persistent scheduled reminder |
| GET | `/applications/{id}/reminders`, `.../calls` | |
| GET | `/students/{id}/activity` | |
| POST | `/demo/reminders/{application_id}/fire-now` | demo mode only |
| POST | `/demo/applications/{id}/set-deadline-in/{minutes}` | demo mode only |
| POST | `/demo/calls/{application_id}/call-now` | demo mode only; starts a real call when Twilio is configured |
| GET | `/calls`, `/calls/{id}` | call records and transcript |
| POST | `/voice/answer`, `/voice/respond`, `/voice/status` | Twilio callbacks; signature validated |
| GET | `/gmail/connect?student_id={id}` | starts Gmail OAuth (`gmail.readonly`) |
| GET | `/gmail/callback` | OAuth callback |
| POST | `/gmail/sync?student_id={id}` | syncs up to 20 recent emails |
| POST | `/gmail/disconnect` | revokes and removes the stored OAuth token |
| POST | `/demo/gmail/import-sample?student_id={id}` | imports a clearly labelled sample using fakes |

Interactive docs: http://localhost:8000/docs

## Milestone 2 pipeline

`POST /messages` stores an idempotent message and runs classification, safe link fetching,
structured extraction, deterministic credibility checks, deduplication, and plain-code
eligibility assessment. Results are available through `/messages/{id}`,
`/messages/{id}/documents`, `/opportunities`, and `/applications?student_id=...`.
Unreadable or blocked links are retained as documents and flagged for review; ApplyMate
does not guess facts that it could not read.

## Milestone 3 reminders

The API starts APScheduler with a persistent SQLAlchemy job store and reconciles pending
reminders on startup. Eligible applications with deadlines get notifications at the
configured hours-before offsets and a call-type reminder at the configured call offset. Milestone 4 handles those call reminders
with runtime checks, Twilio callbacks, bounded retries, and notification fallback.
Applications expire on a five-minute schedule.
Marking an application applied or not interested cancels pending reminders and their jobs.

Set `NOTIFY_EMAIL_ENABLED=true` and configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`,
`SMTP_PASSWORD`, and `SMTP_FROM` to enable email. Set `NOTIFY_WHATSAPP_ENABLED=true` and
configure the Twilio account and WhatsApp sender values to enable WhatsApp reminders.
Use `APPLYMATE_NOTIFIER=fake` for safe local notifications without external delivery.
Missing transport credentials are recorded as `not_configured`.

To try the complete reminder flow locally, set `APPLYMATE_DEMO_MODE=true`, start the API,
then run:

```bash
python scripts/smoke_m3.py
```

The script uses fake notifiers, moves a sample deadline to three minutes away, fires the
urgent reminder, marks its application applied, and verifies the other pending reminders
are cancelled. The demo endpoints return HTTP 403 unless demo mode is enabled.

## Milestone 4 voice calls

The call reminder re-checks application status, deadline, consent, call settings, and verified
credibility before using Twilio. Calls outside the student's local call window are deferred to
the next allowed time before the deadline, or replaced with a notification. Twilio callbacks
require a valid signature and use the public URL in `TWILIO_WEBHOOK_BASE_URL` (or
`APPLYMATE_PUBLIC_BASE_URL`). If Twilio credentials are missing, ApplyMate uses the fake
telephony client and does not place a phone call.

Run the isolated, fake-only voice smoke test:

```powershell
python scripts\smoke_m4.py
```

For an actual call:

1. Start the API locally with `uvicorn applymate.main:app --reload`.
2. In another terminal, run `ngrok http 8000` and copy its HTTPS forwarding URL.
3. Set `TWILIO_WEBHOOK_BASE_URL` and `APPLYMATE_PUBLIC_BASE_URL` in `.env` to that same
   HTTPS URL. Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and `TWILIO_VOICE_FROM` to your
   Twilio account values. Use a voice-enabled Twilio number; trial accounts may require the
   destination number to be verified. Set `APPLYMATE_DEMO_MODE=true` so the demo endpoint is
   available. Restart Uvicorn after changing `.env`.
4. Enable consent for the student (replace `2` with the student ID):

   ```powershell
   Invoke-RestMethod -Method Patch `
     -Uri "http://127.0.0.1:8000/students/2" `
     -ContentType "application/json" `
     -Body '{"call_consent":true,"calls_enabled":true}'
   ```

   Confirm the selected
   application is eligible, has a future deadline, and its opportunity has
   `credibility_status=verified`.
5. Trigger the real call (replace `12` with the application ID):

   ```powershell
   Invoke-RestMethod -Method Post http://127.0.0.1:8000/demo/calls/12/call-now
   ```

   This endpoint bypasses the scheduled time and call window, but not consent or credibility.
   It places a real call when Twilio is configured. Check the returned call ID with
   `GET http://127.0.0.1:8000/calls/{call_id}` and confirm callbacks reach the public ngrok
   URL. Stop ngrok when finished.

## Milestone 5 Gmail sync

Gmail OAuth requests only `gmail.readonly`. The local OAuth token is stored at
`GMAIL_TOKEN_PATH` (default `tokens/gmail_token.json`), which is excluded by `.gitignore`.
Without a token, sync logs a warning and uses an empty fake client; it does not read a live
mailbox. Expired or revoked authorization returns a reconnect instruction.

To connect a real Gmail account:

1. In Google Cloud Console, enable the Gmail API, configure the OAuth consent screen, and add
   your account as a test user if the app is in testing.
2. Create a **Web application** OAuth client. Add the exact redirect URI
   `http://localhost:8000/gmail/callback`.
3. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, and
   `GMAIL_TOKEN_PATH` in `.env`. Keep the redirect URI exactly the same as the one in Google
   Cloud, then restart Uvicorn.
4. Add a watched sender (replace `2` and the domain):

   ```powershell
   Invoke-RestMethod -Method Post `
     -Uri "http://127.0.0.1:8000/students/2/watched-senders" `
     -ContentType "application/json" `
     -Body '{"kind":"email_domain","value":"college.edu","label":"Placement Cell","trusted_tag":true}'
   ```

   Then open
   `http://localhost:8000/gmail/connect?student_id={id}` in a browser and approve read-only
   Gmail access.
5. Sync with:

   ```powershell
   Invoke-RestMethod -Method Post "http://127.0.0.1:8000/gmail/sync?student_id=2"
   ```

   Check the returned `imported`, `skipped`, `confirmations`, and `failed` counts. A message
   from a watched sender is processed by the existing announcement pipeline; recent
   application-confirmation messages from any sender can mark a clearly matched application
   applied and cancel its reminders.
6. To revoke access and remove the local token, call
   `Invoke-RestMethod -Method Post http://127.0.0.1:8000/gmail/disconnect`.

For an offline sample import, set `APPLYMATE_DEMO_MODE=true`, start the API, and run:

```powershell
Invoke-RestMethod -Method Post "http://127.0.0.1:8000/demo/gmail/import-sample?student_id=2"
```

This uses fake Gmail and LLM clients and sample-only data. The lower-level isolated smoke
test is:

```powershell
python scripts\smoke_m5.py
```

## Live integration verification

Run the opt-in verifier from the project root after configuring Gemini and SMTP in `.env`:

```bash
python scripts/verify_live.py --student-id 2
```

It reads the selected student from the configured SQLite database in read-only mode and
uses a separate temporary database for its sample pipeline and reminder checks. Output
masks the student's email and phone and never prints credentials. Without `--skip-email`,
the script sends one SMTP test email and can send one reminder email to that student;
WhatsApp may also be sent if its notifications are enabled. Add `--skip-email` to skip
both email sends while still running the other eligible checks:

```bash
python scripts/verify_live.py --student-id 2 --skip-email
```
