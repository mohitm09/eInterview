## AI Interview Portal API

The API is run with Docker Compose from the repository root:

```bash
docker compose up --build
```

Local API documentation is available at `http://localhost:8000/docs`.

For backend development without Docker:

```bash
uv sync --group dev
uv run pytest
```

Create a root `.env` from `../.env.example`, configure `DATABASE_URL`, and initialize the schema plus the first admin account:

```powershell
uv sync --group dev
uv run python initialize_db.py
```

The script applies all Alembic migrations and prompts for admin credentials. It stores only a password hash and does not reset an existing admin account.

## Event and candidate endpoints

Admins can list/create/update/delete events, manage sub-events, and create/list/get candidates through the `/events`, `/sub-events`, and `/candidates` routes. All resources are scoped to the authenticated admin's organization.

## Resume upload

`POST /candidates/{candidate_id}/resume` accepts a PDF or DOCX multipart file. It stores the file locally, extracts text, and writes structured extracted skills to the candidate record.