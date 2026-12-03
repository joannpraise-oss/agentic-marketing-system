# Sign-in, free quota and data access

How logins, the free image quota, the safety caps and row-level security (RLS) work. Launched
2026-12-02. The SQL lives in [`sql/auth.sql`](sql/auth.sql) (setup) and
[`sql/auth_checks.sql`](sql/auth_checks.sql) (checks).

## Sign-in

Accounts are Supabase Auth users. The sign-in pages live in the
[brkeven-site](https://github.com/joannpraise-oss/brkeven-site) repo under `app/`, served at
[app.brkeven.com](https://app.brkeven.com):

| Page | What it does |
|---|---|
| `/sign-up/` | Continue with Google (first), or name (optional), email and password, plus an unticked "Email me product updates, including when paid plans launch." box |
| `/sign-in/` | Continue with Google, or email and password; can resend the confirmation email |
| `/auth/callback/` | Where confirmation links and Google return. Google sign-ups go to `/welcome/` once |
| `/welcome/` | Once, for Google sign-ups: name and the same updates box |
| `/forgot-password/`, `/reset-password/` | Reset by email. The reply never says whether the email has an account |
| `/` | The app. Signed-in only: anyone without a session is sent to `/sign-in/` |

- Email sign-ups must confirm their address before they can sign in.
- supabase-js runs with the PKCE flow. The browser sends the Supabase access token as
  `Authorization: Bearer <token>` on every API call. A 401 signs the user out.
- The backend (`core/auth.py`) verifies the token against the project's JWKS
  (`<SUPABASE_URL>/auth/v1/.well-known/jwks.json`, ES256). It requires audience `authenticated`,
  the project's issuer, and `exp`/`sub`. Anonymous sessions are refused. `SUPABASE_JWT_SECRET` is
  only needed for a legacy HS256 project.

Endpoints that need a token: `GET /me`, `POST /analyze_campaign`, `POST /creative/generate` and
`POST /creative/product-photo`. Without a valid one they return `401 auth_required` or
`401 auth_invalid`.

## The free quota

Every account gets a lifetime quota of `FREE_IMAGES_PER_USER` images (default **5**).

- The count is `profiles.free_images_used`. It goes up only when a generated image is saved with a
  file, in the same transaction as the asset. Images that failed to upload don't count.
- Nothing lowers it: deleting or archiving assets never gives quota back.
- Before any money is spent, `/creative/generate` refuses a run bigger than what's left:
  `402 free_quota_used`, with `remaining` in the body. A run makes one image per angle, or 3
  without angles.
- The Create tab shows the line "This uses 3 of your 5 free images" and turns off Generate when a
  run won't fit. `GET /me` returns `free_images_used` and `free_images_limit`.
- The quota applies only to `plan = 'free'`. Paid plans don't exist yet.
- Known gap: deleting an account resets the count. See [backlog.md](backlog.md).

### Safety nets

These still apply on top of the quota.

| Check | Default | On failure |
|---|---|---|
| Rate limit per IP and per user, per minute | generate 10, upload 20, analyze 10 | `429 rate_limited` with `Retry-After` |
| One run at a time per user | in memory: right for a single Railway instance | `409 run_in_progress` |
| Cost cap per run | $0.50 | `402 spend_cap_reached` (`scope: run`) |
| Cost cap per day, everyone | $5.00 | `402 spend_cap_reached` (`scope: daily`) |
| Cost cap per day, per user | $1.00 | `402 spend_cap_reached` (`scope: user_daily`) |

`/creative/generate` checks in this order:

1. the token
2. the rate limits
3. the one-run lock
4. that the product photo is in the caller's folder
5. the free quota
6. the cost caps

The client IP for rate limiting is the last `X-Forwarded-For` entry, which is the one Railway's
proxy adds.

## Database tables

| Table | Holds | Made by |
|---|---|---|
| `campaign`, `analysisresult` | Analyze runs and their results | the backend (`create_tables()` at startup) |
| `asset` | Generated creatives, with `user_id` (NULL for assets from before logins) and `cost_usd` | the backend |
| `profiles` | One row per account: email, name, `marketing_opt_in` (+ `marketing_opt_in_at`), `free_images_used`, `plan`, `onboarded_at` | `docs/sql/auth.sql`; never `create_all` |
| `feedback` | 👍/👎 on drafts, the quota survey and the Feedback button (`kind`: `image_rating`, `quota_reached`, `general`) | `docs/sql/auth.sql` |

- A trigger on `auth.users` creates the profile at signup (`handle_new_user`). A second trigger
  keeps the profile email in sync (`handle_user_email_change`).
- Both triggers are fail-open: if they error, the account is still created and a warning goes to
  the Postgres logs. The backend then creates a missing profile on first use and logs "Profile
  was missing for user …".
- Only a JSON `true` in the signup data opts a user in. Anything else is false.
- Storage buckets:
  - `assets` is public and holds generated images.
  - `product-photos` is private. Uploads are stored as `<user id>/<random>.jpg` after the upload
    endpoint converts them and strips EXIF/GPS. Only those cleaned files are sent to the image
    model.

### Row-level security

The backend connects as `postgres`, which bypasses RLS. These rules are for the browser, which
uses the publishable key and the user's session.

| Table | Signed-in user | Signed out |
|---|---|---|
| `profiles` | Read own row. Update only `name`, `marketing_opt_in` and `onboarded_at` on own row. `free_images_used`, `plan` and `email` are backend-only | nothing |
| `asset` | Read own rows | nothing |
| `feedback` | Insert as yourself, rating only your own images. Read nothing back | nothing |
| `campaign`, `analysisresult` | nothing | nothing |

The trigger functions are `SECURITY DEFINER` with `search_path = ''` and can't be called from the
browser.

## Checking RLS: `docs/sql/auth_checks.sql`

Run it after any change to `auth.sql`, policies or grants.

1. Make sure there are at least two accounts in Authentication → Users. The check uses the two
   oldest as A and B, so there's nothing to fill in.
2. Paste the whole file into the Supabase SQL editor and run it once.
3. Read the single result row:

| Column | Meaning |
|---|---|
| `result` | `PASS` or `FAIL` |
| `passed` | e.g. `18 of 18` |
| `failed_or_skipped` | Each failing check, with what actually happened |

- Each check runs as a signed-in user (or signed out) in its own savepoint, and every savepoint is
  rolled back, so nothing is kept. The results table is dropped at the end of the run.
- Check 7.2 (rating someone else's image) is skipped when every asset belongs to account A.
- The run before launch passed 18 of 18.

## Configuration

Names only. The values live in Railway, a local `.env`, and `app/config.js` in brkeven-site.

**Backend (Railway / `.env`):**

| Name | Purpose |
|---|---|
| `DATABASE_URL` | Supabase Postgres, Session Pooler URI (Railway can't reach the direct IPv6 host) |
| `SUPABASE_URL` | Project URL: token issuer, JWKS and Storage |
| `SUPABASE_SERVICE_ROLE_KEY` | Storage uploads and downloads (server only, never in a page) |
| `SUPABASE_JWT_SECRET` | Optional: only for a legacy HS256 signing key |
| `OPENAI_API_KEY` | Analyze, creative planning and the product label check |
| `HIGGSFIELD_API_KEY` | Image generation |
| `FREE_IMAGES_PER_USER` | Lifetime free images per account (default 5) |
| `MAX_RUN_COST_USD`, `MAX_DAILY_COST_USD`, `MAX_USER_DAILY_COST_USD` | Cost caps (defaults 0.50, 5.00, 1.00) |
| `RATE_LIMIT_GENERATE_PER_MIN`, `RATE_LIMIT_UPLOAD_PER_MIN`, `RATE_LIMIT_ANALYZE_PER_MIN` | Rate limits (defaults 10, 20, 10) |
| `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, `LANGCHAIN_PROJECT` | Optional LangSmith tracing |
| `LOG_LEVEL`, `SQL_ECHO` | Logging (default `INFO`; `SQL_ECHO` logs parameters, so it's off by default) |

**Frontend (`app/config.js` in brkeven-site):** these values are public by design.

| Name | Purpose |
|---|---|
| `SUPABASE_URL` | Project URL |
| `SUPABASE_PUBLISHABLE_KEY` | The publishable key (never the service role key) |
| `TURNSTILE_SITE_KEY` | Cloudflare Turnstile site key. Empty means no CAPTCHA widget, which only works while Supabase's CAPTCHA protection is off |
| `API_URL` | Picked automatically: `http://localhost:8000` on localhost, otherwise the Railway URL |

**Supabase dashboard:**

- Authentication → URL Configuration:
  - Site URL `https://app.brkeven.com`.
  - Redirect URLs `https://app.brkeven.com/**` and `http://localhost:5173/**`.
- Authentication → Providers: Email (with confirmation) and Google.
- Before announcing publicly:
  - Custom SMTP (Resend). Supabase's built-in mailer only reaches team addresses.
  - A Turnstile key, with CAPTCHA protection on.
