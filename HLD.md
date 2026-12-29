# AI Interview Portal — High-Level Design (HLD)

## 1. Purpose and Scope

The **AI Interview Portal** (`eInterview`) is a multi-tenant web platform that automates technical and role-based interview screening:

- Self-service organization registration with super-admin approval.
- Strict tenant isolation (one organization per admin account).
- Bring-your-own **Groq API key** per organization (verified live and encrypted at rest).
- Event and role (sub-event) setup with job descriptions.
- Resume upload, skill extraction, deterministic JD matching, and automatic shortlisting.
- Timed, voice-assisted, recorded AI interviews with weighted scoring.
- Detailed report cards (UI and PDF) with per-question justifications and admin-only recording playback.

---

## 2. System Context and Personas

```mermaid
flowchart LR
    SuperAdmin["Super Admin"]
    TenantAdmin["Tenant Admin"]
    Candidate["Shortlisted Candidate"]

    Portal["AI Interview Portal (React SPA + FastAPI API)"]
    DB["PostgreSQL + pgvector"]
    Storage["Supabase Storage (Private Bucket)"]
    LLM["Groq / OpenAI-Compatible LiteLLM API"]

    SuperAdmin -->|"Manage & approve orgs"| Portal
    TenantAdmin -->|"LLM config, events, resumes, reports"| Portal
    Candidate -->|"Timed interview, voice, recording"| Portal

    Portal --> DB
    Portal --> Storage
    Portal -->|"Skill extraction, question gen, scoring"| LLM
```

| Persona | Capabilities | Isolation Boundary |
| --- | --- | --- |
| **Super Admin** (`admin@einterview.com`) | Create pre-approved tenant admins; view all organizations; approve or reject self-registered organizations. | Cannot access tenant events, candidates, resumes, or recordings (`403`). |
| **Tenant Admin** (approved org) | Configure org Groq model & API key; manage events, sub-events, shared candidate profiles, and assignments; upload resumes; review scores, reports, and recordings; refresh interviews. | Scoped strictly to `admin.org_id`. Pending/rejected orgs can only view their status via `GET /auth/admin/me`. |
| **Candidate** (shortlisted only) | Join via `interview_id` + password; consent to recording; take timed interview; view completion report and download PDF. | Scoped strictly to the single `CandidateAssignment` encoded in their JWT. |

---

## 3. Architecture Overview

```mermaid
flowchart TB
    subgraph ClientTier["Presentation Tier (Cloudflare Pages / Nginx)"]
        SPA["React 19 + Vite SPA (client/src/App.jsx)"]
        BrowserAPIs["Web APIs: getUserMedia, MediaRecorder, Canvas, SpeechRecognition, SpeechSynthesis"]
        SPA --- BrowserAPIs
    end

    subgraph ApiTier["Application Tier (Render / Docker)"]
        API["FastAPI Service (server/main.py)"]
        Auth["Auth & Tenancy Guard (server/auth.py)"]
        Engine["Interview Engine & Agents (server/agents.py)"]
        LLMConfig["Credential Vault & Verifier (server/llm_config.py)"]
        Resume["Resume Extractor (server/resume.py)"]
        Scoring["Deterministic Embedding & Similarity (server/scoring.py)"]
        StorageClient["Supabase Storage Client (server/storage.py)"]
        PDF["ReportLab PDF Generator"]

        API --> Auth
        API --> Engine
        API --> LLMConfig
        API --> Resume
        API --> Scoring
        API --> StorageClient
        API --> PDF
        Engine --> LLMConfig
        Resume --> LLMConfig
    end

    subgraph DataTier["Data & External Services"]
        PG["PostgreSQL 16 + pgvector (384-dim)"]
        SB["Supabase Storage (resumes/, recordings/)"]
        Groq["Groq / LiteLLM (/models, /chat/completions)"]
    end

    SPA -->|"HTTPS + Bearer JWT"| API
    API --> PG
    StorageClient -->|"Service Role Key"| SB
    LLMConfig -->|"Fernet-decrypted Org Key"| Groq
    Engine -->|"Strict JSON Schema"| Groq
    Resume -->|"Strict JSON Schema"| Groq
```

---

## 4. Core End-to-End Flows

### 4.1 Organization Onboarding and Approval

```mermaid
sequenceDiagram
    participant Org as New Admin
    participant UI as React SPA
    participant API as FastAPI API
    participant DB as PostgreSQL
    participant SA as Super Admin

    Org->>UI: Submit org name, email, password
    UI->>API: POST /auth/admin/register
    API->>DB: Insert Organization(approval_status="pending") + Admin
    API-->>UI: 201 TokenResponse (JWT)
    UI->>API: GET /auth/admin/me
    API-->>UI: organization_approval_status = "pending"
    UI-->>Org: Show "Organization pending approval" screen
    Note over UI,API: All tenant endpoints return 403 while pending

    SA->>UI: Review pending organizations
    UI->>API: POST /admin/organizations/{org_id}/approve
    API->>DB: Update approval_status = "approved"
    Org->>UI: Click "Check status"
    UI->>API: GET /auth/admin/me
    API-->>UI: organization_approval_status = "approved"
    UI-->>Org: Unlock tenant workspace
```

### 4.2 Per-Tenant LLM Configuration (BYO Groq Key)

1. Tenant admin opens the workspace and fetches `GET /admin/llm-settings/models`.
2. Admin picks a supported Groq model and enters their Groq API key.
3. On `PUT /admin/llm-settings`, the API:
   - Fails fast with `503` if `LLM_CREDENTIAL_ENCRYPTION_KEY` is missing.
   - Calls `GET {LITELLM_URL}/models` using the provided (or decrypted saved) key to confirm the key is valid and the chosen model is accessible.
   - Only on success, encrypts the key with Fernet and stores `(llm_model, llm_api_key_encrypted)` on `organizations`.
4. Subsequent resume extraction, question generation, and answer scoring load the tenant's own decrypted key.

### 4.3 Resume Screening and Shortlisting

1. Admin uploads a PDF or DOCX (≤ 10 MB) to `POST /candidates/{assignment_id}/resume`.
2. File is stored in the private Supabase bucket under `{SUPABASE_RESUME_PREFIX}/{assignment_id}/`.
3. `resume.py` extracts plain text (`pypdf` / `python-docx`).
4. `ResumeParsingAgent` extracts structured skills using the org's LLM (or mock mode).
5. `scoring.py` computes a deterministic 384-dimensional hashed token embedding for the full resume text and compares it via cosine similarity against sub-event `jd_embedding` vectors.
6. In auto-assign mode, `RoleAssigningAgent` picks the highest-scoring sub-event in the event; in manual mode, only the selected role is scored.
7. Score ≥ **60%** sets `status = "shortlisted"`; otherwise `"not_shortlisted"`.

### 4.4 Timed AI Interview and Reporting

```mermaid
stateDiagram-v2
    [*] --> Consent: Candidate joins (shortlisted only)
    Consent --> Intro: POST /start (starts recording)
    Intro --> SkillLoop: Submit unscored intro (60s)
    SkillLoop --> SkillLoop: 5 skills x 4 levels (Easy 60s/20pt, Medium 60s/20pt, Hard 90s/30pt, Difficult 120s/30pt)
    SkillLoop --> Completed: All 21 slots answered/expired
    Intro --> Incomplete: POST /finish (early exit)
    SkillLoop --> Incomplete: POST /finish (early exit)
    Completed --> Report: Stop & upload recording (<= 10 MiB)
    Incomplete --> Report: Stop & upload recording (<= 10 MiB)
    Report --> [*]
```

- **Final Score Formula:**
  - Introduction (`difficulty = 0`): unscored (`score = null`).
  - Each skill totals **100 points** (`20 + 20 + 30 + 30`).
  - `total_score = round(sum(skill_scores) / len(skills), 2)` → out of **100** (including on early exit).
- **Reports:** Returned via `GET .../report` and rendered as PDF via `GET .../report.pdf` with difficulty labels, `score / max_score`, and detailed evaluator justifications.

---

## 5. Multi-Tenancy, Security, and Privacy

| Concern | Control |
| --- | --- |
| **Password storage** | PBKDF2-HMAC-SHA256 with 600,000 iterations and per-user random 16-byte salt (`secrets.compare_digest`). |
| **Session auth** | HS256 JWT bearer tokens carrying `sub` and `role` (`admin` or `candidate`), expiring after `JWT_EXPIRATION_MINUTES` (default 60). |
| **Tenant isolation** | `org_id` foreign keys on `events`, `candidates`, and `admins` (unique `org_id` on `admins`). Every query filters by authenticated admin's `org_id`. |
| **Approval gating** | `require_admin()` and `tenant_organization_for_principal()` reject `pending`/`rejected` organizations with `403`. |
| **LLM secret protection** | Fernet symmetric encryption using `LLM_CREDENTIAL_ENCRYPTION_KEY`; plaintext keys are never logged or returned by any endpoint. |
| **Private media storage** | Resumes and recordings live in a private Supabase Storage bucket; downloads/playback use short-lived signed URLs (`expires_in = 3600`s). |
| **CORS** | Configured via `CORS_ALLOWED_ORIGINS`. |

---

## 6. Deployment Architecture

```mermaid
flowchart LR
    GH["GitHub Actions (ci.yml + deploy.yml)"]
    CF["Cloudflare Pages (React dist/)"]
    Render["Render Web Service (FastAPI + Uvicorn)"]
    Supabase["Supabase (PostgreSQL/pgvector + Private Storage)"]
    Groq["Groq OpenAI-Compatible API"]

    GH -->|"Deploy frontend (wrangler)"| CF
    GH -->|"Trigger deploy hook"| Render
    CF -->|"VITE_API_URL"| Render
    Render --> Supabase
    Render --> Groq
```

- **Local development:** `docker-compose.yml` runs `db` (`pgvector/pgvector:pg16`), `api` (`server/Dockerfile`), and `web` (`client/Dockerfile` with `nginx.conf`).
- **CI (`.github/workflows/ci.yml`):** backend `ruff`, `pyright`, `pytest --cov`; frontend `oxlint`, `prettier`, `tsc`, `vitest`, `vite build`.
- **CD (`.github/workflows/deploy.yml`):** manual `workflow_dispatch` on `main`, gated by merged PR check, migration `20261227_0009` check, and green CI.

---

## 7. Key Architectural Trade-offs

| Decision | Trade-off | Rationale |
| --- | --- | --- |
| **Deterministic hashed embeddings (`scoring.py`)** | Less semantic nuance than neural embeddings. | Zero external embedding API cost, deterministic results, fixed 384-dim pgvector storage. |
| **BYO Groq key with Fernet encryption** | Requires stable `LLM_CREDENTIAL_ENCRYPTION_KEY` env var. | Isolates LLM billing/rate limits per tenant and supports live verification on save. |
| **Low-bandwidth canvas recording (`320×180 @ 1 fps`, 28 kbps VP9/Opus)** | Not HD/high-framerate video. | Fits a full ~30-minute interview inside the 10 MiB limit while keeping face and audio clear; live preview stays smooth at `640×360 @ 24–30 fps`. |
| **Single-file SPA (`client/src/App.jsx`)** | Larger component file to navigate. | Fast iteration for MVP; natural refactor candidate as features grow. |
