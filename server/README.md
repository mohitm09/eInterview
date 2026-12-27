## AI Interview Portal API

The API is run with Docker Compose from the repository root:

```bash
docker compose up --build
```

Local API documentation is available at `http://localhost:8000/docs`.

For backend development without Docker:

```bash
uv sync --group dev
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest --cov --cov-report=term-missing
```

Create a root `.env` from `../.env.example`, configure `DATABASE_URL`, and initialize the schema plus the super-admin account:

```powershell
uv sync --group dev
uv run python initialize_db.py
```

The script applies all Alembic migrations and prompts for the `admin@einterview.com` super-admin password. It stores only a password hash and does not reset an existing password.

Migration `20261227_0009` intentionally clears existing tenant data while retaining the super-admin account when present. Back up the database before applying it. Supabase Storage objects are outside the database and are not removed by that migration.

## Event and candidate endpoints

Tenant admins can list/create/update/delete events, manage sub-events, and manage candidates through the `/events`, `/sub-events`, and `/candidates` routes. Each tenant admin has one organization, and all tenant data is scoped to that organization. Candidate profiles can be assigned to multiple events within the same organization. The super admin can create tenant admins through `/admin/admins` but cannot access tenant events or candidates.

Tenant admins configure their provider model and API key using `GET/PUT /admin/llm-settings`. API keys are encrypted at rest with `LLM_CREDENTIAL_ENCRYPTION_KEY`, never returned by the API, and loaded for that tenant’s LLM requests. `LITELLM_URL` is shared across tenants. In `LLM_MODE=litellm`, tenant admins must configure a model and key before AI features can run.

## Resume upload

`POST /candidates/{assignment_id}/resume` accepts a PDF or DOCX multipart file. It uploads the file to Supabase Storage, extracts text, and writes structured extracted skills to the event assignment.

When Supabase Storage is configured, resumes are uploaded to the private
`SUPABASE_RESUME_BUCKET` bucket and `SUPABASE_RESUME_PREFIX` folder.
With `eInterview` and `resumes`, files are stored below `eInterview/resumes`.
`resume_path` stores the bucket object key.
Use `GET /candidates/{assignment_id}/resume/download` to receive a short-lived
signed URL. The server never stores a public resume URL.

When an assignment is set to auto-assign, the resume workflow uses a resume-parsing agent followed by a role-assigning agent. The role agent scores the full resume against every sub-event JD in that event and selects the highest-scoring role. Manual assignments are scored against their selected role only.

Assignments with a resume score of at least 60% are marked shortlisted; scores below 60% are not shortlisted. Candidates must be scored and shortlisted to join or access candidate routes.

## Interview engine

The interview engine is a plain Python class with no HTTP or database dependencies.
It starts with an introduction question, then covers 5 skills across up to 4
difficulty levels each. A score below 40 skips the remaining levels for that skill.
Questions are stored with 384-dimensional embeddings and de-duplicated within a session.
Repeated start/next-question requests return the current unanswered question instead
of creating duplicates. The engine marks fully completed interviews as `completed`;
candidate-initiated early finishes are `incomplete`.

Candidate routes:

- `POST /interviews/{interview_identifier}/start`
- `GET /interviews/{interview_identifier}/next-question`
- `POST /interviews/{interview_identifier}/questions/{question_id}/start-timer`
- `POST /interviews/{interview_identifier}/answer`
- `POST /interviews/{interview_identifier}/finish`
- `GET /interviews/{interview_identifier}/history`
- `POST /interviews/{interview_identifier}/recording` (multipart field `recording_file`)
- `GET /candidates/{assignment_id}/recording` (admin-only signed playback URL)
- `POST /candidates/{assignment_id}/interview/refresh` (admin-only reset)

Questions are displayed and read aloud before their server-issued 60-second timer
starts. The candidate client starts the timer after speech playback finishes; the
start request is idempotent and repeated requests do not extend the deadline.
Candidates can dictate answers with browser speech recognition. Expired questions
are saved with a zero score and the interview advances; submitted elapsed time is
calculated by the server. Answer submissions require a question ID and answer text,
and are rejected until the timer has started.
Candidates must consent to camera and microphone recording to start. The browser
records 160×90 video at 1 fps with low-bitrate audio; recordings are capped at
10 MiB and one hour, then stored privately in the configured Supabase bucket under
`SUPABASE_RECORDING_PREFIX` (default `recordings`). Admins can view recordings from
the candidate list using a short-lived signed URL.
Once an interview starts, its share link is disabled in the admin UI. Admins can
refresh it to remove the questions, answers, scoring usage, and Supabase recording;
the same interview link then becomes available again.
Admin candidate responses report `not_started`, `interview_started`, or
`interview_completed` independently of the resume shortlist status.
In `LLM_MODE=litellm`, the introduction and skill questions are generated through
the configured LiteLLM endpoint using structured JSON output and a nonzero
temperature. Repeated questions are rejected and retried. Each skill always
progresses from difficulty 1 through 4 before moving to the next skill, regardless
of earlier answer scores. Configure `LITELLM_URL` and
`LLM_CREDENTIAL_ENCRYPTION_KEY`; each tenant provides its own model and API key.
`LLM_MODE=mock` is intended for local development
and tests; it uses fixed sample questions and deterministic bounded answer scores.
Answer-scoring calls are recorded in `llm_usage` with provider-reported token
counts and cost. Unavailable provider cost is stored as unknown; mock scoring and
local deterministic embeddings do not claim billable token usage.
Unavailable provider cost is stored as unknown; mock scoring and local deterministic
embeddings do not claim billable token usage.