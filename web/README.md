# Frontend drafts: sign-in, quota and feedback

Static pages for app.brkeven.com, as a starting point to port into the real app. No build step:
plain HTML and ES modules, with supabase-js from jsdelivr (pinned to 2.49.1) and Cloudflare
Turnstile.

| Path | What it does |
| --- | --- |
| `/sign-in/` | Continue with Google (first), email + password, "Forgot password?", resend confirmation |
| `/sign-up/` | Continue with Google, name (optional), email, password, the unticked updates checkbox |
| `/auth/callback/` | Where confirmation links and Google return; goes to `/welcome/` or `/create/` |
| `/forgot-password/` | Sends the reset link; never says whether the email has an account |
| `/reset-password/` | New password, twice, then into the app |
| `/welcome/` | Once, for Google sign-ups: name and the same unticked checkbox |
| `/create/` | Stand-in Create tab: "This uses 3 of your 5 free images", 402 handling, 👍/👎, survey |

Shared code is in `lib/`: `supabase.js` (client, sign-out, Google), `api.js` (Bearer token on
every call, sign out on 401), `turnstile.js`, `feedback.js` (ratings, quota survey, Feedback
button) and `quota.js` (the images-left line).

## Before it works

- Fill in `config.js`: the publishable key and the Turnstile site key. Both are public by design.
  The service role key never goes in the page.
- Supabase → Authentication → URL Configuration: Site URL `https://app.brkeven.com`, and add
  `https://app.brkeven.com/**` and `http://localhost:5173/**` to the redirect URLs (the pages use
  trailing slashes, e.g. `/reset-password/`).
- Run `docs/sql/auth.sql` first: the welcome card and the feedback inserts need `profiles` and
  `feedback`.
- The Google button needs Google's logo to meet its branding rules; the draft uses text only.

To try it locally: `python -m http.server 5173 --directory web`, then open
http://localhost:5173/sign-in/.
