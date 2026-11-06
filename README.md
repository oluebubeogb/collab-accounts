# Collab Accounts

Central identity service for the Collab Workspace  
**Domain:** `accounts.collab.name.ng`

One account → Editor, Project, Decks, Venue, Crede, and future tools.

---

## Stack

- FastAPI
- PostgreSQL
- JWT access tokens + rotating refresh tokens (httpOnly cookies)
- Coolify / Dockerfile ready

---

## Features

- Sleek public landing (`/`) — login, signup, dashboard with app icons
- Technical status page at `/hq` (not linked from the landing)
- Sign up / Login (email **or** username) / Logout
- `/auth/me` + profile update
- Change password
- Email verification with short 5-letter Nigerian-language codes
- Password reset with the same short codes (never emails the real password)
- Product access table (`editor`, `project`, `teams`, …) with dashboard links
- Migration-friendly (`migrated_from` + `old_id` columns)
- CORS + shared cookie domain for subdomains

---

## API overview

| Method | Path                         | Auth     | Description                |
|--------|------------------------------|----------|----------------------------|
| GET    | `/health`                    | —        | Health check               |
| POST   | `/auth/signup`               | —        | Create account             |
| POST   | `/auth/login`                | —        | Login                      |
| POST   | `/auth/refresh`              | cookie   | Rotate tokens              |
| POST   | `/auth/logout`               | cookie   | Logout                     |
| GET    | `/auth/me`                   | required | Current user               |
| PATCH  | `/auth/me`                   | required | Update profile             |
| POST   | `/auth/change-password`      | required | Change password            |
| POST   | `/auth/password-reset/request` | —      | Request short reset code   |
| POST   | `/auth/password-reset/confirm` | —      | Confirm with code + new pw |
| POST   | `/auth/verify-email`           | required | Verify email with code   |
| POST   | `/auth/verify-email/resend`    | required | Resend verification code |
| GET    | `/auth/products`             | required | List product access        |
| GET    | `/internal/users/{id}`       | internal | Resolve user by id         |
| GET    | `/internal/users/by-email/{email}` | internal | Resolve by email     |

---

## Local development

```bash
# 1. Postgres
docker run -d --name accounts-pg \
  -e POSTGRES_USER=accounts \
  -e POSTGRES_PASSWORD=accounts \
  -e POSTGRES_DB=accounts \
  -p 5433:5432 postgres:16-alpine

# 2. Env
cp .env.example .env
# edit SECRET_KEY and DATABASE_URL if needed
# DATABASE_URL=postgresql://accounts:accounts@localhost:5433/accounts

# 3. Install & run
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 1997
```

Open http://localhost:1997/docs

---

## Deploy on Coolify

### 1. Database

Create a **PostgreSQL** resource in Coolify (or use an existing one).  
Note the internal connection string, e.g.:

```
postgresql://accounts:PASSWORD@postgres-xxxxx:5432/accounts
```

### 2. Application (Dockerfile)

1. New Resource → **Dockerfile**
2. Connect the Git repo that contains this `accounts/` folder (set base directory if needed)
3. Port: **1997**
4. Environment variables:

| Variable                        | Example / Value                                      |
|---------------------------------|------------------------------------------------------|
| `DATABASE_URL`                  | `postgresql://user:pass@host:5432/accounts`          |
| `SECRET_KEY`                    | `openssl rand -hex 32`                               |
| `COOKIE_DOMAIN`                 | `.collab.name.ng`                                    |
| `COOKIE_SECURE`                 | `true`                                               |
| `COOKIE_SAMESITE`               | `lax`                                                |
| `CORS_ORIGINS`                  | `https://editor.collab.name.ng,https://project.collab.name.ng,https://teams.collab.name.ng,https://meet.collab.name.ng,https://crede.collab.name.ng,https://api-crede.collab.name.ng,https://accounts.collab.name.ng` |
| `ACCESS_TOKEN_EXPIRE_MINUTES`   | `60`                                                 |
| `REFRESH_TOKEN_EXPIRE_DAYS`     | `30`                                                 |

5. Domain: `accounts.collab.name.ng`
6. Deploy

Tables are created automatically on first start.

---

## Cookie strategy (important)

All tools should live under the same parent domain:

```
accounts.collab.name.ng
editor.collab.name.ng
project.collab.name.ng
teams.collab.name.ng
meet.collab.name.ng
crede.collab.name.ng
api-crede.collab.name.ng
```

Set `COOKIE_DOMAIN=.collab.name.ng` so the `access_token` / `refresh_token` cookies are sent to every subdomain.  
That is what makes “one login works everywhere” feel seamless.

---

## Migrating existing users

After this service is live:

```bash
# On each old product server, export users (see previous messages)
# Then on a machine that can reach the new DB:

python scripts/migrate_import.py \
  --teams teams_users.csv \
  --editor editor_users.csv \
  --projects projects_users.csv
```

Original password hashes are preserved, so users can keep their existing passwords.

---

## Suite app integration (login from apps + shared session)

Accounts supports both ways apps log users in:

**A. Server-to-server (what Teams does today)**
- `POST /auth/login` accepts `{"login": ...}` **or** `{"email": ...}` / `{"username": ...}` / `{"identifier": ...}` + `password`.
- `POST /auth/signup` accepts `display_name` **or** `full_name` / `name`; `username` and `phone` are optional for apps (the landing form still requires them).
- `GET /auth/me` with `Authorization: Bearer <access_token>`.
- `POST /auth/refresh` with the cookie, a JSON body `{"refresh_token": "..."}`, or an `X-Refresh-Token` header.

**B. Redirect to Accounts (hosted login)**
- Send users to `https://accounts.collab.name.ng/login?next=<app url>` (also `/signup`, `/forgot-password`;
  `redirect_uri`, `return_to`, `redirect`, `continue` work as aliases for `next`).
- Already signed in → instant 302 back to the app with fresh shared cookies.
- Not signed in → the normal landing form; after login / signup the user is sent back to `next`.
- `GET /auth/continue?next=...` → back to the app if signed in, otherwise to `/login?next=...`.
- `GET /logout?next=...` → clears the shared cookies and returns to the app.
- Only relative paths, hosts in `CORS_ORIGINS`, product catalog URLs, `ALLOWED_REDIRECT_HOSTS`
  and `*.COOKIE_DOMAIN` are accepted as `next` (no open redirects).

**Session check from the browser**
- `GET /auth/session` (with `credentials: 'include'`) → `{authenticated, user}`; never 401.
- `/auth/me` and `/auth/session` silently renew an expired access token using the refresh cookie.

## Next steps for the three tools

1. Point their login/signup UI to `https://accounts.collab.name.ng`
2. Validate the `access_token` cookie (or `Authorization: Bearer …`) on every protected request
3. Optionally call `/internal/users/{id}` when they need profile data

You can keep the old local auth running in parallel during the transition window.

## Product catalog (suite access)

Suite apps are registered in `app/products.py`:

- `default=True` — every user gets access on signup, and existing users are backfilled on the next login / `/auth/me`.
- `default=False` — not given to all users; grant via `POST /auth/products` (or admin later).

Endpoints:

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/auth/products/catalog` | List suite products + which are default |
| GET | `/auth/products` | Current user's access (backfills defaults) |
| POST | `/auth/products` | Grant optional / invite-only product |
| DELETE | `/auth/products/{product}` | Revoke access |

To add a new default platform: append a `ProductDef(..., default=True)` in `app/products.py`. New and existing accounts pick it up automatically.

### Crede (default product)

`crede` is registered as a **default** product. Existing Collab users automatically receive Crede access the next time they hit `/auth/me`, login, or token refresh (backfill via `ensure_default_products`). No migration script is required for product grants.

Frontend: `https://crede.collab.name.ng`  
API: `https://api-crede.collab.name.ng`

