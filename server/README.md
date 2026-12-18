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

Copy `../.env.example` to `.env` and set `JWT_SECRET` before running authentication endpoints.

## Event and candidate endpoints

Admins can list/create/update/delete events, manage sub-events, and create/list/get candidates through the `/events`, `/sub-events`, and `/candidates` routes. All resources are scoped to the authenticated admin's organization.