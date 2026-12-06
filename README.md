# WebsterPak Workflow - API

Live Demo: https://web-flow-app.vercel.app/

Django REST API for **WebsterPak Workflow**, a production-tracking application for community
pharmacies that prepare Webster-paks (weekly dose-administration blister packs).

The API owns the full lifecycle of a pack: patients and their cycles, batches moving through
packing → pharmacist check → collection, payment state, archiving/rollover, staff roles and PIN
authentication, plus an AI assistant ("Artie") that answers natural-language questions about the
pharmacy's own workflow data.

A separate React client consumes this API — see the `webflow` repository.

---

## Stack

| Layer | Choice |
| --- | --- |
| Language / runtime | Python 3.12 |
| Framework | Django 6.1, Django REST Framework 3.18 |
| Auth | `djangorestframework-simplejwt` (JWT) + Django signed cookies for the staff layer |
| Database | PostgreSQL (Supabase) in production, SQLite locally — switched by `DATABASE_URL` |
| AI | Groq (`gpt-oss-120b` / `gpt-oss-20b`) as primary, Google Gemini as fallback |
| OCR | Google Cloud Vision (`DOCUMENT_TEXT_DETECTION`) |
| Task queue | Celery + Redis *(not deployed — see [Known limitations](#known-limitations))* |
| Audit trail | `django-simple-history` on `PatientBatch` |
| Serving | Gunicorn + WhiteNoise on Render |
| CI | GitHub Actions (flake8 + Django test runner) |

---

## Architecture

```
React SPA (Vercel)
      │  HTTPS, JSON + Server-Sent Events
      ▼
Django REST API (Render, Gunicorn)
      │
      ├── PostgreSQL (Supabase, Supavisor pooler)
      ├── Groq API  ──► tool calls ──► local queries (patients / batches / packs)
      └── Gemini API (fallback when Groq is rate-limited or unavailable)
```

Design constraints that shaped the implementation:

- **The client only talks to this API.** No provider keys, no third-party SDKs in the browser.
- **AI is read-only and scoped.** The model can only call three whitelisted query functions, each
  filtered by `request.pharmacy`, so a question can never read another pharmacy's data.
- **Token budget is the binding constraint.** Groq's free tier allows ~8k tokens per minute, so tool
  results are capped at 10 rows and the loop is limited to 3 turns with a hard 45-second deadline.

---

## Data model

| Model | Purpose |
| --- | --- |
| `Pharmacy` | Custom user model (`AUTH_USER_MODEL`), one row per pharmacy/store account |
| `Staff` | Staff member belonging to a pharmacy; role, hashed PIN, active flag, `can_view_all` |
| `Patient` | Pseudonymous patient record (`patient_code` only — no names are stored) |
| `PatientBatch` | One Webster-pak cycle for a patient: status, dates, payment, pharmacist sign-off |
| `Pack` | Individual pack inside a batch (sequence number, barcode, packed flag) |
| `BatchAttachment` | Uploaded photo, OCR/PII status and Celery task state |

`PatientBatch` carries the workflow state machine used by the kanban board:

`ON_HOLD → TODO → PACKING_IN_PROGRESS → PENDING_PHARMACIST_CHECK → READY_FOR_DOCUMENTS →
READY_FOR_COLLECTION → COLLECTED → ARCHIVED` (plus `REJECTED` with a separate
`after_reject_status`). Payment is tracked independently (`NONE / UNPAID / PAID`), and every batch
belongs to a four-week cycle zone (`ZONE_A`–`ZONE_D`).

---

## Authentication and permissions

Two independent layers, both required for staff-scoped operations:

1. **Pharmacy layer** — `POST /api/token/` returns a SimpleJWT access token (12 h) and refresh token
   (7 days). Sent as `Authorization: Bearer <token>`.
2. **Staff layer** — `POST /staff/staff_code_login` with a staff code and PIN returns a
   `django.core.signing` token, sent as `X-Staff-Token` (valid 24 h, bound to both `staff_id` and
   `pharmacy_id`).

`websterpak.middleware.StaffAuthenticationMiddleware` resolves both layers on every request and
exposes `request.pharmacy` / `request.staff`; a staff token is rejected if its pharmacy id does not
match the JWT's pharmacy, or if the pharmacy has not been authorised yet (`has_authorized`).

Roles: `ADMIN`, `PHARMACIST`, `MANAGER`, `DISPENSER`, `RETAIL_ASSISTANT`. Permission classes
(`IsAdmin`, `IsPharmacist`, `IsManager`) guard privileged actions, and the AI query tools only run
for roles that are allowed to view the dispensary board.

Hardening that is already in place:

- Login failures return one generic message (no account enumeration).
- Scoped throttle rates: login 20/min, staff login 30/min, public upload 30/min, AI 60/hour.
- `NUM_PROXIES = 1` so throttling keys on the real client IP behind Render's proxy.
- The public upload endpoint authenticates with a short-lived signed token instead of a session.

---

## API surface

Base path is `/` (no `/api` prefix except for the token endpoints).

| Method | Path | Auth | Notes |
| --- | --- | --- | --- |
| `POST` | `/api/token/` | public, 20/min | Pharmacy login → `access` + `refresh` |
| `POST` | `/api/token/refresh/` | refresh token | Exchange for a new access token |
| `GET` `POST` | `/pharmacy/` | JWT | Pharmacy account |
| `GET` `POST` `PATCH` | `/staff/` | JWT | Staff CRUD, scoped to the pharmacy |
| `POST` | `/staff/staff_code_login` | JWT | Second login layer → `X-Staff-Token` |
| `GET` `POST` `PATCH` | `/patients/` | JWT | Patients of the pharmacy |
| `GET` `POST` `PATCH` `DELETE` | `/batches/` | JWT | Filters: `?include_archived=1`, `?cycle_week=`, `?patient=`, `?with_history=1` |
| `POST` | `/batches/{id}/rollover` | JWT + staff | Archive a collected batch and create the next cycle |
| `GET` `POST` | `/attach/` | JWT | Batch attachments |
| `POST` | `/attach/upload_token` | JWT + staff | Signed single-purpose token for a phone upload link |
| `POST` | `/attach/public_upload` | signed token, 30/min | QR upload from a phone — **disabled in the current deployment** |
| `POST` | `/ai/ask/` | JWT | Single JSON answer |
| `POST` | `/ai/ask/stream/` | JWT | Same contract, streamed over SSE |
| — | `/admin/` | staff | Django admin |

---

## AI assistant

`ai_engine` implements a small tool-calling agent over the pharmacy's own rows.

**Tools** (all read-only, all forced to `pharmacy=request.pharmacy`):

- `search_websterpaks` — filter batches by status, patient code, week supply, date range, overdue
- `search_patients` — filter patients by code keyword, packaging fee, active flag
- `search_packs` — filter packs by batch, pack number, barcode, packed flag

Each tool returns at most **10 rows** plus `total_matched` and a `note` telling the model how many
rows were omitted. This is a deliberate trade-off: real pagination costs an extra model round trip
per page (~1.3 s and ~2k tokens), which does not fit in the token budget.

**Execution policy:**

- Model chain: `openai/gpt-oss-120b` → `openai/gpt-oss-20b` (Groq), then Gemini as a last resort.
- Maximum 3 tool turns, 1200 completion tokens per call, 25 s per HTTP call, 45 s total budget.
- On the final turn the tool list is still sent but `tool_choice="none"` forces a prose answer once
  tool results exist — this guarantees the user sees something instead of another round trip.
- Gemini fallback: 2 turns, 8 s timeout, supports key rotation via `GEMINI_API_KEY_0..N`.

**Streaming contract** — `POST /ai/ask/stream/` returns `text/event-stream`:

```
data: {"text": "partial answer"}      ← one incremental chunk
event: done  / data {}
event: error / data {"error": "...", "status": 429|502|500}
```

The HTTP status is already `200` by the time the first byte is written, so failures are reported
inside the stream and the client reads `status` from the payload.

---

## OCR / PII pipeline (temporarily unavailable)

The original upload flow was: encrypt in the browser → signed upload link → Celery task →
Google Cloud Vision OCR → LLM PII audit → save or reject.

That pipeline **is not available in the current deployment**, because it depends on a Celery worker
and a Redis broker, and neither is provisioned on the hosting tier used here
(`CELERY_BROKER_URL` still points at `redis://127.0.0.1:6379/0`). The same dependency disables the
hourly `archive_eligible_batches` beat task. The code paths and models remain in place so the
feature can be re-enabled by deploying a worker — no schema changes required.

---

## Local development

```bash
python -m venv env
source env/Scripts/activate        # Windows (Git Bash); use env/bin/activate on macOS/Linux
pip install -r requirements.txt
cp .env.example .env               # or create .env manually — see below
python manage.py migrate
python manage.py runserver         # http://127.0.0.1:8000
```

Useful commands:

```bash
python manage.py check             # configuration sanity check
python manage.py test              # test runner (suite is still empty, see limitations)
python manage.py collectstatic     # required before deploying to Render
```

Settings are loaded from `.env` at the project root via `python-dotenv`. Without `DATABASE_URL`
the project falls back to SQLite (`db.sqlite3`), so no database server is needed to run locally.

---

## Environment variables

| Variable | Required | Purpose |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | production | Django signing key (dev has an insecure fallback) |
| `DJANGO_DEBUG` | production | Must be `False` in production |
| `DJANGO_ALLOWED_HOSTS` | production | Comma-separated hostnames |
| `DJANGO_CORS_ALLOWED_ORIGINS` | production | Comma-separated frontend origins |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | production | Comma-separated trusted origins |
| `DATABASE_URL` | production | PostgreSQL DSN; use the Supavisor pooler host |
| `ATTACHMENT_ENCRYPTION_KEY` | production | AES key used to decrypt uploaded attachments |
| `GROQ_API_KEY` | yes | Primary LLM provider |
| `GEMINI_API_KEY` | optional | Fallback provider (also `GEMINI_API_KEY_0..N` for rotation) |
| `GOOGLE_APPLICATION_CREDENTIALS` | OCR only | Path to the Vision service-account JSON |
| `RENDER_EXTERNAL_HOSTNAME` | injected | Appended to `ALLOWED_HOSTS` automatically by Render |

---

## Deployment

- **Render** runs Gunicorn with WhiteNoise serving static files; `ALLOWED_HOSTS` picks up
  `RENDER_EXTERNAL_HOSTNAME` automatically and `SECURE_PROXY_SSL_HEADER` is set for Render's TLS
  termination.
- **Supabase** hosts PostgreSQL. `dj-database-url` parses `DATABASE_URL` with `conn_max_age=600`,
  connection health checks and `ssl_require=True`.
- **GitHub Actions** — `.github/workflows/ci.yml` runs flake8 (fatal errors only) and
  `manage.py test` on pushes to `main`.
- **`.github/workflows/supabase-keepalive.yml`** runs a real `SELECT` against a live table twice a
  night. Supabase pauses Free-plan projects that receive no database activity for a week, which
  would take the API down; this scheduled query keeps the project active.

---

## Project layout

```
config/            settings, URL routing, WSGI/ASGI, Celery app, custom JWT view
websterpak/        core domain: models, serializers, viewsets, middleware, permissions, services
ai_engine/         LLM agent: prompts, tool definitions, provider services, streaming views
utils/             crypto helpers and the OCR/PII pipeline
requirements.txt   pinned dependencies
```

---

## Known limitations

- **No automated tests yet.** The domain logic is covered manually; adding API-level tests is the
  next engineering priority.
- **Task queue not deployed.** PII scanning and the hourly archiving beat need Celery + Redis.
- **Throttling is per process.** The default cache is `LocMemCache`, so rate limits are enforced per
  Gunicorn worker rather than globally; Redis would make them exact.
- **Attachments are stored as base64 text** in PostgreSQL, which inflates row size for large images.
- **Access tokens last 12 h, refresh tokens 7 days.** The client exchanges the refresh token
  transparently on a `401` and retries the original request, so staff rarely pass the login screen
  twice in a working day.
- **AI answers show at most 10 matching rows** per tool call (token budget), with `total_matched`
  reported for the full count.
