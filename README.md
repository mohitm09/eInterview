# AI Interview Portal

An AI-assisted interview platform for event setup, candidate resume screening, adaptive interviews, and scored reports. The end-to-end MVP is implemented and is being prepared for deployment.

See the [build plan](./ai_interview_portal_plan.md) for the MVP scope and schedule.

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
- `POST /auth/candidate/join` accepts `{ "interview_id": "...", "password": "..." }`
- Both endpoints return a bearer access token
- `admin@einterview.com` is the super admin and can create tenant admins with `POST /admin/admins`
- Each tenant admin receives a separate organization; the database enforces one admin per organization
- `GET /auth/admin/me` requires an admin token and indicates whether it is the super admin
- `GET /auth/candidate/me` requires a candidate token
- `GET/PUT /admin/llm-settings` lets a tenant admin set their organization model and API key; the API key is encrypted at rest and never returned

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
recording, and uploads are limited to 10 MiB.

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

Admin authentication, isolated admin organizations, per-organization LLM settings, event and candidate management, resume processing and scoring, the interview state machine with answer scoring, candidate join/rules/timed interview UI, report cards/PDFs, and the past-interviews dashboard are implemented. Shortlisted candidate rows display password-protected links until the interview starts, provide admin-only recording playback, and allow admins to refresh an interview.

See [deployment_plan.md](./deployment_plan.md) for the deployment sequence and free-tier hosting setup.
