# AI Interview Portal — Low-Level Design (LLD)

## 1. Repository Layout

```text
eInterview/
├── client/
│   ├── src/
│   │   ├── App.jsx            # All views (Auth, SuperAdmin, TenantAdmin, Candidate)
│   │   ├── App.css            # Application layout & component styling
│   │   ├── App.test.jsx       # Vitest + React Testing Library unit tests
│   │   └── main.jsx           # React entry point
│   ├── e2e/portal.spec.js     # Playwright E2E spec
│   ├── nginx.conf             # Production SPA serving & API proxy
│   └── package.json           # Scripts: dev, build, lint, format:check, typecheck, test
├── server/
│   ├── main.py                # FastAPI app, Pydantic schemas, guards, routes, PDF builder
│   ├── models.py              # SQLAlchemy 2.0 ORM models
│   ├── database.py            # Engine and SessionLocal configuration
│   ├── auth.py                # PBKDF2 hashing, HS256 JWT creation/validation, Principal
│   ├── llm_config.py          # Fernet vault, supported Groq models, live credential check
│   ├── agents.py              # Resume/Role agents, InterviewEngine, QuestionGenerator, AnswerScoringAgent
│   ├── resume.py              # PDF/DOCX text extraction & LLM skill extraction
│   ├── scoring.py             # 384-dim deterministic hashing embeddings & cosine similarity
│   ├── storage.py             # Supabase Storage upload, delete, signed URL helpers
│   ├── initialize_db.py       # Runs Alembic migrations & seeds super admin
│   ├── alembic/versions/      # Schema migrations (0001..0010)
│   └── tests/                 # Pytest suite (unit + TestClient API tests)
├── docker-compose.yml         # Local pgvector, API, and web stack
├── .github/workflows/         # ci.yml and deploy.yml
├── HLD.md                     # High-level design
└── LLD.md                     # Low-level design (this file)
```

---

## 2. Database Schema (ERD)

```mermaid
erDiagram
    organizations ||--o| admins : "has one (uq_admins_org_id)"
    organizations ||--o{ events : "owns"
    organizations ||--o{ candidates : "owns"
    events ||--o{ sub_events : "defines roles"
    events ||--o{ candidate_assignments : "includes"
    candidates ||--o{ candidate_assignments : "assigned to"
    sub_events ||--o{ candidate_assignments : "role (SET NULL)"
    candidate_assignments ||--o| interviews : "runs"
    interviews ||--o| interview_recordings : "records"
    interviews ||--o{ questions : "asks"
    interviews ||--o{ llm_usage : "tracks"
    questions ||--o| answers : "answered by"

    organizations {
        int id PK
        varchar(200) name
        varchar(32) approval_status "pending | approved | rejected (default approved)"
        varchar(200) llm_model "nullable"
        text llm_api_key_encrypted "nullable Fernet ciphertext"
        timestamptz created_at
    }
    admins {
        int id PK
        int org_id FK, UK
        varchar(320) email UK
        varchar(255) password_hash "pbkdf2_sha256$salt$hex"
        bool is_super_admin
        timestamptz created_at
    }
    events {
        int id PK
        int org_id FK
        varchar(200) name
        timestamptz start_at "nullable"
        timestamptz end_at "nullable"
        timestamptz created_at
    }
    sub_events {
        int id PK
        int event_id FK
        varchar(200) title
        text job_description
        vector(384) jd_embedding "nullable"
        timestamptz start_at "nullable"
        timestamptz end_at "nullable"
        bool locked
    }
    candidates {
        int id PK
        int org_id FK "uq_candidates_org_email"
        varchar(200) name
        varchar(320) email
        varchar(50) phone "nullable"
        varchar(255) password_hash
        timestamptz created_at
    }
    candidate_assignments {
        int id PK
        int candidate_id FK "uq_candidate_assignments_event_candidate"
        int event_id FK
        int sub_event_id FK "nullable SET NULL"
        varchar(100) interview_id UK
        varchar(500) resume_path "nullable bucket/prefix/file"
        json skills "list of strings"
        vector(384) resume_embedding "nullable"
        float resume_score "0..100 nullable"
        bool auto_assign_sub_event
        varchar(50) status "pending | shortlisted | not_shortlisted"
        timestamptz created_at
    }
    interviews {
        int id PK
        int candidate_assignment_id FK
        timestamptz started_at "nullable"
        timestamptz ended_at "nullable"
        float total_score "0..100 nullable"
        varchar(50) final_status "completed | incomplete nullable"
    }
    interview_recordings {
        int id PK
        int interview_id FK, UK
        varchar(500) storage_path
        varchar(100) content_type
        int file_size
        timestamptz created_at
    }
    questions {
        int id PK
        int interview_id FK
        varchar(200) skill
        int difficulty "0..4"
        text text
        vector(384) embedding "nullable"
        timestamptz asked_at "nullable (set when timer starts)"
    }
    answers {
        int id PK
        int question_id FK
        text text
        float score "nullable (null for intro; 0..20 or 0..30)"
        text justification "nullable"
        int time_taken "seconds nullable"
    }
    llm_usage {
        int id PK
        int interview_id FK
        varchar(100) purpose "e.g. answer_validation"
        int input_tokens
        int output_tokens
        int embedding_tokens
        float cost "nullable when provider omits cost"
    }
```

### Alembic Migration Chain

| Revision | Purpose |
| --- | --- |
| `20261208_0001` | Initial schema (`pgvector`, core tables) |
| `20261220_0002` | Shared candidate profiles across events |
| `20261220_0003` | `auto_assign_sub_event` flag |
| `20261220_0004` | Full-resume embedding column |
| `20261220_0005` | Resume shortlisting threshold migration |
| `20261221_0006` | `questions.asked_at` for server-enforced timers |
| `20261221_0007` | Nullable `llm_usage.cost` |
| `20261221_0008` | `interview_recordings` table |
| `20261227_0009` | Single-tenant `admins.org_id` unique constraint, `is_super_admin`, per-org LLM columns (resets tenant data) |
| `20261229_0010` | `organizations.approval_status` (default `'approved'`) |

---

## 3. Backend Module Design

### 3.1 `server/auth.py`
- `hash_password(password) -> str`: PBKDF2-HMAC-SHA256 (`600_000` iterations, 16-byte random hex salt).
- `verify_password(password, password_hash) -> bool`: constant-time comparison via `secrets.compare_digest`.
- `create_access_token(subject, role) -> str`: HS256 JWT with `sub`, `role` (`"admin" | "candidate"`), `iat`, `exp`.
- `require_principal()`: FastAPI dependency validating bearer token and returning `Principal(subject, role)`.

### 3.2 `server/llm_config.py`
- `SUPPORTED_GROQ_MODELS`:
  - `openai/gpt-oss-20b`
  - `openai/gpt-oss-120b`
  - `qwen/qwen3.8-27b`
  - `meta-models/muse-spark-open`
- `encrypt_api_key(api_key)` / `decrypt_api_key(ciphertext)`: Fernet using `LLM_CREDENTIAL_ENCRYPTION_KEY`.
- `settings_for_organization(db, org_id) -> LLMSettings`: loads `LLM_MODE`, `LITELLM_URL`, org `llm_model`, and decrypted `llm_api_key_encrypted`. Raises `LLMConfigurationError` when unconfigured in `litellm` mode.
- `validate_llm_credentials(model, api_key) -> None`:
  - Skips remote check when `LLM_MODE=mock`.
  - Calls `GET {LITELLM_URL}/models` with `Authorization: Bearer {api_key}`.
  - Raises `LLMCredentialValidationError(status_code=400)` on `401`/`403` (invalid key) or if `model` is missing from `data[].id`.
  - Raises `LLMCredentialValidationError(status_code=502)` on network or upstream errors.

### 3.3 `server/scoring.py`
- `EMBEDDING_DIMENSIONS = 384`, `SHORTLIST_SCORE_THRESHOLD = 60.0`.
- `embed_text(text)`: tokenizes `[a-z0-9]+`, hashes each token with SHA-256 to an index (`digest[:4] % 384`) and sign (`digest[4] & 1`), accumulates signed counts, L2-normalizes.
- `cosine_similarity(left, right)` and `embedding_match_score(a, b)`: maps `[-1, 1]` cosine similarity linearly to `[0, 100]` rounded to 2 decimals.
- `shortlist_status_for_score(score)`: `"shortlisted"` if `score >= 60.0`, `"not_shortlisted"` if `< 60.0`, `None` if unscored.

### 3.4 `server/agents.py`
- **Difficulty constants:**
  | Difficulty | Display Label | Max Score | Duration |
  | --- | --- | --- | --- |
  | `0` | `Introduction` | `None` (unscored) | `60s` |
  | `1` | `Easy` | `20.0` | `60s` |
  | `2` | `Medium` | `20.0` | `60s` |
  | `3` | `Hard` | `30.0` | `90s` |
  | `4` | `Difficult` | `30.0` | `120s` |
- `InterviewEngine`:
  - Normalizes and deduplicates candidate skills, capped at 5 (padded from `DEFAULT_INTERVIEW_SKILLS`).
  - `question_slots()`: 20 `(skill, difficulty)` pairs (`5 × 4`).
  - `planned_question_count()`: `1 + len(question_slots())` (`21`).
  - `next_slot(completed_questions)`: returns `(INTRODUCTION_SKILL, 0)` first, then each skill's difficulties `1 → 4` in order (never skips on low score).
- `QuestionGenerator`:
  - Uses strict JSON schema `interview_question` at `temperature = 0.9`, retries up to `3` attempts if duplicate (cosine similarity ≥ `0.92`) or invalid output.
- `AnswerScoringAgent`:
  - Bypasses scoring if `is_introduction_question(skill, difficulty)`.
  - Prompts evaluator for weighted score `0..max_score` and a 2–4 sentence evidence-based justification.
  - Strict JSON schema `answer_score` with `maximum: max_score`, `temperature = 0`, `reasoning_effort = "low"`, up to 2 attempts.
  - Validates `0 <= score <= max_score`.
  - Records token usage (`prompt_tokens`, `completion_tokens`) and nullable provider `cost`.
- `ResumeParsingAgent` & `RoleAssigningAgent`:
  - Parse skills via `extract_skills()` (`server/resume.py`).
  - Score full resume embedding against each sub-event JD embedding deterministically.

### 3.5 `server/storage.py`
- Private Supabase Storage REST client via `httpx`:
  - `upload_resume` / `upload_interview_recording`: `POST /storage/v1/object/{bucket}/{prefix}/{name}` with `x-upsert: true`.
  - `delete_resume` / `delete_interview_recording`: `DELETE /storage/v1/object/{bucket}` with `{"prefixes": [object_name]}`.
  - `create_resume_signed_url` / `create_recording_signed_url`: `POST /storage/v1/object/sign/{bucket}/{object_name}` (`expires_in = 3600`).
- Validates paths begin with `{bucket}/{prefix}/` to prevent cross-folder access.

---

## 4. API Specification (`server/main.py`)

### 4.1 Auth & Health
| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Health check (`{"status": "ok"}`) |
| `POST` | `/auth/admin/login` | Public | Admin / super-admin JWT login |
| `POST` | `/auth/admin/register` | Public | Self-register org (`approval_status = "pending"`) and return JWT |
| `POST` | `/auth/candidate/join` | Public | Shortlisted candidate login via `interview_id` + password |
| `GET` | `/auth/admin/me` | Principal (admin) | Profile incl. `is_super_admin`, `organization_approval_status` (allowed while pending/rejected) |
| `GET` | `/auth/candidate/me` | Candidate | Candidate identity |

### 4.2 Super Admin & Org LLM Settings
| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/admin/admins` | Super Admin | List all tenant admins and org approval/LLM status |
| `POST` | `/admin/admins` | Super Admin | Create pre-approved tenant admin + org |
| `POST` | `/admin/organizations/{org_id}/approve` | Super Admin | Set `approval_status = "approved"` |
| `POST` | `/admin/organizations/{org_id}/reject` | Super Admin | Set `approval_status = "rejected"` |
| `GET` | `/admin/llm-settings/models` | Approved Tenant Admin | List `SUPPORTED_GROQ_MODELS` |
| `GET` | `/admin/llm-settings` | Approved Tenant Admin | Return `{ model, api_key_configured }` |
| `PUT` | `/admin/llm-settings` | Approved Tenant Admin | Verify key & model via `/models`, Fernet-encrypt key, save |

### 4.3 Events, Sub-Events & Candidates
| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` / `POST` | `/events` | Approved Tenant Admin | List / create org events |
| `GET` / `PUT` / `DELETE` | `/events/{event_id}` | Approved Tenant Admin | Get / update / delete event |
| `GET` / `POST` | `/events/{event_id}/sub-events` | Approved Tenant Admin | List / create sub-events (embeds JD) |
| `PUT` / `DELETE` | `/sub-events/{sub_event_id}` | Approved Tenant Admin | Update (re-embeds JD) / delete sub-event |
| `GET` | `/candidates` | Approved Tenant Admin | Org-wide candidate profile directory |
| `GET` / `POST` | `/events/{event_id}/candidates` | Approved Tenant Admin | List / create event candidate assignments |
| `GET` / `PUT` / `DELETE` | `/candidates/{assignment_id}` | Approved Tenant Admin | Get / update / remove assignment |
| `GET` | `/events/{event_id}/candidates/{assignment_id}/role-scores` | Approved Tenant Admin | Resume score against every role in event |
| `GET` | `/events/{event_id}/candidates/ranking` | Approved Tenant Admin | Ranked candidates (optional `sub_event_id`) |
| `POST` | `/candidates/{assignment_id}/resume` | Approved Tenant Admin | Upload PDF/DOCX (≤ 10 MB), extract skills, score, shortlist |
| `GET` | `/candidates/{assignment_id}/resume/download` | Approved Tenant Admin | Short-lived signed URL for resume |
| `GET` | `/admin/interviews` | Approved Tenant Admin | Past interviews list (`event_id`, `sub_event_id` filters) |
| `GET` | `/candidates/{assignment_id}/recording` | Approved Tenant Admin | Short-lived signed URL for recording |
| `POST` | `/candidates/{assignment_id}/interview/refresh` | Approved Tenant Admin | Delete interview data + storage recording to allow retake |

### 4.4 Interviews & Reports
| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/interviews/{interview_identifier}/start` | Candidate | Create/resume interview, return intro or pending question |
| `GET` | `/interviews/{interview_identifier}/next-question` | Candidate | Expire overdue pending question or generate next slot |
| `POST` | `/interviews/{interview_identifier}/questions/{question_id}/start-timer` | Candidate | Idempotently set `asked_at`, return `deadline_at` and `duration_seconds` |
| `POST` | `/interviews/{interview_identifier}/answer` | Candidate | Validate deadline, skip scoring for intro, score skill answer, update `total_score` |
| `POST` | `/interviews/{interview_identifier}/finish` | Candidate | Recalculate `total_score`, mark `completed` or `incomplete` |
| `GET` | `/interviews/{interview_identifier}/history` | Candidate | Return answered/pending questions with `max_score` and `duration_seconds` |
| `POST` | `/interviews/{interview_identifier}/recording` | Candidate | Upload WebM recording (≤ 10 MiB) to Supabase Storage |
| `GET` | `/interviews/{interview_identifier}/report` | Candidate | JSON report with weighted scores and justifications |
| `GET` | `/candidates/{assignment_id}/report` | Approved Tenant Admin | Same report scoped to admin's org |
| `GET` | `/interviews/{interview_identifier}/report.pdf` | Candidate | ReportLab PDF report |
| `GET` | `/candidates/{assignment_id}/report.pdf` | Approved Tenant Admin | ReportLab PDF report scoped to admin's org |

---

## 5. Key Algorithms & Workflows

### 5.1 Score Aggregation (`update_interview_total_score`)

```python
# Executed on answer submit, timeout, and manual finish
scores = SELECT Answer.score
         FROM answers JOIN questions ON questions.id = answers.question_id
         WHERE questions.interview_id = interview.id
           AND questions.difficulty > 0
           AND questions.skill != "Introduction"
           AND answers.score IS NOT NULL

if scores and skill_count > 0:
    interview.total_score = round(sum(scores) / skill_count, 2)
```

- Each skill contributes up to `20 + 20 + 30 + 30 = 100`.
- Unanswered questions on early exit implicitly contribute `0`.
- `completed_interview_questions()` intentionally includes `Answer` rows where `score IS NULL` so an answered introduction advances the interview to skill 1, level 1.

### 5.2 Server-Enforced Question Timer

1. Question is returned with `deadline_at = null` and `duration_seconds` (`60`, `90`, or `120`).
2. Candidate client speaks the question aloud via `SpeechSynthesis`, then calls `POST .../start-timer`.
3. `activate_question_timer()` sets `asked_at = now(UTC)` only if `asked_at IS NULL` (idempotent; repeated calls never extend the deadline).
4. `deadline = asked_at + duration_seconds`.
5. `POST .../answer` rejects submissions before `asked_at` is set (`409`) and records timed-out answers (`score = null` for intro, `0.0` for skill questions) if `now(UTC) >= deadline`.

### 5.3 Live Camera Preview vs. Recording Pipeline (`client/src/App.jsx`)

```mermaid
flowchart LR
    Cam["getUserMedia (640x360 @ 24-30 fps, mono audio)"]
    Preview["Live <video> preview (smooth, mirrored)"]
    HiddenVideo["Offscreen <video>"]
    Canvas["Offscreen <canvas> 320x180 (high smoothing, drawn every 1000ms)"]
    RecStream["canvas.captureStream(1) + audio track"]
    MR["MediaRecorder (VP9/Opus -> VP8/Opus fallback, 28 kbps video / 12 kbps audio)"]
    Chunks["Blob chunks (5s timeslice, hard cap 10 MiB / 60 min)"]
    Upload["POST /interviews/{id}/recording"]

    Cam --> Preview
    Cam --> HiddenVideo
    HiddenVideo --> Canvas
    Canvas --> RecStream
    RecStream --> MR
    MR --> Chunks
    Chunks --> Upload
```

---

## 6. Frontend State and Component Structure (`client/src/App.jsx`)

| Component | Key State & Responsibilities |
| --- | --- |
| `App` (root) | `authMode` (`'admin' \| 'register' \| 'candidate'`), JWT persistence in `localStorage`, pending/rejected org gate, Groq LLM settings form (`supportedLLMModels`), events/sub-events/candidates CRUD, resume upload, JD scores modal, report modal, recording playback modal, past-interviews view. |
| `SuperAdminDashboard` | Lists all orgs sorted `pending → approved → rejected`, displays status badges, handles create-admin, approve, and reject actions. |
| `CandidatePortal` | Phases: `consent → interview → finished`. Manages `getUserMedia`, `MediaRecorder`, `SpeechSynthesis` question playback, `react-speech-recognition` dictation, server-synced countdown timer (`remainingSeconds` initialized from `questionDurationSeconds()`), history drawer, and full completion report with justifications. |
| `InterviewCallStage` | Native HTML5 `<video>` element bound to live `cameraPreviewStream` + AI avatar indicator. |
| `Toast` | Dismissible status/error notification banner. |

---

## 7. Environment Configuration

| Variable | Required | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Yes | PostgreSQL connection string (`postgresql+psycopg://...`) |
| `JWT_SECRET` | Yes (prod) | HS256 signing secret |
| `JWT_EXPIRATION_MINUTES` | No (default `60`) | JWT TTL |
| `CORS_ALLOWED_ORIGINS` | No | Comma-separated allowed origins |
| `LLM_MODE` | No (default `mock`) | `litellm` or `mock` |
| `LITELLM_URL` | Yes in `litellm` | OpenAI-compatible base URL (e.g. `https://api.groq.com/openai/v1`) |
| `LLM_CREDENTIAL_ENCRYPTION_KEY` | Yes for BYO keys | Valid Fernet key (must remain stable across deploys) |
| `SUPABASE_URL` | Yes for storage | Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Yes for storage | Server-side Supabase Storage key |
| `SUPABASE_RESUME_BUCKET` | No (default `eInterview`) | Private storage bucket name |
| `SUPABASE_RESUME_PREFIX` | No (default `resumes`) | Resume object folder |
| `SUPABASE_RECORDING_PREFIX` | No (default `recordings`) | Recording object folder |
| `VITE_API_URL` | Yes (client build) | Backend API base URL for SPA |

---

## 8. Testing Strategy

- **Backend (`server/tests/`):**
  - `test_interview_engine.py`: slot progression, deduplication, weighted bounds, scoring retry/failure handling.
  - `test_interview_api.py`: timers by difficulty, unscored intro progression, early finish score calculation, report & PDF, recording upload/size cap, interview refresh, timeout handling, usage logging.
  - `test_admin_management.py`: tenant isolation, super-admin access boundaries, Groq model listing, key/model validation on save, self-registration + approve/reject flow.
  - `test_resume.py`, `test_scoring.py`, `test_storage.py`, `test_auth.py`, `test_crud.py`, `test_health.py`.
  - Quality gates: `ruff check`, `ruff format --check`, `pyright`, `pytest --cov`.
- **Frontend (`client/`):**
  - `src/App.test.jsx` (Vitest + RTL): login portal switching, super-admin view, Groq LLM dropdown & save payload, organization registration → pending approval screen.
  - `e2e/portal.spec.js` (Playwright): end-to-end portal check.
  - Quality gates: `oxlint`, `prettier --check`, `tsc --noEmit`, `vite build`.
