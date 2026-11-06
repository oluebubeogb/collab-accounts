# Collab Accounts – fix for suite-app login & shared session

## What the two zips were
- `e573…zip` → **teams-main**: the Teams suite app (FastAPI). It does NOT have its own auth; it calls Collab Accounts server-to-server.
- `4460…zip` → **collab-accounts-main**: Collab Accounts (central identity, FastAPI + Postgres) with the new landing page.

## Root cause
When the landing page was built, the login API contract was changed:
`LoginRequest` now only accepts a field called **`login`** (email or username).
Every suite app still sends the original contract – Teams' `accounts_login()` posts
`{"email": ..., "password": ...}` – so Accounts answered **422 "Field required: login"** and Teams
showed it as a 401 login error. Reproduced with curl against the original code.

Signup was tightened the same way (`username` and `phone` required, only `display_name` accepted),
which breaks any app that signs users up with the older, smaller payload.

Session sharing had two weak points as well:
- The access token lives only 60 minutes and nothing renewed it. After that, `/auth/me` returned 401
  even though the 30-day refresh cookie was still valid, so the user looked logged out on Accounts and in the apps.
- There was no hosted-login entry point that sends the user back to the app. The landing page always
  stayed on its own dashboard.
- If `COOKIE_DOMAIN` is not set in production, cookies are host-only and apps can never see the session.
  This is config, not code. A startup warning now flags it.

## Changes (all in collab-accounts-main; Teams not modified)
- `app/schemas.py`
  - `LoginRequest` accepts `login` **or** `email` / `username` / `identifier` / `email_or_username`.
  - `SignupRequest`: `display_name` also accepted as `full_name` / `fullName` / `name` / `displayName`
    (falls back to the email's local part). `username` and `phone` are optional, but still validated when sent.
    The landing form still requires them in the UI.
- `app/config.py`: new optional `CORS_ORIGIN_REGEX` and `ALLOWED_REDIRECT_HOSTS`. When `COOKIE_DOMAIN` is set,
  every `https://*.COOKIE_DOMAIN` origin is allowed for CORS with credentials.
- `app/main.py`
  - CORS: added `allow_origin_regex`.
  - Cookies: SameSite value is normalized. `SameSite=None` forces `Secure`. Delete uses the same attributes.
  - `/auth/me` falls back to the refresh cookie and silently renews the access token.
  - New `GET /auth/session` gives a non-throwing session check (`{authenticated, user}`).
  - `POST /auth/refresh` also accepts a JSON body `{"refresh_token"}` or an `X-Refresh-Token` header. The old body path was dead code.
  - New page routes `/login`, `/signin`, `/signup`, `/register`, `/forgot`, `/forgot-password` and `/reset-password` serve the same landing page.
  - `/`, `/login` and the other page routes honor `?next=` (aliases: `redirect_uri`, `redirect_url`, `redirect`, `return_to`, `returnTo`, `return_url`, `continue`, `callback`). A user who is already signed in gets a 302 straight back to the app.
  - New `GET /auth/continue` (alias `/auth/authorize`) and `GET /logout?next=`.
  - Return URLs are checked against an allow-list (relative paths, hosts in CORS_ORIGINS, product URLs, APP_URL, ALLOWED_REDIRECT_HOSTS, *.COOKIE_DOMAIN). `//evil.com` and foreign hosts are rejected, so this cannot be used as an open redirect.
  - Startup warning when `COOKIE_DOMAIN` is empty.
- `app/templates_landing.html` (JS only, no UI changes): reads `?next=`. After login, signup→verify/skip, or an existing
  session, it goes to `/auth/continue?next=…`, which sends the user back to the app. It also shows "Sign in to continue to <app>".
  The `/signup` and `/forgot-password` deep links open the right form.
- `README.md` and `.env.example`: documented the integration and the new env vars.

## Tests run (SQLite locally, real Teams app pointed at Accounts)
- Original code: Teams `/api/login` → 401 "Field required: login" (bug reproduced). Fixed: 200.
- Teams signup through Accounts → 200 on both versions.
- Direct landing login (`login=`), app login (`email=`) and minimal app signup (`email` + `password` + `full_name`) → all 200/201.
- Login on accounts.localtest.me → cookies on `.localtest.me` → Teams `/dashboard` and `/api/me` recognize the user.
- Access cookie removed, refresh cookie only → `/auth/me` 200 and a new access cookie is set.
- `/login?next=<teams>` while signed in → 302 to Teams. Not signed in → landing page. Evil `next` values → rejected.
- CORS preflight: allowed for the Teams origin and `https://crede.localtest.me` (regex), denied for evil.com.
- Forgot password: request → code (dev log) → confirm → new password works on Accounts and Teams, old one fails.
- Headless Chrome: direct login shows the dashboard with 5 apps. App-initiated login returns to Teams `/dashboard`.
  Signup + "continue without verifying" with `next` returns to Teams. `/signup` and `/forgot-password` open the right forms.
- Not tested: Postgres (SQLite used locally), real SMTP, real HTTPS/Secure cookies, other suite apps (Editor, Project, Meet, Crede), whose code was not provided.

## Profile pictures (avatar upload)

- `POST /auth/me/avatar` (multipart `file`): JPG/PNG/WebP/GIF up to `AVATAR_MAX_MB` (8).
  Pillow EXIF-rotates, centre-crops and resizes to **256×256 WebP**, stores it and sets
  `users.avatar_url` to an absolute URL. Replacing deletes the previous file.
- `DELETE /auth/me/avatar` clears it; apps fall back to initials on `avatar_color`.
- `GET /avatars/{name}` serves local avatars (immutable cache, CORS `*`, CORP cross-origin).
- Storage: local disk (`AVATAR_DIR`, default `/app/data/avatars`, Docker volume) or S3/R2/MinIO
  when `S3_BUCKET` is set (`S3_ENDPOINT`, `S3_REGION`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`,
  `S3_PREFIX`, `S3_PUBLIC_URL`).
- `PATCH /auth/me` now rejects non-http(s) `avatar_url` values.
- Landing dashboard gains a Profile card: photo upload/remove, name, username, bio.
- Uvicorn runs with `--proxy-headers` so derived avatar URLs are https behind Coolify.
- No changes to login, cookies, refresh, `/auth/continue` or `?next=` handling.


---

# Update 2026-11-06 — Premium UI + Decks/Venue + SMTP polish

- Redesigned sign-in / sign-up / dashboard UI with generous vertical padding, soft-background icons, hover lift animations, and a modern suite aesthetic.
- Moved profile editing to a dedicated Edit profile page (name, username, phone, DOB, country, school/org, bio, avatar). Email remains immutable.
- Password change now lives on the edit page and requires the current password; confirmation email is sent on success.
- Homepage products: Teams → Decks (decks.collab.name.ng), Meet → Venue (venue.collab.name.ng).
- Custom Collab mark (interlocking nodes gradient) used as favicon / title-bar icon and brand logo.
- SMTP already wired for verification & reset; added password-changed notification. Configure SMTP_* in environment (empty host = log-only dev mode).

