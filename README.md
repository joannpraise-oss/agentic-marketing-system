# Agentic Marketing Optimization System

**Brkeven**: AI campaign analysis and ad images for solo founders and small marketing agencies.

Live at: [app.brkeven.com](https://app.brkeven.com) (the app) · [brkeven.com](https://brkeven.com) · [API Docs](https://agentic-marketing-system-production.up.railway.app/docs)

---

## What It Does

The app at [app.brkeven.com](https://app.brkeven.com) is signed-in only. Two stages are live:

- **Create:** describe the brand, what you're promoting and a brief, optionally with angles, a
  product photo and on-image text. Brkeven plans the creatives, generates one ad image per angle
  (3 without angles) and returns drafts with captions and alt text for you to review. Nothing
  publishes. Rate each draft with 👍/👎.
- **Analyze:** enter ad spend and revenue (plus optional details). Brkeven diagnoses what's
  working, finds the root cause of underperformance, suggests specific optimizations and scores
  its own confidence based on the data available.

Connect, Diagnose, Strategize and AI Visibility are shown with example data while they're built.

---

## Sign-in and the free quota

- **Sign-in:** Supabase Auth, with email and password (the email must be confirmed) or Continue
  with Google, plus forgot/reset password and sign-out. The browser sends the user's access token
  as a Bearer token. The API checks it against Supabase's JWKS.
- **Free quota:** every account gets a lifetime quota of **5 free images** (`FREE_IMAGES_PER_USER`).
  - It's counted in `profiles.free_images_used`, which goes up only when an image is saved and
    never goes down.
  - A run bigger than what's left is refused with `402 free_quota_used` before anything is spent.
  - The Create tab shows "This uses 3 of your 5 free images".
- **Safety nets:** per-run, per-user daily and global daily cost caps, per-IP and per-user rate
  limits, and one run at a time per user.

Full details (sign-in flow, quota rules, tables, RLS, how to run the RLS check, every config name):
**[docs/auth-and-quota.md](docs/auth-and-quota.md)**.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | Static HTML + ES modules (no build step), deployed on Vercel: [brkeven-site](https://github.com/joannpraise-oss/brkeven-site), app in `app/` |
| Auth | Supabase Auth (email + password, Google), supabase-js with PKCE, optional Cloudflare Turnstile |
| Backend | FastAPI (Python 3.13), deployed on Railway |
| Database | PostgreSQL via Supabase, with row-level security |
| Storage | Supabase Storage: `assets` (public, generated images), `product-photos` (private uploads) |
| AI | OpenAI GPT-4o-mini via Instructor (analysis, creative planning, label check); Higgsfield (images) |
| Observability | LangSmith tracing |

---

## Architecture

```
User (browser) — app.brkeven.com (Vercel, brkeven-site/app)
    ↓ sign-in, profile, feedback          ↓ Bearer token on every API call
Supabase Auth + Postgres (RLS)        FastAPI Backend — Railway
                                          ↓              ↓                ↓
                                     OpenAI          Higgsfield       Supabase Postgres + Storage
                                     (analysis,      (ad images)      (campaigns, assets, profiles,
                                      planning,                        images, product photos)
                                      label check)
                                          ↓
                                     LangSmith (traces)
```

---

## Database and RLS

| Table | Holds |
|---|---|
| `campaign`, `analysisresult` | Analyze runs and results |
| `asset` | Generated creatives, owned by `user_id`, with their cost |
| `profiles` | One row per account: name, updates opt-in, `free_images_used`, `plan` |
| `feedback` | 👍/👎 ratings, the quota survey and Feedback-button notes |

- The backend connects as `postgres` and bypasses RLS.
- From the browser, a signed-in user can:
  - read their own profile, and change only its name, updates opt-in and onboarded time
  - read their own assets
  - insert feedback (and read none back)
- Signed-out visitors get nothing.
- `profiles` and `feedback`, with their triggers and policies, come from
  [`docs/sql/auth.sql`](docs/sql/auth.sql).
- [`docs/sql/auth_checks.sql`](docs/sql/auth_checks.sql) checks all of this in one run. Paste it
  into the Supabase SQL editor and run it once: it returns one `PASS`/`FAIL` row and keeps
  nothing. See [docs/auth-and-quota.md](docs/auth-and-quota.md#checking-rls-docssqlauth_checkssql).

---

## API

All endpoints except `GET /` need `Authorization: Bearer <Supabase access token>`.

| Endpoint | Does |
|---|---|
| `GET /me` | The signed-in user's profile: name, plan, `free_images_used`, `free_images_limit`, opt-in, onboarded |
| `POST /creative/product-photo` | Upload a product photo (any common format, HEIC included). Converted to JPEG, location data stripped, stored privately |
| `POST /creative/generate` | Plan and generate ad images from a brief. Returns the drafts and the updated `free_images` count |
| `POST /analyze_campaign` | Analyze a campaign's numbers |

### POST `/analyze_campaign`

**Request body:**
```json
{
  "spend": 500.00,
  "revenue": 2000.00,
  "product_price": 32.00,
  "traffic_source": "Meta Ads"
}
```

`spend` and `revenue` are required. All other fields are optional; the confidence score drops
when data is missing.

**Response:**
```json
{
  "campaign_id": 21,
  "diagnosis": "Strong ROAS of 4.0x indicates healthy campaign performance...",
  "root_cause": "High revenue relative to spend suggests effective targeting...",
  "optimization_suggestion": "Consider scaling budget by 20-30% while monitoring ROAS...",
  "confidence_score": 0.82,
  "metrics_used": ["spend", "revenue"],
  "missing_metrics": ["ctr", "cac", "impressions"],
  "tokens_used": 312
}
```

### Errors

**Errors** all share one JSON shape, and every response carries an `X-Request-ID` header:

```json
{ "detail": "The AI service is busy. Please retry shortly.", "code": "ai_busy", "request_id": "3f9c1a7e2b04", "campaign_id": 21 }
```

`detail` is always safe to show the user. `campaign_id` is present when the campaign was saved
before the failure happened.

| Status | `code` | Cause |
|---|---|---|
| 400 | `invalid_input` | Missing or invalid request fields (adds an `errors` list) |
| 400 | `invalid_product_photo` | The photo can't be used, or isn't the caller's |
| 401 | `auth_required` / `auth_invalid` | No token, or an expired or invalid one |
| 402 | `free_quota_used` | The run needs more free images than are left (adds `remaining`) |
| 402 | `spend_cap_reached` | A cost cap would be passed (adds `scope`: `run`, `daily` or `user_daily`) |
| 409 | `run_in_progress` | The user already has a run going |
| 409 | `needs_input` | The generated text still has placeholders to fill in |
| 422 | `content_filtered` | The image service's safety filter declined the image |
| 429 | `rate_limited` | Too many requests; includes `Retry-After` |
| 500 | `internal_error` | Unexpected error, or our OpenAI credentials were rejected (message is deliberately generic) |
| 500 | `db_error` | Database failure |
| 502 | `ai_unavailable` / `ai_bad_response` | Could not reach OpenAI / OpenAI returned an unusable response |
| 502 | `image_provider_error` / `storage_error` | Higgsfield or Supabase Storage failed |
| 503 | `ai_busy` | OpenAI rate limit or overload; includes a `Retry-After` header |
| 503 | `auth_unavailable` | Supabase's signing keys couldn't be fetched |
| 504 | `ai_timeout` / `image_timeout` | OpenAI or Higgsfield timed out |

---

## Key Design Decisions

**Tiered data intelligence:** only `spend` and `revenue` are required. The AI adjusts its
confidence score based on which optional metrics are provided: more data yields higher
confidence, but the system never refuses to analyze because of missing fields.

**Structured AI outputs:** GPT-4o-mini responses are validated against a Pydantic schema via
Instructor, so the API always returns consistent, well-typed data rather than freeform text.

**A quota counter, not a count of assets:** the free quota is a counter that only goes up, saved
in the same transaction as the images. Deleting or archiving images can never reset it.

**Checks before spend:** the token, rate limits, run lock, photo ownership, free quota and cost
caps are all checked before any paid API call.

**Session Pooler for Railway + Supabase:** Railway's network can't reach Supabase's direct IPv6
connection. The Supabase Session Pooler (IPv4-compatible) is required for Railway.

---

## Running Locally

### Prerequisites
- Python 3.13
- A Supabase project (Postgres, Auth, Storage) with [`docs/sql/auth.sql`](docs/sql/auth.sql) applied
- OpenAI and Higgsfield API keys
- LangSmith API key (optional, for tracing)

### Backend

```bash
git clone https://github.com/joannpraise-oss/agentic-marketing-system
cd agentic-marketing-system
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file with the backend variables listed in
[docs/auth-and-quota.md → Configuration](docs/auth-and-quota.md#configuration). At minimum you
need `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `OPENAI_API_KEY` and
`HIGGSFIELD_API_KEY`. The quota, cost caps and rate limits have defaults.

```bash
uvicorn main:app --reload
```

Backend runs at `http://localhost:8000`. Swagger UI at `http://localhost:8000/docs`. A local
backend uses whatever database and API keys `.env` points at, so runs against production cost
real money and count against your quota.

Run the tests (no network, database or API keys needed):

```bash
pip install -r requirements-dev.txt
pytest
```

### Frontend

```bash
git clone https://github.com/joannpraise-oss/brkeven-site
cd brkeven-site/app
python3 -m http.server 5173
```

Open `http://localhost:5173/`. On localhost the pages call the local backend at
`http://localhost:8000` automatically. Port 5173 matters: it's the only localhost origin the API
allows, and it's in Supabase's redirect URLs.

---

## Project Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Ad Performance Analyzer | ✅ Live |
| 2 | Agentic orchestration + Advisory Mode | 🔜 Next |
| 3 | Multi-tenant billing + auth | 🟡 Auth, profiles and the free quota live (2026-12-02); billing planned |
| 4 | Analytics and pattern detection (product moat) | Planned |
| 5 | Creative Orchestration Layer + Campaign Launcher | 🟡 Create (ad image drafts) live; launcher specced: [view spec](docs/agentic-campaign-launcher-spec.md) |

**Phase 5 vision:** a solo founder types *"I need a campaign for postpartum moms"* and the system
generates ad creatives, sets up targeting and launches directly to Meta, in under 15 minutes. See
the [full spec](docs/agentic-campaign-launcher-spec.md).

Known issues and planned work: **[docs/backlog.md](docs/backlog.md)**.

---

## Repositories

- **Backend:** [joannpraise-oss/agentic-marketing-system](https://github.com/joannpraise-oss/agentic-marketing-system)
- **Frontend:** [joannpraise-oss/brkeven-site](https://github.com/joannpraise-oss/brkeven-site) (marketing site, plus the app in `app/`)

---

*Built by [Joann Praise Emmanson-Ogbeide](https://github.com/joannpraise-oss) · Brkeven · 2026*
