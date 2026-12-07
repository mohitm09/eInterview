# AI Interview Portal — 3-Week Build Plan

A from-scratch rebuild of the vInterview project, keeping only the required functionality.

**Stack:** React (TypeScript, Vite) · FastAPI · PostgreSQL + pgvector · open-source AI tooling
**Timeline:** 3 weeks (a 2-week compressed version is at the end)

---

## 1. Goals

- Ship a working end-to-end product: admin sets up an event, candidate takes an AI-driven interview, admin reads a scored report card.
- Keep the project small enough to finish, tested, deployed and documented.
- Produce resume-ready outcomes with **real, measured numbers only** (cost per interview, resume processing time, test coverage, scoring-prompt accuracy).

## 2. Scope

### In scope (MVP)

| Area | What gets built |
|---|---|
| Auth | Admin JWT login; candidate joins with interview ID + password |
| Events | Event → sub-event (job role + job description) CRUD |
| Candidates | Add candidate, upload resume |
| Resume pipeline | Text extraction → LLM skill extraction → sub-event mapping → embedding-based resume score |
| Interview engine | Intro question, skills × 4 difficulty levels, adaptive question generation with de-duplication, 1-minute timer, LLM answer scoring, skip-to-next-skill on low score |
| Report card | Intro, every Q&A with score + justification, total/resume score, status, PDF download |
| Admin dashboard | Past interviews list with sub-event filter, basic insights |
| Cost tracking | Token and cost logged per LLM / embedding call |

### Out of scope (cut on purpose)

- Azure Service Bus, Function Apps, Okta, separate Django + Flask services (use one FastAPI service)
- Per-tenant theming (keep a simple `org_id` on records)
- Camera/mic proctoring and recording
- Full user-adoption analytics (reduced to one dashboard)

### Optional (only if ahead of schedule)

- Voice answers via faster-whisper or the Web Speech API
- Profanity filter (`better_profanity`)
- Langfuse tracing
- Prompt evaluation with promptfoo

## 3. Architecture

```
React (Vite, TS)  ──►  FastAPI  ──►  PostgreSQL + pgvector
                          │
                          ├──►  LiteLLM ──► Ollama (dev) / hosted LLM (demo)
                          ├──►  sentence-transformers (embeddings)
                          ├──►  MinIO / local storage (resumes, PDFs)
                          └──►  BackgroundTasks (resume processing)
```

Everything runs locally with `docker compose up`.

## 4. Tech choices

| Layer | Choice |
|---|---|
| Frontend | React, TypeScript, Vite, Tailwind, shadcn/ui, TanStack Query, Redux Toolkit or Zustand, react-hook-form + Zod, Recharts |
| Backend | FastAPI, Pydantic, SQLAlchemy, Alembic, JWT (Authlib or FastAPI-Users) |
| Database | PostgreSQL + pgvector |
| LLM | LiteLLM wrapper over Ollama (dev) and a hosted model (demo); Instructor/Pydantic for structured output |
| Embeddings | sentence-transformers (`bge-small-en` or `all-MiniLM-L6-v2`) |
| Documents | PyMuPDF or pdfplumber, python-docx, spaCy |
| PDF export | WeasyPrint or ReportLab |
| Storage | MinIO (S3-compatible) or local disk |
| Testing | Pytest, Vitest, Playwright (a couple of E2E flows) |
| CI/CD | GitHub Actions, Docker Compose |

## 5. Data model (starting point)

- `organizations` (id, name)
- `admins` (id, org_id, email, password_hash)
- `events` (id, org_id, name, start_at, end_at)
- `sub_events` (id, event_id, title, job_description, jd_embedding, start_at, end_at, locked)
- `candidates` (id, event_id, sub_event_id, name, email, phone, interview_id, password_hash, resume_path, skills[], resume_score, status)
- `interviews` (id, candidate_id, started_at, ended_at, total_score, final_status)
- `questions` (id, interview_id, skill, difficulty, text, embedding)
- `answers` (id, question_id, text, score, justification, time_taken)
- `llm_usage` (id, interview_id, purpose, input_tokens, output_tokens, embedding_tokens, cost)

## 6. Core API endpoints (draft)

**Auth:** `POST /auth/admin/login` · `POST /auth/candidate/join`

**Events:** `GET/POST /events` · `GET/PUT /events/{id}` · `GET/POST /events/{id}/sub-events` · `PUT/DELETE /sub-events/{id}`

**Candidates:** `POST /events/{id}/candidates` · `POST /candidates/{id}/resume` · `GET /candidates/{id}`

**Interview:** `POST /interviews/{id}/start` · `GET /interviews/{id}/next-question` · `POST /interviews/{id}/answer` · `POST /interviews/{id}/finish`

**Reports:** `GET /interviews/{id}/report` · `GET /interviews/{id}/report.pdf` · `GET /admin/interviews?sub_event_id=...`

## 7. Week-by-week plan

### Week 1 — Foundation and resume pipeline

| Day | Tasks | Done when |
|---|---|---|
| 1 | Repo structure, Docker Compose (api, web, db), Alembic setup, schema v1, CI skeleton | `docker compose up` starts all services |
| 2 | Admin JWT login, candidate join flow, auth middleware | Protected routes reject bad tokens |
| 3 | CRUD for events, sub-events (with JDs), candidates | Endpoints covered by Pytest |
| 4 | Resume upload, PDF/DOCX text extraction, LLM skill extraction with structured JSON | Skills returned for sample resumes |
| 5 | Embed JDs and skills, sub-event mapping, cosine-similarity resume score | Ranked candidate list per event |
| 6–7 | Admin UI shell: login, events list, sub-event form, candidate upload | Admin can set up an event from the UI |

**Week 1 milestone:** admin can create an event, add a candidate with a resume and see extracted skills and a resume score.

### Week 2 — Interview engine

| Day | Tasks | Done when |
|---|---|---|
| 8 | Question generation per skill and difficulty; embedding-based de-duplication | No duplicate questions across a session |
| 9 | Answer validation prompt returning score + justification (structured output) | Consistent scores on sample answers |
| 10 | Interview state machine: intro → skills × 4 levels, threshold skip, end conditions | Unit tests cover all transitions |
| 11 | Candidate UI: join, rules, interview screen (question, timer, text-to-speech, answer box) | A candidate can answer questions in the browser |
| 12 | Q&A history panel, token and cost logging per call | `llm_usage` rows written per interview |
| 13–14 | End-to-end integration; run full interviews; fix bugs | One complete interview from join to finish |

**Week 2 milestone:** a candidate can complete a full adaptive interview and every answer is scored and stored.

### Week 3 — Reporting, quality and release

| Day | Tasks | Done when |
|---|---|---|
| 15 | Report card page and PDF download | Report matches the stored interview |
| 16 | Admin dashboard: past interviews, sub-event filter, basic insights chart | Filter works end to end |
| 17 | Tests: state machine, API (Pytest), components (Vitest), 1–2 Playwright flows; coverage report | CI green with coverage published |
| 18 | GitHub Actions: test + Docker build; deploy to a small VM or free tier | Public URL works |
| 19 | README, architecture diagram, `.env.example`, seed data, mock-LLM mode | A new user can run it in under 5 minutes |
| 20 | Demo video (60–90 s), screenshots, bug fixes | Demo recorded |
| 21 | Buffer, polish, resume bullets | Project ready to share |

## 8. Design decisions worth keeping

1. **Interview engine as a plain Python class** with no web code inside. It's easy to test and easy to explain in interviews.
2. **Mock LLM mode** returning canned responses, so tests are fast and free and anyone can run the demo without an API key.
3. **Provider adapter (LiteLLM)** so Ollama, OpenAI or Bedrock can be swapped by config.
4. **Structured outputs everywhere** (Pydantic models) with retry on invalid JSON.
5. **Fixed interview shape:** 5 skills × 4 levels, 1 minute per question, early exit on a low score.
6. **Idempotent timers:** the server decides when a question expired, never the client.

## 9. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Local LLM scores answers inconsistently | Use a clear rubric prompt, low temperature, and a hosted model for the demo |
| Scope creep | Anything in "Optional" waits until Week 3 is done |
| Slow resume processing | Run in `BackgroundTasks` and show a "processing" status |
| Question quality varies by difficulty | Include difficulty definitions and examples in the prompt; spot-check a sample |
| Deployment issues eat time | Deploy a skeleton in Week 1 or 2, not at the end |

## 10. Measurable outcomes to record (for the resume)

Track these during the build, and use only what you actually measure:

- Average LLM cost per completed interview
- Resume processing time (upload → skills + score)
- Test coverage percentage (backend and frontend)
- Question de-duplication rate
- Scoring agreement between your prompt and your own manual scores on a small sample
- CI pipeline duration

## 11. Definition of done

- [ ] Full flow works: event setup → resume scoring → interview → report PDF
- [ ] Tests run in CI with a coverage report
- [ ] One-command local setup with seed data and mock-LLM mode
- [ ] Deployed demo link
- [ ] README with architecture diagram, screenshots and run instructions
- [ ] 60–90 second demo video
- [ ] 2–3 resume bullets backed by measured numbers

## 12. If you only have 2 weeks

- Cut the admin dashboard and PDF export (keep an on-screen report).
- Skip Playwright and optional features.
- Merge Days 1–2 and Days 4–5 of Week 1.
- Keep the interview engine, resume scoring and tests, since those carry the resume value.

## 13. Daily routine suggestions

- Start each day by writing 3 concrete tasks and finish with a short commit and a note on what's next.
- Merge to `main` through small pull requests, even working alone, so the history reads well.
- Commit early to the repo, with meaningful messages, so activity is visible on GitHub.
