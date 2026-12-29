# AI Interview Portal

An AI-assisted interview platform for event setup, candidate resume screening, adaptive interviews, and scored reports. The end-to-end MVP is implemented and is being prepared for deployment.

See the [build plan](./ai_interview_portal_plan.md) for the MVP scope and schedule.

## Walkthrough

A quick end-to-end tour of how the portal works across all roles:

1. **Register an organization (optional):** On the landing screen, click **New organization? Add your organization**, enter the organization name, admin email, and password (12+ characters). New organizations start in **Pending approval** status until the super admin approves them.
2. **Super admin approval:** Sign in as `admin@einterview.com` to review pending organizations on the **Admin accounts** screen. Click **Approve** (or **Reject**), or create pre-approved tenant admins directly.
3. **Configure Groq LLM settings:** Sign in as the approved tenant admin, select a supported model from the **Model** dropdown, and paste your own **Groq API key**. On save, the API verifies the key and model availability against `{LITELLM_URL}/models` before encrypting the key with `LLM_CREDENTIAL_ENCRYPTION_KEY`.
4. **Create events, roles, and candidates:** Create an event, add sub-event roles with job descriptions, and add or assign candidates.
5. **Upload resumes & shortlist:** Upload each candidate's PDF or DOCX resume (up to 10 MB). The backend extracts skills, computes deterministic resume-to-JD similarity scores (0–100), optionally auto-assigns the best-matching role, and shortlists candidates scoring **≥ 60%**.
6. **Run the candidate interview:** Share the password-protected interview link with shortlisted candidates. After consenting to camera/microphone recording, the candidate completes **21 questions**:
   - **1 introduction question** — unscored (60s)
   - **5 skills × 4 difficulty levels** — **Easy** (20 pts, 60s), **Medium** (20 pts, 60s), **Hard** (30 pts, 90s), **Difficult** (30 pts, 120s)
   - Questions are read aloud before their server-enforced timer starts, and candidates can dictate answers via speech recognition.
   - Final interview score = **sum of weighted skill scores ÷ number of skills** (out of **100**).
7. **Review reports & recordings:** Both candidates (on completion) and admins (in the past-interviews dashboard) can view the report with per-question scores (`score / max_score`), **detailed justifications**, and download the PDF report. Admins can also play back the private Supabase recording or refresh an interview to allow a retake.

## Stack

- **Web:** React, Vite
- **API:** FastAPI, SQLAlchemy, Alembic
- **Database:** PostgreSQL with pgvector
- **Python environment:** uv

## Run locally

### Initialize the database and create the super admin

Create a root `.env` based on [`.env.example`](./.env.example), set `DATABASE_URL` to your PostgreSQL connection, then run:

```powershell
cd server
uv sync --group dev
uv run python initialize_db.py
```

The script applies all Alembic migrations and securely prompts for the `admin@einterview.com` super-admin password. The plaintext password is never saved. Running it again does not change the existing password.

The `20261227_0009` migration intentionally clears existing tenant data while retaining the `admin@einterview.com` account when present. Back up any database you need before applying it. Supabase Storage objects are not deleted by the database migration and must be cleared separately when a full reset is intended.

### Docker Compose

Start the web app, API, and database from the repository root:

```bash
docker compose up --build
```

Services:

- Web app: <http://localhost:5173>
- API: <http://localhost:8000>
- API docs: <http://localhost:8000/docs>
- Health check: <http://localhost:8000/health>
- PostgreSQL: `localhost:5432`

Compose applies the initial database migration when starting the API. The local database credentials are for development only.

### Run the API without Docker

From the `server` directory:

```bash
uv sync --group dev
uv run uvicorn main:app --reload
```

The health endpoint is available at <http://localhost:8000/health>. For database-backed development, start a local PostgreSQL instance with the pgvector extension and configure `DATABASE_URL` using [`.env.example`](./.env.example).

### Run the web app without Docker

From the `client` directory:

```bash
npm ci
npm run dev
```

## Tests and checks

Install backend development tools from `server` with `uv sync --group dev`. Then run:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest --cov --cov-report=term-missing
```

Install frontend dependencies from `client` with `npm ci`. Then run:

```bash
npm run lint
npm run format:check
npm run typecheck
npm run build
```

GitHub Actions runs these checks for pushes and pull requests. The backend test job adds each test case and line coverage to the workflow summary, and uploads JUnit, XML coverage, and HTML coverage reports as artifacts.

## Authentication

- `POST /auth/admin/login` accepts `{ "email": "...", "password": "..." }`
- `POST /auth/admin/register` accepts `{ "organization_name": "...", "email": "...", "password": "..." }` and creates a new organization in `pending` approval status
- `POST /auth/candidate/join` accepts `{ "interview_id": "...", "password": "..." }`
- All auth endpoints return a bearer access token
- `admin@einterview.com` is the super admin and can create pre-approved tenant admins with `POST /admin/admins`, or approve/reject self-registered organizations with `POST /admin/organizations/{org_id}/approve` and `POST /admin/organizations/{org_id}/reject`
- Pending or rejected organizations can sign in to view their status via `GET /auth/admin/me`, but all tenant endpoints return `403` until approved
- Each tenant admin receives a separate organization; the database enforces one admin per organization
- `GET /auth/admin/me` requires an admin token and includes `is_super_admin` and `organization_approval_status`
- `GET /auth/candidate/me` requires a candidate token
- `GET /admin/llm-settings/models` returns the supported Groq model list for the dropdown
- `GET/PUT /admin/llm-settings` lets an approved tenant admin set their organization model and Groq API key; `PUT` verifies the key and model against `{LITELLM_URL}/models` before encrypting and storing the key (never returned by the API)

Set `JWT_SECRET` and optionally `JWT_EXPIRATION_MINUTES` before starting the API. The development fallback is not suitable outside local testing.

## Event and candidate CRUD

- `GET/POST /events`
- `GET/PUT/DELETE /events/{event_id}`
- `GET/POST /events/{event_id}/sub-events`
- `PUT/DELETE /sub-events/{sub_event_id}`
- `POST/GET /events/{event_id}/candidates`
- `GET /events/{event_id}/candidates/{assignment_id}/role-scores`
- `GET /candidates` (organization-wide candidate directory)
- `GET /candidates/{assignment_id}`

All routes require an admin bearer token. Candidate profiles are shared across events within the authenticated admin's organization. An event assignment can be created for an existing profile or by creating a new profile; each assignment receives its own interview ID. Candidate login passwords belong to the shared profile, while resumes and scores are specific to each event assignment. Removing an assignment does not delete the shared profile.

## Resume processing

Admins can upload PDF or DOCX resumes:

```text
POST /candidates/{assignment_id}/resume
multipart/form-data field: resume
```

Resumes are limited to 10 MB. Configure `LLM_MODE=litellm` and the shared `LITELLM_URL` to use an OpenAI-compatible LiteLLM endpoint. Each tenant admin sets their own model and API key in the admin workspace; the key is encrypted using `LLM_CREDENTIAL_ENCRYPTION_KEY`. `LLM_MODE=mock` is available for local development and tests.
Resume files are stored in a private Supabase Storage bucket. Configure
`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_RESUME_BUCKET`, and
`SUPABASE_RESUME_PREFIX` in
`.env`. Download links are generated as short-lived signed URLs through
`GET /candidates/{assignment_id}/resume/download`.
Interview recordings use the same private bucket and the `recordings` folder by
default; set `SUPABASE_RECORDING_PREFIX` to change it. Candidates must consent to
recording. The live preview uses `640×360` at `24–30 fps`, while the uploaded
recording is downscaled to `320×180` at `1 fps` (VP9/Opus preferred, fallback
VP8/Opus, `28 kbps` video / `12 kbps` audio) and capped at 10 MiB.

## Interview scoring and timing

- **Introduction (`difficulty = 0`):** unscored, **60s** timer.
- **Skill questions (`5 skills × 4 levels = 20`):** each skill totals **100** points:
  - **Easy (Level 1):** 20 points, **60s** (1 min)
  - **Medium (Level 2):** 20 points, **60s** (1 min)
  - **Hard (Level 3):** 30 points, **90s** (1.5 min)
  - **Difficult (Level 4):** 30 points, **120s** (2 min)
- **Final score:** sum of scored skill questions divided by the number of planned skills (out of **100**), including when a candidate finishes early.
- **Reports:** candidate completion view, admin report modal, and downloadable PDF include per-question difficulty labels, `score / max_score` (or `Not scored` for the introduction), and detailed evaluator justifications.

## Resume scoring

- Sub-event job descriptions are embedded automatically when created or updated.
- Full extracted resume text and each job description are embedded using a deterministic 384-dimensional local representation; cosine similarity produces the resume score.
- After upgrading to this scoring model, re-upload existing resumes to replace legacy skill-only scores with full-resume scores.
- When automatic assignment is selected, the resume workflow compares the full resume with every sub-event JD and assigns the highest-scoring role. Otherwise, it scores only the manually selected role.
- Resume processing uses a `ResumeParsingAgent` followed by a `RoleAssigningAgent`; role scoring is deterministic and does not make an additional LLM call.
- Scores are 0–100 and specific to the event assignment.
- Assignments scoring at least 60% are marked **Shortlisted for interview**; lower scores are marked **Not shortlisted**. Candidates must be scored and shortlisted to join or access candidate routes.
- Admins can choose **View JD scores** on a candidate row to see the resume score for every sub-event in the selected event and which role is currently assigned.
- `GET /events/{event_id}/candidates/ranking` returns candidates highest score first.
- Optional `sub_event_id` filtering is supported on the ranking endpoint.

## Current foundation

- FastAPI application with a health endpoint and local CORS configuration
- Initial Alembic migration and SQLAlchemy models for organizations, events, candidates, interviews, questions, answers, and LLM usage
- Dockerfiles and Compose configuration for the web app, API, and PostgreSQL/pgvector
- GitHub Actions checks for linting, formatting, type checking, backend tests, coverage, and frontend build
- Admin React shell for event setup, sub-events, candidate creation, and resume uploads

Admin authentication, self-service organization registration with super-admin approval, isolated admin organizations, per-organization Groq LLM settings with credential/model verification, event and candidate management, resume processing and scoring, the interview state machine with weighted per-difficulty scoring and timers, candidate join/rules/timed interview UI, report cards/PDFs with justifications, and the past-interviews dashboard are implemented. Shortlisted candidate rows display password-protected links until the interview starts, provide admin-only recording playback, and allow admins to refresh an interview.

See [deployment_plan.md](./deployment_plan.md) for the deployment sequence and free-tier hosting setup.
